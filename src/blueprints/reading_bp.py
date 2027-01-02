"""Reading Tab blueprint — reading tracker pages and API endpoints."""

import json as _json
import logging
import math
import re
import time
from datetime import date, datetime
from pathlib import Path

from flask import Blueprint, abort, jsonify, render_template, request

from src.api.bookfusion_client import bookfusion_enabled
from src.api.bookfusion_reader import BookFusionReader
from src.blueprints.helpers import (
    find_grimmory_metadata,
    get_abs_service,
    get_book_or_404,
    get_container,
    get_database_service,
    get_enabled_grimmory_server_ids,
    get_hardcover_book_url,
)
from src.db.models import BookFusionProgressLink
from src.db.reading_repository import bookfusion_entry_key, normalize_bookfusion_chapter
from src.services.book_metadata_service import build_book_metadata, build_service_info
from src.services.calibre_library import current_calibre_number
from src.services.reading_service import ReadingService
from src.services.reading_stats_service import ReadingStatsService
from src.utils.cover_resolver import resolve_book_covers
from src.utils.http import json_error
from src.utils.markdown import render_markdown_html
from src.utils.runtime_config import get_bool

logger = logging.getLogger(__name__)

reading_bp = Blueprint("reading", __name__)

_ABS_READING_METADATA_CACHE_TTL_SECONDS = 300
_abs_reading_metadata_cache = {
    "loaded_at": 0.0,
    "metadata_by_id": None,
}


def _get_reading_service():
    return ReadingService(get_database_service())


def _get_reading_stats_service():
    return ReadingStatsService(get_database_service())


def _synthetic_journal(abs_id, event, date_str, percentage=None):
    """Create a lightweight object mimicking ReadingJournal for timeline display."""

    class _SyntheticJournal:
        def __init__(self):
            self.id = None
            self.abs_id = abs_id
            self.event = event
            self.entry = None
            self.percentage = percentage
            self.created_at = datetime.strptime(date_str, "%Y-%m-%d") if date_str else None

    return _SyntheticJournal()


def _metadata_override_value(book, field):
    value = getattr(book, field, None)
    return value if isinstance(value, str) and value else None


def _compute_reading_display_names(book, *, grimmory_by_filename=None, abs_metadata_by_id=None, grimmory_source_id=None):
    """Resolve enriched title/author the same way as reading cards and detail `book` dict.

    Used by `_build_book_reading_data` and the metadata-overrides API so clients see
    the same strings as the web UI (Grimmory stem replacement, optional ABS bulk author,
    then PageKeeper overrides).

    Returns a dict with display_title, display_author (reading card byline and detail hero),
    source_*
    fields, override flags, bl_meta for cover resolution, and book_type.
    """
    sync_mode = book.sync_mode
    if sync_mode == "ebook_only":
        book_type = "ebook-only"
    elif not book.ebook_filename:
        book_type = "audio-only"
    else:
        book_type = "linked"

    display_title = book.title or ""
    display_author = ""
    bl_meta = find_grimmory_metadata(book, grimmory_by_filename, grimmory_source_id) if grimmory_by_filename else None
    if bl_meta and bl_meta.title:
        stems = set()
        for check_fn in (book.ebook_filename, book.original_ebook_filename):
            if check_fn:
                stems.add(Path(check_fn).stem)
        if display_title in stems or display_title == book.ebook_filename:
            display_title = bl_meta.title

    if bl_meta and bl_meta.authors:
        display_author = bl_meta.authors

    if not display_author and book_type != "ebook-only" and book.abs_id:
        abs_meta = (abs_metadata_by_id or {}).get(str(book.abs_id), {})
        display_author = abs_meta.get("author") or ""

    if not display_author and book.author:
        display_author = book.author

    if not display_author:
        display_author = getattr(book, "calibre_filename", None) or book.ebook_filename or ""

    source_title = display_title
    source_author = display_author
    title_override = _metadata_override_value(book, "title_override")
    author_override = _metadata_override_value(book, "author_override")
    display_title = title_override or display_title
    display_author = author_override or display_author

    return {
        "display_title": display_title,
        "display_author": display_author,
        "source_title": source_title,
        "source_author": source_author,
        "title_override": title_override,
        "author_override": author_override,
        "has_metadata_override": bool(title_override or author_override),
        "bl_meta": bl_meta,
        "book_type": book_type,
    }


