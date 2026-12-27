"""Layer effects ("oc-wled-effect/1"), built-in and made by the users.

An effect is only data: up to 8 layers, painted from the bottom to the top. Nothing in it is run, and every field is
checked and limited, so a file downloaded from anywhere cannot do harm. The format is the one of oc-wled."""
import json
import math
import os
import re

import wledfx
from config import is_color, is_number
from fx import BLACK, TAU, clamp01, gradient, hsv1, mix, rgb, scale, sigma_of
from noise import M32, noise, rnd, tri

FORMAT = "oc-wled-effect/1"
MAX_LAYERS, MAX_BYTES, MAX_USER = 8, 16 * 1024, 64
STATES = ("idle", "heating", "ready", "printing", "paused", "complete", "cancelled", "cooldown", "error",
          "klipper_wait", "klipper_ok")
TARGETS = ("all", "x1", "y", "x2", "x1+x2")
TYPES = ("solid", "gradient", "rainbow", "breathe", "flash", "chase", "sparkle", "fill", "carriage", "fire", "meteor",
         "scanner", "twinkle", "candle", "heartbeat", "lightning", "waves", "plasma", "police", "theater", "wled")
SPEED = {"rainbow": 0.15, "chase": 0.5, "sparkle": 1, "fire": 1, "meteor": 0.4, "scanner": 0.4, "twinkle": 0.5,
         "candle": 1, "waves": 0.3, "plasma": 0.2, "theater": 1}
WIDTH = {"carriage": 10, "meteor": 12, "scanner": 8}
PERIOD = {"breathe": 2, "heartbeat": 1.2}
ID = re.compile(r"([bu]):([a-z0-9_-]{1,40})")


class Invalid(ValueError):
    pass


# ---------------------------------------------------------------- checks

def _number(o, key, default, low, high):
    v = o.get(key)
    if v is None:
        return float(default)
    if not is_number(v):
        raise Invalid("'%s' must be a number" % key)
    return float(min(max(v, low), high))


def _choice(o, key, allowed, default):
    v = o.get(key)
    if v is None:
        return default
    if not isinstance(v, str) or v not in allowed:
        raise Invalid("'%s' must be one of: %s" % (key, ", ".join(allowed)))
    return v


def _flag(o, key):
    v = o.get(key)
    if v is None:
        return False
    if not isinstance(v, bool):
        raise Invalid("'%s' must be true or false" % key)
    return v


def _text(o, key, longest, required=False):
    v = o.get(key)
    if v is not None and not isinstance(v, str):
        raise Invalid("'%s' must be text" % key)
    v = (v or "").strip()
    if any(ord(c) < 0x20 for c in v):
        raise Invalid("'%s' contains control characters" % key)
    if len(v.encode("utf-8")) > longest:
        raise Invalid("'%s' is too long (max %d)" % (key, longest))
    if required and not v:
        raise Invalid("'%s' is required" % key)
    return v


def _layer(raw):
    if not isinstance(raw, dict):
        raise Invalid("object expected")
    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in TYPES:
        raise Invalid("missing or unknown 'type' (%s)" % ", ".join(TYPES))
    o = {"type": kind, "target": _choice(raw, "target", TARGETS, "all")}
    o["drive"] = _choice(raw, "drive", ("time", "progress"), "progress" if kind == "fill" else "time")
    o["link"] = _choice(raw, "link", ("same", "mirror"), "same")
    o["blend"] = _choice(raw, "blend", ("replace", "add", "multiply"), "replace")
    o["axis"] = _choice(raw, "axis", ("x", "y"), "y" if o["target"] == "y" else "x")
    for key, default, low, high in (
            ("opacity", 100, 0, 100), ("brightness", 100, 0, 100), ("speed", SPEED.get(kind, 0), 0, 10),
            ("width", WIDTH.get(kind, 6), 1, 200), ("scale", 1, 0.1, 20), ("period_s", PERIOD.get(kind, 0), 0, 60),
            ("hz", 2.5, 0.1, 20), ("duty", 50, 1, 99), ("density", 15, 1, 100), ("floor", 15, 0, 100)):
        o[key] = _number(raw, key, default, low, high)
    if 0.0 < o["period_s"] < 0.2:
        o["period_s"] = 0.2
    o["count"] = int(_number(raw, "count", 1, 1, 16) + 0.5)
    o["reverse"], o["bounce"] = _flag(raw, "reverse"), _flag(raw, "bounce")
    o["sx"], o["ix"] = _number(raw, "sx", 128, 0, 255), _number(raw, "ix", 128, 0, 255)
    if kind == "wled":
        if not isinstance(raw.get("fx"), str) or raw["fx"] not in wledfx.EFFECTS:
            raise Invalid("unknown WLED effect 'fx'")
        o["fx"] = raw["fx"]
    color = raw.get("color")
    if color is not None and not is_color(color):
        raise Invalid("'color' must be a colour like #ff8800")
    o["color"] = (color or "#ffffff").lower()
    colors = raw.get("colors")
    if colors is None:
        colors = ["#ff0000", "#0000ff"]
    if not isinstance(colors, list) or not 1 <= len(colors) <= 6:
        raise Invalid("'colors' must be a list of 1 to 6 colours")
    if not all(is_color(c) for c in colors):
        raise Invalid("'colors' must contain colours like #ff8800")
    o["colors"] = [c.lower() for c in colors]
    return o


