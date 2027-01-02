"""Dashboard blueprint — GET / (index)."""

import logging
import os
import threading
import time
from datetime import date
from pathlib import Path

from flask import Blueprint, render_template

from src.api.bookfusion_client import bookfusion_enabled
from src.api.bookfusion_reader import BookFusionReader
from src.blueprints.helpers import (
    find_grimmory_metadata,
    get_abs_service,
    get_container,
    get_database_service,
    get_enabled_grimmory_server_ids,
)
from src.blueprints.matching_bp import _group_detected_pairings
from src.services.reading_service import ReadingService
from src.services.reading_stats_service import ReadingStatsService
from src.utils.cover_resolver import resolve_book_covers
from src.utils.grimmory_labels import grimmory_label
from src.utils.runtime_config import get_bool
from src.utils.service_url_helper import get_hardcover_book_url, get_service_web_url
from src.version import APP_VERSION

logger = logging.getLogger(__name__)

dashboard_bp = Blueprint("dashboard", __name__)

PROCESSING_STATUSES = ("pending", "processing", "failed_retry_later", "failed_permanent", "transcription_cancelled")
CONTINUE_LIMIT = 10
UP_NEXT_LIMIT = 4
FOUND_LIMIT = 3
OUT_OF_SYNC_PERCENT = 5


