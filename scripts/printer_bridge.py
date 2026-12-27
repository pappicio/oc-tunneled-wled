#!/usr/bin/env python3
"""The WLED macros on the printer in tunneled mode: its Moonraker is off, its API Server (1.24.6 or later) writes them.

usage: printer_bridge.py install HOST API_URL
       printer_bridge.py remove  HOST"""
import json
import os
import sys
import urllib.error
import urllib.request

PORT = int(os.environ.get("OC_PRINTER_API_PORT") or 8765)


def main():
    asked = {"install": sys.argv[3]} if sys.argv[1] == "install" else {"remove": True}
    try:
        request = urllib.request.Request("http://%s:%d/api/cmd/oc-wled-macros" % (sys.argv[2], PORT), json.dumps(asked).encode(),
                                         {"Content-Type": "application/json", "X-OC-Timeout": "30"}, method="POST")
        with urllib.request.urlopen(request, timeout=35) as r:
            answer = json.load(r)
    except urllib.error.HTTPError as exc:
        sys.exit("The API Server of the printer is too old for this." if exc.code == 404 else "API Server of the printer: %s" % exc)
    except (OSError, ValueError) as exc:
        sys.exit("The printer does not answer: %s" % exc)
    if not answer.get("success"):
        sys.exit("Printer: " + str(answer.get("stderr") or answer.get("stdout") or "no answer").strip())
    for line in str(answer.get("stdout") or "Nothing to do.").strip().splitlines():
        print("Printer: " + line)


main()
