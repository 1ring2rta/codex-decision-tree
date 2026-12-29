"""Run the actual --demo command in its own tmux server, with an empty caller home."""

import hashlib
import json
import os
from ctypes.util import find_library
from pathlib import Path
import pty
import re
import select
import shlex
import sqlite3
import subprocess
import termios
from tempfile import TemporaryDirectory
import time

import terminal as tui
from terminal import key, screen, send, tmux, wait_for


def walkthrough(root, *, large, targeted=False, joined=False):
    binary = Path(__file__).resolve().parents[1] / "bin/codex-decision-tree"
    project = root / "original"
    project.mkdir()
    prefix = "env -i "
    if targeted:
        # Use only the newly created server's socket and pane.
        prefix += 'TMUX="$TMUX" TMUX_PANE="$TMUX_PANE" '
    launch = [
        f"HOME={root}",
        f"CODEX_HOME={root}/unused",
        "OPENAI_API_KEY=unused",
        "CODEX_DECISIONS_VIEW=sidebar",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "LANG=C.UTF-8",
        "TERM=xterm-256color",
    ]
    if cli := os.environ.get("CODEX_DECISIONS_CLI"):
        launch.append(f"CODEX_DECISIONS_CLI={Path(cli).absolute()}")
    launch += [str(binary), "--demo"]
    if large:
        launch.append("map")
    tmux(
        "new-session",
        "-d",
        "-s",
        "test",
        "-x",
        "148",
        "-y",
        "38",
        "-c",
        str(project),
        prefix + shlex.join(launch) + "; echo demo-status-$?; sleep 12",
    )
    wait_for("Run /decision D01" if large else "Type train and press Enter", 30)
    contents = tmux("capture-pane", "-p", "-S", "-")
    assert "Scripted UCI HAR demo" in contents
    home = Path(re.search(r"(/tmp/har-demo-[^/]+)/uci-har", contents)[1])
    (thread,) = (home / "codex/decisions").iterdir()
    assert not (home / "codex/auth.json").exists()

    def records():
        with sqlite3.connect(f"file:{thread}/board.sqlite3?mode=ro", uri=True) as db:
            return {
                i: json.loads(p)
                for i, p in db.execute("SELECT id, payload FROM events ORDER BY seq")
            }

    if joined:
        joined_tour(records)
    elif targeted:
        input_tour(records, thread)
    elif large:
        map_tour(records)
    else:
        quick_tour(records)
    send("/decisions off")
    for _ in range(100):
        if (
            (thread / "stock").exists()
            and "Project graph" not in screen()
            and "93.85%" in screen()
        ):
            break
        time.sleep(0.12)
    else:
        raise AssertionError("Missing stock handoff")
    key("C-d")
    wait_for("demo-status-0", 15)
    assert not home.exists()
    assert not (root / "unused").exists() and not list(project.iterdir())


def quick_tour(records):
    assert "┏★ D01" in screen()
    send("train on a different dataset")
    wait_for("Only train and the suggested D01 edit are available")
    assert "98.48%" not in screen() and "93.85%" not in screen()
    send("train")
    wait_for("98.48% (7,240/7,352)")
    wait_for("Working · D02 + D03 + D04")
    send("/decision")
    wait_for("↑↓←→ Move")
    key("Home", "Enter", "2")
    wait_for("1. Split by person. Hold out three people per fold.")
    key("Enter", "Enter")
    wait_for("Downstream review · 2")
    assert "Outside this review · 1" in screen() and "D04" in screen()

    before = records()
    assert before[1]["value"]["decision"] == "Split by window"
    key("Enter")
    wait_for("93.85% (6,900/7,352)")
    wait_for("Working · D03 + D04")
    after = records()
    assert (
        after[1]["value"]["decision"]
        == "Split by person. Hold out three people per fold."
    )
    assert after[2]["retired"] and not after[2]["needs_review"]
    assert after[3]["value"] == before[3]["value"] and not after[3]["needs_review"]
    assert after[3]["revision"] > before[3]["revision"]
    assert after[4] == before[4] and after[4]["derived_from"] == [1]


