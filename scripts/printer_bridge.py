#!/usr/bin/env python3
"""What this plugin asks the API Server of the printer (its bridge), in tunneled mode too, when that Moonraker is off.

usage: printer_bridge.py install HOST API_URL       the WLED macros (API Server 1.24.6 or later)
       printer_bridge.py remove  HOST
       printer_bridge.py page-install HOST          the page of HappyScreen (API Server 1.24.7 or later)
       printer_bridge.py page-remove  HOST"""
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oc_net  # noqa: E402

PORT = int(os.environ.get("OC_PRINTER_API_PORT") or 8765)


def main():
    what, host = sys.argv[1:3]
    if what.startswith("page-"):
        command, asked = "oc-happyscreen", {what[5:]: "oc-wled"}
    else:
        command, asked = "oc-wled-macros", {"install": sys.argv[3]} if what == "install" else {"remove": True}
    try:
        request = urllib.request.Request("http://%s:%d/api/cmd/%s" % (host, PORT, command), json.dumps(asked).encode(),
                                         {"Content-Type": "application/json", "X-OC-Timeout": "30"}, method="POST")
        with oc_net.send(request, timeout=35) as r:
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
