#!/usr/bin/env bash
# Build the optional private App Server in a clean, disposable tree.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
if [[ ${1:-} == --check ]]; then
  shift
  exec python3 -IS "$root/scripts/composer.py" check "$@"
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
tmp=$(realpath "$tmp")
python3 -IS "$root/scripts/composer.py" plan "$tmp/install.json" "$@" > "$tmp/release"
read -r version sha256 < "$tmp/release"
echo "Building native composition for Codex $version"
if [[ -n ${CODEX_DECISIONS_CLI:-} && $CODEX_DECISIONS_CLI != /* ]]; then
  export CODEX_DECISIONS_CLI="$PWD/$CODEX_DECISIONS_CLI"
fi
cd "$tmp"
curl -fsSL --retry 3 "https://codeload.github.com/openai/codex/tar.gz/refs/tags/rust-v$version" -o upstream.tar.gz
echo "$sha256  upstream.tar.gz" | sha256sum -c -
tar -xzf upstream.tar.gz --strip-components=1
bash "$root/scripts/v8.sh" "$tmp/v8"
source "$tmp/v8/env"
python3 "$root/scripts/prepare.py" "$tmp"
cd codex-rs
toolchain=$(python3 -c 'import tomllib; print(tomllib.load(open("rust-toolchain.toml", "rb"))["toolchain"]["channel"])')
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_DEV_DEBUG_ASSERTIONS=false CARGO_INCREMENTAL=0
# Keep the dev profile's short link step while optimizing the long-lived server.
export CARGO_PROFILE_DEV_OPT_LEVEL=${CARGO_PROFILE_DEV_OPT_LEVEL:-1}
cargo "+$toolchain" build --locked -p codex-cli --bin codex
target=$(cargo "+$toolchain" metadata --no-deps --format-version 1 | python3 -c 'import json,sys;print(json.load(sys.stdin)["target_directory"])')
bash "$root/scripts/package-composer.sh" "$target/debug/codex" "$tmp/install.json"
