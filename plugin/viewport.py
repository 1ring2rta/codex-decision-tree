"""Place a full-width child PTY below the map without reimplementing its TUI."""

import re

# Ratatui uses absolute positions for changed cells and sets scroll margins
# while inserting history. Relative motion, text, styles and OSC pass through.
POSITION = re.compile(rb"\x1b\[(\d*)(?:;(\d*))?([Hfdr])")
PARTIAL = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*)?\Z")
INCOMPLETE_TEXT = re.compile(
    rb"(?:[\xc2-\xdf]|[\xe0-\xef][\x80-\xbf]?|[\xf0-\xf4][\x80-\xbf]{0,2})\Z"
)
CLEAR = re.compile(rb"\x1b\[\??(?:1|2)?J")
REPORT = re.compile(r"\033\[(\d+);(\d+)R")


class Viewport:
    def __init__(self):
        self.top = 0
        self.height = 0

    def margins(self):
        return f"\033[{self.top + 1};{self.top + self.height}r".encode()

    def resize(self, top, height):
        self.top, self.height = top, height
        if not top:
            return b"\033[r\033[2J\033[H"
        return self.margins() + f"\033[2J\033[{top + 1};1H".encode()

    def translate(self, match):
        start = self.top + (int(match[1] or 1) or 1)
        cmd = match[3]
        if cmd == b"r":
            end = self.top + (int(match[2] or 0) or self.height)
            # DECSTBM also homes the cursor on the physical terminal.
            return f"\033[{start};{end}r\033[{self.top + 1};1H".encode()
        if cmd == b"d":
            return f"\033[{start}d".encode()
        return f"\033[{start};{int(match[2] or 1)}".encode() + cmd

    @staticmethod
    def split(data):
        # An OS read can split a CSI or a UTF-8 character. Never insert a
        # graph redraw or a completion in the middle of either sequence.
        match = PARTIAL.search(data, max(0, len(data) - 48))
        if not match and data and data[-1] >= 128:
            match = INCOMPLETE_TEXT.search(data, max(0, len(data) - 3))
        return (data[: match.start()], data[match.start() :]) if match else (data, b"")

    def output(self, data):
        return POSITION.sub(self.translate, data) if b"\033" in data else data

    def reply(self, raw):
        if self.top and (match := REPORT.fullmatch(raw)):
            return f"\033[{max(1, int(match[1]) - self.top)};{match[2]}R"
        return raw

    def release(self, inline):
        top, self.top = self.top, 0
        cleanup = b"\0337\033[r"
        if inline:
            cleanup += b"".join(
                f"\033[{row};1H\033[0m\033[2K".encode() for row in range(1, top + 1)
            )
        return cleanup + b"\0338"
