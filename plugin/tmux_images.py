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


class PaneImages:
    """Own only a temporary change from off to on. Never enable 'all'."""

    def __init__(self, pane):
        self.pane = pane
        self.restore = None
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
                    self.restore = (
                        ("-p", "-t", self.pane, "allow-passthrough", "off")
                        if local
                        else ("-pu", "-t", self.pane, "allow-passthrough")
                    )
                    tmux("set-option", "-p", "-t", self.pane, "allow-passthrough", "on")
                    if self.inspect() != (identity, b"on"):
                        self.close()
                        return
                self.client = identity
                return identity
        except ERRORS:
            pass
        self.close()

    def close(self):
        self.client = None
        if self.restore is not None:
            try:
                if (
                    tmux(
                        "show-options", "-pqv", "-t", self.pane, "allow-passthrough"
                    ).strip()
                    == b"on"
                ):
                    tmux("set-option", *self.restore)
                self.restore = None
            except ERRORS:
                # The pane may already be gone. Retain the restore command
                # for another attempt at terminal shutdown.
                pass
