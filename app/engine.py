"""What the strip shows: from the state of the printer to the frame."""
import math
import threading
import time

import fx
import layers
from fx import clamp01, rgb
from layers import smooth

FADE_S = 0.5
DEFAULT_LEDS = 65
TEST_STATES = ("idle", "heating", "heating_bed", "ready", "printing", "paused", "complete", "cancelled", "cooldown",
               "error", "klipper_wait", "klipper_ok")
SEGMENTS = (("x1", "x"), ("y", "y"), ("x2", "x"))


class Status:
    """What Moonraker says. extruders: {name: (temperature, target)}"""

    def __init__(self, connected=False, **values):
        self.connected = connected
        self.klippy, self.print_state = "unknown", "standby"
        self.progress = self.filament_used = self.live_velocity = 0.0
        self.active_extruder, self.homed_axes = "extruder", ""
        self.extruders, self.bed = {}, (0.0, 0.0)
        self.pos = self.chamber_led = None
        self.__dict__.update(values)

    def as_lost(self):
        """The same data, but Moonraker does not answer."""
        s = Status()
        s.__dict__.update(self.__dict__, connected=False)
        return s

    @property
    def homed(self):
        return self.pos is not None and "x" in self.homed_axes and "y" in self.homed_axes


class Test:
    """A state shown on request, from the page."""

    def __init__(self, state, now, seconds, progress=None, motion=None, fixed=None, x2_inverted=False, custom=None, name="", item="",
                 keep=False):
        self.name, self.item, self.keep = name, item, keep       # keep: until a print starts
        self.state, self.progress, self.motion = state, progress, motion
        self.fixed, self.x2_inverted, self.custom = fixed, x2_inverted, custom      # fixed: (x, y), 0..1 of the travel
        self.start, self.until = now, now + seconds


class Info:
    """How the state is drawn."""

    def __init__(self, p=0.0, kind="", norm=0.0, test=False):
        self.p, self.kind, self.norm, self.test = p, kind, norm, test


