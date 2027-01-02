"""Names shared by Grimmory settings, library results and reading progress."""

import os

from src.utils.runtime_config import get_bool

GRIMMORY_SERVERS = (
    ("default", "GRIMMORY", "grimmory", "Main Library"),
    ("2", "GRIMMORY_2", "grimmory2", "Additional Library"),
)


def grimmory_enabled(prefix):
    return get_bool(f"{prefix}_ENABLED", default=bool(os.getenv(f"{prefix}_SERVER")))


def grimmory_custom_label(prefix):
    saved = os.getenv(f"{prefix}_LABEL", "").strip()
    legacy_default = "Grimmory 2" if prefix == "GRIMMORY_2" else "Grimmory"
    return "" if saved == legacy_default else saved


def grimmory_label(instance_id, *, settings=False):
    _, prefix, _, default = GRIMMORY_SERVERS[1 if instance_id == "2" else 0]
    saved = grimmory_custom_label(prefix)
    if saved:
        return saved
    if settings or (grimmory_enabled("GRIMMORY") and grimmory_enabled("GRIMMORY_2")):
        return default
    return "Grimmory"


def grimmory_cover_proxy_prefix(server_id):
    """Return the cover-proxy URL path prefix for a Grimmory instance."""
    if server_id == "2":
        return "/api/cover-proxy/grimmory2"
    return "/api/cover-proxy/grimmory"
