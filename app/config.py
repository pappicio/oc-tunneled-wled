"""Settings: defaults, validation, load and save."""
import copy
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "defaults.json"), encoding="utf-8") as _f:
    DEFAULTS = json.load(_f)

LIMITS = {
    "wled.udp_port": (1, 65535),
    "wled.led_count": (0, 2000),
    "wled.offset": (0, 2000),
    "wled.master_brightness": (1, 255),
    "wled.idle_power_off_min": (0, 1440),
    "wled.boot_effect": (0, 255),
    "wled.boot_brightness": (1, 100),
    "engine.fps": (5, 40),
    "engine.poll_ms": (250, 10000),
    "engine.poll_fast_ms": (250, 2000),
    "engine.poll_carriage_ms": (50, 1000),
    "states.printing.max_x": (1, 1000),
    "states.printing.max_y": (1, 1000),
    "states.printing.x_min_offset_adjust": (-100, 100),
    "states.printing.x_max_offset_adjust": (-100, 100),
    "states.printing.y_min_offset_adjust": (-100, 100),
    "states.printing.y_max_offset_adjust": (-100, 100),
    "states.idle.brightness": (0, 100),
    "states.heating.brightness": (1, 100),
    "states.heating.tol_c": (1, 15),
    "states.ready.brightness": (1, 100),
    "states.printing.glow_width": (1, 60),
    "states.printing.base_brightness": (0, 100),
    "states.printing.glow_brightness": (1, 100),
    "states.printing.range_start": (0, 100),
    "states.printing.range_end": (0, 100),
    "states.printing.segments.x1.start": (0, 2000),
    "states.printing.segments.x1.count": (0, 2000),
    "states.printing.segments.y.start": (0, 2000),
    "states.printing.segments.y.count": (0, 2000),
    "states.printing.segments.x2.start": (0, 2000),
    "states.printing.segments.x2.count": (0, 2000),
    "states.paused.brightness": (1, 100),
    "states.paused.period_s": (0.5, 20),
    "states.complete.brightness": (1, 100),
    "states.complete.duration_s": (1, 600),
    "states.cancelled.brightness": (1, 100),
    "states.cancelled.duration_s": (1, 60),
    "states.cooldown.brightness": (1, 100),
    "states.cooldown.low_temp": (25, 120),
    "states.error.brightness": (1, 100),
    "states.idle.fallback_brightness": (1, 100),
    "states.heating.fallback_brightness": (1, 100),
    "states.ready.fallback_brightness": (1, 100),
    "states.printing.fallback_brightness": (1, 100),
    "states.paused.fallback_brightness": (1, 100),
    "states.cooldown.fallback_brightness": (1, 100),
    "states.error.fallback_brightness": (1, 100),
    "states.klipper_wait.brightness": (1, 100),
    "states.klipper_wait.period_s": (0.5, 20),
    "states.klipper_ok.brightness": (1, 100),
    "states.klipper_ok.duration_s": (1, 60),
    "states.klipper_ok.stable_s": (1, 5),
    "states.klipper_wait.lost_s": (1, 5),
}
CHOICES = {
    "language": ("auto", "it", "en"),
    "log_level": ("off", "activity", "debug", "verbose"),
    "states.heating.mode": ("fill", "fade"),
    "states.printing.effect": ("carriage", "progress", "carriage_progress", "solid"),
    "states.printing.axis": ("x", "y"),
    "states.complete.effect": ("rainbow", "pulse", "solid"),
    "states.klipper_wait.effect": ("breathe", "solid", "rainbow"),
    "states.klipper_ok.effect": ("solid", "pulse", "flash", "rainbow"),
}
COLOR_LISTS = {
    "states.heating.gradient": (2, 6),
    "states.heating.bed_gradient": (2, 6),
    "states.printing.tool_colors": (4, 4),
}
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
HOST = re.compile(r"[A-Za-z0-9._-]{1,253}")
URL = re.compile(r"https?://[A-Za-z0-9._:\[\]-]{1,253}/?")


def is_color(value):
    return isinstance(value, str) and COLOR.fullmatch(value) is not None


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def sanitize(raw, defaults=None, path=""):
    """A complete and valid copy: unknown keys dropped, bad values back to the default."""
    defaults = DEFAULTS if defaults is None else defaults
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, default in defaults.items():
        where = path + "." + key if path else key
        value = raw.get(key, default)
        if isinstance(default, dict):
            out[key] = sanitize(value, default, where)
        elif where in COLOR_LISTS:
            low, high = COLOR_LISTS[where]
            colors = [c.lower() for c in value if is_color(c)] if isinstance(value, list) else []
            out[key] = (colors if len(colors) >= low else list(default))[:high]
        elif where in CHOICES:
            out[key] = value if isinstance(value, str) and value in CHOICES[where] else default
        elif isinstance(default, bool):
            out[key] = value if isinstance(value, bool) else default
        elif isinstance(default, (int, float)):
            if where == "version" or not is_number(value):
                out[key] = default
                continue
            low, high = LIMITS.get(where, (-1e9, 1e9))
            value = min(max(value, low), high)
            out[key] = int(round(value)) if isinstance(default, int) else float(value)
        elif default.startswith("#"):
            out[key] = value.lower() if is_color(value) else default
        elif where == "wled.host":
            out[key] = value if isinstance(value, str) and HOST.fullmatch(value) else ""
        elif where == "moonraker_url":
            out[key] = value.rstrip("/") if isinstance(value, str) and URL.fullmatch(value) else ""
        else:
            out[key] = value if isinstance(value, str) else default
    return out


def write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(temp, path)


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return sanitize(json.load(f))
    except (OSError, ValueError):
        return copy.deepcopy(DEFAULTS)


def save(path, config):
    write_atomic(path, json.dumps(config, indent=2) + "\n")
