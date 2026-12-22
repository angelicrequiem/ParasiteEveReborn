"""Scene-aware AI Voice Director for Parasite Eve Voice Packs.

Reads each room bank (and phone call group) in full screenplay order using
`gemini-3.8-flash` (either live or via the Gemini Batch API `--batch`), and:
  1) Drops mundane door/lock/key/elevator/UI/menu/debug status messages so
     prompts like "The door is locked." or "Unlocked the door." stay silent.
  2) Re-attributes unprefixed continuation lines (`raw_speaker == "Narrator"`)
     to their true character (`Eve`, `Maeda`, `Klamp`, `Daniel`, `Aya`, etc.)
     based on the surrounding scene dialogue.
  3) Writes a concise, conversation-aware `scene_style` acting direction onto
     every voiced line in `voice_script.json`.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from extract_dialogue import load_characters  # noqa: E402
from gemini_batch import (  # noqa: E402
    ACTIVE_STATES,
    FAILED_STATES,
    SUCCEEDED_STATES,
    TERMINAL_STATES,
    create_batch_job,
    delete_remote_file,
    download_file_streaming,
    get_batch_status,
    parse_job_state,
    upload_jsonl_file,
)
from tts_backends import _load_env_key  # noqa: E402

API_ROOT = "https://generativelanguage.googleapis.com"
DEFAULT_DIRECTOR_MODEL = "gemini-3.8-flash"

# Deterministic patterns for unprefixed (`raw_speaker == "Narrator"`) gameplay / door / UI / debug prompts
# that should NEVER be voiced aloud.
UNPREFIXED_DROP_PATTERNS = [
    # Doors, locks, keys, cardkeys, fuses
    r"^(the\s+)?door\s+(is\s+)?(locked|unlocked)\.?$",
    r"^.*:\s*door\s+(is\s+)?(locked|unlocked)\.?$",
    r"^it'?s\s+locked(\s+from\s+the\s+other\s+side)?\.{0,3}$",
    r"^unlocked\s+the\s+door\.?$",
    r"^(opened|lock)\s+(lock|opened)\.?$",
    r"^open/close\s+door\b",
    r"^(you\s+)?need\s+(a\s+|the\s+)?(key|fuse|cardkey|quarter|.*cardkey)\.?$",
    r"^(you\s+have\s+found|found|got|used|obtained|received)\s+(a\s+|an\s+|the\s+)?.{1,45}\.?$",
    r"^insert\s+a\s+fuse\b",
    r"^you\s+do\s+not\s+have\s+any\s+fuses\b",
    # Elevators, switches, power, mechanical status popups
    r"^the\s+elevator\s+is\s+broken\.?$",
    r"^select\s+floor\.?$",
    r"^the\s+wires\s+are\s+already\s+repaired\.?$",
    r"^the\s+master\s+power\s+is\s+(on|off)\.{0,3}$",
    r"^out\s+of\s+order\.?$",
    r"^communication\s+systems\s+malfunction\.?$",
    r"^authorized\s+personnel\s+only(\s+weapons\s+department)?\.?$",
    r"^restricted\s+do\s+not\s+enter\b",
    r"^type\s*38\s+tra?king\s+card\.?$",
    # UI, menus, save/skip prompts, tutorials, battle messages
    r"^will\s+you\s+watch\s+this\s+event\?",
    r"^want\s+to\s+tune\s+up\s+your\s+gun\s+here\?$",
    r"^put\s+name\s+on\s+(armor|weapon)\?$",
    r"^too\s+many\s+items!$",
    r"^discard\s+which\s+type\s+of\s+item\?$",
    r"^are\s+you\s+sure\?$",
    r"^will\s+you\s+still\s+save\?$",
    r"^(on|off|activate|game\s+over)$",
    r"^the\s+monster\s+ran\s+away\.?$",
    r"^directional\s+button\b",
    # Chapter title cards (avoid spelling out "F U S I O N")
    r"^-?\s*day\s+\d+\s*-?\b",
    r"^epilogue\s+s\s+y\s+m\s+b\s+i\s+o\s+s\s+i\s+s$",
    # Developer / debug / unused placeholders
    r"^(copcar\s+event|music\s+test|test\s+sd|bogus\s+stuff|dummy|under\s+development|in\s+progress)$",
    r"^set\s+\"itemitem\"\.?$",
    r"^fmv\s*\d+",
    r"^(choose\s+a\s+location\s+to\s+jump\s+to|map\s+jump(\s+to|\s+point)?)$",
    r"^you\s+jumped\s+from\s+an\s+invalid\s+map\b",
    r"^(klamp\s+event\s+get\s+key|eve\s+battle\s+fmv)$",
    r"^thanks\s+for\s+the\s+audition!",
]
UNPREFIXED_DROP_RE = [re.compile(pat, re.IGNORECASE) for pat in UNPREFIXED_DROP_PATTERNS]


def is_mundane_unprefixed_prompt(line: dict) -> bool:
    if line.get("source") == "phone":
        return False
    if line.get("raw_speaker") not in ("Narrator", "", None):
        return False
    txt = " ".join((line.get("text") or "").split()).strip()
    if not txt:
        return True
    return any(rx.search(txt) for rx in UNPREFIXED_DROP_RE)


def build_system_prompt(valid_speakers: list[str]) -> str:
    speakers_csv = ", ".join(valid_speakers)
    return f"""You are the Voice Acting Director for an English voice-over production of Square's 1998 survival-horror RPG *Parasite Eve* (set in New York City, December 24–29, 1997).

