"""Extract raw 2352-byte/sector PS1 .STR movie files from a Mode 2/2352 .bin disc image.

Pure Python (no external ISO tools needed). Preserves raw 2352-byte sectors so
`ffmpeg -i FMV001.STR` decodes PS1 MDEC video streams cleanly.
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

SECTOR_RAW = 2352
MODE2_DATA_OFF = 24  # 12 sync + 4 header + 8 subheader


def read_user_sector(fh, lba: int) -> bytes:
    fh.seek(lba * SECTOR_RAW + MODE2_DATA_OFF)
    return fh.read(2048)


def list_dir_entries(fh, dir_lba: int, dir_size: int) -> list[tuple[str, int, int, bool]]:
    entries: list[tuple[str, int, int, bool]] = []
    n_sectors = (dir_size + 2047) // 2048
    buf = b"".join(read_user_sector(fh, dir_lba + i) for i in range(n_sectors))[:dir_size]
    off = 0
    while off < len(buf):
        rec_len = buf[off]
        if rec_len == 0:
            # Move to next 2048-byte sector boundary
            next_sec = ((off // 2048) + 1) * 2048
            if next_sec <= off:
                break
            off = next_sec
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


def extract_file_raw(fh, lba: int, size: int, out_path: Path) -> None:
    n_sectors = (size + 2047) // 2048
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fh.seek(lba * SECTOR_RAW)
    remaining = n_sectors
    with out_path.open("wb") as out:
        while remaining > 0:
            batch = min(remaining, 256)
            data = fh.read(batch * SECTOR_RAW)
            if not data:
                break
            out.write(data)
            remaining -= batch


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bin", type=Path, required=True, help="Path to PS1 Mode 2/2352 .bin disc image")
    ap.add_argument("--out", type=Path, required=True, help="Output directory for extracted .STR files")
    ap.add_argument("--only", help="Optional comma-separated stems (e.g. FMV001,FMV002)")
    args = ap.parse_args()

    want = {s.strip().upper() for s in args.only.split(",") if s.strip()} if args.only else None
    found = 0
    with args.bin.open("rb") as fh:
        pvd = read_user_sector(fh, 16)
        if pvd[1:6] != b"CD001":
            raise SystemExit("Not a valid ISO9660 Mode 2/2352 disc image (missing CD001).")
        root_rec = pvd[156:156 + 34]
        root_lba = struct.unpack_from("<I", root_rec, 2)[0]
        root_size = struct.unpack_from("<I", root_rec, 10)[0]

        for name, lba, size, is_dir in list_dir_entries(fh, root_lba, root_size):
            if is_dir and name.upper().startswith("FMV"):
                for fn, flba, fsize, fis_dir in list_dir_entries(fh, lba, size):
                    if fis_dir or not fn.upper().endswith(".STR"):
                        continue
                    stem = Path(fn).stem.upper()
                    if want and stem not in want:
                        continue
                    dst = args.out / fn.upper()
                    print(f"[extract] {name}/{fn} ({fsize / (1024 * 1024):.1f} MB) -> {dst}")
                    extract_file_raw(fh, flba, fsize, dst)
                    found += 1
    print(f"[done] Extracted {found} .STR file(s) to {args.out}")


if __name__ == "__main__":
    main()