def _load_abs_reading_metadata_by_id(abs_service):
    """Bulk ABS author map keyed by library item id (same source as the reading log)."""
    now = time.monotonic()
    cached = _abs_reading_metadata_cache["metadata_by_id"]
    if cached is not None and now - _abs_reading_metadata_cache["loaded_at"] < _ABS_READING_METADATA_CACHE_TTL_SECONDS:
        return cached

    abs_metadata_by_id: dict[str, dict[str, str]] = {}
    try:
        all_abs_books = abs_service.get_audiobooks()
        for ab in all_abs_books:
            ab_id = ab.get("id")
            if not ab_id:
                continue
            metadata = ab.get("media", {}).get("metadata", {})
            abs_metadata_by_id[str(ab_id)] = {
                "author": metadata.get("authorName") or "",
            }
    except Exception as e:
        logger.warning("Could not fetch ABS metadata for reading enrichment: %s", e)
    _abs_reading_metadata_cache["loaded_at"] = now
    _abs_reading_metadata_cache["metadata_by_id"] = abs_metadata_by_id
    return abs_metadata_by_id


def _get_cached_abs_reading_metadata_by_id():
    """Return the warm ABS author map, if still within TTL, without refreshing it."""
    cached = _abs_reading_metadata_cache["metadata_by_id"]
    if cached is None:
        return None
    if time.monotonic() - _abs_reading_metadata_cache["loaded_at"] >= _ABS_READING_METADATA_CACHE_TTL_SECONDS:
        return None
    return cached


def _build_book_reading_data(
    book,
    states_by_book,
    grimmory_by_filename=None,
    abs_metadata_by_id=None,
    hardcover_details=None,
    grimmory_source_id=None,
):
    """Build a reading-focused data dict for a single book."""
    names = _compute_reading_display_names(
        book, grimmory_by_filename=grimmory_by_filename, abs_metadata_by_id=abs_metadata_by_id,
        grimmory_source_id=grimmory_source_id,
    )
    display_title = names["display_title"]
    display_author = names["display_author"]
    source_title = names["source_title"]
    source_author = names["source_author"]
    title_override = names["title_override"]
    author_override = names["author_override"]
    bl_meta = names["bl_meta"]
    book_type = names["book_type"]

    # Get unified progress from states
    states = states_by_book.get(book.id, [])
    max_progress = ReadingService.max_progress(states, as_percent=True)

    covers = resolve_book_covers(
        book, book_type, grimmory_meta=bl_meta, hardcover_details=hardcover_details
    )

    return {
        "id": book.id,
        "abs_id": book.abs_id,
        "title": display_title,
        "abs_author": display_author,
        "source_title": source_title,
        "source_author": source_author,
        "title_override": title_override,
        "author_override": author_override,
        "has_metadata_override": names["has_metadata_override"],
        "ebook_filename": book.ebook_filename,
        "kosync_doc_id": book.kosync_doc_id,
        "status": book.status,
        "book_type": book_type,
        "unified_progress": max_progress,
        "cover_url": covers["cover_url"],
        "placeholder_logo": covers["placeholder_logo"],
        "custom_cover_url": covers["custom_cover_url"],
        "abs_cover_url": covers["abs_cover_url"],
        "fallback_cover_url": covers["fallback_cover_url"],
        "started_at": book.started_at,
        "finished_at": book.finished_at,
        "rating": book.rating,
        "read_count": book.read_count or 1,
    }


def _is_genuinely_reading(book_data):
    """Determine if a book is genuinely being read vs just synced.

    A book with status='active' might just be synced and not truly being read.
    We only count it as "currently reading" if it has meaningful progress (>1%).
    We don't trust started_at alone because ABS/Hardcover auto-set it on first sync.
    """
    if book_data["status"] == "not_started":
        return False
    if book_data["status"] != "active":
        return True  # paused/completed/dnf are explicit user actions
    return book_data["unified_progress"] > 1.0


