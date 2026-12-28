"""Run the stock local TUI and private App Server over a private Unix socket."""

import asyncio
import os
import shlex
import shutil
from contextlib import ExitStack, asynccontextmanager, suppress
import sqlite3
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    # Consume the local address before starting any official process, even
    # on dependency fallback. Only an exact, prompt-free resume can use it.
    address = os.environ.pop("CODEX_DECISIONS_PREVIEW", "")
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
from hosts import backend
import resume_flags
from terminal import Terminal

# A checkout may be updated while a session is running. Load the optional
# views after Panel, before the first keypress, to keep one version in memory.
import project as project
import trial_view as trial_view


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


def native_args(args, thread, picker=False):
    """Keep launch options but never replay a prompt, fork, image or picker."""
    options = []
    positionals = []
    last = False
    take = None
    for index, arg in enumerate(args):
        if take:
            if take == "value" or picker:
                options.append(arg)
            take = None
        elif arg == "--":
            positionals.extend(args[index + 1 :])
            break
        elif arg in ("-i", "--image"):
            if picker:
                options.append(arg)
            take = "image"
        elif arg.startswith(("--image=", "-i")):
            if picker:
                options.append(arg)
        elif arg == "--last":
            last = True
        elif arg in ("--all", "--include-non-interactive"):
            continue
        elif arg in (
            "-c",
            "--config",
            "--enable",
            "--disable",
            "-m",
            "--model",
            "-C",
            "--cd",
            "-p",
            "--profile",
            "-a",
            "--ask-for-approval",
            "-s",
            "--sandbox",
            "--local-provider",
        ):
            options.append(arg)
            take = "value"
        elif arg.startswith("-"):
            options.append(arg)
        else:
            positionals.append(arg)
    if picker:
        # No turn has been submitted yet. Preserve an initial prompt exactly once.
        if positionals[:1] == ["resume"]:
            positionals = positionals[1:]
        if positionals and not last:
            positionals = positionals[1:]
        return (
            options + ["resume", thread] + (["--", *positionals] if positionals else [])
        )
    # The adapter owns a private server. Avoid handing a previously private
    # thread to a persistent daemon that keeps it locked after Ctrl+D.
    if "--no-daemon" not in options:
        options.append("--no-daemon")
    return options + (["resume", thread] if thread else [])


async def stop_app(app, *, unused=False):
    app.stdin.close()
    try:
        await asyncio.wait_for(app.wait(), 0.25)
    except TimeoutError:
        with suppress(ProcessLookupError):
            # Only an unclaimed server is guaranteed to have no session to save.
            if unused:
                app.kill()
            else:
                app.terminate()
        await app.wait()


@asynccontextmanager
async def app_servers(term, command, env):
    """Overlap the first server's launch with the TUI's terminal queries."""
    pending = None

    def start():
        return asyncio.create_subprocess_exec(
            *command,
            env=env,
            stdin=-1,
            stdout=-1,
            stderr=-3,
            start_new_session=True,
            limit=128 * 1024 * 1024,
        )

    def prepare():
        nonlocal pending
        pending = asyncio.create_task(start())

    async def connect():
        nonlocal pending
        # A client may connect before switching modes, or never switch.
        # Only a real connection can write initialize or any other request.
        term.on_interactive = None
        if pending:
            # Keep ownership until the socket actually claims the process.
            try:
                app = await asyncio.shield(pending)
            except OSError:
                app = None
            pending = None
            if app is not None and app.returncode is None:
                return app
        return await start()

    term.on_interactive = prepare
    try:
        yield connect
    finally:
        term.on_interactive = None
        if pending:
            # The TUI exited before connecting. No request has been sent.
            with suppress(OSError):
                await stop_app(await pending, unused=True)


