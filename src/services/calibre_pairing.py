"""Retain the selected Calibre file and its reading record independently of uploads."""

import hashlib
import logging
from dataclasses import dataclass

from sqlalchemy import or_, text
from sqlalchemy.exc import IntegrityError

from src.db.book_repository import BookRepository
from src.db.kosync_repository import KoSyncRepository
from src.db.models import Book, BookAlignment, BookFusionProgressLink, Job, KosyncDocument, State
from src.services.calibre_library import CalibreLibrary
from src.services.library_browser import LibraryEdition, LibraryError, fetch_edition
from src.utils.managed_epub import (
    MISSING_EPUB,
    cache_lock,
    managed_digest,
    managed_filename,
    managed_path,
    save_managed_epub,
)
from src.utils.runtime_config import get_bool

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Audiobook:
    id: str
    title: str
    duration: float
    author: str = ""
    narrator: str = ""


class EditionChange(LibraryError):
    def __init__(self, book, filename, confirmation):
        super().__init__("The Calibre EPUB has changed.", 409)
        self.review = {
            "book_id": book.id,
            "title": book.title,
            "saved_digest": managed_digest(book.ebook_filename)[:12],
            "new_digest": managed_digest(filename)[:12],
            "confirmation": confirmation,
            "audio": bool(book.abs_id),
        }


def _invalidate_positions(session, book, *, replaced):
    session.query(BookFusionProgressLink).filter_by(book_id=book.id).delete()
    clients = ["bookfusion"]
    if replaced:
        clients.append("kosync")
        session.query(KosyncDocument).filter_by(linked_book_id=book.id, document_hash=book.kosync_doc_id).update(
            {"linked_book_id": None, "linked_abs_id": None}
        )
    session.query(State).filter(State.book_id == book.id, State.client_name.in_(clients)).delete()
    session.query(BookAlignment).filter_by(book_id=book.id).delete()
    session.query(Job).filter_by(book_id=book.id).delete()
    book.transcript_file = None


def _save_selection(session, edition, filename, ko_id, audio, confirmation, expected_id):
    # Reserve the SQLite writer before checking ownership, including on the first import.
    session.execute(text("BEGIN IMMEDIATE"))
    item = session.query(Book).filter_by(calibre_source_id=edition.source_item_id).one_or_none()
    audio_book = session.query(Book).filter_by(abs_id=audio.id).one_or_none() if audio else None
    if item and audio_book and item.id != audio_book.id:
        raise LibraryError("These editions belong to separate entries. Review the existing books before pairing.", 409)
    book = item or audio_book
    if expected_id is not None and (not book or book.id != expected_id):
        raise LibraryError("The selected PageKeeper book changed. Open it again.", 409)
    if item and audio and item.abs_id and item.abs_id != audio.id:
        raise LibraryError("This Calibre book is already paired with another audiobook.", 409)
    if (
        audio_book
        and not item
        and (audio_book.ebook_filename or audio_book.kosync_doc_id or audio_book.storyteller_uuid)
    ):
        raise LibraryError("This audiobook already has an ebook. Check its current pairing first.", 409)
    if item and not managed_digest(item.ebook_filename):
        raise LibraryError("This book now uses another ebook. Check the current pairing first.", 409)

    replaced = item is not None and item.ebook_filename != filename
    adding_audio = audio and item and not item.abs_id
    if book and (replaced or adding_audio or not item):
        if book.status in ("processing", "pending", "failed_retry_later"):
            raise LibraryError("Wait for alignment to finish or stop the job before changing this pairing.", 409)
        if book.status in ("paused", "dnf", "completed") and (book.abs_id or audio):
            raise LibraryError("Resume this book before starting a new alignment.", 409)

    if replaced:
        revision = f"{item.id}:{item.ebook_filename}:{filename}:{item.abs_id}:{audio.id if audio else ''}"
        review = hashlib.sha256(revision.encode()).hexdigest()
        if confirmation != review:
            raise EditionChange(item, filename, review)
    elif confirmation and not (item and item.ebook_filename == filename):
        raise LibraryError("This pairing changed. Review the book again.", 409)

    if item and not replaced and not adding_audio:
        return item

    if item and not replaced:
        ko_id = item.kosync_doc_id or ko_id
    owners = session.query(Book).filter(or_(Book.kosync_doc_id == ko_id, Book.ebook_filename == filename)).all()
    document = session.get(KosyncDocument, ko_id)
    if any(owner != book for owner in owners) or (
        document and document.linked_book_id and (not book or document.linked_book_id != book.id)
    ):
        raise LibraryError("This EPUB is already attached to another PageKeeper book.", 409)
    if replaced and item.kosync_doc_id == ko_id and document and (document.progress or document.percentage):
        raise LibraryError("Both editions share a KOReader identifier with saved progress. Keep the current copy.", 409)

    if not book:
        book = Book(title=edition.title, author=edition.authors, sync_mode="ebook_only")
        session.add(book)
        session.flush()
    elif replaced or adding_audio:
        _invalidate_positions(session, book, replaced=replaced)

    book.calibre_source_id = edition.source_item_id
    book.calibre_filename = edition.filename
    book.title = book.title or edition.title
    book.author = book.author or edition.authors or (audio.author if audio else None)
    book.ebook_filename = filename
    book.kosync_doc_id = ko_id
    if audio:
        if not book.abs_id:
            BookRepository.assign_audiobook_in_session(session, book, audio.id)
        book.duration = audio.duration
        book.sync_mode = "audiobook"
    if book.abs_id:
        book.status = "pending"
    KoSyncRepository.ensure_book_kosync_document_in_session(session, book)
    return book


