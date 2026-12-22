"""Extract character dialogue and PE Phone Calls into a structured voice-pack script.

Reads either:
  - Previously extracted localization JSON (--extracted <dir> containing strings.json & banks.json), OR
  - Original Parasite Eve USA disc images (--disc1 <path> [--disc2 <path>]) via localization/extract_text.py.

Also parses built-in Phone Calls from mods/pe_phone/calls/pe1/*.txt.

Outputs:
  - voice_script.json: every spoken line with its exact runtime clip path, speaker,
    canonical character profile, cleaned TTS text, emotion/delivery hint, and audio FX tag.
  - voice_script.csv: spreadsheet-friendly view for auditing or tweaking character lines.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent

SPEAKER_RE = re.compile(r"^(\{name\}|[A-Z][A-Za-z0-9 .'\-]{0,24}):\s*(.*)$", re.S)

# Prefixes that look like "Name: ..." but are UI cards/signs rather than spoken dialogue.
EXCLUDED_SPEAKERS = {
    "Name",
    "Autopsy Room",
    "Note",
    "Warning",
    "Caution",
    "Memo",
    "Notice",
    "Floor",
    "Room",
}

# Carnegie Hall opening opera stage lines & Melissa's diary have no "Speaker:" prefix
# in the script; assign their canonical roles explicitly.
UNPREFIXED_DIALOGUE_OVERRIDES: dict[str, tuple[str, str]] = {
    "dlg/M001/022": ("King", "hall"),
    "dlg/M001/023": ("King", "hall"),
    "dlg/M001/025": ("Prince", "hall"),
    "dlg/M001/027": ("King", "hall"),
    "dlg/M001/028": ("King", "hall"),
    "dlg/M001/030": ("Prince", "hall"),
    "dlg/M001/031": ("Prince", "hall"),
    # Melissa's Carnegie Hall dressing-room diary entries
    "dlg/M001/100": ("Melissa", "none"),
    "dlg/M001/101": ("Melissa", "none"),
    "dlg/M001/102": ("Melissa", "none"),
    "dlg/M001/103": ("Melissa", "none"),
    "dlg/M001/104": ("Melissa", "none"),
    "dlg/M001/105": ("Melissa", "none"),
    "dlg/M001/106": ("Melissa", "none"),
    "dlg/M001/107": ("Melissa", "none"),
}

# Pure UI / inventory / debug / floor-picker lines that should never be spoken as
# environmental inspection narration.
SKIP_ENVIRONMENTAL_RE = re.compile(
    r"^("
    r"Kiss me\.\.\.\s*Son of God\.?|"
    r"(?:Found|Got|Picked up|Received|Used|Discarded|Put|Take|Leave)\s+\".*\"\.?|"
    r"Drop an item here\?|"
    r"Your inventory is full\.?|"
    r"Will you replace an item\?|"
    r"Put item in treasure box\?|"
    r"Will you save your progress\?|"
    r"Will you watch this event\?|"
    r"Save your progress\?|"
    r"Would you like to exchange items\?|"
    r"Prize Exchange Machine.*|"
    r".*\bTrading Card$|"
    r"FMV\s+\d+.*|"
    r"Battle\s+VS\s+.*|"
    r"Menu processed!!|"
    r"TEST\d*|"
    r"ENEMY\s+.*|"
    r"(?:on|off)\s+\d+|"
    r"\d+(?:st|nd|rd|th)\s+floor|"
    r"Next Audition.*|"
    r"ItemItem|"
    r"Name:\s+Aya Brea.*|"
    r"There are \d+ targets!"
    r")$",
    re.I,
)

DEBUG_ONLY_ROOMS = {"M360", "M347"}


def load_characters(path: Path) -> tuple[dict, dict[str, str]]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    alias_map: dict[str, str] = {}
    for canonical, prof in cfg["characters"].items():
        alias_map[canonical.lower()] = canonical
        for al in prof.get("aliases", []):
            alias_map[al.lower()] = canonical
    return cfg, alias_map


def resolve_character(raw_speaker: str, alias_map: dict[str, str]) -> str:
    s = raw_speaker.strip()
    if s.lower() in alias_map:
        return alias_map[s.lower()]
    # Normalize "pe_phone" lowercase snake_case keys like "chief_baker"
    norm = s.replace("_", " ").lower()
    if norm in alias_map:
        return alias_map[norm]
    return s


def clean_spoken_text(raw: str, player_name: str = "Aya") -> str:
    """Convert Parasite Eve game markup into clean, natural text for TTS."""
    s = raw
    # Strip any trailing interactive choice block ({choice N} ... options)
    if "{choice " in s:
        s = s.split("{choice ", 1)[0]
    # Replace player name placeholder
    s = s.replace("{name}", player_name)
    # Convert line breaks into spaces; keep intentional pauses
    s = s.replace("{br}", " ")
    s = s.replace("{pause}", " ... ")
    s = s.replace("{end2}", "")
    s = s.replace("{red}", "").replace("{/red}", "")
    s = re.sub(r"\{fb07 [0-9A-Fa-f]{2}\}", "", s)
    s = re.sub(r"\{sym \d+\}", "", s)
    s = re.sub(r"\{num\}", "some", s)
    s = re.sub(r"\{[^}]+\}", "", s)
    # Remove leading/trailing quotes only if wrapped oddly, collapse whitespace
    s = re.sub(r"\s+", " ", s).strip()
    # Clean stray spacing around punctuation
    s = re.sub(r"\s+([,!?\.])", r"\1", s)
    return s


def infer_emotion(text: str) -> str:
    """Infer a lightweight delivery hint for TTS speed & style prompt modulation."""
    t = text.strip()
    if not t:
        return "neutral"
    exclam = t.count("!")
    quest = t.count("?")
    ellipses = t.count("...")
    upper_words = len(re.findall(r"\b[A-Z]{3,}\b", t))
    if exclam >= 2 or (exclam >= 1 and upper_words >= 1):
        return "urgent_shouting"
    if exclam >= 1 and quest >= 1:
        return "shocked_questioning"
    if exclam >= 1:
        return "urgent"
    if quest >= 1:
        return "questioning"
    if ellipses >= 2 or t.startswith("..."):
        return "hesitant"
    return "neutral"


def extract_game_dialogue(
    strings_json: Path,
    banks_json: Path,
    char_cfg: dict,
    alias_map: dict[str, str],
    include_environmental: bool = True,
) -> tuple[list[dict], dict[str, str]]:
    player_name = char_cfg.get("default_player_name", "Aya")
    rows = json.loads(strings_json.read_text(encoding="utf-8"))
    banks_list = json.loads(banks_json.read_text(encoding="utf-8"))
    banks_crc_map = {b["crc32"].lower(): b["key"] for b in banks_list}

    lines: list[dict] = []
    for row in rows:
        key = row["key"]
        if not key.startswith("dlg/"):
            continue
        _, bank_key, page_str = key.split("/")
        page_id = int(page_str)
        raw_text = row["text"]
        rooms = row.get("rooms", [])

        # Skip debug-only rooms completely
        if rooms and all(rm in DEBUG_ONLY_ROOMS for rm in rooms):
            continue
        # Skip bare City Map place title cards (MAP/000..010), keep intro/ending narration (MAP/011..014)
        if bank_key == "MAP" and page_id <= 10:
            continue

        segments = raw_text.split("{wait}")
        current_raw_speaker: str | None = None
        override = UNPREFIXED_DIALOGUE_OVERRIDES.get(key)

        for seg_idx, seg in enumerate(segments):
            seg_stripped = seg.strip()
            if not seg_stripped:
                continue

            fx_override = None
            source_kind = "dialogue"
            m = SPEAKER_RE.match(seg_stripped)
            if m:
                cand = m.group(1).strip()
                body = m.group(2)
                if cand in EXCLUDED_SPEAKERS:
                    if cand == "Autopsy Room" and include_environmental:
                        current_raw_speaker = "Narrator"
                        body = seg_stripped
                        source_kind = "environmental"
                    else:
                        if seg_idx == 0:
                            break
                        continue
                else:
                    current_raw_speaker = cand
            elif seg_idx == 0 and override:
                current_raw_speaker, fx_override = override
                body = seg_stripped
            elif current_raw_speaker is not None:
                body = seg_stripped
                if current_raw_speaker == "Narrator":
                    source_kind = "environmental"
            elif include_environmental:
                # Environmental inspection, Aya's inner thoughts, and story narration!
                current_raw_speaker = "Narrator"
                body = seg_stripped
                source_kind = "environmental"
            else:
                continue

            # Detect PS1 auto-timed cutscene box duration ({fb07 XX} at 30 Hz field tick rate)
            fb07_hex = re.findall(r"\{fb07 ([0-9A-Fa-f]{2})\}", body)
            timed_sec = round(sum(int(h, 16) for h in fb07_hex) / 30.0, 2) if fb07_hex else None

            spoken = clean_spoken_text(body, player_name=player_name)
            if not spoken or not re.search(r"[A-Za-z]{2,}", spoken):
                continue
            if source_kind == "environmental" and SKIP_ENVIRONMENTAL_RE.match(spoken):
                continue

            canonical = resolve_character(current_raw_speaker, alias_map)
            prof = char_cfg["characters"].get(canonical, char_cfg["fallback"])
            fx = fx_override or prof.get("fx", "none")

            lines.append({
                "id": f"dlg/{bank_key}/{page_id:03d}_{seg_idx:02d}",
                "source": source_kind,
                "clip_path": f"clips/dlg/{bank_key}/{page_id:03d}_{seg_idx:02d}.wav",
                "bank": bank_key,
                "page": page_id,
                "segment": seg_idx,
                "rooms": rooms[:6],
                "raw_speaker": current_raw_speaker,
                "character": canonical,
                "personality_type": prof.get("personality_type", ""),
                "text": spoken,
                "emotion": infer_emotion(spoken),
                "fx": fx,
                **({"timed_sec": timed_sec} if timed_sec else {}),
            })

    return lines, banks_crc_map


def parse_phone_calls(
    calls_dir: Path,
    char_cfg: dict,
    alias_map: dict[str, str],
) -> list[dict]:
    """Parse mods/pe_phone/calls/pe1/*.txt into spoken Phone Calls lines."""
    player_name = char_cfg.get("default_player_name", "Aya")
    lines: list[dict] = []
    if not calls_dir.exists():
        return lines

    pack_name = calls_dir.name  # "pe1"
    for txt in sorted(calls_dir.glob("*.txt")):
        if txt.name in ("pack.txt", "places.txt"):
            continue
        cur_call: str | None = None
        cur_caller: str = "Caller"
        line_idx = 0
        for raw_line in txt.read_text(encoding="utf-8").splitlines():
            s = raw_line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("[") and s.endswith("]"):
                sec = s[1:-1].strip()
                if sec in ("defaults", f"pack {pack_name}") or sec.startswith("pack ") or sec.startswith("pool "):
                    cur_call = None
                else:
                    cur_call = sec if "/" in sec else f"{pack_name}/{sec}"
                    cur_caller = "Caller"
                    line_idx = 0
                continue
            if cur_call is None:
                continue
            if s.startswith("caller =") or s.startswith("caller="):
                cur_caller = s.split("=", 1)[1].strip()
                continue
            if s.startswith("them:") or s.startswith("aya:"):
                is_aya = s.startswith("aya:")
                body = s.split(":", 1)[1].strip()
                spoken = clean_spoken_text(body, player_name=player_name)
                raw_spk = "Aya" if is_aya else cur_caller
                canonical = resolve_character(raw_spk, alias_map)
                if spoken and re.search(r"[A-Za-z0-9]", spoken):
                    lines.append({
                        "id": f"phone/{cur_call}/{line_idx:02d}",
                        "source": "phone",
                        "clip_path": f"clips/phone/{cur_call}/{line_idx:02d}.wav",
                        "call_key": cur_call,
                        "line_index": line_idx,
                        "raw_speaker": raw_spk,
                        "character": canonical,
                        "text": spoken,
                        "emotion": infer_emotion(spoken),
                        # Callers sound like they are on the telephone; Aya is speaking in the room
                        "fx": "none" if is_aya else "phone",
                    })
                line_idx += 1
    return lines


def run_disc_extraction(discs: list[str], out_dir: Path) -> Path:
    extract_script = REPO_ROOT / "localization" / "extract_text.py"
    if not extract_script.exists():
        raise FileNotFoundError(f"Could not find {extract_script}")
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-I", str(extract_script), *discs, "--out", str(out_dir)]
    print(f"[extract] Running: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)
    return out_dir


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--extracted", type=Path, help="Folder containing strings.json and banks.json")
    ap.add_argument("--disc", nargs="+", help="Original Parasite Eve USA disc image(s) (.cue/.bin/.chd)")
    ap.add_argument("--calls-dir", type=Path, default=REPO_ROOT / "mods" / "pe_phone" / "calls" / "pe1")
    ap.add_argument("--characters", type=Path, default=HERE / "characters.json")
    ap.add_argument("--out", type=Path, required=True, help="Output directory for voice_script.json & CSV")
    ap.add_argument("--no-phone", action="store_true", help="Skip PE Phone Calls lines")
    ap.add_argument("--no-environmental", action="store_true", help="Skip environmental inspection / narrator lines")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    extracted_dir = args.extracted
    if extracted_dir is None:
        if not args.disc:
            ap.error("Provide either --extracted <dir> or --disc <disc1.cue> [disc2.cue]")
        extracted_dir = run_disc_extraction(args.disc, args.out / "raw_text")

    char_cfg, alias_map = load_characters(args.characters)
    dlg_lines, banks_crc = extract_game_dialogue(
        extracted_dir / "strings.json",
        extracted_dir / "banks.json",
        char_cfg,
        alias_map,
        include_environmental=not args.no_environmental,
    )
    phone_lines = [] if args.no_phone else parse_phone_calls(args.calls_dir, char_cfg, alias_map)
    all_lines = dlg_lines + phone_lines

    env_count = sum(1 for x in dlg_lines if x["source"] == "environmental")
    spoken_count = len(dlg_lines) - env_count
    out_payload = {
        "format": 1,
        "game": "pe1",
        "language": "en",
        "banks": banks_crc,
        "stats": {
            "total_lines": len(all_lines),
            "dialogue_lines": spoken_count,
            "environmental_lines": env_count,
            "phone_lines": len(phone_lines),
            "unique_characters": len({x["character"] for x in all_lines}),
        },
        "lines": all_lines,
    }
    json_path = args.out / "voice_script.json"
    json_path.write_text(json.dumps(out_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    csv_path = args.out / "voice_script.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "source", "clip_path", "character", "raw_speaker", "emotion", "fx", "text"])
        for row in all_lines:
            w.writerow([
                row["id"], row["source"], row["clip_path"], row["character"],
                row["raw_speaker"], row["emotion"], row["fx"], row["text"],
            ])

    counts = Counter(x["character"] for x in all_lines)
    print(f"Extracted {spoken_count} dialogue + {env_count} environmental/narrator + {len(phone_lines)} phone = {len(all_lines)} total")
    print(f"Unique characters: {len(counts)} | Top 12: {counts.most_common(12)}")
    print(f"Wrote {json_path} and {csv_path}")


if __name__ == "__main__":
    main()
