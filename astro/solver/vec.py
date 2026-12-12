"""Tiny pure-Python 3-vector helpers (tuples). No third-party dependencies."""
import math


def add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a):
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def unit(a):
    n = norm(a)
    return (a[0] / n, a[1] / n, a[2] / n)


def rotate(v, axis, theta):
    """Rodrigues rotation of v about unit axis by theta (rad)."""
    c, s = math.cos(theta), math.sin(theta)
    kv = cross(axis, v)
    kd = dot(axis, v) * (1.0 - c)
    return (v[0] * c + kv[0] * s + axis[0] * kd,
            v[1] * c + kv[1] * s + axis[1] * kd,
            v[2] * c + kv[2] * s + axis[2] * kd)