@reading_bp.route("/reading")
@reading_bp.route("/reading/tbr")
@reading_bp.route("/reading/stats")
def reading_index():
    """Render the main reading tab page."""
    database_service = get_database_service()
    abs_service = get_abs_service()

    books = database_service.get_all_books()

    # Only include books with reading-relevant statuses
    reading_statuses = {"active", "completed", "paused", "dnf", "not_started"}
    books = [b for b in books if b.status in reading_statuses]

    abs_metadata_by_id = _load_abs_reading_metadata_by_id(abs_service)

    # Fetch all states at once to avoid N+1
    states_by_book = database_service.get_states_by_book()

    # Fetch Grimmory metadata for title enrichment
    enabled_bl_ids = get_enabled_grimmory_server_ids()
    grimmory_by_filename = database_service.get_grimmory_by_filename(enabled_server_ids=enabled_bl_ids)

    # Bulk-fetch Hardcover details to avoid N+1 in resolve_book_covers
    all_hardcover = database_service.get_all_hardcover_details()
    hardcover_by_book = {h.book_id: h for h in all_hardcover}

    grimmory_sources = database_service.get_grimmory_sources_by_book([b.id for b in books])
    all_book_data = [
        _build_book_reading_data(
            b,
            states_by_book,
            grimmory_by_filename,
            abs_metadata_by_id,
            hardcover_details=hardcover_by_book.get(b.id),
            grimmory_source_id=grimmory_sources.get(b.id),
        )
        for b in books
    ]

    # Classify books and assign display_status
    currently_reading = []
    finished = []
    paused = []
    dnf = []
    not_started = []

    for bd in all_book_data:
        if bd["status"] == "completed":
            bd["display_status"] = "finished"
            finished.append(bd)
        elif bd["status"] == "paused":
            bd["display_status"] = "paused"
            paused.append(bd)
        elif bd["status"] == "dnf":
            bd["display_status"] = "dnf"
            dnf.append(bd)
        elif bd["status"] == "not_started":
            bd["display_status"] = "not_started"
            not_started.append(bd)
        elif _is_genuinely_reading(bd):
            bd["display_status"] = "reading"
            currently_reading.append(bd)
        else:
            bd["display_status"] = "not_started"
            not_started.append(bd)

    # Sort each section for default ordering
    currently_reading.sort(key=lambda b: b["unified_progress"], reverse=True)
    finished.sort(key=lambda b: b["finished_at"] or "", reverse=True)
    paused.sort(key=lambda b: (b["title"] or "").lower())
    dnf.sort(key=lambda b: (b["title"] or "").lower())
    not_started.sort(key=lambda b: (b["title"] or "").lower())

    section_counts = {
        "reading": len(currently_reading),
        "finished": len(finished),
        "paused": len(paused),
        "dnf": len(dnf),
        "not_started": len(not_started),
    }

    # Collect unique years from finished books for year dividers
    finished_years = sorted(
        {bd["finished_at"][:4] for bd in finished if bd.get("finished_at")},
        reverse=True,
    )

    current_year = date.today().year
    stats = _get_reading_stats_service().get_year_stats(current_year)
    goal = database_service.get_reading_goal(current_year)
    reading_sections = [
        {
            "id": "continue",
            "title": "Continue Reading",
            "description": "Books with active progress and quick resume context.",
            "books": currently_reading,
        },
        {
            "id": "finished",
            "title": "Recently Finished",
            "description": "Completed books grouped by finish year.",
            "books": finished,
            "group_by_year": True,
        },
        {
            "id": "stalled",
            "title": "Paused and DNF",
            "description": "Books you may revisit or archive.",
            "books": paused + dnf,
        },
        {
            "id": "not_started",
            "title": "Not Started",
            "description": "Books in your library you haven't opened yet.",
            "books": not_started,
        },
    ]

    # TBR count for tab badge
    tbr_count = database_service.get_tbr_count()

    # Check if Hardcover is configured (for TBR import/search toggle)
    try:
        hc_configured = get_container().hardcover_client().is_configured()
    except Exception:
        hc_configured = False

    # Determine active tab from route
    path_to_tab = {"/reading/tbr": "tbr", "/reading/stats": "stats"}
    active_tab = path_to_tab.get(request.path, "log")
    if active_tab == "stats" and not get_bool("READING_STATS_ENABLED", True):
        active_tab = "log"

    # Build TBR-linked abs_ids set for "Add to Want to Read" visibility
    tbr_linked_abs_ids = set()
    try:
        tbr_items = database_service.get_tbr_items()
        tbr_linked_abs_ids = {item.book_abs_id for item in tbr_items if item.book_abs_id}
    except Exception as e:
        logger.debug(f"Could not load TBR items: {e}")

    return render_template(
        "reading.html",
        all_books=currently_reading + finished + paused + dnf + not_started,
        reading_sections=reading_sections,
        section_counts=section_counts,
        finished_years=finished_years,
        stats=stats,
        goal=goal,
        current_year=current_year,
        total_books=len(all_book_data),
        not_started_books=not_started,
        not_started_count=len(not_started),
        tbr_linked_abs_ids=tbr_linked_abs_ids,
        tbr_count=tbr_count,
        hc_configured=hc_configured,
        active_tab=active_tab,
    )


@reading_bp.app_template_filter("short_date")
def short_date(value, year=True):
    """Format a date, datetime or YYYY-MM-DD string as "Mar 1, 2025"."""
    if not value:
        return ""
    if isinstance(value, str):
        value = date.fromisoformat(value)
    return f"{value:%b} {value.day}" + (f", {value.year}" if year else "")


def _one_start_and_finish(journals, book):
    """Show one start and one finish for the current read; older syncs saved some several times."""
    result = list(journals)
    for event, expected in (("started", book.started_at), ("finished", book.finished_at)):
        repeats = [
            j
            for j in result
            if j.event == event
            and not j.entry
            and not (j.id and book.current_read_start_id and j.id < book.current_read_start_id)
        ]
        if len(repeats) > 1:
            keep = next((j for j in repeats if j.created_at and f"{j.created_at:%Y-%m-%d}" == expected), repeats[0])
            result = [j for j in result if j is keep or j not in repeats]
    return result


