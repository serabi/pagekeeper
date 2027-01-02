"""Send the selected library edition or a paired EPUB to BookFusion."""

import hashlib
import re

from src.db.models import BookfusionBook
from src.services.grimmory_library import grimmory_sources, unique_grimmory_epub
from src.services.library_browser import LibraryError, fetch_edition, get_library_sources
from src.utils import epub_resolver
from src.utils.managed_epub import MISSING_EPUB, managed_digest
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


def upload_paired_book(container, book, filename, content):
    """Link catalog metadata for highlights. A reader progress link needs separate confirmation."""
    title, authors = book.title or "", book.author or ""
    result = container.bookfusion_client().upload_book(filename, content, title, authors)
    if not result or not result.get("id"):
        raise LibraryError("BookFusion could not confirm the upload.")
    db = container.database_service()
    already_linked = bool(db.get_bookfusion_book_by_book_id(book.id))
    if not already_linked or book.calibre_source_id:
        saved = db.save_bookfusion_book(
            BookfusionBook(
                bookfusion_id=str(result["id"]),
                title=title,
                authors=authors,
                filename=filename,
                matched_book_id=book.id,
            )
        )
        if saved is None:
            raise LibraryError("This EPUB is already linked to a different PageKeeper book.", 409)
    return result, already_linked


def paired_epub(container, book, filename):
    """Honor saved file identities before considering legacy filename matches."""
    if managed_digest(filename):
        return _local_epub(container, filename)

    db = container.database_service()
    doc_id = book.kosync_doc_id
    source_id = None
    if isinstance(doc_id, str) and doc_id:
        source_id = db.get_grimmory_sources_by_book([book.id]).get(book.id)

    if source_id:
        instance = source_id.partition(":")[0]
        source = next((s for s in grimmory_sources(container) if s.client.instance_id == instance), None)
        if not source:
            raise LibraryError("Reconnect the paired Grimmory library or choose the EPUB in Library Browser.", 409)
        content = fetch_edition(source, source_id, filename)[1]
    else:
        content = _local_epub(container, filename)
        if content is None:
            content = unique_grimmory_epub(container, filename)
    link = db.get_bookfusion_progress_link(book.id)
    if link and link.ebook_filename == filename:
        if hashlib.sha256(content).hexdigest() != link.ebook_sha256:
            raise LibraryError("The EPUB has changed. Review the linked BookFusion edition before sending.", 409)
        return content

    # A manually linked KOReader ID may describe a different copy on the device.
    if (
        isinstance(doc_id, str)
        and re.fullmatch(r"[0-9a-fA-F]{32}", doc_id)
        and (source_id or _indexed_file(db, book, filename))
    ):
        parser = container.ebook_parser()
        if parser.hash_method == "content" and parser.get_kosync_id_from_bytes(filename, content) != doc_id.lower():
            raise LibraryError("This file does not match the paired EPUB. Check the edition in Library Browser.", 409)
    return content


def _indexed_file(db, book, filename):
    doc = db.get_kosync_document(book.kosync_doc_id)
    return doc and doc.source == "filesystem" and doc.filename == filename and doc.linked_book_id in (None, book.id)


def _local_epub(container, filename):
    books_dir = container.config.get("BOOKS_DIR") or container.books_dir()
    cache_dir = container.config.get("EPUB_CACHE_DIR") or container.epub_cache_dir()
    try:
        path = epub_resolver.get_local_epub(filename, books_dir, cache_dir, require_unique=True)
        if path:
            if not any(is_safe_path_within(path, root) for root in (books_dir, cache_dir)):
                raise LibraryError("Could not locate ebook file", 500)
            return path.read_bytes()
    except ValueError:
        raise LibraryError("Multiple local EPUBs have this name. Choose the edition in Library Browser.", 409) from None
    except OSError:
        if managed_digest(filename):
            raise LibraryError(MISSING_EPUB, 409) from None
        raise LibraryError("Failed to read ebook file", 500) from None

    return None
