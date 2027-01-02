import glob
import logging
import os
import tempfile
from pathlib import Path

from src.utils.logging_utils import sanitize_log_data
from src.utils.managed_epub import managed_digest, managed_path
from src.utils.path_utils import is_safe_path_within, sanitize_filename

logger = logging.getLogger(__name__)


def get_local_epub(ebook_filename, books_dir, epub_cache_dir, grimmory_client=None, *, require_unique=False):
    """
    Get local path to EPUB file, downloading from Grimmory if necessary.

    Args:
        ebook_filename: The filename to look for
        books_dir: Base directory to search for books on filesystem
        epub_cache_dir: Directory for cached EPUB downloads
        grimmory_client: Grimmory API client to try downloading from
        require_unique: Require one unambiguous file across the filesystem and cache
    """
    books_search_dir = Path(books_dir) if books_dir else Path("/books")
    epub_cache_dir = Path(epub_cache_dir) if epub_cache_dir else Path("/tmp/epub_cache")

    # Reject filenames with path traversal components
    if sanitize_filename(ebook_filename) != ebook_filename:
        logger.error(f"Invalid ebook filename rejected: {sanitize_log_data(ebook_filename)}")
        return None

    if managed_digest(ebook_filename):
        return managed_path(epub_cache_dir, ebook_filename)

    # First, try to find on filesystem
    escaped_filename = glob.escape(ebook_filename)
    resolved_search_dir = books_search_dir.resolve()
    filesystem_matches = list(books_search_dir.glob(f"**/{escaped_filename}"))
    safe_matches = [
        path for path in filesystem_matches if path.is_file() and is_safe_path_within(path, resolved_search_dir)
    ]
    cached_path = epub_cache_dir / ebook_filename
    if require_unique:
        candidates = {path.resolve() for path in safe_matches}
        if cached_path.is_file() and is_safe_path_within(cached_path, epub_cache_dir):
            candidates.add(cached_path.resolve())
        if len(candidates) > 1:
            raise ValueError("Ambiguous EPUB filename")
        if candidates:
            return candidates.pop()
        if not grimmory_client:
            return None
    if safe_matches:
        logger.info("Found EPUB on filesystem: %s", safe_matches[0])
        return safe_matches[0]
    if filesystem_matches:
        logger.warning("EPUB matches found but all outside search directory, skipping")

    # Check persistent EPUB cache
    epub_cache_dir.mkdir(parents=True, exist_ok=True)
    cache_root = epub_cache_dir.resolve()
    # Prevent path traversal via untrusted filenames (e.g., ../../etc/passwd)
    if not is_safe_path_within(cached_path, cache_root):
        logger.error(f"Invalid filename detected: {sanitize_log_data(ebook_filename)}")
        return None
    if cached_path.exists():
        logger.info(f"Found EPUB in cache: '{cached_path}'")
        return cached_path

    # Try to download from Grimmory API
    if hasattr(grimmory_client, "is_configured") and grimmory_client.is_configured():
        book = grimmory_client.find_book_by_filename(ebook_filename)
        if book:
            logger.info(f"Downloading EPUB from Grimmory: {sanitize_log_data(ebook_filename)}")
            if not hasattr(grimmory_client, "download_book"):
                logger.error("Grimmory client missing download_book method")
            else:
                book_id = book.get("id")
                if not book_id:
                    logger.warning("Grimmory returned book without ID")
                else:
                    file_id = book.get("bookFileId") if book.get("isPrimary") is False else None
                    content = (
                        grimmory_client.download_book(book_id, file_id=file_id)
                        if file_id is not None
                        else grimmory_client.download_book(book_id)
                    )
                    if content:
                        cached_path.parent.mkdir(parents=True, exist_ok=True)
                        tmp_fd, tmp_path = tempfile.mkstemp(dir=cached_path.parent, suffix=".tmp")
                        try:
                            with os.fdopen(tmp_fd, "wb") as f:
                                f.write(content)
                                f.flush()
                                os.fsync(f.fileno())
                            os.replace(tmp_path, cached_path)
                        except BaseException:
                            os.unlink(tmp_path)
                            raise
                        logger.info(f"Downloaded EPUB to cache: '{cached_path}'")
                        return cached_path

                    logger.error("Failed to download EPUB content from Grimmory")

    if not filesystem_matches and not (hasattr(grimmory_client, "is_configured") and grimmory_client.is_configured()):
        logger.error("EPUB not found on filesystem and Grimmory not configured")

    return None
