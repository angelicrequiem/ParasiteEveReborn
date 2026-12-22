"""Extract & AI-upscale Parasite Eve PS1 FMV (.STR) cutscenes into PE_FMV_DIR WebP frames.

`parasite-eve-pc` loads optional upscaled movie frames natively when `PE_FMV_DIR` is set:
  <PE_FMV_DIR>/FMV001/000001.webp
  <PE_FMV_DIR>/FMV001/000002.webp
  ...

Requires:
  - ffmpeg (on PATH) to decode PS1 STR (MDEC) frames to PNG
  - realesrgan-ncnn-vulkan (on PATH or via --esrgan) for neural GPU upscaling
    (Vulkan works great on AMD Radeon / RX 6750 GPUs!)
  - Pillow (`pip install pillow`) to encode 4:3 WebP frames (max 4096px side)

Example usage:
  # Test with just the opening Carnegie Hall FMV (FMV001):
  python upscale_fmvs.py --str-dir path/to/FMV1 --out C:\\pe-fmv-hd --only FMV001 --scale 4

  # Upscale an entire folder of extracted .STR movies:
  python upscale_fmvs.py --str-dir path/to/FMV1 --out C:\\pe-fmv-hd --scale 4 --quality 88

  # Then launch Parasite Eve PC with:
  set PE_FMV_DIR=C:\\pe-fmv-hd
  parasite-eve-pc.exe
"""
from __future__ import annotations

import argparse
import concurrent.futures
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image


def _encode_one(args: tuple[Path, Path | None, Path, float, int, int]) -> int:
    src, raw_src, dst, blend, quality, max_side = args
    if dst.exists():
        return 1
    with Image.open(src) as im:
        im = im.convert("RGB")
        w, h = im.size
        if max(w, h) > max_side:
            ratio = max_side / float(max(w, h))
            new_size = (int(round(w * ratio)), int(round(h * ratio)))
            im = im.resize(new_size, Image.Resampling.LANCZOS)
        else:
            new_size = (w, h)
        if raw_src is not None and 0.0 < blend < 1.0:
            with Image.open(raw_src) as rim:
                rim = rim.convert("RGB").resize(new_size, Image.Resampling.LANCZOS)
                im = Image.blend(rim, im, blend)
        im.save(dst, format="WEBP", quality=quality, method=4)
    return 1


def encode_webp_dir(png_dir: Path, raw_dir: Path | None, out_dir: Path, blend: float, quality: int, max_side: int) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    pngs = sorted(png_dir.glob("*.png"))
    jobs = []
    for idx, p in enumerate(pngs, 1):
        rpath = (raw_dir / p.name) if (raw_dir is not None and (raw_dir / p.name).exists()) else None
        jobs.append((p, rpath, out_dir / f"{idx:06d}.webp", blend, quality, max_side))
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return sum(pool.map(_encode_one, jobs))


def process_movie(
    str_path: Path,
    out_root: Path,
    ffmpeg: str,
    esrgan: str | None,
    model: str,
    scale: int,
    blend: float,
    quality: int,
    max_side: int,
) -> None:
    stem = str_path.stem.upper()
    out_dir = out_root / stem
    existing_webp = len(list(out_dir.glob("*.webp"))) if out_dir.is_dir() else 0
    if existing_webp > 0 and (out_dir / ".done").exists():
        print(f"[fmv] Skipping {str_path.name} (already done: {existing_webp} WebP frames)")
        return
    print(f"[fmv] Processing {str_path.name} -> {out_dir}")
    with tempfile.TemporaryDirectory(prefix=f"pe_fmv_{stem}_") as tmp:
        raw_dir = Path(tmp) / "raw"
        up_dir = Path(tmp) / "up"
        raw_dir.mkdir()
        up_dir.mkdir()

        # 1) Decode PS1 STR video stream to PNG sequence (frame numbering starts at 000001)
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(str_path), str(raw_dir / "%06d.png")],
            check=True,
        )
        raw_count = len(list(raw_dir.glob("*.png")))
        print(f"  decoded {raw_count} frames")
        if raw_count == 0:
            print(f"  [warn] no frames decoded from {str_path.name}")
            return

        # 2) AI upscale via Real-ESRGAN Vulkan (if available), else Lanczos fallback
        if esrgan:
            print(f"  upscaling {raw_count} frames with {model} (Vulkan GPU)...", flush=True)
            subprocess.run(
                [esrgan, "-i", str(raw_dir), "-o", str(up_dir), "-n", model, "-s", str(scale), "-f", "png"],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            src_dir = up_dir
        else:
            print("  [note] realesrgan-ncnn-vulkan not found; using Lanczos 4x fallback (install Real-ESRGAN for neural detail).")
            for p in sorted(raw_dir.glob("*.png")):
                with Image.open(p) as im:
                    im = im.convert("RGB")
                    nw, nh = min(max_side, im.width * scale), min(max_side, im.height * scale)
                    im.resize((nw, nh), Image.Resampling.LANCZOS).save(up_dir / p.name)
            src_dir = up_dir

        # 3) Encode to PE_FMV_DIR 4:3 WebP sequence (optionally blending with Lanczos original)
        written = encode_webp_dir(src_dir, raw_dir if (0.0 < blend < 1.0) else None, out_dir, blend=blend, quality=quality, max_side=max_side)
        (out_dir / ".done").write_text(str(written), encoding="utf-8")
        print(f"  [ok] wrote {written} WebP frames to {out_dir}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--str-dir", type=Path, required=True, help="Folder containing extracted .STR movie files")
    ap.add_argument("--out", type=Path, required=True, help="Output PE_FMV_DIR folder")
    ap.add_argument("--only", help="Comma-separated movie stems to process (e.g. FMV001,FMV002)")
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    ap.add_argument("--esrgan", default=shutil.which("realesrgan-ncnn-vulkan"))
    ap.add_argument("--model", default="realesrgan-x4plus", help="Real-ESRGAN model name")
    ap.add_argument("--scale", type=int, default=4, choices=[2, 3, 4])
    ap.add_argument("--blend", type=float, default=1.0, help="AI blend weight 0.0-1.0 with Lanczos original (default: 1.0)")
    ap.add_argument("--quality", type=int, default=88, help="WebP quality (1-100)")
    ap.add_argument("--max-side", type=int, default=1920, help="Max width/height in pixels (engine cap is 4096)")
    args = ap.parse_args()

    if not shutil.which(args.ffmpeg):
        raise SystemExit(
            "ffmpeg not found on PATH. Install it with: winget install Gyan.FFmpeg"
        )

    want = {s.strip().upper() for s in args.only.split(",") if s.strip()} if args.only else None
    strs = sorted(p for p in args.str_dir.glob("*.STR") if not want or p.stem.upper() in want)
    if not strs:
        raise SystemExit(f"No matching .STR files found in {args.str_dir}")

    args.out.mkdir(parents=True, exist_ok=True)
    for str_path in strs:
        process_movie(
            str_path, args.out, args.ffmpeg, args.esrgan, args.model, args.scale, args.blend, args.quality, args.max_side
        )
    print(f"\n[done] Launch with PE_FMV_DIR={args.out}")


if __name__ == "__main__":
    main()
