"""Exercise the native installer without a network, Rust toolchain or real homes."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "scripts")]
from composer import RELEASES, source_for
from hosts import backend, slot


def program(path, text):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("#!/bin/sh\n" + text + "\n")
    path.chmod(0o755)
    return path


class Install(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="host install ")
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for name in (
            "plugin/hosts.py",
            "scripts/composer.py",
            "scripts/package-composer.sh",
            "scripts/build-composer.sh",
        ):
            (root / name).parent.mkdir(exist_ok=True)
            shutil.copy2(ROOT / name, root / name)
        self.hosts = root / "dist/composer"
        self.link = root / "dist/upstream"
        self.link.parent.mkdir()
        self.old = self.bundle("old", "0.179.0")
        self.new = self.bundle("new", "0.180.0")
        self.link.symlink_to(self.old)
        # Stand in for binutils and make any attempt to fetch a file visible.
        program(root / "tools/strip", 'test "$1" = "-o" && cp "$3" "$2"')
        program(root / "tools/curl", 'touch "$ATTEMPTED"; exit 23')
        self.env = dict(
            PATH=f"{root}/tools:/usr/bin:/bin", ATTEMPTED=str(root / "network")
        )

    def bundle(self, name, release):
        package = self.root / name
        cli = program(package / "bin/codex", f"echo codex-cli {release}")
        program(package / "bin/codex-exec-server", "exit 0")
        program(package / "bin/codex-code-mode-host", "exit 0")
        (package / "codex-path").mkdir()
        (package / "codex-resources").mkdir()
        manifest = dict(
            layoutVersion=1,
            version=release,
            target="x86_64-unknown-linux-musl",
            entrypoint="bin/codex",
            variant="codex",
            execServer="bin/codex-exec-server",
            resourcesDir="codex-resources",
            pathDir="codex-path",
        )
        (package / "codex-package.json").write_text(json.dumps(manifest))
        program(
            package / "private", f"echo codex-cli {release}\n# CODEX_DECISIONS_SOCKET"
        )
        return cli

    def command(self, tool, *args, selection=None, ok=True):
        env = self.env.copy()
        if selection:
            env["CODEX_DECISIONS_CLI"] = str(selection)
        result = subprocess.run(
            [self.root / "scripts" / tool, *args],
            env=env,
            cwd=self.root,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode == 0, ok, result)
        self.assertFalse((self.root / "network").exists())
        return result.stdout + result.stderr

    def bind(self, stock, **options):
        return self.command(
            "package-composer.sh", stock.parent.parent / "private", **options
        )

    def resolve(self, stock):
        return Path(backend(str(stock), self.hosts))

    def switch(self, cli):
        self.link.unlink()
        self.link.symlink_to(cli)

    def test_rebuild_upgrade_and_rollback(self):
        self.assertIn("Chat only", self.command("build-composer.sh", "--check"))
        self.bind(self.old)
        first = self.resolve(self.link)
        self.assertEqual(first, slot(self.hosts, self.old) / "bin/codex")
        self.assertIn(
            "Native composition", self.command("build-composer.sh", "--check")
        )
        self.switch(self.new)
        self.assertEqual(self.resolve(self.link), self.link)
        self.bind(self.new)
        second = self.resolve(self.link)
        self.assertEqual(second, slot(self.hosts, self.new) / "bin/codex")
        self.assertNotEqual(first, second)
        self.switch(self.old)
        self.assertEqual(self.resolve(self.link), first)
        # An explicit invocation can replace only the other private server.
        with first.open() as before, second.open() as previous:
            self.bind(self.new, selection="new/bin/codex")
            self.assertEqual(first.stat().st_ino, os.fstat(before.fileno()).st_ino)
            self.assertNotEqual(
                second.stat().st_ino, os.fstat(previous.fileno()).st_ino
            )
        self.assertEqual(self.resolve(self.new), second)
        self.assertEqual(self.resolve(self.link), first)

    def test_copy_manifest_helper_and_executable_changes(self):
        self.bind(self.old)
        same_release = self.bundle("copy", "0.179.0")
        self.assertEqual(self.resolve(same_release), same_release)
        server = self.resolve(self.old)
        helper = server.parent / "codex-exec-server"
        target = helper.readlink()
        helper.unlink()
        helper.symlink_to(self.new.parent / helper.name)
        self.assertEqual(self.resolve(self.old), self.old)
        helper.unlink()
        helper.symlink_to(target)
        self.assertEqual(self.resolve(self.old), server)
        target.write_text("upgraded")
        self.assertEqual(self.resolve(self.old), self.old)
        self.bind(self.old)
        server.write_text("changed")
        self.assertEqual(self.resolve(self.old), self.old)
        self.bind(self.old)
        (self.old.parent.parent / "codex-package.json").write_text("{}")
        self.assertEqual(self.resolve(self.old), self.old)

    def test_rejected_build_keeps_working_install(self):
        self.bind(self.old)
        first = self.resolve(self.old)
        self.bind(self.new, ok=False)
        self.command("package-composer.sh", self.old, ok=False)
        self.assertEqual(self.resolve(self.old), first)
        (first.parent.parent / "binding.json").write_text("{")
        self.assertEqual(self.resolve(self.old), self.old)

    def test_switch_during_build_preserves_both_installs(self):
        self.bind(self.old)
        self.bind(self.new, selection=self.new)
        before = [self.resolve(s).stat() for s in (self.old, self.new)]
        snapshot = self.root / "plan.json"
        plan = subprocess.check_output(
            [
                sys.executable,
                "-IS",
                self.root / "scripts/composer.py",
                "plan",
                snapshot,
            ],
            env=self.env,
            text=True,
        )
        self.assertEqual(plan.split(), ["0.179.0", RELEASES["0.179.0"]])
        self.switch(self.new)
        failure = self.command(
            "package-composer.sh",
            self.old.parent.parent / "private",
            snapshot,
            ok=False,
        )
        self.assertIn("changed during", failure)
        self.assertEqual([self.resolve(s).stat() for s in (self.old, self.new)], before)

    def test_reject_wrong_source_before_download(self):
        for args in (("0.180.0",), ("0.179.0", "0" * 64), ("0.179.0", "bad")):
            self.command("build-composer.sh", *args, ok=False)
        self.switch(self.bundle("next", "0.999.0"))
        self.assertIn("no pinned source", self.command("build-composer.sh", "--check"))
        self.command("build-composer.sh", ok=False)
        self.assertEqual(source_for("0.999.0", "0.999.0", "A" * 64), "a" * 64)
        for version, digest in RELEASES.items():
            self.assertEqual(source_for(version), digest)
            self.assertRegex(digest, r"^[a-f0-9]{64}$")

    def test_executable_must_agree_with_manifest(self):
        program(self.old, "echo codex-cli 0.180.0")
        message = self.command("build-composer.sh", ok=False)
        self.assertIn("disagree", message)


if __name__ == "__main__":
    unittest.main()
