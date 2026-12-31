#!/bin/sh
# OC Tunneled WLED - run by oc-plugin on the SBC.   install.sh [--update]
set -eu
PLUGIN_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
# shellcheck source=/dev/null
. "$PLUGIN_DIR/scripts/env.sh"
[ ! -d /usr/data/opencreator ] || { say "ERROR: this is the printer, and this plugin is for the SBC."; exit 1; }
[ "$(id -u)" != 0 ] || { say "ERROR: log in as the normal user (for example pi), not as root."; exit 1; }
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { say "ERROR: Python 3.9 or newer is needed."; exit 1; }

mkdir -p "$DATA_DIR"
# the settings of the one on the printer, if this one has none: done now, because that one must be removed
"$PYTHON" -I "$PLUGIN_DIR/app/import_settings.py" "$DATA_DIR" || true
sh "$PLUGIN_DIR/scripts/oc-side.sh" only oc-wled "OC WLED" 8790 "${1:-}"

say "[1/4] The printer and the SBC: API Server, Mode Monitor"
sh "$PLUGIN_DIR/scripts/oc-peer.sh" sbc "${1:-}" || true
say "[2/4] WLED macros in the Klipper config, here and on the printer"
"$PYTHON" -I "$PLUGIN_DIR/scripts/apply_macros.py" install "$CONFIG_DIR" http://127.0.0.1:8790 || say "WARNING: Klipper macros not set up."
printer_macros install "http://opencreatorsbc.local:8790"      # a label: the macros read the address in the link
say "[3/4] Menu of Mainsail"
menu add
say "[4/4] Page on the touchscreen of the printer"
if grep -q '"on": false' "$DATA_DIR/screen.json" 2>/dev/null; then echo "Switched off in the settings page."; else printer_page install; fi
say "Done. Settings: http://$MY_NAME:8790/   In WLED: Config > Sync Interfaces > Receive UDP realtime."
