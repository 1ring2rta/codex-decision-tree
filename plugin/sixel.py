"""Encode a bounded graph bitmap as DEC sixels with a small, fixed palette."""

from functools import cache
import re

from pixel_map import (
    INCOMING,
    KEY,
    ORIGIN,
    OUTGOING,
    PAPER,
    PICK,
    REVIEW,
    SELECTED,
    SHORTCUT,
    TEXT,
    WIRE,
    color,
    map_palette,
)

PALETTE = (
    PAPER,
    color("25303d"),
    SHORTCUT,
    WIRE,
    color("8396aa"),
    TEXT,
    SELECTED,
    KEY,
    REVIEW,
    INCOMING,
    OUTGOING,
    ORIGIN,
    PICK,
    color("947149"),
    color("367f76"),
    color("814f38"),
)
SIXELS = bytes((n & 63) + 63 for n in range(256))
RUN = re.compile(rb"(.)\1{3,}")
MASKS = tuple(bytes(int(i == n) for i in range(256)) for n in range(len(PALETTE)))


@cache
def remap():
    colors = map_palette()

    def nearest(n):
        rgb = colors[3 * n : 3 * n + 3]

        def distance(i):
            return sum((a - 255 * b) ** 2 for a, b in zip(rgb, PALETTE[i]))

        return min(range(len(PALETTE)), key=distance)

    return bytes(map(nearest, range(256)))


def repeat(match):
    return b"!%d%c" % (match.end() - match.start(), match[1])


def encode(image):
    w, h = image.width, image.height
    pixels = image.indexed().translate(remap())
    out = [b'\033P0;0;0q"1;1;%d;%d' % (w, h)]
    for i, (r, g, b) in enumerate(PALETTE):
        out.append(
            b"#%d;2;%d;%d;%d" % (i, round(100 * r), round(100 * g), round(100 * b))
        )
    for start in range(0, len(pixels), w * 6):
        if start:
            out.append(b"-")
        band = pixels[start : start + w * 6]
        rows = [band[i : i + w] for i in range(0, len(band), w)]
        out.append(b"#0!%d%c" % (w, 62 + (1 << len(rows))))
        for i in sorted(set(band) - {0}):
            bits = 0
            for y, row in enumerate(rows):
                bits |= int.from_bytes(row.translate(MASKS[i]), "little") << y
            scan = bits.to_bytes(w, "little").rstrip(b"\0").translate(SIXELS)
            out.extend((b"$#%d" % i, RUN.sub(repeat, scan)))
    out.append(b"\033\\")
    return b"".join(out)
