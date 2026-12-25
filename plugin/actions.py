"""Contextual project actions. Menu choices and shortcuts share one dispatcher."""

from canvas import Canvas, SELECTED, TEAL, TEXT, preview, excerpt
from components import label
from context_selector import dependency_order
from graph import is_key
from keys import ENTER, ESC, Picker
from panel import BOLD, RESET, RULE, fit, prose


class Actions:
    def __init__(self, view):
        node = view.node
        enabled = view.board.enabled
        row = view.board.rows[view.number]
        self.revision = row["revision"]
        self.parent = None
        # Opening a drawer must not pan the full map or change its arrow navigation.
        self.canvas = Canvas()
        self.canvas.compact = view.canvas.compact
        self.canvas.origin = view.canvas.origin
        self.title = label(node)
        self.text = (
            row["value"]["decision"] if node > 0 else view.parts.items[node]["text"]
        )
        options = []
        if enabled:
            count = len(set(view.picks) | {node})
            sources = (node, *view.picks)
            included = tuple(
                dependency_order(view.graph.parents, map(view.parts.root, sources))
            )
            names = " ".join(label(n) for n in included[:6])
            if len(included) > 6:
                names += f" +{len(included)-6}"
            options.append(
                (
                    "work",
                    "Work from here" if count == 1 else f"Work from {count} cards",
                    (
                        f"Chat and /goal will use {names}, then follow new decisions."
                        if view.panel.bridge.native
                        else f"Chat only · Use {names}, then follow new decisions. Full history stays visible."
                    ),
                )
            )
            if node > 0:
                options.append(
                    (
                        "edit",
                        "Edit decision",
                        "Preview what changes, then send your correction to Main.",
                    )
                )
                if node in view.panel.candidates:
                    options.append(
                        (
                            "accept",
                            "Accept locally",
                            "Move to Processed without sending a message.",
                        )
                    )
        options.append(
            (
                "details",
                "Close details" if view.inspect else "View details",
                (
                    "Return to the map."
                    if view.inspect
                    else (
                        "Read the choice, reason and impact."
                        if node > 0
                        else "Read the full note or conversation."
                    )
                ),
            )
        )
        if enabled:
            if view.panel.composer:
                options.append(
                    (
                        "ask",
                        "Ask once",
                        "Save the reply here. Keep the current working position.",
                    )
                )
                if view.panel.composer.caption:
                    options.append(
                        (
                            "unfocus",
                            "Use full conversation",
                            "Clear the working position for chat and /goal.",
                        )
                    )
            more = [
                (
                    "note",
                    "Add a note",
                    "Save a note or file path locally. Nothing is sent.",
                ),
                (
                    "pick",
                    (
                        "Remove from selection"
                        if node in view.picks
                        else "Select to combine"
                    ),
                    "Include these cards together when you continue.",
                ),
            ]
            if view.picks:
                more.append(
                    ("unpick_all", "Clear selection", "Keep the cards on the map.")
                )
            if node > 0:
                more.append(
                    (
                        "trials",
                        "Explore alternatives",
                        "Compare choices locally or try one in a separate Git worktree.",
                    )
                )
                more.append(
                    (
                        "mark",
                        "Remove key mark" if is_key(row) else "Mark as key",
                        "Your choice takes priority over the automatic mark.",
                    )
                )
                if row.get("key_override") is not None:
                    more.append(
                        (
                            "auto",
                            "Let Main mark key decisions",
                            "Reset your override on this choice.",
                        )
                    )
            options.append(
                (
                    more,
                    "More actions",
                    (
                        "Notes, selection, alternatives and key marks."
                        if node > 0
                        else "Notes and selection."
                    ),
                )
            )
        else:
            options.append(
                ("enable", "Turn on tracking", "Enable decisions for this chat.")
            )
        if enabled and node > 0 and row.get("review_span"):
            options.append(
                (
                    "review",
                    "Review changes",
                    "See downstream results or continue an unfinished review.",
                )
            )
        browse = [("read", "Read all", "Scroll through choices, notes and replies.")]
        if not view.timeline:
            browse.append(
                (
                    "zoom",
                    "Show full cards" if view.canvas.compact else "Show compact cards",
                    "Change how much text each card shows.",
                )
            )
        browse.append(
            (
                "timeline",
                "Show map" if view.timeline else "Show timeline",
                "Switch between the map and time order.",
            )
        )
        if view.panel.candidates:
            browse.append(
                ("next", "Next open decision", "Review flagged choices first.")
            )
        if view.graph.key_path:
            browse.append(("next_key", "Next key decision", "Jump to a starred card."))
        target = view.link()
        if target:
            browse.append(
                ("link", "Follow link to " + label(target), "Visit a connected card.")
            )
        if view.trail:
            browse.append(
                ("return", "Return from link", "Go back to the previous card.")
            )
        if view.graph.frontier_path:
            browse.append(
                (
                    "frontier",
                    "Next frontier",
                    "Jump between branch ends at any depth.",
                )
            )
        options.append(
            (browse, "Explore project", "Read all, change views or follow links.")
        )
        self.link_preview = []
        if proposal := view.suggested_link():
            source, hint = proposal
            target = hint["id"]
            for p in (source, target):
                choice = view.board.rows[p]["value"]
                self.link_preview.append(
                    f"{label(p)}  " + (choice.get("title") or choice["decision"])
                )
            self.link_preview.append(hint["reason"])
            options.append(
                (
                    [
                        (
                            ("add_link", source, hint),
                            "Add link",
                            "Navigation only. Context and review stay unchanged.",
                        ),
                        (
                            ("dismiss_link", source, hint),
                            "Dismiss suggestion",
                            "Hide this suggestion while both choices stay the same.",
                        ),
                    ],
                    f"Review link {label(source)} ↔ {label(target)}",
                    hint["reason"],
                )
            )
        self.picker = Picker(options)

    def choose(self, key):
        selected = self.picker.choose(key)
        if selected == ESC:
            if self.parent is None:
                return ESC
            self.title, self.picker = self.parent
            self.parent = None
        elif selected:
            command, name, _ = selected
            if isinstance(command, list):
                self.parent = self.title, self.picker
                self.title, self.picker = name, Picker(command)
            elif key == ENTER or (
                not isinstance(command, tuple)
                and command not in {"enable", "accept", "mark", "auto"}
            ):
                return command

    def render(self, height, width):
        pad = 2 if width >= 29 else 0
        cols = width - pad * 2
        lines = []

        def line(style, text):
            lines.append(style + fit(" " * pad + text, width) + RESET)

        size = len(self.picker.rows)
        if height >= 3:
            title = "‹ " + self.title if self.parent else self.title + "   Actions"
            line(TEAL + BOLD, title)
        if isinstance(self.picker.rows[0][0], tuple):
            space = height - len(lines) - size - 1
            if space >= 3:
                for i, part in enumerate(self.link_preview):
                    limit = min(4, space) if i == 2 else min(2, space // (3 - i))
                    for s in excerpt(preview(part, cols), cols, limit):
                        line(TEAL if i == 2 else TEXT, s)
                        space -= 1
                line(RULE, "─" * cols)
        elif height >= size + 5:
            for s in excerpt(preview(self.text, cols), cols, 2):
                line(TEXT, s)
            line(RULE, "─" * cols)
        room = height - len(lines)
        # Keep the items fixed while the highlighted action changes.
        hint_rows = min(3, max(0, room - size - 1))
        spaced = room - hint_rows >= 2 * size
        count = min(size, room)
        for i, (active, prefix, (action, name, _)) in enumerate(
            self.picker.visible(count)
        ):
            if spaced and i:
                line("", "")
            caption = prefix + name + (" ›" if isinstance(action, list) else "")
            line(SELECTED if active else TEXT, caption)
        if hint_rows:
            line(RULE, "─" * cols)
            note = self.picker.rows[self.picker.index][2]
            for s in excerpt(list(prose(note, cols)), cols, hint_rows):
                line(TEAL, s)
        return lines + [" " * width] * (height - len(lines))
