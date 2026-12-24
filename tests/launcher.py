"""Exercise the installed routing scripts using only temporary stand-in packages."""
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    with tempfile.TemporaryDirectory(prefix="codex-launcher-") as tmp:
        root = Path(tmp)
        project = root / "codex-decisions"
        binary = project / "bin"
        shutil.copytree(Path(__file__).resolve().parents[1] / "bin", binary)
        stock = root / "upstream"
        local = project / "dist/current"
        for pkg, name in [(stock, "stock"), (local, "local")]:
            (pkg / "bin").mkdir(parents=True)
            (pkg / "codex-package.json").write_text('{"version":"0.179.0"}')
            exe = pkg / "bin/codex"
            exe.write_text('#!/bin/sh\nprintf "%s\\n" ' + name + ' "$CODEX_HOME" "$@"\n')
            exe.chmod(0o700)
        (project / "dist/stock").symlink_to(stock, target_is_directory=True)
        entry = root / "codex"
        entry.symlink_to(binary / "codex")

        def check(expected, *args, bypass=False):
            env = dict(PATH="/usr/bin:/bin", CODEX_HOME="/tmp/test home")
            if bypass:
                env["CODEX_STOCK_ONLY"] = "1"
            out = subprocess.check_output([entry, *args], env=env, text=True).splitlines()
            want = [expected, env["CODEX_HOME"]]
            if expected == "local":
                want.extend(["--no-daemon", "-c", "check_for_update_on_startup=false"])
                args = [x for x in args if x != "--no-daemon"]
            assert out == [*want, *args], (args, out)

        check("local")
        check("local", "简单的任务")
        check("local", "--no-daemon", "-c", "service_tier=\"fast\"", "resume", "thread-id")
        check("local", "-C", "exec", "fork", "--last")
        check("local", "--", "update")
        check("stock", "resume", "--remote", "unix://")
        check("stock", "--remote=wss://example.invalid")
        check("stock", "resume", "--last", bypass=True)
        for command in ["login", "update", "exec", "app-server", "review", "mcp", "doctor"]:
            check("stock", "-m", "some-model", command, "--help")
        (stock / "codex-package.json").write_text('{"version":"0.180.0"}')
        check("stock", "resume", "--last")
        (local / "bin/codex").unlink()
        check("stock")
    print("PASS  local and official routing, argv, CODEX_HOME, explicit fallback, upgrade and missing binary")


if __name__ == "__main__":
    main()
