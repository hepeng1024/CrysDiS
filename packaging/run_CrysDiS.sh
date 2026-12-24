#!/usr/bin/env bash
set -euo pipefail
APPDIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# Remember the pre-bundle search path for system browsers and file pickers.
export CRYSDIS_SYSTEM_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
export LD_LIBRARY_PATH="$APPDIR/_internal:$APPDIR/_internal/lib:${LD_LIBRARY_PATH:-}"
export CRYSDIS_NATIVE="${CRYSDIS_NATIVE:-0}"
exec "$APPDIR/CrysDiS" "$@"