def _retain(container, edition, content, audio, confirmation=None, expected_id=None):
    filename = managed_filename(content)
    ko_id = container.ebook_parser().get_kosync_id_from_bytes(edition.filename, content)
    if not ko_id:
        raise LibraryError("Could not identify this EPUB.", 409)
    database = container.database_service()
    try:
        with container.sync_manager().pause_for_pairing() as ready:
            if not ready:
                raise LibraryError("A sync is still running. Try again when it finishes.", 409)
            with container.bookfusion_reader().lock, cache_lock, database.db_manager.SessionLocal.begin() as session:
                book = _save_selection(session, edition, filename, ko_id, audio, confirmation, expected_id)
                save_managed_epub(container.epub_cache_dir(), content)
                session.flush()
                session.expunge(book)
    except IntegrityError:
        raise LibraryError("This book was paired by another request. Refresh the library.", 409) from None
    except OSError:
        raise LibraryError("Could not save the EPUB. Check PageKeeper’s data directory and free space.") from None

    try:
        for source, source_id in (("kosync", book.kosync_doc_id), ("abs", book.abs_id)):
            if source_id:
                database.resolve_suggestion(source_id, source=source)
                database.resolve_detected_book(source_id, source=source)
    except Exception:
        logger.exception("Could not resolve suggestions for saved book %s", book.id)
    return book


def save_selection(container, edition_id, filename, audio=None, *, confirmation=None, expected_id=None):
    if not get_bool("CALIBRE_ENABLED"):
        raise LibraryError("Connect Calibre in Settings first.", 409)
    edition, content = fetch_edition(CalibreLibrary(), edition_id, filename, for_reading=True)
    book = _retain(container, edition, content, audio, confirmation, expected_id)
    return book, content


def attach_saved_ebook(container, book, audio):
    """An ebook-only record can gain audio even when the Calibre server is offline."""
    try:
        path = managed_path(container.epub_cache_dir(), book.ebook_filename)
        content = path.read_bytes()
    except OSError:
        raise LibraryError(MISSING_EPUB, 409) from None
    edition = LibraryEdition(
        id="",
        title=book.title,
        filename=book.calibre_filename,
        authors=book.author,
        source_item_id=book.calibre_source_id,
    )
    return _retain(container, edition, content, audio, expected_id=book.id)