def _sync_age(timestamp):
    if not timestamp:
        return "Never synced"
    minutes = int(max(0, time.time() - timestamp) // 60)
    if minutes < 1:
        return "Synced just now"
    if minutes < 60:
        return f"Synced {minutes}m ago"
    if minutes < 48 * 60:
        return f"Synced {minutes // 60}h ago"
    return f"Synced {minutes // 1440} days ago"


def _app_links(mapping):
    """List the apps that hold this book, with a link and progress where known."""
    states = mapping["states"]

    def percent(state):
        return f"{state['percentage']:.1f}%" if state else None

    abs_state = states.get("abs") or states.get("absebook")
    candidates = (
        (mapping["abs_url"] or abs_state, "audiobookshelf.png", "Audiobookshelf", mapping["abs_url"], abs_state),
        ("kosync" in states, "koreader-logo.svg", "KoSync", None, states.get("kosync")),
        ("storyteller" in states, "Storyteller_Logo.png", "Storyteller", None, states.get("storyteller")),
        (
            mapping["grimmory_url"] or mapping["grimmory_state"],
            "grimmory.png", mapping["grimmory_label"], mapping["grimmory_url"], mapping["grimmory_state"],
        ),
        (mapping["hardcover_linked"], "hardcover.svg", "Hardcover", mapping["hardcover_url"], None),
        (mapping["bookfusion_linked"], "bookfusion-logo.svg", "BookFusion", None, states.get("bookfusion")),
    )
    return [
        {"icon": icon, "name": name, "url": url, "progress": percent(state)}
        for present, icon, name, url, state in candidates if present
    ]


def _sync_gap(states):
    """Describe the apps furthest apart, or return None when they agree."""
    names = {
        "abs": "Audiobookshelf", "absebook": "Audiobookshelf ebook", "storyteller": "Storyteller", "kosync": "KoSync",
        "grimmory": grimmory_label("default"), "grimmory2": grimmory_label("2"),
    }
    positions = sorted(
        ((state.percentage or 0) * 100, names[state.client_name]) for state in states if state.client_name in names
    )
    if len(positions) < 2:
        return None
    (low, behind), (high, ahead) = positions[0], positions[-1]
    if round(high - low, 1) <= OUT_OF_SYNC_PERCENT:
        return None
    return f"{ahead} and {behind} are {high - low:.0f}% apart"


def _up_next(tbr_items, waiting):
    """Put prioritized Want to Read items first, then unstarted books, then the rest of the list."""
    def from_tbr(item):
        return {
            "title": item.title, "url": f"/reading/tbr/{item.id}", "cover_url": item.cover_url,
            "note": "Top of your list" if item.priority else "Want to Read",
        }

    def from_book(mapping):
        hours = mapping["duration"] / 3600
        return {
            "title": mapping["title"], "url": f"/reading/book/{mapping['id']}?from=dashboard",
            "cover_url": mapping["cover_url"], "note": f"{hours:.1f} hours" if hours else "Not started",
        }

    prioritized = [item for item in tbr_items if item.priority]
    rest = [item for item in tbr_items if not item.priority]
    linked = {item.book_id for item in prioritized}
    books = [mapping for mapping in waiting if mapping["id"] not in linked]
    shown = {mapping["id"] for mapping in books}
    ordered = (
        [from_tbr(item) for item in prioritized]
        + [from_book(mapping) for mapping in books]
        + [from_tbr(item) for item in rest if item.book_id is None or item.book_id not in shown]
    )
    return ordered[:UP_NEXT_LIMIT]


def _year_summary(database_service):
    """Build the year strip from the goal and stats settings, or None when both are off."""
    show_goals = get_bool("READING_GOALS_ENABLED", True)
    show_stats = get_bool("READING_STATS_ENABLED", True)
    if not (show_goals or show_stats):
        return None
    service = ReadingStatsService(database_service)
    stats = service.get_year_stats(date.today().year)
    chart = None
    if show_stats:
        chart = stats if stats["books_finished"] else service.get_year_stats(stats["year"] - 1)
        if not chart["books_finished"]:
            chart = None
    return {"stats": stats, "chart": chart, "show_goals": show_goals, "show_stats": show_stats}


@dashboard_bp.route("/")
def index():
    """Render what needs attention, what is being read, and what could come next."""
    container = get_container()
    database_service = get_database_service()

    all_books = database_service.get_all_books()
    reading, _, _ = database_service.get_dashboard_page(
        page=1, page_size=CONTINUE_LIMIT, search="", filter_name="currently_reading", sort="last_sync", direction="desc",
    )
    attention = [
        book for book in all_books
        if book.status in PROCESSING_STATUSES or (book.status in ("paused", "dnf") and book.activity_flag)
    ]
    newest_first = sorted(all_books, key=lambda book: book.id or 0, reverse=True)
    # A newly matched book is active before any app reports progress.
    unstarted = [book for status in ("active", "not_started") for book in newest_first if book.status == status]
    finished = [book for book in all_books if book.status == "completed" and book.finished_at]
    last_finished = max(finished, key=lambda book: str(book.finished_at), default=None)

    candidates = {book.id: book for book in [*attention, *reading, *unstarted, *([last_finished] if last_finished else [])]}
    # Fetch all states at once to avoid N+1 queries
    states_by_book = database_service.get_states_by_book(list(candidates))

    def progress_of(book):
        return ReadingService.max_progress(states_by_book.get(book.id, []))

    reading = [book for book in reading if book.status == "active" and 0 < progress_of(book) < 1]
    out_of_sync = [
        book for book in unstarted if 0 < progress_of(book) < 1 and _sync_gap(states_by_book.get(book.id, []))
    ]
    waiting = [book for book in unstarted if not progress_of(book)][:UP_NEXT_LIMIT]
    books = list({
        book.id: book for book in [*attention, *reading, *out_of_sync, *waiting, *([last_finished] if last_finished else [])]
    }.values())

    book_ids = [book.id for book in books]
    filenames = {name for book in books for name in (book.ebook_filename, book.original_ebook_filename) if name}

    # Fire date sync in a background thread so it doesn't block page render.
    # Results will be visible on the next dashboard load.
    _THROTTLE_KEY = "dashboard_date_sync_last_run"
    _THROTTLE_SECONDS = 300
    last_run_raw = database_service.get_setting(_THROTTLE_KEY)
    try:
        last_run = float(last_run_raw) if last_run_raw else 0.0
    except (TypeError, ValueError):
        last_run = 0.0

    if (time.time() - last_run) >= _THROTTLE_SECONDS:
        database_service.set_setting(_THROTTLE_KEY, str(time.time()))

        def _run_date_sync():
            try:
                rds = container.reading_date_service()
                ac_stats = rds.auto_complete_finished_books(container)
                if ac_stats["completed"]:
                    logger.info(f"Auto-completed {ac_stats['completed']} book(s) at 100% progress")
            except Exception:
                logger.exception("Background auto-complete failed")

        threading.Thread(target=_run_date_sync, daemon=True).start()

    abs_service = get_abs_service()

    # Fetch ABS metadata once for the whole dashboard (single API call)
    abs_metadata_by_id = {}
    try:
        all_abs_books = abs_service.get_audiobooks()
        for ab in all_abs_books:
            ab_id = ab.get("id")
            if ab_id:
                metadata = ab.get("media", {}).get("metadata", {})
                abs_metadata_by_id[ab_id] = {
                    "subtitle": metadata.get("subtitle") or "",
                    "author": metadata.get("authorName") or "",
                }
    except Exception as e:
        logger.warning(f"Could not fetch ABS metadata for dashboard enrichment: {e}")

    # Fetch all hardcover details at once
    all_hardcover = database_service.get_hardcover_details_for_books(book_ids)
    hardcover_by_book = {h.book_id: h for h in all_hardcover}

    # Fetch Grimmory metadata for ebook-only title/author enrichment
    enabled_bl_ids = get_enabled_grimmory_server_ids()
    grimmory_sources = database_service.get_grimmory_sources_by_book(book_ids)
    grimmory_by_filename = database_service.get_grimmory_by_filename(enabled_server_ids=enabled_bl_ids, filenames=filenames)
    grimmory_by_filename_all = database_service.get_grimmory_by_filename(filenames=filenames)  # unfiltered fallback

    integrations = {}
    sync_clients = container.sync_clients()
    for client_name, client in sync_clients.items():
        integrations[client_name.lower()] = client.is_configured()

    # Show the service when either instance is configured.
    if integrations.get("grimmory2") and not integrations.get("grimmory"):
        integrations["grimmory"] = True

    integrations["bookfusion"] = bookfusion_enabled()

    # Bulk-fetch BookFusion link data (avoid N+1)
    # Always load persisted state so books show links/highlights even when BF client is unconfigured
    bf_linked_ids = set()
    bf_progress_ids = set()
    try:
        bf_linked_ids = database_service.get_bookfusion_linked_book_ids(book_ids)
        if BookFusionReader.has_account():
            bf_progress_ids = database_service.get_bookfusion_progress_book_ids(book_ids)
    except Exception as e:
        logger.warning(f"Could not fetch BookFusion link data: {e}")

    # Bulk-fetch Storyteller submission statuses (avoid N+1)
    st_submissions_by_book = {}
    if integrations.get("storyteller"):
        try:
            st_submissions_by_book = database_service.get_all_storyteller_submissions_latest(book_ids)
        except Exception as e:
            logger.warning(f"Could not fetch Storyteller submissions: {e}")

    # Bulk-fetch latest jobs for books in pending/processing/retry states (avoid N+1)
    job_status_book_ids = [book.id for book in books if book.status in PROCESSING_STATUSES]
    jobs_by_book = database_service.get_latest_jobs_bulk(job_status_book_ids)

    mappings = []
    source_metadata_updates = []

    for book in books:
        states = states_by_book.get(book.id, [])
        state_by_client = {state.client_name: state for state in states}

        sync_mode = book.sync_mode
        if sync_mode == "ebook_only":
            book_type = "ebook-only"
        elif not book.ebook_filename:
            book_type = "audio-only"
        else:
            book_type = "linked"

        # bl_meta: filtered to enabled instances (used for covers/deep-links)
        source_id = grimmory_sources.get(book.id)
        bl_meta = find_grimmory_metadata(book, grimmory_by_filename, source_id)

        # bl_meta_enrichment: unfiltered fallback for title/author (stale metadata is fine)
        bl_meta_enrichment = bl_meta or find_grimmory_metadata(book, grimmory_by_filename_all, source_id)

        # Skip ABS metadata enrichment for ebook-only books (synthetic ID won't resolve)
        if book_type == "ebook-only":
            abs_subtitle = ""
            abs_author = (bl_meta_enrichment and bl_meta_enrichment.authors) or book.author or ""
        else:
            _abs_meta = abs_metadata_by_id.get(book.abs_id, {})
            abs_subtitle = _abs_meta.get("subtitle", "") or book.subtitle or ""
            abs_author = _abs_meta.get("author", "") or book.author or ""

        expected_metadata = {field: getattr(book, field) for field in ("title", "author", "subtitle")}
        enriched_title = book.title
        if bl_meta_enrichment and bl_meta_enrichment.title:
            filenames = {name for name in (book.ebook_filename, book.original_ebook_filename) if name}
            if book.title in filenames | {Path(name).stem for name in filenames}:
                enriched_title = bl_meta_enrichment.title

        changes = {
            field: value for field, value in (
                ("title", enriched_title), ("author", abs_author if book_type != "ebook-only" else None),
                ("subtitle", abs_subtitle),
            ) if value and value != expected_metadata[field]
        }
        if changes:
            source_metadata_updates.append((book.id, expected_metadata, changes))

        display_title = book.title_override or enriched_title
        display_author = book.author_override or abs_author

        mapping = {
            "id": book.id,
            "abs_id": book.abs_id,
            "title": display_title,
            "abs_author": display_author,
            "ebook_filename": book.ebook_filename,
            "calibre_filename": getattr(book, "calibre_filename", None),
            "status": book.status,
            "duration": book.duration or 0,
            "finished_at": book.finished_at,
            "rating": book.rating,
            "storyteller_submission_status": None,
            "states": {},
        }

        # Storyteller submission status (from bulk-fetched dict)
        st_submission = st_submissions_by_book.get(book.id)
        if st_submission:
            mapping["storyteller_submission_status"] = st_submission.status

        if book.status in PROCESSING_STATUSES:
            job = jobs_by_book.get(book.id)
            if job:
                mapping["job_progress"] = round(job.progress * 100, 1) if job.progress is not None else None
                mapping["job_phase"] = job.phase
                mapping["job_error"] = job.last_error if job.phase in ("Interrupted", "Restarted") else None

        latest_update_time = 0

        for client_name, state in state_by_client.items():
            if state.last_updated and state.last_updated > latest_update_time:
                latest_update_time = state.last_updated

            mapping["states"][client_name] = {
                "timestamp": state.timestamp or 0,
                "percentage": round(state.percentage * 100, 1) if state.percentage else 0,
                "last_updated": state.last_updated,
            }

        hardcover_details = hardcover_by_book.get(book.id)
        linked_hardcover = (
            hardcover_details if hardcover_details and hardcover_details.matched_by != "cover_picker" else None
        )
        mapping["hardcover_linked"] = linked_hardcover is not None
        hardcover_ref = linked_hardcover and (linked_hardcover.hardcover_slug or linked_hardcover.hardcover_book_id)
        mapping["hardcover_url"] = get_hardcover_book_url(hardcover_ref) if hardcover_ref else None

        # Platform deep links
        if book_type != "ebook-only" and book.abs_id and not book.abs_id.startswith("bf-"):
            abs_base = get_service_web_url("ABS") or (
                abs_service.abs_client.base_url if abs_service.is_available() else ""
            )
            mapping["abs_url"] = f"{abs_base}/item/{book.abs_id}" if abs_base else None
        else:
            mapping["abs_url"] = None

        # Grimmory deep links (from pre-built lookup — avoids per-book fuzzy matching)
        mapping["grimmory_url"] = None
        instance_id = bl_meta.server_id if bl_meta else (
            "2" if "grimmory2" in state_by_client and "grimmory" not in state_by_client else "default"
        )
        mapping["grimmory_state"] = mapping["states"].get("grimmory2" if instance_id == "2" else "grimmory")
        mapping["grimmory_label"] = grimmory_label(instance_id)
        bl_id = bl_meta.raw_metadata_dict.get("id") if bl_meta else None
        if bl_id:
            bl_prefix = f"GRIMMORY{'_2' if bl_meta.server_id == '2' else ''}"
            bl_web = get_service_web_url(bl_prefix)
            mapping["grimmory_url"] = f"{bl_web}/book/{bl_id}?tab=view" if bl_web else None

        mapping["bookfusion_linked"] = (
            book.id in bf_linked_ids or book.id in bf_progress_ids or (book.abs_id or "").startswith("bf-")
        )

        mapping["unified_progress"] = ReadingService.max_progress(state_by_client.values(), as_percent=True)
        mapping["last_sync"] = _sync_age(latest_update_time)
        mapping["sync_gap"] = _sync_gap(states)
        mapping["apps"] = _app_links(mapping)

        covers = resolve_book_covers(
            book,
            book_type,
            grimmory_meta=bl_meta,
            hardcover_details=hardcover_details,
        )
        mapping["cover_url"] = covers["cover_url"]

        mappings.append(mapping)

    for book_id, expected, changes in source_metadata_updates:
        database_service.update_source_metadata(book_id, expected=expected, changes=changes)

    # KOReader books that have progress but no match yet
    unlinked_reading = []
    kosync_active = os.environ.get("KOSYNC_ENABLED", "").lower() in ("true", "1", "yes", "on") or os.environ.get(
        "KOSYNC_SERVER", ""
    )
    if kosync_active:
        try:
            unlinked_reading = [
                float(doc.percentage) for doc in database_service.get_unlinked_kosync_documents() if doc.percentage
            ]
        except Exception:
            logger.warning("Could not load unmatched KOReader books", exc_info=True)

    detected_books = []
    try:
        detected_books = _group_detected_pairings(database_service.get_active_detected_books())
    except Exception:
        logger.warning("Could not load untracked books", exc_info=True)

    tbr_items = []
    try:
        tbr_items = list(database_service.get_tbr_items())
    except Exception:
        logger.warning("Could not load Want to Read", exc_info=True)

    year = None
    if all_books:
        try:
            year = _year_summary(database_service)
        except Exception:
            logger.warning("Could not load reading stats", exc_info=True)

    mapping_by_id = {mapping["id"]: mapping for mapping in mappings}
    reading_books = [mapping_by_id[book.id] for book in reading]

    return render_template(
        "index.html",
        mappings=mappings,
        reading_books=reading_books,
        attention_books=[mapping_by_id[book.id] for book in attention],
        out_of_sync_books=[mapping_by_id[book.id] for book in out_of_sync],
        last_finished=mapping_by_id[last_finished.id] if last_finished else None,
        up_next=_up_next(tbr_items, [mapping_by_id[book.id] for book in waiting]),
        tbr_count=len(tbr_items),
        has_books=bool(all_books),
        year=year,
        integrations=integrations,
        app_version=APP_VERSION,
        unlinked_reading=unlinked_reading,
        detected_books=detected_books[:FOUND_LIMIT],
        detected_count=len(detected_books),
    )
