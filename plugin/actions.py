"""Contextual project actions. Menu choices and shortcuts share one dispatcher."""

from copy import copy
from dataclasses import dataclass
from functools import cached_property
from itertools import chain, islice

from branch_pages import branches, describe, origin_preview
from canvas import SELECTED, TEAL, TEXT, preview, excerpt
from components import label, plain
from compose import MAX_WORK
from context_pages import revision
from context_selector import dependency_order, targets_by_input
from graph import is_key
from keys import ENTER, ESC, Picker
from neighbors import Neighborhood
from panel import BOLD, RESET, RULE, cell_width, fit, pair, prose
from questions import reask_plan
from reviews import ReviewPath


@dataclass(frozen=True)
class ReviewTarget:
    """Opening the original review must never move the working selection."""

    source: int
    owner: int
    via: int | None
    candidate: int | None = None
    path: ReviewPath | None = None
    saved: bool = False

    @classmethod
    def for_path(cls, path, *, saved=False):
        return cls(path.source, path.receipt, path.nodes[0], path=path, saved=saved)

    def refresh(self, view):
        """A map count can only open the same unambiguous selection."""
        view.board.refresh(expected_nodes=self.path.targets if self.saved else None)
        view.sync()
        if not view.board.enabled or view.selected_review != self:
            raise ValueError("Review changed. Check the selection again.")

    def open(self, ui, *, at=None, shortcut=False):
        from impact import Impact

        board = ui.board
        if shortcut:
            self.refresh(ui.project)
        elif self.path and self.path.also:
            ui.project.refresh_targets(self.path.tip, self.path.also)
        else:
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
            if (
                not shortcut
                and board.path_review(self.source, self.path.tip, also=self.path.also)
                != self.path
            ):
                raise ValueError("Review changed. Open the card again.")
            ui.dialog = Impact(
                ui,
                board.path_before(self.path),
                path=self.path,
                shortcut=self if shortcut else None,
            )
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
    reviews = view.board.reviews
    if not (
        sources or reviews.at_source or reviews.corrections or view.board.intent_reviews
    ):
        return []
    if view.board.intent_reviews:
        # Only a review of user constraints needs to revisit these paths.
        included = tuple(included)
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