def validate(raw):
    """The effect, complete and checked. Invalid says what is wrong."""
    if not isinstance(raw, dict):
        raise Invalid("object expected")
    if raw.get("format") not in (None, FORMAT):
        raise Invalid('unsupported format (expected "%s")' % FORMAT)
    position = raw.get("position")
    out = {"format": FORMAT, "name": _text(raw, "name", 60, True), "author": _text(raw, "author", 40),
           "position": position if position in ("builtin", "wled") else "custom",
           "description": _text(raw, "description", 200), "duration_s": _number(raw, "duration_s", 6, 0.5, 600)}
    items = raw.get("layers")
    if not isinstance(items, list) or not items:
        raise Invalid("'layers' must be a list with at least 1 layer")
    if len(items) > MAX_LAYERS:
        raise Invalid("too many layers (max %d)" % MAX_LAYERS)
    out["layers"] = []
    for k, item in enumerate(items, 1):
        try:
            out["layers"].append(_layer(item))
        except Invalid as e:
            raise Invalid("layer %d: %s" % (k, e))
    ls = out["layers"]
    out["uses"] = [name for name, used in (("progress", any(x["drive"] == "progress" for x in ls)),
                                           ("carriage", any(x["type"] == "carriage" for x in ls)),
                                           ("segments", any(x["target"] != "all" for x in ls))) if used]
    return out


# ---------------------------------------------------------------- files

class Library:
    """ "b:<name>": shipped with the plugin, read only.  "u:<name>": made by the user. """

    def __init__(self, builtin, user):
        self.folders = {"b": builtin, "u": user}

    def path(self, eid):
        found = ID.fullmatch(eid) if isinstance(eid, str) else None
        if not found:
            raise Invalid("invalid effect id")
        return os.path.join(self.folders[found.group(1)], found.group(2) + ".json")

    def load(self, eid):
        try:
            with open(self.path(eid), "rb") as f:
                data = f.read(MAX_BYTES + 1)
        except OSError:
            raise FileNotFoundError("effect not found")
        if len(data) > MAX_BYTES:
            raise FileNotFoundError("effect not found")
        try:
            return validate(json.loads(data.decode("utf-8")))
        except Invalid:
            raise
        except ValueError as e:
            raise Invalid(str(e))

    def names(self, kind):
        try:
            files = sorted(os.listdir(self.folders[kind]))
        except OSError:
            return []
        return [n[:-5] for n in files if n.endswith(".json") and ID.fullmatch("%s:%s" % (kind, n[:-5]))]

    def listing(self, log):
        out = []
        for kind in "bu":
            for name in self.names(kind):
                eid = "%s:%s" % (kind, name)
                try:
                    e = self.load(eid)
                except (Invalid, FileNotFoundError) as exc:
                    log("effect %s ignored: %s" % (eid, exc))
                    continue
                where = ("wled" if e["position"] == "wled" else "builtin") if kind == "b" else "custom"
                out.append({"id": eid, "name": e["name"], "author": e["author"], "position": where,
                            "description": e["description"], "builtin": kind == "b", "uses": e["uses"],
                            "layers": len(e["layers"])})
        return out

    def save(self, eid, raw):
        from config import write_atomic
        effect = validate(raw)
        effect["position"] = "custom"
        if isinstance(eid, str) and eid:
            path = self.path(eid)
            if eid[0] == "b":
                raise Invalid("built-in effects are read only: save a copy instead")
        else:
            slug = re.sub(r"[^a-z0-9]+", "-", effect["name"].lower())[:36].strip("-") or "effect"
            for k in range(1, 100):
                eid = "u:" + slug + ("-%d" % k if k > 1 else "")
                path = self.path(eid)
                if not os.path.exists(path):
                    break
            else:
                raise Invalid("too many effects with this name")
        if not os.path.exists(path) and len(self.names("u")) >= MAX_USER:
            raise Invalid("too many user effects (delete some first)")
        text = json.dumps(effect, indent=2) + "\n"
        if len(text) > MAX_BYTES:
            raise Invalid("effect too large")
        write_atomic(path, text)
        return eid, effect

    def delete(self, eid):
        path = self.path(eid)
        if eid[0] == "b":
            raise Invalid("built-in effects cannot be deleted")
        try:
            os.unlink(path)
        except OSError:
            raise FileNotFoundError("effect not found")