def _build_highlights(rows):
    """Prepare BookFusion highlights for the "Newest first" and "By chapter" views."""
    newest = [
        {
            # BookFusion exports escape quotation marks with a backslash.
            "text": re.sub(r"""\\(?=["'])""", "", row.quote_text or row.content or ""),
            "chapter": normalize_bookfusion_chapter(row.chapter_heading),
            "at": row.highlighted_at,
            "date": short_date(row.highlighted_at),
            "id": row.id,
        }
        for row in rows
    ]
    oldest = sorted(newest, key=lambda h: (h["at"] is None, h["at"] or datetime.min, h["id"]))
    grouped = {}
    for quote in oldest:
        grouped.setdefault(quote["chapter"], []).append(quote)
    chapters = []
    for chapter, quotes in grouped.items():
        dates = {quote["date"] for quote in quotes}
        chapters.append({"chapter": chapter, "quotes": quotes, "date": dates.pop() if len(dates) == 1 else None})
    return {"newest": newest, "chapters": chapters}


@reading_bp.route("/reading/book/<book_ref>")
def reading_detail(book_ref):
    """Render the book detail view with journal."""
    database_service = get_database_service()
    abs_service = get_abs_service()

    book = get_book_or_404(book_ref)

    states_by_book = {book.id: database_service.get_states_for_book(book.id)}

    # Grimmory + warm ABS enrichment (same cached input as the reading log when available).
    enabled_bl_ids = get_enabled_grimmory_server_ids()
    grimmory_by_filename = database_service.get_grimmory_by_filename(
        enabled_server_ids=enabled_bl_ids, filenames=(book.ebook_filename, book.original_ebook_filename)
    )
    abs_metadata_by_id = _get_cached_abs_reading_metadata_by_id()

    grimmory_source = database_service.get_grimmory_sources_by_book([book.id]).get(book.id)
    hc_details = database_service.get_hardcover_details(book.id)
    book_data = _build_book_reading_data(
        book,
        states_by_book,
        grimmory_by_filename,
        abs_metadata_by_id=abs_metadata_by_id,
        hardcover_details=hc_details,
        grimmory_source_id=grimmory_source,
    )
    journals = database_service.get_reading_journals(book.id)

    # Synthesize started/finished timeline entries from book dates if missing
    existing_events = {j.event for j in journals if not book.current_read_start_id or j.id >= book.current_read_start_id}
    synthetic = []
    if book.started_at and "started" not in existing_events:
        synthetic.append(_synthetic_journal(book.abs_id, "started", book.started_at))
    if book.finished_at and "finished" not in existing_events:
        synthetic.append(_synthetic_journal(book.abs_id, "finished", book.finished_at, percentage=1.0))
    if synthetic:
        journals = list(journals) + synthetic
        journals.sort(key=lambda j: j.created_at or datetime.min, reverse=True)

    journals = _one_start_and_finish(journals, book)
    highlight_entries = {j.id: bookfusion_entry_key(j.entry) for j in journals if j.event == "highlight"}

    # BookFusion highlights matched to this book
    bf_highlights = database_service.get_bookfusion_highlights_for_book_by_book_id(book.id)

    linked_catalog = database_service.is_bookfusion_linked_by_book_id(book.id)
    has_bookfusion_link = (
        (book.abs_id or "").startswith("bf-")
        or len(bf_highlights) > 0
        or linked_catalog
    )

    container = get_container()
    bookfusion = container.bookfusion_client()
    bookfusion_upload_eligible = bool(
        bookfusion and bookfusion.upload_api_key and (book.ebook_filename or book.original_ebook_filename)
    )
    bookfusion_refresh_eligible = bool(linked_catalog and bookfusion and bookfusion.highlights_api_key)
    progress_connected = BookFusionReader.is_configured()
    progress_link = database_service.get_bookfusion_progress_link(book.id) if BookFusionReader.has_account() else None
    progress_available = bookfusion_enabled() and (progress_link or BookFusionProgressLink.can_link(book))
    metadata = build_book_metadata(book, container, database_service, abs_service, grimmory_source_id=grimmory_source)
    author_override = _metadata_override_value(book, "author_override")
    if author_override:
        metadata["author"] = author_override
    hardcover = metadata.get("_hardcover")

    service_states, integrations, services_enabled = build_service_info(
        book,
        states_by_book,
        container,
        abs_service,
        metadata,
        has_bookfusion_link,
    )

    # Check if this book already has a linked TBR item
    has_linked_tbr = database_service.find_tbr_by_book_id(book.id) is not None

    # Audio and text match: only books with both sides have one
    alignment_info = None
    has_saved_transcript = False
    show_alignment = book.sync_mode != "ebook_only" and bool(
        book.ebook_filename or book.original_ebook_filename or book.storyteller_uuid
    )

    active_tab = request.args.get("tab")
    if active_tab not in ("journal", "highlights") or (active_tab == "highlights" and not bf_highlights):
        active_tab = "about"
    if show_alignment:
        try:
            alignment_service = container.alignment_service()
            alignment_info = alignment_service.get_alignment_info(book.id)
            if alignment_info:
                book_duration = book.duration
                max_ts = alignment_info["max_timestamp"]
                if book_duration and book_duration > 0:
                    coverage = min(max_ts / book_duration, 1.0)
                    alignment_info["coverage"] = coverage
                    alignment_info["coverage_hours"] = max_ts / 3600
                    alignment_info["total_hours"] = book_duration / 3600
                    alignment_info["status"] = "active" if coverage >= 0.9 else "partial"
                else:
                    alignment_info["coverage"] = None
                    alignment_info["status"] = "active"

                # Infer source for legacy data
                if not alignment_info["source"] and book.storyteller_uuid:
                    alignment_info["source"] = "storyteller"
            has_saved_transcript = container.transcriber().has_saved_transcript(f"book-{book.id}")
        except Exception as e:
            logger.debug(f"Failed to load alignment info for book {book.id}: {e}")

    return render_template(
        "reading_detail.html",
        book=book_data,
        calibre_number=current_calibre_number(getattr(book, "calibre_source_id", None)),
        calibre_filename=getattr(book, "calibre_filename", None),
        journals=journals,
        current_read_start_id=book.current_read_start_id,
        highlight_entries=highlight_entries,
        highlights=_build_highlights(bf_highlights),
        has_bookfusion_link=has_bookfusion_link,
        bookfusion_upload_eligible=bookfusion_upload_eligible,
        bookfusion_refresh_eligible=bookfusion_refresh_eligible,
        bookfusion_progress_available=bool(progress_available),
        bookfusion_progress_connected=progress_connected,
        bookfusion_progress_link=progress_link,
        bookfusion_progress_changed=progress_link and not progress_link.matches(book),
        has_linked_tbr=has_linked_tbr,
        metadata=metadata,
        services_enabled=services_enabled,
        service_states=service_states,
        integrations=integrations,
        hardcover_rating_sync_available=services_enabled["hardcover"]
        and bool(hardcover and hardcover.hardcover_book_id),
        hardcover_linked=bool(hardcover and hardcover.hardcover_book_id),
        active_tab=active_tab,
        show_alignment=show_alignment,
        has_saved_transcript=has_saved_transcript,
        alignment_info=alignment_info,
    )


