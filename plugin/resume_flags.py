"""Deliver explicit local resume settings with the first foreground open."""

from dataclasses import dataclass
import json
from pathlib import Path
from uuid import UUID

# These clients reject the flags over a socket before submitting thread/resume.
# Verify both CLI arguments and App Server fields before adding a release.
TESTED = {"0.179.0", "0.180.0"}
SANDBOX = {
    "read-only": "readOnly",
    "workspace-write": "workspaceWrite",
    "danger-full-access": "dangerFullAccess",
}
APPROVAL = {"on-request", "never"}
FLAGS = {
    "-a": ("approvalPolicy", APPROVAL),
    "--ask-for-approval": ("approvalPolicy", APPROVAL),
    "-s": ("sandbox", SANDBOX),
    "--sandbox": ("sandbox", SANDBOX),
}
SWITCHES = {
    "--last",
    "--all",
    "--include-non-interactive",
    "--no-alt-screen",
    "--no-daemon",
    "--search",
    "--strict-config",
    "--oss",
}
VALUES = {
    "-c",
    "--config",
    "--enable",
    "--disable",
    "-m",
    "--model",
    "-i",
    "--image",
    "-C",
    "--cd",
    "--local-provider",
}
POLICY_KEYS = {
    "approval_policy",
    "approvals_reviewer",
    "permissions",
    "sandbox_mode",
    "default_permissions",
    "sandbox_workspace_write",
    "network",
}


def supported(exe):
    try:
        binary = Path(exe).resolve(strict=True)
        root = binary.parent.parent
        info = json.loads((root / "codex-package.json").read_text())
        return (
            isinstance(info, dict)
            and info.get("layoutVersion") == 1
            and info.get("version") in TESTED
            and info.get("variant") == "codex"
            and info.get("target") == "x86_64-unknown-linux-musl"
            and info.get("entrypoint") == "bin/codex"
            and binary == root / "bin/codex"
        )
    except (OSError, RuntimeError, ValueError, TypeError):
        return False


def policy_key(key):
    return key.partition("=")[0].split(".", 1)[0].strip() in POLICY_KEYS


def preview_target(args, address):
    """After plan handles approval and sandbox, only config pairs may remain."""
    thread, _, cards = address.partition("/")
    if not cards or args[-2:] != ["resume", thread] or len(args) % 2:
        return None
    for i in range(0, len(args) - 2, 2):
        key, sep, _ = args[i + 1].partition("=")
        if (
            args[i] not in ("-c", "--config")
            or not sep
            or not key
            or key.startswith("-")
        ):
            return None
    return thread.lower(), cards


def plan(exe, args):
    """Leave unknown syntax and conflicting options with the original CLI."""
    if "resume" not in args or not any(
        arg.startswith(("-a", "-s", "--ask-for-approval", "--sandbox")) for arg in args
    ):
        return None
    keep, fields, positional = [], {}, []
    last = False
    words = iter(args)
    for arg in words:
        if arg == "--":
            rest = list(words)
            keep.extend([arg, *rest])
            if not positional:
                return None
            positional.extend(rest)
            break
        if arg in SWITCHES:
            last |= arg == "--last"
        elif arg.startswith("-"):
            opt, eq, value = arg.partition("=")
            if arg[:2] in FLAGS and len(arg) > 2 and arg[2] != "=":
                opt, eq, value = arg[:2], "=", arg[2:]
            if opt not in FLAGS and opt not in VALUES:
                return None
            if not eq:
                value = next(words, "")
            if not value or value.startswith("-"):
                return None
            if opt in FLAGS:
                key, allowed = FLAGS[opt]
                if key in fields or value not in allowed:
                    return None
                fields[key] = value
                continue
            if opt in ("-c", "--config") and policy_key(value):
                return None
            keep.append(arg)
            if not eq:
                keep.append(value)
            continue
        else:
            if not positional and arg != "resume":
                return None
            positional.append(arg)
        keep.append(arg)
    if positional[:1] != ["resume"] or not fields or not supported(exe):
        return None
    name = positional[1] if len(positional) > 1 and not last else None
    # Resolve chat names through the official picker.
    return ResumeFlags(keep, fields, thread_id(name), name is None)


class ResumeError(Exception):
    """The adapter cannot safely submit or confirm this foreground open."""

    def __init__(self, request_id):
        self.response = dict(
            id=request_id,
            error=dict(
                code=-32602,
                message="Cannot confirm resume permissions. Check the thread and launch options in stock Codex.",
            ),
        )


