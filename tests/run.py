#!/usr/bin/env python3
"""Runs the service against a fake WLED, Moonraker and Mode Monitor.   sudo python3 tests/run.py   (it needs port 80)"""
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
bad = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "   %s" % (detail,)))
    if not ok:
        bad.append(name)


def wait(test, seconds=8):
    end = time.time() + seconds
    while time.time() < end and not test():
        time.sleep(0.05)
    return test()


# ---- the fakes
strip = {"on": True, "bri": 128, "live": False, "frame": b"", "posts": [], "cfg": {
    "id": {"mdns": "wled"}, "nw": {"ins": [{"ssid": "home", "ip": [0, 0, 0, 0], "gw": [0, 0, 0, 0], "sn": [255, 255, 255, 0]}]},
    "hw": {"led": {"total": 40, "maxpwr": 850, "ins": [{"len": 40, "pin": [16], "type": 22, "maxpwr": 850}]}}, "def": {"ps": 0}}}
printer = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby", "filament_used": 0},
           "virtual_sdcard": {"progress": 0}, "toolhead": {"homed_axes": "xyz", "extruder": "extruder"},
           "motion_report": {"live_position": [128, 128, 5, 0], "live_velocity": 0}, "heater_bed": {"temperature": 25, "target": 0},
           "extruder": {"temperature": 25, "target": 0}, "led chamber_led": {"color_data": [[0, 0, 0, 0.7]]}}
board = {"value": '{"rev": 7, "items": ["s:paused", "b:fire", "u:gone", "s:bad", 5]}', "read": 0, "pages": []}
screen = {"agent": None, "ask": [], "answers": []}
state = {"mode": b"on", "up": True, "scripts": []}


class Fake(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def out(self, body, code=200):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Wled(Fake):
    def do_GET(self):
        info = {"name": "Strip", "ver": "0.15.0", "brand": "WLED", "mac": "aa", "ip": "127.0.0.2", "leds": {"count": 40}}
        if self.path == "/ws":
            self.send_response(101)
            self.end_headers()
            self.wfile.write(b"\x82\x7e" + (122).to_bytes(2, "big") + b"L\x01" + bytes([1, 2, 3]) * 40)
            self.wfile.flush()
            time.sleep(1)
            self.close_connection = True
            return None
        return self.out({"/json/info": info, "/json/cfg": strip["cfg"], "/json/effects": ["Solid", "Blink"],
                         "/json/state": {k: strip[k] for k in ("on", "bri")}}.get(self.path, {}))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        strip["posts"].append((self.path, body))
        if self.path == "/json/cfg":
            strip["cfg"].update(body)
        else:
            for k in ("on", "bri", "live"):
                if k in body:
                    strip[k] = body[k]
        self.out({"success": True})


class Moon(Fake):
    def frame(self):
        head = self.rfile.read(2)
        size = head[1] & 0x7F
        size = int.from_bytes(self.rfile.read(2), "big") if size == 126 else size
        mask = self.rfile.read(4)
        return json.loads(bytes(b ^ mask[k & 3] for k, b in enumerate(self.rfile.read(size))))

    def tell(self, message):
        raw = json.dumps(message).encode()
        self.wfile.write(b"\x81" + (bytes([len(raw)]) if len(raw) < 126 else b"\x7e" + len(raw).to_bytes(2, "big")) + raw)
        self.wfile.flush()

    def socket(self):
        """What Moonraker does with an agent: a request of the touchscreen goes to it, and its answer comes back."""
        self.send_response(101)
        self.end_headers()
        screen["agent"] = self.frame()["params"]
        self.tell({"jsonrpc": "2.0", "method": "notify_proc_stat_update", "params": [{"x": "y" * 300}]})
        self.tell({"jsonrpc": "2.0", "result": {"connection_id": 1}, "id": 1})
        self.close_connection = True
        while state["up"]:
            if screen["ask"]:
                self.tell(dict(screen["ask"].pop(0), jsonrpc="2.0", id=77))
                screen["answers"].append(self.frame())
            time.sleep(0.02)

    def do_GET(self):
        if self.path == "/websocket" and state["up"]:
            return self.socket()
        if not state["up"]:
            return self.out(b"no", 503)
        if self.path.endswith("/list"):
            return self.out({"result": {"objects": list(printer) + ["gcode_macro X"]}})
        return self.out({"result": {"status": printer}})

    def do_POST(self):
        text = urllib.request.unquote(self.rfile.read(int(self.headers["Content-Length"])).decode().replace("+", " "))
        state["scripts"].append(text)
        if "SET_LED" in text:
            printer["led chamber_led"]["color_data"][0][3] = float(text.rsplit("WHITE=", 1)[1])
        self.out({"result": "ok"})


class Monitor(Fake):
    def do_GET(self):
        self.out(state["mode"])


class Board(Fake):
    """The board of the API Server of the printer."""
    def do_GET(self):
        board["read"] += 1
        self.out({"key": "oc-wled-screen", "value": board["value"], "age_s": 1} if board["value"] else {}, 200 if board["value"] else 404)

    def do_POST(self):
        if self.path == "/api/cmd/oc-happyscreen":
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())
            board["pages"].append(asked)
            return self.out({"success": True, "stdout": "page %s\n" % list(asked)[0]})
        board["value"] = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.out({"success": True})


