"""Repeatable random numbers: the same LED at the same moment always gets the same one."""
import math

M32 = 0xFFFFFFFF


def h32(x):
    x ^= x >> 16
    x = x * 0x7FEB352D & M32
    x ^= x >> 15
    x = x * 0x846CA68B & M32
    return x ^ x >> 16


def rnd(i, slot, salt):
    return h32(h32((i + 0x9E3779B9) & M32) ^ ((int(slot) & M32) * 2654435761 & M32) ^ salt) / 4294967296.0


def noise(i, t, salt):
    """Smooth in time, 0..1"""
    f = math.floor(t)
    u = t - f
    a, b = rnd(i, f, salt), rnd(i, f + 1, salt)
    return a + (b - a) * (u * u * (3.0 - 2.0 * u))


def tri(x):
    x -= math.floor(x)
    return 1.0 - abs(2.0 * x - 1.0)