You will be given an ordered slice of game dialogue from a specific scene/bank (plus surrounding context lines).
For EVERY `[TARGET]` line ID requested, return:
  - `id`: exact line ID
  - `action`: `"keep"` (default) OR `"drop"` ONLY if the line has `raw:Narrator` AND is a generic gameplay/UI/door/lock/key/item/menu/debug status prompt (like "The door is locked.", "Unlocked the door.", "Nothing happened.", "Got Key.", "Select option") that should NOT be narrated aloud. Never drop actual character dialogue or phone calls!
  - `speaker`: exact canonical speaker name from this allowed list: [{speakers_csv}].
    * If a line already has a named character (not `raw:Narrator`), KEEP its existing `speaker`.
    * IMPORTANT: In Parasite Eve, multi-box speeches often omit the speaker prefix on continuation boxes, causing them to appear as `Narrator (raw:Narrator)`! Whenever a `raw:Narrator` line is clearly spoken aloud by a character in the scene (e.g. Eve, Maeda, Klamp, Daniel, Aya, Wayne, Baker, Maya, Commander, Pilot, Man, Audience), set `speaker` to that character!
    * Keep `speaker="Narrator"` ONLY for Aya's genuine inner thoughts / forensic observations (e.g. "...No heartbeat...", "He is dead."), readable lore memos/plaques/diary notes, or story prologue/epilogue narration.
  - `scene_style`: a concise acting direction (10 to 22 words) passed into Gemini 3.8 TTS `speechMetadata.style` (leave empty `""` only if `action="drop"`).

Story & Character Reference:
- `Aya`: Aya Brea, 25-year-old NYPD 17th Precinct rookie detective. Grounded and observant, genuinely human, startled, compassionate, or fierce under pressure.
- `Daniel`: Daniel "Bo" Dollis, Aya's gruff, protective veteran NYPD partner; devoted father to young `Ben`, ex-husband of Lorraine.
- `Eve`: Mitochondrial Eve (awakened inside opera diva Melissa Pearce). Hypnotic, theatrical, eerie, godlike menace.
- `Melissa`: Opera soprano Melissa Pearce before full transformation (including her feverish, desperate backstage diary entries).
- `Maeda`: Kunihiko Maeda, earnest, rapid-talking Japanese cellular biologist fascinated and terrified by mitochondria.
- `Klamp`: Dr. Hans Klamp, cold, arrogant, condescending researcher at the American Museum of Natural History.
- `Baker`: NYPD Precinct Chief Douglas Baker — gruff, stressed command authority.
- `Wayne`: Laid-back NYPD armory weapons specialist.
- `Maya`: Gentle, ghostly spirit of Aya's deceased twin sister.
- `Commander` / `Pilot`: Military / Navy / helicopter officers during the naval & Statue of Liberty operations.
- `Narrator`: Understated, quiet observant inner-thought / lore reader voice.

