"""Match local prompt selections to the user messages consumed by one thread."""

from dataclasses import dataclass
from hashlib import sha256

from compose import InputPath, PortableInput
from reviews import ReviewPath
from wording import EditSource


def text_parts(content):
    return tuple(
        part["text"]
        for part in content or ()
        if part.get("type") == "text" and isinstance(part.get("text"), str)
    )


def signature(texts):
    # Do not retain drafts or large pastes while waiting for Codex to consume
    # an input. Part boundaries matter when checking the source of a quote.
    return tuple(sha256(text.encode()).digest() for text in texts)


def quote_sources(messages):
    """Split a mixed edit only at attribution time. It uses one message slot."""
    for item in messages:
        if isinstance(item, str):
            yield item
        else:
            yield from item


@dataclass(frozen=True, slots=True)
class ReviewInput:
    """A temporary selection bound to the edit or merge that requested it."""

    receipt: tuple[int, int]
    nodes: tuple[int, ...]
    pages: tuple
    portable: PortableInput | None = None
    snapshots: tuple[tuple[str, str], ...] = ()
    opened_from: tuple[int, int] | None = None
    path: ReviewPath | None = None
    edit_source: EditSource | None = None

    def remember_edit(self, composer, texts):
        """Called only for the exact user item matching this request and turn."""
        if self.edit_source and composer.review == self.receipt:
            body = texts[0].partition("\n")[2]
            parts = self.edit_source.fragments(body)
            if parts:
                composer.user_texts.append(parts[0] if len(parts) == 1 else parts)


@dataclass
class Submission:
    content: tuple[bytes, ...]
    path: InputPath | None
    expected: str | None
    review: ReviewInput | None = None
    organize: bool = False
    history: bool = False
    turn: str | None = None
    portable: PortableInput | None = None
    snapshots: tuple[tuple[str, str], ...] = ()
    internal: bool = False
    graph_header: bool = False


class SubmittedInputs(dict):
    """A request receipt identifies the turn. A user item identifies delivery."""

    def add(
        self,
        request,
        texts,
        path,
        expected,
        *,
        review=None,
        organize=False,
        history=False,
        portable=None,
        snapshots=(),
        internal=False,
        graph_header=False,
    ):
        if request is None or not texts:
            return
        # Bound unmatched receipts even with an older host missing notifications.
        if len(self) >= 64:
            del self[next(iter(self))]
        self[request] = Submission(
            signature(texts),
            path,
            expected,
            review,
            organize,
            history,
            portable=portable,
            snapshots=snapshots,
            internal=internal,
            graph_header=graph_header,
        )

    def acknowledge(self, request, result):
        if item := self.get(request):
            turn = result.get("turnId") or (result.get("turn") or {}).get("id")
            if turn and (not item.expected or turn == item.expected):
                item.turn = turn
            else:
                del self[request]

    def consume(self, turn, texts):
        if not turn or not self or not texts:
            return
        key = signature(texts)
        for request, item in self.items():
            if item.turn == turn and item.content == key:
                return self.pop(request)

    def finish(self, turn):
        for request, item in tuple(self.items()):
            if turn in (item.turn, item.expected):
                del self[request]