def serve(kind, address):
    s = http.server.ThreadingHTTPServer(address, kind)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s.server_port


def listen():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.2", 21324))
    while True:
        data = s.recv(2000)
        # like WLED: a frame lights the strip again
        strip.update(live=True, frame=data[4:], head=data[:4], at=time.time())


serve(Wled, ("127.0.0.2", 80))
moon, monitor, api = [serve(k, (ip, 0)) for k, ip in ((Moon, "127.0.0.1"), (Monitor, "127.0.0.1"), (Board, "127.0.0.3"))]
threading.Thread(target=listen, daemon=True).start()
data = tempfile.mkdtemp(prefix="oc-wled-test-")
with open(os.path.join(data, "config.json"), "w") as f:
    json.dump({"moonraker_url": "http://127.0.0.1:%d" % moon, "wled": {"host": "127.0.0.2"}, "log_level": "debug"}, f)
service = subprocess.Popen([sys.executable, "-B", os.path.join(ROOT, "app", "oc_wled.py"), "--data-dir", data, "--port", "18790"],
                           env=dict(os.environ, OC_PRINTER_API_PORT=str(api), OC_PRINTER_HOST="127.0.0.3", OC_MODE_MONITOR="http://127.0.0.1:%d" % monitor),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)


def call(path, body=None):
    raw = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:18790" + path, data=raw), timeout=20) as r:
            text = r.read()
            return r.status, json.loads(text) if path.startswith("/api") else text
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def touch(method, **params):
    count = len(screen["answers"])
    screen["ask"].append({"method": method, "params": params})
    return screen["answers"][-1] if wait(lambda: len(screen["answers"]) > count, 9) else None


def now():
    return call("/api/status")[1]