def live_images():
    """Give the real tmux client a remote PTY without pixel metrics."""

    window = tmux("display-message", "-p", "-t", "test", "#{window_id}").strip()

    def option():
        return tmux(
            "display-message", "-p", "-t", window, "#{allow-passthrough}"
        ).strip()

    if (
        option() != "off"
        or not find_library("cairo")
        or not Path("/proc/self").exists()
    ):
        key("Escape")
        return

    master, slave = pty.openpty()

    def receive(pattern):
        data = bytearray()
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if select.select([master], [], [], 0.06)[0]:
                data.extend(os.read(master, 65536))
            elif match := re.search(pattern, data):
                return match
        raise AssertionError(f"Missing terminal sequence {pattern!r}")

    try:
        termios.tcsetwinsize(slave, (39, 148))
        client = subprocess.Popen(
            ["tmux", "-S", str(tui.root / "socket"), "attach-session", "-t", "test"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=dict(
                HOME=str(tui.root),
                TERM="xterm-256color",
                TERM_PROGRAM="vscode",
                PATH="/usr/bin:/bin",
                LANG="C.UTF-8",
            ),
        )
        try:
            query = rb"\033\[\?2;1;0S"
            image = rb"\033\]1337;File=inline=1;[^\007]+:iVBORw0KGgo[A-Za-z0-9+/=]+\007"
            assert not re.search(query, receive(b"Allow live map").string)
            assert option() == "off"
            key("Enter")
            data = receive(query).string
            assert b"1337;File" not in data and option() == "on"
            os.write(master, b"\033[?2;0;1184;624S")
            initial = receive(image)[0]
            wait_for("Pixel map")
            key("Left")
            assert receive(image)[0] != initial
            wait_for("D51")
            key("Right")
            assert receive(image)[0] == initial
            wait_for("Validation accuracy")
            # With focus-events off, tmux restores the text grid but loses
            # images. No key or terminal reply should be needed on return.
            other = tmux(
                "new-window",
                "-P",
                "-F",
                "#{window_id}",
                "-t",
                "test",
                "echo Second-window-visible && exec cat",
            ).strip()
            try:
                receive(b"Second-window-visible")
                until = time.monotonic() + 2
                while option() != "off" and time.monotonic() < until:
                    time.sleep(0.02)
                assert option() == "off"
                tmux("select-window", "-t", window)
                restored = receive(image)
                assert restored[0] == initial and not re.search(query, restored.string)
                assert option() == "on"
                assert tmux("show-options", "-sv", "focus-events").strip() == "off"
                assert len(tmux("list-clients").splitlines()) == 1
            finally:
                tmux("kill-window", "-t", other, check=False)
            key("Escape")
            wait_for("Next input")
            assert option() == "off"
        finally:
            # The text repaint on Esc can fill the remote PTY. Keep reading
            # until tmux finishes detaching this test client.
            tmux("detach-client", "-s", "test", check=False)
            until = time.monotonic() + 5
            while client.poll() is None and time.monotonic() < until:
                if select.select([master], [], [], 0.05)[0]:
                    os.read(master, 65536)
            if client.poll() is None:
                client.kill()
                client.wait()
                raise AssertionError("Demo client did not detach")
    finally:
        os.close(master)
        os.close(slave)
    send("/decision D52")


def input_tour(records, thread):
    before = records()
    send("/decision D52")
    wait_for("↑↓←→ Move")
    tui.choose("Zoom out")
    wait_for("Nodes only")
    tui.choose("Explore project", "Pixel map")
    wait_for("Esc back")
    assert "Save PNG" not in screen()
    live_images()
    assert not list(thread.glob("*.png"))
    wait_for("↑↓←→ Move")
    tui.choose("Edit an input")
    wait_for("Type an ID or text", also=("› D51",))
    send("D999")
    wait_for("No matching inputs")
    assert records() == before
    key("C-u")
    tui.type_text("d01")
    wait_for("› D01", also=("Validation split",))
    tui.choose("Split by person")
    wait_for("Enter review impact")
    key("Enter")
    wait_for("11 to review · 98 left for later")
    assert "Review path to D52" in screen()
    key("End")
    wait_for("11 to review · 98 left for later", also=("› D43", "D43 · indirect"))
    assert records() == before
    key("Escape")
    wait_for("Enter review impact")
    assert records() == before
    key("Enter")
    wait_for("11 to review · 98 left for later")
    key("Enter")
    wait_for("98 decisions still need review", 16)
    after = records()
    assert after[1]["value"]["decision"] == "Split by person"
    assert not after[1].get("correction")
    assert {
        n
        for n in after
        if n != 1 and after[n] != before[n] and not after[n].get("needs_review")
    } == {41, *range(43, 53)}
    assert sum(bool(r.get("needs_review")) for r in after.values()) == 98


def joined_tour(records):
    before = records()
    send("/decision D52+D42")
    wait_for("↑↓←→ Move")
    tui.choose("Edit a shared input")
    wait_for("Type an ID or text")
    tui.type_text("validation split")
    wait_for("› D01", also=("Split by window",))
    tui.choose("Split by person")
    wait_for("Enter review impact")
    key("Enter")
    wait_for("12 to review · 97 left for later")
    assert "D52 + D42" in screen() and records() == before
    key("Enter")
    wait_for(
        "97 decisions still need review",
        16,
        also=("93.85% (6,900/7,352)", "21/21 → 0/21"),
    )
    after = records()
    assert (
        not after[1].get("correction")
        and after[1]["value"]["decision"] == "Split by person"
    )
    assert {
        n
        for n in after
        if n != 1 and before[n] != after[n] and not after[n].get("needs_review")
    } == set(range(41, 53))
    assert sum(bool(row.get("needs_review")) for row in after.values()) == 97


def map_tour(records):
    def geometry():
        # Compare node positions in the upper pane, ignoring colors and
        # inspector text. The text overview has no connecting lines.
        lines = screen().splitlines()
        end = next(i for i, line in enumerate(lines) if "Esc Chat" in line)
        drawing = "\n".join(re.split("[│┃]", row)[0] for row in lines[2:end])
        assert not any(c.isalnum() for c in drawing)
        assert drawing.count("◉") == 1 and drawing.count("●") > 100
        return re.sub("[◉◎●◆]", "o", drawing)

    def mouse_modes():
        return tmux(
            "display-message",
            "-p",
            "-t",
            "test",
            "#{mouse_all_flag} #{mouse_button_flag} #{mouse_standard_flag} #{mouse_sgr_flag}",
        ).strip()

    native_mouse = mouse_modes()
    assert "190 decisions" in screen() and "98.48% (7,240/7,352)" in screen()
    before = records()
    assert len(before) == 190 and before[1]["value"]["decision"] == "Split by window"
    assert sum(len(r["value"].get("depends_on", [])) for r in before.values()) == 255
    assert before[2]["value"]["links"] == [1]
    directory = Path(__file__).resolve().parents[1] / "docs/validation"
    film = (directory / "map.html").read_text().split("const D=", 1)[1]
    scene, _ = json.JSONDecoder().raw_decode(film)
    layout, _ = json.JSONDecoder().raw_decode(film.split("const layout=", 1)[1])
    assert (
        scene["hash"]
        == hashlib.sha256((directory / "predictions.csv").read_bytes()).hexdigest()
    )
    assert [n["id"] for n in scene["nodes"]] == list(range(1, 191))
    assert set(map(int, layout["points"])) == set(before)
    assert len(layout["edges"]) == 255
    assert {(a, b) for a, b, *_ in layout["edges"]} == {
        (parent, n["id"]) for n in scene["nodes"] for parent in n["parents"]
    }
    for n in scene["nodes"]:
        row = before[n["id"]]["value"]
        assert n["txt"] == row["decision"]
        assert n["parents"] == row.get("depends_on", [])
        assert n["links"] == row.get("links", [])
    send("/decision D01")
    wait_for("↑↓←→ Move")
    tui.choose("Zoom out")
    wait_for("◉")
    wait_for("Validation split")
    assert "Split by window" in screen()
    original = geometry()
    assert not any("┏" in line for line in screen().splitlines()[:18])
    assert mouse_modes().split()[0] == "1"
    lines = screen().splitlines()
    x, y = next(
        (line.index("◉") + 1, i + 1) for i, line in enumerate(lines) if "◉" in line
    )
    a, b = next(
        (line.index("●") + 1, i + 1) for i, line in enumerate(lines[:18]) if "●" in line
    )
    tmux("send-keys", "-t", "test", "-l", f"\033[<35;{a};{b}M")
    wait_for("Hover")
    assert geometry() == original
    assert screen().splitlines()[y - 1][x - 1] == "◉"
    key("Escape")
    wait_for("Next input · D01")
    assert mouse_modes() == native_mouse
    send("/decision D52")
    wait_for("Validation accuracy")
    assert geometry() == original
    assert screen().splitlines()[y - 1][x - 1] == "◆"
    tmux("send-keys", "-t", "test", "-l", f"\033[<0;{x};{y}M\033[<0;{x};{y}m")
    wait_for("Validation split")
    key("Escape")
    wait_for("Next input · D01")
    send("/decision D01")
    wait_for("Validation split")
    tui.choose("Zoom in")
    wait_for("┏★ D01")
    tui.choose("Edit decision", "Split by person")
    wait_for("Enter review impact")
    key("Enter")
    wait_for("Downstream review · 109")
    assert "Outside this review · 80" in screen()
    assert records() == before
    key("Enter")
    wait_for("Run /decision D52")
    edited = records()
    assert edited[1]["value"]["decision"] == "Split by person"
    pending = {i for i, r in edited.items() if r.get("needs_review")}
    assert len(pending) == 109 and 52 in pending and 2 not in pending
    assert pending == {n["id"] for n in scene["nodes"] if n["pending"]}
    assert pending == set(map(int, layout["paths"]))
    assert all(edited[n] == before[n] for n in before.keys() - pending - {1})
    send("/decision D52")
    wait_for("↑↓←→ Move")
    tui.choose("Zoom out")
    wait_for("◉")
    wait_for("Validation accuracy")
    wait_for("Review from D01")
    wait_for("11 to review · 98 for later")
    assert geometry() == original
    tui.choose("Review this path")
    wait_for("11 to review · 98 left for later")
    assert records() == edited
    key("Enter")
    frame = wait_for(
        "93.85% (6,900/7,352)",
        also=(
            "One person walking. Same 59 samples.",
            "98 decisions still need review",
            "It mistook 59 of 59 for climbing stairs.",
        ),
    )
    result = " ".join(frame.split())
    assert "Trained with this person 57/59 correct" in result
    assert "Trained without this person 0/59 correct" in result
    for split in ("before", "after"):
        marks = scene[split]["marks"]
        assert len(marks) == 59
        assert "".join("●" if item == 1 else "×" for item in marks) in frame
    after = records()
    checked = {41, *range(43, 53)}
    assert {n for n in pending if not after[n]["needs_review"]} == checked
    assert checked == set(layout["paths"]["52"]) == set(layout["checked"])
    assert pending - checked == set(map(int, layout["remaining"]))
    for paths in (layout["paths"], layout["remaining"]):
        allowed = set(map(int, paths))
        for target, path in paths.items():
            assert int(target) in path and set(path) <= allowed
    assert all(after[n]["value"] == before[n]["value"] for n in checked)
    assert all(after[n] == edited[n] for n in edited.keys() - checked)
    send("/decision D52")
    wait_for("98 to review")
    wait_for("↑↓←→ Move")
    assert geometry() == original
    key("Escape")
    wait_for("Next input · D52")


if __name__ == "__main__":
    for mode in ("small", "map", "targeted", "joined"):
        with TemporaryDirectory(dir="/tmp") as temp:
            tui.root = Path(temp)
            try:
                walkthrough(
                    tui.root,
                    large=mode != "small",
                    targeted=mode == "targeted",
                    joined=mode == "joined",
                )
            except BaseException:
                print(screen())
                raise
            finally:
                tmux("kill-server", check=False)
    print(
        "PASS  both isolated UCI HAR demos, real edits, path review, stock handoff and cleanup"
    )
