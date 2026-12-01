"""Settings blueprint — GET/POST /settings."""

import logging
import os
import tempfile
import wave
from pathlib import Path
from urllib.parse import quote, quote_plus, urlsplit

import requests as http_requests
from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session, url_for

from src.api.kosync_auth import _is_private_ip
from src.blueprints.helpers import get_container, get_database_service
from src.utils.config_loader import PAIRING_ONLY_SETTINGS, load_settings, validate_timezone
from src.utils.logging_utils import redact_log_secrets, sanitize_exception
from src.utils.secret_settings import SECRET_SETTING_KEYS
from src.version import APP_VERSION, get_update_status

logger = logging.getLogger(__name__)

settings_bp = Blueprint("settings_page", __name__)

URL_SETTING_KEYS = {
    "WHISPER_CPP_URL",
    "ABS_SERVER",
    "GRIMMORY_SERVER",
    "GRIMMORY_2_SERVER",
    "STORYTELLER_API_URL",
    "CWA_SERVER",
    "KOSYNC_SERVER",
    "ABS_WEB_URL",
    "GRIMMORY_WEB_URL",
    "GRIMMORY_2_WEB_URL",
    "STORYTELLER_WEB_URL",
    "CWA_WEB_URL",
    "HARDCOVER_WEB_URL",
    "ABS_WEB_URL_INTERNAL",
    "ABS_WEB_URL_EXTERNAL",
    "STORYTELLER_WEB_URL_INTERNAL",
    "STORYTELLER_WEB_URL_EXTERNAL",
    "GRIMMORY_WEB_URL_INTERNAL",
    "GRIMMORY_WEB_URL_EXTERNAL",
    "GRIMMORY_2_WEB_URL_INTERNAL",
    "GRIMMORY_2_WEB_URL_EXTERNAL",
    "CWA_WEB_URL_INTERNAL",
    "CWA_WEB_URL_EXTERNAL",
    "HARDCOVER_WEB_URL_EXTERNAL",
    "KOSYNC_PUBLIC_URL",
}

BOOL_SETTING_KEYS = [
    "ABS_ENABLED",
    "KOSYNC_USE_PERCENTAGE_FROM_SERVER",
    "SYNC_ABS_EBOOK",
    "XPATH_FALLBACK_TO_PREVIOUS_SEGMENT",
    "KOSYNC_ENABLED",
    "STORYTELLER_ENABLED",
    "STORYTELLER_FORCE_MODE",
    "GRIMMORY_ENABLED",
    "GRIMMORY_2_ENABLED",
    "CWA_ENABLED",
    "HARDCOVER_ENABLED",
    "TELEGRAM_ENABLED",
    "SUGGESTIONS_ENABLED",
    "REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT",
    "INSTANT_SYNC_ENABLED",
    "ABS_SOCKET_ENABLED",
    "BOOKFUSION_ENABLED",
]


TEXT_SETTING_KEYS = {
    "ABS_COLLECTION_NAME", "ABS_LIBRARY_IDS", "ABS_PROGRESS_OFFSET_SECONDS", "ABS_SOCKET_DEBOUNCE_SECONDS",
    "CWA_USERNAME", "DEEPGRAM_MODEL", "FUZZY_MATCH_THRESHOLD", "JOB_MAX_RETRIES", "JOB_RETRY_DELAY_MINS",
    "KOSYNC_HASH_METHOD", "KOSYNC_SERVER_USER", "KOSYNC_USER", "LIBBY_POLL_MINS", "LOG_LEVEL", "SMIL_VALIDATION_THRESHOLD",
    "STORYTELLER_ASSETS_DIR", "STORYTELLER_IMPORT_DETECT_TIMEOUT", "STORYTELLER_IMPORT_DIR",
    "STORYTELLER_POLL_MODE", "STORYTELLER_POLL_SECONDS", "STORYTELLER_USER",
    "SYNC_DELTA_ABS_SECONDS", "SYNC_DELTA_BETWEEN_CLIENTS_PERCENT", "SYNC_DELTA_KOSYNC_PERCENT",
    "SYNC_PERIOD_MINS", "TELEGRAM_CHAT_ID", "TELEGRAM_LOG_LEVEL", "TRANSCRIPTION_PROVIDER", "TZ",
    "WHISPER_COMPUTE_TYPE", "WHISPER_CPP_URL", "WHISPER_DEVICE", "WHISPER_MODEL",
} | {
    f"{prefix}_{field}"
    for prefix in ("GRIMMORY", "GRIMMORY_2")
    for field in ("LABEL", "LIBRARY_ID", "POLL_MODE", "POLL_SECONDS", "SHELF_NAME", "USER")
} | {
    f"{prefix}_HEADER_URL_MODE" for prefix in ("ABS", "STORYTELLER", "GRIMMORY", "GRIMMORY_2", "CWA")
} | URL_SETTING_KEYS | (SECRET_SETTING_KEYS - PAIRING_ONLY_SETTINGS)

