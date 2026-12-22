"""Gemini Batch API runner for building full Parasite Eve AI voice packs.

Uses the Gemini Developer API Batch endpoint:
  POST /v1beta/models/gemini-3.8-flash-tts:batchGenerateContent

Why Batch API?
  - Bypasses the Tier-1 live 100 RPD quota for gemini-3.8-flash-tts.
  - 50% Batch discount (~$0.90-$1.15 for all 2,330 Parasite Eve lines).
  - Resumable chunked submission & incremental WAV extraction with full cache
    compatibility with build_pack.py (.build_cache.json).

Typical workflow:
  1) Seed from an existing sample pack (reuses already-generated clips):
     python gemini_batch.py seed --script voice_script.json --from-dir sample/pe1-ai-gemini --out full --pack-id pe1-ai-gemini
  2) Smoke-test 2 lines end-to-end:
     python gemini_batch.py smoke --script voice_script.json --out full --pack-id pe1-ai-gemini --count 2
  3) Submit all remaining lines in chunks and collect as they finish:
     python gemini_batch.py submit --script voice_script.json --out full --pack-id pe1-ai-gemini --chunk-size 450
     python gemini_batch.py collect --script voice_script.json --out full --pack-id pe1-ai-gemini --wait
  4) Package into .pevoice and install:
     python gemini_batch.py package --script voice_script.json --out full --pack-id pe1-ai-gemini --pack-name "Parasite Eve AI Voices (Gemini 3.8)" --install-to "C:\\Recomp Library\\parasite-eve-pc\\voices"
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from audio_fx import apply_fx, encode_wav, read_wav_bytes  # noqa: E402
from build_pack import line_signature, resolve_profile  # noqa: E402
from extract_dialogue import load_characters  # noqa: E402
from tts_backends import _load_env_key  # noqa: E402

API_ROOT = "https://generativelanguage.googleapis.com"
DEFAULT_MODEL = "gemini-3.8-flash-tts"

EMOTION_MAP = {
    "urgent_shouting": "urgently and loudly",
    "shocked_questioning": "with startled disbelief",
    "urgent": "with tense urgency",
    "questioning": "with questioning inflection",
    "hesitant": "hesitantly with natural pauses",
    "neutral": "naturally in character",
}

SUCCEEDED_STATES = {"JOB_STATE_SUCCEEDED", "BATCH_STATE_SUCCEEDED"}
FAILED_STATES = {
    "JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED",
    "BATCH_STATE_FAILED", "BATCH_STATE_CANCELLED", "BATCH_STATE_EXPIRED",
}
TERMINAL_STATES = SUCCEEDED_STATES | FAILED_STATES
ACTIVE_STATES = {
    "JOB_STATE_PENDING", "JOB_STATE_RUNNING", "JOB_STATE_UNSPECIFIED",
    "BATCH_STATE_PENDING", "BATCH_STATE_RUNNING", "BATCH_STATE_UNSPECIFIED",
}


def get_api_key() -> str:
    key = _load_env_key("GEMINI_API_KEY", "GOOGLE_API_KEY")
    if not key:
        raise RuntimeError(
            "No Gemini API key found. Set GEMINI_API_KEY or place GEMINI_API_KEY=... in "
            "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\pe-voice-pack\\.env"
        )
    return key


def build_style(profile: dict, emotion: str, scene_style: str = "") -> str:
    persona = (
        profile.get("resolved_style")
        or profile.get("personality")
        or "natural video-game voice actor"
    ).rstrip(".")
    timed_sec = profile.get("timed_sec")
    pacing = (
        f"; brisk crisp pacing with no long pauses to fit within {timed_sec:.1f} seconds"
        if timed_sec
        else ""
    )
    if scene_style:
        return f"{persona}; {scene_style.rstrip('.')}{pacing}"
    mood = EMOTION_MAP.get(emotion, "naturally in character")
    return f"{persona}; delivered {mood}{pacing}"


def build_batch_jsonl_line(line: dict, profile: dict) -> dict:
    """Build a single GenerateContent batch JSONL entry for gemini-3.8-flash-tts."""
    style = build_style(profile, line.get("emotion", "neutral"), line.get("scene_style", ""))
    voice_name = profile.get("gemini_voice", "Kore")
    if voice_name.startswith(("voice_", "voicekey_")) or "-" in voice_name:
        voice_cfg = {"voice": voice_name}
    else:
        voice_cfg = {"prebuiltVoiceConfig": {"voiceName": voice_name}}
    return {
        "key": line["clip_path"],
        "request": {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": line["text"],
                            "speechMetadata": {
                                "style": style,
                            },
                        }
                    ],
                }
            ],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": voice_cfg,
                },
            },
        },
    }


def api_json(
    method: str,
    url: str,
    api_key: str,
    body: dict | None = None,
    timeout: int = 120,
) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"x-goog-api-key": api_key}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:800]
        raise RuntimeError(f"HTTP {err.code} on {method} {url}: {detail}") from err


def upload_jsonl_file(jsonl_path: Path, display_name: str, api_key: str) -> str:
    """Upload a JSONL file via Gemini Files API resumable upload and return file name (files/...)."""
    file_bytes = jsonl_path.read_bytes()
    num_bytes = len(file_bytes)
    start_body = json.dumps({"file": {"display_name": display_name}}).encode("utf-8")
    start_req = urllib.request.Request(
        f"{API_ROOT}/upload/v1beta/files",
        data=start_body,
        headers={
            "x-goog-api-key": api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(num_bytes),
            "X-Goog-Upload-Header-Content-Type": "application/jsonl",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(start_req, timeout=60) as resp:
            upload_url = resp.headers.get("X-Goog-Upload-URL") or resp.headers.get("x-goog-upload-url")
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:800]
        raise RuntimeError(f"HTTP {err.code} starting file upload: {detail}") from err

    if not upload_url:
        raise RuntimeError("Files API resumable start did not return X-Goog-Upload-URL header.")

    up_req = urllib.request.Request(
        upload_url,
        data=file_bytes,
        headers={
            "Content-Length": str(num_bytes),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(up_req, timeout=180) as resp:
            info = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:800]
        raise RuntimeError(f"HTTP {err.code} uploading file bytes: {detail}") from err

    file_obj = info.get("file", info)
    file_name = file_obj.get("name", "")
    if not file_name:
        raise RuntimeError(f"Unexpected Files API upload response: {str(info)[:400]}")
    return file_name


def delete_remote_file(file_name: str, api_key: str) -> None:
    if not file_name:
        return
    try:
        api_json("DELETE", f"{API_ROOT}/v1beta/{file_name}", api_key, timeout=30)
    except Exception:
        pass


def create_batch_job(file_name: str, display_name: str, model: str, api_key: str) -> dict:
    url = f"{API_ROOT}/v1beta/models/{model}:batchGenerateContent"
    payload = {
        "batch": {
            "display_name": display_name,
            "input_config": {
                "file_name": file_name,
            },
        }
    }
    return api_json("POST", url, api_key, body=payload, timeout=120)


def create_designed_voice(
    display_name: str,
    prompt: str,
    gender: str,
    language_code: str,
    model: str,
    api_key: str,
) -> dict:
    payload = {
        "store": True,
        "voice": {
            "model": model,
            "type": "prompted",
            "display_name": display_name,
            "gender": gender,
            "language_code": language_code,
            "prompted": {
                "input": prompt,
            },
        },
    }
    return api_json("POST", f"{API_ROOT}/v1beta/voices", api_key, body=payload, timeout=120)


def list_voices(api_key: str, query: str = "") -> dict:
    url = f"{API_ROOT}/v1beta/voices" + (f"?{query}" if query else "")
    return api_json("GET", url, api_key, timeout=60)


def list_batches(api_key: str) -> dict:
    return api_json("GET", f"{API_ROOT}/v1beta/batches?pageSize=20", api_key, timeout=60)


def get_batch_status(batch_name: str, api_key: str) -> dict:
    return api_json("GET", f"{API_ROOT}/v1beta/{batch_name}", api_key, timeout=60)


def download_file_streaming(file_name: str, dest: Path, api_key: str) -> int:
    url = f"{API_ROOT}/download/v1beta/{file_name}:download?alt=media"
    req = urllib.request.Request(url, headers={"x-goog-api-key": api_key}, method="GET")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=600) as resp, tmp.open("wb") as out:
            while True:
                buf = resp.read(1024 * 512)
                if not buf:
                    break
                out.write(buf)
                total += len(buf)
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:800]
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"HTTP {err.code} downloading {file_name}: {detail}") from err
    tmp.replace(dest)
    return total


def extract_audio_from_response(resp_obj: dict) -> tuple[np.ndarray, int]:
    """Decode audio from a GenerateContentResponse dict."""
    candidates = resp_obj.get("candidates") or []
    for cand in candidates:
        content = cand.get("content") or {}
        for part in content.get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and inline.get("data"):
                raw = base64.b64decode(inline["data"])
                mime = (inline.get("mimeType") or inline.get("mime_type") or "").lower()
                if "wav" in mime or raw[:4] == b"RIFF":
                    return read_wav_bytes(raw)
                pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                return pcm, 24000
    raise RuntimeError(f"Response contained no audio inlineData: {str(resp_obj)[:300]}")


def load_context(script_path: Path, chars_path: Path, out_dir: Path, pack_id: str):
    script = json.loads(script_path.read_text(encoding="utf-8"))
    char_cfg, _ = load_characters(chars_path)
    pack_dir = out_dir / pack_id
    pack_dir.mkdir(parents=True, exist_ok=True)
    work_dir = pack_dir / ".batch_work"
    work_dir.mkdir(parents=True, exist_ok=True)
    cache_path = pack_dir / ".build_cache.json"
    state_path = pack_dir / ".batch_state.json"
    cache: dict[str, str] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    state: dict = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"chunks": []}
    return script, char_cfg, pack_dir, work_dir, cache_path, cache, state_path, state


def save_json(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    tmp.replace(path)


def line_profile_and_sig(line: dict, char_cfg: dict, codec: str = "pcm16") -> tuple[dict, str]:
    profile = resolve_profile(char_cfg, line["character"])
    if line.get("timed_sec"):
        profile["timed_sec"] = line["timed_sec"]
    sig = line_signature(line, profile, "gemini", codec)
    return profile, sig


def find_uncached_lines(script: dict, char_cfg: dict, pack_dir: Path, cache: dict[str, str], codec: str = "pcm16") -> list[dict]:
    todo = []
    for line in script["lines"]:
        rel = line["clip_path"]
        _, sig = line_profile_and_sig(line, char_cfg, codec)
        if (pack_dir / rel).exists() and cache.get(rel) == sig:
            continue
        todo.append(line)
    return todo


def cmd_seed(args) -> None:
    script, char_cfg, pack_dir, _, cache_path, cache, _, _ = load_context(
        args.script, args.characters, args.out, args.pack_id
    )
    src_dir = args.from_dir
    if not src_dir.is_dir():
        raise SystemExit(f"Source directory not found: {src_dir}")

    src_cache_path = src_dir / ".build_cache.json"
    src_cache = json.loads(src_cache_path.read_text(encoding="utf-8")) if src_cache_path.exists() else {}

    copied = 0
    already = 0
    skipped_invalid = 0
    for line in script["lines"]:
        rel = line["clip_path"]
        src_wav = src_dir / rel
        if not src_wav.is_file():
            continue
        _, sig = line_profile_and_sig(line, char_cfg, args.codec)
        dst_wav = pack_dir / rel
        if dst_wav.is_file() and cache.get(rel) == sig:
            already += 1
            continue
        # Validate WAV header (RIFF PCM16) before reusing
        head = src_wav.read_bytes()[:12]
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            skipped_invalid += 1
            continue
        # Only skip if src_cache explicitly has a different non-empty signature and --strict is set
        if args.strict and rel in src_cache and src_cache[rel] != sig:
            skipped_invalid += 1
            continue
        dst_wav.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_wav, dst_wav)
        cache[rel] = sig
        copied += 1

    save_json(cache_path, cache)
    remaining = len(find_uncached_lines(script, char_cfg, pack_dir, cache, args.codec))
    print(f"[seed] Copied {copied} valid Gemini WAVs (already={already}, skipped={skipped_invalid}). Remaining uncached: {remaining}/{len(script['lines'])}")


def ingest_output_jsonl(
    out_jsonl: Path,
    line_map: dict[str, dict],
    char_cfg: dict,
    pack_dir: Path,
    cache: dict[str, str],
    codec: str = "pcm16",
) -> tuple[int, int, list[dict]]:
    ok = 0
    failed = 0
    errors: list[dict] = []
    with out_jsonl.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            rec = json.loads(raw_line)
            key = rec.get("key") or ""
            line = line_map.get(key)
            if not line:
                continue
            if rec.get("error"):
                failed += 1
                errors.append({"key": key, "id": line["id"], "error": rec["error"]})
                continue
            resp_obj = rec.get("response")
            if not isinstance(resp_obj, dict):
                failed += 1
                errors.append({"key": key, "id": line["id"], "error": "Missing response object"})
                continue
            try:
                samples, sr = extract_audio_from_response(resp_obj)
                profile, sig = line_profile_and_sig(line, char_cfg, codec)
                processed = apply_fx(
                    samples,
                    sr,
                    fx=line.get("fx", profile.get("fx", "none")),
                    pitch_semitones=float(profile.get("pitch_semitones", 0.0)),
                    max_duration_sec=line.get("timed_sec"),
                )
                wav_bytes = encode_wav(processed, sr, codec=codec)
                dst = pack_dir / key
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(wav_bytes)
                cache[key] = sig
                ok += 1
            except Exception as exc:
                failed += 1
                errors.append({"key": key, "id": line["id"], "error": str(exc)[:300]})
    return ok, failed, errors


def parse_job_state(op: dict) -> tuple[str, dict, str]:
    meta = op.get("metadata") or {}
    state = meta.get("state") or op.get("state") or "BATCH_STATE_UNSPECIFIED"
    stats = meta.get("batchStats") or op.get("batchStats") or {}
    resp = op.get("response") or op.get("output") or {}
    resp_file = resp.get("responsesFile") or resp.get("responses_file") or ""
    if op.get("done") is True and state not in TERMINAL_STATES:
        state = "BATCH_STATE_FAILED" if op.get("error") else "BATCH_STATE_SUCCEEDED"
    return state, stats, resp_file


def submit_chunk_record(chunk: dict, work_dir: Path, model: str, api_key: str) -> bool:
    """Upload JSONL and submit batch job for a chunk record. Returns True if submitted."""
    jsonl_path = Path(chunk["jsonl_path"])
    if not chunk.get("input_file"):
        print(f"[upload] Uploading {jsonl_path.name} ({jsonl_path.stat().st_size / 1024:.1f} KB)...")
        chunk["input_file"] = upload_jsonl_file(jsonl_path, chunk["chunk_id"], api_key)
    print(f"[submit] Submitting batch {chunk['chunk_id']} ({chunk['count']} lines, file={chunk['input_file']})...")
    try:
        op = create_batch_job(chunk["input_file"], chunk["chunk_id"], model, api_key)
    except RuntimeError as exc:
        if "HTTP 429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc):
            print(f"[queue] Deferred {chunk['chunk_id']} due to active quota/token cap: {str(exc)[:220]}")
            chunk["status"] = "queued_local"
            return False
        raise
    batch_name = op.get("name", "")
    state, stats, _ = parse_job_state(op)
    chunk["batch_name"] = batch_name
    chunk["status"] = state
    chunk["stats"] = stats
    chunk["submitted_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    print(f"[submit] Created {batch_name} (state={state})")
    return True


def cmd_smoke(args) -> None:
    api_key = get_api_key()
    script, char_cfg, pack_dir, work_dir, cache_path, cache, _, _ = load_context(
        args.script, args.characters, args.out, args.pack_id
    )
    todo = find_uncached_lines(script, char_cfg, pack_dir, cache, args.codec)
    if not todo:
        print("[smoke] All lines are already cached!")
        return
    sample = todo[: args.count]
    line_map = {x["clip_path"]: x for x in sample}
    jsonl_path = work_dir / "smoke_in.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for line in sample:
            prof, _ = line_profile_and_sig(line, char_cfg, args.codec)
            fh.write(json.dumps(build_batch_jsonl_line(line, prof), ensure_ascii=False) + "\n")

    print(f"[smoke] Uploading {len(sample)} lines to Gemini Batch API ({args.model})...")
    in_file = upload_jsonl_file(jsonl_path, "pe1-voices-smoke", api_key)
    op = create_batch_job(in_file, "pe1-voices-smoke", args.model, api_key)
    batch_name = op.get("name", "")
    print(f"[smoke] Created batch {batch_name}; polling every {args.poll_interval}s...")

    t0 = time.monotonic()
    while True:
        op = get_batch_status(batch_name, api_key)
        state, stats, resp_file = parse_job_state(op)
        elapsed = time.monotonic() - t0
        print(f"  [{elapsed:5.0f}s] state={state} stats={stats}")
        if state in TERMINAL_STATES:
            break
        time.sleep(args.poll_interval)

    if state not in SUCCEEDED_STATES:
        raise SystemExit(f"[smoke] Batch ended with {state}: {json.dumps(op.get('error', op), indent=2)[:800]}")

    out_jsonl = work_dir / "smoke_out.jsonl"
    nbytes = download_file_streaming(resp_file, out_jsonl, api_key)
    print(f"[smoke] Downloaded {resp_file} ({nbytes / 1024:.1f} KB)")

    ok, failed, errors = ingest_output_jsonl(out_jsonl, line_map, char_cfg, pack_dir, cache, args.codec)
    save_json(cache_path, cache)
    delete_remote_file(in_file, api_key)
    out_jsonl.unlink(missing_ok=True)
    for line in sample:
        p = pack_dir / line["clip_path"]
        if p.exists():
            samples, sr = read_wav_bytes(p.read_bytes())
            print(f"  [ok] {line['clip_path']} ({line['character']}): {len(samples)/sr:.2f}s @ {sr} Hz ({p.stat().st_size/1024:.1f} KB)")
    if errors:
        print(f"[smoke] Errors: {errors}")
    print(f"[smoke] Done: ok={ok}, failed={failed}")


def cmd_submit(args) -> None:
    api_key = get_api_key()
    script, char_cfg, pack_dir, work_dir, cache_path, cache, state_path, state = load_context(
        args.script, args.characters, args.out, args.pack_id
    )

    # Exclude keys already belonging to active/queued chunks
    in_flight_keys: set[str] = set()
    for ch in state.get("chunks", []):
        if ch.get("status") not in ({"collected"} | FAILED_STATES):
            in_flight_keys.update(ch.get("keys", []))

    todo = [
        line for line in find_uncached_lines(script, char_cfg, pack_dir, cache, args.codec)
        if line["clip_path"] not in in_flight_keys
    ]
    if todo:
        chunk_size = max(1, args.chunk_size)
        existing_n = len(state.get("chunks", []))
        new_chunks = []
        for i in range(0, len(todo), chunk_size):
            batch_lines = todo[i : i + chunk_size]
            idx = existing_n + len(new_chunks) + 1
            chunk_id = f"{args.pack_id}-c{idx:02d}"
            jsonl_path = work_dir / f"{chunk_id}_in.jsonl"
            with jsonl_path.open("w", encoding="utf-8") as fh:
                for line in batch_lines:
                    prof, _ = line_profile_and_sig(line, char_cfg, args.codec)
                    fh.write(json.dumps(build_batch_jsonl_line(line, prof), ensure_ascii=False) + "\n")
            rec = {
                "chunk_id": chunk_id,
                "count": len(batch_lines),
                "keys": [x["clip_path"] for x in batch_lines],
                "jsonl_path": str(jsonl_path),
                "input_file": "",
                "batch_name": "",
                "status": "queued_local",
                "stats": {},
            }
            state["chunks"].append(rec)
            new_chunks.append(rec)

        save_json(state_path, state)
        print(f"[submit] Prepared {len(new_chunks)} chunk(s) covering {len(todo)} uncached lines.")
    else:
        print(f"[submit] No new uncached lines to chunk (in_flight={len(in_flight_keys)}); submitting any queued chunks...")

    active_count = sum(
        1 for c in state["chunks"] if c.get("status") in ACTIVE_STATES and c.get("batch_name")
    )
    for rec in state["chunks"]:
        if rec.get("status") != "queued_local":
            continue
        if active_count >= args.max_active:
            print(f"[submit] Holding {rec['chunk_id']} locally (max_active={args.max_active}).")
            continue
        if submit_chunk_record(rec, work_dir, args.model, api_key):
            active_count += 1
        save_json(state_path, state)


def cmd_status(args) -> None:
    api_key = get_api_key()
    script, char_cfg, pack_dir, _, _, cache, state_path, state = load_context(
        args.script, args.characters, args.out, args.pack_id
    )
    total_lines = len(script["lines"])
    remaining = len(find_uncached_lines(script, char_cfg, pack_dir, cache, args.codec))
    print(f"[status] Cached clips: {total_lines - remaining}/{total_lines} (remaining={remaining})")
    for ch in state.get("chunks", []):
        if ch.get("batch_name") and ch.get("status") not in ({"collected"} | FAILED_STATES):
            op = get_batch_status(ch["batch_name"], api_key)
            st, stats, _ = parse_job_state(op)
            ch["status"] = st
            ch["stats"] = stats
        print(f"  {ch['chunk_id']:<20} lines={ch['count']:<4} state={ch['status']:<20} batch={ch.get('batch_name', '-')} stats={ch.get('stats', {})}")
    save_json(state_path, state)


def cmd_collect(args) -> None:
    api_key = get_api_key()
    script, char_cfg, pack_dir, work_dir, cache_path, cache, state_path, state = load_context(
        args.script, args.characters, args.out, args.pack_id
    )
    line_map = {x["clip_path"]: x for x in script["lines"]}
    t0 = time.monotonic()

    while True:
        active = 0
        queued = 0
        newly_collected = 0

        for ch in state.get("chunks", []):
            st = ch.get("status")
            if st in ({"collected"} | FAILED_STATES):
                continue
            if st == "queued_local":
                queued += 1
                continue
            if not ch.get("batch_name"):
                continue

            op = get_batch_status(ch["batch_name"], api_key)
            st, stats, resp_file = parse_job_state(op)
            ch["status"] = st
            ch["stats"] = stats

            if st in SUCCEEDED_STATES:
                print(f"\n[collect] {ch['chunk_id']} SUCCEEDED! Downloading {resp_file}...")
                out_jsonl = work_dir / f"{ch['chunk_id']}_out.jsonl"
                nbytes = download_file_streaming(resp_file, out_jsonl, api_key)
                print(f"[collect] Downloaded {nbytes / (1024 * 1024):.2f} MB; decoding & applying FX...")
                ok, failed, errors = ingest_output_jsonl(out_jsonl, line_map, char_cfg, pack_dir, cache, args.codec)
                save_json(cache_path, cache)
                ch["status"] = "collected"
                ch["ok"] = ok
                ch["failed"] = failed
                if errors:
                    err_path = work_dir / f"{ch['chunk_id']}_errors.json"
                    save_json(err_path, {"errors": errors})
                    ch["errors_file"] = str(err_path)
                out_jsonl.unlink(missing_ok=True)
                delete_remote_file(ch.get("input_file", ""), api_key)
                newly_collected += 1
                print(f"[collect] {ch['chunk_id']} extracted: ok={ok}, failed={failed}")
                save_json(state_path, state)
            elif st in FAILED_STATES:
                ch["error"] = op.get("error")
                print(f"\n[warn] {ch['chunk_id']} ended with {st}: {op.get('error')}")
                save_json(state_path, state)
            else:
                active += 1

        # Promote locally queued chunks when capacity frees up
        if queued > 0 and active < args.max_active:
            for ch in state.get("chunks", []):
                if ch.get("status") == "queued_local" and active < args.max_active:
                    if submit_chunk_record(ch, work_dir, args.model, api_key):
                        active += 1
                        queued -= 1
                    save_json(state_path, state)

        save_json(state_path, state)
        remaining = len(find_uncached_lines(script, char_cfg, pack_dir, cache, args.codec))
        done_clips = len(script["lines"]) - remaining
        elapsed = time.monotonic() - t0
        summary = ", ".join(
            f"{c['chunk_id'].split('-')[-1]}:{c['status'].replace('JOB_STATE_', '').replace('BATCH_STATE_', '')}"
            for c in state.get("chunks", [])
        )
        print(f"[{elapsed/60:5.1f}m] clips={done_clips}/{len(script['lines'])} active={active} queued={queued} | {summary}", flush=True)

        if active == 0 and queued == 0:
            print(f"[collect] All batch chunks finished! Cached clips: {done_clips}/{len(script['lines'])} (remaining={remaining})")
            break
        if not args.wait:
            break
        if args.max_wait > 0 and elapsed >= args.max_wait:
            print(f"[collect] Reached --max-wait ({args.max_wait}s); {active} active, {queued} queued.")
            break
        time.sleep(args.poll_interval)


def cmd_package(args) -> None:
    script, _, pack_dir, _, cache_path, cache, _, _ = load_context(
        args.script, args.characters, args.out, args.pack_id
    )
    active_rel = {x["clip_path"] for x in script["lines"]}
    pruned = 0
    for wav in list((pack_dir / "clips").rglob("*.wav")) if (pack_dir / "clips").exists() else []:
        rel = wav.relative_to(pack_dir).as_posix()
        if rel not in active_rel:
            wav.unlink(missing_ok=True)
            cache.pop(rel, None)
            pruned += 1
    if pruned:
        save_json(cache_path, cache)
        print(f"[package] Pruned {pruned} removed/dropped prompt WAV(s) from pack.")

    sample_clip = ""
    for preferred in ("clips/dlg/M001/010_00.wav", "clips/dlg/M001/008_00.wav", "clips/phone/pe1/hall_report/00.wav"):
        if preferred in active_rel and (pack_dir / preferred).exists():
            sample_clip = preferred
            break
    clip_files = sorted(
        (pack_dir / rel for rel in active_rel if (pack_dir / rel).exists()),
        key=lambda p: p.as_posix(),
    )
    if not sample_clip and clip_files:
        sample_clip = clip_files[0].relative_to(pack_dir).as_posix()

    manifest = {
        "format": 1,
        "id": args.pack_id,
        "name": args.pack_name,
        "version": args.version,
        "language": "en",
        "game": "pe1",
        "tts_engine": "gemini",
        "codec": args.codec,
        "clip_count": len(clip_files),
        "sample_clip": sample_clip,
        "banks": script["banks"],
    }
    (pack_dir / "pack.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    zip_path = args.out / f"{args.pack_id}.pevoice"
    print(f"[package] Writing {zip_path} ({len(clip_files)} clips)...")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.write(pack_dir / "pack.json", "pack.json")
        for wav in clip_files:
            zf.write(wav, wav.relative_to(pack_dir).as_posix())
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"[package] Created {zip_path} ({size_mb:.2f} MB, {len(clip_files)} clips)")

    if args.install_to:
        args.install_to.mkdir(parents=True, exist_ok=True)
        dst = args.install_to / zip_path.name
        shutil.copy2(zip_path, dst)
        print(f"[install] Installed archive to {dst}")


def cmd_create_voice(args) -> None:
    api_key = get_api_key()
    res = create_designed_voice(
        display_name=args.display_name,
        prompt=args.prompt,
        gender=args.gender,
        language_code=args.language_code,
        model=args.model,
        api_key=api_key,
    )
    voice_id = res.get("id") or (res.get("voice") or {}).get("id") or ""
    sample = res.get("sample_audio") or (res.get("voice") or {}).get("sample_audio") or {}
    print(f"[voice] Created voice ID: {voice_id} ({args.display_name})")
    if sample.get("data") and args.preview_out:
        args.preview_out.parent.mkdir(parents=True, exist_ok=True)
        args.preview_out.write_bytes(base64.b64decode(sample["data"]))
        print(f"[voice] Saved preview WAV to {args.preview_out} ({args.preview_out.stat().st_size / 1024:.1f} KB)")
    elif not voice_id:
        print(f"[voice] Raw response: {json.dumps(res)[:600]}")


def cmd_list_voices(args) -> None:
    import urllib.parse
    api_key = get_api_key()
    params = [("type", "prebuilt"), ("language_code", args.language_code), ("gender", args.gender), ("page_size", "200")]
    if args.search:
        params.append(("search", args.search))
    data = list_voices(api_key, urllib.parse.urlencode(params))
    voices = data.get("voices") or []
    print(f"[voices] Found {len(voices)} prebuilt voices:")
    for v in voices:
        print(f"  {v.get('id','?'):<22} | {v.get('display_name',''):<20} | pitch={v.get('pitch',''):<6} | {v.get('accent',''):<12} | {v.get('description','')[:90]}")


def cmd_audition(args) -> None:
    """Run a quick Batch audition of candidate voices on 2 contrasting lines."""
    api_key = get_api_key()
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    voices = [v.strip() for v in args.voices.split(",") if v.strip()]
    if args.round2:
        samples = [
            ("01_banter", "It's not like that! I had him escort me 'cuz he kept pestering me for a date.",
             "natural, expressive 25-year-old NYPD rookie, slightly defensive and wryly amused, conversational"),
            ("02_gentle", "...Are you alone? It's dangerous here... You should go...",
             "natural 25-year-old woman, gentle, genuinely concerned and protective, soft quiet urgency"),
            ("03_badge", "Hold on! I'm going to take out my badge... Don't shoot.",
             "natural 25-year-old NYPD detective, tense hands-up standoff, controlled but genuinely urgent"),
            ("04_confront", 'When "I" will awaken...? Just tell me what you want, EVE!!',
             "natural 25-year-old NYPD detective, angry, rattled, demanding answers with raw dramatic intensity"),
        ]
    else:
        samples = [
            ("calm", "...I dunno... I just... You're right... I'll try to have more fun.",
             "natural, expressive 25-year-old woman, slight hesitation, warm and genuinely human"),
            ("urgent", "Freeze! NYPD! What... is this? What did you DO TO ME?!",
             "natural 25-year-old rookie cop, genuinely startled and intense, urgent raw human emotion"),
        ]
    jsonl_path = out_dir / "audition_in.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for v in voices:
            voice_cfg = {"voice": v} if (v.startswith(("voice_", "voicekey_")) or "-" in v) else {"prebuiltVoiceConfig": {"voiceName": v}}
            for tag, text, style in samples:
                entry = {
                    "key": f"{v}__{tag}",
                    "request": {
                        "contents": [{"role": "user", "parts": [{"text": text, "speechMetadata": {"style": style}}]}],
                        "generationConfig": {
                            "responseModalities": ["AUDIO"],
                            "speechConfig": {"voiceConfig": voice_cfg},
                        },
                    },
                }
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    print(f"[audition] Uploading {len(voices) * len(samples)} audition lines for {voices}...")
    in_file = upload_jsonl_file(jsonl_path, "pe1-aya-audition", api_key)
    op = create_batch_job(in_file, "pe1-aya-audition", args.model, api_key)
    batch_name = op.get("name", "")
    print(f"[audition] Created {batch_name}; polling every 10s...")
    t0 = time.monotonic()
    while True:
        op = get_batch_status(batch_name, api_key)
        state, stats, resp_file = parse_job_state(op)
        print(f"  [{time.monotonic() - t0:5.0f}s] state={state} stats={stats}")
        if state in TERMINAL_STATES:
            break
        time.sleep(10)
    if state not in SUCCEEDED_STATES:
        raise SystemExit(f"[audition] Failed: {state} {op.get('error')}")

    out_jsonl = out_dir / "audition_out.jsonl"
    download_file_streaming(resp_file, out_jsonl, api_key)
    ok = 0
    for raw in out_jsonl.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        rec = json.loads(raw)
        key = rec.get("key", "unknown")
        if rec.get("error"):
            print(f"  [err] {key}: {rec['error']}")
            continue
        samples_arr, sr = extract_audio_from_response(rec["response"])
        processed = apply_fx(samples_arr, sr, fx="none", pitch_semitones=0.0)
        wav_path = out_dir / f"{key}.wav"
        wav_path.write_bytes(encode_wav(processed, sr, codec="pcm16"))
        print(f"  [ok] {wav_path.name} ({len(processed)/sr:.2f}s)")
        ok += 1
    out_jsonl.unlink(missing_ok=True)
    delete_remote_file(in_file, api_key)
    print(f"[audition] Saved {ok} audition WAVs to {out_dir}")


def cmd_list_remote(args) -> None:
    api_key = get_api_key()
    data = list_batches(api_key)
    ops = data.get("operations") or data.get("batches") or []
    print(f"[remote] Found {len(ops)} batch job(s):", flush=True)
    for op in ops:
        name = op.get("name", "?")
        meta = op.get("metadata") or {}
        dname = meta.get("displayName") or op.get("displayName") or ""
        state, stats, resp_file = parse_job_state(op)
        print(f"  {name} | {dname:<24} | state={state} | stats={stats} | resp={resp_file}", flush=True)


def cmd_verify(args) -> None:
    import io
    import wave

    zip_path = args.out / f"{args.pack_id}.pevoice"
    if not zip_path.is_file():
        raise SystemExit(f"Archive not found: {zip_path}")
    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest = json.loads(zf.read("pack.json").decode("utf-8"))
        wav_names = [n for n in zf.namelist() if n.endswith(".wav")]
        total_sec = 0.0
        max_bytes = 0
        bad = 0
        formats: set[tuple[int, int, int]] = set()
        for name in wav_names:
            info = zf.getinfo(name)
            max_bytes = max(max_bytes, info.file_size)
            raw = zf.read(name)
            if len(raw) < 44 or raw[:4] != b"RIFF" or info.file_size > 16 * 1024 * 1024:
                bad += 1
                continue
            with wave.open(io.BytesIO(raw), "rb") as wf:
                total_sec += wf.getnframes() / float(wf.getframerate())
                formats.add((wf.getframerate(), wf.getnchannels(), wf.getsampwidth()))
    print(
        f"[verify] {zip_path.name}: {zip_path.stat().st_size / (1024*1024):.2f} MB | "
        f"manifest_clips={manifest['clip_count']} zip_wavs={len(wav_names)} "
        f"banks={len(manifest['banks'])} sample_ok={manifest['sample_clip'] in wav_names} "
        f"bad={bad} max_clip_kb={max_bytes / 1024:.1f} total_audio={total_sec / 60:.1f} min "
        f"formats={sorted(formats)}"
    )
    if bad > 0 or manifest["clip_count"] != len(wav_names):
        raise SystemExit("[verify] Verification FAILED!")


def cmd_ingest_file(args) -> None:
    api_key = get_api_key()
    script, char_cfg, pack_dir, work_dir, cache_path, cache, _, _ = load_context(
        args.script, args.characters, args.out, args.pack_id
    )
    line_map = {x["clip_path"]: x for x in script["lines"]}
    out_jsonl = work_dir / "manual_out.jsonl"
    nbytes = download_file_streaming(args.responses_file, out_jsonl, api_key)
    print(f"[ingest] Downloaded {args.responses_file} ({nbytes / 1024:.1f} KB)")
    ok, failed, errors = ingest_output_jsonl(out_jsonl, line_map, char_cfg, pack_dir, cache, args.codec)
    save_json(cache_path, cache)
    if errors:
        print(f"[ingest] Errors ({len(errors)}): {errors[:5]}")
    else:
        out_jsonl.unlink(missing_ok=True)
    print(f"[ingest] Done: ok={ok}, failed={failed}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(p):
        p.add_argument("--script", type=Path, required=True)
        p.add_argument("--characters", type=Path, default=HERE / "characters.json")
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--pack-id", default="pe1-ai-gemini")
        p.add_argument("--codec", default="pcm16", choices=["pcm16", "adpcm"])
        p.add_argument("--model", default=os.environ.get("PE_GEMINI_TTS_MODEL", DEFAULT_MODEL))

    p_seed = sub.add_parser("seed", help="Copy already-generated Gemini WAVs into the full pack folder")
    add_common(p_seed)
    p_seed.add_argument("--from-dir", type=Path, required=True)
    p_seed.add_argument("--strict", action="store_true")

    p_smoke = sub.add_parser("smoke", help="Run a tiny end-to-end Batch API test on N uncached lines")
    add_common(p_smoke)
    p_smoke.add_argument("--count", type=int, default=2)
    p_smoke.add_argument("--poll-interval", type=int, default=10)

    p_sub = sub.add_parser("submit", help="Chunk and submit all uncached lines to Gemini Batch API")
    add_common(p_sub)
    p_sub.add_argument("--chunk-size", type=int, default=450)
    p_sub.add_argument("--max-active", type=int, default=5)

    p_st = sub.add_parser("status", help="Show current status of all submitted batch jobs")
    add_common(p_st)

    p_col = sub.add_parser("collect", help="Poll and extract WAV clips from finished batch jobs")
    add_common(p_col)
    p_col.add_argument("--wait", action="store_true")
    p_col.add_argument("--poll-interval", type=int, default=20)
    p_col.add_argument("--max-wait", type=int, default=0, help="Stop waiting after N seconds (0 = wait until done)")
    p_col.add_argument("--max-active", type=int, default=5)

    p_pkg = sub.add_parser("package", help="Write pack.json, zip .pevoice archive, and optionally install")
    add_common(p_pkg)
    p_pkg.add_argument("--pack-name", default="Parasite Eve AI Voices (Gemini 3.8)")
    p_pkg.add_argument("--version", default="1.0.0")
    p_pkg.add_argument("--install-to", type=Path)

    p_ver = sub.add_parser("verify", help="Validate every WAV and manifest entry inside the .pevoice archive")
    add_common(p_ver)

    p_ing = sub.add_parser("ingest-remote", help="Download and ingest a specific Gemini Batch responsesFile")
    add_common(p_ing)
    p_ing.add_argument("--responses-file", required=True)

    p_cv = sub.add_parser("create-voice", help="Create a custom designed Gemini 3.8 voice (POST /v1beta/voices)")
    p_cv.add_argument("--display-name", required=True)
    p_cv.add_argument("--prompt", required=True)
    p_cv.add_argument("--gender", default="female", choices=["female", "male", "neutral"])
    p_cv.add_argument("--language-code", default="en-US")
    p_cv.add_argument("--model", default=os.environ.get("PE_GEMINI_TTS_MODEL", DEFAULT_MODEL))
    p_cv.add_argument("--preview-out", type=Path)

    p_lv = sub.add_parser("list-voices", help="List prebuilt voices from the Gemini Extended Voice Library")
    p_lv.add_argument("--gender", default="female")
    p_lv.add_argument("--language-code", default="en-US")
    p_lv.add_argument("--search", default="")

    p_aud = sub.add_parser("audition", help="Batch-audition candidate voices on calm + urgent Aya lines")
    p_aud.add_argument("--voices", required=True, help="Comma-separated Gemini voice IDs")
    p_aud.add_argument("--out", type=Path, required=True)
    p_aud.add_argument("--round2", action="store_true", help="Use 4 diverse real Aya lines (banter, gentle, standoff, confrontation)")
    p_aud.add_argument("--model", default=os.environ.get("PE_GEMINI_TTS_MODEL", DEFAULT_MODEL))

    sub.add_parser("list-remote", help="List recent Gemini Batch jobs on this API key")

    args = ap.parse_args()
    if args.cmd == "seed":
        cmd_seed(args)
    elif args.cmd == "smoke":
        cmd_smoke(args)
    elif args.cmd == "submit":
        cmd_submit(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "collect":
        cmd_collect(args)
    elif args.cmd == "package":
        cmd_package(args)
    elif args.cmd == "verify":
        cmd_verify(args)
    elif args.cmd == "ingest-remote":
        cmd_ingest_file(args)
    elif args.cmd == "create-voice":
        cmd_create_voice(args)
    elif args.cmd == "list-voices":
        cmd_list_voices(args)
    elif args.cmd == "audition":
        cmd_audition(args)
    elif args.cmd == "list-remote":
        cmd_list_remote(args)


if __name__ == "__main__":
    main()
