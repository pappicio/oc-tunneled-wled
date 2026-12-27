"""Colours and the simple effects. A frame is a list of (r, g, b) floats, 0..255.

LEDs that are the same share the same tuple: painting and sending a plain colour costs next to nothing."""
import math

BLACK = (0.0, 0.0, 0.0)
TAU = 2.0 * math.pi


def rgb(value):
    return (float(int(value[1:3], 16)), float(int(value[3:5], 16)), float(int(value[5:7], 16)))


def clamp01(v):
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def mix(a, b, t):
    if t <= 0.0:
        return a
    if t >= 1.0:
        return b
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def scale(c, k):
    return (c[0] * k, c[1] * k, c[2] * k)


def gradient(stops, t):
    t = clamp01(t)
    last = len(stops) - 1
    if last == 0:
        return stops[0]
    pos = t * last
    k = int(pos)
    return stops[last] if k >= last else mix(stops[k], stops[k + 1], pos - k)


def hsv1(h):
    """Full saturation and value: h 0..1 -> (r, g, b) 0..1"""
    i = int(h * 6.0)
    f = h * 6.0 - i
    return ((1.0, f, 0.0), (1.0 - f, 1.0, 0.0), (0.0, 1.0, f), (0.0, 1.0 - f, 1.0), (f, 0.0, 1.0),
            (1.0, 0.0, 1.0 - f))[i % 6]


def solid(n, color, level=1.0):
    return [scale(color, level)] * n


def heating(n, progress, stops, level, fill):
    if not fill:
        return solid(n, gradient(stops, progress), level)
    lit = clamp01(progress) * n
    full = min(n, int(lit))
    out = [scale(gradient(stops, (i + 0.5) / n), level) for i in range(full)]
    if full < n:
        out.append(scale(gradient(stops, (full + 0.5) / n), level * clamp01(lit - full)))
        out.extend([BLACK] * (n - full - 1))
    return out


def sigma_of(width):
    return max(0.5, width / 2.5)


def glow(frame, start, count, pos, color, width):
    """The highlight of the carriage over what is already there. Further than 6 sigma it changes nothing."""
    sigma = sigma_of(width)
    for i in range(max(0, int(pos - 6.0 * sigma)), min(count, int(pos + 6.0 * sigma) + 2)):
        d = (i - pos) / sigma
        frame[start + i] = mix(frame[start + i], color, math.exp(-0.5 * (d * d)))
    return frame


def carriage(n, pos, base, color, base_level, width):
    return glow(solid(n, base, base_level), 0, n, pos, color, width)


def progress_bar(n, progress, color, level, unlit=0.15):
    lit = clamp01(progress) * n
    full = min(n, int(lit))
    out = [scale(color, level)] * full
    if full < n:
        out.append(scale(color, level * (unlit + (1.0 - unlit) * clamp01(lit - full))))
        out.extend([scale(color, level * unlit)] * (n - full - 1))
    return out


def carriage_progress(n, pos, progress, bar, color, base_level, glow_level, width):
    return glow(progress_bar(n, progress, bar, base_level), 0, n, pos, scale(color, glow_level), width)


def breathe(n, color, level, t, period):
    wave = 0.5 - 0.5 * math.cos(TAU * t / max(0.5, period))
    return solid(n, color, level * (0.15 + 0.85 * wave))


def flash(n, color, level, t):
    return solid(n, color, level if int(t * 2.5 * 2) % 2 == 0 else 0.0)


def rainbow(n, t, level):
    k = 255 * level
    return [scale(hsv1(math.fmod(i / n + t * 0.15, 1.0)), k) for i in range(n)]


def to_bytes(frame):
    out, last, packed = bytearray(), None, b""
    for px in frame:
        if px is not last:
            last = px
            packed = bytes([0 if v <= 0.0 else 255 if v >= 255.0 else int(v + 0.5) for v in px])
        out += packed
    return bytes(out)