CONNECTION_CREDENTIALS = {
    "ABS_SERVER": ("ABS_KEY",),
    "KOSYNC_SERVER": ("KOSYNC_SERVER_KEY", "KOSYNC_KEY"),
    "STORYTELLER_API_URL": ("STORYTELLER_PASSWORD",),
    "GRIMMORY_SERVER": ("GRIMMORY_PASSWORD",),
    "GRIMMORY_2_SERVER": ("GRIMMORY_2_PASSWORD",),
    "CWA_SERVER": ("CWA_PASSWORD",),
}


def dashboard_admin_allowed():
    """Keep direct LAN dashboards usable and require explicit trust for proxies."""
    if _is_secret_request_authorized():
        return True
    if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
        return False
    trusted_proxy = os.environ.get("PAGEKEEPER_TRUST_DASHBOARD_PROXY", "").lower() == "true"
    forwarded = any(name.lower().startswith("x-forwarded-") for name in request.headers.keys())
    forwarded = forwarded or "Forwarded" in request.headers or "X-Real-IP" in request.headers
    origin = request.headers.get("Origin")
    expected_origin = request.host_url.rstrip("/")
    if trusted_proxy and request.headers.get("X-Forwarded-Proto") == "https":
        expected_origin = f"https://{request.host}"
    if origin and origin != expected_origin:
        return False
    return _is_private_ip(request.remote_addr) and (trusted_proxy or not forwarded)


def _is_secret_request_authorized() -> bool:
    """Authorize secret reveal requests via admin session or service token."""
    if bool(session.get("is_admin")):
        return True

    expected_token = os.environ.get("INTERNAL_SERVICE_TOKEN", "").strip()
    provided_token = request.headers.get("X-Internal-Service-Token", "").strip()
    if expected_token and secrets_compare(expected_token, provided_token):
        return True

    return False


def _mask_secret(value: str) -> str:
    """Return a masked secret showing only the last 4 characters."""
    if not value:
        return ""
    tail = value[-4:] if len(value) >= 4 else value
    return f"{'*' * max(0, len(value) - len(tail))}{tail}"


def secrets_compare(a: str, b: str) -> bool:
    """Constant-time secret comparison."""
    import hmac

    return hmac.compare_digest(a, b)


def _normalize_url_value(value: str) -> str:
    clean_value = value.strip()
    if not clean_value:
        return ""
    lower_val = clean_value.lower()
    if not (lower_val.startswith("http://") or lower_val.startswith("https://")):
        return f"http://{clean_value}"
    return clean_value


def _request_payload() -> dict:
    try:
        if request.method == "POST" and request.is_json:
            payload = request.get_json(silent=True)
            return payload if isinstance(payload, dict) else {}
    except RuntimeError:
        pass
    return {}


def _origin(url):
    try:
        parsed = urlsplit(_normalize_url_value(url))
        if not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
            return None
        if parsed.scheme not in {"http", "https"}:
            return None
        default_port = 443 if parsed.scheme == "https" else 80
        return parsed.scheme, parsed.hostname, parsed.port if parsed.port is not None else default_port
    except ValueError:
        return None


def _request_value(key: str, env_key: str, *, secret: bool = False, normalize_url: bool = False,
                   use_saved: bool = True) -> str:
    value = str(_request_payload().get(key, "") or "").strip()
    if use_saved and (key not in _request_payload() or (secret and not value)):
        value = os.environ.get(env_key, "").strip()
    return _normalize_url_value(value) if normalize_url else value


def _connection_credentials(url_key, url_env, *fields):
    url = _request_value(url_key, url_env, normalize_url=True).rstrip("/")
    origin = _origin(url)
    if not origin:
        return "", *("" for _ in fields)
    same_origin = origin == _origin(os.environ.get(url_env, ""))
    values = [_request_value(key, env, secret=True, use_saved=same_origin) for key, env in fields]
    return url, *values


