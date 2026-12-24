#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
exe=$(realpath "$1")
stock="$root/dist/upstream"
if [[ ! -x "$stock" ]]; then stock="$root/dist/stock/bin/codex"; fi
official=$(realpath "$stock")
bundle=$(dirname "$(dirname "$official")")
test "$("$official" --version)" = "$("$exe" --version)"
test -f "$bundle/codex-package.json"
grep -aFq 'CODEX_DECISIONS_SOCKET' "$exe"
out="$root/dist/composer"
mkdir -p "$out/bin"
tmp=$(mktemp "$out/bin/.codex.XXXXXX")
trap 'rm -f "$tmp"' EXIT
strip -o "$tmp" "$exe"
chmod 755 "$tmp"
for file in codex-resources codex-path codex-package.json bin/codex-code-mode-host bin/codex-exec-server; do
  test -e "$bundle/$file"
  ln -sfn "$bundle/$file" "$out/$file"
done
mv -f "$tmp" "$out/bin/codex"
python3 -IS - "$root" "$official" "$out" <<'PYTHON'
import json
from pathlib import Path
import sys
root, stock, package = map(Path, sys.argv[1:])
sys.path[:0] = [str(root / "plugin"), str(root / "dist/deps")]
from main import backend, identity
manifest = json.loads((stock.parent.parent / "codex-package.json").read_text())
server = package / "bin/codex"
binding = {"protocol": 1, "stock": identity(stock), "server": identity(server), "package": manifest}
tmp = package / ".binding"
tmp.write_text(json.dumps(binding))
tmp.replace(package / "binding.json")
assert backend(str(stock), package) == str(server)
PYTHON
echo "Installed the private composition server in $out."
