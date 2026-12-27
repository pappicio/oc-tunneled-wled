#!/usr/bin/env python3
"""usage: import_settings.py DATA_DIR     Copies settings and own effects of the oc-wled that runs on the printer, if there
are none here."""
import json
import os
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import layers  # noqa: E402


def main():
    data = sys.argv[1]
    if os.path.exists(os.path.join(data, "config.json")):
        return
    ip = subprocess.run([sys.executable, "-I", os.path.join(HERE, "..", "scripts", "oc_other.py"), "find"],
                        stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
    if not ip:
        return
    base = "http://%s:8790/api/" % ip

    def ask(path, body=None):
        with urllib.request.urlopen(base + path, data=body and json.dumps(body).encode(), timeout=5) as r:
            return json.load(r)
    try:
        cfg = ask("config")["config"]
        cfg["moonraker_url"] = ""
        mine = [e["id"] for e in ask("effects")["effects"] if e["id"].startswith("u:")]
        library = layers.Library("", os.path.join(data, "effects"))
        for eid in mine:
            library.save(eid, ask("effects/get", {"id": eid})["effect"])
        config.save(os.path.join(data, "config.json"), config.sanitize(cfg))
    except (OSError, ValueError, KeyError, TypeError):
        return
    print("Settings of the OC WLED on the printer copied here (%d own effects)." % len(mine))


main()