def _reload_client_config(client_getter, label: str):
    try:
        client = client_getter()
        reload_from_env = getattr(client, "reload_from_env", None)
        if callable(reload_from_env):
            reload_from_env()
            logger.info("%s configuration reloaded from environment", label)
    except Exception as e:
        logger.warning("Failed to reload %s configuration: %s", label, e)


def _reload_integration_clients():
    try:
        container = current_app.config.get("container")
        if container is None:
            from src import app_setup

            container = app_setup.container
    except Exception as e:
        logger.warning("Failed to locate DI container for settings reload: %s", e)
        container = None

    if container is not None:
        _reload_client_config(lambda: container.grimmory_client(), "Grimmory")
        if hasattr(container, "grimmory_client_2"):
            _reload_client_config(lambda: container.grimmory_client_2(), "Grimmory 2")
        _reload_client_config(lambda: container.abs_client(), "Audiobookshelf")
        _reload_client_config(lambda: container.hardcover_client(), "Hardcover")
        if hasattr(container, "kosync_client"):
            _reload_client_config(lambda: container.kosync_client(), "KoSync client")

    _reload_client_config(lambda: current_app.config["kosync_service"], "KoSync service")


def _render_settings(*, message=None, is_error=False, form_values=None, timezone_error=None, status=200):
    latest_version, update_available = get_update_status()
    template_values = {}
    if form_values is not None:
        from src.app_template_context import _get_bool, _get_val

        def submitted_get_val(key, default_val=None):
            return form_values.get(key, "") if key in form_values else _get_val(key, default_val)

        def submitted_get_bool(key):
            return key in form_values if key in BOOL_SETTING_KEYS else _get_bool(key)

        template_values = {"get_val": submitted_get_val, "get_bool": submitted_get_bool}

    return (
        render_template(
            "settings.html",
            message=message,
            is_error=is_error,
            timezone_error=timezone_error,
            app_version=APP_VERSION,
            update_available=update_available,
            latest_version=latest_version,
            **template_values,
        ),
        status,
    )


_TRANSCRIPTION_SETTINGS = {
    "TRANSCRIPTION_PROVIDER", "WHISPER_CPP_URL", "WHISPER_MODEL", "WHISPER_DEVICE",
    "WHISPER_COMPUTE_TYPE", "DEEPGRAM_API_KEY", "DEEPGRAM_MODEL",
}


def _transcription_settings(values):
    settings = dict(os.environ)
    for key in _TRANSCRIPTION_SETTINGS:
        if key in values and (key != "DEEPGRAM_API_KEY" or values[key].strip()):
            settings[key] = str(values[key]).strip()
    return settings


def _validate_transcription(settings):
    provider = settings.get("TRANSCRIPTION_PROVIDER", "local")
    if provider == "whispercpp" and not _origin(settings.get("WHISPER_CPP_URL", "")):
        return "Enter the Whisper server's full HTTP or HTTPS transcription endpoint."
    if provider == "deepgram" and not settings.get("DEEPGRAM_API_KEY"):
        return "Enter a Deepgram API key."
    if provider not in {"whispercpp", "deepgram", "local"}:
        return "Choose a supported transcription backend."
    return None


