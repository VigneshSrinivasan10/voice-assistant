#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if command -v uv >/dev/null; then
    exec uv run --no-dev assistant "$@"
fi
exec .venv/bin/assistant "$@"
