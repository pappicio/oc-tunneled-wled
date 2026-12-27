"""Effects in the style of the classic WLED 1D ones (layer type "wled"), written from scratch for OpenCreator WLED.

They work on any length: positions are fractions of the segment. sp = speed 0..1, ix = intensity 0..1, the colours of
the layer are the palette. Each gives a list of (index, colour, alpha)."""
import math

from fx import TAU, clamp01, gradient, hsv1, mix, scale
from noise import noise, rnd, tri

EFFECTS = ("wipe", "wipe_random", "sweep", "fade", "scan", "dual_scan", "blink", "running", "colorloop", "rainbow_cycle",
           "colorwaves", "pride", "palette_flow", "sparkle", "sparkle_dark", "glitter", "twinklefox", "dissolve",
           "fireworks", "popcorn", "ripple", "comet", "sinelon", "juggle", "bpm", "bouncing_balls", "fire_flicker",
           "lake", "pacifica", "strobe", "multi_strobe", "strobe_rainbow")


def frac(v):
    return v - math.floor(v)


def wrap(stops, t):
    """Palette that goes round: the last colour blends back into the first."""
    if len(stops) == 1:
        return stops[0]
    pos = frac(t) * len(stops)
    a = int(pos) % len(stops)
    return mix(stops[a], stops[(a + 1) % len(stops)], pos - math.floor(pos))


def sin01(t):
    return 0.5 + 0.5 * math.sin(TAU * t)


class Dots:
    """Soft dots; where they meet, the brightest stays."""

    def __init__(self, cnt):
        self.cnt, self.px = cnt, {}

    def dot(self, p, w, color, a):
        half = max(0.5, w)
        for i in range(max(0, int(math.floor(p - w - 1))), min(self.cnt - 1, int(math.ceil(p + w + 1))) + 1):
            d = abs(i - p) / half
            if d < 1.0:
                k = a * (1.0 - d * d)
                if k > self.px.get(i, (None, 0.0))[1]:
                    self.px[i] = (color, min(1.0, k))

    def pixels(self):
        return [(i, c, a) for i, (c, a) in self.px.items()]