@settings_bp.route("/api/transcription/test", methods=["POST"])
def test_transcription():
    if not dashboard_admin_allowed():
        return jsonify({"success": False, "detail": "Dashboard administrator access required."}), 403
    from src.utils.transcription_providers import LocalWhisperProvider, get_transcription_provider

    values = request.get_json(silent=True)
    if not isinstance(values, dict) or any(not isinstance(value, str) for value in values.values()):
        return jsonify({"success": False, "detail": "Invalid transcription settings."}), 400
    settings = _transcription_settings(values)
    error = _validate_transcription(settings)
    if error:
        return jsonify({"success": False, "detail": error}), 400
    try:
        backend = get_transcription_provider(settings)
        with tempfile.TemporaryDirectory() as directory:
            sample = Path(directory) / "pagekeeper-test.wav"
            with wave.open(str(sample), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(bytes(16000 * 2))
            backend.transcribe(sample)
        name = backend.backend_description() if isinstance(backend, LocalWhisperProvider) else backend.get_name()
    except Exception as exc:
        # A draft key is not in the environment yet, so the log redactor cannot know it.
        detail = sanitize_exception(exc)
        key = settings.get("DEEPGRAM_API_KEY")
        if key:
            for form in sorted({key, quote(key, safe=""), quote_plus(key)}, key=len, reverse=True):
                detail = detail.replace(form, "***")
        logger.warning("Transcription test failed (%s)", detail)
        return jsonify({"success": False, "detail": "The sample failed. Check the selected backend and try again."}), 502
    return jsonify({"success": True, "detail": f"Sample processed by {name}."})


@settings_bp.route("/settings", methods=["GET", "POST"])
def settings():
    """
    Handle the settings page: persist submitted configuration on POST and render the settings UI on GET.

    On POST, updates persistent settings and corresponding environment variables from the submitted form:
    - Updates boolean toggles.
    - Persists text inputs, preserving secret values when left empty.
    - Normalizes URL-like values by ensuring an http:// or https:// prefix when missing.
    After persisting, attempts to apply the updated settings; on success sets a success message in the session, on failure sets an error message and logs the exception. Redirects back to the settings page preserving the active tab.

    On GET, reads any session message and error flag, removes them from the session, and renders the settings template.

    Returns:
    - A redirect response to the settings page when handling POST.
    - A rendered template response for the settings page when handling GET.
    """
    database_service = get_database_service()

    if request.method == "POST":
        if not dashboard_admin_allowed():
            return "Dashboard administrator access required", 403
        for url_key, credentials in CONNECTION_CREDENTIALS.items():
            if url_key not in request.form:
                continue
            posted_url = request.form[url_key].strip()
            posted_origin = _origin(posted_url)
            old_origin = _origin(os.environ.get(url_key, ""))
            if posted_url and not posted_origin:
                return _render_settings(message="Enter a valid HTTP or HTTPS service URL.", is_error=True, status=400)
            if posted_origin and posted_origin != old_origin:
                # A built-in KoSync credential belongs to the local server.
                if url_key == "KOSYNC_SERVER" and posted_origin[1] in {"localhost", "127.0.0.1", "::1"}:
                    continue
                key = credentials[0]
                if any(os.environ.get(name) for name in credentials) and not request.form.get(key, "").strip():
                    return _render_settings(
                        message=f"Re-enter the credential when changing the destination for {url_key}.",
                        is_error=True, status=400,
                    )
        timezone = request.form.get("TZ")
        if timezone is not None and validate_timezone(timezone) is None:
            error = "Invalid timezone. Use an IANA name such as America/New_York."
            return _render_settings(
                message=error,
                is_error=True,
                form_values=request.form,
                timezone_error=error,
                status=400,
            )

        if _TRANSCRIPTION_SETTINGS.intersection(request.form):
            transcription_error = _validate_transcription(_transcription_settings(request.form))
            if transcription_error:
                return _render_settings(message=transcription_error, is_error=True, form_values=request.form, status=400)

        current_settings = database_service.get_all_settings()

        # 1. Handle Boolean Toggles
        for key in BOOL_SETTING_KEYS:
            is_checked = key in request.form
            val_str = str(is_checked).lower()
            database_service.set_setting(key, val_str)
            os.environ[key] = val_str

        # 2. Handle Text Inputs
        for key, value in request.form.items():
            if key not in TEXT_SETTING_KEYS:
                continue

            clean_value = _normalize_url_value(value) if key in URL_SETTING_KEYS else value.strip()

            if not clean_value and key in SECRET_SETTING_KEYS:
                continue  # preserve existing secret

            if clean_value:
                database_service.set_setting(key, clean_value)
                os.environ[key] = clean_value
            elif key in current_settings:
                database_service.set_setting(key, "")
                os.environ[key] = ""

        try:
            load_settings(database_service)
            _reload_integration_clients()

            from src.app_runtime import apply_settings

            apply_settings(current_app._get_current_object())
            session["message"] = "Settings saved successfully."
            session["is_error"] = False
        except Exception as e:
            session["message"] = f"Error applying settings: {e}"
            session["is_error"] = True
            logger.error(f"Error applying settings: {e}")

        active_tab = request.form.get("_active_tab", "general")
        return redirect(url_for("settings_page.settings", tab=active_tab))

    # GET Request
    message = session.pop("message", None)
    is_error = session.pop("is_error", False)

    return _render_settings(message=message, is_error=is_error)


@settings_bp.route("/api/settings/secret/<key>", methods=["GET"])
def get_secret(key):
    """Return a stored secret value (for reveal-on-demand UI)."""
    if not _is_secret_request_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    allowed = {"KOSYNC_KEY", "KOSYNC_SERVER_KEY"}
    if key not in allowed:
        return jsonify({"error": "Not allowed"}), 403

    caller = request.headers.get("X-Forwarded-For", request.remote_addr)
    logger.info(f"AUDIT: Secret requested (key={key}, caller={caller})")

    value = os.environ.get(key, "")
    return jsonify({"value": value, "present": bool(value)})


@settings_bp.route("/api/libby/connect", methods=["POST"])
def libby_connect():
    """Pair Libby. Body {"code": "NNNNNNNN"} pairs a sync-only chip;
    {"token": "<jwt>"} pairs a full-access browser identity token."""
    if not dashboard_admin_allowed():
        return jsonify({"success": False, "detail": "Dashboard administrator access required."}), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"success": False, "detail": "Invalid Libby pairing request."}), 400
    code = str(payload.get("code") or "").strip()
    token = str(payload.get("token") or "").strip()
    if not code and not token:
        return jsonify({"success": False, "detail": "Provide a setup code or an identity token."}), 400
    if code and token:
        return jsonify({"success": False, "detail": "Provide either a setup code or a token, not both."}), 400

    poller = get_container().libby_sync_client()
    client = poller.libby_client

    def pair():
        return client.pair_with_setup_code(code) if code else client.pair_with_identity_token(token)

    try:
        result = poller.refresh_connection(pair)
    except Exception as exc:
        logger.warning("Libby pairing could not be saved (%s)", type(exc).__name__)
        return jsonify({"success": False, "detail": "Could not save the connection. Try again."}), 503
    if not result.get("success"):
        return jsonify({"success": False, "detail": result.get("detail", "Pairing failed.")}), 400
    return jsonify({"success": True, "detail": result.get("detail"), **_libby_status(poller)})


