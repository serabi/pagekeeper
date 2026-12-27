# pyright: reportMissingImports=false

import logging
import os
import signal
from functools import partial

from flask import Flask

from src import app_setup as _app_setup
from src.app_runtime import (
    apply_settings,
    get_or_create_secret_key,
    get_runtime_state,
    handle_exit_signal,
    reconcile_socket_listener,
    reconfigure_logging,
    start_runtime_services,
)
from src.app_setup import setup_dependencies as _setup_dependencies
from src.app_template_context import inject_global_vars
from src.blueprints import register_blueprints
from src.blueprints.helpers import safe_folder_name
from src.blueprints.matching_bp import auto_link_exact_matches
from src.utils.markdown import render_markdown_markup, sanitize_html

logger = logging.getLogger(__name__)
SYNC_PERIOD_MINS = _app_setup.SYNC_PERIOD_MINS

__all__ = [
    "SYNC_PERIOD_MINS",
    "apply_settings",
    "container",
    "create_app",
    "database_service",
    "manager",
    "setup_dependencies",
]


# Backward-compatible exports for tests and existing callers
_reconfigure_logging = reconfigure_logging
_reconcile_socket_listener = reconcile_socket_listener


def setup_dependencies(app, test_container=None):
    """Initialize app dependencies and expose runtime globals for legacy callers/tests."""
    return _setup_dependencies(
        app,
        test_container=test_container,
        logging_reconfigure=reconfigure_logging,
    )


def __getattr__(name):
    if name in {"container", "manager", "database_service", "SYNC_PERIOD_MINS"}:
        return getattr(_app_setup, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# --- Application Factory ---
def create_app(test_container=None):
    static_dir = os.environ.get("STATIC_DIR", "/app/static")
    template_dir = os.environ.get("TEMPLATE_DIR", "/app/templates")
    app = Flask(__name__, static_folder=static_dir, static_url_path="/static", template_folder=template_dir)
    app.secret_key = get_or_create_secret_key()
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_HTTPONLY"] = True

    setup_dependencies(app, test_container=test_container)

    app.context_processor(inject_global_vars)
    app.jinja_env.globals["safe_folder_name"] = safe_folder_name
    app.jinja_env.filters["sanitize_html"] = sanitize_html
    app.jinja_env.filters["markdown"] = render_markdown_markup

    register_blueprints(app)
    app.config["sync_manager"].suggestion_service.auto_link = partial(auto_link_exact_matches, app)

    @app.after_request
    def set_security_headers(response):
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    return app, app.config["container"]


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, handle_exit_signal)
    signal.signal(signal.SIGINT, handle_exit_signal)

    app, _ = create_app()
    container, manager, database_service, _ = get_runtime_state(app)

    start_runtime_services(app, container, database_service, manager)

    logger.info("Web interface starting on port 4477")
    app.run(host="0.0.0.0", port=4477, debug=False)