async def run(exe, args, trial=None, resume=None, address=""):
    client, server = arguments(args)
    term = Terminal(
        graph_native=os.environ.pop("CODEX_DECISIONS_VIEW", "") != "sidebar"
    )
    home = (
        Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        .expanduser()
        .absolute()
    )
    bridge = Bridge(home, term.panel)
    thread, _, cards = address.partition("/")
    if cards and not trial and args == ["resume", thread]:
        bridge.launch_preview = (thread.lower(), cards)
    bridge.resume = resume
    bridge.reopen = os.environ.pop("CODEX_DECISIONS_REOPEN", None) == "1"
    bridge.start_graph = bridge.reopen and term.panel.graph_native and not trial
    if trial:
        bridge.trial = None if trial.data["thread"] else trial
        bridge.reopen = False
    bridge.redirect = term.redirect_picker
    term.panel.bridge = bridge
    with TemporaryDirectory(prefix="decisions-", dir="/tmp") as private:
        path = private + "/cli.sock"
        # The private socket disappears on exit. Only advertise a command
        # which can start a new adapter for this same thread.
        launcher = HERE.parent / "bin/codex"
        entry = shutil.which("codex")
        command = (
            "codex"
            if entry and launcher.samefile(entry)
            else shlex.quote(str(launcher))
        )
        term.resume_prefix = f"codex --remote unix://{path} resume ".encode()
        term.resume_command = (command + " resume ").encode()
        tool_path = private + "/tool.sock"
        adapter = str(Path(__file__).with_name("mcp.py").resolve())
        # A server-wide -c override would also register the tool for side
        # chats and break the tool-free config used to generate a title.
        bridge.tool_config = {
            "command": sys.executable,
            "args": ["-IS", adapter, tool_path],
        }
        process = backend(exe)
        bridge.native = process != exe
        env = os.environ.copy()
        projection_path = private + "/context.sock"
        if bridge.native:
            env["CODEX_DECISIONS_SOCKET"] = projection_path
        # The resume picker and the selected chat use separate WebSockets.
        # A stdio App Server accepts only one initialize over its lifetime.
        # Wait for the old connection to release the bridge before reusing it.
        connection = asyncio.Lock()
        startup = (
            None
            if trial or resume
            else resume_flags.StartupAccount.for_resume(home, args)
        )

        async def serve_client(ws):
            nonlocal startup
            async with connection:
                first, startup = startup, None
                app = await connect()
                try:
                    await bridge.relay(ws, app, startup=first)
                finally:
                    await stop_app(app)

        server_command = [process, "app-server", "--listen", "stdio://", *server]
        async with (
            app_servers(term, server_command, env) as connect,
            await asyncio.start_unix_server(bridge.tool, tool_path, limit=512 * 1024),
            # Up to 4096 portable receipts and 4096 assistant turn IDs.
            await asyncio.start_unix_server(
                bridge.projection, projection_path, limit=384 * 1024
            ),
            unix_serve(
                serve_client,
                path,
                close_timeout=0.15,
                ping_interval=None,
                compression=None,
                max_size=128 * 1024 * 1024,
            ),
        ):
            result = await term.run([exe, "--remote", "unix://" + path, *client])
            return result, term.handoff


def launch(exe, args, address=""):
    trial = None
    with ExitStack() as stack:
        if args[:1] == ["--trial"]:
            from trials import Trial

            if len(args) != 2:
                raise SystemExit("Usage: codex-decision-tree --trial THREAD/NUMBER")
            try:
                home = (
                    Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
                    .expanduser()
                    .absolute()
                )
                trial = Trial.find(home, args[1])
                stack.enter_context(trial.locked())
                trial.prepare(Path.cwd())
                os.environ["CODEX_HOME"] = str(home)
                for key in (
                    "GIT_DIR",
                    "GIT_WORK_TREE",
                    "GIT_INDEX_FILE",
                    "GIT_COMMON_DIR",
                ):
                    os.environ.pop(key, None)
                os.chdir(trial.tree)
                os.environ["PWD"] = str(trial.tree)
                thread = trial.data["thread"]
                args = ["resume", thread] if thread else []
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise SystemExit(f"Cannot open trial: {exc}") from exc
        resume = resume_flags.plan(exe, args)
        status, handoff = asyncio.run(
            run(exe, resume.args if resume else args, trial, resume, address)
        )
    if handoff is not None and status in (0, "picker"):
        if resume:
            args = resume.handoff(args, handoff, status == "picker")
        os.execv(exe, [exe, *native_args(args, handoff, picker=status == "picker")])
    sys.exit(status)


if __name__ == "__main__":
    launch(sys.argv[1], sys.argv[2:], address)
