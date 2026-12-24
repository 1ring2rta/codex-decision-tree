#!/usr/bin/env bash
# Always run inside a fresh source export. Never edit the installed CLI.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd -P)
source "$here/scripts/release.env"
cd "${1:?path to Codex source root}"
test -f codex-rs/tui/src/app.rs
patch="$here/$integration_patch"
test ! -e codex-rs/tui/src/app/decisions.rs
test ! -e codex-rs/core/src/tools/handlers/decisions.rs
test ! -e codex-rs/state/src/decisions.rs
git apply --check "$patch"
if [[ ${2:-} == --check ]]; then
  echo "All integration hunks apply to $PWD"
  exit 0
fi
grep -Fqx "version = \"$version\"" codex-rs/Cargo.toml
git apply "$patch"
install -m644 "$here/src/store.rs" codex-rs/state/src/decisions.rs
install -m644 "$here/src/tool.rs" codex-rs/core/src/tools/handlers/decisions.rs
install -m644 "$here/src/panel.rs" codex-rs/tui/src/app/decisions.rs
# The release export bumps the workspace version but ships a development lock.
# Only adjust local crates. Cargo --locked verifies the resulting dependency graph.
python3 - "$version" <<'PY'
import sys
from pathlib import Path
import tomllib
lock = Path("codex-rs/Cargo.lock")
parts = lock.read_text().split("[[package]]")
for i in range(1, len(parts)):
    p = tomllib.loads(parts[i])
    if p.get("version") == "0.0.0" and "source" not in p:
        parts[i] = parts[i].replace('version = "0.0.0"', f'version = "{sys.argv[1]}"', 1)
lock.write_text("[[package]]".join(parts))
PY
