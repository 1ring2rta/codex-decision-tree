"""Opt-in file checks for a matching handoff. Never called by the composer."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import PurePosixPath
import stat
from zipfile import BadZipFile, ZipFile, ZIP_STORED, ZIP_DEFLATED
from zlib import error as CompressionError


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def regular_file(name):
    """Walk the already validated relative path without following any symlinks."""
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        raise OSError("No safe relative path support")
    parts = PurePosixPath(name).parts
    if not parts or any(p in ("/", "//", ".", "..") for p in parts):
        raise ValueError("Invalid relative input path")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(".", flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], flags, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise OSError("Expected a regular file")
        yield stream
        if identity(before) != identity(os.fstat(fd)):
            raise OSError("File changed during verification")


def sha256(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def verify_file(item, versions, *, confirm_mismatch):
    members = item.get("allowed_read_members", ())
    pins = item.get("member_sha256", {})
    whole = item.get("sha256")
    if not whole and (not members or set(members) != pins.keys()):
        return dict(status="missing_digest")
    result = dict(status="verified")
    mismatch = None
    with regular_file(item["path"]) as stream:
        versions[item["path"]] = identity(os.fstat(stream.fileno()))
        if whole:
            if sha256(stream) != whole:
                mismatch = dict(status="file_changed")
                if not confirm_mismatch or not members:
                    return mismatch
                # A replacement ZIP might still be incomplete. Confirm the
                # exact selected entries are readable before withdrawing.
            result["sha256"] = whole
        if members:
            # Opening a member by name silently selects the last duplicate.
            # Resolve unambiguous, exact entries before reading any content.
            with ZipFile(stream) as archive:
                entries = dict.fromkeys(members)
                for info in archive.infolist():
                    name = info.filename
                    if name not in entries:
                        continue
                    if (
                        entries[name] is not None
                        or info.orig_filename != name
                        or info.is_dir()
                        or stat.S_IFMT(info.external_attr >> 16)
                        not in (0, stat.S_IFREG)
                        or info.flag_bits & 1
                        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    ):
                        return dict(status="invalid_member", member=name)
                    entries[name] = info
                for name, info in entries.items():
                    if info is None:
                        return dict(status="missing_member", member=name)
                    with archive.open(info) as part:
                        actual = sha256(part)
                    if not mismatch and name in pins and actual != pins[name]:
                        mismatch = dict(status="member_changed", member=name)
                        if not confirm_mismatch:
                            return mismatch
                    if mismatch:
                        continue
                    result.setdefault("members", []).append(
                        dict(
                            member=name,
                            sha256=actual,
                            checked_by=(
                                "member_sha256" if name in pins else "archive_sha256"
                            ),
                        )
                    )
    return mismatch or result


def verify(packet, *, confirm_mismatch=False):
    """Use only the current, selected, validated declaration. Deduplicate reads."""
    inputs = {}
    for scope in packet.get("access", {}).values():
        for item in scope.get("allowed_read", ()):
            inputs[item["path"]] = item
    report = []
    versions = {}
    for path, item in inputs.items():
        try:
            status = verify_file(item, versions, confirm_mismatch=confirm_mismatch)
        except (
            OSError,
            ValueError,
            EOFError,
            RuntimeError,
            BadZipFile,
            CompressionError,
        ) as exc:
            status = dict(status="unreadable")
            if confirm_mismatch and isinstance(exc, FileNotFoundError):
                status["reason"] = "missing_file"
        report.append(dict(path=path, **status))
    if versions:
        # A pathname can be replaced while another input is streaming.
        # Reopen just for metadata, still without following any links.
        for item in report:
            path = item["path"]
            if path not in versions or item["status"] == "unreadable":
                continue
            try:
                with regular_file(path) as stream:
                    if identity(os.fstat(stream.fileno())) != versions[path]:
                        raise OSError("Input changed during verification")
            except (OSError, ValueError):
                item.clear()
                item.update(path=path, status="unreadable")
    return report