Rules for `scene_style`:
1. Use the FULL conversation context (who spoke before/after, what is happening in the room, and the emotional arc). Disambiguate short lines like "What?", "Right.", "No...", or "Dr. Klamp!" with exact emotional subtext.
2. Describe ONLY vocal delivery: emotion, subtext, intensity, volume, breathiness, and pacing.
3. DO NOT include quoted dialogue words, speaker names, physical stage actions, or audio FX terms ("reverb", "echo").
4. Keep each `scene_style` between 10 and 22 words, vivid, natural, and non-robotic.
"""


RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "directions": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "STRING"},
                    "action": {"type": "STRING", "enum": ["keep", "drop"]},
                    "speaker": {"type": "STRING"},
                    "scene_style": {"type": "STRING"},
                },
                "required": ["id", "action", "speaker", "scene_style"],
            },
        }
    },
    "required": ["directions"],
}


def format_window_prompt(
    context_before: list[dict],
    target_lines: list[dict],
    context_after: list[dict],
    group_label: str,
) -> str:
    def fmt_line(x: dict, marker: str) -> str:
        src = x.get("source", "dialogue")
        spk = x["character"]
        raw_spk = x.get("raw_speaker", "")
        spk_tag = f"{spk} (raw:{raw_spk})" if raw_spk else spk
        timed = f" [auto-timed {x['timed_sec']}s]" if x.get("timed_sec") else ""
        return f"{marker} id={x['id']} | src={src} | speaker={spk_tag}{timed} | text={json.dumps(x['text'], ensure_ascii=False)}"

    parts = [f"Scene / Group: {group_label}\n"]
    if context_before:
        parts.append("--- PRECEDING CONTEXT (for reference only, do NOT output) ---")
        for x in context_before:
            parts.append(fmt_line(x, "[CTX]"))
        parts.append("")
    parts.append(f"--- TARGET LINES TO DIRECT (output ALL {len(target_lines)} IDs below) ---")
    for x in target_lines:
        parts.append(fmt_line(x, "[TARGET]"))
    parts.append("")
    if context_after:
        parts.append("--- FOLLOWING CONTEXT (for reference only, do NOT output) ---")
        for x in context_after:
            parts.append(fmt_line(x, "[CTX]"))
    return "\n".join(parts)


def build_generate_request(user_text: str, sys_prompt: str) -> dict:
    return {
        "systemInstruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {
            "temperature": 0.3,
            "thinkingConfig": {"thinkingLevel": "LOW"},
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
        },
    }


def parse_directions_from_response(resp_obj: dict) -> dict[str, dict]:
    text_out = ""
    for cand in resp_obj.get("candidates") or []:
        for part in (cand.get("content") or {}).get("parts") or []:
            if part.get("text"):
                text_out += part["text"]
    if not text_out.strip():
        raise RuntimeError(f"Empty JSON response: {str(resp_obj)[:400]}")
    parsed = json.loads(text_out)
    out: dict[str, dict] = {}
    for item in parsed.get("directions") or []:
        lid = (item.get("id") or "").strip()
        if not lid:
            continue
        out[lid] = {
            "action": (item.get("action") or "keep").strip().lower(),
            "speaker": (item.get("speaker") or "").strip(),
            "scene_style": " ".join((item.get("scene_style") or "").split()).strip(),
        }
    return out


def apply_direction_to_line(line: dict, rec: dict, char_cfg: dict) -> bool:
    """Apply LLM direction record to line. Returns False if the line should be dropped."""
    raw_unprefixed = line.get("raw_speaker") in ("Narrator", "", None) and line.get("source") != "phone"
    if rec.get("action") == "drop" and raw_unprefixed:
        return False

    new_spk = rec.get("speaker") or ""
    if raw_unprefixed and new_spk and new_spk in char_cfg["characters"] and new_spk != line["character"]:
        line["character"] = new_spk
        cinfo = char_cfg["characters"][new_spk]
        if cinfo.get("personality_type"):
            line["personality_type"] = cinfo["personality_type"]
        if cinfo.get("fx"):
            line["fx"] = cinfo["fx"]
        if new_spk != "Narrator":
            line["source"] = "dialogue"

    if rec.get("scene_style"):
        line["scene_style"] = rec["scene_style"]
    return True


def call_director_live(req_body: dict, model: str, api_key: str) -> dict[str, dict]:
    url = f"{API_ROOT}/v1beta/models/{model}:generateContent"
    body_bytes = json.dumps(req_body).encode("utf-8")
    last_err: Exception | None = None
    for attempt in range(4):
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return parse_directions_from_response(data)
        except (http.client.RemoteDisconnected, TimeoutError, ConnectionError) as err:
            last_err = err
            if attempt < 3:
                wait = 3.0 * (2 ** attempt)
                print(f"  [retry] Connection reset ({err}), waiting {wait:.0f}s...", flush=True)
                time.sleep(wait)
                continue
            raise
        except urllib.error.HTTPError as err:
            last_err = err
            detail = err.read().decode("utf-8", errors="replace")[:500]
            if err.code in (429, 500, 503) and attempt < 3:
                wait = 4.0 * (2 ** attempt)
                print(f"  [retry] HTTP {err.code}, waiting {wait:.0f}s...", flush=True)
                time.sleep(wait)
                continue
            raise RuntimeError(f"HTTP {err.code} from {model}: {detail}") from err
    raise RuntimeError(f"Director failed: {last_err}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", type=Path, required=True)
    ap.add_argument("--characters", type=Path, default=HERE / "characters.json")
    ap.add_argument("--bank", help="Optional comma-separated bank filter (e.g. M001 or PHONE)")
    ap.add_argument("--model", default=os.environ.get("PE_GEMINI_DIRECTOR_MODEL", DEFAULT_DIRECTOR_MODEL))
    ap.add_argument("--window", type=int, default=40)
    ap.add_argument("--context", type=int, default=12)
    ap.add_argument("--batch", action="store_true", help="Run all director windows in parallel via Gemini Batch API")
    ap.add_argument("--prep-only", action="store_true", help="Run deterministic pruning & write batch JSONL without network calls")
    ap.add_argument("--force", action="store_true", help="Re-direct lines that already have scene_style")
    args = ap.parse_args()

    char_cfg, _ = load_characters(args.characters)
    valid_speakers = sorted(char_cfg["characters"].keys())
    sys_prompt = build_system_prompt(valid_speakers)

    script = json.loads(args.script.read_text(encoding="utf-8"))
    bak = args.script.with_suffix(".json.bak")
    if not bak.exists():
        shutil.copy2(args.script, bak)
        print(f"[backup] Saved original script backup to {bak}")

    # Step 1: Deterministic drop of door/lock/key/UI/debug prompts across ALL lines
    before_count = len(script["lines"])
    kept_lines: list[dict] = []
    dropped_examples: list[str] = []
    for line in script["lines"]:
        if is_mundane_unprefixed_prompt(line):
            if len(dropped_examples) < 15:
                dropped_examples.append(f"{line['id']}: {line['text']!r}")
            continue
        kept_lines.append(line)
    det_dropped = before_count - len(kept_lines)
    if det_dropped:
        script["lines"] = kept_lines
        tmp = args.script.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(args.script)
        print(f"[prune] Dropped {det_dropped} door/lock/key/UI/debug status prompts (remaining={len(kept_lines)}).")
        for ex in dropped_examples[:8]:
            print(f"  - {ex}")

    want_banks = {b.strip().upper() for b in args.bank.split(",") if b.strip()} if args.bank else None
    groups: dict[str, list[dict]] = {}
    for line in script["lines"]:
        gkey = "PHONE" if line.get("source") == "phone" else (line.get("bank") or "MISC").upper()
        if want_banks and gkey not in want_banks:
            continue
        groups.setdefault(gkey, []).append(line)

    # Build windows needing direction (or unprefixed Narrator speaker verification!)
    windows: list[tuple[str, list[dict], dict]] = []
    for gkey, glines in groups.items():
        for start in range(0, len(glines), args.window):
            end = min(len(glines), start + args.window)
            target_slice = glines[start:end]
            needs_work = args.force or any(
                (not x.get("scene_style")) or (x.get("raw_speaker") == "Narrator" and x.get("character") == "Narrator" and not x.get("speaker_checked"))
                for x in target_slice
            )
            if not needs_work:
                continue
            ctx_before = glines[max(0, start - args.context) : start]
            ctx_after = glines[end : min(len(glines), end + args.context)]
            wkey = f"{gkey}_{start:04d}_{end:04d}"
            user_text = format_window_prompt(ctx_before, target_slice, ctx_after, f"Bank {gkey}")
            req_body = build_generate_request(user_text, sys_prompt)
            windows.append((wkey, target_slice, req_body))

    print(f"[director] {len(windows)} screenplay window(s) need direction across {len(groups)} group(s).")
    if not windows:
        return

    work_dir = args.script.parent / ".director_batch"
    work_dir.mkdir(parents=True, exist_ok=True)
    in_jsonl = work_dir / "director_in.jsonl"

    if args.batch or args.prep_only:
        with in_jsonl.open("w", encoding="utf-8") as fh:
            for wkey, _, req_body in windows:
                fh.write(json.dumps({"key": wkey, "request": req_body}, ensure_ascii=False) + "\n")
        print(f"[batch] Wrote {len(windows)} window requests to {in_jsonl} ({in_jsonl.stat().st_size / 1024:.1f} KB)")
        if args.prep_only:
            return

        api_key = _load_env_key("GEMINI_API_KEY", "GOOGLE_API_KEY")
        if not api_key:
            raise SystemExit("No GEMINI_API_KEY found.")
        in_file = upload_jsonl_file(in_jsonl, "pe1-voice-director", api_key)
        op = create_batch_job(in_file, "pe1-voice-director", args.model, api_key)
        batch_name = op.get("name", "")
        print(f"[batch] Submitted {batch_name} ({len(windows)} windows on {args.model}); polling every 15s...")
        t0 = time.monotonic()
        while True:
            op = get_batch_status(batch_name, api_key)
            state, stats, resp_file = parse_job_state(op)
            print(f"  [{time.monotonic() - t0:5.0f}s] state={state} stats={stats}")
            if state in TERMINAL_STATES:
                break
            time.sleep(15)
        if state not in SUCCEEDED_STATES:
            raise SystemExit(f"[batch] Director batch failed with {state}: {op.get('error')}")

        out_jsonl = work_dir / "director_out.jsonl"
        download_file_streaming(resp_file, out_jsonl, api_key)
        delete_remote_file(in_file, api_key)

        all_results: dict[str, dict] = {}
        for raw in out_jsonl.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            rec = json.loads(raw)
            if rec.get("error"):
                print(f"  [warn] Window {rec.get('key')} error: {rec['error']}")
                continue
            all_results.update(parse_directions_from_response(rec["response"]))

        llm_dropped = 0
        reattributed = 0
        directed = 0
        final_lines: list[dict] = []
        for line in script["lines"]:
            rec = all_results.get(line["id"])
            if rec:
                old_spk = line["character"]
                keep = apply_direction_to_line(line, rec, char_cfg)
                if not keep:
                    llm_dropped += 1
                    print(f"  [llm-drop] {line['id']}: {line['text']!r}")
                    continue
                if line["character"] != old_spk:
                    reattributed += 1
                    print(f"  [speaker] {line['id']}: {old_spk} -> {line['character']} ({line['text'][:48]!r})")
                if line.get("raw_speaker") == "Narrator":
                    line["speaker_checked"] = True
                directed += 1
            final_lines.append(line)

        script["lines"] = final_lines
        tmp = args.script.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(args.script)
        out_jsonl.unlink(missing_ok=True)
        print(f"[done] Directed={directed}, Re-attributed={reattributed}, LLM-dropped={llm_dropped}, Final script lines={len(final_lines)}")
        return

    # Live sequential fallback
    api_key = _load_env_key("GEMINI_API_KEY", "GOOGLE_API_KEY")
    if not api_key:
        raise SystemExit("No GEMINI_API_KEY found.")
    dropped_ids: set[str] = set()
    reattributed = 0
    directed = 0
    for idx, (wkey, target_slice, req_body) in enumerate(windows, 1):
        got = call_director_live(req_body, args.model, api_key)
        for line in target_slice:
            rec = got.get(line["id"])
            if not rec:
                continue
            old_spk = line["character"]
            if not apply_direction_to_line(line, rec, char_cfg):
                dropped_ids.add(line["id"])
                continue
            if line["character"] != old_spk:
                reattributed += 1
            if line.get("raw_speaker") == "Narrator":
                line["speaker_checked"] = True
            directed += 1
        print(f"  [{idx}/{len(windows)}] {wkey}: applied {len(got)} directions")
    if dropped_ids:
        script["lines"] = [x for x in script["lines"] if x["id"] not in dropped_ids]
    tmp = args.script.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(args.script)
    print(f"[done] Directed={directed}, Re-attributed={reattributed}, Dropped={len(dropped_ids)}, Final lines={len(script['lines'])}")


if __name__ == "__main__":
    main()
