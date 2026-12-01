#!/usr/bin/env python3
"""Regenerate the PWA icons in api/static/icons/ -- standard library only.

A feed glyph (a dot and two arcs) on a blue tile. ``maskable`` variants are
full-bleed with the glyph inside the 80% safe zone, so Android's adaptive
icon masks (circle, squircle, ...) never crop it.

    python3 tools/make_icons.py
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "api" / "static" / "icons"
TOP, BOTTOM = (59, 130, 246), (29, 78, 216)
SS = 3  # supersampling per axis


def inside(x: float, y: float, maskable: bool) -> tuple[bool, bool]:
    """(on the tile, on the glyph) for a point in unit coordinates."""
    if maskable:
        tile = True
        scale, ox, oy = 0.62, 0.19, 0.19
    else:
        r = 0.22
        cx = min(max(x, r), 1 - r)
        cy = min(max(y, r), 1 - r)
        tile = (x - cx) ** 2 + (y - cy) ** 2 <= r * r
        scale, ox, oy = 0.70, 0.15, 0.15
    gx, gy = (x - ox) / scale, (y - oy) / scale
    # glyph in its own unit box, origin bottom-left
    px, py = gx - 0.16, (1 - gy) - 0.16
    dist = math.hypot(px, py)
    glyph = False
    if 0 <= gx <= 1 and 0 <= gy <= 1:
        if dist <= 0.13:
            glyph = True
        elif px >= -0.02 and py >= -0.02:
            glyph = 0.36 <= dist <= 0.52 or 0.66 <= dist <= 0.82
    return tile, glyph


def render(size: int, maskable: bool) -> bytes:
    rows = []
    for j in range(size):
        row = bytearray([0])
        t = j / max(1, size - 1)
        bg = tuple(round(TOP[k] + (BOTTOM[k] - TOP[k]) * t) for k in range(3))
        for i in range(size):
            tile_hits = glyph_hits = 0
            for sj in range(SS):
                for si in range(SS):
                    x = (i + (si + 0.5) / SS) / size
                    y = (j + (sj + 0.5) / SS) / size
                    tile, glyph = inside(x, y, maskable)
                    tile_hits += tile
                    glyph_hits += tile and glyph
            n = SS * SS
            a = tile_hits / n
            g = glyph_hits / max(1, tile_hits)
            rgb = [round(bg[k] * (1 - g) + 255 * g) for k in range(3)]
            row += bytes(rgb + [round(a * 255)])
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size, maskable in (
        ("icon-192.png", 192, False), ("icon-512.png", 512, False),
        ("maskable-192.png", 192, True), ("maskable-512.png", 512, True),
        ("apple-touch-icon.png", 180, True),
    ):
        (OUT / name).write_bytes(render(size, maskable))
        print("wrote", OUT / name)


if __name__ == "__main__":
    main()
