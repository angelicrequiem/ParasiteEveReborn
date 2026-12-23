"""Build a PsyZ PEDUCK01 `model-index.bin` + HD texture folder from `tim_hd`.

Reads Parasite Eve (USA) Disc 1's PE.IMG (using `extract_assets.py` helpers) to
recover the exact raw PS1 VRAM pixel words and CLUT palette words for every
4bpp and 8bpp TIM in `tim_hd/manifest.json`, hashes them with PsyZ's exact
`duck_xxhash.h` (XXH3_64bits), and writes:
  <out>/model-index.bin
  <out>/<filename>.png   (hardlinked/copied from tim_hd, validated to fit <=2048x2048)

Usage:
  python build_hd_index.py \
      --disc1 "H:\\LaunchBox\\Games\\Sony Playstation\\Parasite Eve (USA) (Disc 1).bin" \
      --tim-hd "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\pe-asset-dump\\tim_hd" \
      --out "C:\\Recomp Library\\parasite-eve-pc\\mods\\hd_textures" \
      --xxh3-dll "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\parasite-eve-pc\\tools\\pe_assets\\xxh3_bridge.dll"
"""
from __future__ import annotations

import argparse
import ctypes
import json
import shutil
import struct
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract_assets as ea

RECORD_BYTES = 282
MAGIC = b"PEDUCK01"


def load_xxh3(dll_path: Path):
    lib = ctypes.CDLL(str(dll_path))
    fn = lib.pe_xxh3_64
    fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    fn.restype = ctypes.c_uint64

    def xxh3_64(data: bytes) -> int:
        return int(fn(data, len(data)))

    return xxh3_64


def read_tim_raw(buf: bytes, off: int):
    """Parse a PS1 TIM header at `off` and return (bpp, w_px, h_px, raw_pixels, raw_clut)."""
    if off + 8 > len(buf):
        return None
    magic, flags = struct.unpack_from("<II", buf, off)
    if magic != 0x10:
        return None
    pmode = flags & 7
    has_clut = (flags & 8) != 0
    bpp = {0: 4, 1: 8, 2: 16, 3: 24}.get(pmode)
    if bpp is None:
        return None
    cur = off + 8
    raw_clut = None
    clut_w = 0
    clut_h = 0
    if has_clut:
        if cur + 12 > len(buf):
            return None
        bnum, _cx, _cy, clut_w, clut_h = struct.unpack_from("<IHHHH", buf, cur)
        if bnum < 12 or cur + bnum > len(buf):
            return None
        raw_clut = buf[cur + 12:cur + bnum]
        cur += bnum
    if cur + 12 > len(buf):
        return None
    bnum, px, py, pw, ph = struct.unpack_from("<IHHHH", buf, cur)
    if bnum < 12 or cur + bnum > len(buf):
        return None
    raw_pixels = buf[cur + 12:cur + bnum]
    if bpp == 4:
        w_px = pw * 4
    elif bpp == 8:
        w_px = pw * 2
    elif bpp == 16:
        w_px = pw
    else:
        w_px = (pw * 2) // 3
    return {
        "bpp": bpp,
        "w": w_px,
        "h": ph,
        "vram_x": px,
        "vram_y": py,
        "clut_w": clut_w,
        "clut_h": clut_h,
        "raw_clut": raw_clut,
        "raw_pixels": raw_pixels,
    }


def max_palette_index(raw_pixels: bytes, bpp: int) -> int:
    if bpp == 4:
        hi = 0
        for b in raw_pixels:
            lo = b & 0x0F
            hi_n = (b >> 4) & 0x0F
            if lo > hi:
                hi = lo
            if hi_n > hi:
                hi = hi_n
        return hi
    if bpp == 8:
        return max(raw_pixels) if raw_pixels else 0
    return 0


