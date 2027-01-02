"""Shared progress rules for local reading decisions and external destinations."""

import logging
import time

from src.db.models import State
from src.sync_clients.sync_client_interface import LocatorResult, UpdateProgressRequest, progress_clients_for_book

logger = logging.getLogger(__name__)


def max_reading_progress(states):
    """A push-only destination can round, lag or retain progress from an older read."""
    sources = [
        state for state in states
        if getattr(state, "client_name", None) != "hardcover" and getattr(state, "percentage", None) is not None
    ]
    manual = next((s for s in sources if getattr(s, "client_name", None) == "manual"), None)
    if manual and manual.last_updated:
        # An explicit correction supersedes old snapshots, including stale finishes.
        sources = [s for s in sources if (s.last_updated or 0) > manual.last_updated] or [manual]
    return max((float(state.percentage) for state in sources), default=0.0)


def is_reader_mapped(book, name):
    key = name.lower()
    if key == "abs":
        return bool(book.abs_id and not book.abs_id.startswith("bf-") and book.sync_mode != "ebook_only")
    if key == "absebook":
        return bool(book.ebook_item_id or book.abs_ebook_item_id or (
            book.sync_mode == "ebook_only" and book.abs_id and not book.abs_id.startswith("bf-")
        ))
    if key == "storyteller":
        return bool(book.storyteller_uuid)
    if key == "kosync":
        return bool(book.kosync_doc_id)
    if key.startswith("grimmory"):
        if key.endswith("audio"):
            source = (book.grimmory_audio_source_id or "").split(":")[0]
            return bool(source) and key == ("grimmoryaudio" if source == "default" else f"grimmory{source}audio")
        return bool(book.original_ebook_filename or book.ebook_filename)
    return True


def push_reading_progress(database, book, container, percentage, *, completing=False):
    """Return delivery warnings separately from the already-saved local change."""
    request = UpdateProgressRequest(LocatorResult(percentage), txt="Book finished" if completing else None)
    warnings = {}
    failed = []
    for name, client in progress_clients_for_book(book, container.sync_clients()):
        key = name.lower()
        if not is_reader_mapped(book, name):
            continue
        if key == "hardcover" and not database.get_hardcover_details(book.id):
            continue
        try:
            if key != "hardcover" and not client.is_configured():
                continue
            if key in ("abs", "absebook") and percentage > 0:
                # A manual percentage has neither an audio timestamp nor an EPUB location.
                if not completing:
                    continue
                item_id = book.abs_id if key == "abs" else book.ebook_item_id or book.abs_ebook_item_id or book.abs_id
                success = client.abs_client.mark_finished(item_id)
            else:
                if key.startswith("grimmory") and not key.endswith("audio"):
                    filename = book.original_ebook_filename or book.ebook_filename
                    if not client.grimmory_client.find_book_by_filename(filename):
                        continue
                result = client.update_progress(book, request)
                if key == "hardcover":
                    details = database.get_hardcover_details(book.id)
                    if details and details.has_pending_sync:
                        warnings["hardcover_pending"] = True
                    elif details and details.read_conflict:
                        warnings["hardcover_protected"] = True
                    continue
                success = result and result.success
            if not success:
                failed.append(name)
            elif completing:
                now = time.time()
                database.save_state(State(
                    abs_id=book.abs_id, book_id=book.id, client_name=key, percentage=1.0,
                    timestamp=now, last_updated=now,
                ))
        except Exception as exc:
            logger.warning("Could not send reading progress to %s: %s", name, exc)
            failed.append(name)
    if failed:
        warnings["failed_clients"] = failed
    return warnings
