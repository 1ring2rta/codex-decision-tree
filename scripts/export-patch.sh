#!/usr/bin/env bash
# Produce a single git-apply patch without a build, Cargo.lock changes or binaries.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/release.env
python3 - "$integration_patch" <<'PY'
from pathlib import Path
import sys

destinations = {
    "src/store.rs": "codex-rs/state/src/decisions.rs",
    "src/tool.rs": "codex-rs/core/src/tools/handlers/decisions.rs",
    "src/panel.rs": "codex-rs/tui/src/app/decisions.rs",
}
sys.stdout.write(Path(sys.argv[1]).read_text(encoding="utf-8"))
for source, target in destinations.items():
    lines = Path(source).read_text(encoding="utf-8").splitlines()
    print(f"diff --git a/{target} b/{target}")
    print("new file mode 100644")
    print("--- /dev/null")
    print(f"+++ b/{target}")
    print(f"@@ -0,0 +1,{len(lines)} @@")
    for line in lines:
        print("+" + line)
PY
