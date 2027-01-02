"""Send an explicit selection to BookFusion without creating a reading record."""

from src.services.grimmory_library import unique_grimmory_epub
from src.services.library_browser import LibraryError, fetch_edition, get_library_sources
from src.utils.epub_resolver import get_local_epub
from src.utils.path_utils import is_safe_path_within


def send_edition(container, source_key, edition_id, filename):
    uploader = container.bookfusion_client()
    if not uploader.upload_api_key:
        raise LibraryError("Enable BookFusion and save an upload key first.", 409)
    source = next((item for item in get_library_sources(container) if item.key == source_key), None)
    if not source:
        raise LibraryError("This library is unavailable. Select a connected library.", 409)
    edition, content = fetch_edition(source, edition_id, filename)
    result = uploader.upload_book(edition.filename, content, edition.title, edition.authors)
    if not result or not result.get("id"):
        raise LibraryError("BookFusion could not confirm this upload. Check your upload key and try again.")
    return "already_present" if result.get("already_present") else "sent"


def paired_epub(container, filename):
    """Use the paired local file, or one exact match across all configured libraries."""
    books_dir = container.config.get("BOOKS_DIR") or container.books_dir()
    cache_dir = container.config.get("EPUB_CACHE_DIR") or container.epub_cache_dir()
    try:
        path = get_local_epub(filename, books_dir, cache_dir, require_unique=True)
        if path:
            if not any(is_safe_path_within(path, root) for root in (books_dir, cache_dir)):
                raise LibraryError("Could not locate ebook file", 500)
            return path.read_bytes()
    except ValueError:
        raise LibraryError("Multiple local EPUBs have this name. Choose the edition in Library Browser.", 409) from None
    except OSError:
        raise LibraryError("Failed to read ebook file", 500) from None

    return unique_grimmory_epub(container, filename)