def thread_id(value):
    try:
        return str(UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


@dataclass
class StartupAccount:
    """Watch only the first read before a known graph is opened."""

    # Each timeout already includes the host's routing discovery wait.
    # Limit attempts even on a host that returns that error immediately.
    MAX_READS = 4
    directory: Path
    request: bytes | None = None
    key: str | int | None = None
    reads: int = 0

    @classmethod
    def for_resume(cls, home, args):
        if len(args) != 2 or args[0] != "resume":
            return None
        uid = thread_id(args[1])
        if not uid or uid != args[1].lower():
            return None
        startup = cls(home / "decisions" / uid)
        return startup if startup.enabled() else None

    def enabled(self):
        try:
            return (self.directory / "enabled").is_file() and not (
                self.directory / "stock"
            ).exists()
        except OSError:
            return False

    @staticmethod
    def packet(raw):
        # Leave ambiguous messages, including repeated fields, with Codex.
        def unique(pairs):
            fields = dict(pairs)
            if len(fields) != len(pairs):
                raise ValueError("Duplicate field")
            return fields

        try:
            data = json.loads(raw, object_pairs_hook=unique)
        except (ValueError, RecursionError):
            return {}
        if isinstance(data, dict) and data.pop("jsonrpc", "2.0") == "2.0":
            return data
        return {}

    def observe(self, raw):
        """Any intervening request closes the startup window."""
        if self.request is not None:
            return False
        msg = self.packet(raw)
        if msg.get("method") in ("initialize", "initialized"):
            return True
        params = msg.get("params")
        if (
            msg.get("method") != "account/read"
            or type(msg.get("id")) not in (str, int)
            or set(msg) != {"method", "params", "id"}
            or not (
                params == {}
                or isinstance(params, dict)
                and set(params) == {"refreshToken"}
                and params["refreshToken"] is False
            )
        ):
            return False
        self.request, self.key = raw, msg["id"]
        self.reads = 1
        return True

    def response(self, raw):
        """Keep waiting across notifications, retry only a confirmed timeout."""
        msg = self.packet(raw)
        if "method" in msg and "id" not in msg and set(msg) <= {"method", "params"}:
            return None
        if (
            self.reads < self.MAX_READS
            and type(msg.get("id")) is type(self.key)
            and isinstance(msg.get("error"), dict)
            and type(msg["error"].get("code")) is int
            and msg
            == dict(
                id=self.key,
                error=dict(
                    code=-32603, message="workspace routing discovery timed out"
                ),
            )
            and self.enabled()
        ):
            self.reads += 1
            return True
        return False


@dataclass
class ResumeFlags:
    args: list
    fields: dict
    target: str | None
    allow_new: bool
    opening: str | int | None = None
    owner: str | None = None
    changed: bool = False

    def attach(self, request):
        """Run only on a foreground open, after any redirect to stock."""
        params = request["params"]
        key = request["id"]
        method = request["method"]
        target = thread_id(params.get("threadId"))
        if (
            self.opening is not None
            or key is None
            or not (
                (method == "thread/resume" and target and self.target in (None, target))
                or (
                    method == "thread/start"
                    and self.allow_new
                    and params.get("threadId") is None
                )
            )
            or params.get("history") is not None
            or params.get("path") is not None
            or params.get("permissions") is not None
            or any(policy_key(k) for k in params.get("config") or {})
            or any(params.get(k) not in (None, v) for k, v in self.fields.items())
        ):
            raise ResumeError(key)
        self.opening, self.target = key, target
        params.update(self.fields)

    def matches(self, result, sandbox):
        policy = result.get(sandbox) or {}
        return (
            "approvalPolicy" not in self.fields
            or result.get("approvalPolicy") == self.fields["approvalPolicy"]
        ) and (
            "sandbox" not in self.fields
            or isinstance(policy, dict)
            and policy.get("type") == SANDBOX[self.fields["sandbox"]]
        )

    def confirm(self, key, result):
        thread = result.get("thread") if isinstance(result, dict) else None
        owner = thread_id(thread.get("id")) if isinstance(thread, dict) else None
        if (
            key != self.opening
            or not owner
            or self.target not in (None, owner)
            or not self.matches(result, "sandbox")
        ):
            raise ResumeError(key)
        self.owner = owner

    def observe(self, params):
        if self.owner and self.owner == params.get("threadId"):
            settings = params.get("threadSettings")
            if not isinstance(settings, dict) or not self.matches(
                settings, "sandboxPolicy"
            ):
                self.changed = True

    def handoff(self, args, thread, picker):
        # A stock picker redirect has not opened any thread. Preserve launch
        # options there, and never replay them on another conversation.
        if picker or (thread and thread == self.owner and not self.changed):
            return args
        return self.args
