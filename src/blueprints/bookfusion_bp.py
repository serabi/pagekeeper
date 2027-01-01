"""BookFusion blueprint — upload books and sync highlights."""

import logging
import re
from collections import Counter
from pathlib import Path, PurePath

from flask import Blueprint, jsonify, request

from src.blueprints.helpers import get_container, get_database_service
from src.db.models import BookfusionBook
from src.db.reading_repository import normalize_bookfusion_chapter

logger = logging.getLogger(__name__)

bookfusion_bp = Blueprint("bookfusion", __name__)
SAFE_BOOK_REF_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,255}$")


def _safe_book_ref(value):
    if type(value) is int:
        return value if value > 0 else None
    ref = str(value or "").strip()
    if not ref or not SAFE_BOOK_REF_RE.fullmatch(ref):
        return None
    return ref


def _safe_ebook_filename(filename):
    if not filename:
        return None
    candidate = str(filename).strip()
    if not candidate:
        return None
    path = PurePath(candidate)
    if path.name != candidate or candidate in {".", ".."} or ".." in path.parts:
        return None
    return candidate


def _is_path_within_roots(file_path, roots):
    try:
        resolved_path = Path(file_path).resolve()
    except (OSError, RuntimeError, ValueError):
        return False

    for root in roots:
        try:
            if resolved_path.is_relative_to(Path(root).resolve()):
                return True
        except (OSError, RuntimeError, ValueError):
            continue
    return False


@bookfusion_bp.route("/api/bookfusion/upload", methods=["POST"])
def upload_book():
    """Upload a book from PageKeeper to BookFusion."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    abs_id = _safe_book_ref(data.get("abs_id"))
    if not abs_id:
        return jsonify({"error": "Valid abs_id required"}), 400

    container = get_container()
    bf_client = container.bookfusion_client()

    if not bf_client.upload_api_key:
        return jsonify({"error": "BookFusion upload API key not configured"}), 400

    db_service = get_database_service()
    book = db_service.get_book_by_ref(abs_id)
    if not book:
        return jsonify({"error": "Book not found"}), 404

    if not book.ebook_filename and not book.original_ebook_filename:
        return jsonify({"error": "No ebook file associated with this book"}), 400

    ebook_filename = _safe_ebook_filename(book.original_ebook_filename or book.ebook_filename)
    if not ebook_filename:
        return jsonify({"error": "Invalid ebook filename"}), 400

    from src.utils.epub_resolver import get_local_epub

    books_dir = container.config.get("BOOKS_DIR") or container.books_dir()
    epub_cache_dir = container.config.get("EPUB_CACHE_DIR") or container.epub_cache_dir()
    grimmory_client = container.grimmory_client() if hasattr(container, "grimmory_client") else None

    file_path = get_local_epub(ebook_filename, books_dir, epub_cache_dir, grimmory_client)
    if not file_path:
        return jsonify({"error": "Could not locate ebook file"}), 500
    if not _is_path_within_roots(file_path, (books_dir, epub_cache_dir)):
        logger.error("Resolved ebook path is outside allowed roots")
        return jsonify({"error": "Could not locate ebook file"}), 500

    try:
        with open(file_path, "rb") as f:
            file_bytes = f.read()
    except Exception as e:
        logger.error("Failed to read ebook file: %s", e)
        return jsonify({"error": "Failed to read ebook file"}), 500

    title = book.title or ""
    authors = book.author or ""

    logger.info(
        "BookFusion upload request: title='%s', authors='%s', filename='%s'",
        title,
        authors,
        ebook_filename,
    )
    result = bf_client.upload_book(ebook_filename, file_bytes, title, authors)
    if not result:
        return jsonify({"error": "Upload to BookFusion failed"}), 500

    bf_book_id = result.get("id")
    already_linked = False
    if bf_book_id:
        existing = db_service.get_bookfusion_book_by_book_id(book.id)
        if existing:
            already_linked = True
            logger.info(f"BookFusion book already linked: bf_id={bf_book_id}, book_id={book.id}")
        else:
            db_service.save_bookfusion_book(
                BookfusionBook(
                    bookfusion_id=bf_book_id,
                    title=title,
                    authors=authors,
                    filename=ebook_filename,
                    matched_book_id=book.id,
                )
            )
            logger.info(f"BookFusion book linked: bf_id={bf_book_id}, book_id={book.id}")

    return jsonify({"success": True, "already_linked": already_linked, "result": result})


@bookfusion_bp.route("/api/bookfusion/sync-highlights", methods=["POST"])
def sync_highlights():
    """Trigger highlight sync from BookFusion for a specific book or all books."""
    container = get_container()
    bf_client = container.bookfusion_client()
    db_service = get_database_service()

    if not bf_client.highlights_api_key:
        return jsonify({"error": "BookFusion highlights API key not configured"}), 400

    data = request.get_json(silent=True) or {}

    if data.get("full_resync"):
        db_service.set_bookfusion_sync_cursor(None)

    try:
        result = bf_client.sync_all_highlights(db_service)
        return jsonify(
            {
                "success": True,
                "new_highlights": result["new_highlights"],
                "books_saved": result["books_saved"],
                "new_ids": result.get("new_ids", []),
            }
        )
    except Exception:
        logger.exception("BookFusion highlight sync failed")
        return jsonify({"error": "BookFusion highlight sync failed"}), 500


@bookfusion_bp.route("/api/bookfusion/sync-book", methods=["POST"])
def sync_book_highlights():
    """Sync highlights for a specific book from BookFusion."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    abs_id = data.get("abs_id")
    if not abs_id:
        return jsonify({"error": "abs_id required"}), 400

    db_service = get_database_service()
    book = db_service.get_book_by_ref(abs_id)
    if not book:
        return jsonify({"error": "Book not found"}), 404

    container = get_container()
    bf_client = container.bookfusion_client()

    if not bf_client.highlights_api_key:
        return jsonify({"error": "BookFusion highlights API key not configured"}), 400

    bf_books = db_service.get_bookfusion_books_by_book_id(book.id)
    if not bf_books:
        return jsonify({"error": "BookFusion link not found for this book"}), 404

    bf_book_ids = [b.bookfusion_id for b in bf_books]

    try:
        result = {"new_highlights": 0, "books_saved": 0, "new_ids": []}
        for bf_id in bf_book_ids:
            sync_result = bf_client.sync_highlights_for_book(bf_id, db_service)
            result["new_highlights"] += sync_result["new_highlights"]
            result["books_saved"] += sync_result["books_saved"]
            result["new_ids"].extend(sync_result.get("new_ids", []))

        for bf_id in bf_book_ids:
            db_service.link_bookfusion_highlights_by_book_id(bf_id, book.id)

        return jsonify(
            {
                "success": True,
                "new_highlights": result["new_highlights"],
                "books_saved": result["books_saved"],
                "linked_books": len(bf_book_ids),
            }
        )
    except Exception:
        logger.exception("BookFusion highlight sync failed for book")
        return jsonify({"error": "BookFusion highlight sync failed"}), 500


