#!/usr/bin/env bash
# Everything stays under this checkout. Add bin/ to PATH to opt in.
set -euo pipefail
base=$(dirname "$(dirname "$(readlink -f -- "$0")")")
mkdir -p "$base/dist"
entry="$base/dist/upstream"
target=${1:-}
if [[ -z $target && ! -x "$entry" && ! -x "$base/dist/stock/bin/codex" ]]; then
  target=$(command -v codex || true)
fi
if [[ -n $target ]]; then
  if [[ ! -x $target || -d $target || "$target" -ef "$base/bin/codex" || "$target" -ef "$base/bin/codex-decision-tree" ]]; then
    echo "Pass the official standalone Codex executable to scripts/install.sh." >&2
    exit 1
  fi
  [[ $target == /* ]] || target="$PWD/$target"
  ln -sfn "$target" "$entry"
fi
if [[ ! -x "$entry" && ! -x "$base/dist/stock/bin/codex" ]]; then
  echo 'Usage: scripts/install.sh /path/to/official/bin/codex' >&2
  exit 1
fi
python3 -IS -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else "Python 3.11+ required")'
if [[ ! -f "$base/dist/deps/websockets/__init__.py" ]]; then
  python3 -m pip install --disable-pip-version-check --no-deps --target "$base/dist/deps" 'websockets==15.0.1'
fi
python3 -IS -c 'import sys; sys.path.insert(0,sys.argv[1]); from websockets.asyncio.server import unix_serve' "$base/dist/deps"
printf 'Try the local demo with %q/bin/codex-decision-tree --demo\n' "$base"
printf 'Start a project with %q/bin/codex-decision-tree or add %q/bin to PATH.\n' "$base" "$base"
