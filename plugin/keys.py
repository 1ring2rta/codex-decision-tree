"""Default Codex bindings, scoped to focused controls in the adapter."""

ESC, ENTER = "\033", "\r"
UP, DOWN, RIGHT, LEFT = "\033[A", "\033[B", "\033[C", "\033[D"
HOME, END, DELETE, PGUP, PGDN = "\033[H", "\033[F", "\033[3~", "\033[5~", "\033[6~"
TRANSCRIPT = "\x14"

# codex-rs/tui/src/keymap.rs, ListKeymap. Do not apply to typing or chat.
LIST = {
    "k": UP,
    "\x10": UP,
    "\x0b": UP,
    "j": DOWN,
    "\x0e": DOWN,
    "\x0a": DOWN,
    "\x08": LEFT,
    "\x0c": RIGHT,
    "\x02": PGUP,
    "\x06": PGDN,
    "\x03": ESC,
}


def scroll(key, offset, page):
    """PagerKeymap. Return None when this key is not a scrolling motion."""
    if key == HOME:
        return 0
    if key == END:
        return float("inf")
    half = max(1, page // 2)
    steps = {
        UP: -1,
        "k": -1,
        DOWN: 1,
        "j": 1,
        PGUP: -page,
        "\x02": -page,
        PGDN: page,
        "\x06": page,
        " ": page,
        "\x15": -half,
        "\x04": half,
    }
    if key in steps:
        return max(0, offset + steps[key])


class Picker:
    """Non-searchable Codex lists number the first nine enabled rows."""

    def __init__(self, rows):
        self.rows = rows
        self.index = 0

    def choose(self, key):
        key = LIST.get(key, key)
        count = len(self.rows)
        if isinstance(key, int):
            if 0 <= key < count:
                self.index = key
                return self.rows[key]
            return
        if key == ESC:
            return ESC
        if key in (UP, DOWN):
            self.index = (self.index + (1 if key == DOWN else -1)) % count
        elif key in (HOME, PGUP):
            self.index = 0
        elif key in (END, PGDN):
            self.index = count - 1
        elif len(key) == 1 and "1" <= key <= "9" and int(key) <= count:
            self.index = int(key) - 1
            return self.rows[self.index]
        elif key == ENTER:
            return self.rows[self.index]

    def first(self, count):
        return max(0, min(self.index - count // 2, len(self.rows) - count))

    def visible(self, count):
        first = self.first(count)
        for i in range(first, min(len(self.rows), first + count)):
            active = i == self.index
            yield active, ("›" if active else " ") + f" {i+1}. ", self.rows[i]
