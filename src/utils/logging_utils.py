import logging
import os
import re
import time
import traceback
from datetime import datetime
from functools import wraps
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, quote_plus

from src.utils.secret_settings import SECRET_SETTING_KEYS

logger = logging.getLogger(__name__)


class MemoryLogHandler(logging.Handler):
    """Log handler that keeps logs in memory for real-time streaming."""

    def __init__(self, maxlen=1000):
        super().__init__()
        self.logs = []
        self.maxlen = maxlen

    def emit(self, record):
        try:
            log_entry = {
                "timestamp": datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S"),
                "level": record.levelname,
                "message": record.getMessage(),
                "module": record.name,
            }
            self.logs.append(log_entry)
            # Keep only the most recent logs
            if len(self.logs) > self.maxlen:
                self.logs.pop(0)
        except Exception as e:
            # Use sys.stderr to avoid infinite recursion in the log handler
            import sys

            print(f"MemoryLogHandler.emit failed: {e}", file=sys.stderr)

    def get_recent_logs(self, count=100):
        """Get the most recent logs up to specified count."""
        return self.logs[-count:] if len(self.logs) > count else self.logs.copy()


def setup_file_logging():
    """Setup file logging handler."""
    DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
    if not DATA_DIR.exists():
        logger.warning("Not setting up file logging because missing data dir")
        return ""

    LOG_DIR = DATA_DIR / "logs"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    LOG_PATH = LOG_DIR / "unified_app.log"
    log_level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)

    file_handler = RotatingFileHandler(str(LOG_PATH), maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    file_handler.setLevel(log_level)
    file_handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s - %(name)s: %(message)s"))

    # Attach to the root logger so all module loggers go to the same file
    root_logger = logging.getLogger()
    root_logger.addHandler(file_handler)

    return LOG_PATH


def setup_console_logging():
    """Setup console logging handler."""
    console_handler = logging.StreamHandler()
    # Use LOG_LEVEL env variable or fallback to INFO
    log_level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    console_handler.setLevel(log_level)
    console_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))

    # Add to root logger
    root_logger = logging.getLogger()
    root_logger.addHandler(console_handler)

    # Set root logger to DEBUG so all messages reach handlers, let handlers filter individually
    root_logger.setLevel(logging.DEBUG)

    # Prevent Werkzeug from propagating its logs up to the root logger (avoids duplicate access lines)
    werkzeug_logger = logging.getLogger("werkzeug")
    werkzeug_logger.propagate = False
    werkzeug_logger.setLevel(logging.WARNING)

    # Mark that we've already configured logging to prevent basicConfig from running
    root_logger._configured = True


def setup_memory_logging():
    """Setup memory log handler to capture logs from all modules."""
    # Create and configure memory log handler
    memory_handler = MemoryLogHandler()
    memory_handler.setLevel(logging.DEBUG)

    # Add to root logger to capture all logs from all modules
    root_logger = logging.getLogger()
    root_logger.addHandler(memory_handler)

    return memory_handler


_SENSITIVE_QUERY = re.compile(
    r"([?&](?:[^=&#\s]*(?:token|key|auth|password|signature)[^=&#\s]*|sig)=)[^&#\s\"'<>]+",
    re.IGNORECASE,
)
_URL_USERINFO = re.compile(r"(https?://)[^/\s@]+@", re.IGNORECASE)
_SECRET_ENV_VARS = SECRET_SETTING_KEYS | {"INTERNAL_SERVICE_TOKEN", "FLASK_SECRET_KEY", "PAGEKEEPER_SETTINGS_ENCRYPTION_KEY"}


def redact_log_secrets(message: str) -> str:
    """Redact URL credentials and known secret values, including URL encodings."""
    message = _SENSITIVE_QUERY.sub(r"\1***", message)
    message = _URL_USERINFO.sub(r"\1***@", message)
    secrets = set()
    for key in _SECRET_ENV_VARS:
        value = os.environ.get(key)
        if value:
            secrets.update((value, quote(value, safe=""), quote_plus(value)))
    for secret in sorted(secrets, key=len, reverse=True):
        message = message.replace(secret, "***")
    return message


def install_log_redaction():
    previous_factory = logging.getLogRecordFactory()

    def redacting_factory(*args, **kwargs):
        record = previous_factory(*args, **kwargs)
        record.msg = redact_log_secrets(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = redact_log_secrets("".join(traceback.format_exception(*record.exc_info)).rstrip())
            record.exc_info = None
        if record.stack_info:
            record.stack_info = redact_log_secrets(record.stack_info)
        return record

    logging.setLogRecordFactory(redacting_factory)


def sanitize_exception(exc: Exception) -> str:
    return redact_log_secrets(f"{type(exc).__name__}: {exc}")


def sanitize_log_data(data):
    """Truncate long strings to "First 50... [truncated] ...Last 50"."""
    if data is None:
        return ""
    try:
        s = str(data)
    except Exception:
        return "[unrepresentable]"
    s = redact_log_secrets(s)
    if len(s) <= 100:
        return s
    return f"{s[:50]}... [truncated] ...{s[-50:]}"


def time_execution(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        start = time.time()
        result = func(*args, **kwargs)
        end = time.time()
        ms = int((end - start) * 1000)
        try:
            logger.info(f"[{func.__name__}] took {ms}ms")
        except Exception as e:
            import sys

            print(f"time_execution logging failed for {func.__name__}: {e}", file=sys.stderr)
        return result

    return wrapper


# Global instances - initialize when module is imported (BEFORE main.py)
install_log_redaction()
LOG_PATH = setup_file_logging()  # Setup file logging first
setup_console_logging()  # Setup console logging second
memory_log_handler = setup_memory_logging()  # Then memory logging
