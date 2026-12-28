"""Contextual project actions. Menu choices and shortcuts share one dispatcher."""

from dataclasses import dataclass

from branch_pages import branches, describe
from canvas import Canvas, SELECTED, TEAL, TEXT, preview, excerpt
from components import label, plain
from context_pages import revision
from context_selector import dependency_order
from graph import is_key
from keys import ENTER, ESC, Picker
from panel import BOLD, RESET, RULE, fit, prose
from reviews import ReviewPath


@dataclass(frozen=True)
class ReviewTarget:
    """Opening the original review must never move the working selection."""

    source: int
    owner: int
    via: int | None
    candidate: int | None = None
    path: ReviewPath | None = None

    def open(self, ui, *, at=None):
        from impact import Impact

        board = ui.board
        board.refresh()
        board.check_review(board.rows, (self.source, self.owner))
        if self.via is not None:
            row = board.rows.get(self.via, {})
            pending = board.reviews.includes(row, self.owner)
        elif self.candidate is not None:
            pending = (
                self.source in board.recovery.by_node.get(self.candidate, {}).values()
            )
        else:
            pending = board.pending_intents(self.source)
        if not pending:
            raise ValueError("Review changed. Open the card again.")
        if self.path:
            if board.path_review(self.source, self.path.tip) != self.path:
                raise ValueError("Review changed. Open the card again.")
            ui.dialog = Impact(ui, board.review_before(self.source), path=self.path)
            return
        # A route can come from a distant prerequisite. Only the card
        # actually under the cursor can supply an opening position.
        if (
            at is not None
            and self.source not in board.recovery.by_node.get(at, {}).values()
        ):
            at = None
        ui.dialog = Impact(ui, board.review_before(self.source), candidate=at)


def review_options(view, included):
    """Offer each live review once, closest pending prerequisite first."""
    sources = view.graph.review_sources
    entries = {}
    for via in included:
        source = sources.get(via)
        # A second edit can have no children of its own when every
        # downstream choice is still waiting on an earlier review.
        if source is None:
            row = view.board.rows.get(via, {})
            if row.get("review_span") and (
                row.get("correction") or via in view.board.reviews.at_source
            ):
                source = via
        if not source or source == view.node or source in entries:
            continue
        row = view.board.rows[source]
        entries[source] = (
            ReviewTarget(source, row["review_span"][0], via),
            f"Review from {label(source)}",
            "See all changes from this edit before continuing the review.",
        )
    if view.board.intent_reviews:
        routes = {n: None for n in included if n in view.board.intent_reviews}
        for n in included:
            for source in view.board.recovery.by_node.get(n, {}).values():
                routes.setdefault(source, n)
        for source, candidate in routes.items():
            if source in entries or source == view.node:
                continue
            row = view.board.rows[source]
            if span := row.get("review_span"):
                entries[source] = (
                    ReviewTarget(source, span[0], None, candidate),
                    f"Review from {label(source)}",
                    "Check user constraints left without a scope after this edit.",
                )
    return list(entries.values())


def path_option(board, tip):
    """Only ask for the original edit when several reach this report."""
    options = []
    for path in board.path_reviews(tip):
        source = path.source
        action = ReviewTarget(source, path.receipt, path.nodes[0], path=path)
        title = " ".join(plain(board.rows[source]["value"]["decision"]).split())
        name = f"{label(source)}   {title}"
        if path.read_only_tip:
            hint = f"Check {len(path.nodes)} from {label(source)}. Keep {label(tip)} read-only."
        elif path.outside:
            hint = f"Check {label(tip)} and its inputs. Leave {path.outside} for later."
        else:
            hint = f"Check {label(tip)}. Leave the other edits open."
        options.append((action, name, hint))
    if len(options) == 1:
        action, _, hint = options[0]
        return action, "Review this path", hint
    if options:
        return (
            options,
            "Review this path",
            f"Choose one of {len(options)} edits behind {label(tip)}.",
        )


@dataclass(frozen=True)
class BranchTarget:
    node: int
    version: tuple
    origins: tuple

    def open(self, view):
        board = view.board
        board.refresh()
        if (
            self.version != revision(board)
            or self.origins != branch_sources(view)
            or not branches(board.rows, self.origins, (self.node,))
        ):
            raise ValueError("Branches changed. Open the list again.")
        view.visit(self.node)