class Engine:
    def __init__(self, cfg, library, log, clock=time.monotonic):
        self.lock = threading.RLock()
        self.cfg, self.library, self.log, self.clock = cfg, library, log, clock
        self.status, self.detected = Status(), 0
        self.test = None
        self.state, self.out = "idle", None
        self.custom, self.painter = {}, layers.Painter()
        self.klipper = None         # None: never connected since the start, 1: connected, 0: lost
        self.ready = False          # Klipper counted as connected (with hysteresis)
        self.ready_since = self.lost_since = self.wait_since = self.ok_until = None
        self.shown, self.shown_info, self.logged = "idle", Info(), None
        self.prev_print = self.timer = None
        self.heat_start, self.heat_prev = {}, {}
        self.heat_done = None       # printing: (tool target, bed target) when they were reached
        self.idle_ready, self.idle_targets = False, 0.0
        self.cooling, self.cool_peak = False, 0.0
        self.pos, self.seg_pos, self.seg_led = None, {}, {}
        self.last = self.key = self.fade = self.idle_since = None

    # ------------------------------------------------------------ input

    def set_config(self, cfg):
        with self.lock:
            self.cfg = cfg
            self.reload_custom()

    def reload_custom(self):
        with self.lock:
            self.custom = {}
            for state in layers.STATES:
                eid = self.cfg["states"][state]["custom"]
                if eid:
                    try:
                        self.custom[state] = self.library.load(eid)
                    except (ValueError, OSError) as e:
                        self.log(0, "custom effect '%s' for %s: %s" % (eid, state, e))

    def update(self, status):
        with self.lock:
            self.status = status
            if not status.connected:
                return
            for name, (temp, target) in list(status.extruders.items()) + [("heater_bed", status.bed)]:
                if target > 0 and self.heat_prev.get(name, 0.0) <= 0:
                    self.heat_start[name] = min(temp, target - 10.0)
                if target <= 0:
                    self.heat_start.pop(name, None)
                self.heat_prev[name] = target

    @property
    def n(self):
        wled = self.cfg["wled"]
        if wled["led_count"] > 0:
            return wled["led_count"]
        if self.detected > 0:
            return max(1, self.detected - wled["offset"])
        printing = self.cfg["states"]["printing"]           # no WLED: the end of the last segment
        if printing["segments_enabled"]:
            end = max([s["start"] + s["count"] for s in printing["segments"].values() if s["enabled"]], default=0)
            if 0 < end <= 2000:
                return end
        return DEFAULT_LEDS

    def custom_for(self, state):
        if self.test and self.test.custom:
            return self.test.custom
        return self.custom.get(state)

    def poll_ms(self):
        with self.lock:
            e, s = self.cfg["engine"], self.status
            follows = self.cfg["states"]["printing"]["effect"] in ("carriage", "carriage_progress")
            custom = self.custom_for(self.state)
            preprint = s.connected and s.print_state == "printing" and s.filament_used < 1.0
            if (s.connected and s.chamber_led) or (custom and "carriage" in custom["uses"]) or \
                    (follows and (preprint or self.state in ("printing", "idle"))):
                return e["poll_carriage_ms"]
            return e["poll_fast_ms"] if self.state == "printing" else e["poll_ms"]

    # ------------------------------------------------------------ which state

    def _enabled(self, name):
        return self.cfg["states"][name].get("enabled", True)

    def _heat_progress(self, name, temp, target):
        start = self.heat_start.get(name, 20.0)
        return clamp01((temp - start) / max(5.0, target - start))

    def _heating(self, hold):
        """("hotend" | "bed" | "ready", progress) or None. Only the mounted tool and the bed count. Once ready, a heater
        goes back to heating only 5 C further down (hold)."""
        s, h = self.status, self.cfg["states"]["heating"]
        tol = (h["tol_c"] or 5.0) + (5.0 if hold else 0.0)
        tools = [s.active_extruder] if s.active_extruder in s.extruders else list(s.extruders)
        hot = False
        for name in tools:
            temp, target = s.extruders[name]
            if target > 0:
                hot = True
                if temp < target - tol:
                    return "hotend", self._heat_progress(name, temp, target)
        temp, target = s.bed
        if h["bed_enabled"] and target > 0:
            if temp < target - tol:
                return "bed", self._heat_progress("heater_bed", temp, target)
            return "ready", 1.0
        return ("ready", 1.0) if hot else None

    def _decide(self, now):
        grace = [False]
        state, info = self._decide_inner(now, grace)
        if not self.test and self.klipper != 1:     # until Klipper is there, only "waiting for Klipper"
            state, info, grace[0] = ("klipper_wait" if self._enabled("klipper_wait") else "idle"), Info(), False
        if not grace[0] and not self.test:
            self.shown, self.shown_info = state, info
        if state != self.logged:
            s = self.status
            self.log(1, "state %s -> %s (klipper %s, moonraker %s, klippy %s, print %s, filament %.1f%s%s)" % (
                self.logged or "-", state, "null" if self.klipper is None else self.klipper,
                "ok" if s.connected else "down", s.klippy, s.print_state, s.filament_used,
                ", test" if self.test else "", ", short Klipper drop ignored" if grace[0] else ""))
            self.logged = state
        return state, info

    def _decide_inner(self, now, grace):
        states, s = self.cfg["states"], self.status
        if self.test and (now >= self.test.until or self.test.keep and s.connected and s.print_state in ("printing", "paused")):
            self.test = None
            self.log(1, "test finished")
        if self.test:
            t = self.test
            p = t.progress if t.progress is not None else math.fmod(now - t.start, 8.0) / 8.0
            if t.state in ("heating", "heating_bed"):
                return "heating", Info(p, "hotend" if t.state == "heating" else "bed", test=True)
            if t.state == "cooldown":
                return "cooldown", Info(p, norm=1.0 - p, test=True)
            return t.state, Info(p, test=True)

        # Klipper, with hysteresis: while it starts it may answer for a moment and drop again
        ready = s.connected and s.klippy in ("ready", "shutdown", "error")
        ok, wait = states["klipper_ok"], states["klipper_wait"]
        if ready:
            if self.lost_since is not None:
                self.log(2, "klipper ready again after %.1f s" % (now - self.lost_since))
            self.lost_since = None
            self.ready_since = now if self.ready_since is None else self.ready_since
        else:
            if self.ready_since is not None:
                self.log(2, "klipper not ready after %.1f s ready (moonraker %s, klippy %s)" % (
                    now - self.ready_since, "ok" if s.connected else "down", s.klippy))
            self.ready_since = None
            self.lost_since = now if self.lost_since is None else self.lost_since
        if self.ready:
            if not ready and now - self.lost_since >= wait["lost_s"]:
                self.ready, self.klipper, self.wait_since, self.ok_until = False, 0, now, None
                self.log(2, "klipper counted as lost")
        elif ready and now - self.ready_since >= ok["stable_s"]:
            self.ready, self.klipper = True, 1
            self.log(2, "klipper counted as connected")
            # "connected" only after a real wait, not when this plugin restarts
            if self.wait_since is not None and now - self.wait_since >= ok["stable_s"] + 1.0 and s.klippy == "ready":
                self.ok_until = now + ok["duration_s"]
        if not self.ready:
            self.wait_since, self.ok_until = now if self.wait_since is None else self.wait_since, None
            return ("klipper_wait" if self._enabled("klipper_wait") else "idle"), Info()
        if not ready:               # a short drop: what was shown stays
            grace[0] = True
            return self.shown, self.shown_info

        if s.klippy in ("shutdown", "error"):
            return "error", Info()
        ps = s.print_state
        if self.ok_until is not None and now < self.ok_until and self._enabled("klipper_ok") and \
                ps not in ("printing", "paused"):
            return "klipper_ok", Info(1.0 - (self.ok_until - now) / (ok["duration_s"] or 1.0))
        if ps != self.prev_print:
            if ps in ("complete", "cancelled"):
                self.timer = (ps, now + states[ps]["duration_s"])
            elif ps in ("printing", "paused"):
                self.timer = None
            self.prev_print = ps
        if ps in ("error", "paused"):
            return ps, Info()
        printing = ps == "printing"
        if printing and s.filament_used >= 1.0:
            return "printing", Info(s.progress)

        tol, tool, bed = states["heating"]["tol_c"], s.extruders.get(s.active_extruder, (0.0, 0.0))[1], s.bed[1]
        if not printing:
            self.heat_done = None
        # a target raised by more than the tolerance (start in steps) is a new heating
        if self.heat_done and (tool > self.heat_done[0] + tol or bed > self.heat_done[1] + tol):
            self.heat_done = None
            self.log(2, "target raised (tool %.0f, bed %.0f): heating check back on" % (tool, bed))
        if self.heat_done:
            return "ready", Info()
        heat = None
        if printing:
            heat = self._heating(False)
        elif states["heating"]["idle_heating"]:
            targets = bed + tool * 1000.0
            if targets != self.idle_targets:
                self.idle_ready = False
            heat = self._heating(self.idle_ready)
            self.idle_ready, self.idle_targets = bool(heat) and heat[0] == "ready", targets
        if heat and heat[0] != "ready":
            return "heating", Info(heat[1], heat[0])
        if heat:
            if printing:
                self.heat_done = (tool, bed)
                self.log(2, "temperatures reached (tool %.0f, bed %.0f): heating check off until the print stops" % (tool, bed))
            return "ready", Info()
        if printing:
            return "printing", Info(s.progress)
        if self.timer and now < self.timer[1] and self._enabled(self.timer[0]):
            return self.timer[0], Info(1.0)

        hottest = max([t for t, _ in s.extruders.values()], default=0.0)
        low = states["cooldown"]["low_temp"]
        # in above low_temp, out only 3 C below it
        if not any(g > 0 for _, g in s.extruders.values()) and (hottest > low or (self.cooling and hottest > low - 3.0)):
            if not self.cooling:
                self.cooling, self.cool_peak = True, max(hottest, low + 10.0)
            self.cool_peak = max(self.cool_peak, hottest)
            return "cooldown", Info(norm=clamp01((hottest - low) / (self.cool_peak - low)))
        self.cooling = False
        return "idle", Info()

    # ------------------------------------------------------------ where the carriage is

    @staticmethod
    def calibrated(st, axis, mm):
        """0..1 from a position in mm, with the travel and the corrections of the settings."""
        limit = max(1e-6, st["max_" + axis])
        low, high = st[axis + "_min_offset_adjust"], st[axis + "_max_offset_adjust"]
        return clamp01((mm + low + (high - low) * clamp01(mm / limit)) / limit)

    def fixed_mm(self, st, axis):
        return self.test.fixed[0 if axis == "x" else 1] * st["max_" + axis]

    def carriage_u(self, now, axis, invert=False):
        st, s, t = self.cfg["states"]["printing"], self.status, self.test
        if t and t.state == "printing" and t.fixed:
            u = self.calibrated(st, axis, self.fixed_mm(st, axis))
        elif t and t.state == "printing":
            u = 0.5 if t.motion in ("x", "y") and t.motion != axis else \
                0.5 - 0.5 * math.cos(fx.TAU * (now - t.start) / 6.0)
        elif s.connected:
            u = self.calibrated(st, axis, s.pos[0 if axis == "x" else 1]) if s.homed else 0.5
        else:
            u = clamp01(s.progress)
        return 1.0 - u if invert else u

    def segment(self, name, n):
        seg = self.cfg["states"]["printing"]["segments"][name]
        start = min(n, seg["start"])
        count = min(n - start, seg["count"])
        return (start, count) if seg["enabled"] and count > 0 else None

    def _spots(self, now, dt, n):
        """(name, start, count, position of the carriage) of every segment in use."""
        st, t = self.cfg["states"]["printing"], self.test
        us = {"x": self.carriage_u(now, "x"), "y": self.carriage_u(now, "y")}
        for name, axis in SEGMENTS:
            where = self.segment(name, n)
            if not where:
                continue
            reverse = st["reverse_" + axis]
            if name == "x2":
                reverse = not reverse
                if t and t.fixed and t.x2_inverted:
                    reverse = not reverse
            target = (1.0 - us[axis] if reverse else us[axis]) * (where[1] - 1)
            self.seg_pos[name] = smooth(self.seg_pos.get(name), target, dt)
            led = int(target + 0.5)
            self.seg_led[name] = {"led": led, "of": where[1], "global": where[0] + led}
            yield name, where[0], where[1], self.seg_pos[name]

    def _spot(self, now, dt, n):
        st = self.cfg["states"]["printing"]
        u, a, b = self.carriage_u(now, st["axis"], st["invert"]), st["range_start"], st["range_end"]
        self.pos = smooth(self.pos, (a / 100.0 + u * (b - a) / 100.0) * (n - 1), dt)
        return self.pos

    @staticmethod
    def _glow_color(st, base):
        color = rgb(st["glow_color"])
        return rgb(st["secondary_color"]) if color == base else color

    # ------------------------------------------------------------ drawing

    def _printing(self, n, info, now, dt, background=None):
        """background: (colour, brightness) when it follows the carriage outside a print"""
        st = self.cfg["states"]["printing"]
        base, base_level = rgb(st["base_color"]), st["base_brightness"] / 100.0
        if background:
            base, base_level = rgb(background[0]), background[1] / 100.0
        elif st["use_tool_colors"] and not info.test:
            name = self.status.active_extruder
            index = int(name[8:]) if name[8:].isdigit() else 0
            if name.startswith("extruder") and index < len(st["tool_colors"]):
                base = rgb(st["tool_colors"][index])
        progress = math.fmod(now - self.test.start, 12.0) / 12.0 if info.test else info.p
        effect, level, width, bar = st["effect"], st["glow_brightness"] / 100.0, st["glow_width"], rgb(st["progress_color"])
        if effect == "solid":
            return fx.solid(n, rgb(st["glow_color"]), level)
        if effect == "progress":
            return fx.progress_bar(n, progress, bar, level)
        both = effect == "carriage_progress"
        color = rgb(st["glow_color"]) if both else self._glow_color(st, base)
        if not st["segments_enabled"]:
            pos = self._spot(now, dt, n)
            return fx.carriage_progress(n, pos, progress, bar, color, base_level, level, width) if both else \
                fx.carriage(n, pos, base, color, base_level, width)
        frame = fx.progress_bar(n, progress, bar, base_level) if both else fx.solid(n, base, base_level)
        for _, start, count, pos in self._spots(now, dt, n):
            frame[start:start + count] = \
                fx.carriage_progress(count, pos, progress, bar, color, base_level, level, width) if both else \
                fx.carriage(count, pos, base, color, base_level, width)
        return frame

    def _custom(self, effect, state, info, now, dt, n):
        st, t = self.cfg["states"], self.test
        progress = clamp01(info.p) if state in ("heating", "printing") else \
            clamp01(1.0 - info.norm) if state == "cooldown" else None

        def carriage_u(axis, at):
            if t and not t.fixed:
                return 0.5 - 0.5 * math.cos(fx.TAU * at / (4.3 if axis == "y" else 6.0))
            return self.carriage_u(at, axis)
        at = now - t.start if t and (t.custom or t.state == state) else now     # tests start from the beginning
        frame = self.painter.draw(effect, n, at, dt, progress, st["printing"], carriage_u, lambda name: self.segment(name, n))
        level = st[state].get("brightness", 100) / 100.0
        return frame if level == 1.0 else [fx.scale(c, level) for c in frame]

    def _draw(self, state, info, now, dt, n):
        states = self.cfg["states"]
        st = states[state]
        if "fallback_off" in st and not st["enabled"] and not info.test:
            return [fx.BLACK] * n if st["fallback_off"] else \
                fx.solid(n, rgb(st["fallback_color"]), st["fallback_brightness"] / 100.0)
        custom = self.custom_for(state)
        if custom:
            return self._custom(custom, state, info, now, dt, n)
        if state == "printing":
            return self._printing(n, info, now, dt)
        level = st["brightness"] / 100.0
        if state == "heating":
            stops = [rgb(c) for c in st["bed_gradient" if info.kind == "bed" else "gradient"]]
            return fx.heating(n, info.p, stops, level, st["mode"] == "fill")
        if state == "cooldown":
            return fx.solid(n, fx.mix(rgb(st["to"]), rgb(st["from"]), info.norm), level)
        color = rgb(st["color"])
        if state == "idle":
            if states["printing"]["effect"] == "carriage" and self.status.connected and self.status.homed:
                return self._printing(n, Info(), now, dt, (st["color"], st["brightness"]))
            return fx.solid(n, color, level)
        if state == "cancelled":
            return fx.flash(n, color, level, now)
        effect = {"ready": "breathe" if st.get("breathe") else "solid", "paused": "breathe", "error": "breathe"}.get(
            state, st.get("effect"))
        period = {"ready": 2.0, "complete": 2.0, "error": 1.5, "klipper_ok": 1.0}.get(state) or st["period_s"]
        if effect == "rainbow":
            return fx.rainbow(n, now, level)
        if effect in ("breathe", "pulse"):
            return fx.breathe(n, color, level, now, period)
        if effect == "flash":
            return fx.flash(n, color, level, now)
        return fx.solid(n, color, level)

    def _overlay(self, frame, now, dt, n):
        """The carriage over the other states, before the print really starts."""
        st = self.cfg["states"]["printing"]
        if st["effect"] not in ("carriage", "carriage_progress") or not self.status.connected or not self.status.homed:
            return
        color = self._glow_color(st, rgb(st["base_color"]))
        if st["segments_enabled"]:
            for _, start, count, pos in self._spots(now, dt, n):
                fx.glow(frame, start, count, pos, color, st["glow_width"])
        else:
            fx.glow(frame, 0, n, self._spot(now, dt, n), color, st["glow_width"])

    def _power(self, state, now):
        minutes = self.cfg["wled"]["idle_power_off_min"]
        if state != "idle":
            self.idle_since = None
            return True
        self.idle_since = now if self.idle_since is None else self.idle_since
        return not (minutes > 0 and now - self.idle_since >= minutes * 60.0)

    def render(self):
        """(state, frame, light on or off) now."""
        with self.lock:
            now, n = self.clock(), self.n
            dt = 0.0 if self.last is None else now - self.last
            self.last = now
            state, info = self._decide(now)
            frame = self._draw(state, info, now, dt, n)
            s = self.status
            if not self.custom_for(state) and (state == "idle" or (
                    state in ("heating", "ready") and s.print_state == "printing" and s.filament_used < 1.0)):
                self._overlay(frame, now, dt, n)
            key = (state, info.kind, n)
            if key != self.key:
                if self.out is not None and len(self.out) == n:
                    self.fade = (self.out, now)
                self.key = key
            if self.fade:
                t = (now - self.fade[1]) / FADE_S
                if t >= 1.0:
                    self.fade = None
                elif len(self.fade[0]) == n:
                    frame = [fx.mix(a, b, t) for a, b in zip(self.fade[0], frame)]
            self.out, self.state = frame, state
            return state, frame, self._power(state, now)
