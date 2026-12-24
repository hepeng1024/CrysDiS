#!/usr/bin/env bash
set -euo pipefail
APPDIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$DEST"
# Desktop Exec has its own escaping rules in addition to double quoting.
EXEC_PATH="${APPDIR//\\/\\\\}"
EXEC_PATH="${EXEC_PATH//\"/\\\"}"
EXEC_PATH="${EXEC_PATH//\$/\\\$}"
EXEC_PATH="${EXEC_PATH//\`/\\\`}"
EXEC_PATH="${EXEC_PATH//%/%%}"
printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=CrysDiS' \
  'Comment=Crystal structure and dynamical electron diffraction' \
  "Exec=\"$EXEC_PATH/run_CrysDiS.sh\"" "Icon=$APPDIR/assets/CrysDiS.png" \
  'Terminal=true' 'Categories=Education;Science;' 'StartupNotify=true' \
  > "$DEST/CrysDiS.desktop"
chmod +x "$DEST/CrysDiS.desktop"
printf 'Installed %s\nRe-run this installer after moving the application folder.\n' "$DEST/CrysDiS.desktop"
