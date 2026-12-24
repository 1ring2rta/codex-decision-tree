"""Exercise routing using an isolated terminal and temporary stand-in packages."""

import os
from pathlib import Path
import pty
import shutil
import tempfile
import subprocess


def main():
    with tempfile.TemporaryDirectory(prefix="codex-launcher-") as tmp:
        root = Path(tmp)
        project = root / "codex-decisions"
        binary = project / "bin"
        shutil.copytree(Path(__file__).resolve().parents[1] / "bin", binary)
        (project / "dist/deps/websockets").mkdir(parents=True)
        (project / "plugin").mkdir()
        main = project / "plugin/main.py"
        main.write_text(
            "import sys,os\nprint('plugin',os.environ['CODEX_HOME'],*sys.argv[2:],sep='\\n')\n"
        )
        official = root / "package/bin/codex"
        official.parent.mkdir(parents=True)
        official.write_text('#!/bin/sh\nprintf "%s\\n" stock "$CODEX_HOME" "$@"\n')
        official.chmod(0o700)
        (project / "dist/upstream").symlink_to(official)
        entry = root / "codex"
        entry.symlink_to(binary / "codex")

        def check(expected, *args, bypass=False, tty=True):
            env = dict(PATH="/usr/bin:/bin", CODEX_HOME="/tmp/test home")
            if bypass:
                env["CODEX_STOCK_ONLY"] = "1"
            if tty:
                master, slave = pty.openpty()
                try:
                    subprocess.run(
                        [entry, *args],
                        stdin=slave,
                        stdout=slave,
                        env=env,
                        check=True,
                        timeout=5,
                    )
                    out = os.read(master, 4096).decode().splitlines()
                finally:
                    os.close(master)
                    os.close(slave)
            else:
                out = subprocess.check_output(
                    [entry, *args], env=env, text=True
                ).splitlines()
            assert out == [expected, env["CODEX_HOME"], *args], (args, out)

        check("plugin")
        check("plugin", "Add an export button")
        check(
            "plugin", "--no-daemon", "-c", 'service_tier="fast"', "resume", "thread-id"
        )
        check("plugin", "-C", "exec", "fork", "--last")
        check("plugin", "--", "update")
        check("stock", "resume", "--remote", "unix://")
        check("stock", "--remote=wss://example.invalid")
        check("stock", "--add-dir", "path")
        check("stock", "--worktree")
        check("stock", "resume", "--last", bypass=True)
        check("stock", tty=False)
        for command in [
            "login",
            "update",
            "exec",
            "app-server",
            "review",
            "mcp",
            "doctor",
            "agents",
        ]:
            check("stock", "-m", "some-model", command)
        (root / "package/codex-package.json").write_text('{"version":"9.0.0"}')
        check("plugin", "resume", "--last")
        (project / "dist/disabled").touch()
        check("stock")
        (project / "dist/disabled").unlink()
        main.unlink()
        check("stock")
    print("PASS  local routing, argv, CODEX_HOME, bypass, upgrade and missing module")


if __name__ == "__main__":
    main()