@dataclass(frozen=True)
class BlockerTarget:
    node: int

    def open(self, view):
        view.board.refresh()
        if self.node not in view.board.workspace_paths.blockers(view.node):
            raise ValueError("Inputs changed. Open this card again.")
        view.visit(self.node)


def branch_sources(view):
    if selected := view.prompt_selection():
        return selected
    work = view.panel.composer.work if view.panel.composer else ()
    return work if work and work[0] == view.node else (view.node,)


class BranchOptions:
    """Format just the visible rows, even for a project with a wide fork."""

    def __init__(self, view):
        self.origins = branch_sources(view)
        self.board = view.board
        self.version = revision(self.board)
        candidates = view.graph.derived.get(view.node, ())
        self.nodes = branches(self.board.rows, self.origins, reversed(candidates))

    def __len__(self):
        return len(self.nodes)

    def __getitem__(self, index):
        node = self.nodes[index]
        action = BranchTarget(node, self.version, self.origins)
        item = describe(node, self.board.selection_rows[node])
        status = {
            "unavailable": "Unavailable here",
            "needs_review": "Needs review",
            "user_edit": "Edit pending",
        }.get(item.get("status"))
        text = plain(item.get("decision", "")).replace("\n", " ")
        title = status or ("★ " if item.get("key") else "") + text
        return action, f"{label(node)}  {title}", text or status


@dataclass(frozen=True)
class InputTarget:
    source: int
    tip: int
    version: tuple

    def open(self, view):
        board = view.board
        board.refresh()
        if (
            view.node != self.tip
            or self.version != revision(board)
            or self.source not in board.editable_inputs(self.tip)
        ):
            raise ValueError("Inputs changed. Open the card again.")
        view.panel.begin(board.rows[self.source], edit_tip=self.tip)


class InputOptions:
    """Show key decisions first. Leave the cursor and saved work at their cards."""

    def __init__(self, view):
        self.rows = view.board.rows
        self.version = revision(view.board)
        self.tip = view.node
        self.nodes = sorted(
            view.board.editable_inputs(self.tip),
            key=lambda n: (n not in view.graph.keys, n),
        )

    def __len__(self):
        return len(self.nodes)

    def __getitem__(self, index):
        node = self.nodes[index]
        row = self.rows[node]
        text = " ".join(plain(row["value"]["decision"]).split())
        title = plain(row["value"].get("title") or text)
        star = "★ " if is_key(row) else ""
        action = InputTarget(node, self.tip, self.version)
        return action, f"{label(node)}  {star}{title}", text


SUBMENUS = (list, BranchOptions, InputOptions)