try:
    def up():
        try:
            return call("/api/status")[0] == 200
        except OSError:
            return False
    check("starts", wait(up))
    check("page", b"<title>" in call("/")[1])
    check("nothing outside the page folder", call("/api/../../app/fx.py")[0] == 404 and call("/%2e%2e/app/fx.py")[0] == 404
          and call("/../app/fx.py")[0] == 404)
    check("Klipper connected", wait(lambda: now()["klipper"] == 1))
    check("WLED found, 40 LEDs", wait(lambda: now()["wled"]["ok"]) and now()["n"] == 40, now()["wled"])
    check("frames arrive", wait(lambda: len(strip["frame"]) == 120) and strip["head"] == bytes([4, 255, 0, 0]))
    check("brightness set", wait(lambda: strip["bri"] == 255) and strip["on"])
    strip["posts"].clear()

    printer["print_stats"].update(state="printing", filament_used=50)
    printer["virtual_sdcard"]["progress"] = 0.5
    check("printing", wait(lambda: now()["state"] == "printing"))
    check("printer light off", wait(lambda: any("WHITE=0" in s for s in state["scripts"])))
    printer["motion_report"]["live_position"][0] = 250
    check("the glow follows the carriage", wait(lambda: strip["frame"][-4] > 200 > strip["frame"][2] and now()["printer"]["progress"] == 0.5))

    state["up"] = False
    time.sleep(1.5)
    check("a short drop changes nothing", now()["state"] == "printing" and now()["printer"]["connected"] is False)
    check("a long one waits for Klipper", wait(lambda: now()["state"] == "klipper_wait"))
    state["up"] = True
    printer["print_stats"].update(state="standby", filament_used=0)
    check("back", wait(lambda: now()["klipper"] == 1))
    check("printer light restored", wait(lambda: "WHITE=0.70000" in state["scripts"][-1]), state["scripts"][-2:])

    check("off", call("/api/power", {"on": "toggle"}) == (200, {"ok": True, "on": False}))
    wait(lambda: not strip["on"])
    time.sleep(0.7)
    check("really dark: off, and no frame after", not strip["on"] and strip["live"] is False)
    check("survives a restart", json.load(open(os.path.join(data, "state.json"))) == {"off": True})
    check("on", call("/api/power", {"on": True})[1]["on"] and wait(lambda: strip["on"] and strip["live"]))
    check("brightness", call("/api/brightness", {"value": "50"})[0] == 200 and wait(lambda: strip["bri"] == 128) and now()["wled"]["brightness"] == 50)

    check("touchscreen: signed up to Moonraker", wait(lambda: screen["agent"]) and (screen["agent"]["client_name"], screen["agent"]["type"]) == ("oc_wled", "agent"))
    got = touch("state")
    check("touchscreen: state", got and got["id"] == 77 and got["result"]["on"] is True and got["result"]["brightness"] == 50 and got["result"]["strip"], got)
    check("touchscreen: off and on", touch("power", on=False)["result"]["on"] is False and wait(lambda: not strip["on"])
          and touch("power", on=True)["result"]["on"] is True and wait(lambda: strip["on"]))
    check("touchscreen: brightness", touch("brightness", value=80)["result"]["brightness"] == 80 and wait(lambda: strip["bri"] == 204))
    check("ticks: read from the printer", wait(lambda: call("/api/screen")[1] == {
        "rev": 7, "on": True, "items": ["s:paused", "b:fire", "u:gone"], "note": "page install"}), (call("/api/screen"), board))
    reads = board["read"]
    touch("state")
    time.sleep(0.5)
    check("ticks: no reading without a reason", board["read"] == reads, board)
    board["value"] = '{"rev": 7, "items": ["s:paused", "b:fire", "u:gone"]}'.replace("7", "9")
    touch("state", opened=True)
    check("ticks: read again when the page opens", wait(lambda: touch("state")["result"]["buttons"].startswith("9.")))
    board["value"] = '{"rev": 11, "items": ["s:paused", "b:fire", "u:gone"]}'
    check("ticks: and for the web page", call("/api/screen")[1]["rev"] == 11)
    check("ticks: buttons, without the effect that is not here", [b["id"] for b in touch("buttons")["result"]["items"]] == ["s:paused", "b:fire"])
    check("ticks: a change goes to the printer", call("/api/screen", {"items": ["b:fire", "s:complete"]})[1]["rev"] == 12
          and wait(lambda: json.loads(board["value"]) == {"rev": 12, "on": True, "items": ["b:fire", "s:complete"]}), board)
    check("page: put there once", board["pages"] == [{"install": "oc-wled"}], board)
    got = call("/api/screen", {"on": False})[1]
    check("page: switched off, the ticks stay", got["on"] is False and got["items"] == ["b:fire", "s:complete"] and wait(
        lambda: board["pages"][-1] == {"remove": "oc-wled"} and json.loads(board["value"])["on"] is False), board)
    board["value"] = '{"rev": 20, "on": true, "items": ["b:fire", "s:complete"]}'
    call("/api/screen")
    check("page: switched on by the other plugin", wait(lambda: board["pages"][-1] == {"install": "oc-wled"}) and len(board["pages"]) == 3, board)
    check("page: wrong values", [call("/api/screen", {"on": x})[0] for x in ("x", 1, None)] == [400] * 3)
    check("ticks: wrong ones", [call("/api/screen", x)[0] for x in ({}, {"items": "x"}, {"items": ["s:no"]}, {"items": ["b:../x"]}, {"items": ["b:fire", "b:fire"]})] == [400] * 5)
    got = touch("play", id="s:complete")["result"]
    check("play an action", got["testing"] and got["id"] == "s:complete" and wait(lambda: now()["state"] == "complete"), got)
    call("/api/power", {"on": False})
    got = touch("play", id="b:fire", keep=True)["result"]
    check("play an effect, kept: the strip comes on", got["on"] and got["id"] == "b:fire" and got["playing"], got)
    printer["print_stats"].update(state="printing", filament_used=50)
    check("a print ends it", wait(lambda: now()["testing"] is False and now()["state"] == "printing"))
    printer["print_stats"].update(state="standby", filament_used=0)
    check("touchscreen: wrong requests", all("error" in touch(m, **a) for m, a in (
        ("brightness", {}), ("play", {"id": "b:aurora"}), ("play", {}), ("config", {}))))
    touch("test_stop")

    check("tests", all(call("/api/test", {"state": s, "seconds": 5})[0] == 200 and wait(lambda s=s: now()["state"] == s.replace("_bed", ""))
                       for s in ("heating_bed", "error", "cooldown", "klipper_ok")))
    call("/api/config", dict(call("/api/config")[1]["config"], states={"printing": {"segments_enabled": True, "segments": {
        "x1": {"enabled": True, "start": 0, "count": 15}, "y": {"enabled": True, "start": 15, "count": 10}, "x2": {"enabled": True, "start": 25, "count": 15}}}}))
    call("/api/test", {"state": "printing", "motion": "static", "x": "end", "y": "start"})
    leds = {}
    check("static test", wait(lambda: leds.update(now()["test_static"]["leds"]) or len(leds) == 3)
          and (leds["x1"]["led"], leds["y"]["led"], leds["x2"]["global"]) == (14, 0, 25), leds)
    check("test stopped", call("/api/test/stop", {})[0] == 200 and now()["testing"] is False)
    check("wrong requests", [call(p, b)[0] for p, b in (
        ("/api/test", {"state": "x"}), ("/api/test", {"state": "idle", "motion": "z"}), ("/api/test", b"{"), ("/api/test", b"[]"),
        ("/api/brightness", {}), ("/api/nothing", {}), ("/api/effects/get", {"id": "b:../x"}), ("/api/effects/get", {}),
        ("/api/effects/get", {"id": "u:none"}), ("/api/effects/delete", {"id": "b:fire"}), ("/api/effects/save", {"effect": 5}),
        ("/api/test", {"state": "idle", "custom": {"name": "a", "layers": [{"type": "zz"}]}}))]
        == [400, 400, 400, 400, 400, 404, 400, 400, 404, 400, 400, 400])

    got = call("/api/effects")[1]
    check("built-in effects", len(got["effects"]) == len(os.listdir(os.path.join(ROOT, "effects", "builtin"))) and len(got["states"]) == 11)
    code, made = call("/api/effects/save", {"effect": {"name": "My Fx!", "layers": [{"type": "solid", "color": "#0000ff"}]}})
    check("effect saved and used", code == 200 and made["id"] == "u:my-fx" and call("/api/config", {
        "moonraker_url": "http://127.0.0.1:%d" % moon, "wled": {"host": "127.0.0.2"}, "log_level": "debug",
        "states": {"idle": {"custom": "u:my-fx", "brightness": 100}, "printing": {"effect": "solid"}}})[0] == 200
        and wait(lambda: strip["frame"][:3] == b"\0\0\xff"), made)
    check("effect deleted", call("/api/effects/delete", {"id": "u:my-fx"})[0] == 200 and wait(lambda: strip["frame"][:3] != b"\0\0\xff"))

    check("check", call("/api/wled/check", {"host": "127.0.0.2"})[1]["count"] == 40 and call("/api/wled/check", {"host": "8.8.8.8"})[1]["ok"] is False
          and call("/api/wled/check", {"host": "a b"})[1]["error"] == "invalid host")
    got = call("/api/wled/read", {})[1]
    check("read", got["dhcp"] is True and got["led_len"] == 40 and got["led_pin"] == 16 and got["effects"] == ["Solid", "Blink"] and got["ssid"] == "home", got)
    check("preview", call("/api/wled/preview", {"fx": 1, "color": "#102030", "bri": 40, "seconds": 3})[1] == {"ok": True, "seconds": 3}
          and wait(lambda: now()["frame"].startswith("010203") and now()["wl_preview"] > 0, 2))
    check("preview stopped, the frames come back", call("/api/wled/preview/stop", {})[1]["ok"] and wait(lambda: now()["wl_preview"] == 0)
          and wait(lambda: strip["live"] and time.time() - strip["at"] < 0.5))
    strip["posts"].clear()
    form = {"fx": 2, "color": "#ff0000", "bri": 50, "mdns": "Strip-1", "ip": "127.0.0.2", "gw": "192.168.1.1", "sn": "255.255.255.0", "leds": 60, "pin": 4}
    check("wrong forms do not touch WLED", all(call("/api/wled/apply", dict(form, **x))[1]["ok"] is False for x in (
        {"mdns": "a_b"}, {"ip": "1.2.3"}, {"ip": "8.8.8.8"}, {"leds": 5000}, {"pin": 99}, {"color": "red"}, {"fx": 999})) and
        not any("cfg" in p for p, _ in strip["posts"]))
    check("boot light", call("/api/wled/bootlook", form)[1] == {"ok": True} and strip["cfg"]["def"]["ps"] == 250)
    check("apply", call("/api/wled/apply", form)[1] == {"ok": True, "host": "127.0.0.2"})
    cfg, led = strip["cfg"], strip["cfg"]["hw"]["led"]
    check("only our fields changed", cfg["nw"]["ins"][0] == {"ssid": "home", "ip": [127, 0, 0, 2], "gw": [192, 168, 1, 1], "sn": [255, 255, 255, 0]}
          and led == {"total": 60, "maxpwr": 0, "ins": [{"len": 60, "pin": [4], "type": 22, "maxpwr": 0}]} and cfg["id"] == {"mdns": "strip-1"}
          and strip["posts"][-1] == ("/json/state", {"rb": True}) or any(p[1] == {"rb": True} for p in strip["posts"]), cfg)

    state["mode"] = b"off"
    call("/api/config", {"wled": {"host": "127.0.0.2"}, "log_level": "debug"})
    check("SoC mode: the Moonraker of the printer", wait(lambda: now()["moon_mode"] == "soc" and "127.0.0.1" not in now()["moonraker"]["url"], 9), now()["moonraker"])
    service.terminate()
    log = service.communicate(timeout=10)[0]
    check("stops", service.returncode == 0 and log.rstrip().endswith("stopped"))
    check("no errors in the log", "Traceback" not in log and "ERROR" not in log, log[-1500:])
finally:
    service.kill()
print("ALL OK" if not bad else "FAILED: " + ", ".join(bad))
sys.exit(bool(bad))
