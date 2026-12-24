#!/usr/bin/env bash
# Install alongside stock Codex. Use matching, locally installed upstream helpers.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd -P)
source "$here/scripts/release.env"
exe=$(realpath "${1:?path to the patched executable}")
stock=${CODEX_STOCK:-"$here/dist/stock/bin/codex"}
if [[ ! -x "$stock" && -z ${CODEX_STOCK:-} ]]; then stock=$(command -v codex || true); fi
if [[ -z "$stock" || ! -x "$stock" ]]; then
  echo "Set CODEX_STOCK to the official $version standalone bin/codex." >&2
  exit 1
fi
official=$(realpath "$stock")
root=$(dirname "$(dirname "$official")")
test "$("$exe" --version)" = "codex-cli $version"
if [[ ! -f "$root/codex-package.json" ]] || ! grep -Fq "\"version\": \"$version\"" "$root/codex-package.json"; then
  echo "Set CODEX_STOCK to the official $version standalone bin/codex to supply matching helpers." >&2
  exit 1
fi
out="$here/dist/$version"
mkdir -p "$out/bin"
if [[ ! -f "$out/codex-package.json" ]]; then
  cp -a "$root"/{codex-resources,codex-path} "$out/"
  cp -a "$root"/bin/{codex-code-mode-host,codex-exec-server} "$out/bin/"
  cp -a "$root/codex-package.json" "$out/"
fi
tmp=$(mktemp "$out/bin/.codex.XXXXXX")
trap 'if [[ -e "$tmp" ]]; then unlink "$tmp"; fi' EXIT
strip -o "$tmp" "$exe"
chmod 755 "$tmp"
test "$("$tmp" --version)" = "codex-cli $version"
# Test the actual bundle, including the upstream code-mode host, before activation.
python3 "$here/tests/terminal.py" "$tmp" --no-daemon --enable code_mode_only
mv -f "$tmp" "$out/bin/codex"
ln -s "$version" "$here/dist/.next-$$"
mv -Tf "$here/dist/.next-$$" "$here/dist/current"
"$here/bin/codex-decisions" --version
