"""Select an installed model-input adapter without launching a version probe."""

import hashlib
import json
import os
from pathlib import Path


COMPOSER = Path(__file__).resolve().parents[1] / "dist/composer"
HELPERS = (
    "bin/codex-code-mode-host",
    "bin/codex-exec-server",
    "codex-resources",
    "codex-path",
)
MANIFEST = "codex-package.json"
PROTOCOL = 1


def identity(exe):
    stat = exe.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]


def slot(package, stock):
    """Direct lookup, including when 'current' points back at an older install."""
    key = os.fsencode(stock) + b"\0" + json.dumps(identity(stock)).encode()
    return package / "hosts" / hashlib.sha256(key).hexdigest()


def installation(stock):
    root = stock.parent.parent
    manifest = json.loads((root / MANIFEST).read_text())
    helpers = {}
    for name in HELPERS:
        path = root / name
        valid = path.is_file() if name.startswith("bin/") else path.is_dir()
        if not valid or not os.access(path, os.X_OK):
            raise ValueError(f"Missing or inaccessible Codex helper {path}")
        helpers[name] = identity(path)
    return dict(
        path=str(stock), stock=identity(stock), package=manifest, helpers=helpers
    )


def helpers_match(directory, stock):
    return all(
        (directory / name).samefile(stock.parent.parent / name)
        for name in (*HELPERS, MANIFEST)
    )


def matches(directory, stock, binding):
    server = directory / "bin/codex"
    if not server.is_file() or not os.access(server, os.X_OK):
        return False
    if binding != dict(
        protocol=PROTOCOL, server=identity(server), **installation(stock)
    ):
        return False
    return helpers_match(directory, stock)


def backend(exe, package=COMPOSER):
    """Use the official host if this exact installation has no valid binding."""
    try:
        if not package.is_dir():
            return exe
        stock = Path(exe).resolve(strict=True)
        directory = slot(package, stock)
        if directory.exists():
            binding = json.loads((directory / "binding.json").read_text())
            if matches(directory, stock, binding):
                return str(directory / "bin/codex")
            return exe
        # Earlier checkouts installed a single server directly in dist/composer.
        server = package / "bin/codex"
        if not server.is_file() or not os.access(server, os.X_OK):
            return exe
        binding = json.loads((package / "binding.json").read_text())
        manifest = json.loads((stock.parent.parent / MANIFEST).read_text())
        if binding == dict(
            protocol=PROTOCOL,
            stock=identity(stock),
            server=identity(server),
            package=manifest,
        ) and helpers_match(package, stock):
            return str(server)
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    return exe
