"""Unified Parasite Eve (USA) Disc Asset Extractor.

Reads raw Mode 2/2352 .bin images directly in pure Python (no external tools):
  1) Extracts all FMV .STR movie files (Disc 1 FMV1 + Disc 2 FMV2) raw for `upscale_fmvs.py`.
  2) Parses SLUS_006.62's PE.IMG image table (0x930D8) and room table (0x93378).
  3) Scans PE.IMG image entries & room texture chunks for valid PS1 TIM textures
     (4bpp, 8bpp, 16bpp, 24bpp), decodes them to PNGs with VRAM coordinates & SHA256,
     and writes `catalog.json` + `tim/manifest.json`.

Usage:
  python extract_assets.py \
      --disc1 "H:\\...\\Parasite Eve (USA) (Disc 1).bin" \
      --disc2 "H:\\...\\Parasite Eve (USA) (Disc 2).bin" \
      --out "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\pe-asset-dump"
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

SECTOR_RAW = 2352
MODE2_DATA_OFF = 24
RAM_SIZE = 0x200000
IMAGE_TABLE_USA = 0x930D8
ROOM_TABLE_USA = 0x93378


def read_user_sector(fh, lba: int) -> bytes:
    fh.seek(lba * SECTOR_RAW + MODE2_DATA_OFF)
    return fh.read(2048)


def read_user_run(fh, lba: int, count: int) -> bytes:
    if count <= 0:
        return b""
    chunks = []
    for i in range(count):
        fh.seek((lba + i) * SECTOR_RAW + MODE2_DATA_OFF)
        chunks.append(fh.read(2048))
    return b"".join(chunks)


def list_dir_entries(fh, dir_lba: int, dir_size: int) -> list[tuple[str, int, int, bool]]:
    entries: list[tuple[str, int, int, bool]] = []
    n_sectors = (dir_size + 2047) // 2048
    buf = read_user_run(fh, dir_lba, n_sectors)[:dir_size]
    off = 0
    while off < len(buf):
        rec_len = buf[off]
        if rec_len == 0:
            off = ((off // 2048) + 1) * 2048
            continue
        if off + rec_len > len(buf):
            break
        rec = buf[off:off + rec_len]
        extent_lba = struct.unpack_from("<I", rec, 2)[0]
        data_len = struct.unpack_from("<I", rec, 10)[0]
        flags = rec[25]
        is_dir = (flags & 0x02) != 0
        name_len = rec[32]
        raw_name = rec[33:33 + name_len]
        if raw_name not in (b"\x00", b"\x01"):
            name = raw_name.decode("ascii", errors="ignore").split(";")[0]
            entries.append((name, extent_lba, data_len, is_dir))
        off += rec_len
    return entries


def get_root_entries(fh) -> list[tuple[str, int, int, bool]]:
    pvd = read_user_sector(fh, 16)
    if pvd[1:6] != b"CD001":
        raise ValueError("Not a valid ISO9660 Mode 2/2352 disc image.")
    root_rec = pvd[156:190]
    root_lba = struct.unpack_from("<I", root_rec, 2)[0]
    root_size = struct.unpack_from("<I", root_rec, 10)[0]
    return list_dir_entries(fh, root_lba, root_size)


def extract_raw_file(fh, lba: int, size: int, dst: Path) -> None:
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    n_sectors = (size + 2047) // 2048
    fh.seek(lba * SECTOR_RAW)
    rem = n_sectors
    with dst.open("wb") as out:
        while rem > 0:
            batch = min(rem, 256)
            data = fh.read(batch * SECTOR_RAW)
            if not data:
                break
            out.write(data)
            rem -= batch


def build_ram_from_disc1(fh, entries) -> tuple[bytes, int]:
    exe_entry = next((e for e in entries if e[0].upper().startswith("SLUS_")), None)
    img_entry = next((e for e in entries if e[0].upper() == "PE.IMG"), None)
    if not exe_entry or not img_entry:
        raise ValueError("Disc 1 missing SLUS executable or PE.IMG.")
    exe_bytes = read_user_run(fh, exe_entry[1], (exe_entry[2] + 2047) // 2048)[:exe_entry[2]]
    ram = bytearray(RAM_SIZE)
    base = struct.unpack_from("<I", exe_bytes, 24)[0]
    length = struct.unpack_from("<I", exe_bytes, 28)[0]
    off = base & 0x1FFFFF
    ram[off:off + length] = exe_bytes[0x800:0x800 + length]
    return bytes(ram), img_entry[1]


def ps1_rgba(val: int) -> tuple[int, int, int, int]:
    if val == 0:
        return (0, 0, 0, 0)
    r = (val & 0x1F) * 255 // 31
    g = ((val >> 5) & 0x1F) * 255 // 31
    b = ((val >> 10) & 0x1F) * 255 // 31
    return (r, g, b, 255)


def parse_tim(buf: bytes, start: int) -> tuple[Image.Image, dict, int] | None:
    """Strictly parse a single PS1 TIM texture at `start`. Returns (RGBA Image, meta, byte_len) or None."""
    n = len(buf)
    if start + 20 > n:
        return None
    magic, flags = struct.unpack_from("<II", buf, start)
    if magic != 0x00000010:
        return None
    pmode = flags & 0x07
    has_clut = (flags & 0x08) != 0
    if pmode not in (0, 1, 2, 3):
        return None
    if flags & ~0x0F:
        return None

    pos = start + 8
    palette: list[tuple[int, int, int, int]] | None = None
    clut_meta = None
    if has_clut:
        if pos + 12 > n:
            return None
        bnum, dx, dy, cw, ch = struct.unpack_from("<IHHHH", buf, pos)
        if bnum < 12 or bnum != 12 + cw * ch * 2 or cw == 0 or cw > 256 or ch == 0 or ch > 64:
            return None
        if pos + bnum > n:
            return None
        raw_clut = struct.unpack_from(f"<{cw * ch}H", buf, pos + 12)
        palette = [ps1_rgba(v) for v in raw_clut]
        clut_meta = {"x": dx, "y": dy, "w": cw, "h": ch}
        pos += bnum
    elif pmode in (0, 1):
        # Indexed texture without CLUT — skip (grayscale fallback rarely useful)
        return None

    if pos + 12 > n:
        return None
    bnum, px, py, pw, ph = struct.unpack_from("<IHHHH", buf, pos)
    if bnum < 12 or bnum != 12 + pw * ph * 2 or pw == 0 or ph == 0:
        return None
    if px > 1024 or py > 512 or pw > 512 or ph > 512:
        return None
    if pos + bnum > n:
        return None
    pix_data = buf[pos + 12:pos + bnum]
    total_len = (pos + bnum) - start

    if pmode == 0:  # 4bpp
        w, h = pw * 4, ph
        if w < 8 or h < 8 or w > 1024 or h > 1024:
            return None
        idx_arr = np.frombuffer(pix_data, dtype=np.uint8)
        lo = idx_arr & 0x0F
        hi = (idx_arr >> 4) & 0x0F
        inter = np.empty(idx_arr.size * 2, dtype=np.uint8)
        inter[0::2] = lo
        inter[1::2] = hi
        inter = inter.reshape((h, w))
        pal_arr = np.array(palette[:16] if len(palette) >= 16 else palette + [(0, 0, 0, 0)] * (16 - len(palette)), dtype=np.uint8)
        rgba = pal_arr[inter]
    elif pmode == 1:  # 8bpp
        w, h = pw * 2, ph
        if w < 8 or h < 8 or w > 1024 or h > 1024:
            return None
        inter = np.frombuffer(pix_data, dtype=np.uint8).reshape((h, w))
        pal_arr = np.array(palette[:256] if len(palette) >= 256 else palette + [(0, 0, 0, 0)] * (256 - len(palette)), dtype=np.uint8)
        rgba = pal_arr[inter]
    elif pmode == 2:  # 16bpp direct
        w, h = pw, ph
        if w < 8 or h < 8 or w > 1024 or h > 1024:
            return None
        vals = np.frombuffer(pix_data, dtype="<u2").reshape((h, w))
        r = ((vals & 0x1F) * 255 // 31).astype(np.uint8)
        g = (((vals >> 5) & 0x1F) * 255 // 31).astype(np.uint8)
        b = (((vals >> 10) & 0x1F) * 255 // 31).astype(np.uint8)
        a = np.where(vals == 0, 0, 255).astype(np.uint8)
        rgba = np.stack([r, g, b, a], axis=-1)
    else:  # 24bpp
        w, h = (pw * 2) // 3, ph
        if w < 8 or h < 8 or w > 1024 or h > 1024:
            return None
        rgb = np.frombuffer(pix_data, dtype=np.uint8)[: w * h * 3].reshape((h, w, 3))
        a = np.full((h, w, 1), 255, dtype=np.uint8)
        rgba = np.concatenate([rgb, a], axis=-1)

    img = Image.fromarray(rgba, mode="RGBA")
    meta = {
        "bpp": {0: 4, 1: 8, 2: 16, 3: 24}[pmode],
        "w": w,
        "h": h,
        "vram_x": px,
        "vram_y": py,
        "clut": clut_meta,
    }
    return img, meta, total_len


def scan_tims_in_blob(blob: bytes, max_per_blob: int = 16) -> list[tuple[int, Image.Image, dict]]:
    results = []
    pos = 0
    needle = b"\x10\x00\x00\x00"
    while len(results) < max_per_blob:
        idx = blob.find(needle, pos)
        if idx < 0:
            break
        if idx % 4 != 0:
            pos = idx + 1
            continue
        parsed = parse_tim(blob, idx)
        if parsed is None:
            pos = idx + 4
            continue
        img, meta, byte_len = parsed
        results.append((idx, img, meta))
        pos = idx + max(4, byte_len)
    return results


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--disc1", type=Path, required=True)
    ap.add_argument("--disc2", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--skip-fmv", action="store_true", help="Skip copying .STR movies")
    ap.add_argument("--skip-tim", action="store_true", help="Skip scanning/decoding TIM textures")
    args = ap.parse_args()

    out = args.out
    fmv_dir = out / "fmv"
    tim_dir = out / "tim"
    out.mkdir(parents=True, exist_ok=True)
    fmv_dir.mkdir(exist_ok=True)
    tim_dir.mkdir(exist_ok=True)

    catalog: dict = {"fmvs": [], "images": 0, "rooms": [], "tim_count": 0}
    tim_manifest: list[dict] = []
    seen_sha: set[str] = set()

    with args.disc1.open("rb") as f1, args.disc2.open("rb") as f2:
        e1 = get_root_entries(f1)
        e2 = get_root_entries(f2)
        ram, base_lba = build_ram_from_disc1(f1, e1)

        # 1) Extract all FMVs from Disc 1 (FMV1) and Disc 2 (FMV2)
        if not args.skip_fmv:
            for disc_num, fh, entries in ((1, f1, e1), (2, f2, e2)):
                for name, lba, size, is_dir in entries:
                    if not (is_dir and name.upper().startswith("FMV")):
                        continue
                    for fn, flba, fsize, fis_dir in list_dir_entries(fh, lba, size):
                        if fis_dir or not fn.upper().endswith(".STR"):
                            continue
                        dst = fmv_dir / fn.upper()
                        extract_raw_file(fh, flba, fsize, dst)
                        catalog["fmvs"].append({
                            "name": fn.upper(),
                            "disc": disc_num,
                            "dir": name.upper(),
                            "size_mb": round(fsize / (1024 * 1024), 2),
                        })
            print(f"[fmv] Ready: {len(catalog['fmvs'])} .STR movie(s) in {fmv_dir}")

        # 2) Catalog PE.IMG image entries & room table entries
        if not args.skip_tim:
            print("[tim] Scanning PE.IMG image table entries (Disc 1)...")
            img_idx = 0
            while IMAGE_TABLE_USA + (img_idx + 1) * 2 <= RAM_SIZE and img_idx < 336:
                s0 = struct.unpack_from("<H", ram, IMAGE_TABLE_USA + img_idx * 2)[0]
                s1 = struct.unpack_from("<H", ram, IMAGE_TABLE_USA + (img_idx + 1) * 2)[0]
                img_idx += 1
                if s1 <= s0 or (s1 - s0) > 2048:
                    continue
                blob = read_user_run(f1, base_lba + s0, s1 - s0)
                for off, img, meta in scan_tims_in_blob(blob):
                    sha = hashlib.sha256(img.tobytes()).hexdigest()[:16]
                    if sha in seen_sha:
                        continue
                    seen_sha.add(sha)
                    fname = f"img_{img_idx - 1:03d}_{off:x}_{sha}.png"
                    img.save(tim_dir / fname, format="PNG")
                    meta.update({"file": fname, "source": "pe_img", "entry": img_idx - 1, "offset": off, "sha256": sha})
                    tim_manifest.append(meta)
            catalog["images"] = img_idx

            print("[tim] Scanning room texture chunks across Disc 1 & Disc 2...")
            room_seen_maps = 0
            for map_id in range(1, 350):
                at = ROOM_TABLE_USA + (map_id - 1) * 8
                if at + 8 > RAM_SIZE:
                    break
                start_sec, packed = struct.unpack_from("<II", ram, at)
                scratch = packed & 0xFF
                tex_cnt = (packed >> 8) & 0xFFF
                script_cnt = packed >> 20
                if start_sec == 0 or start_sec > 200000 or tex_cnt == 0 or tex_cnt > 512:
                    continue
                if script_cnt == 0 or script_cnt > 512:
                    continue
                room_seen_maps += 1
                catalog["rooms"].append({
                    "map": map_id,
                    "start_sector": start_sec,
                    "scratch_sectors": scratch,
                    "texture_sectors": tex_cnt,
                    "script_sectors": script_cnt,
                })
                for disc_num, fh in ((1, f1), (2, f2)):
                    blob = read_user_run(fh, base_lba + start_sec + scratch, tex_cnt)
                    for off, img, meta in scan_tims_in_blob(blob, max_per_blob=8):
                        sha = hashlib.sha256(img.tobytes()).hexdigest()[:16]
                        if sha in seen_sha:
                            continue
                        seen_sha.add(sha)
                        fname = f"m{map_id:03d}_d{disc_num}_{off:x}_{sha}.png"
                        img.save(tim_dir / fname, format="PNG")
                        meta.update({"file": fname, "source": "room_tex", "map": map_id, "disc": disc_num, "offset": off, "sha256": sha})
                        tim_manifest.append(meta)
            print(f"[tim] Extracted {len(tim_manifest)} unique TIM PNG(s) from {room_seen_maps} room table entries.")

    catalog["tim_count"] = len(tim_manifest)
    (out / "catalog.json").write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    (tim_dir / "manifest.json").write_text(json.dumps(tim_manifest, indent=2), encoding="utf-8")
    print(f"[done] Wrote catalog to {out / 'catalog.json'}")


if __name__ == "__main__":
    main()