def sanitize_name(name: str) -> str:
    safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in name)
    safe = safe.replace("..", "_")
    if not safe.lower().endswith(".png"):
        safe += ".png"
    return safe


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--disc1", required=True)
    ap.add_argument("--tim-hd", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--xxh3-dll", required=True)
    args = ap.parse_args()

    tim_hd_dir = Path(args.tim_hd)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((tim_hd_dir / "manifest.json").read_text(encoding="utf-8"))
    xxh3_64 = load_xxh3(Path(args.xxh3_dll))

    with open(args.disc1, "rb") as fh:
        entries = ea.get_root_entries(fh)
        ram, img_lba = ea.build_ram_from_disc1(fh, entries)

        # Read SLUS PE.IMG table (0x930D8): array of uint16 sector offsets
        def get_img_blob(entry_idx: int) -> bytes | None:
            if ea.IMAGE_TABLE_USA + (entry_idx + 1) * 2 > len(ram):
                return None
            s0 = struct.unpack_from("<H", ram, ea.IMAGE_TABLE_USA + entry_idx * 2)[0]
            s1 = struct.unpack_from("<H", ram, ea.IMAGE_TABLE_USA + (entry_idx + 1) * 2)[0]
            if s1 <= s0 or (s1 - s0) > 2048:
                return None
            return ea.read_user_run(fh, img_lba + s0, s1 - s0)

        records: list[bytes] = []
        seen_keys: set[tuple] = set()
        skipped_bpp = 0
        skipped_dim = 0
        skipped_parse = 0
        skipped_dup = 0
        entry_cache: dict[int, bytes] = {}

        for item in manifest:
            bpp = int(item["bpp"])
            if bpp not in (4, 8):
                skipped_bpp += 1
                continue
            mode = 0 if bpp == 4 else 1
            factor = 4 if mode == 0 else 2
            entry_idx = int(item["entry"])
            tim_off = int(item["offset"])
            if entry_idx not in entry_cache:
                blob = get_img_blob(entry_idx)
                if blob is None:
                    skipped_parse += 1
                    continue
                entry_cache[entry_idx] = blob
            tim = read_tim_raw(entry_cache[entry_idx], tim_off)
            if not tim or not tim["raw_clut"]:
                skipped_parse += 1
                continue

            w, h = tim["w"], tim["h"]
            if w <= 0 or h <= 0 or w > 256 or h > 256 or (w % factor) != 0:
                skipped_dim += 1
                continue

            # Ensure HD PNG matches contract (w<=2048, h<=2048, exact integer scale <=8x)
            src_png = tim_hd_dir / item["file"]
            if not src_png.exists():
                skipped_parse += 1
                continue
            with Image.open(src_png) as im:
                hw, hh = im.size
                if hw < w or hh < h or hw > 2048 or hh > 2048 or (hw % w) != 0 or (hh % h) != 0 or (hw // w) != (hh // h) or (hw // w) > 8:
                    skipped_dim += 1
                    continue

            expected_px_bytes = (w // factor) * 2 * h
            raw_pixels = tim["raw_pixels"][:expected_px_bytes]
            if len(raw_pixels) != expected_px_bytes:
                skipped_parse += 1
                continue

            hi = max_palette_index(raw_pixels, bpp)
            # Match DuckResolve: palette is (hi+1) uint16 words starting at row 0 of CLUT
            clut_bytes = tim["raw_clut"][:(hi + 1) * 2]
            if len(clut_bytes) < (hi + 1) * 2:
                # Pad with zeros if CLUT shorter than max index referenced
                clut_bytes = clut_bytes + b"\x00" * ((hi + 1) * 2 - len(clut_bytes))

            px_hash = xxh3_64(raw_pixels)
            clut_hash = xxh3_64(clut_bytes)

            # DuckResolve matches (mode, hi, x=0, y=0, w, h, px_hash, clut_hash)
            # Note: since TIMs may be uploaded at any sub-offset inside a 256x256 page,
            # compute x, y inside the PS1 texture page (64-word aligned x, 256-line aligned y).
            vx, vy = tim["vram_x"], tim["vram_y"]
            px_in_page = (vx % 64) * factor
            py_in_page = vy % 256
            if px_in_page + w > 256 or py_in_page + h > 256 or (px_in_page % factor) != 0:
                skipped_dim += 1
                continue

            dedup_key = (mode, hi, px_in_page, py_in_page, w, h, px_hash, clut_hash)
            if dedup_key in seen_keys:
                skipped_dup += 1
                continue
            seen_keys.add(dedup_key)

            out_name = sanitize_name(item["file"])
            dst_png = out_dir / out_name
            shutil.copy2(src_png, dst_png)

            rec = bytearray(RECORD_BYTES)
            struct.pack_into(
                "<BBHHHHQQ",
                rec,
                0,
                mode,
                hi,
                px_in_page,
                py_in_page,
                w,
                h,
                px_hash,
                clut_hash,
            )
            name_bytes = out_name.encode("ascii")
            rec[26:26 + len(name_bytes)] = name_bytes
            records.append(bytes(rec))

    if not records:
        print("ERROR: No valid TIM records indexed!")
        sys.exit(1)

    idx_path = out_dir / "model-index.bin"
    with idx_path.open("wb") as f:
        f.write(MAGIC)
        f.write(struct.pack("<IHH", len(records), RECORD_BYTES, 0))
        # Wait: header is 16 bytes: 8 magic + u32 count + u16 record_bytes + u8 res0 + u8 res1
        # struct.pack("<IHH", ...) is 8 bytes (4+2+2), exact match!
        for r in records:
            f.write(r)

    print(
        f"Wrote {idx_path} with {len(records)} exact CLUT+XXH3 records "
        f"(skipped: bpp={skipped_bpp}, dim={skipped_dim}, dup={skipped_dup}, parse={skipped_parse})."
    )


if __name__ == "__main__":
    main()
