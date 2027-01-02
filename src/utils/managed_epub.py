"""Immutable, content-addressed EPUBs selected for tracking and alignment."""

import hashlib
import os
import re
import tempfile
from pathlib import Path
from threading import RLock

from werkzeug.security import safe_join

from src.utils.path_utils import is_safe_path_within

_MANAGED = re.compile(r"pk-(?:calibre|storyteller)-([a-f0-9]{64})\.epub")
cache_lock = RLock()
MISSING_EPUB = "The saved EPUB is missing or changed. Select it again in the Library Browser."
REVIEW_EPUB = "Review the saved Calibre EPUB in Library Browser first."


def is_calibre_book(book):
    return isinstance(getattr(book, "calibre_source_id", None), str)


def managed_digest(filename):
    match = _MANAGED.fullmatch(filename) if isinstance(filename, str) else None
    return match[1] if match else None


def managed_path(cache_dir, filename):
    expected = managed_digest(filename)
    if not expected:
        raise FileNotFoundError(MISSING_EPUB)
    path = Path(cache_dir) / filename
    if not path.is_symlink() and path.is_file() and is_safe_path_within(path, cache_dir):
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == expected:
                return path
    raise FileNotFoundError(MISSING_EPUB)


def managed_filename(content, *, source="calibre"):
    if source not in ("calibre", "storyteller"):
        raise ValueError("Unknown EPUB source")
    return f"pk-{source}-{hashlib.sha256(content).hexdigest()}.epub"


def save_managed_epub(cache_dir, content, *, source="calibre"):
    """Publish complete files only. The caller holds cache_lock through the database commit."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    filename = managed_filename(content, source=source)
    try:
        managed_path(cache_dir, filename)
        return
    except FileNotFoundError:
        pass
    destination = safe_join(str(cache_dir), filename)
    if destination is None:
        raise ValueError("Invalid EPUB cache path.")
    with tempfile.NamedTemporaryFile(dir=cache_dir, delete=False) as stream:
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(stream.name, destination)
        finally:
            Path(stream.name).unlink(missing_ok=True)
