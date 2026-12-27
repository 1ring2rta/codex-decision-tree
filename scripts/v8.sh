#!/usr/bin/env bash
set -euo pipefail
export GITHUB_WORKSPACE="$(pwd -P)"
export RUNNER_TEMP="${1:?Pass an absolute path to a build cache}"
version=$(python3 .github/scripts/rusty_v8_bazel.py resolved-v8-crate-version)
target=x86_64-unknown-linux-gnu
mkdir -p "$RUNNER_TEMP"
pins="third_party/v8/rusty_v8_${version//./_}.sha256"
grep "release_${target}\." "$pins" > "$RUNNER_TEMP/pins"
test "$(wc -l <"$RUNNER_TEMP/pins")" = 2
(
cd "$RUNNER_TEMP"
while read -r hash file; do
  if [[ ! -f "$file" ]] || ! echo "$hash  $file" | sha256sum --check --status; then
    curl --fail --silent --show-error --location --retry 3 "https://github.com/openai/codex/releases/download/rusty-v8-v${version}/$file" -o "$file"
  fi
done < pins
sha256sum -c pins
)
export RUSTY_V8_ARCHIVE="$RUNNER_TEMP/librusty_v8_ptrcomp_sandbox_release_${target}.a.gz"
export RUSTY_V8_SRC_BINDING_PATH="$RUNNER_TEMP/src_binding_ptrcomp_sandbox_release_${target}.rs"
if ! grep -q 'rusty-v8-source' .cargo/config.toml; then
  python3 .github/scripts/prebuilt_v8_source.py
fi
printf 'export RUSTY_V8_ARCHIVE=%q RUSTY_V8_SRC_BINDING_PATH=%q\n' "$RUSTY_V8_ARCHIVE" "$RUSTY_V8_SRC_BINDING_PATH" > "$RUNNER_TEMP/env"
