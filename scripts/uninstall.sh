#!/bin/sh
# Removes only what this plugin wrote: the macros, the menu entry and the page on the touchscreen. The settings stay.
set -u
PLUGIN_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
# shellcheck source=/dev/null
. "$PLUGIN_DIR/scripts/env.sh"
"$PYTHON" -I "$PLUGIN_DIR/scripts/apply_macros.py" remove "$CONFIG_DIR" || true
printer_macros remove
printer_page remove
menu remove
echo "Settings kept in $DATA_DIR"
exit 0
