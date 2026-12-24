"""Run the stock local TUI and stock app-server over a private Unix socket."""

import asyncio
import os
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path[:0] = [str(HERE), str(HERE.parent / "dist" / "deps")]

try:
    from websockets.asyncio.server import unix_serve
except ImportError:
    if __name__ != "__main__":
        raise
    print(
        "Run scripts/install.sh to enable Decisions. Opening the official CLI.",
        file=sys.stderr,
    )
    os.execv(sys.argv[1], sys.argv[1:])
from bridge import Bridge
from terminal import Terminal


def arguments(args):
    client, server = [], []
    copy_next = False
    for i, arg in enumerate(args):
        if copy_next:
            server.append(arg)
            copy_next = False
        elif arg == "--":
            client.extend(args[i:])
            break
        elif arg == "--no-daemon":
            continue
        elif arg in ("-c", "--config", "--enable", "--disable"):
            server.append(arg)
            copy_next = True
        elif arg.startswith(("-c=", "--config=", "--enable=", "--disable=")):
            server.append(arg)
        client.append(arg)
    return client, server


async def run(exe, args):
    client, server = arguments(args)
    term = Terminal()
    home = (
        Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        .expanduser()
        .absolute()
    )
    bridge = Bridge(home, term.panel)
    term.panel.bridge = bridge
    with TemporaryDirectory(prefix="decisions-", dir="/tmp") as private:
        path = private + "/cli.sock"
        tool_path = private + "/tool.sock"
        adapter = str(Path(__file__).with_name("mcp.py").resolve())
        config = (
            "mcp_servers.codex_decisions={command="
            + json.dumps(sys.executable)
            + ",args="
            + json.dumps(["-IS", adapter, tool_path])
            + "}"
        )
        server += ["-c", config]
        app = await asyncio.create_subprocess_exec(
            exe,
            "app-server",
            "--listen",
            "stdio://",
            *server,
            stdin=-1,
            stdout=-1,
            stderr=-3,
            start_new_session=True,
            limit=128 * 1024 * 1024
        )
        try:
            async with await asyncio.start_unix_server(
                bridge.tool, tool_path, limit=512 * 1024
            ), unix_serve(
                lambda ws: bridge.relay(ws, app),
                path,
                close_timeout=0.15,
                ping_interval=None,
                compression=None,
                max_size=128 * 1024 * 1024,
            ):
                try:
                    return await term.run([exe, "--remote", "unix://" + path, *client])
                finally:
                    app.stdin.close()
        finally:
            app.stdin.close()
            try:
                await asyncio.wait_for(app.wait(), 0.25)
            except TimeoutError:
                app.terminate()
                await app.wait()


if __name__ == "__main__":
    sys.exit(asyncio.run(run(sys.argv[1], sys.argv[2:])))
