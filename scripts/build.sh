#!/usr/bin/env bash
# Linux x86_64, Python 3.12+, the Rust toolchain in the upstream release.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd -P)
source "$here/scripts/release.env"
umask 077
work=$(mktemp -d "${TMPDIR:-/tmp}/codex-decisions.XXXXXXXX")
printf 'Build directory  %s\n' "$work"
cd "$work"
url="https://codeload.github.com/openai/codex/tar.gz/refs/tags/rust-v$version"
curl -fsSL --retry 3 "$url" -o release.tar.gz
echo "$archive_sha256  release.tar.gz" | sha256sum --check
mkdir upstream
tar -xf release.tar.gz -C upstream --strip-components=1
cd upstream
"$here/scripts/prepare.sh" "$PWD"
"$here/scripts/v8.sh" "$work/v8"
source "$work/v8/env"
cd codex-rs
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_DEV_DEBUG_ASSERTIONS=false
export CARGO_PROFILE_DEV_OVERFLOW_CHECKS=true CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-8}"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$work/target}"
cargo build --locked -p codex-cli --bin codex
cargo test --locked -p codex-state --lib decisions::
python3 "$here/tests/terminal.py" "$CARGO_TARGET_DIR/debug/codex" --no-daemon
"$here/scripts/package.sh" "$CARGO_TARGET_DIR/debug/codex"
printf 'Ready  %s/bin/codex-decisions\n' "$here"