@reading_bp.route("/reading/tbr/<int:item_id>")
def tbr_detail(item_id):
    """Render the TBR book detail page."""
    database_service = get_database_service()

    item = database_service.get_tbr_item(item_id)
    if not item:
        abort(404)

    # Deserialize genres
    genres = _json.loads(item.genres) if item.genres else []

    # Resolve linked library book
    linked_book = None
    if item.book_id:
        linked_book = database_service.get_book_by_id(item.book_id)
    elif item.book_abs_id:
        linked_book = database_service.get_book_by_abs_id(item.book_abs_id)

    # Check HC configuration
    try:
        hc_configured = get_container().hardcover_client().is_configured()
    except Exception:
        hc_configured = False

    return render_template(
        "tbr_detail.html",
        item=item,
        genres=genres,
        linked_book=linked_book,
        hc_configured=hc_configured,
        get_hardcover_book_url=get_hardcover_book_url,
    )


# ─── API Endpoints ───────────────────────────────────────────────────


@reading_bp.route("/api/reading/book/<book_ref>/rating", methods=["POST"])
def update_rating(book_ref):
    """Set or update the rating for a book."""
    database_service = get_database_service()
    book = get_book_or_404(book_ref)
    data = request.json or {}
    rating = data.get("rating")

    if rating is not None:
        try:
            rating = float(rating)
        except (TypeError, ValueError):
            return json_error("Invalid rating value", 400)
        if not math.isfinite(rating) or rating < 0 or rating > 5:
            return json_error("Rating must be between 0 and 5", 400)
        if abs((rating * 2) - round(rating * 2)) > 1e-9:
            return json_error("Rating must be in 0.5 increments", 400)

    book = database_service.update_book_reading_fields(book.id, rating=rating)
    if not book:
        return json_error("Book not found", 404)

    hardcover_synced = False
    hardcover_error = None
    try:
        container = get_container()
        hc_service = container.hardcover_service()
        if hc_service.is_configured():
            sync_result = hc_service.push_local_rating(book, rating)
            hardcover_synced = bool(sync_result.get("hardcover_synced"))
            hardcover_error = sync_result.get("hardcover_error")
    except Exception as e:
        logger.warning("Hardcover rating sync failed for book %s: %s", book.id, e)
        hardcover_error = str(e)

    return jsonify(
        {
            "success": True,
            "rating": book.rating,
            "hardcover_synced": hardcover_synced,
            "hardcover_error": hardcover_error,
        }
    )


