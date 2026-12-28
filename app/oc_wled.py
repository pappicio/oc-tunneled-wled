#!/usr/bin/env python3
"""OC Tunneled WLED: a WLED strip driven by the state of the printer, from the SBC. Page and API on port 8790.

The Python version of oc-wled, which runs on the printer: same page, same settings, same light. Standard library only."""
import argparse
import copy
import json
import mimetypes
import os
import signal
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config  # noqa: E402
import fx  # noqa: E402
import layers  # noqa: E402
import wled  # noqa: E402
from agent import Agent  # noqa: E402
from engine import TEST_STATES, Engine, Status, Test  # noqa: E402
from moonraker import Moonraker  # noqa: E402
from screen import STATES, Screen  # noqa: E402

ROOT = os.path.dirname(HERE)
with open(os.path.join(ROOT, "opencreator-plugin.json"), encoding="utf-8") as _f:
    VERSION = json.load(_f)["version"]
CREATOR = os.environ.get("OC_PRINTER_HOST") or "opencreatorsoc.local"
MONITOR = os.environ.get("OC_MODE_MONITOR") or "http://127.0.0.1:8765"
MAX_BODY = 64 * 1024
INFO_EVERY = 15.0
LEVELS = ("off", "activity", "debug", "verbose")
LIGHT_OFF = "SET_LED LED=chamber_led RED=0 GREEN=0 BLUE=0 WHITE=0"


class Bad(ValueError):
    """The request is wrong."""


class Mode:
    """"soc" or "tunneled": the Mode Monitor of this SBC knows. While it does not answer, the last one stays."""

    def __init__(self):
        self.value, self.asked = "tunneled", -9e9

    def __call__(self):
        now = time.monotonic()
        if now - self.asked >= 5.0:
            self.asked = now
            try:
                with urllib.request.urlopen(MONITOR + "/status", timeout=2) as r:
                    self.value = {b"on": "tunneled", b"off": "soc"}.get(r.read(16).strip(), self.value)
            except (OSError, ValueError):
                pass
        return self.value