def path_option(view, tip, *, also=(), selected=None):
    """Only ask for the original edit when several reach this report."""
    options = []
    title = "Review selected paths" if also else "Review this path"
    board = view.board
    paths = (
        (selected.path,)
        if selected
        else board.path_reviews(tip, also=also, parents=view.graph.parents)
    )
    for path in paths:
        source = path.source
        action = ReviewTarget.for_path(path)
        text = " ".join(plain(board.rows[source]["value"]["decision"]).split())
        name = f"{label(source)}   {text}"
        if also:
            hint = f"{len(path.nodes)} to review from {label(source)} across {len(path.targets)} results. {path.outside} for later."
        elif path.read_only_tip:
            hint = f"Check {len(path.nodes)} from {label(source)}. Keep {label(tip)} read-only."
        elif path.outside:
            hint = f"Check {label(tip)} and its inputs. Leave {path.outside} for later."
        else:
            hint = f"Check {label(tip)}. Leave the other edits open."
        options.append((action, name, hint))
    if len(options) == 1:
        action, _, hint = options[0]
        return action, title, hint
    if options:
        return (
            options,
            title,
            (
                f"Choose one of {len(options)} edits behind {len(also)+1} results."
                if also
                else f"Choose one of {len(options)} edits behind {label(tip)}."
            ),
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
            or self.origins != view.action_nodes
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


@dataclass(frozen=True)
class OriginTarget:
    work: tuple
    add: tuple
    version: tuple

    @classmethod
    def option(cls, view):
        ui, board = view.panel, view.board
        if not (ui.workspace and ui.composer and board.enabled):
            return
        work = view.action_nodes
        result = origin_preview(board, work, ui.composer.patches.replaced, MAX_WORK)
        if result:
            add, count, paths, examples = result
            version = revision(board), board.files.generation
            ids = " + ".join(map(label, add))
            names = ", ".join(plain(p.rsplit("/", 1)[-1]) for p in examples)
            cards = "decision" if count == 1 else "decisions"
            files = "file hint" if paths == 1 else "file hints"
            hint = f"+{count} {cards} · +{paths} {files} · {names}"
            return cls(work, add, version), f"Preview with {ids}", hint

    def open(self, view):
        view.board.refresh()
        fresh = self.option(view)
        if not fresh or fresh[0] != self:
            raise ValueError("Inputs changed. Open the card again.")
        view.visit(view.node)
        view.picks = dict.fromkeys((*self.work[1:], *self.add))
        view.inspect = False


class BranchOptions:
    """Format just the visible rows, even for a project with a wide fork."""

    def __init__(self, view):
        self.origins = view.action_nodes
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


@dataclass(frozen=True, slots=True)
class InputTarget:
    source: int
    tip: int
    version: tuple
    also: tuple[int, ...] = ()
    selection: tuple[int, ...] = ()
    saved: bool = False
    review: int | None = None

    @classmethod
    def projected(cls, view, preview, *, only=None):
        """Only choices actually supplied by this request can become drafts."""
        group = preview.nodes
        if (
            group != view.action_nodes
            or not group
            or any(n <= 0 for n in group)
            or (len(group) > 1 and not view.review_picks)
        ):
            return {}
        board = view.board
        summary = preview.summary
        inputs = {}
        for n, item in zip(summary.order, summary.items):
            if only is not None and n != only:
                continue
            if origin := summary.review.get(n):
                source = board.reviews.sources.get(n)
                if (
                    source
                    and label(source) == origin
                    and board.reviewable_source(source)
                ):
                    inputs[n] = source
            elif item.decision and n not in group and board.editable_input(n):
                inputs[n] = None
        paths = targets_by_input(
            view.graph.parents, group, inputs, include_results=True
        )
        available = {n for n in group if board.available_targets((n,))}
        version = revision(board)
        saved = not view.prompt_selection() and group == view.panel.composer.work
        return {
            label(n): cls(n, tips[0], version, tips[1:], group, saved, inputs[n])
            for n, tips in paths.items()
            if available.issuperset(tips) and inputs[n] not in tips
        }

    def refresh(self, view):
        if not self.selection:
            view.refresh_targets(self.tip, self.also)
            return
        # A result outside this edit can still be part of the preview. Check
        # that full selection rather than silently switching to a new one.
        board = view.board
        board.refresh(expected_nodes=self.selection if self.saved else None)
        # A new request can omit the text. A graph edit can change which
        # results use it. An unrelated edit need not invalidate a draft.
        view.sync()
        preview = view.context_preview
        preview.update(view, workspace=view.panel.workspace)
        current = self.projected(view, preview, only=self.source).get(
            label(self.source)
        )
        if (
            not current
            or self.selection != current.selection
            or self.review != current.review
            or (self.tip, self.also) != (current.tip, current.also)
        ):
            raise ValueError("Inputs changed. Check the list again.")

    def open(self, view):
        board = view.board
        self.refresh(view)
        if self.version != revision(board):
            raise ValueError("Inputs changed. Open the card again.")
        if self.review:
            from impact import Impact

            path = board.path_review(
                self.review, self.tip, also=self.also, include_full=True
            )
            if not path or self.source not in path.nodes:
                raise ValueError("Review changed. Check the list again.")
            view.panel.dialog = Impact(
                view.panel, board.path_before(path), path=path, shortcut=self
            )
            return
        if not self.selection and self.source not in board.editable_inputs(
            self.tip, also=self.also
        ):
            raise ValueError("Inputs changed. Open the card again.")
        view.panel.begin(board.rows[self.source], edit_input=self)


class InputOptions:
    """Keep the cursor on the result while choosing a prerequisite to edit."""

    @classmethod
    def action(cls, view, *, also=()):
        # Two candidates establish that a picker is useful. Leave the
        # rest of a long path untouched until the picker actually opens.
        inputs = view.board.editable_inputs(view.node, also=also)
        first = tuple(islice(inputs, 2))
        if not first:
            return
        tip = view.node
        hint = (
            f"Review the paths to these {len(also)+1} results together."
            if also
            else f"Review only the path to {label(tip)}."
        )
        scope = f" for {label(tip)}" if not also and view.review_picks else ""
        if len(first) == 1:
            node = first[0]
            target = InputTarget(node, tip, revision(view.board), also)
            if also:
                return target, f"Edit shared input {label(node)}", hint
            return target, f"Edit input {label(node)}{scope}", hint
        name = "Edit a shared input" if also else "Edit an input" + scope
        return cls(view, also, chain(first, inputs)), name, hint

    def __init__(self, view, also, inputs):
        self.rows = view.board.rows
        self.version = revision(view.board)
        self.tip = view.node
        self.also = also
        self.keys = view.graph.keys
        self.inputs = inputs

    @cached_property
    def nodes(self):
        nodes = list(self.inputs)
        if len(nodes) <= 9:
            return sorted(nodes, key=lambda n: (n not in self.keys, n))
        # On longer paths, start with the inputs visible in Connections.
        # A shared input has to be direct for every selected result.
        direct = set(self.rows[self.tip]["value"].get("depends_on", ()))
        for n in self.also:
            direct.intersection_update(self.rows[n]["value"].get("depends_on", ()))
        nodes.sort(key=lambda n: 0 if n in direct else 1 if n in self.keys else 2)
        return nodes

    def __len__(self):
        return len(self.nodes)

    def search_text(self, node):
        value = self.rows[node]["value"]
        return " ".join((value.get("title", ""), value["decision"])).casefold()

    def __getitem__(self, index):
        node = self.nodes[index]
        row = self.rows[node]
        text = " ".join(plain(row["value"]["decision"]).split())
        title = plain(row["value"].get("title") or text)
        star = "★ " if is_key(row) else ""
        action = InputTarget(node, self.tip, self.version, self.also)
        return action, f"{label(node)}  {star}{title}", text


class InputSearch(Picker):
    """Like a searchable Codex list, reserve printable keys for the filter."""

    def __init__(self, options):
        self.nodes = options.nodes
        # A filter lives only in this visit to the submenu.
        super().__init__(copy(options))
        self.query = ""

    @cached_property
    def text(self):
        # Materialize only on a word search, never for an address or a scroll.
        return {n: self.rows.search_text(n) for n in self.nodes}

    def match(self):
        q = self.query.strip().casefold()
        if not q or q == "d":
            return self.nodes
        digits = q.removeprefix("d")
        if digits.isascii() and digits.isdigit():
            exact = int(digits)
            prefix = "D" + digits
            hits = [n for n in self.nodes if label(n).startswith(prefix) and n != exact]
            if exact in self.nodes:
                hits.insert(0, exact)
            return hits
        return [n for n, text in self.text.items() if q in text]

    def field(self, cols):
        # Keep the typing position visible, including with a wide IME.
        if not self.query:
            return "Type an ID or text to filter", 0
        prefix = "Find  " if cols >= 24 else ""
        query = self.query
        room = max(1, cols - len(prefix) - 1)
        if cell_width(query) > room:
            query = fit(query[::-1], room)[::-1]
        text = prefix + query
        return text, cell_width(text)

    def choose(self, key):
        if key in ("\x7f", "\x08"):
            self.query = self.query[:-1]
        elif key == "\x15":
            self.query = ""
        elif isinstance(key, str) and key and key.isprintable():
            self.query = (self.query + key)[:240]
        elif self.rows or key in (ESC, "\x03"):
            return super().choose(key)
        else:
            return
        self.index = 0
        self.rows.nodes = self.match()


@dataclass(frozen=True)
class RemoveLink:
    source: int
    source_revision: int
    target: int
    target_revision: int


class MoreOptions:
    """Format only visible link actions, using the revisions that opened the menu."""

    def __init__(self, view, actions, related):
        self.base = self.actions = actions
        rows = view.board.rows
        self.source = rows[view.number]
        self.related = tuple(map(rows.__getitem__, related))
        self.panel = view.panel

    def prepare(self, view):
        self.actions = self.base
        if option := OriginTarget.option(view):
            self.actions = [*self.base, option]

    def __len__(self):
        return len(self.actions) + len(self.related)

    def __getitem__(self, index):
        if index < 0:
            index += len(self)
            if index < 0:
                raise IndexError(index)
        if index < len(self.actions):
            return self.actions[index]
        target = self.related[index - len(self.actions)]
        command = RemoveLink(
            self.source["id"], self.source["revision"], target["id"], target["revision"]
        )
        return (
            command,
            "Remove link to " + label(target["id"]),
            self.panel.card_text(target["id"]),
        )


SUBMENUS = (list, BranchOptions, InputOptions, MoreOptions)


def jumps(view):
    """Combine identical one-card destinations without ranking a long path."""
    graph, node = view.graph, view.node
    rows = {}
    roles = {}
    for cards, action, name, hint in (
        (view.panel.candidates, "next", "Open", "Review flagged choices first."),
        (graph.keys, "next_key", "Key", "Jump to a starred card."),
        (
            graph.frontier,
            "frontier",
            "Frontier",
            "Jump between branch ends at any depth.",
        ),
    ):
        count = len(cards) - (node in cards)
        if not count:
            continue
        title = "Next " + name.lower() + (" decision" if action != "frontier" else "")
        if count > 1:
            rows[action] = action, title, hint
            continue
        target = next(n for n in cards if n != node)
        roles.setdefault(target, []).append(name)
        if target not in rows or action == "next_key":
            rows[target] = (
                action,
                title + "  " + label(target),
                view.panel.card_text(target),
            )
    for target, row in rows.items():
        if len(roles.get(target, ())) > 1:
            yield row[0], row[1], " · ".join(roles[target])
        else:
            yield row


class Actions:
    def inputs_changed(self, board):
        rows = self.picker.rows
        return isinstance(rows, InputOptions) and rows.version != revision(board)

    def __init__(self, view):
        node = view.node
        enabled = view.board.enabled
        single = view.single_card
        row = view.board.rows[view.number]
        self.revision = row["revision"]
        self.parent = None
        self.controls = view.controls
        self.confirm = False
        self.neighbors = Neighborhood(view)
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
            sources = view.prompt_selection() or (node,)
            work = "Work from here"
            if len(sources) > 1:
                work = f"Work from {len(sources)} cards"
            elif len(view.action_nodes) > 1:
                work = f"Work from {label(node)} only"
            names = " + ".join(map(label, sources))
            options.append(
                (
                    "work",
                    work,
                    (
                        f"Chat and /goal follow {names}."
                        if view.panel.bridge.native
                        else f"Chat follows {names} · Full history"
                    ),
                )
            )
            if (
                node < 0
                and view.parts.links[node].sources
                and len(view.action_nodes) == 1
                and view.panel.composer
                and (
                    plan := reask_plan(
                        view.parts, view.panel.composer.decision_index(), node
                    )
                )
            ):
                options.append(
                    (
                        plan,
                        "Ask again",
                        "Check the current inputs before asking the same question.",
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
            reviews = review_options(
                view,
                dependency_order(view.graph.parents, map(view.parts.root, sources)),
            )
            selected = view.selected_review
            more = []
            also = view.review_picks
            if not held and also:
                # The cursor's report may already be checked while a sibling
                # still needs this edit. The group owns its own review scope.
                if joined := path_option(view, node, also=also, selected=selected):
                    options.append(joined)
                if shared := InputOptions.action(view, also=also):
                    options.append(shared)
            focused = (
                path_option(view, node, selected=None if also else selected)
                if reviews and node > 0 and not held
                else None
            )
            if len(reviews) == 1:
                # Keep the visible scope first. A full review never inherits
                # the map's count, even when both start at the same edit.
                (more if selected else options).extend(reviews)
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
                    action, title, hint = focused
                    if len(view.action_nodes) > 1:
                        title = f"Review {label(node)} only"
                    if also and selected and isinstance(action, ReviewTarget):
                        more.append((action, title, hint))
                    else:
                        options.append((action, title, hint))
                options.append(
                    (
                        "edit",
                        "Edit decision",
                        "Write a correction for Main.",
                    )
                )
                if node in view.panel.candidates:
                    options.append(
                        (
                            "accept",
                            "Accept locally",
                            "Mark as Processed. No message.",
                        )
                    )
        if zoom := view.zoom_label:
            options.append(
                (
                    "scale",
                    zoom,
                    (
                        "Show cards around this node."
                        if view.canvas.overview
                        else "See nodes and inspect one."
                    ),
                )
            )
        if enabled and node > 0 and not held and (inputs := InputOptions.action(view)):
            options.append(inputs)
        if enabled:
            other_reviews = bool(more)
            more.append(
                (
                    "note",
                    "Add a note",
                    "Save a note or file path locally. Nothing is sent.",
                )
            )
            # Removing the only pick is already covered by Clear selection.
            if node in view.picks:
                if len(view.picks) > 1:
                    more.append(
                        (
                            "pick",
                            "Remove from selection",
                            f"Stop carrying {label(node)} when you move.",
                        )
                    )
            elif not single and len(view.picks) < MAX_WORK - 1:
                more.append(
                    (
                        "pick",
                        "Select to combine",
                        "Include these cards together when you continue.",
                    )
                )
            if view.picks:
                more.append(
                    (
                        "unpick_all",
                        "Clear selection",
                        f"Keep only {label(node)} in the preview.",
                    )
                )
            if view.panel.composer:
                more.append(
                    (
                        "ask",
                        "Ask once",
                        "Save the reply here. Decisions and working position stay put.",
                    )
                )
                if view.panel.composer.caption:
                    more.append(
                        (
                            "unfocus",
                            "Use full conversation",
                            "Clear the working position for chat and /goal.",
                        )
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
            hint = (
                "Save a note or question here."
                if single
                else "Ask once, add notes, pick cards."
            )
            if view.prompt_selection() and view.panel.workspace:
                more.append(
                    (
                        "cancel_preview",
                        "Cancel preview",
                        "Return to chat and follow the current work.",
                    )
                )
                hint = "Ask once, add notes or cancel the preview."
            if other_reviews:
                hint = "Other review scopes, notes and selection."
            options.append(
                (MoreOptions(view, more, self.neighbors.related), "More actions", hint)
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
            and len(view.action_nodes) > 1
            and (targets := BranchOptions(view))
        ):
            if len(targets) == 1:
                target, _, hint = targets[0]
                options.append((target, f"Preview branch {label(target.node)}", hint))
            else:
                origin = " + ".join(map(label, targets.origins[:3]))
                if len(targets.origins) > 3:
                    origin += f" + {len(targets.origins) - 3} more"
                options.append(
                    (
                        targets,
                        f"Branches from {origin} · {len(targets)}",
                        f"Preview one decision started from {origin}. Working stays in place.",
                    )
                )
        details = (
            "details",
            "Close details" if view.inspect else "View details",
            (
                "Return to the previous view."
                if view.inspect
                else "Read the card and its input list."
            ),
        )
        self.explore = None
        if single and not (view.timeline or view.trail or view.canvas.overview):
            # The whole project already fits in this card's details.
            self.picker = Picker([*options, details])
            return
        browse = [
            ("read", "Read all", "Scroll through choices, notes and replies."),
            details,
        ]
        if zoom and view.canvas.overview and enabled:
            browse.append(("pixels", "Pixel map", "Check inline image support."))
        if not single or view.timeline:
            browse.append(
                (
                    "timeline",
                    "Show map" if view.timeline else "Show timeline",
                    "Switch between the map and time order.",
                )
            )
        if view.trail:
            back = "Return from branch" if view.trail[-1][1] else "Return from link"
            browse.append(("return", back, "Go back to the previous card."))
        # Even a long path can have only one end. Defer the graph walk
        # until this submenu opens, and never offer a jump back to itself.
        self.explore = browse
        options.append((browse, "Explore project", "Read, change views or jump."))
        self.picker = Picker(options)

    def choose(self, key, view):
        # A click has the same authority as a number, including on rows
        # past the ninth. Only a real Enter can confirm a local change.
        self.confirm = False
        if isinstance(key, int):
            self.neighbors.side = 0
            self.neighbors.hover = None
        selected = self.picker.choose(key)
        if selected == ESC:
            if self.parent is None:
                return ESC
            self.title, self.picker = self.parent
            self.parent = None
        elif selected:
            command, name, _ = selected
            if isinstance(command, SUBMENUS):
                self.neighbors.hits.clear()
                self.parent = self.title, self.picker
                if isinstance(command, InputOptions):
                    name += " · " + " + ".join(map(label, (command.tip, *command.also)))
                if isinstance(command, MoreOptions):
                    command.prepare(view)
                if command is self.explore and not view.single_card:
                    command = [*command, *jumps(view)]
                self.title = name
                self.picker = (
                    InputSearch(command)
                    if isinstance(command, InputOptions) and len(command) > 9
                    else Picker(command)
                )
            elif key == ENTER or (
                not isinstance(command, RemoveLink)
                and command not in {"enable", "accept", "mark", "auto"}
            ):
                return command
            else:
                self.confirm = True

    def render(self, height, width, *, focused=True, x=0, y=0, work="", show_text=True):
        pad = 2 if width >= 29 else 0
        cols = width - pad * 2
        lines = []

        def line(style, text):
            lines.append(style + fit(" " * pad + text, width) + RESET)

        def target(text, key):
            left = x + pad
            right = min(x + width, left + cell_width(text[:width]))
            self.controls.append((y + len(lines), left, right, key))

        size = len(self.picker.rows)
        brief = show_text and not self.parent and not self.neighbors
        search = isinstance(self.picker, InputSearch)
        self.caret = None
        if height >= 3:
            title = "‹ " + self.title if self.parent else self.title + "   Actions"
            if self.parent:
                target(title, ESC)
                if not isinstance(self.picker.rows, (BranchOptions, InputOptions)):
                    title += "   " + label(self.neighbors.node)
            if size > 1 and (search or size > height - 1):
                title = pair(title, f"{self.picker.index + 1}/{size}", cols)
            elif self.parent and not search:
                title = pair(title, work, cols)
            elif brief and height < size + 5:
                title += "   " + " ".join(self.text[:width].split())
            line(TEAL + BOLD, title)
        if search and height > len(lines) + 1:
            text, column = self.picker.field(cols)
            self.caret = (y + len(lines), x + pad + min(cols - 1, column))
            line(TEAL if self.picker.query else TEXT, text)
        if not size:
            if height > len(lines):
                line(TEXT, "No matching inputs")
            return lines + [" " * width] * (height - len(lines))
        if brief and height >= size + 5:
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
        elif room == size + 1:
            # A short split can show the action's effect without a divider.
            hint_rows = 1
            room -= 1
        spaced = not search and room >= 2 * size - 1
        count = min(size, room)
        first = self.picker.first(count)
        for i, (active, prefix, (action, name, _)) in enumerate(
            self.picker.visible(count)
        ):
            if spaced and i:
                line("", "")
            if search:
                prefix = "› " if active else "  "
            caption = prefix + name + (" ›" if isinstance(action, SUBMENUS) else "")
            target(caption, first + i)
            if not focused and active:
                caption = " " + caption[1:]
            line(SELECTED if active and focused else TEXT, caption)
        if hint_rows and focused:
            if len(lines) + hint_rows < height:
                lines.append(" " * width)
            _, name, note = self.picker.rows[self.picker.index]
            if search and name.endswith(note) and cell_width(name) + 2 <= cols:
                note = ""
            for s in excerpt(list(prose(note, cols)), cols, hint_rows):
                line(TEAL, s)
        return lines + [" " * width] * (height - len(lines))
