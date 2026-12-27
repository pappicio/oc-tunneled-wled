"""The WLED controller: frames over UDP, everything else through its JSON API. Always by IP."""
import base64
import http.client
import ipaddress
import json
import os
import re
import selectors
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request

import fx
from config import HOST, is_color
from net import resolve

MAX_PER_PACKET = 489        # DNRGB: 4 bytes of header and 3 for each LED, in a 1472 byte packet
BOOT_PRESET = 250
ERRORS = (OSError, ValueError, http.client.HTTPException)


class Problem(Exception):
    """Something to tell to the user."""


def is_lan(ip):
    address = ipaddress.ip_address(ip)
    return address.is_private or address.is_link_local


class Names:
    """A name is asked once and its IP kept, until WLED stops answering (it may have a new address)."""

    def __init__(self):
        self.lock, self.known, self.failed = threading.Lock(), {}, {}

    def get(self, host):
        if not host:
            return None
        with self.lock:
            if host in self.known:
                return self.known[host]
            if time.monotonic() - self.failed.get(host, -9) < 5.0:
                return None
        ip = resolve(host)
        with self.lock:
            if ip:
                self.known[host] = ip
            else:
                self.failed[host] = time.monotonic()
        return ip

    def forget(self, host):
        with self.lock:
            self.known.pop(host, None)


