"""Lightweight environment-backed config helpers for runtime code."""

import math
import os


def get_str(key, default=""):
    return os.environ.get(key, default)


def get_bool(key, default=False):
    value = os.environ.get(key)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("true", "1", "yes", "on")


def get_float(key, default):
    try:
        value = float(os.environ.get(key, default))
        return value if math.isfinite(value) else float(default)
    except (TypeError, ValueError):
        return float(default)