def render(name, sp, ix, now, cnt, bri, stops):
    if cnt <= 0:
        return []
    rate = 0.05 + sp * sp * 3.0             # cycles per second, gentle at the low end
    ns, two, every = len(stops), len(stops) > 1, range(cnt)
    c1, c2 = scale(stops[0], bri), scale(stops[1 if two else 0], bri)
    white = (255 * bri, 255 * bri, 255 * bri)

    def hue(h, k):
        return scale(hsv1(frac(h)), 255.0 * k)

    def pal(t, k=1.0):
        return scale(wrap(stops, t), bri * k)

    def plain(color, alpha=1.0):
        return [(i, color, alpha) for i in every]

    def on_off(on):
        return plain(c1) if on else plain(c2) if two else []

    if name == "wipe":
        ph = frac(now * rate * 0.5)
        first = ph < 0.5
        lit = (ph * 2.0 if first else (ph - 0.5) * 2.0) * cnt
        out = []
        for i in every:
            inside = i < lit
            if two or inside == first:
                out.append((i, c1 if inside == first else c2, clamp01(lit - i + 0.999) if inside else 1.0))
        return out
    if name == "wipe_random":
        t = now * rate * 0.5
        s = math.floor(t)
        lit, new, old = (t - s) * cnt, hue(rnd(0, s, 0x51ed270b), bri), hue(rnd(0, s - 1, 0x51ed270b), bri)
        return [(i, new if i < lit else old, 1.0) for i in every]
    if name == "sweep":
        lit = tri(now * rate * 0.5) * cnt
        return [(i, c1 if i < lit else c2, 1.0) for i in every if i < lit or two]
    if name == "fade":
        k = 0.5 - 0.5 * math.cos(TAU * now * rate * 0.5)
        return plain(mix(c1, c2, k) if two else scale(c1, 1.0 - k))
    if name in ("scan", "dual_scan"):
        d, w, p = Dots(cnt), 1.0 + ix * cnt * 0.12, tri(now * rate * 0.5) * (cnt - 1)
        d.dot(p, w, c1, 1.0)
        if name == "dual_scan":
            d.dot((cnt - 1) - p, w, scale(stops[2], bri) if ns > 2 else c1, 1.0)
        if not two:
            return d.pixels()
        return [(i, mix(c2, *d.px[i]) if i in d.px else c2, 1.0) for i in every]
    if name == "blink":
        return on_off(frac(now * rate * 2.0) < 0.1 + ix * 0.8)
    if name == "running":
        waves = 1.0 + ix * 8.0
        out = []
        for i in every:
            w = sin01(i / cnt * waves - now * rate)
            out.append((i, mix(c2, c1, w) if two else scale(c1, w), 1.0))
        return out
    if name == "colorloop":
        return plain(mix(white, hue(now * rate * 0.1, bri), 0.3 + 0.7 * ix))
    if name == "rainbow_cycle":
        sc = 0.25 + ix * 4.0
        return [(i, hue(i / cnt * sc + now * rate * 0.2, bri), 1.0) for i in every]
    if name == "colorwaves":
        out = []
        for i in every:
            u = i / cnt
            t = u * (0.5 + ix * 2.0) + 0.25 * math.sin(now * rate * 1.3) + now * rate * 0.1
            out.append((i, pal(t, 0.35 + 0.65 * sin01(u * (1.0 + ix * 3.0) - now * rate * 0.7)), 1.0))
        return out
    if name == "pride":
        out = []
        for i in every:
            u = i / cnt
            b = 0.3 + 0.7 * sin01(u * (2.0 + ix * 4.0) + now * rate * 0.6)
            out.append((i, hue(now * rate * 0.05 + u * (0.3 + 0.5 * math.sin(now * 0.13)), bri * b), 1.0))
        return out
    if name == "palette_flow":
        sc = 0.25 + ix * 3.0
        return [(i, pal(i / cnt * sc + now * rate * 0.2), 1.0) for i in every]
    if name == "sparkle":
        t = now * (4.0 + sp * 40.0)
        s = math.floor(t)
        px = {i: (c2, 1.0) for i in every} if two else {}
        for k in range(1 + int(ix * cnt * 0.06)):
            px[int(rnd(k, s, 0x0badf00d) * cnt)] = (c1, 1.0 - (t - s) * 0.6)
        return [(i, c, a) for i, (c, a) in px.items()]
    if name == "sparkle_dark":
        s, dark = math.floor(now * (4.0 + sp * 40.0)), 0.02 + ix * 0.25
        out = []
        for i in every:
            off = rnd(i, s, 0xdeadbeef) < dark
            if two or not off:
                out.append((i, c2 if off else c1, 1.0))
        return out
    if name == "glitter":
        s, some = math.floor(now * (10.0 + sp * 30.0)), 0.01 + ix * 0.12
        return [(i, white if rnd(i, s, 0x1234567) < some else hue(i / cnt + now * rate * 0.2, bri), 1.0) for i in every]
    if name == "twinklefox":
        k, out = 0.15 + sp * 1.5, []
        for i in every:
            t = now * k / (0.7 + 1.3 * rnd(i, 11, 0x68e31da4)) + rnd(i, 5, 0xb5297a4d) * 9.0
            c = math.floor(t)
            fr = t - c
            if rnd(i, c, 0x1b56c4e9) < 0.2 + ix * 0.8:
                out.append((i, pal(rnd(i, c, 0x7fb5d329)), fr / 0.2 if fr < 0.2 else (1.0 - (fr - 0.2) / 0.8) ** 2))
        return out
    if name == "dissolve":
        t = now / (1.0 + (1.0 - sp) * 8.0)
        c, out = math.floor(t), []
        for i in every:
            if 0.45 * rnd(i, c, 0x2f0f0f0f) <= t - c < 0.5 + 0.45 * rnd(i, c, 0x0f2f0f0f):
                out.append((i, hue(rnd(i, c, 0x33aa33aa), bri) if ix > 0.5 else pal(rnd(i, c, 0x44bb44bb)), 1.0))
        return out
    if name == "fireworks":
        slot, d = 0.08 + (1.0 - sp) * 0.35, Dots(cnt)
        s0 = math.floor(now / slot)
        for s in range(s0, s0 - 22, -1):
            age = now - s * slot
            if rnd(0, s, 0x77777777) > 0.3 + ix * 0.6 or age > 1.6:
                continue
            ctr, r, a, w = rnd(1, s, 0x88888888) * (cnt - 1), age * cnt * 0.18, math.exp(-age * 1.8), 1.0 + cnt * 0.015
            col = pal(rnd(2, s, 0x99999999))
            if age < 0.1:
                d.dot(ctr, w * 1.5, mix(col, white, 0.7), 1.0)       # flash
            d.dot(ctr - r, w, col, a)                                # sparks flying apart
            d.dot(ctr + r, w, col, a)
            d.dot(ctr, r * 0.6 + 0.5, col, a * 0.35)                 # glow
        return d.pixels()
    if name == "popcorn":
        g, slot, d = 2.2, 0.15 + (1.0 - sp) * 0.4, Dots(cnt)
        s0 = math.floor(now / slot)
        for s in range(s0, s0 - 16, -1):
            age = now - s * slot
            if rnd(3, s, 0x4242aaaa) > 0.25 + ix * 0.6:
                continue
            v = 1.2 + 0.9 * rnd(4, s, 0x5353bbbb)
            h = v * age - 0.5 * g * age * age
            if h >= 0:
                d.dot(h / (v * v / (2 * g)) * (cnt - 1) * 0.95, 1.0 + cnt * 0.01, pal(rnd(5, s, 0x6464cccc)), 1.0)
        return d.pixels()
    if name == "ripple":
        slot, d = 0.2 + (1.0 - sp) * 0.8, Dots(cnt)
        s0 = math.floor(now / slot)
        for s in range(s0, s0 - 10, -1):
            age = now - s * slot
            if rnd(6, s, 0x13579bdf) > 0.3 + ix * 0.6 or age > 2.0:
                continue
            ctr, r, a = rnd(7, s, 0x2468ace0) * (cnt - 1), age * cnt * 0.25, 1.0 - age / 2.0
            col = pal(rnd(8, s, 0x369cf258))
            d.dot(ctr - r, 1.5 + cnt * 0.01, col, a)
            d.dot(ctr + r, 1.5 + cnt * 0.01, col, a)
        return d.pixels()
    if name == "comet":
        p, length, out = frac(now * rate * 0.5) * cnt, 2.0 + ix * cnt * 0.5, []
        for i in every:
            d = p - i if p >= i else p - i + cnt
            if d <= length:
                out.append((i, pal(i / cnt), (1.0 - d / length) ** 2))
        return out
    if name in ("sinelon", "juggle"):
        many, steps, d = name == "juggle", 14, Dots(cnt)
        dots, trail = 3 + int(ix * 5.0) if many else 1, 0.25 + (0.3 if many else ix) * 1.2
        for b in range(dots):
            f = rate * 0.4 * (1.0 + b * 0.37)
            col = hue(b / dots, bri) if many else pal(now * 0.05)
            for k in range(steps, -1, -1):
                p = (0.5 + 0.5 * math.sin(TAU * f * (now - trail * k / steps) + b)) * (cnt - 1)
                d.dot(p, 1.0 + cnt * 0.006, col, (1.0 - k / (steps + 1)) ** 2)
        return d.pixels()
    if name == "bpm":
        beat, out = sin01(now * (40.0 + sp * 140.0) / 60.0), []
        for i in every:
            u = i / cnt
            out.append((i, pal(u + now * 0.1, clamp01(beat - u * (0.2 + ix) + (0.2 + ix) * 0.5 + 0.3)), 1.0))
        return out
    if name == "bouncing_balls":
        balls, d = 1 + int(ix * 6.0), Dots(cnt)
        for b in range(balls):
            t, acc, h = math.fmod(now * (0.2 + sp * 0.7) + b * 1.37, 4.0 + b * 0.7), 0.0, 0.0
            for k in range(12):
                dur = 0.9 * 0.72 ** k
                if t < acc + dur:
                    tau = (t - acc) / dur
                    h = 0.72 ** (2 * k) * 4.0 * tau * (1.0 - tau)
                    if k == 0:
                        h = 1.0 if tau < 0.5 else 1.0 - (tau * 2.0 - 1.0) ** 2      # the first one falls from the top
                    break
                acc += dur
            d.dot(h * (cnt - 1), 1.0 + cnt * 0.008, pal(b / balls), 1.0)
        return d.pixels()
    if name == "fire_flicker":
        t = now * (2.0 + sp * 18.0)
        return [(i, scale(c1, 1.0 - ix * 0.85 * noise(i, t, 0x1f2e3d4c)), 1.0) for i in every]
    if name == "lake":
        out = []
        for i in every:
            u = i / cnt
            w = 0.5 + 0.5 * math.sin(TAU * (u * 3.0 + now * rate * 0.3)) * math.sin(TAU * (u * 1.3 - now * rate * 0.17))
            out.append((i, pal(u * 0.5 + w * 0.3 + now * 0.02, 0.4 + 0.6 * w * (0.4 + ix * 0.6)), 1.0))
        return out
    if name == "pacifica":
        out = []
        for i in every:
            u = i / cnt
            v = (sin01(u * 1.7 + now * rate * 0.11) + sin01(u * 3.1 - now * rate * 0.17 + 0.3)
                 + sin01(u * 5.3 + now * rate * 0.23 + 0.7)) / 3.0
            foam = clamp01((v - 0.75) * 4.0) * (0.3 + ix * 0.7)
            out.append((i, scale(mix(gradient(stops, v), (200.0, 255.0, 255.0), foam), bri), 1.0))
        return out
    if name in ("strobe", "strobe_rainbow"):
        r = 1.0 + sp * 15.0
        t = now * r
        duty = max(0.08 + ix * 0.2, 0.045 * r)       # at least about 45 ms, or a frame could miss it
        if frac(t) < min(0.5, duty):
            return plain(hue(math.floor(t) * 0.13, bri) if name == "strobe_rainbow" else c1)
        return plain(c2) if two else []
    if name == "multi_strobe":
        t, f = math.fmod(now, 1.0 + (1.0 - sp) * 2.0), 0.08
        return on_off(t < (1 + int(ix * 7.0)) * f * 2.0 and math.fmod(t, f * 2.0) < f * 0.6)
    raise ValueError("unknown effect " + name)