class Link:
    def __init__(self):
        self.names, self.sock = Names(), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def call(self, host, path, body=None, timeout=4):
        """GET, or POST when there is a body. The answer, already read."""
        ip = self.names.get(host)
        if not ip:
            raise Problem("cannot find %s on the network" % host)
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request("http://%s%s" % (ip, path), data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as r:
                raw = r.read(2 * 1024 * 1024)
        except urllib.error.HTTPError as e:
            raise Problem("%s: HTTP %d" % (path, e.code))
        except ERRORS as e:
            self.names.forget(host)
            raise Problem(str(getattr(e, "reason", None) or e or type(e).__name__))
        if body is not None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise Problem("%s: answer not valid" % path)

    def get(self, host, path, timeout=4):
        got = self.call(host, path, timeout=timeout)
        if path != "/json/effects" and not isinstance(got, dict):
            raise Problem("%s: answer not valid" % path)
        return got

    def send(self, host, port, frame, offset):
        ip = self.names.get(host)
        if not ip:
            return False
        data = fx.to_bytes(frame)
        try:
            for start in range(0, len(data) // 3, MAX_PER_PACKET):
                # 255: the frame never expires, WLED shows it until the next one or until "live": false
                self.sock.sendto(struct.pack(">BBH", 4, 255, offset + start & 0xFFFF)
                                 + data[start * 3:(start + MAX_PER_PACKET) * 3], (ip, port))
            return True
        except OSError:
            return False


# ---------------------------------------------------------------- search

def my_networks():
    """The /24 networks of this machine, without those of containers and VPNs."""
    nets, me = [], []
    try:
        text = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, universal_newlines=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        text = ""
    for dev, ip in re.findall(r"^\d+:\s+(\S+)\s+inet (\d+(?:\.\d+){3})", text, re.M):
        if re.match(r"docker|br-|veth|virbr|wg|tun|tap|lo", dev) or not is_lan(ip):
            continue
        me.append(ip)
        net = ip.rsplit(".", 1)[0]
        if net not in nets:
            nets.append(net)
    return nets[:8], me


def scan(link):
    nets, me = my_networks()
    found = []
    for net in nets:
        sel, answering = selectors.DefaultSelector(), []
        for h in range(1, 255):
            ip = "%s.%d" % (net, h)
            if ip in me:
                continue
            s = socket.socket()
            s.setblocking(False)
            if s.connect_ex((ip, 80)) in (0, 115, 11):
                sel.register(s, selectors.EVENT_WRITE, ip)
            else:
                s.close()
        end = time.monotonic() + 1.5
        while sel.get_map() and time.monotonic() < end:
            for key, _ in sel.select(0.1):
                if key.fileobj.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0:
                    answering.append(key.data)
                sel.unregister(key.fileobj)
                key.fileobj.close()
        for key in list(sel.get_map().values()):
            key.fileobj.close()
        sel.close()
        for ip in sorted(answering, key=lambda x: int(x.rsplit(".", 1)[1]))[:64]:
            try:
                info = link.get(ip, "/json/info", timeout=2)
            except Problem:
                continue
            leds = info.get("leds")
            if info.get("ver") and (leds or info.get("brand") == "WLED"):
                one = {k: v if isinstance(v, str) else "" for k, v in ((k, info.get(k)) for k in ("name", "ver", "brand", "mac"))}
                found.append(dict(one, ip=ip, leds=leds.get("count", 0) if isinstance(leds, dict) else 0))
    return {"ok": True, "devices": found}


# ---------------------------------------------------------------- the WLED tab

def dig(o, *path):
    """o["a"]["b"][0]... or None"""
    for key in path:
        try:
            o = o[key]
        except (KeyError, IndexError, TypeError):
            return None
    return o


def part(o, *path):
    """The same, but only an object ({})."""
    o = dig(o, *path)
    return o if isinstance(o, dict) else None


def dotted(value):
    return ".".join(str(v) for v in value) if isinstance(value, list) and len(value) == 4 else "0.0.0.0"


def read(link, host):
    if not host:
        raise Problem("no WLED chosen")
    info, cfg = link.get(host, "/json/info"), link.get(host, "/json/cfg")
    try:
        effects = link.get(host, "/json/effects")
    except Problem:
        effects = []
    out = {"ok": True, "host": host, "mdns": str(dig(cfg, "id", "mdns") or ""),
           "effects": effects if isinstance(effects, list) else []}
    for key in ("name", "ver", "ip", "mac"):
        out[key] = str(info.get(key) or "")
    wifi = part(cfg, "nw", "ins", 0)
    if wifi is not None:
        ip, gw, sn = (dotted(wifi.get(k)) for k in ("ip", "gw", "sn"))
        dhcp = ip == "0.0.0.0"
        out.update(dhcp=dhcp, static_ip="" if dhcp else ip, gw="" if gw == "0.0.0.0" else gw,
                   sn="255.255.255.0" if sn == "0.0.0.0" else sn, ssid=str(wifi.get("ssid") or ""))
    else:
        out["net_error"] = "cfg.nw.ins is missing in this version of WLED"
    led = part(cfg, "hw", "led", "ins", 0)
    if led is not None:
        out.update(led_len=led.get("len", dig(cfg, "hw", "led", "total")), led_pin=dig(led, "pin", 0),
                   led_outputs=len(cfg["hw"]["led"]["ins"]))
    else:
        out["led_error"] = "cfg.hw.led.ins is missing in this version of WLED"
    preset = dig(cfg, "def", "ps") or 0
    return dict(out, boot_preset=preset, boot_is_ours=preset == BOOT_PRESET)


def whole(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def look(data):
    """(effect, colour, percent, the state for WLED) from the form."""
    effect, percent, color = whole(data.get("fx"), 0), whole(data.get("bri"), 50), data.get("color")
    if not is_color(color):
        raise Problem("colour not valid")
    if not 0 <= effect <= 255:
        raise Problem("effect not valid")
    percent = min(100, max(1, percent))
    rgb = [int(v) for v in fx.rgb(color)]
    # "live": false: WLED does not save presets while it receives our frames
    return effect, color.lower(), percent, {
        "live": False, "on": True, "bri": percent * 255 // 100, "transition": 0,
        "seg": [{"id": 0, "fx": effect, "col": [rgb, [0, 0, 0], [0, 0, 0]]}]}


def save_preset():
    return {"psave": BOOT_PRESET, "n": "OpenCreator boot", "ib": True, "sb": False}


def boot_look(link, host, data):
    """Only the light at power-on. Returns what the settings must remember."""
    if not host:
        raise Problem("no WLED chosen")
    effect, color, percent, state = look(data)
    link.call(host, "/json/state", dict(state, **save_preset()), 6)
    time.sleep(0.5)
    link.call(host, "/json/cfg", {"def": {"ps": BOOT_PRESET, "on": True, "bri": state["bri"]}}, 6)
    return {"boot_effect": effect, "boot_color": color, "boot_brightness": percent}


def ipv4(text, what):
    try:
        return str(ipaddress.IPv4Address(str(text or "").strip()))
    except ValueError:
        raise Problem("%s must be written like 192.168.1.50" % what)


def apply(link, host, data):
    """Network, name, LEDs, data pin and light at power-on, then one restart of WLED. Returns the new settings."""
    if not host:
        raise Problem("no WLED chosen")
    # everything is checked before WLED is touched
    name = str(data.get("mdns") or "").strip().lower()
    if name and not re.fullmatch(r"(?!-)[a-z0-9-]{1,32}(?<!-)", name):
        raise Problem("name not valid: only a-z, 0-9 and -, at most 32")
    dhcp = bool(data.get("dhcp"))
    ip, gw, sn = "0.0.0.0", "0.0.0.0", "255.255.255.0"
    if not dhcp:
        ip, gw, sn = ipv4(data.get("ip"), "the IP"), ipv4(data.get("gw"), "the gateway"), ipv4(data.get("sn"), "the subnet")
        if not is_lan(ip):
            raise Problem("the IP must be of a local network")
    leds, pin = whole(data.get("leds"), 0), whole(data.get("pin"), -1)
    if not 0 <= leds <= 2000:
        raise Problem("number of LEDs out of range (1-2000)")
    if pin > 48:
        raise Problem("pin not valid (0-48)")
    effect, color, percent, state = look(data)

    cfg = link.get(host, "/json/cfg")
    wifi, led = part(cfg, "nw", "ins", 0), part(cfg, "hw", "led", "ins", 0)
    if wifi is None:
        raise Problem("this version of WLED has no cfg.nw.ins: the network cannot be changed")
    if led is None and (leds > 0 or pin >= 0):
        raise Problem("this version of WLED has no cfg.hw.led.ins")

    link.call(host, "/json/state", state, 6)
    time.sleep(0.3)
    link.call(host, "/json/state", dict(save_preset(), live=False), 6)
    time.sleep(0.3)
    for key, value in (("ip", ip), ("gw", gw), ("sn", sn)):
        wifi[key] = [int(v) for v in value.split(".")]
    if name:
        cfg["id"] = dict(part(cfg, "id") or {}, mdns=name)
    if led is not None:
        outputs = cfg["hw"]["led"]
        if leds > 0:
            led["len"] = leds
            if "total" in outputs and len(outputs["ins"]) == 1:
                outputs["total"] = leds
        if pin >= 0:
            led["pin"] = [pin] + (led["pin"][1:] if isinstance(led.get("pin"), list) else [])
        # brightness is handled here: WLED's own limiter off, and its factor at 100 %
        outputs["maxpwr"] = 0
        for one in outputs["ins"]:
            if isinstance(one, dict):
                one["maxpwr"] = 0
    cfg["def"] = dict(part(cfg, "def") or {}, ps=BOOT_PRESET, on=True, bri=state["bri"])
    cfg["light"] = dict(part(cfg, "light") or {}, **{"scale-bri": 100})
    link.call(host, "/json/cfg", cfg, 6)
    time.sleep(0.5)
    try:
        link.call(host, "/json/state", {"rb": True}, 6)
    except Problem:
        pass            # it may close the connection while it restarts
    link.names.forget(host)
    new = ip if not dhcp else name + ".local" if name else host
    link.names.forget(new)
    return {"host": new, "boot_effect": effect, "boot_color": color, "boot_brightness": percent}


def check(host):
    if not HOST.fullmatch(host):
        return {"ok": False, "error": "invalid host"}
    link = Link()
    try:
        ip = link.names.get(host)
        if not ip:
            return {"ok": False, "error": "cannot resolve " + host}
        if not is_lan(ip):
            return {"ok": False, "error": "not a local network address"}
        try:
            info = link.get(ip, "/json/info")
        except Problem as e:
            return {"ok": False, "error": str(e), "ip": ip}
        return {"ok": True, "ip": ip, "name": info.get("name", ""), "version": info.get("ver", ""),
                "count": dig(info, "leds", "count") or 0}
    finally:
        link.sock.close()


# ---------------------------------------------------------------- the colours WLED is showing, during a test of its effects

class Peek:
    """WLED's websocket /ws ("Peek"): binary frames 'L', version, r g b... until left() is 0."""

    def __init__(self, link, host, left, show):
        self.link, self.host, self.left, self.show = link, host, left, show

    def run(self):
        try:
            worked = self._socket()
        except ERRORS:
            worked = False
        while not worked and self.left() > 0:           # WLED built with /json/live
            try:
                live = self.link.get(self.host, "/json/live", timeout=2)
                step = min(64, max(1, whole(live.get("n"), 1)))
                raw = b"".join(bytes.fromhex(str(c)[-6:].rjust(6, "0")) * step for c in live.get("leds") or [])
                if raw:
                    self.show(raw[:6000])
            except (Problem, ValueError):
                pass
            time.sleep(0.25)

    @staticmethod
    def _send(s, opcode, data=b""):
        mask = os.urandom(4)
        s.sendall(bytes([0x80 | opcode, 0x80 | len(data)]) + mask + bytes(b ^ mask[k & 3] for k, b in enumerate(data)))

    def _socket(self):
        ip = self.link.names.get(self.host)
        if not ip:
            return False
        got = False
        with socket.create_connection((ip, 80), timeout=1) as s:
            s.sendall(("GET /ws HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                       "Sec-WebSocket-Version: 13\r\n\r\n" % (ip, base64.b64encode(os.urandom(16)).decode())).encode())
            f = s.makefile("rb")
            if b" 101" not in f.readline(1024):
                return False
            while f.readline(1024) not in (b"\r\n", b""):
                pass
            self._send(s, 1, b'{"lv":true}')
            s.settimeout(3)
            while self.left() > 0:
                head = f.read(2)
                if len(head) < 2:
                    break
                size = head[1] & 0x7F
                if size > 125:
                    size = int.from_bytes(f.read(2 if size == 126 else 8), "big")
                if size > 65536:
                    break
                data, op = f.read(size), head[0] & 0x0F
                if len(data) < size or op == 8:
                    break
                if op == 9:
                    self._send(s, 10, data[:125])
                if op == 2 and data[:1] == b"L" and size > 2:
                    raw = data[4 if data[1] >= 2 else 2:][:6000]        # version 2 (matrix) has also width and height
                    self.show(raw[:len(raw) // 3 * 3])
                    got = True
            self._send(s, 1, b'{"lv":false}')
            self._send(s, 8)
        return got
