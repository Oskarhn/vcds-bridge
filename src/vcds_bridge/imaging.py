"""BMP (from the helper) to PNG, with the standard library only."""
from __future__ import annotations

import struct
import zlib
from pathlib import Path


def bmp_to_png(bmp_path: Path, png_path: Path) -> tuple[int, int]:
    data = Path(bmp_path).read_bytes()
    if data[:2] != b"BM":
        raise ValueError("not a BMP file")
    offset = struct.unpack_from("<I", data, 10)[0]
    width, height = struct.unpack_from("<ii", data, 18)
    bpp = struct.unpack_from("<H", data, 28)[0]
    if bpp != 24:
        raise ValueError(f"unsupported BMP depth {bpp}")
    bottom_up = height > 0
    height = abs(height)
    stride = (width * 3 + 3) & ~3
    row_bytes = width * 3
    row_out = 1 + row_bytes
    raw = bytearray(height * row_out)
    mv = memoryview(data)
    for y in range(height):
        src_off = offset + (height - 1 - y if bottom_up else y) * stride
        row = mv[src_off: src_off + row_bytes]
        dst = y * row_out + 1
        # BGR -> RGB; filter byte at dst - 1 is already 0
        raw[dst: dst + row_bytes: 3] = row[2::3]
        raw[dst + 1: dst + row_bytes: 3] = row[1::3]
        raw[dst + 2: dst + row_bytes: 3] = row[0::3]

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 6))
    png += chunk(b"IEND", b"")
    Path(png_path).write_bytes(png)
    return width, height