@reading_bp.route("/api/reading/book/<book_ref>/progress", methods=["POST"])
def update_progress(book_ref):
    """Manually set reading progress for a book (e.g. BookFusion books without auto-sync)."""
    book = get_book_or_404(book_ref)
    data = request.json or {}
    percentage = data.get("percentage")

    if percentage is None:
        return json_error("percentage is required", 400)

    try:
        percentage = float(percentage)
    except (TypeError, ValueError):
        return json_error("Invalid percentage value", 400)

    if not math.isfinite(percentage) or percentage < 0 or percentage > 1:
        return json_error("percentage must be between 0 and 1", 400)

    container = get_container()
    result = _get_reading_service().set_progress(book.id, percentage, container)
    if not result["success"]:
        return jsonify(result), 404 if result.get("error") == "Book not found" else 400

    return jsonify(result)


@reading_bp.route("/api/reading/book/<int:book_id>/reread", methods=["POST"])
def start_reread(book_id):
    book = get_book_or_404(book_id)
    data = request.get_json(silent=True)
    result = get_container().sync_manager().progress_reset_service.start_reread(
        book.id, unlink_bookfusion=isinstance(data, dict) and data.get("unlink_bookfusion") is True,
    )
    return jsonify(result), 200 if result["success"] else 409


@reading_bp.route("/api/reading/book/<book_ref>/dates", methods=["POST"])
def update_dates(book_ref):
    """Update started_at and/or finished_at dates."""
    database_service = get_database_service()
    book = get_book_or_404(book_ref)
    data = request.json or {}
    updates = {}

    for field in ("started_at", "finished_at"):
        if field in data:
            val = data[field]
            if val:
                try:
                    datetime.strptime(val, "%Y-%m-%d")
                except (TypeError, ValueError):
                    return json_error(f"Invalid date format for {field}", 400)
            updates[field] = val or None

    if not updates:
        return json_error("No date fields provided", 400)

    try:
        book = database_service.update_book_reading_dates(book.id, **updates)
    except ValueError as error:
        return json_error(str(error), 400)
    if not book:
        return json_error("Book not found", 404)

    return jsonify(
        {
            "success": True,
            "started_at": book.started_at,
            "finished_at": book.finished_at,
        }
    )


@reading_bp.route("/api/reading/book/<book_ref>/metadata-overrides", methods=["POST"])
def update_metadata_overrides(book_ref):
    """Update PageKeeper-local title/author display overrides.

    Response title and author match the reading log and detail page after reload: same
    Grimmory title enrichment, ABS bulk author map, and overrides as the reading card dict.
    Native apps can treat these as canonical display strings without re-implementing enrichment.
    """
    database_service = get_database_service()
    book = get_book_or_404(book_ref)
    data = request.get_json(silent=True) or {}
    allowed_fields = {"title_override", "author_override"}
    present_fields = allowed_fields.intersection(data)

    if not present_fields:
        return json_error("No metadata override fields provided", 400)

    updates = {}
    for field in ("title_override", "author_override"):
        if field not in data:
            continue
        value = data.get(field)
        if value is None:
            updates[field] = None
            continue
        value = str(value).strip()
        if len(value) > 500:
            label = "Title" if field == "title_override" else "Author"
            return json_error(f"{label} override must be 500 characters or fewer", 400)
        updates[field] = value or None

    clears_all = updates.get("title_override") is None and updates.get("author_override") is None
    has_existing_override = bool(book.title_override or book.author_override)
    if set(updates) == allowed_fields and clears_all and not has_existing_override:
        return json_error("Enter a title or author override before saving", 400)

    updated = database_service.update_book_metadata_overrides(book.id, **updates)
    if not updated:
        return json_error("Book not found", 404)

    enabled_bl_ids = get_enabled_grimmory_server_ids()
    grimmory_by_filename = database_service.get_grimmory_by_filename(enabled_server_ids=enabled_bl_ids)
    abs_metadata_by_id = _get_cached_abs_reading_metadata_by_id()
    names = _compute_reading_display_names(
        updated,
        grimmory_by_filename=grimmory_by_filename,
        grimmory_source_id=database_service.get_grimmory_sources_by_book([book.id]).get(book.id),
        abs_metadata_by_id=abs_metadata_by_id,
    )

    return jsonify(
        {
            "success": True,
            "title": names["display_title"],
            "author": names["display_author"],
            "title_override": updated.title_override,
            "author_override": updated.author_override,
        }
    )


