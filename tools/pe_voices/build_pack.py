"""Build a Parasite Eve AI Voice Pack (.pevoice archive or unzipped voices/<id>/ folder).

Examples:
  # 1) Generate a quick Carnegie Hall sample pack (fast test!) using local Kokoro ONNX:
  python build_pack.py --disc "H:\\...\\Disc 1.cue" "H:\\...\\Disc 2.cue" --bank M001 --limit 30 --out out/sample

  # 2) Generate the FULL game voice pack (all ~1,780 dialogue lines + ~320 phone call lines):
  python build_pack.py --disc "H:\\...\\Disc 1.cue" "H:\\...\\Disc 2.cue" --codec adpcm --format zip \\
      --out out/full --install-to "C:\\Recomp Library\\parasite-eve-pc\\voices"

  # 3) Use a cloud expressive TTS backend instead:
  set OPENAI_API_KEY=sk-...
  python build_pack.py --extracted out/extracted --backend openai --out out/openai-pack
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from audio_fx import apply_fx, encode_wav  # noqa: E402
from extract_dialogue import (  # noqa: E402
    REPO_ROOT,
    extract_game_dialogue,
    load_characters,
    parse_phone_calls,
    run_disc_extraction,
)
from tts_backends import create_backend  # noqa: E402


def resolve_profile(char_cfg: dict, character: str) -> dict:
    raw = dict(char_cfg["characters"].get(character, char_cfg["fallback"]))
    ptypes = char_cfg.get("personality_types", {})
    ptype_key = raw.get("personality_type", "")
    ptype = ptypes.get(ptype_key, {})
    parts = []
    if ptype.get("style_prompt"):
        parts.append(ptype["style_prompt"].rstrip("."))
    if raw.get("personality"):
        p_txt = raw["personality"].rstrip(".")
        if p_txt.lower() not in (parts[0].lower() if parts else ""):
            parts.append(p_txt)
    raw["resolved_style"] = "; ".join(parts) if parts else "natural video-game voice actor"
    if "speed" not in raw and "speed" in ptype:
        raw["speed"] = ptype["speed"]
    if "fx" not in raw and "fx" in ptype:
        raw["fx"] = ptype["fx"]
    return raw


def line_signature(line: dict, profile: dict, backend_name: str, codec: str) -> str:
    payload = {
        "backend": backend_name,
        "codec": codec,
        "text": line["text"],
        "emotion": line["emotion"],
        "fx": line["fx"],
        "character": line["character"],
        "profile": {
            k: profile.get(k)
            for k in (
                "kokoro_voice", "edge_voice", "speed", "pitch_semitones", "fx",
                "openai_voice", "gemini_voice", "elevenlabs_voice", "piper_voice",
                "personality_type", "resolved_style",
            )
        },
    }
    if line.get("scene_style"):
        payload["scene_style"] = line["scene_style"]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--extracted", type=Path, help="Existing folder with strings.json & banks.json")
    ap.add_argument("--script", type=Path, help="Existing voice_script.json (skips extraction)")
    ap.add_argument("--disc", nargs="+", help="Parasite Eve USA disc image(s) (.cue/.bin/.chd)")
    ap.add_argument("--calls-dir", type=Path, default=REPO_ROOT / "mods" / "pe_phone" / "calls" / "pe1")
    ap.add_argument("--characters", type=Path, default=HERE / "characters.json")
    ap.add_argument("--backend", default="kokoro", choices=["kokoro", "edge", "piper", "openai", "gemini", "elevenlabs", "sapi"])
    ap.add_argument("--model-dir", type=Path, help="Custom directory for local TTS model weights")
    ap.add_argument("--codec", default="pcm16", choices=["pcm16", "adpcm"],
                    help="WAV encoding: pcm16 (cleanest quality, default) or adpcm (~4x smaller)")
    ap.add_argument("--format", default="folder", choices=["folder", "zip", "both"],
                    help="Output a voices/<id>/ folder, a <id>.pevoice zip archive, or both")
    ap.add_argument("--pack-id", default="pe1-ai-en", help="Stable pack id (folder / archive basename)")
    ap.add_argument("--pack-name", default="Parasite Eve AI Voices", help="Display name in F1 > Voices")
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--out", type=Path, required=True, help="Working & output directory")
    ap.add_argument("--install-to", type=Path, help="Optional game voices/ directory to copy the finished pack into")
    ap.add_argument("--no-phone", action="store_true", help="Skip Phone Calls lines")
    ap.add_argument("--no-environmental", action="store_true", help="Skip environmental inspection / narrator lines")
    ap.add_argument("--phone-only", action="store_true", help="Generate only Phone Calls lines")
    ap.add_argument("--bank", help="Comma-separated bank filter, e.g. M001,M015")
    ap.add_argument("--speakers", help="Comma-separated canonical character filter, e.g. Aya,Daniel,Eve")
    ap.add_argument("--limit", type=int, default=0, help="Stop after N lines (great for quick sample packs)")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    char_cfg, alias_map = load_characters(args.characters)

    if args.script:
        script = json.loads(args.script.read_text(encoding="utf-8"))
        banks_crc = script["banks"]
        all_lines = script["lines"]
    else:
        extracted_dir = args.extracted
        if extracted_dir is None:
            if not args.disc:
                ap.error("Provide --script, --extracted, or --disc <disc1.cue> [disc2.cue]")
            extracted_dir = run_disc_extraction(args.disc, args.out / "raw_text")
        dlg_lines, banks_crc = extract_game_dialogue(
            extracted_dir / "strings.json", extracted_dir / "banks.json", char_cfg, alias_map,
            include_environmental=not args.no_environmental,
        )
        phone_lines = [] if args.no_phone else parse_phone_calls(args.calls_dir, char_cfg, alias_map)
        all_lines = phone_lines if args.phone_only else (dlg_lines + phone_lines)
        (args.out / "voice_script.json").write_text(
            json.dumps({"format": 1, "game": "pe1", "language": "en", "banks": banks_crc, "lines": all_lines},
                       indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    # Apply optional filters
    selected = all_lines
    if args.phone_only:
        selected = [x for x in selected if x.get("source") == "phone"]
    else:
        if args.no_phone:
            selected = [x for x in selected if x.get("source") != "phone"]
        if args.no_environmental:
            selected = [x for x in selected if x.get("source") != "environmental"]
    if args.bank:
        want_banks = {b.strip().upper() for b in args.bank.split(",") if b.strip()}
        selected = [x for x in selected if x.get("source") == "phone" or x.get("bank", "").upper() in want_banks]
    if args.speakers:
        want_spk = {s.strip().lower() for s in args.speakers.split(",") if s.strip()}
        selected = [x for x in selected if x["character"].lower() in want_spk]
    if args.limit > 0:
        selected = selected[:args.limit]

    if not selected:
        raise SystemExit("No dialogue lines matched the requested filters.")

    pack_dir = args.out / args.pack_id
    pack_dir.mkdir(parents=True, exist_ok=True)
    cache_path = pack_dir / ".build_cache.json"
    cache: dict[str, str] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}

    print(f"[build] Backend={args.backend} | Codec={args.codec} | Lines={len(selected)} | Output={pack_dir}")
    backend = create_backend(args.backend, model_dir=args.model_dir)

    t0 = time.monotonic()
    generated = 0
    cached = 0
    failed = 0
    sample_clip = ""

    for idx, line in enumerate(selected, 1):
        rel = line["clip_path"]
        if not sample_clip:
            sample_clip = rel
        dest = pack_dir / rel
        profile = resolve_profile(char_cfg, line["character"])
        if line.get("timed_sec"):
            profile["timed_sec"] = line["timed_sec"]
        sig = line_signature(line, profile, args.backend, args.codec)

        if dest.exists() and cache.get(rel) == sig:
            cached += 1
            continue

        try:
            samples, sr = backend.synthesize(line["text"], profile, emotion=line.get("emotion", "neutral"))
            processed = apply_fx(
                samples,
                sr,
                fx=line.get("fx", profile.get("fx", "none")),
                pitch_semitones=float(profile.get("pitch_semitones", 0.0)),
                max_duration_sec=line.get("timed_sec"),
            )
            wav_bytes = encode_wav(processed, sr, codec=args.codec)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(wav_bytes)
            cache[rel] = sig
            generated += 1
        except Exception as exc:
            failed += 1
            msg = str(exc)
            print(f"\n[warn] Failed {line['id']} ({line['character']}): {msg}")
            if "HTTP 402" in msg or "payment_required" in msg or "HTTP 401" in msg or "requests per day" in msg:
                print("[abort] Stopping early due to API billing/auth/daily quota limit.")
                break
            continue

        elapsed = time.monotonic() - t0
        rate = generated / elapsed if elapsed > 0 else 0.0
        rem = len(selected) - idx
        eta = (rem / rate) if rate > 0 else 0.0
        print(
            f"\r[{idx}/{len(selected)}] gen={generated} cache={cached} fail={failed} "
            f"({rate:.2f} lines/s, ETA {eta / 60:.1f}m) {line['character']}: {line['text'][:38]!r:<42}",
            end="",
            flush=True,
        )
        if generated % 25 == 0:
            cache_path.write_text(json.dumps(cache, indent=1), encoding="utf-8")

    print()
    cache_path.write_text(json.dumps(cache, indent=1), encoding="utf-8")

    # Prefer Aya's iconic opening line or first generated line as Test voice sample
    for preferred in ("clips/dlg/M001/010_00.wav", "clips/dlg/M001/008_00.wav", "clips/phone/pe1/hall_report/00.wav"):
        if (pack_dir / preferred).exists():
            sample_clip = preferred
            break

    clip_files = sorted(pack_dir.rglob("*.wav"))
    manifest = {
        "format": 1,
        "id": args.pack_id,
        "name": args.pack_name,
        "version": args.version,
        "language": "en",
        "game": "pe1",
        "tts_engine": args.backend,
        "codec": args.codec,
        "clip_count": len(clip_files),
        "sample_clip": sample_clip,
        "banks": banks_crc,
    }
    (pack_dir / "pack.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    zip_path = args.out / f"{args.pack_id}.pevoice"
    if args.format in ("zip", "both"):
        print(f"[pack] Writing {zip_path} ({len(clip_files)} clips)...")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.write(pack_dir / "pack.json", "pack.json")
            for wav in clip_files:
                zf.write(wav, wav.relative_to(pack_dir).as_posix())
        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"[pack] Created {zip_path} ({size_mb:.2f} MB)")

    if args.install_to:
        args.install_to.mkdir(parents=True, exist_ok=True)
        if args.format in ("zip", "both"):
            dst = args.install_to / zip_path.name
            shutil.copy2(zip_path, dst)
            print(f"[install] Copied archive to {dst}")
        else:
            dst = args.install_to / args.pack_id
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(pack_dir, dst, ignore=shutil.ignore_patterns(".build_cache.json"))
            print(f"[install] Installed folder pack to {dst}")

    total_time = time.monotonic() - t0
    print(f"[done] {len(clip_files)} clips ready in {total_time:.1f}s (generated={generated}, cached={cached}, failed={failed})")


if __name__ == "__main__":
    main()
