"""The page on the printer's touchscreen (a HappyPlugin of HappyScreen) asks here, through Moonraker.

This service signs up to Moonraker as the agent "oc_wled"; the page calls server.extensions.request. Nothing goes through
Klipper, so a print is never touched. One websocket, standard library only."""
import base64
import json
import os
import socket
import threading
import urllib.parse

NAME = "oc_wled"
MAX_MESSAGE = 1024 * 1024
AGAIN = 5.0             # seconds before another try


class Closed(OSError):
    pass


class Agent(threading.Thread):
    def __init__(self, daemon, version, home):
        super().__init__(daemon=True)
        self.service, self.version, self.home, self.connected = daemon, version, home, False
        self.url, self.buffer = "", bytearray()

    # ------------------------------------------------------------ what the page can ask

    def state(self, _=None):
        s = self.service.status_json()
        return {"on": not s["wled"]["manual_off"], "brightness": s["wled"]["brightness"], "state": s["state"],
                "strip": s["wled"]["ok"], "chosen": bool(s["wled"]["host"]), "enabled": s["enabled"], "testing": s["testing"],
                "playing": getattr(self.service.engine.test, "name", ""), "id": getattr(self.service.engine.test, "item", ""), "buttons": self.service.screen.label()}

    def post(self, path, data):
        self.service.post(path, data)
        return self.state()

    def answer(self, method, asked):
        asked = asked if isinstance(asked, dict) else {}
        if method == "buttons" or asked.get("opened"):
            self.service.screen.wake.set()          # the screen has started, or its page was opened: the ticks again
        if method == "state":
            return self.state()
        if method == "power":
            return self.post("/api/power", {"on": asked.get("on")})
        if method == "brightness":
            return self.post("/api/brightness", {"value": asked.get("value")})
        if method == "buttons":
            return dict(self.state(), items=self.service.screen.buttons())
        if method == "play":
            self.service.play(asked.get("id"), asked.get("keep"))
            return self.state()
        if method == "test_stop":
            return self.post("/api/test/stop", {})
        raise ValueError("unknown request")

    # ------------------------------------------------------------ the websocket

    @staticmethod
    def send(s, data, opcode=1):
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        size, mask = len(data), os.urandom(4)
        head = bytes([0x80 | opcode, 0x80 | size]) if size < 126 else bytes([0x80 | opcode, 0xFE]) + size.to_bytes(2, "big")
        s.sendall(head + mask + bytes(b ^ mask[k & 3] for k, b in enumerate(data)))

    def exactly(self, s, size):
        """The next bytes. A quiet line is asked if it is still there: after 20 seconds without an answer, it is not."""
        quiet = 0
        while len(self.buffer) < size:
            if self.service.stop.is_set() or self.service.moon.url != self.url:
                raise Closed("the address has changed")
            try:
                data = s.recv(65536)
            except socket.timeout:
                quiet += 1
                if quiet > 8:
                    raise Closed("no answer") from None
                if quiet % 4 == 0:
                    self.send(s, b"", 9)
                continue
            if not data:
                raise Closed("closed")
            quiet = 0
            self.buffer += data
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        return data

    def headers(self, s):
        while b"\r\n\r\n" not in self.buffer:
            if len(self.buffer) > 16384:
                raise Closed("no websocket")
            self.buffer = bytearray(self.exactly(s, len(self.buffer) + 1)) + self.buffer
        head, _, self.buffer = self.buffer.partition(b"\r\n\r\n")
        if b" 101" not in head.split(b"\r\n")[0]:
            raise Closed("no websocket")

    def messages(self, s):
        """The text messages, one by one."""
        text = b""
        while True:
            head = self.exactly(s, 2)
            size, op = head[1] & 0x7F, head[0] & 0x0F
            if size > 125:
                size = int.from_bytes(self.exactly(s, 2 if size == 126 else 8), "big")
            if size + len(text) > MAX_MESSAGE:
                raise Closed("message too long")
            data = self.exactly(s, size)
            if op == 8:
                raise Closed("closed")
            if op == 9:
                self.send(s, data[:125], 10)
            elif op in (0, 1):
                text = data if op == 1 else text + data
                if head[0] & 0x80:
                    yield text
                    text = b""

    def talk(self):
        parts = urllib.parse.urlsplit(self.url)
        with socket.create_connection((parts.hostname, parts.port or 80), timeout=5) as s:
            s.sendall(("GET /websocket HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                       "Sec-WebSocket-Version: 13\r\n\r\n" % (parts.netloc, base64.b64encode(os.urandom(16)).decode())).encode())
            s.settimeout(2.5)
            self.buffer = bytearray()
            self.headers(s)
            self.send(s, {"jsonrpc": "2.0", "id": 1, "method": "server.connection.identify", "params": {
                "client_name": NAME, "version": self.version, "type": "agent", "url": self.home}})
            for text in self.messages(s):
                if b'"id"' not in text:                     # the news Moonraker sends to everybody
                    continue
                message = json.loads(text)
                if message.get("id") == 1 and "method" not in message:
                    if "error" in message:                  # the one before is still there: later
                        raise Closed(str(message["error"].get("message")))
                    self.connected = True
                    self.service.screen.wake.set()  # another Moonraker: SoC or tunneled mode
                elif "method" in message and "id" in message:
                    self.send(s, self.reply(message))

    def reply(self, message):
        out = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            out["result"] = self.answer(message["method"], message.get("params"))
        except (ValueError, OSError) as e:
            out["error"] = {"code": 400, "message": str(e)}
        return out

    def run(self):
        told = None
        while not self.service.stop.is_set():
            self.url = self.service.moon.url
            if self.url.startswith("http://"):
                try:
                    self.talk()
                    told = None
                except (OSError, ValueError, KeyError, AttributeError, TypeError) as e:
                    if str(e) != told:
                        told = str(e)
                        self.service.log(2, "touchscreen page: %s" % e)
                self.connected = False
            self.service.stop.wait(AGAIN)