@reading_bp.route("/api/reading/book/<book_ref>/dates/sync-hardcover", methods=["POST"])
def sync_dates_to_hardcover(book_ref):
    """Push local started_at/finished_at to Hardcover, overwriting HC dates."""
    book = get_book_or_404(book_ref)
    container = get_container()
    data = request.get_json(silent=True) or {}
    synced, message = container.reading_date_service().push_dates_to_hardcover(
        book.id, force=True, clear_missing=data.get("clear_missing") is True,
    )
    if synced:
        return jsonify({"success": True, "message": message})
    return json_error(message, 400)


@reading_bp.route("/api/reading/book/<book_ref>/dates/pull-hardcover", methods=["POST"])
def pull_dates_from_hardcover(book_ref):
    """Pull started_at/finished_at from Hardcover into local DB."""
    book = get_book_or_404(book_ref)
    container = get_container()
    success, message, dates = container.reading_date_service().pull_dates_from_hardcover(book.id)
    if success:
        return jsonify({"success": True, "message": message, "dates": dates})
    return json_error(message, 400)


@reading_bp.route("/api/reading/book/<book_ref>/journal", methods=["POST"])
def add_journal(book_ref):
    """Add a journal note for a book."""
    database_service = get_database_service()
    book = get_book_or_404(book_ref)
    data = request.json or {}
    entry = (data.get("entry") or "").strip()

    if not entry:
        return json_error("Entry text is required", 400)

    # Get current progress for the journal entry
    book_states = database_service.get_states_for_book(book.id)
    max_pct = ReadingService.max_progress(book_states)

    journal = database_service.add_reading_journal(
        book.id,
        event="note",
        entry=entry,
        percentage=max_pct if max_pct > 0 else None,
        abs_id=book.abs_id,
    )

    return jsonify(
        {
            "success": True,
            "journal": {
                "id": journal.id,
                "event": journal.event,
                "entry": journal.entry,
                "entry_html": render_markdown_html(journal.entry),
                "percentage": journal.percentage,
                "created_at": journal.created_at.isoformat() if journal.created_at else None,
            },
        }
    )


@reading_bp.route("/api/reading/journal/<int:journal_id>", methods=["DELETE"])
def delete_journal(journal_id):
    """Delete a journal entry (cascades to book dates for started/finished)."""
    database_service = get_database_service()

    # Look up the journal before deleting so we can cascade for started/finished
    journal = database_service.get_reading_journal(journal_id)
    if not journal:
        return json_error("Journal entry not found", 404)

    book_id = journal.book_id
    event = journal.event

    deleted = database_service.delete_reading_journal(journal_id)
    if not deleted:
        return json_error("Journal entry not found", 404)

    # If this was the last started/finished journal, clear the corresponding book field
    cleared_field = None
    if event in ("started", "finished"):
        book = database_service.get_book_by_id(book_id)
        boundary = book.current_read_start_id or 0
        remaining = database_service.get_reading_journal_entries_for_book(book_id, event)
        if journal_id >= boundary and not any(j.id >= boundary for j in remaining):
            cleared_field = "started_at" if event == "started" else "finished_at"
            database_service.update_book_reading_fields(book_id, **{cleared_field: None})

    return jsonify({"success": True, "cleared_field": cleared_field})


@reading_bp.route("/api/reading/journal/<int:journal_id>", methods=["PATCH"])
def update_journal(journal_id):
    """Update a journal entry (notes: text; started/finished: date)."""
    database_service = get_database_service()
    data = request.json or {}
    entry = (data.get("entry") or "").strip()

    existing = database_service.get_reading_journal(journal_id)
    if not existing:
        return json_error("Journal entry not found", 404)

    # Started/finished entries: only allow editing the date (created_at), not text
    if existing.event in ("started", "finished"):
        date_str = (data.get("created_at") or "").strip()
        if not date_str:
            return json_error("created_at date is required for started/finished entries", 400)
        try:
            new_dt = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            return json_error("Invalid date format (expected YYYY-MM-DD)", 400)
        book = database_service.get_book_by_id(existing.book_id)
        current = not book.current_read_start_id or journal_id >= book.current_read_start_id
        if current:
            field = "started_at" if existing.event == "started" else "finished_at"
            try:
                database_service.update_book_reading_dates(existing.book_id, **{field: date_str})
            except ValueError as exc:
                return json_error(str(exc), 400)
        journal = database_service.update_reading_journal(journal_id, created_at=new_dt)
        return jsonify(
            {
                "success": True,
                "current_read": current,
                "journal": {
                    "id": journal.id,
                    "event": journal.event,
                    "entry": journal.entry,
                    "entry_html": render_markdown_html(journal.entry),
                    "percentage": journal.percentage,
                    "created_at": journal.created_at.isoformat() if journal.created_at else None,
                },
            }
        )

    if existing.event != "note":
        return json_error("Only notes can be edited", 400)
    if not entry:
        return json_error("entry is required", 400)
    journal = database_service.update_reading_journal(journal_id, entry=entry)

    return jsonify(
        {
            "success": True,
            "journal": {
                "id": journal.id,
                "event": journal.event,
                "entry": journal.entry,
                "entry_html": render_markdown_html(journal.entry),
                "percentage": journal.percentage,
                "created_at": journal.created_at.isoformat() if journal.created_at else None,
            },
        }
    )


