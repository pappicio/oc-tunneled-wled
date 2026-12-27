"""Reads the printer from Moonraker: here in tunneled mode, on the Creator in SoC mode."""
import http.client
import json
import re
import urllib.parse
import urllib.request

from engine import Status
from net import resolve

EXTRUDER = re.compile(r"extruder\d*")
WANTED = ("webhooks", "print_stats", "toolhead", "motion_report", "virtual_sdcard", "heater_bed", "led chamber_led")
LOCAL = "http://127.0.0.1:7125"


def number(value, default=0.0):
    return float(value) if isinstance(value, (int, float)) else default


def triple(values):
    if not isinstance(values, list) or not values or not all(isinstance(v, (int, float)) for v in values[:3]):
        return None
    return tuple([float(v) for v in values[:3]] + [0.0, 0.0])[:3]


def pair(section):
    if not isinstance(section, dict):
        return 0.0, 0.0
    a, b = section.get("temperature", 0.0), section.get("target", 0.0)
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return 0.0, 0.0
    return float(a), float(b)


def parse(st):
    """The "status" of /printer/objects/query -> Status"""
    def part(name):
        value = st.get(name)
        return value if isinstance(value, dict) else {}
    stats, head, motion = part("print_stats"), part("toolhead"), part("motion_report")
    led = part("led chamber_led").get("color_data")
    led = led[0] if isinstance(led, list) and led and isinstance(led[0], list) and len(led[0]) >= 4 else None
    if led and not all(isinstance(v, (int, float)) for v in led[:4]):
        led = None
    return Status(
        True, klippy=str(part("webhooks").get("state", "ready")), print_state=str(stats.get("state", "standby")),
        filament_used=number(stats.get("filament_used")), progress=number(part("virtual_sdcard").get("progress")),
        homed_axes=str(head.get("homed_axes", "")), active_extruder=str(head.get("extruder", "extruder")),
        pos=triple(motion.get("live_position") or head.get("position")),
        live_velocity=abs(number(motion.get("live_velocity"))),
        extruders={k: pair(v) for k, v in st.items() if EXTRUDER.fullmatch(k)}, bed=pair(st.get("heater_bed")),
        chamber_led=tuple(float(v) for v in led[:4]) if led else None)


class Moonraker:
    def __init__(self, forced, mode, creator):
        """forced(): address written by the user, or "". mode(): "soc" | "tunneled". creator: name of the printer"""
        self.forced, self.mode, self.creator = forced, mode, creator
        self.url, self.used, self.query, self.conn = "", "tunneled", None, None

    def base(self):
        url = self.forced()
        if url:
            self.used = "manual"
            return url
        self.used = self.mode()
        if self.used == "tunneled":
            return LOCAL
        ip = resolve(self.creator)
        return "http://%s:7125" % ip if ip else ""

    def _forget(self):
        self.query = None
        if self.conn:
            self.conn.close()
            self.conn = None

    def _get(self, path):
        """One connection kept open: with 10 questions a second, it halves the work of both sides."""
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme != "http":
            with urllib.request.urlopen(self.url + path, timeout=3) as r:
                return json.load(r)
        if self.conn is None:
            self.conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=3)
        self.conn.request("GET", path)
        r = self.conn.getresponse()
        data = r.read()
        if not 200 <= r.status < 300:
            raise OSError("HTTP %d" % r.status)
        return json.loads(data)

    def fetch(self):
        base = self.base()
        if base != self.url:
            self._forget()
            self.url = base
        if not base:
            return Status()
        for again in (True, False):
            reused = self.conn is not None
            try:
                if self.query is None:
                    names = self._get("/printer/objects/list")["result"]["objects"]
                    names = sorted(n for n in names if n in WANTED or EXTRUDER.fullmatch(n))
                    self.query = "/printer/objects/query?" + "&".join(urllib.parse.quote(n) for n in names)
                return parse(self._get(self.query)["result"]["status"])
            except (http.client.HTTPException, OSError, ValueError, KeyError, TypeError, AttributeError):
                self._forget()
                if not (again and reused):      # a connection closed meanwhile: once more with a new one
                    break
        return Status()

    def run(self, script):
        base = self.base()
        if not base:
            return False
        try:
            request = urllib.request.Request(base + "/printer/gcode/script", method="POST",
                                             data=urllib.parse.urlencode({"script": script}).encode())
            with urllib.request.urlopen(request, timeout=3) as r:
                return 200 <= r.status < 300
        except (OSError, ValueError, http.client.HTTPException):
            return False
