"""Run the actual --demo command in its own tmux server, with an empty caller home."""

import hashlib
import json
import os
from ctypes.util import find_library
from pathlib import Path
import re
import shlex
import sqlite3
from tempfile import TemporaryDirectory
import time

import terminal as tui
from terminal import key, screen, send, tmux, wait_for


def walkthrough(root, *, large, targeted=False):
    binary = Path(__file__).resolve().parents[1] / "bin/codex-decision-tree"
    project = root / "original"
    project.mkdir()
    launch = [
        "env",
        "-i",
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
        shlex.join(launch) + "; echo demo-status-$?; sleep 12",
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

    if targeted:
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


def input_tour(records, thread):
    before = records()
    send("/decision D52")
    wait_for("↑↓←→ Move")
    tui.choose("Zoom out")
    wait_for("Text map")
    tui.choose("Pixel map")
    wait_for("Enter Save PNG")
    assert not list(thread.glob("*.png"))
    key("Escape")
    wait_for("↑↓←→ Move")
    if find_library("cairo"):
        tui.choose("Pixel map")
        key("Enter")
        wait_for("PNG saved on the CLI host")
        (file,) = thread.glob("map-D52-*.png")
        assert file.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        key("Escape")
        wait_for("↑↓←→ Move")
    tui.choose("Edit an input", "D01", "Split by person")
    wait_for("Enter review impact")
    key("Enter")
    wait_for("11 to review · 98 left for later")
    assert "Downstream review · 11" in screen()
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


def map_tour(records):
    def geometry():
        # Compare the actual upper pane, including every bend in the paths.
        # Ignore the highlight, review marks and text in the inspector.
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
    wait_for("93.85% (6,900/7,352)")
    assert "One person walking. Same 59 samples." in screen()
    assert "98 decisions still need review" in screen()
    assert "It mistook 59 of 59 for climbing stairs." in screen()
    result = " ".join(screen().split())
    assert "Trained with this person 57/59 correct" in result
    assert "Trained without this person 0/59 correct" in result
    for split in ("before", "after"):
        marks = scene[split]["marks"]
        assert len(marks) == 59
        assert "".join("●" if item == 1 else "×" for item in marks) in screen()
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
    for large, targeted in ((False, False), (True, False), (True, True)):
        with TemporaryDirectory(dir="/tmp") as temp:
            tui.root = Path(temp)
            try:
                walkthrough(tui.root, large=large, targeted=targeted)
            except BaseException:
                print(screen())
                raise
            finally:
                tmux("kill-server", check=False)
    print(
        "PASS  both isolated UCI HAR demos, real edits, path review, stock handoff and cleanup"
    )
