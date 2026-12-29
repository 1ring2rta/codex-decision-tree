"""An exact graph resume survives consecutive read-only routing timeouts."""

import json
import os
from pathlib import Path
import subprocess
import sys


def fault(server, log, args):
    """Fail three startup reads locally. Forward the last one to the real host."""
    with subprocess.Popen([server, *args], stdin=subprocess.PIPE) as app:
        first = None
        remaining = 3
        for raw in sys.stdin.buffer:
            packet = json.loads(raw)
            method = packet.get("method")
            if method in ("account/read", "thread/resume", "turn/start"):
                with log.open("a") as out:
                    print(method, file=out)
            if remaining and method == "account/read":
                assert packet["params"] in ({}, {"refreshToken": False})
                first = first or raw
                assert raw == first
                remaining -= 1
                error = dict(
                    code=-32603, message="workspace routing discovery timed out"
                )
                print(json.dumps(dict(id=packet["id"], error=error)), flush=True)
                continue
            app.stdin.write(raw)
            app.stdin.flush()


def run():
    import shlex
    import terminal as tui
    from reconnect import saved
    from stock_handoff import wait_for_stock
    from workspace import context

    config = tui.home / "config.toml"
    if "code_mode_only" in tui.opts:
        config.write_text("features.code_mode_only = true\n" + config.read_text())
    tui.start(reopen=True)
    tui.wait_for("Project graph")
    tui.send("create-item")
    tui.wait_for("Working · D01")
    tui.wait_for("Local response 2")
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")

    # Run the real TUI and server from the selected installation. Only the
    # test executable sees the fault injection. No public launcher options.
    official = tui.official_cli()
    # The fixture is a different executable, so the adapter will use the
    # portable connection on resume even if the seed had native composition.
    server = str(official)
    log = tui.root / "requests"
    wrapper = tui.root / "test-cli"
    wrapper.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = app-server ]; then\n  exec '
        + shlex.join(
            [
                sys.executable,
                "-B",
                str(Path(__file__).resolve()),
                "--fault",
                server,
                str(log),
            ]
        )
        + ' "$@"\nfi\nexec '
        + shlex.quote(str(official))
        + ' "$@"\n'
    )
    wrapper.chmod(0o700)
    os.environ["CODEX_DECISIONS_CLI"] = str(wrapper)
    tui.opts.clear()
    tui.start("resume", thread.name)
    os.environ["CODEX_DECISIONS_CLI"] = str(official)
    tui.wait_for("Working · D01")
    assert saved(thread) == [1]
    first = log.read_text().splitlines()
    assert first[:4] == ["account/read"] * 4
    assert first.count("thread/resume") == 1 and "turn/start" not in first
    assert "Workspace lookup timed out" not in tui.screen()
    assert len(tui.requests) == 2
    tui.send("Continue the report.")
    tui.wait_for("Local response 3")
    assert len(tui.requests) == 3
    assert context(tui.requests[-1])["work"] == ["D01"]
    assert log.read_text().splitlines().count("turn/start") == 1
    tui.send("/decisions off")
    wait_for_stock(thread)
    tui.check_exit()
    print("PASS  three routing timeouts, one resume, one user turn, D01 and stock handoff")


if __name__ == "__main__":
    if sys.argv[1] == "--fault":
        fault(sys.argv[2], Path(sys.argv[3]), sys.argv[4:])
    else:
        import terminal

        terminal.run(run)