class Daemon:
    def __init__(self, data):
        self.path = lambda name: os.path.join(data, name)
        self.level = 0
        self.library = layers.Library(os.path.join(ROOT, "effects", "builtin"), self.path("effects"))
        self.cfg = config.load(self.path("config.json"))
        self.engine = Engine(self.cfg, self.library, self.log)
        self.lock = self.engine.lock
        self.engine.reload_custom()
        self.set_level()
        self.moon = Moonraker(lambda: self.cfg["moonraker_url"], Mode(), CREATOR)
        self.link = wled.Link()
        self.stop, self.wake = threading.Event(), threading.Event()
        self.status = Status()
        self.good, self.good_at = None, None            # the last answer of Moonraker
        self.info, self.info_ok, self.info_at, self.seen = {}, False, -9e9, False
        self.wanted, self.applied, self.applied_bri = True, None, None      # light on or off, as asked and as WLED has it
        self.preview_until, self.preview = 0.0, None
        self.sent, self.sent_at = None, 0.0
        self.manual_off = bool(self.read_json("state.json").get("off"))
        saved = self.read_json("chamber_led_state.json")
        color = saved.get("color")
        self.light = tuple(color) if saved.get("active") and isinstance(color, list) and len(color) == 4 and \
            all(config.is_number(v) for v in color) else None               # the printer's own light, as it was
        self.last_pos, self.moved_at = None, -9e9
        self.screen = Screen(self.path("screen.json"), self.library, CREATOR, self.stop, self.log)

    def read_json(self, name):
        try:
            with open(self.path(name), encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    # ------------------------------------------------------------ log

    def log(self, level, text):
        if level <= self.level:
            stamp = time.strftime("%H:%M:%S ") if self.level else ""
            print("[OC Tunneled WLED] %s%s" % (stamp, text), flush=True)

    def set_level(self):
        new = LEVELS.index(self.cfg["log_level"])
        if new != self.level:
            old, self.level = self.level, max(new, self.level)
            self.log(0, "activity log: %s -> %s" % (LEVELS[old], LEVELS[new]))
            self.level = new

    # ------------------------------------------------------------ settings

    def set_config(self, raw):
        with self.lock:
            new, old = config.sanitize(raw), self.cfg["wled"]["host"]
            config.save(self.path("config.json"), new)
            self.cfg = new
            self.set_level()
            if new["wled"]["host"] != old:
                self.info, self.info_ok, self.info_at, self.engine.detected = {}, False, -9e9, 0
            self.engine.set_config(new)
            self.log(1, "settings saved")
        self.wake.set()
        return new

    def change_wled(self, **values):
        new = copy.deepcopy(self.cfg)
        new["wled"].update(values)
        return self.set_config(new)

    def set_power(self, on):
        self.manual_off = not on
        config.write_atomic(self.path("state.json"), json.dumps({"off": self.manual_off}))
        self.wake.set()

    # ------------------------------------------------------------ Moonraker

    def save_light(self, color):
        self.light = color
        if color is None:
            try:
                os.unlink(self.path("chamber_led_state.json"))
            except OSError:
                pass
        else:
            config.write_atomic(self.path("chamber_led_state.json"), json.dumps({"active": True, "color": list(color)}))

    def chamber_light(self, s, now):
        """The printer's own light: off while it prints or moves, then back as it was."""
        if not s.connected:
            return
        moving = s.live_velocity > 0.1
        if s.pos:
            moving = moving or bool(self.last_pos) and any(abs(a - b) > 0.05 for a, b in zip(s.pos, self.last_pos))
            self.last_pos = s.pos
        if moving:
            self.moved_at = now
        active = s.print_state in ("printing", "paused") or now - self.moved_at < 1.5
        if active and self.light is None:
            if s.chamber_led:
                self.save_light(s.chamber_led)
                if self.moon.run(LIGHT_OFF):
                    self.log(0, "chamber_led switched off")
                else:
                    self.save_light(None)
        elif active and s.chamber_led and any(v > 0.001 for v in s.chamber_led):
            self.moon.run(LIGHT_OFF)
        elif not active and self.light is not None:
            if self.moon.run("SET_LED LED=chamber_led RED=%.5f GREEN=%.5f BLUE=%.5f WHITE=%.5f" % self.light):
                self.save_light(None)
                self.log(0, "chamber_led restored")

    def poll_loop(self):
        while not self.stop.is_set():
            s, now = self.moon.fetch(), time.monotonic()
            with self.lock:
                old, self.status = self.status, s
                for what, a, b in (("moonraker", old.connected, s.connected), ("klippy", old.klippy, s.klippy),
                                   ("print", old.print_state, s.print_state), ("tool", old.active_extruder, s.active_extruder)):
                    if a != b:
                        self.log(2, "%s: %s -> %s" % (what, a, b))
                if self.level == 3:
                    self.log(3, "poll: %s" % {k: v for k, v in vars(s).items() if v is not None})
                show = s
                if s.connected:
                    self.good, self.good_at = s, now
                elif self.good and now - self.good_at <= self.cfg["states"]["klipper_wait"]["lost_s"] + 1.0:
                    show = self.good.as_lost()      # one answer missed: the drawing does not go dark for a moment
            self.chamber_light(s, now)
            self.engine.update(show)
            self.stop.wait(self.engine.poll_ms() / 1000.0)

    # ------------------------------------------------------------ WLED

    def control_loop(self):
        while not self.stop.is_set():
            self.wake.wait(0.5)
            self.wake.clear()
            host, now = self.cfg["wled"]["host"], time.monotonic()
            if not host or not self.cfg["enabled"]:
                continue
            if now - self.info_at >= INFO_EVERY:
                self.info_at = now
                try:
                    info = self.link.get(host, "/json/info", 3)
                except wled.Problem as e:
                    self.log(0 if self.info_ok else 2, "WLED unreachable: %s" % e)
                    self.link.names.forget(host)
                    self.info_ok, self.info_at = False, now - INFO_EVERY + 2.0
                else:
                    count = wled.whole(wled.dig(info, "leds", "count"), 0)
                    if not self.info_ok:
                        self.log(0, "WLED connected: %s (%s LEDs)" % (info.get("name"), count))
                        self.applied = self.applied_bri = None
                    with self.lock:
                        if host == self.cfg["wled"]["host"]:
                            self.info, self.info_ok, self.seen, self.engine.detected = info, True, True, count
            if self.info_ok and now >= self.preview_until:
                self.apply_power(host)

    def apply_power(self, host):
        on, bri = self.wanted, self.cfg["wled"]["master_brightness"]
        if on == self.applied and (not on or bri == self.applied_bri):
            return
        try:
            if on:
                state = self.link.get(host, "/json/state", 3)
                if state.get("on") is not True or state.get("bri") != bri:      # already so: touching it would flash
                    self.link.call(host, "/json/state", {"on": True, "bri": bri, "lor": 0, "tt": 0}, 3)
            else:
                # without "live": false WLED keeps showing our last frame, even if off. The pause lets a frame that is
                # being sent arrive first: it would turn the strip on again
                time.sleep(0.1)
                self.link.call(host, "/json/state", {"on": False, "live": False, "tt": 0}, 3)
        except wled.Problem as e:
            self.log(0, "WLED state change failed: %s" % e)
            self.info_ok, self.info_at = False, time.monotonic() - INFO_EVERY + 2.0
            return
        self.log(1, "WLED %s" % ("on" if on else "off"))
        self.applied, self.applied_bri = on, bri if on else self.applied_bri

    def outgoing(self, frame):
        return frame[::-1] if self.cfg["wled"]["reverse"] else frame

    def render_loop(self):
        while not self.stop.is_set():
            started = time.monotonic()
            with self.lock:
                state, frame, on = self.engine.render()
                on = on and not self.manual_off
                if on != self.wanted:
                    self.wanted = on
                    self.wake.set()
                w = self.cfg["wled"]
                go = (self.cfg["enabled"] and w["host"] and on and self.seen and started >= self.preview_until
                      and (self.engine.klipper is not None or self.engine.test)
                      and (w["led_count"] > 0 or self.engine.detected > 0))
            if go:
                out = self.outgoing(frame)
                if out != self.sent or started - self.sent_at >= 0.25:
                    if not self.link.send(w["host"], w["udp_port"], out, w["offset"]):
                        self.log(2, "frame not sent to %s" % w["host"])
                    self.sent, self.sent_at = out, started
            self.stop.wait(max(0.001, 1.0 / self.cfg["engine"]["fps"] - (time.monotonic() - started)))

    def release(self):
        """The strip keeps the last frame while the plugin restarts."""
        w = self.cfg["wled"]
        if w["host"] and self.engine.out and self.wanted and self.seen:
            self.link.send(w["host"], w["udp_port"], self.outgoing(self.engine.out), w["offset"])

    # ------------------------------------------------------------ requests of the page

    def status_json(self):
        with self.lock:
            e, s, w, now, info = self.engine, self.status, self.cfg["wled"], time.monotonic(), self.info
            hot = max(s.extruders.values(), key=lambda x: (x[1], x[0]), default=(0.0, 0.0))
            left, t, st, static = max(0.0, self.preview_until - now), e.test, self.cfg["states"]["printing"], None
            frame = self.preview if left and self.preview else fx.to_bytes(e.out or []).hex()
            if t and t.fixed:
                mm = {a: e.fixed_mm(st, a) for a in "xy"}
                static = {"x_mm": round(mm["x"], 1), "y_mm": round(mm["y"], 1), "x_frac": t.fixed[0], "y_frac": t.fixed[1],
                          "x2": "inverted" if t.x2_inverted else "same", "x_u": round(e.calibrated(st, "x", mm["x"]), 3),
                          "y_u": round(e.calibrated(st, "y", mm["y"]), 3), "leds": e.seg_led}
            return {
                "wl_preview": left, "version": VERSION, "moon_mode": self.moon.used, "enabled": self.cfg["enabled"],
                "state": e.state, "klipper": e.klipper, "n": e.n, "frame": frame, "testing": t is not None,
                "test_motion": t.motion if t else None, "test_static": static,
                "printer": {"connected": s.connected, "klippy": s.klippy, "print_state": s.print_state,
                            "progress": round(s.progress, 3), "hotend": hot, "bed": s.bed, "active_extruder": s.active_extruder},
                "moonraker": {"url": self.moon.url, "connected": s.connected},
                "wled": {"host": w["host"], "ip": self.link.names.known.get(w["host"], ""), "ok": self.info_ok,
                         "name": info.get("name", ""), "version": info.get("ver", ""),
                         "count": wled.dig(info, "leds", "count") or 0, "power": self.applied, "manual_off": self.manual_off,
                         "brightness": round(w["master_brightness"] * 100 / 255)}}

    def start_test(self, data):
        def real(key, default=None):
            v = data.get(key)
            if v is None:
                return default
            try:
                return float(v)
            except (TypeError, ValueError):
                raise Bad("'%s' must be a number" % key)
        state, motion, progress = data.get("state"), data.get("motion"), real("progress")
        if state not in TEST_STATES:
            raise Bad("unknown state")
        if motion not in (None, "x", "y", "diagonal", "static"):
            raise Bad("unknown carriage test motion")
        fixed = None
        if motion == "static":
            places = {None: 0.5, "start": 0.0, "center": 0.5, "end": 1.0}
            if data.get("x") not in places or data.get("y") not in places:
                raise Bad("position must be start, center or end")
            if data.get("x2") not in (None, "same", "inverted"):
                raise Bad("x2 must be same or inverted")
            fixed = (places[data.get("x")], places[data.get("y")])
        seconds = min(600.0 if fixed else 120.0, max(1.0, real("seconds", 20.0)))
        custom = layers.validate(data["custom"]) if data.get("custom") is not None else None
        with self.lock:
            self.engine.seg_led = {}
            self.engine.test = Test(state, time.monotonic(), seconds, None if progress is None else fx.clamp01(progress),
                                    motion, fixed, data.get("x2") == "inverted", custom)
        self.log(1, "test %s for %.0f s" % (state, seconds))
        return {"ok": True}

    def play(self, item, keep):
        """A button of the touchscreen: 10 seconds, or with "keep" until it is stopped or a print starts."""
        if not isinstance(item, str) or not any(b["id"] == item for b in self.screen.buttons()):
            raise Bad("not one of the buttons")
        state, custom = item[2:], None
        if item[0] == "s":
            name = STATES[state]
        else:
            custom = self.library.load(item)
            state, name = "complete", custom["name"]
        with self.lock:
            keep = keep is True and self.status.print_state not in ("printing", "paused")
            self.engine.seg_led = {}
            self.engine.test = Test(state, time.monotonic(), 9e9 if keep else 10.0, custom=custom, name=name, item=item,
                                    keep=keep)
        if self.manual_off:
            self.set_power(True)
        self.log(1, "touchscreen: %s%s" % (name, ", kept on" if keep else ""))

    def wled_preview(self, host, data):
        if not host:
            raise wled.Problem("no WLED chosen")
        effect, color, percent, state = wled.look(data)
        seconds, now = min(60, max(3, wled.whole(data.get("seconds"), 10))), time.monotonic()
        running, self.preview_until = now < self.preview_until, now + seconds       # our frames stop first
        time.sleep(0.06)
        try:
            self.link.call(host, "/json/state", state, 6)
        except wled.Problem:
            self.preview_until = 0.0
            raise
        self.log(1, "WLED effect test: %d, %s, %d%%, %d s" % (effect, color, percent, seconds))
        if not running:
            def peek():
                wled.Peek(self.link, host, lambda: 0 if self.stop.is_set() else self.preview_until - time.monotonic(),
                          self.show_preview).run()
                self.preview, self.applied, self.applied_bri = None, None, None
                self.wake.set()
            threading.Thread(target=peek, daemon=True).start()
        return {"ok": True, "seconds": seconds}

    def show_preview(self, raw):
        """The colours of the whole strip -> those of our LEDs (offset, direction)."""
        with self.lock:
            w, n = self.cfg["wled"], self.engine.n
        leds = [raw[k:k + 3].hex() for k in range(w["offset"] * 3, min(len(raw), (w["offset"] + n) * 3), 3)]
        leds += ["000000"] * (n - len(leds))
        self.preview = "".join(leds[::-1] if w["reverse"] else leds)

    def get(self, path):
        if path == "/api/status":
            return self.status_json()
        if path == "/api/config":
            return {"config": self.cfg, "defaults": config.DEFAULTS, "test_states": list(TEST_STATES)}
        if path == "/api/screen":
            return self.screen.fresh()
        if path == "/api/effects":
            return {"effects": self.library.listing(lambda text: self.log(0, text)), "states": list(layers.STATES),
                    "max_layers": layers.MAX_LAYERS}
        return None

    def post(self, path, data):
        host = str(data.get("host") or "").strip() or self.cfg["wled"]["host"]
        if path == "/api/config":
            return {"config": self.set_config(data)}
        if path == "/api/screen":
            if not ("items" in data or "on" in data) or not isinstance(data.get("items", []), list):
                raise Bad("'items' or 'on' expected")
            return self.screen.set(data)
        if path == "/api/effects/get":
            eid = data.get("id")
            return {"effect": self.library.load(eid), "id": eid, "builtin": eid[0] == "b"}
        if path in ("/api/effects/save", "/api/effects/delete"):
            out = {"ok": True}
            if path.endswith("save"):
                out["id"], out["effect"] = self.library.save(data.get("id"), data.get("effect"))
            else:
                self.library.delete(data.get("id"))
            self.engine.reload_custom()
            self.screen.edited()
            return out
        if path.startswith("/api/wled/"):
            if path.endswith("/check"):
                return wled.check(str(data.get("host") or "").strip())
            if host and not config.HOST.fullmatch(host):
                return {"ok": False, "error": "invalid host"}
            try:
                if path.endswith("/scan"):
                    return wled.scan(self.link)
                if path.endswith("/read"):
                    return wled.read(self.link, host)
                if path.endswith("/preview"):
                    return self.wled_preview(host, data)
                if path.endswith("/preview/stop"):
                    self.preview_until = 0.0
                    self.wake.set()
                    return {"ok": True}
                if path.endswith("/bootlook"):
                    self.change_wled(**wled.boot_look(self.link, host, data))
                    self.applied = self.applied_bri = None
                    return {"ok": True}
                if path.endswith("/apply"):
                    new = wled.apply(self.link, host, data)
                    self.change_wled(**new)
                    self.applied = self.applied_bri = None
                    self.log(0, "WLED configured, it restarts: now at %s" % new["host"])
                    return {"ok": True, "host": new["host"]}
            except wled.Problem as e:
                return {"ok": False, "error": str(e)}
        if path == "/api/test":
            return self.start_test(data)
        if path == "/api/test/stop":
            with self.lock:
                self.engine.test = None
            return {"ok": True}
        if path == "/api/power":
            on = data.get("on")
            on = self.manual_off if on in (None, "toggle") else on in (True, 1, "1", "true", "on")
            self.set_power(on)
            return {"ok": True, "on": on}
        if path == "/api/brightness":
            try:
                percent = min(100.0, max(1.0, float(data.get("value"))))
            except (TypeError, ValueError):
                raise Bad("'value' must be a number")
            self.change_wled(master_brightness=max(1, round(percent * 255 / 100)))
            return {"ok": True}
        return None


class Handler(BaseHTTPRequestHandler):
    daemon = None
    timeout = 15

    def log_message(self, *args):
        pass

    def reply(self, code, body, kind="application/json"):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def answer(self, work, *args):
        try:
            out = work(*args)
        except FileNotFoundError as e:
            return self.reply(404, {"error": str(e)})
        except ValueError as e:         # Bad, layers.Invalid, not JSON
            return self.reply(400, {"error": str(e)})
        except OSError as e:
            return self.reply(500, {"error": str(e)})
        return self.reply(404, {"error": "not found"}) if out is None else self.reply(200, out)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            return self.answer(self.daemon.get, path)
        web = os.path.join(ROOT, "web")
        target = os.path.realpath(os.path.join(web, "index.html" if path == "/" else path.lstrip("/")))
        if not target.startswith(os.path.realpath(web) + os.sep) or not os.path.isfile(target):
            return self.reply(404, {"error": "not found"})
        with open(target, "rb") as f:
            self.reply(200, f.read(), mimetypes.guess_type(target)[0] or "application/octet-stream")

    def do_POST(self):
        def work():
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= MAX_BODY:
                self.close_connection = True
                raise Bad("body too large")
            data = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(data, dict):
                raise Bad("object expected")
            return self.daemon.post(self.path.split("?", 1)[0], data)
        self.answer(work)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", default=os.path.expanduser("~/printer_data/oc_wled_data"))
    p.add_argument("--port", type=int, default=8790)
    p.add_argument("--bind", default="0.0.0.0")
    a = p.parse_args()
    try:
        os.nice(10)             # Klipper comes first
    except OSError:
        pass
    Handler.daemon = d = Daemon(a.data_dir)
    server = ThreadingHTTPServer((a.bind, a.port), Handler)
    server.daemon_threads = True
    for loop in (d.poll_loop, d.control_loop, d.render_loop):
        def run(loop=loop):
            while not d.stop.is_set():
                try:
                    loop()
                except Exception as e:      # one bad moment must not leave the strip frozen
                    d.log(0, "ERROR in %s: %s: %s" % (loop.__name__, type(e).__name__, e))
                    d.stop.wait(2)
        threading.Thread(target=run, daemon=True).start()
    Agent(d, VERSION, "https://github.com/pappicio/oc-tunneled-wled").start()
    d.screen.start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    d.log(0, "%s, web page on port %d" % (VERSION, a.port))
    server.serve_forever()
    d.stop.set()
    d.screen.wake.set()
    d.release()
    d.log(0, "stopped")


if __name__ == "__main__":
    main()
