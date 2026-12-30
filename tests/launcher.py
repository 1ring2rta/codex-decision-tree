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
        project = root / "codex-decision-tree"
        binary = project / "bin"
        shutil.copytree(
            Path(__file__).resolve().parents[1] / "bin", binary, symlinks=True
        )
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

        # Local commands must not source a possibly expensive BASH_ENV or
        # require Codex startup. Keep each argument intact through a symlink.
        initializer = root / "shell setup"
        initializer.write_text("exit 73\n")
        (project / "scripts").mkdir()
        for command, path in (
            ("--handoff", "plugin/handoff.py"),
            ("--demo", "scripts/demo.py"),
        ):
            (project / path).write_text(
                "import sys\nassert sys.flags.isolated and sys.flags.no_site\n"
                "print(*sys.argv[1:], sep='\\n')\n"
            )
            args = ["--for", "two words", "", "*", "-"]
            output = subprocess.check_output(
                [binary / "codex-decisions", command, *args],
                env=dict(PATH="/usr/bin:/bin", BASH_ENV=str(initializer)),
                text=True,
            )
            assert output.splitlines() == args

        def check(
            expected,
            *args,
            bypass=False,
            tty=True,
            home="/tmp/test home",
            command=entry,
            forwarded=None,
        ):
            env = dict(PATH="/usr/bin:/bin", CODEX_HOME=str(home))
            if bypass:
                env["CODEX_STOCK_ONLY"] = "1"
            if tty:
                master, slave = pty.openpty()
                try:
                    subprocess.run(
                        [command, *args],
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
                    [command, *args], env=env, text=True
                ).splitlines()
            argv = args if forwarded is None else forwarded
            assert out == [expected, env["CODEX_HOME"], *argv], (args, out)

        check("plugin")
        one = "99999999-1234-4432-9988-bef000000001"
        two = "99999999-1234-4432-9988-bef000000002"
        store = root / "private home"
        mark = store / "decisions" / one / "stock"
        mark.parent.mkdir(parents=True)
        mark.touch()
        check("stock", "resume", one, home=store)
        check("stock", "--no-daemon", "resume", one, home=store)
        check("stock", "-m", "test", "resume", one, "Continue draft", home=store)
        check("stock", "resume", "--", one.upper(), "--last", home=store)
        check("stock", "resume", one, "--", "--last", home=store)
        check("plugin", "resume", "--last", one, home=store)
        check("plugin", "resume", "--last", "--", one, home=store)
        check("plugin", "resume", one, "--last", home=store)
        check("plugin", "resume", "fork", one, home=store)
        check("plugin", "fork", "resume", one, home=store)
        check("plugin", "--", "resume", one, home=store)
        check("plugin", "resume", "--", two, one, home=store)
        check("plugin", "resume", two, home=store)
        for thread, host in [(one, "stock"), (two, "plugin")]:
            check(
                host,
                "--at",
                thread + "/D17+C02",
                home=store,
                command=binary / "codex-decision-tree",
                forwarded=["resume", thread],
            )
            for settings in (
                [
                    "-c",
                    'name="two words"',
                    "-c",
                    "check_for_update_on_startup=false",
                    "-a",
                    "on-request",
                    "-s",
                    "workspace-write",
                ],
                [
                    "--sandbox",
                    "read-only",
                    "--ask-for-approval",
                    "never",
                    "--config",
                    'label="resume --last"',
                ],
            ):
                check(
                    host,
                    "--at",
                    thread + "/D17+C02",
                    *settings,
                    home=store,
                    command=binary / "codex-decision-tree",
                    forwarded=[*settings, "resume", thread],
                )
        for tail in (
            ["continue"],
            ["resume", two],
            ["--at", two + "/D17"],
            ["-c"],
            ["-c", "missing-value"],
            ["-c", "x=true", "prompt"],
            ["--config", "--sandbox=read-only"],
            ["--last", two],
            ["-a", "--"],
            ["-s", ""],
            ["--sandbox", "read-only", "--", two],
            ["-a", "on-request", "--ask-for-approval", "never"],
            ["--remote", "unix://"],
            ["-s", "read-only", "exec", "hello"],
        ):
            bad = subprocess.run(
                [binary / "codex-decision-tree", "--at", one + "/D17", *tail],
                capture_output=True,
                env=dict(PATH="/usr/bin:/bin", CODEX_HOME=str(store)),
            )
            assert bad.returncode == 2 and b"Usage:" in bad.stderr, tail
        for address in (
            "D01",
            one + "/D01;ls",
            one + "/D02+D0",
            one + "/D01+C01+D01",
            one + "/" + "+".join(f"D{n:02}" for n in range(1, 10)),
        ):
            bad = subprocess.run(
                [binary / "codex-decision-tree", "--at", address],
                capture_output=True,
                env=dict(PATH="/usr/bin:/bin", CODEX_HOME=str(store)),
            )
            assert bad.returncode == 2 and b"Usage:" in bad.stderr, address
        check(
            "plugin", "resume", one, home=store, command=binary / "codex-decision-tree"
        )
        check("plugin", "resume", one, home=store, command=binary / "codex-decisions")
        check("plugin", "resume", one, home=root)
        check("plugin", "fork", one, home=store)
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
