"""An optional Cairo image surface. No X server, window or display connection."""

from functools import cache
import struct
import re
import sys
import zlib


@cache
def cairo():
    # The launcher uses isolated Python. Only the image path loads libcairo.
    from ctypes import CDLL, c_double, c_int, c_void_p

    lib = CDLL("libcairo.so.2")
    p, d, i = c_void_p, c_double, c_int

    def bind(name, result, *args):
        fn = getattr(lib, "cairo_" + name)
        fn.restype, fn.argtypes = result, args
        setattr(lib, name, fn)

    bind("image_surface_create_for_data", p, p, i, i, i, i)
    bind("surface_status", i, p)
    bind("surface_flush", None, p)
    bind("surface_destroy", None, p)
    bind("create", p, p)
    bind("status", i, p)
    bind("destroy", None, p)
    bind("set_source_rgb", None, p, d, d, d)
    bind("set_source_surface", None, p, p, d, d)
    bind("set_line_width", None, p, d)
    bind("set_line_cap", None, p, i)
    bind("set_line_join", None, p, i)
    bind("set_dash", None, p, p, i, d)
    bind("paint", None, p)
    bind("translate", None, p, d, d)
    bind("move_to", None, p, d, d)
    bind("line_to", None, p, d, d)
    bind("curve_to", None, p, d, d, d, d, d, d)
    bind("arc", None, p, d, d, d, d, d)
    bind("close_path", None, p)
    bind("stroke", None, p)
    bind("fill", None, p)
    return lib


class Surface:
    """Use Cairo's native 0xAARRGGBB layout, with an opaque background."""

    def __init__(self, width, height, base=None):
        if not (0 < width <= 8192 and 0 < height <= 4096 and width * height <= 4000000):
            raise ValueError("Graph exceeds the image budget")
        self.width, self.height = width, height
        self.pixels = bytearray(base if base is not None else width * height * 4)
        if len(self.pixels) != width * height * 4:
            raise ValueError("Mismatched graph background")

    def _surface(self):
        from ctypes import c_ubyte

        c = cairo()
        data = (c_ubyte * len(self.pixels)).from_buffer(self.pixels)
        surface = c.image_surface_create_for_data(
            data, 0, self.width, self.height, 4 * self.width
        )
        if not surface or c.surface_status(surface):
            if surface:
                c.surface_destroy(surface)
            raise OSError("Could not allocate graph surface")
        return surface

    def __enter__(self):
        c = self.c = cairo()
        surface = self.surface = self._surface()
        ctx = self.ctx = c.create(surface)
        c.set_line_cap(ctx, 1)
        c.set_line_join(ctx, 1)
        return self

    def __exit__(self, exc, value, tb):
        c = self.c
        c.surface_flush(self.surface)
        error = c.status(self.ctx) or c.surface_status(self.surface)
        c.destroy(self.ctx)
        c.surface_destroy(self.surface)
        if error and not exc:
            raise OSError("Could not draw graph")

    def ink(self, rgb):
        self.c.set_source_rgb(self.ctx, *rgb)

    def background(self, rgb):
        self.ink(rgb)
        self.c.paint(self.ctx)

    def overlay(self, layer):
        surface = layer._surface()
        try:
            self.c.set_source_surface(self.ctx, surface, 0, 0)
            self.c.paint(self.ctx)
        finally:
            self.c.surface_destroy(surface)

    def stroke(self, path, rgb, size, dash=None):
        c, ctx = self.c, self.ctx
        self.ink(rgb)
        c.set_line_width(ctx, size)
        if dash:
            from ctypes import c_double

            c.set_dash(ctx, (c_double * 2)(*dash), 2, 0)
        c.move_to(ctx, *path[0])
        for point in path[1:]:
            if len(point) == 2:
                c.line_to(ctx, *point)
            else:
                c.curve_to(ctx, *point)
        c.stroke(ctx)
        if dash:
            c.set_dash(ctx, None, 0, 0)

    def dot(self, x, y, radius, rgb, diamond=False):
        c, ctx = self.c, self.ctx
        self.ink(rgb)
        if diamond:
            c.move_to(ctx, x, y - radius)
            c.line_to(ctx, x + radius, y)
            c.line_to(ctx, x, y + radius)
            c.line_to(ctx, x - radius, y)
            c.close_path(ctx)
        else:
            c.arc(ctx, x, y, radius, 0, 6.283185307179586)
        c.fill(ctx)

    def region(self, x, y, width, height):
        """Return the native pixels for a rectangular tile."""
        start = 4 * (y * self.width + x)
        pitch = 4 * self.width
        if width == self.width:
            return self.pixels[start : start + pitch * height]
        return b"".join(
            self.pixels[i : i + 4 * width]
            for i in range(start, start + height * pitch, pitch)
        )

    def rgb(self):
        if sys.byteorder == "little":
            return self.pixels[2::4], self.pixels[1::4], self.pixels[::4]
        return self.pixels[1::4], self.pixels[2::4], self.pixels[3::4]

    def indexed(self):
        # Most graph pixels are shades of the same wire. Spend five bits
        # on their brightness and three on distinguishing the accent colors.
        index = 0
        for channel, mask in zip(self.rgb(), MASKS):
            index |= int.from_bytes(channel.translate(mask), "little")
        return index.to_bytes(self.width * self.height, "little")

    def png(self, palette=None):
        """Opaque maps use a palette. Sparse overlays preserve full alpha."""

        def chunk(tag, data):
            return (
                struct.pack(">I", len(data))
                + tag
                + data
                + struct.pack(">I", zlib.crc32(data, zlib.crc32(tag)))
            )

        w, h = self.width, self.height
        if palette:
            mode, step, rgb = 3, w, self.indexed()
        else:
            mode, step = 6, w * 4
            rgb = bytearray(step * h)
            rgb[::4], rgb[1::4], rgb[2::4] = self.rgb()
            # Cairo premultiplies alpha. Only edge pixels need conversion.
            alpha = self.pixels[3::4] if sys.byteorder == "little" else self.pixels[::4]
            rgb[3::4] = alpha
            for match in re.finditer(rb"[^\x00\xff]", alpha):
                pos = match.start()
                a = alpha[pos]
                for i in range(4 * pos, 4 * pos + 3):
                    rgb[i] = (rgb[i] * 255 + a // 2) // a
        raw = b"\0" + b"\0".join(rgb[i : i + step] for i in range(0, len(rgb), step))
        header = struct.pack(">2I5B", w, h, 8, mode, 0, 0, 0)
        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + (chunk(b"PLTE", palette) if palette else b"")
            + chunk(b"IDAT", zlib.compress(raw, 1))
            + chunk(b"IEND", b"")
        )


MASKS = (
    bytes(r & 192 for r in range(256)),
    bytes((g >> 2) & 62 for g in range(256)),
    bytes(b >= 160 for b in range(256)),
)


@cache
def palette(paper, inks):
    """Keep solid colors exact. Fill the remaining slots with antialiasing shades."""
    colors = [
        ((n & 192) + 32, (n & 62) * 4 + 4, 208 if n & 1 else 80) for n in range(256)
    ]
    best = [10] * 256
    for ink in inks:
        for alpha in range(256):
            rgb = tuple(
                round(a * (255 - alpha) + b * alpha) for a, b in zip(paper, ink)
            )
            index = sum(mask[c] for mask, c in zip(MASKS, rgb))
            error = -1 if alpha in (0, 255) else abs(rgb[1] % 8 - 3.5)
            if error < best[index]:
                colors[index], best[index] = rgb, error
    return bytes(channel for rgb in colors for channel in rgb)