@bookfusion_bp.route("/api/bookfusion/save-journal", methods=["POST"])
def save_highlight_to_journal():
    """Save BookFusion highlights as reading journal entries for a book."""
    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"error": "No data provided"}), 400

    abs_id = _safe_book_ref(data.get("abs_id"))
    highlights = data.get("highlights", [])
    if not abs_id:
        return jsonify({"error": "abs_id required"}), 400
    if not isinstance(highlights, list) or any(not isinstance(item, dict) for item in highlights):
        return jsonify({"error": "Invalid highlights"}), 400

    db_service = get_database_service()
    book = db_service.get_book_by_ref(abs_id)
    if not book:
        return jsonify({"error": "Book not found"}), 404

    cached = db_service.get_bookfusion_highlights_for_book_by_book_id(book.id)
    if not cached:
        return jsonify({"error": "No highlights found for this book"}), 400

    def key(highlight):
        return (highlight.quote_text or highlight.content or "").strip(), normalize_bookfusion_chapter(highlight.chapter_heading)

    counts = Counter(map(key, cached))
    by_id = {str(hl.highlight_id): hl for hl in cached}
    failures = []
    selected = cached
    if highlights:
        selected = []
        for item in highlights:
            source_id = item.get("highlight_id")
            if source_id is not None:
                highlight = by_id.get(str(source_id))
            else:
                quote, chapter = item.get("quote"), item.get("chapter")
                legacy_key = (
                    quote.strip() if isinstance(quote, str) else "",
                    normalize_bookfusion_chapter(chapter) if isinstance(chapter, str) else "",
                )
                highlight = next((hl for hl in cached if key(hl) == legacy_key), None) if counts[legacy_key] == 1 else None
            if highlight is None:
                failures.append({"highlight_id": source_id, "error": "Highlight does not uniquely match this book"})
            else:
                selected.append(highlight)

    saved = skipped = 0
    for highlight in selected:
        quote, chapter = key(highlight)
        if not quote:
            failures.append({"highlight_id": highlight.highlight_id, "error": "Highlight has no quote"})
            continue
        entry = f"{quote}\n— *{chapter}*" if chapter else quote
        try:
            if db_service.save_bookfusion_journal_highlight(
                book.id, book.abs_id, highlight.highlight_id, entry, highlight.highlighted_at,
                adopt_legacy=counts[quote, chapter] == 1,
            ):
                saved += 1
            else:
                skipped += 1
        except Exception:
            logger.exception("Could not import BookFusion highlight %s", highlight.highlight_id)
            failures.append({"highlight_id": highlight.highlight_id, "error": "Could not save highlight"})

    response = {"success": not failures, "saved": saved, "skipped": skipped}
    if failures:
        response["failures"] = failures
        response["error"] = f"Saved {saved} highlights. {len(failures)} failed. Select Import to retry."
    return jsonify(response)
