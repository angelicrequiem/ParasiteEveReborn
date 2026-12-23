"""Extract unique 4bpp/8bpp TIM and SceneAssetBlob (enemy/boss) textures from
Parasite Eve (USA) Disc 1 & Disc 2 room texture chunks.

Deduplicates against an existing `model-index.bin` so we only decode and upscale
new textures not already in `mods/hd_textures/`.

Usage:
  python extract_room_textures.py \
      --disc1 "H:\\...\\Parasite Eve (USA) (Disc 1).bin" \
      --disc2 "H:\\...\\Parasite Eve (USA) (Disc 2).bin" \
      --existing-index "C:\\Recomp Library\\parasite-eve-pc\\mods\\hd_textures\\model-index.bin" \
      --out "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\pe-asset-dump\\rooms" \
      --xxh3-dll "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\parasite-eve-pc\\tools\\pe_assets\\xxh3_bridge.dll"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract_assets as ea
import extract_model_textures as emt
import build_hd_index as bhi


def load_existing_keys(index_path: Path) -> set[tuple]:
    keys: set[tuple] = set()
    if not index_path.exists():
        return keys
    data = index_path.read_bytes()
    if len(data) < 16 or data[:8] != b"PEDUCK01":
        return keys
    count = struct.unpack_from("<I", data, 8)[0]
    for i in range(count):
        off = 16 + i * 282
        if off + 282 > len(data):
            break
        mode, hi, x, y, w, h, px_h, cl_h = struct.unpack_from("<BBHHHHQQ", data, off)
        keys.add((mode, hi, x, y, w, h, px_h, cl_h))
    return keys


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--disc1", required=True)
    ap.add_argument("--disc2", required=True)
    ap.add_argument("--existing-index", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--xxh3-dll", required=True)
    args = ap.parse_args()

    out = Path(args.out)
    raw_dir = out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    xxh3_64 = emt.load_xxh3(Path(args.xxh3_dll))
    seen_keys = load_existing_keys(Path(args.existing_index))
    print(f"Loaded {len(seen_keys)} existing index keys to skip duplicates.")

    manifest = []
    tim_count = 0
    mdl_count = 0

    with open(args.disc1, "rb") as f1, open(args.disc2, "rb") as f2:
        e1 = ea.get_root_entries(f1)
        e2 = ea.get_root_entries(f2)
        ram, base_lba1 = ea.build_ram_from_disc1(f1, e1)
        img2 = next((e for e in e2 if e[0].upper() == "PE.IMG"), None)
        if not img2:
            raise ValueError("Disc 2 missing PE.IMG")
        base_lba2 = img2[1]

        for map_id in range(1, 350):
            at = ea.ROOM_TABLE_USA + (map_id - 1) * 8
            if at + 8 > ea.RAM_SIZE:
                break
            start_sec, packed = struct.unpack_from("<II", ram, at)
            scratch = packed & 0xFF
            tex_cnt = (packed >> 8) & 0xFFF
            script_cnt = packed >> 20
            if start_sec == 0 or start_sec > 200000 or tex_cnt == 0 or tex_cnt > 512:
                continue
            if script_cnt == 0 or script_cnt > 512:
                continue

            for disc_num, fh, base_lba in ((1, f1, base_lba1), (2, f2, base_lba2)):
                blob = ea.read_user_run(fh, base_lba + start_sec + scratch, tex_cnt)

                # 1) Scan TIMs in room texture chunk
                pos = 0
                needle = b"\x10\x00\x00\x00"
                found_tims = 0
                while found_tims < 12:
                    idx = blob.find(needle, pos)
                    if idx < 0:
                        break
                    if idx % 4 != 0:
                        pos = idx + 1
                        continue
                    tim = bhi.read_tim_raw(blob, idx)
                    if not tim or not tim["raw_clut"] or tim["bpp"] not in (4, 8):
                        pos = idx + 4
                        continue
                    found_tims += 1
                    pos = idx + 16
                    mode = 0 if tim["bpp"] == 4 else 1
                    factor = 4 if mode == 0 else 2
                    w, h = tim["w"], tim["h"]
                    if w <= 0 or h <= 0 or w > 256 or h > 256 or (w % factor) != 0:
                        continue
                    expected_px = (w // factor) * 2 * h
                    raw_pixels = tim["raw_pixels"][:expected_px]
                    if len(raw_pixels) != expected_px:
                        continue
                    hi = bhi.max_palette_index(raw_pixels, tim["bpp"])
                    clut_bytes = tim["raw_clut"][:(hi + 1) * 2]
                    if len(clut_bytes) < (hi + 1) * 2:
                        clut_bytes = clut_bytes + b"\x00" * ((hi + 1) * 2 - len(clut_bytes))
                    px_in_page = (tim["vram_x"] % 64) * factor
                    py_in_page = tim["vram_y"] % 256
                    if px_in_page + w > 256 or py_in_page + h > 256 or (px_in_page % factor) != 0:
                        continue
                    px_hash = xxh3_64(raw_pixels)
                    clut_hash = xxh3_64(clut_bytes)
                    key = (mode, hi, px_in_page, py_in_page, w, h, px_hash, clut_hash)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    pal_rgba = emt.ps1_palette_rgba(tim["raw_clut"][: (256 if mode else 16) * 2])
                    img = emt.decode_8bpp(raw_pixels, w // factor, h, pal_rgba) if mode else emt.decode_4bpp(raw_pixels, w // factor, h, pal_rgba)
                    sha = hashlib.sha256(raw_pixels).hexdigest()[:12]
                    fname = f"rm_tim_m{map_id:03d}_d{disc_num}_{idx:x}_{sha}.png"
                    img.save(raw_dir / fname, format="PNG")
                    manifest.append({
                        "file": fname, "kind": "room_tim", "mode": mode, "hi": hi,
                        "x": px_in_page, "y": py_in_page, "w": w, "h": h,
                        "px_hash": f"{px_hash:016x}", "clut_hash": f"{clut_hash:016x}",
                    })
                    tim_count += 1

                # 2) Check if chunk is a SceneAssetBlob with TimUploadRecords (enemy/boss models)
                recs = emt.parse_scene_asset_tim_records(blob)
                if recs:
                    cluts = [r for r in recs if r["sec_h"] > 0 and r["sec_w_words"] >= 16 and r["sec_off"] + r["sec_w_words"] * 2 * r["sec_h"] <= len(blob)]
                    for r in recs:
                        if r["img_h"] < 16 or r["img_w_words"] < 4:
                            continue
                        raw_pixels = blob[r["img_off"]: r["img_off"] + r["img_w_words"] * 2 * r["img_h"]]
                        if len(raw_pixels) != r["img_w_words"] * 2 * r["img_h"]:
                            continue
                        clut_r = r if (r["sec_h"] > 0 and r["sec_w_words"] >= 16 and r["sec_off"] + 32 <= len(blob)) else (cluts[0] if cluts else None)
                        if not clut_r:
                            continue
                        w_px = r["img_w_words"] * 4
                        h_px = r["img_h"]
                        if w_px > 256 or h_px > 256:
                            continue
                        clut_row0 = blob[clut_r["sec_off"]: clut_r["sec_off"] + 32]
                        if len(clut_row0) < 32:
                            continue
                        px_arr = np.frombuffer(raw_pixels, dtype=np.uint8)
                        hi = int(max(int((px_arr & 0x0F).max()), int(((px_arr >> 4) & 0x0F).max())))
                        px_in_page = (r["img_x"] % 64) * 4
                        py_in_page = r["img_y"] % 256
                        if px_in_page + w_px > 256 or py_in_page + h_px > 256:
                            continue
                        px_hash = xxh3_64(raw_pixels)
                        clut_hash = xxh3_64(clut_row0[: (hi + 1) * 2])
                        key = (0, hi, px_in_page, py_in_page, w_px, h_px, px_hash, clut_hash)
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        pal_rgba = emt.ps1_palette_rgba(clut_row0)
                        img = emt.decode_4bpp(raw_pixels, r["img_w_words"], h_px, pal_rgba)
                        sha = hashlib.sha256(raw_pixels).hexdigest()[:12]
                        fname = f"rm_mdl_m{map_id:03d}_d{disc_num}_{r['idx']}_{sha}.png"
                        img.save(raw_dir / fname, format="PNG")
                        manifest.append({
                            "file": fname, "kind": "room_model", "mode": 0, "hi": hi,
                            "x": px_in_page, "y": py_in_page, "w": w_px, "h": h_px,
                            "px_hash": f"{px_hash:016x}", "clut_hash": f"{clut_hash:016x}",
                        })
                        mdl_count += 1

    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Extracted {len(manifest)} new unique room textures (TIMs={tim_count}, models={mdl_count}) to {raw_dir}")


if __name__ == "__main__":
    main()