def _libby_status(poller):
    client = poller.libby_client
    return {
        **poller.status(),
        "last_shelf_success": poller.last_shelf_success or client.db.get_setting("LIBBY_LAST_SHELF_SUCCESS"),
        "last_position_success": poller.last_position_success or client.db.get_setting("LIBBY_LAST_POSITION_SUCCESS"),
        "enabled": client.is_configured(),
        "has_setup_code": bool(client.sync_token),
        "has_browser_access": bool(client.identity_token),
    }


@settings_bp.route("/api/libby/status", methods=["GET", "POST"])
def libby_status():
    if not dashboard_admin_allowed():
        return jsonify({"success": False, "detail": "Dashboard administrator access required."}), 403
    poller = get_container().libby_sync_client()
    if request.method == "POST":
        poller.fetch_bulk_state(force=True)
    return jsonify({"success": True, **_libby_status(poller)})


@settings_bp.route("/api/libby/positions/remove", methods=["POST"])
def libby_remove_positions():
    if not dashboard_admin_allowed():
        return jsonify({"success": False, "detail": "Dashboard administrator access required."}), 403
    poller = get_container().libby_sync_client()

    def remove():
        poller.libby_client.remove_position_access()
        return {"success": True}

    poller.refresh_connection(remove)
    return jsonify({"success": True, **_libby_status(poller)})


@settings_bp.route("/api/libby/disconnect", methods=["POST"])
def libby_disconnect():
    if not dashboard_admin_allowed():
        return jsonify({"success": False, "detail": "Dashboard administrator access required."}), 403
    poller = get_container().libby_sync_client()
    client = poller.libby_client

    def disconnect():
        revoked = client.disconnect()
        client.clear_credentials()
        poller.loan_count = None
        result = {"success": True}
        if not revoked:
            result["detail"] = "Disconnected from PageKeeper. Remove PageKeeper’s connection in Libby to revoke remote access."
        return result

    result = poller.refresh_connection(disconnect)
    return jsonify({**result, **_libby_status(poller)})


@settings_bp.route("/api/kosync/test", methods=["POST"])
def test_kosync_connection():
    """Test connection to the configured KoSync server (legacy route)."""
    return test_connection("kosync")


