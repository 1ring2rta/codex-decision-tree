"""Run the actual --demo command in its own tmux server, with an empty caller home."""

import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
from tempfile import TemporaryDirectory
import time

import terminal as tui
from terminal import key, screen, send, tmux, wait_for


def walkthrough(root):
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
    wait_for("Type train and press Enter", 16)
    assert "Scripted UCI HAR demo" in screen() and "┏★ D01" in screen()
    home = Path(re.search(r"(/tmp/har-demo-[^/]+)/uci-har", screen())[1])
    (thread,) = (home / "codex/decisions").iterdir()
    assert not (home / "codex/auth.json").exists()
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

    def records():
        with sqlite3.connect(f"file:{thread}/board.sqlite3?mode=ro", uri=True) as db:
            return {
                i: json.loads(p)
                for i, p in db.execute("SELECT id, payload FROM events ORDER BY seq")
            }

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
    print(
        "PASS  isolated UCI HAR demo, scripted scores, real edit review, stock handoff and cleanup"
    )


if __name__ == "__main__":
    with TemporaryDirectory(dir="/tmp") as temp:
        tui.root = Path(temp)
        try:
            walkthrough(tui.root)
        except BaseException:
            print(screen())
            raise
        finally:
            tmux("kill-server", check=False)