@dataclass(frozen=True)
class RemoveLink:
    source: int
    source_revision: int
    target: int
    target_revision: int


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
        self.canvas.overview = view.canvas.overview
        self.canvas.origin = view.canvas.origin
        self.title = label(node)
        self.text = (
            row["value"]["decision"] if node > 0 else view.parts.items[node]["text"]
        )
        held = node in view.panel.held
        repair = enabled and held and node in view.board.workspace_paths.repairable
        cause = (
            view.board.workspace_paths.nearest.get(node) if enabled and held else None
        )
        if repair:
            self.text = (
                "This decision joins reports from different working directories."
            )
        elif cause and cause in view.board.workspace_paths.repairable:
            self.text = f"Check the mixed inputs at {label(cause)}."
        elif held:
            self.text = "Open in the original working directory to edit this decision."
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
            if repair:
                options.append(
                    (
                        "repair",
                        "Repair dependencies",
                        "Preview which inputs to keep here and which to disconnect.",
                    )
                )
            elif cause and cause != node:
                paths = view.board.workspace_paths
                blockers = [
                    (
                        BlockerTarget(n),
                        f"Go to {label(n)}",
                        (
                            "Preview a repair for mixed inputs."
                            if n in paths.repairable
                            else "Cites a report in another directory."
                        ),
                    )
                    for n in paths.blockers(node)
                ]
                if len(blockers) <= 2:
                    options.extend(blockers)
                else:
                    options.append(blockers[0])
                    options.append(
                        (
                            blockers[1:],
                            "Other blockers",
                            "Inspect another input path for this decision.",
                        )
                    )
            reviews = review_options(view, included)
            focused = (
                path_option(view.board, node)
                if reviews and node > 0 and not held
                else None
            )
            if len(reviews) == 1:
                options.extend(reviews)
            elif reviews:
                options.append(
                    (
                        reviews,
                        (
                            "Review all branches"
                            if focused
                            else "Review changes on this path"
                        ),
                        "Choose one edit to see all its branches.",
                    )
                )
            if node > 0 and not held:
                if focused:
                    options.append(focused)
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
        if not view.timeline and not view.inspect:
            options.append(
                (
                    "scale",
                    "Zoom in" if view.canvas.overview else "Zoom out",
                    (
                        "Show cards around this node."
                        if view.canvas.overview
                        else "See the graph as symbols with details on the right."
                    ),
                )
            )
            if view.canvas.overview and enabled:
                options.append(
                    (
                        "pixels",
                        "Pixel map",
                        "Show a live graph in this terminal or check image support.",
                    )
                )
        if enabled and node > 0 and not held and (inputs := InputOptions(view)):
            options.append(
                (
                    inputs,
                    "Edit an input",
                    f"Change a prerequisite and review only the path to {label(node)}.",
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
            if node > 0 and not held:
                more.append(
                    (
                        "trials",
                        "Explore alternatives",
                        "Compare choices locally or try one in a separate Git worktree.",
                    )
                )
            if node > 0:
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
                for target in view.graph.related(node):
                    other = view.board.rows[target]
                    more.append(
                        (
                            RemoveLink(node, self.revision, target, other["revision"]),
                            "Remove link to " + label(target),
                            view.panel.card_text(target),
                        )
                    )
            options.append(
                (
                    more,
                    "More actions",
                    (
                        "Notes, selection, alternatives and key marks."
                        if node > 0 and not held
                        else (
                            "Notes, selection and key marks."
                            if held
                            else "Notes and selection."
                        )
                    ),
                )
            )
        elif not view.board.read_only:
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
        if (
            enabled
            and view.graph.derived.get(node)
            and (targets := BranchOptions(view))
        ):
            origin = " + ".join(map(label, targets.origins[:3]))
            if len(targets.origins) > 3:
                origin += f" + {len(targets.origins) - 3} more"
            title = "here" if len(targets.origins) == 1 else origin
            options.append(
                (
                    targets,
                    f"Branches from {title} · {len(targets)}",
                    f"Preview one decision started from {origin}. Working stays in place.",
                )
            )
        browse = [("read", "Read all", "Scroll through choices, notes and replies.")]
        if not view.timeline and not view.canvas.overview:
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
            back = "Return from branch" if view.trail[-1][1] else "Return from link"
            browse.append(("return", back, "Go back to the previous card."))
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
            if isinstance(command, SUBMENUS):
                self.parent = self.title, self.picker
                if isinstance(command, InputOptions):
                    name += f" · {label(command.tip)}"
                self.title, self.picker = name, Picker(command)
            elif key == ENTER or (
                not isinstance(command, RemoveLink)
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
        if height >= size + 5:
            for s in excerpt(preview(self.text, cols), cols, 2):
                line(TEXT, s)
            line(RULE, "─" * cols)
        room = height - len(lines)
        # Keep the items fixed while the highlighted action changes.
        hint_rows = min(3, max(0, room - size - 1))
        if isinstance(self.picker.rows, (BranchOptions, InputOptions)) and room >= 5:
            hint_rows = min(3, room - 4)
        if hint_rows:
            room -= hint_rows + 1
        spaced = room >= 2 * size - 1
        count = min(size, room)
        for i, (active, prefix, (action, name, _)) in enumerate(
            self.picker.visible(count)
        ):
            if spaced and i:
                line("", "")
            caption = prefix + name + (" ›" if isinstance(action, SUBMENUS) else "")
            line(SELECTED if active else TEXT, caption)
        if hint_rows:
            line(RULE, "─" * cols)
            note = self.picker.rows[self.picker.index][2]
            for s in excerpt(list(prose(note, cols)), cols, hint_rows):
                line(TEAL, s)
        return lines + [" " * width] * (height - len(lines))
