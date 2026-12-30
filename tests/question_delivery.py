"""Lose one graph projection in a real two-request Ask once turn."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

import terminal as tui
from ask_once import ASK, EXAMPLE, Provider, SEED
from harness import messages, RECORDS, turn
from long_project import compact
from reconnect import saved
from stock_handoff import BEFORE, check_stock_turn
from workspace import back_to_chat, context, focus_graph, graph


def processes(pid):
    root = Path("/proc") / pid
    yield root
    for child in (root / "task" / pid / "children").read_text().split():
        yield from processes(child)


def projection_socket():
    # Use only the remote TUI under this disposable tmux pane and CODEX_HOME.
    pid = tui.tmux("display-message", "-p", "-t", "test", "#{pane_pid}").strip()
    for process in processes(pid):
        args = (process / "cmdline").read_bytes().split(b"\0")
        if b"--remote" not in args:
            continue
        assert b"CODEX_HOME=" + bytes(tui.home) in (
            process / "environ"
        ).read_bytes().split(b"\0")
        uri = args[args.index(b"--remote") + 1].decode()
        assert uri.startswith("unix:///tmp/decisions-") and uri.endswith("/cli.sock")
        path = Path(uri.removeprefix("unix://")).with_name("context.sock")
        assert path.is_socket() and path.parent.parent == Path("/tmp")
        return path
    raise AssertionError("No remote TUI for this test")


@contextmanager
def connection():
    path = projection_socket()
    parked = path.with_name("offline.sock")
    assert not parked.exists()

    def online(enabled):
        if enabled and parked.exists():
            parked.rename(path)
        if not enabled and path.exists():
            path.rename(parked)

    try:
        yield online
    finally:
        online(True)


class Reader(Provider):
    after_first = None

    def arguments(self, request):
        if Reader.after_first:
            assert messages(request, "user")[-1] == "Ask D02\n" + ASK
            Reader.after_first()
            Reader.after_first = None
            return dict(decisions=[], after_id=0)
        return super().arguments(request)


def ask(thread, first, last):
    focus_graph(command="/decision D02")
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · D02")
    work = saved(thread)
    start = len(tui.requests)
    answer = f"Local response {start + 2}"
    with connection() as online:
        online(first)
        with patch.object(Reader, "after_first", lambda: online(last)):
            tui.send(ASK)
            tui.wait_for(answer, 25)
            tui.wait_for("/decision Graph")
    pair = tui.requests[start:]
    assert ["<external_decision_context>" in str(r["input"]) for r in pair] == [
        first,
        last,
    ]
    assert tui.record_result(pair[-1])["records"][0]["id"] == 2
    assert saved(thread) == work
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        node, state, text, raw = db.execute(
            "SELECT id,state,answer,reply_meta FROM components ORDER BY id DESC LIMIT 1"
        ).fetchone()
    valid = first and last
    assert text == answer and bool(json.loads(raw).get("sources")) == valid
    assert state == ("done" if valid else "unverified")
    card = f"C{node:02d}"
    focus_graph(command="/decision " + card)
    if not valid:
        tui.key("Enter")
        tui.wait_for("Unverified")
        assert answer not in tui.screen().split("Esc Map")[0]
        tui.key("Escape")
        tui.choose("Explore project", "View details")
        tui.wait_for("Local reply")
        tui.wait_for(answer)
        tui.key("Escape")
    back_to_chat()
    request = turn("Read the selected question.", card)
    (item,) = context(request)["material"]
    assert item["question"] == ASK
    assert (answer in str(request["input"])) == valid
    if not valid:
        assert item["reply_status"] == "unverified"
        assert not item.keys() & {"reply", "reply_turn"}
    return card, answer


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D02 + D03")
    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    ask(thread, True, False)
    ask(thread, False, True)
    card, answer = ask(thread, False, False)
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · " + card)
    request = turn("Check the review plan.", card)
    assert context(request)["material"][0]["reply_status"] == "unverified"
    assert answer not in str(request["input"])
    card, _ = ask(thread, True, True)
    turn(BEFORE, card)
    history = {i["id"]: i for r in tui.requests for i in r["input"] if i.get("id")}
    tui.send("/decisions off")
    check_stock_turn(thread, history, "Continue with the original conversation.")
    print("PASS  Ask once delivery gaps, local details, compaction, resume and stock")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Reader), patch.dict(
        RECORDS, EXAMPLE, clear=True
    ):
        tui.run(run)
