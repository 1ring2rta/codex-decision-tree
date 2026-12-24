#!/usr/bin/env bash
# Build the optional private App Server in a clean, disposable tree.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
version=0.179.0
sha256=98ef2037f59f44e1f2063ec21db3db1ea317a92c73aba212ee05a7d3227f6f57
if (( $# )); then
  version=$1
  sha256=${2:?Pass the SHA-256 of the specified Codex release archive}
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $sha256 =~ ^[a-fA-F0-9]{64}$ ]]
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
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
cargo "+$toolchain" build --locked -p codex-cli --bin codex
bash "$root/scripts/package-composer.sh" "$(cargo "+$toolchain" metadata --no-deps --format-version 1 | python3 -c 'import json,sys;print(json.load(sys.stdin)["target_directory"])')/debug/codex"
