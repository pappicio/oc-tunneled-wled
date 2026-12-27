#!/bin/sh
# Sourced by the other scripts: where things are on the SBC.
# shellcheck disable=SC2034
PLUGIN_DIR="${OC_PLUGIN_DIR:-$PLUGIN_DIR}"
PYTHON="$(command -v python3 || echo /usr/bin/python3)"
DATA_DIR="$HOME/printer_data/oc_wled_data"
CONFIG_DIR="${OC_CONFIG_DIR:-$HOME/printer_data/config}"
MY_NAME=opencreatorsbc.local
ICON="M12,2A7,7 0 0,0 5,9C5,11.38 6.19,13.47 8,14.74V17A1,1 0 0,0 9,18H15A1,1 0 0,0 16,17V14.74C17.81,13.47 19,11.38 19,9A7,7 0 0,0 12,2M9,21A1,1 0 0,0 10,22H14A1,1 0 0,0 15,21V20H9V21Z"
if ( : < /dev/tty > /dev/tty ) 2>/dev/null; then TTY=1; else TTY=0; fi
# oc-plugin shows the output of the scripts only at the end: what must be seen now goes to the terminal
say() { if [ "$TTY" = 1 ]; then printf '%s\n' "$*" > /dev/tty; [ ! -t 1 ] || return 0; fi; printf '%s\n' "$*"; }
menu() { NAVI="$CONFIG_DIR/.theme/navi.json" NAVI_HOST="$MY_NAME" "$PYTHON" -I "$PLUGIN_DIR/scripts/oc_navi.py" "$1" "OC WLED" 8790 "/" "$ICON" 92 || true; }
# the Klipper config of the printer, through its Moonraker: it answers only in SoC mode
printer_macros() {
    IP="$("$PYTHON" -I "$PLUGIN_DIR/scripts/oc_other.py" find 2>/dev/null)" || { echo "Printer not found: its macros are left as they are."; return 0; }
    "$PYTHON" -I "$PLUGIN_DIR/scripts/apply_macros.py" "$1-remote" "$IP" ${2:+"$2"} 2>/dev/null ||
        echo "The Moonraker of the printer does not answer now (tunneled mode): for the WLED_ / light macros in SoC mode too, update this plugin while the printer is in SoC mode."
}
