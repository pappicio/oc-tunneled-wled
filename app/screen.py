"""What the user ticked for the page on the touchscreen: actions ("s:paused") and effects ("b:fire", "u:mine").

One choice for this plugin and for oc-wled: it is on the board of the API Server of the printer, and a copy is here. It is read
there when this service starts, when a page (web or touchscreen) opens and when the Moonraker in use changes, and written only
when a tick changes; the higher "rev" wins. While the printer does not answer the copy here is used, and it is asked again once a
minute until it does."""
import json
import os
import threading
import urllib.error
import urllib.request

import config
import layers
import oc_net
from engine import TEST_STATES
from net import resolve

KEY, MOST, AGAIN = "oc-wled-screen", 40, 60.0
FIRST = ["s:heating", "s:printing", "s:paused", "s:complete"]
STATES = {"idle": "Idle", "heating": "Heating", "heating_bed": "Bed heating", "ready": "Ready", "printing": "Printing",
          "paused": "Paused", "complete": "Print finished", "cancelled": "Print cancelled", "cooldown": "Cooldown",
          "error": "Error", "klipper_wait": "Waiting Klipper", "klipper_ok": "Klipper ready"}


def clean(raw):
    """A valid {"rev", "on", "items"}, or None."""
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list) or not isinstance(raw.get("rev"), int) or raw["rev"] < 0:
        return None
    items = []
    for x in raw["items"]:
        if isinstance(x, str) and x not in items and (x[2:] in TEST_STATES if x.startswith("s:") else layers.ID.fullmatch(x)):
            items.append(x)
    return {"rev": raw["rev"], "on": raw.get("on") is not False, "items": items[:MOST]}


class Screen:
    def __init__(self, path, library, creator, stop, log):
        self.path, self.library, self.creator, self.stop, self.log = path, library, creator, stop, log
        self.lock, self.wake, self.changes, self.made = threading.Lock(), threading.Event(), 0, None
        self.asking = threading.Lock()
        self.page, self.note = None, ""         # the page as it was last asked for, and what the printer said
        try:
            with open(path, encoding="utf-8") as f:
                self.now = clean(json.load(f))
        except (OSError, ValueError):
            self.now = None
        self.now = self.now or {"rev": 0, "on": True, "items": list(FIRST)}
        self.port = int(os.environ.get("OC_PRINTER_API_PORT") or 8765)

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
        self.wake.set()

    # ------------------------------------------------------------ the ticks

    def keep(self, new):
        self.now, self.made = new, None
        config.write_atomic(self.path, json.dumps(new))

    def set(self, data):
        """{"items": [...]} and/or {"on": true}: "on" is the page itself, on the touchscreen or not."""
        with self.lock:
            items = data.get("items", self.now["items"])
            new = clean({"rev": self.now["rev"] + 1, "on": data.get("on", self.now["on"]), "items": items})
            if new is None or len(new["items"]) != len(items) or not isinstance(data.get("on", True), bool):
                raise ValueError("at most %d actions and effects, each one once" % MOST)
            self.keep(new)
        self.wake.set()
        return self.shown()

    def shown(self):
        return dict(self.now, note=self.note)

    def edited(self):
        """An effect was saved or deleted: its name may be another."""
        self.changes, self.made = self.changes + 1, None

    def label(self):
        return "%d.%d" % (self.now["rev"], self.changes)

    def buttons(self):
        """[{"id", "text"}] in the order of the ticks, without effects that are not on this machine."""
        if self.made is None:
            out = []
            for x in self.now["items"]:
                try:
                    out.append({"id": x, "text": STATES[x[2:]] if x[0] == "s" else self.library.load(x)["name"]})
                except (OSError, ValueError):
                    pass
            self.made = out
        return self.made

    def fresh(self):
        """For the web page: the ticks of the printer if it answers at once, else those here."""
        t = threading.Thread(target=self.sync, daemon=True)
        t.start()
        t.join(1.5)
        return self.shown()

    # ------------------------------------------------------------ the board of the printer

    def run(self):
        while not self.stop.is_set():
            self.wake.wait()
            self.wake.clear()
            while not self.stop.is_set() and not self.sync():
                self.wake.wait(AGAIN)
                self.wake.clear()

    def ask(self, ip, path, data=None):
        request = urllib.request.Request("http://%s:%d/api/%s" % (ip, self.port, path), data=data)
        go = oc_net.send if path.startswith("cmd/") else urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        with go(request, timeout=8) as r:
            return json.load(r)

    def sync(self):
        with self.asking:
            ip = resolve(self.creator)
            try:
                return bool(ip) and self.sync_ticks(ip) and self.sync_page(ip)
            except (OSError, ValueError) as e:
                self.log(2, "touchscreen: the API Server of the printer does not answer: %s" % e)
                return False

    def sync_ticks(self, ip):
        there = None
        try:
            there = clean(json.loads(self.ask(ip, "data/" + KEY).get("value") or "null"))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        except (ValueError, AttributeError):
            pass
        with self.lock:
            mine = self.now
            if there and there["rev"] > mine["rev"]:
                self.keep(there)
                self.log(1, "touchscreen: choice of the printer, %d buttons" % len(there["items"]))
                return True
        if mine["rev"] and (not there or there["rev"] < mine["rev"]):
            self.ask(ip, "data/" + KEY, json.dumps(mine).encode())
            self.log(1, "touchscreen: choice sent to the printer")
        return self.now is mine         # changed meanwhile: once more

    def sync_page(self, ip):
        """The page put on the touchscreen or taken away: once at start, then only when that changes."""
        on = self.now["on"]
        if on == self.page:
            return True
        try:
            said = self.ask(ip, "cmd/oc-happyscreen", json.dumps({"install" if on else "remove": "oc-wled"}).encode())
            self.note = str(said.get("stdout") or said.get("stderr") or "").strip()
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            self.note = "Update api-server on the printer."
        self.page = on
        self.log(1, "touchscreen: %s" % (self.note or "nothing to do"))
        return self.now["on"] == on