@settings_bp.route("/api/test-connection/<service>", methods=["GET", "POST"])
def test_connection(service):
    """Test connectivity to a configured service. Returns JSON with success/detail."""
    if not dashboard_admin_allowed():
        return jsonify({"success": False, "detail": "Dashboard administrator access required"}), 403
    testers = {
        "abs": _test_abs,
        "kosync": _test_kosync,
        "storyteller": _test_storyteller,
        "grimmory": _test_grimmory,
        "grimmory2": _test_grimmory2,
        "cwa": _test_cwa,
        "hardcover": _test_hardcover,
        "telegram": _test_telegram,
        "bookfusion": _test_bookfusion,
        "bookfusion_upload": _test_bookfusion_upload,
        "libby": _test_libby,
    }
    tester = testers.get(service)
    if not tester:
        return jsonify({"success": False, "detail": "Unknown service"}), 400
    try:
        success, detail = tester()
    except Exception as e:
        logger.warning(f"Connection test for '{service}' failed: {redact_log_secrets(str(e))}")
        success, detail = False, _test_conn_error(e)
    return jsonify({"success": success, "detail": detail})


def _test_conn_error(e: Exception) -> str:
    """Return a user-friendly error string from a request exception."""
    msg = str(e)
    if "ConnectionError" in type(e).__name__ or "connection" in msg.lower():
        return "Connection refused — is the server running?"
    if "Timeout" in type(e).__name__:
        return "Request timed out"
    if "NameResolutionError" in msg or "getaddrinfo" in msg:
        return "Server hostname could not be resolved — check the URL"
    return redact_log_secrets(msg)[:300]


_HTTP_FRIENDLY = {
    401: "Authentication failed — check your username and password",
    403: "Access denied — your account may not have permission",
    404: "Endpoint not found — check the server URL",
    500: "Server returned an internal error",
    502: "Bad gateway — is a reverse proxy misconfigured?",
    503: "Service unavailable — the server may be starting up",
}


def _http_error(status_code: int) -> str:
    """Return a user-friendly message for an HTTP error status."""
    friendly = _HTTP_FRIENDLY.get(status_code)
    if friendly:
        return f"{friendly} (HTTP {status_code})"
    return f"Unexpected response (HTTP {status_code})"


def _test_abs() -> tuple[bool, str]:
    url, token = _connection_credentials("server", "ABS_SERVER", ("token", "ABS_KEY"))
    if not url or not token:
        return False, "Server URL or API token not configured"
    resp = http_requests.get(
        f"{url}/api/me",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
        allow_redirects=False,
    )
    if resp.status_code == 200:
        username = resp.json().get("username", "unknown")
        return True, f"Connected as {username}"
    return False, _http_error(resp.status_code)


def _test_kosync() -> tuple[bool, str]:
    url, user, key = _connection_credentials(
        "server", "KOSYNC_SERVER", ("user", "KOSYNC_SERVER_USER"), ("key", "KOSYNC_SERVER_KEY")
    )
    origin = _origin(url)
    if origin and origin == _origin(os.environ.get("KOSYNC_SERVER", "")):
        user = user or os.environ.get("KOSYNC_USER", "")
        key = key or os.environ.get("KOSYNC_KEY", "")
    if not url or not user or not key:
        return False, "Server URL and credentials are required"

    headers = {}
    if key:
        from src.utils.kosync_headers import hash_kosync_key, kosync_auth_headers

        headers = kosync_auth_headers(user, hash_kosync_key(key))
    try:
        resp = http_requests.get(f"{url}/healthcheck", timeout=5, headers=headers, allow_redirects=False)
        if resp.status_code == 200:
            return True, "Connected"
        fallback = http_requests.get(f"{url}/syncs/progress/test-connection", timeout=5, headers=headers, allow_redirects=False)
        if fallback.status_code == 200:
            return True, "Connected"
        return False, _http_error(fallback.status_code)
    except Exception as e:
        return False, _test_conn_error(e)


def _test_storyteller() -> tuple[bool, str]:
    url, user, pw = _connection_credentials(
        "api_url", "STORYTELLER_API_URL", ("user", "STORYTELLER_USER"), ("password", "STORYTELLER_PASSWORD")
    )
    if not url or not user or not pw:
        return False, "API URL or credentials not configured"
    resp = http_requests.post(
        f"{url}/api/token",
        data={"username": user, "password": pw},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
        allow_redirects=False,
    )
    if resp.status_code == 200:
        return True, "Authenticated"
    return False, _http_error(resp.status_code)


def _test_grimmory() -> tuple[bool, str]:
    return _test_grimmory_instance("GRIMMORY")


def _test_grimmory2() -> tuple[bool, str]:
    return _test_grimmory_instance("GRIMMORY_2")


