"""Temporarily allow inline images in one visible VS Code pane."""

import os
import re
import subprocess
from pathlib import Path


CLIENT = (
    "#{pane_id}|#{client_pid}|#{client_width}|#{client_height}|"
    "#{pane_width}|#{pane_height}|#{window_panes}|#{window_active_clients}|"
    "#{pane_in_mode}|#{pane_left}|#{pane_top}|#{status-position}|"
    "#{status}|#{allow-passthrough}|#{client_termtype}"
)
ERRORS = (ValueError, OSError, subprocess.SubprocessError)


def wrap(data):
    """Only the adapter's own image or capability sequence goes through."""
    return b"\033Ptmux;" + data.replace(b"\033", b"\033\033") + b"\033\\"


def tmux(*args):
    return subprocess.check_output(
        ["tmux", *args],
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=0.3,
    )


def is_vscode(pid, term):
    # Older xterm.js has no XTVERSION. Inspect just the marker of the
    # *attached* same-user client. A pane can outlive its original shell.
    if term.startswith(b"xterm.js("):
        return True
    if term:
        return False
    path = Path("/proc") / str(pid) / "environ"
    return (
        path.stat().st_uid == os.geteuid()
        and b"\0TERM_PROGRAM=vscode\0" in b"\0" + path.read_bytes() + b"\0"
    )


class WindowChanges:
    """Listen without attaching a terminal, installing hooks or polling tmux."""

    def __init__(self, pane):
        if not re.fullmatch(r"%[0-9]+", pane):
            raise ValueError("Unknown tmux pane")
        self.pane = pane
        self.target = self.session = None
        self.partial = b""
        self.channel = "decision-map-" + os.urandom(12).hex()
        # A detached control command receives window notifications, but no
        # pane output. Consume the private wait channel when the owner exits.
        self.proc = subprocess.Popen(
            [
                "tmux",
                "-N",
                "-C",
                "display-message",
                "-p",
                "-t",
                pane,
                "#{session_id} #{window_id}",
                ";",
                "wait-for",
                self.channel,
                ";",
                "wait-for",
                "-S",
                self.channel,
                ";",
                "wait-for",
                self.channel,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def fileno(self):
        return self.proc.stdout.fileno()

    def read(self):
        chunk = os.read(self.fileno(), 8192)
        if not chunk:
            raise EOFError
        *lines, tail = (self.partial + chunk).split(b"\n")
        self.partial = tail if len(tail) < 128 else b"?"
        active = None
        mode_changed = False
        for line in lines:
            if self.target is None:
                if re.fullmatch(rb"\$[0-9]+ @[0-9]+", line):
                    self.session, self.target = line.split()
            elif line.startswith(b"%session-window-changed "):
                fields = line.split()
                if (
                    len(fields) == 3
                    and fields[1] == self.session
                    and re.fullmatch(rb"@[0-9]+", fields[2])
                ):
                    active = fields[2] == self.target
            elif line == b"%pane-mode-changed " + self.pane.encode():
                mode_changed = True
        if mode_changed:
            # Copy mode also erases images. Opening it in another window
            # must never activate this one.
            try:
                return (
                    tmux(
                        "display-message",
                        "-p",
                        "-t",
                        self.pane,
                        "#{window_active}:#{pane_in_mode}",
                    ).strip()
                    == b"1:0"
                )
            except ERRORS:
                return None
        return active

    def close(self):
        if self.proc.stdout.closed:
            return
        try:
            if self.proc.poll() is None:
                tmux("wait-for", "-S", self.channel)
                self.proc.wait(timeout=0.15)
        except ERRORS:
            self.proc.kill()
            self.proc.wait()
        finally:
            self.proc.stdout.close()


class PaneImages:
    """Own only a temporary change from off to on. Never enable 'all'."""

    def __init__(self, pane):
        self.pane = pane
        self.restore = self.suspended = None
        self.client = None
        self.revoked = False

    def inspect(self):
        if not re.fullmatch(r"%[0-9]+", self.pane):
            return
        (row,) = tmux("list-clients", "-t", self.pane, "-F", CLIENT).splitlines()
        (
            pane,
            pid,
            w,
            h,
            pw,
            ph,
            count,
            clients,
            mode,
            x,
            y,
            position,
            status,
            setting,
            term,
        ) = row.split(b"|")
        if (
            pane != self.pane.encode()
            or count != b"1"
            or clients != b"1"
            or (x, y) != (b"0", b"0")
            or mode != b"0"
            or (position != b"bottom" and status != b"off")
            or w != pw
            or int(h) - int(ph) not in range(0, 6)
            or setting not in (b"off", b"on", b"all")
        ):
            return
        identity = (int(pid), int(w), int(h), int(ph))
        if identity != self.client and not is_vscode(identity[0], term):
            return
        return identity, setting

    def open(self, *, retry=False):
        if retry:
            self.revoked = False
            self.suspended = None
        if self.revoked:
            return
        try:
            info = self.inspect()
            if info:
                identity, setting = info
                if setting == b"off":
                    if self.restore is not None or self.client is not None:
                        # A user turned it off while the map was open.
                        self.revoked = True
                        self.restore = self.client = None
                        return
                    local = tmux(
                        "show-options", "-pqv", "-t", self.pane, "allow-passthrough"
                    ).strip()
                    if local not in (b"", b"off"):
                        return
                    if self.suspended is not None and self.suspended != local:
                        # A new pane override was set while this window was hidden.
                        self.revoked = True
                        return
                    self.restore = local
                    tmux("set-option", "-p", "-t", self.pane, "allow-passthrough", "on")
                    if self.inspect() != (identity, b"on"):
                        self.close()
                        return
                self.suspended = None
                self.client = identity
                return identity
        except ERRORS:
            pass
        self.close()

    def close(self, *, hidden=False):
        if hidden and self.restore is None:
            # Preserve an existing on/all setting and notice a later manual off.
            return
        self.client = None
        self.suspended = self.restore if hidden else None
        if self.restore is not None:
            try:
                target = ("-t", self.pane, "allow-passthrough")
                local = tmux("show-options", "-pqv", *target).strip()
                if local == b"on":
                    if self.restore:
                        tmux("set-option", "-p", *target, "off")
                    else:
                        tmux("set-option", "-pu", *target)
                elif local == b"off":
                    self.revoked = True
                self.restore = None
            except ERRORS:
                # The pane may already be gone. Retain the restore command
                # for another attempt at terminal shutdown.
                pass
