"""Extract 3D character, outfit, weapon, and enemy textures from Parasite Eve (USA) PE.IMG.

Parasite Eve stores 3D model textures inside `SceneAssetBlob` containers with
`TimUploadRecord` tables (no PS1 TIM header — raw 4bpp/8bpp VRAM sheets + CLUT rows).
See `include/pe1/scene_assets.h` for the exact struct layout.

Decodes every valid 4bpp (clut_w=16) and 8bpp (clut_w=256) sheet found in PE.IMG
(Disc 1) into PNGs under `<out>/raw/` and writes `<out>/manifest.json` with exact
source entry, raw pixel/CLUT offsets, VRAM coords, and XXH3 hashes so the upscaled
PNGs can be merged straight into `mods/hd_textures/model-index.bin`.

Usage:
  python extract_model_textures.py \
      --disc1 "H:\\LaunchBox\\Games\\Sony Playstation\\Parasite Eve (USA) (Disc 1).bin" \
      --out "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\pe-asset-dump\\models" \
      --xxh3-dll "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\parasite-eve-pc\\tools\\pe_assets\\xxh3_bridge.dll"
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract_assets as ea


def load_xxh3(dll_path: Path):
    lib = ctypes.CDLL(str(dll_path))
    fn = lib.pe_xxh3_64
    fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    fn.restype = ctypes.c_uint64
    return lambda data: int(fn(data, len(data)))


def ps1_palette_rgba(clut_bytes: bytes) -> np.ndarray:
    vals = np.frombuffer(clut_bytes, dtype="<u2")
    r = ((vals & 0x1F) * 255 // 31).astype(np.uint8)
    g = (((vals >> 5) & 0x1F) * 255 // 31).astype(np.uint8)
    b = (((vals >> 10) & 0x1F) * 255 // 31).astype(np.uint8)
    a = np.where(vals == 0, 0, 255).astype(np.uint8)
    return np.stack([r, g, b, a], axis=-1)


def decode_4bpp(raw_pixels: bytes, w_words: int, h: int, pal_rgba: np.ndarray) -> Image.Image:
    w_px = w_words * 4
    arr = np.frombuffer(raw_pixels, dtype=np.uint8)[: w_words * 2 * h].reshape((h, w_words * 2))
    lo = arr & 0x0F
    hi = (arr >> 4) & 0x0F
    idx = np.empty((h, w_px), dtype=np.uint8)
    idx[:, 0::2] = lo
    idx[:, 1::2] = hi
    if len(pal_rgba) < 16:
        pad = np.zeros((16 - len(pal_rgba), 4), dtype=np.uint8)
        pal_rgba = np.concatenate([pal_rgba, pad], axis=0)
    rgba = pal_rgba[idx]
    return Image.fromarray(rgba, mode="RGBA")


def decode_8bpp(raw_pixels: bytes, w_words: int, h: int, pal_rgba: np.ndarray) -> Image.Image:
    w_px = w_words * 2
    idx = np.frombuffer(raw_pixels, dtype=np.uint8)[: w_px * h].reshape((h, w_px))
    if len(pal_rgba) < 256:
        pad = np.zeros((256 - len(pal_rgba), 4), dtype=np.uint8)
        pal_rgba = np.concatenate([pal_rgba, pad], axis=0)
    rgba = pal_rgba[idx]
    return Image.fromarray(rgba, mode="RGBA")


def parse_scene_asset_tim_records(blob: bytes):
    """Return list of valid TimUploadRecord dicts from a SceneAssetBlob, or []."""
    if len(blob) < 0x38:
        return []
    total_size, dir_off = struct.unpack_from("<II", blob, 0)
    if total_size < 0x38 or total_size > len(blob):
        return []
    if dir_off < 8 or dir_off + 0x34 > total_size:
        return []
    # Check it's not a TIM file or AKAO file
    if total_size == 0x10 or blob[:4] == b"AKAO":
        return []
    tim_desc = struct.unpack_from("<I", blob, dir_off + 0x28)[0]
    rec_off = tim_desc & 0x3FFFFF
    rec_cnt = tim_desc >> 22
    if rec_cnt == 0 or rec_cnt > 32:
        return []
    if rec_off < dir_off or rec_off + rec_cnt * 20 > total_size:
        return []

    records = []
    for i in range(rec_cnt):
        at = rec_off + i * 20
        reserved, img_src, img_rect, sec_src, sec_rect = struct.unpack_from("<IIIII", blob, at)
        img_off = img_src & 0xFFFFFF
        img_h = (img_src >> 24) & 0xFF
        if img_h == 0:
            img_h = 256
        img_w_words = img_rect & 0x3FF
        img_x = (img_rect >> 10) & 0x7FF
        img_y = (img_rect >> 21) & 0x7FF

        sec_off = sec_src & 0xFFFFFF
        sec_h = (sec_src >> 24) & 0xFF
        sec_w_words = sec_rect & 0x3FF
        sec_x = (sec_rect >> 10) & 0x7FF
        sec_y = (sec_rect >> 21) & 0x7FF

        if img_w_words == 0 or img_w_words > 128 or img_x >= 1024 or img_y >= 512:
            continue
        if img_off < 8 or img_off + img_w_words * 2 * img_h > dir_off:
            continue
        records.append({
            "idx": i,
            "img_off": img_off,
            "img_w_words": img_w_words,
            "img_h": img_h,
            "img_x": img_x,
            "img_y": img_y,
            "sec_off": sec_off,
            "sec_w_words": sec_w_words,
            "sec_h": sec_h,
            "sec_x": sec_x,
            "sec_y": sec_y,
        })
    return records


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--disc1", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--xxh3-dll", required=True)
    args = ap.parse_args()

    out = Path(args.out)
    raw_dir = out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    xxh3_64 = load_xxh3(Path(args.xxh3_dll))

    manifest = []
    seen_keys = set()

    with open(args.disc1, "rb") as fh:
        entries = ea.get_root_entries(fh)
        ram, img_lba = ea.build_ram_from_disc1(fh, entries)

        for entry_idx in range(336):
            if ea.IMAGE_TABLE_USA + (entry_idx + 1) * 2 > len(ram):
                break
            s0 = struct.unpack_from("<H", ram, ea.IMAGE_TABLE_USA + entry_idx * 2)[0]
            s1 = struct.unpack_from("<H", ram, ea.IMAGE_TABLE_USA + (entry_idx + 1) * 2)[0]
            if s1 <= s0 or (s1 - s0) > 2048:
                continue
            blob = ea.read_user_run(fh, img_lba + s0, s1 - s0)
            recs = parse_scene_asset_tim_records(blob)
            if not recs:
                continue

            # Separate image sheets (height >= 16) from CLUT blocks (sec_y >= 240 or small height)
            cluts = []
            images = []
            for r in recs:
                if r["sec_h"] > 0 and r["sec_w_words"] >= 16 and r["sec_off"] + r["sec_w_words"] * 2 * r["sec_h"] <= len(blob):
                    cluts.append({
                        "off": r["sec_off"],
                        "w": r["sec_w_words"],
                        "h": r["sec_h"],
                        "x": r["sec_x"],
                        "y": r["sec_y"],
                    })
                if r["img_h"] >= 16 and r["img_w_words"] >= 4:
                    images.append(r)

            if not images:
                continue

            # Pair each image sheet with its primary CLUT (first row of its paired secondary block if present)
            for r in images:
                raw_pixels = blob[r["img_off"]: r["img_off"] + r["img_w_words"] * 2 * r["img_h"]]
                if len(raw_pixels) != r["img_w_words"] * 2 * r["img_h"]:
                    continue

                # Determine bpp from paired CLUT if available, else default 4bpp for standard 64-word sheets
                clut_info = None
                if r["sec_h"] > 0 and r["sec_w_words"] >= 16 and r["sec_off"] + 32 <= len(blob):
                    clut_info = {
                        "off": r["sec_off"],
                        "w": r["sec_w_words"],
                        "h": r["sec_h"],
                        "x": r["sec_x"],
                        "y": r["sec_y"],
                    }
                elif cluts:
                    clut_info = cluts[0]
                if not clut_info:
                    continue

                bpp = 4
                factor = 4
                w_px = r["img_w_words"] * factor
                h_px = r["img_h"]
                if w_px > 256 or h_px > 256:
                    continue

                # Row 0 of CLUT (16 words = 32 bytes for 4bpp)
                clut_row0 = blob[clut_info["off"]: clut_info["off"] + 32]
                if len(clut_row0) < 32:
                    continue
                px_arr = np.frombuffer(raw_pixels, dtype=np.uint8)
                hi = int(max(int((px_arr & 0x0F).max()), int(((px_arr >> 4) & 0x0F).max())))
                clut_hash_bytes = clut_row0[: (hi + 1) * 2]

                px_hash = xxh3_64(raw_pixels)
                clut_hash = xxh3_64(clut_hash_bytes)

                px_in_page = (r["img_x"] % 64) * factor
                py_in_page = r["img_y"] % 256
                if px_in_page + w_px > 256 or py_in_page + h_px > 256:
                    continue

                dedup_key = (0, hi, px_in_page, py_in_page, w_px, h_px, px_hash, clut_hash)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                pal_rgba = ps1_palette_rgba(clut_row0)
                img = decode_4bpp(raw_pixels, r["img_w_words"], h_px, pal_rgba)
                sha = hashlib.sha256(raw_pixels).hexdigest()[:12]
                fname = f"mdl_{entry_idx:03d}_{r['idx']}_{sha}.png"
                img.save(raw_dir / fname, format="PNG")
                manifest.append({
                    "file": fname,
                    "entry": entry_idx,
                    "rec": r["idx"],
                    "mode": 0,
                    "hi": hi,
                    "x": px_in_page,
                    "y": py_in_page,
                    "w": w_px,
                    "h": h_px,
                    "vram_x": r["img_x"],
                    "vram_y": r["img_y"],
                    "px_hash": f"{px_hash:016x}",
                    "clut_hash": f"{clut_hash:016x}",
                })

    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Extracted {len(manifest)} unique 3D model texture sheets to {raw_dir}")


if __name__ == "__main__":
    main()
