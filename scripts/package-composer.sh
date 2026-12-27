#!/usr/bin/env bash
# Install only for the exact official package selected by this checkout.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
exec python3 -IS "$root/scripts/composer.py" install "$@"