@reading_bp.route("/api/reading/goal/<int:year>", methods=["GET"])
def get_goal(year):
    """Get the reading goal for a given year."""
    database_service = get_database_service()
    stats = _get_reading_stats_service().get_year_stats(year)
    goal = database_service.get_reading_goal(year)

    return jsonify(
        {
            "year": year,
            "target": goal.target_books if goal else None,
            "completed": stats["books_finished"],
        }
    )


@reading_bp.route("/api/reading/goal/<int:year>", methods=["POST"])
def set_goal(year):
    """Set or update the yearly reading goal."""
    database_service = get_database_service()
    data = request.json or {}
    target = data.get("target_books")

    if target is None:
        return json_error("target_books is required", 400)

    try:
        target = int(target)
    except (TypeError, ValueError):
        return json_error("target_books must be an integer", 400)

    if target < 1:
        return json_error("target_books must be at least 1", 400)

    goal = database_service.save_reading_goal(year, target)
    return jsonify({"success": True, "year": goal.year, "target_books": goal.target_books})


# ─── New API Endpoints (Step 1 — Issue #16 leftovers) ────────────────


@reading_bp.route("/api/reading/books", methods=["GET"])
def get_reading_books():
    """Return all books with reading data (status, progress, dates, rating)."""
    database_service = get_database_service()

    books = database_service.get_all_books()
    reading_statuses = {"active", "completed", "paused", "dnf", "not_started"}
    books = [b for b in books if b.status in reading_statuses]

    all_states = database_service.get_all_states()
    states_by_book = {}
    for state in all_states:
        states_by_book.setdefault(state.book_id, []).append(state)

    result = []
    for book in books:
        states = states_by_book.get(book.id, [])
        max_progress = ReadingService.max_progress(states, as_percent=True)

        result.append(
            {
                "abs_id": book.abs_id,
                "title": book.title,
                "status": book.status,
                "unified_progress": min(max_progress, 100.0),
                "started_at": book.started_at,
                "finished_at": book.finished_at,
                "rating": book.rating,
                "read_count": book.read_count or 1,
            }
        )

    return jsonify(result)


@reading_bp.route("/api/reading/book/<book_ref>", methods=["GET"])
def get_reading_book(book_ref):
    """Single book detail with journals."""
    database_service = get_database_service()

    book = get_book_or_404(book_ref)

    states = database_service.get_states_for_book(book.id)
    max_progress = ReadingService.max_progress(states, as_percent=True)

    journals = database_service.get_reading_journals(book.id)
    journal_list = [
        {
            "id": j.id,
            "event": j.event,
            "entry": j.entry,
            "percentage": j.percentage,
            "created_at": j.created_at.isoformat() if j.created_at else None,
        }
        for j in journals
    ]

    return jsonify(
        {
            "abs_id": book.abs_id,
            "title": book.title,
            "status": book.status,
            "unified_progress": min(max_progress, 100.0),
            "started_at": book.started_at,
            "finished_at": book.finished_at,
            "rating": book.rating,
            "read_count": book.read_count or 1,
            "journals": journal_list,
        }
    )


@reading_bp.route("/api/reading/book/<book_ref>/status", methods=["POST"])
def update_status(book_ref):
    """Update reading status for a book (with journal auto-creation).

    Accepts: {"status": "active"|"completed"|"paused"|"dnf"|"not_started"}
    """
    book = get_book_or_404(book_ref)
    data = request.json or {}
    new_status = data.get("status")

    container = get_container()
    result = _get_reading_service().update_status(book.id, new_status, container)
    if not result["success"]:
        code = 404 if result.get("error") == "Book not found" else 400
        return jsonify(result), code

    return jsonify(result)


@reading_bp.route("/api/reading/stats/<int:year>", methods=["GET"])
def get_stats(year):
    """Reading stats for a given year."""
    stats = _get_reading_stats_service().get_year_stats(year)
    return jsonify(stats)
