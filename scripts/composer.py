"""Match an optional private build to the user's standalone Codex installation."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
from hosts import (
    COMPOSER,
    HELPERS,
    MANIFEST,
    PROTOCOL,
    backend,
    identity,
    installation,
    matches,
    slot,
)


# SHA-256 of the source archives at codeload.github.com/openai/codex.
RELEASES = {
    "0.179.0": "98ef2037f59f44e1f2063ec21db3db1ea317a92c73aba212ee05a7d3227f6f57",
    "0.180.0": "fe7c2c5b7f594c902a23098c88529020372ad0f48227b2a01c16a15c7a6d115d",
}


def selected_cli():
    explicit = os.environ.get("CODEX_DECISIONS_CLI")
    path = Path(explicit) if explicit else ROOT / "dist/upstream"
    if not explicit and not os.access(path, os.X_OK):
        path = ROOT / "dist/stock/bin/codex"
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(
            "Run scripts/install.sh with the official standalone Codex executable."
        )
    return path.resolve(strict=True)


def version(executable):
    return subprocess.check_output(
        [str(executable), "--version"], text=True, timeout=15
    ).strip()


def inspect_cli(stock):
    info = installation(stock)
    manifest = info["package"]
    if not isinstance(manifest, dict) or any(
        manifest.get(k) != v
        for k, v in {
            "layoutVersion": 1,
            "target": "x86_64-unknown-linux-musl",
            "entrypoint": "bin/codex",
            "variant": "codex",
            "execServer": "bin/codex-exec-server",
            "resourcesDir": "codex-resources",
            "pathDir": "codex-path",
        }.items()
    ):
        raise ValueError("Expected the Linux x86-64 Codex standalone package.")
    release = manifest.get("version", "")
    if not isinstance(release, str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", release
    ):
        raise ValueError("Expected a stable Codex release in the package manifest.")
    if (
        stock != stock.parent.parent / "bin/codex"
        or version(stock) != f"codex-cli {release}"
    ):
        raise ValueError("The Codex executable and package manifest disagree.")
    return info


def source_for(release, requested=None, digest=None):
    if requested and requested != release:
        raise ValueError(
            f"Selected Codex {release}, requested {requested}. "
            "Set CODEX_DECISIONS_CLI to the matching executable."
        )
    expected = RELEASES.get(release)
    if digest is not None:
        if not re.fullmatch("[0-9a-fA-F]{64}", digest):
            raise ValueError("Expected a 64-digit SHA-256 for the Codex archive.")
        if expected and digest.lower() != expected:
            raise ValueError(
                f"Archive checksum differs from the pin for Codex {release}."
            )
        return digest.lower()
    if not expected:
        raise ValueError(
            f"No pinned source for Codex {release}. Chat only remains available. "
            "To try this release, pass VERSION ARCHIVE_SHA256 explicitly."
        )
    return expected


def publish(stage, destination):
    if not destination.exists():
        stage.rename(destination)
        return
    # Rebuilding the same install never changes another install's helpers.
    # Publish the receipt last. A reader in the middle can use portable mode.
    if destination.is_symlink() or (destination / "bin").is_symlink():
        raise ValueError("Unexpected symlink in the private build directory.")
    (destination / "bin").mkdir(exist_ok=True)
    for name in (*HELPERS, MANIFEST, "bin/codex", "binding.json"):
        (stage / name).replace(destination / name)


def install(executable, info, directory=COMPOSER):
    stock = Path(info["path"])
    release = info["package"]["version"]
    if version(executable) != f"codex-cli {release}":
        raise ValueError(f"Private build must match Codex {release}.")
    location = slot(directory, stock)
    location.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=location.parent) as temp:
        stage = Path(temp)
        server = stage / "bin/codex"
        server.parent.mkdir()
        subprocess.run(["strip", "-o", server, executable], check=True)
        server.chmod(0o755)
        if subprocess.run(
            ["grep", "-aFq", "CODEX_DECISIONS_SOCKET", server]
        ).returncode:
            raise ValueError("This server has no model-input adapter.")
        for name in (*HELPERS, MANIFEST):
            (stage / name).symlink_to(stock.parent.parent / name)
        binding = dict(protocol=PROTOCOL, server=identity(server), **info)
        (stage / "binding.json").write_text(json.dumps(binding))
        if stock != selected_cli() or not matches(stage, stock, binding):
            raise ValueError("Codex changed during this build. Run the build again.")
        publish(stage, location)
    if backend(str(stock), directory) != str(location / "bin/codex"):
        raise ValueError(
            "Private server verification failed. Recheck the selected Codex installation."
        )
    print(f"Native composition installed for Codex {release} at {stock}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_subparsers(dest="action", required=True)
    actions.add_parser("check")
    plan = actions.add_parser("plan")
    plan.add_argument("snapshot", type=Path)
    plan.add_argument("release", nargs="?")
    plan.add_argument("digest", nargs="?")
    package = actions.add_parser("install")
    package.add_argument("executable", type=Path)
    package.add_argument("snapshot", type=Path, nargs="?")
    args = cli.parse_args()
    stock = selected_cli()
    info = inspect_cli(stock)
    release = info["package"]["version"]
    if args.action == "check":
        print(f"Codex {release} at {stock}")
        server = backend(str(stock))
        if server != str(stock):
            print(f"Native composition using {server}")
        elif release in RELEASES:
            print(
                "Chat only. Run scripts/build-composer.sh to enable native composition."
            )
        else:
            print("Chat only. This release has no pinned source archive.")
    elif args.action == "plan":
        digest = source_for(release, args.release, args.digest)
        args.snapshot.write_text(json.dumps(info))
        print(release, digest)
    else:
        if args.snapshot and json.loads(args.snapshot.read_text()) != info:
            raise ValueError("Codex changed during this build. Run the build again.")
        install(args.executable.resolve(strict=True), info)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