# ---------------------------------------------------------------- drawing

class Painter:
    """Draws an effect. What moves (carriage) or remembers (fire) lives here, one per layer and side."""

    def __init__(self):
        self.pos, self.heat, self.heat_time = {}, {}, {}
        self.rng = 0x2545F491

    def _rand8(self):
        r = self.rng
        r ^= (r << 13) & M32
        r ^= r >> 17
        r ^= (r << 5) & M32
        self.rng = r
        return r & 255

    def draw(self, effect, n, now, dt, progress, printing, carriage_u, segment):
        """progress: 0..1 or None. carriage_u(axis): 0..1. segment(name): (start, count) or None"""
        frame = [BLACK] * n
        split = printing["segments_enabled"]
        rx, ry = printing["reverse_x"], printing["reverse_y"]
        for li, layer in enumerate(effect["layers"]):
            target, base, same = layer["target"], layer["reverse"], layer["link"] == "same"
            areas = []
            if target == "all" or not split:
                areas.append((0, n, base, 0))
            else:
                # X2 is wired the other way round: "same" keeps X1 and X2 together on the carriage, "mirror" opposite
                for name, wanted, flip, side in (("x1", target in ("x1", "x1+x2"), base ^ rx, 0),
                                                 ("y", target == "y", base ^ ry, 0),
                                                 ("x2", target in ("x2", "x1+x2"), base ^ rx ^ same, 1)):
                    where = segment(name) if wanted else None
                    if where:
                        areas.append((where[0], where[1], flip, side))
            opacity, blend = layer["opacity"] / 100.0, layer["blend"]
            for start, count, flip, side in areas:
                # pixels: a list of (index, colour, alpha), only those that show
                turned, pixels = self.layer(layer, li, side, count, flip, now, dt, progress, effect["duration_s"], carriage_u)
                turn = flip and not turned
                for i, color, alpha in pixels:
                    a = clamp01(alpha) * opacity
                    if a <= 0.0:
                        continue
                    j = start + (count - 1 - i if turn else i)
                    under = frame[j]
                    if blend == "replace":
                        frame[j] = mix(under, color, a)
                    elif blend == "add":
                        frame[j] = (under[0] + color[0] * a, under[1] + color[1] * a, under[2] + color[2] * a)
                    else:
                        frame[j] = mix(under, (under[0] * color[0] / 255.0, under[1] * color[1] / 255.0,
                                               under[2] * color[2] / 255.0), a)
        return frame

    @staticmethod
    def phase(layer, now, progress, duration):
        """0..1: the progress of the state, or a loop on the time."""
        if layer["drive"] == "progress":
            if progress is not None:
                return clamp01(progress)
            return math.fmod(now / max(0.1, layer["period_s"] or duration), 1.0)
        return math.fmod(now * layer["speed"], 1.0)

    def layer(self, L, li, side, cnt, flip, now, dt, progress, duration, carriage_u):
        """(already turned, pixels)"""
        kind, bri, width, speed = L["type"], L["brightness"] / 100.0, L["width"], L["speed"]
        color, stops = scale(rgb(L["color"]), bri), [rgb(c) for c in L["colors"]]
        floor = L["floor"] / 100.0

        def pal(t):
            return scale(gradient(stops, t), bri)

        if kind == "wled":
            return False, wledfx.render(L["fx"], L["sx"] / 255.0, L["ix"] / 255.0, now, cnt, bri, stops)
        if kind == "solid":
            return False, [(i, color, 1.0) for i in range(cnt)]
        if kind == "gradient":
            size, scroll, plain = L["scale"], now * speed, L["scale"] <= 1.0 and speed == 0.0
            return False, [(i, pal(clamp01(t) if plain else tri(t)), 1.0)
                           for i, t in ((i, (i + 0.5) / cnt * size + scroll) for i in range(cnt))]
        if kind == "rainbow":
            size, scroll = L["scale"], now * speed
            return False, [(i, scale(hsv1(math.fmod(i / cnt * size + scroll, 1.0)), 255 * bri), 1.0) for i in range(cnt)]
        if kind == "breathe":
            if L["drive"] == "progress":
                level = self.phase(L, now, progress, duration)
            else:
                period = L["period_s"] if L["period_s"] > 0.2 else 2.0
                level = floor + (1.0 - floor) * (0.5 - 0.5 * math.cos(TAU * now / period))
            c = scale(color, level)
            return False, [(i, c, 1.0) for i in range(cnt)]
        if kind == "flash":
            on = math.fmod(now * L["hz"], 1.0) < L["duty"] / 100.0
            return False, [(i, color, 1.0) for i in range(cnt)] if on else []
        if kind == "chase":
            raw, sigma, heads = self.phase(L, now, progress, duration), sigma_of(width), L["count"]
            spots = []
            for h in range(heads):
                ph = math.fmod(raw + h / heads, 1.0)
                spots.append(tri(ph) * max(0, cnt - 1) if L["bounce"] else ph * cnt)
            out = []
            for i in range(cnt):
                near = 1e9
                for pos in spots:
                    d = abs(i - pos)
                    if not L["bounce"] and d > cnt / 2.0:
                        d = cnt - d
                    if d < near:
                        near = d
                if near < 6.0 * sigma:
                    out.append((i, pal(clamp01(near / width)), math.exp(-0.5 * (near / sigma) * (near / sigma))))
            return False, out
        if kind == "sparkle":
            t = now * max(0.5, speed * 8.0)
            slot, dens = math.floor(t), L["density"] / 100.0
            level = math.sin(math.pi * (t - slot))
            return False, [(i, pal(rnd(i, slot, 0x1b873593)), level) for i in range(cnt) if rnd(i, slot, 0x5bd1e995) < dens]
        if kind == "fill":
            lit = self.phase(L, now, progress, duration) * cnt
            return False, [(i, pal((i + 0.5) / cnt), lit - i) for i in range(min(cnt, int(lit) + 1))]
        if kind == "fire":
            return False, self.fire(L, (li, side), cnt, dt, pal)
        if kind == "meteor":
            ph = self.phase(L, now, progress, duration)
            pos = tri(ph) * max(0, cnt - 1) if L["bounce"] else ph * cnt
            way = 1 if not L["bounce"] or math.fmod(ph, 1.0) < 0.5 else -1
            out = []
            for i in range(cnt):
                d = (pos - i) * way
                if not L["bounce"] and d < 0:
                    d += cnt
                if 0 <= d <= width:
                    k = (1.0 - d / width) ** 1.6 * (1.0 if d < 1.0 else 0.55 + 0.45 * noise(i, now * 9.0, 0x3c6ef372))
                    out.append((i, pal(d / width), k))
            return False, out
        if kind == "scanner":
            ph = self.phase(L, now, progress, duration)
            pos, way = tri(ph) * max(0, cnt - 1), 1 if math.fmod(ph, 1.0) < 0.5 else -1
            best = {}
            for eye in range(2 if L["count"] >= 2 else 1):
                p, dd = ((cnt - 1) - pos, -way) if eye else (pos, way)
                for i in range(cnt):
                    d = (p - i) * dd
                    if d < -0.5 or d > width:
                        continue
                    k = 1.0 if d < 0.5 else math.exp(-3.0 * d / width)
                    if k > best.get(i, (None, 0.0))[1]:
                        best[i] = (pal(clamp01(d / width)), k)
            return False, [(i, c, k) for i, (c, k) in best.items()]
        if kind == "twinkle":
            dens, sp, out = L["density"] / 100.0, speed if speed > 0 else 0.5, []
            for i in range(cnt):
                t = now * (sp * (0.6 + 0.8 * rnd(i, 7, 0x85ebca6b))) + rnd(i, 3, 0xc2b2ae35) * 7.0
                c = math.floor(t)
                if rnd(i, c, 0x27d4eb2f) < dens:
                    level = math.sin(math.pi * (t - c))
                    out.append((i, pal(rnd(i, c, 0x165667b1)), level * level))
            return False, out
        if kind == "candle":
            sp = speed if speed > 0 else 1.0
            g = 0.65 * noise(0, now * 3.0 * sp, 0x9e3779b1) + 0.35 * noise(1, now * 11.0 * sp, 0x7f4a7c15)
            return False, [(i, scale(color, floor + (1.0 - floor) * (
                g * (0.85 + 0.15 * noise(i + 9, now * 5.0 * sp, 0x94d049bb)))), 1.0) for i in range(cnt)]
        if kind == "heartbeat":
            t = math.fmod(now / (L["period_s"] if L["period_s"] > 0.2 else 1.2), 1.0)
            beat = max(math.exp(-((t - 0.06) / 0.045) ** 2), 0.75 * math.exp(-((t - 0.26) / 0.06) ** 2))
            c = scale(color, floor + (1.0 - floor) * beat)
            return False, [(i, c, 1.0) for i in range(cnt)]
        if kind == "lightning":
            t = now * 6.0
            slot = math.floor(t)
            fr = t - slot
            if rnd(0, slot, 0xa511e9b3) >= L["density"] / 100.0 * 0.35:
                return False, []
            a, length = int(rnd(1, slot, 0x63d83595) * cnt), int(cnt * (0.25 + 0.75 * rnd(2, slot, 0x2c1b3c6d)))
            k = (0.5 + 0.5 * rnd(3, slot, 0x297a2d39)) * math.exp(-fr * 5.0) * (1.0 if fr < 0.45 or fr > 0.6 else 0.2)
            return False, [((a + i) % cnt, color, k) for i in range(length)]
        if kind == "waves":
            out = []
            for i in range(cnt):
                w = 0.5 + 0.5 * math.sin(TAU * (i / cnt * L["scale"] - now * speed))
                out.append((i, pal((i + 0.5) / cnt), w * w))
            return False, out
        if kind == "plasma":
            sp, out = speed * TAU, []
            for i in range(cnt):
                u = i / cnt * L["scale"] * TAU
                v = math.sin(u + now * sp) + math.sin(u * 1.7 - now * sp * 0.6) + math.sin(u * 0.6 + now * sp * 1.3 + 1.0)
                out.append((i, pal((v + 3.0) / 6.0), 1.0))
            return False, out
        if kind == "police":
            t, half = math.fmod(now * L["hz"] * 0.5, 1.0), cnt // 2
            out = []
            if t < 0.08 or 0.16 <= t < 0.24:
                out += [(i, scale(stops[0], bri), 1.0) for i in range(half)]
            if 0.5 <= t < 0.58 or 0.66 <= t < 0.74:
                out += [(i, scale(stops[1 if len(stops) > 1 else 0], bri), 1.0) for i in range(half, cnt)]
            return False, out
        if kind == "theater":
            gap = L["count"] if L["count"] >= 2 else 3
            off = int(math.fmod(math.floor(now * speed * 8.0), gap))
            return False, [(i, pal((i + 0.5) / cnt), 1.0) for i in range(cnt) if (i + off) % gap == 0]
        # carriage
        u = carriage_u(L["axis"], now)
        if flip:
            u = 1.0 - u
        target, key = u * max(0, cnt - 1), (li, side)
        pos = smooth(self.pos.get(key), target, dt)
        self.pos[key] = pos
        sigma = sigma_of(width)
        return True, [(i, color, math.exp(-0.5 * ((i - pos) / sigma) ** 2))
                      for i in range(max(0, int(pos - 6 * sigma)), min(cnt, int(pos + 6 * sigma) + 2))]

    def fire(self, L, key, cnt, dt, pal):
        """Sparks at the start; the heat goes up and cools."""
        h = self.heat.get(key)
        if h is None or len(h) < cnt:
            h = self.heat[key] = (h or []) + [0] * (cnt - len(h or []))
        spark, cool = int(L["density"] * 2.55), 30 + int(L["floor"] * 1.5)
        todo = self.heat_time.get(key, 0.0) + (dt if 0 < dt < 0.5 else 0.02) * 50.0 * (L["speed"] or 1.0)
        steps = math.floor(todo)
        self.heat_time[key] = todo - steps
        less, rand8 = cool * 10 // max(1, cnt) + 2, self._rand8
        for _ in range(min(6, steps)):
            for k in range(cnt):
                v = h[k] - rand8() % less
                h[k] = v if v > 0 else 0
            for k in range(cnt - 1, 1, -1):
                h[k] = (h[k - 1] + h[k - 2] + h[k - 2]) // 3
            if rand8() < spark:
                y = rand8() % min(7, max(1, cnt))
                h[y] = min(255, h[y] + 160 + rand8() % 96)
        return [(i, pal(h[i] / 255.0), 1.0) for i in range(cnt) if h[i] / 255.0 >= 0.02]


def smooth(old, target, dt):
    if old is None or dt <= 0 or dt > 1.0:
        return target
    return old + (target - old) * (1.0 - math.exp(-dt * 10.0))