def _test_grimmory_instance(prefix: str) -> tuple[bool, str]:
    url, user, pw = _connection_credentials(
        "server", f"{prefix}_SERVER", ("user", f"{prefix}_USER"), ("password", f"{prefix}_PASSWORD")
    )
    if not url or not user or not pw:
        return False, "Server URL or credentials not configured"
    resp = http_requests.post(
        f"{url}/api/v1/auth/login",
        json={"username": user, "password": pw},
        timeout=10,
        allow_redirects=False,
    )
    if resp.status_code == 200:
        return True, "Authenticated"
    return False, _http_error(resp.status_code)


def _test_cwa() -> tuple[bool, str]:
    url, user, pw = _connection_credentials(
        "server", "CWA_SERVER", ("user", "CWA_USERNAME"), ("password", "CWA_PASSWORD")
    )
    if not url or not user or not pw:
        return False, "Server URL or credentials not configured"
    resp = http_requests.get(
        f"{url}/opds",
        auth=(user, pw),
        timeout=10,
        allow_redirects=False,
    )
    # CWA redirects to login page on auth failure
    if resp.status_code == 200 and "login" not in resp.text[:500].lower():
        return True, "Connected"
    if resp.status_code in (301, 302):
        return False, "Redirected to login — check credentials"
    return False, _http_error(resp.status_code)


def _test_hardcover() -> tuple[bool, str]:
    token = _request_value("token", "HARDCOVER_TOKEN", secret=True)
    if not token:
        return False, "API token not configured"
    resp = http_requests.post(
        "https://api.hardcover.app/v1/graphql",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json={"query": "{ me { id username } }"},
        timeout=10,
        allow_redirects=False,
    )
    if resp.status_code == 200:
        data = resp.json()
        if data.get("errors"):
            err_msg = redact_log_secrets(data["errors"][0].get("message", "Unknown GraphQL error"))
            return False, f"GraphQL error: {err_msg}"
        me = data.get("data", {}).get("me")
        if isinstance(me, list):
            me = me[0] if me else {}
        elif not isinstance(me, dict):
            me = {}
        if not isinstance(me, dict) or not me.get("id"):
            return False, "Authentication succeeded but user data is missing"
        username = me.get("username", "unknown")
        return True, f"Connected as {username}"
    return False, _http_error(resp.status_code)


def _test_telegram() -> tuple[bool, str]:
    token = _request_value("bot_token", "TELEGRAM_BOT_TOKEN", secret=True)
    chat_id = _request_value("chat_id", "TELEGRAM_CHAT_ID")
    if not token:
        return False, "Bot token not configured"
    if not chat_id:
        return False, "Chat ID not configured"

    me_resp = http_requests.get(
        f"https://api.telegram.org/bot{token}/getMe",
        timeout=10,
        allow_redirects=False,
    )
    if me_resp.status_code != 200:
        return False, _http_error(me_resp.status_code)

    data = me_resp.json()
    bot_name = data.get("result", {}).get("first_name", "Bot")

    send_resp = http_requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={
            "chat_id": chat_id,
            "text": "PageKeeper test message: Telegram notifications are configured correctly.",
        },
        timeout=10,
        allow_redirects=False,
    )
    if send_resp.status_code == 200:
        return True, f"Test message sent via {bot_name}"

    try:
        description = send_resp.json().get("description", "")
    except Exception:
        description = ""
    if description:
        return False, redact_log_secrets(description)
    return False, _http_error(send_resp.status_code)


def _test_bookfusion() -> tuple[bool, str]:
    container = get_container()
    client = container.bookfusion_client()
    return client.check_connection(api_key_override=_request_value("api_key", "BOOKFUSION_API_KEY", secret=True))


def _test_bookfusion_upload() -> tuple[bool, str]:
    container = get_container()
    client = container.bookfusion_client()
    return client.check_upload_connection(
        api_key_override=_request_value("api_key", "BOOKFUSION_UPLOAD_API_KEY", secret=True)
    )


def _test_libby() -> tuple[bool, str]:
    poller = get_container().libby_sync_client()
    client = poller.libby_client
    if not client.active_sync_token:
        return False, "Not paired — connect with a setup code first"
    if poller.check_connection():
        state = client.get_sync_state() or {}
        cards = len(state.get("cards") or [])
        return True, f"Connected ({cards} card(s))"
    return False, "Shelf access check failed. Check your connection or pair with a fresh code."
