"""Install a single model-input callback into a private Codex source tree."""

from pathlib import Path
import re
import shutil
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
# The only dependency on Codex session control flow. Whitespace and unrelated
# code around the projection may change between releases.
ANCHOR = re.compile(
    r"(?m)^(?P<indent> +)let\s+mut\s+prompt_input\s*=\s*projected\s*"
    r"\.into_iter\(\)\s*\.map\(ResponseItemEnvelope::into_item\)"
)
HOOK = """#[cfg(unix)]
let projected = {
    #[path = "decision_projection.rs"]
    mod decision_projection;
    if matches!(turn_context.session_source, SessionSource::Internal(_) | SessionSource::SubAgent(_)) {
        projected
    } else {
        let epoch = sess.state.lock().await.auto_compact_window_number();
        decision_projection::project(
            sess.thread_id(), &turn_context.sub_id, turn_context.model_context_window(),
            epoch, projected,
        ).await
    }
};
"""


def adapt(text):
    matches = list(ANCHOR.finditer(text))
    if len(matches) != 1:
        raise ValueError(
            "No unique normalized Codex prompt input. Keeping the official server."
        )
    anchor = matches[0]
    prefix = "".join(anchor["indent"] + line for line in HOOK.splitlines(True))
    if text[: anchor.start()].endswith(prefix):
        return text
    if "decision_projection" in text:
        raise ValueError("Conflicting adapter. Use a clean source tree.")
    return text[: anchor.start()] + prefix + text[anchor.start() :]


def prepare(source):
    workspace = source / "codex-rs"
    session = workspace / "core/src/session"
    version = tomllib.loads((workspace / "Cargo.toml").read_text())["workspace"][
        "package"
    ]["version"]
    path = session / "turn.rs"
    patched = adapt(path.read_text())
    path.write_text(patched)
    shutil.copyfile(ROOT / "native/decisions.rs", session / "decision_projection.rs")
    # Release archives bump the workspace manifest but leave local packages
    # at 0.0.0 in Cargo.lock. Keep external dependency checksums locked.
    lock = workspace / "Cargo.lock"
    blocks = lock.read_text().split("[[package]]")
    for i, block in enumerate(blocks):
        if "\nsource = " not in block:
            blocks[i] = block.replace('\nversion = "0.0.0"', f'\nversion = "{version}"')
    lock.write_text("[[package]]".join(blocks))


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
