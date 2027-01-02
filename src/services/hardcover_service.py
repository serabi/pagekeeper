"""Link a local book and deliver confirmed changes to its Hardcover account."""

import logging
import math
import threading
import time
from contextlib import contextmanager

from src.api.hardcover_client import HardcoverClient, hardcover_credentials
from src.db.models import HardcoverDetails, State
from src.services.hardcover_log_service import log_hardcover_action
from src.services.reading_progress import max_reading_progress
from src.services.write_tracker import record_write
from src.sync_clients.sync_client_interface import SyncResult
from src.utils.logging_utils import sanitize_exception, sanitize_log_data

logger = logging.getLogger(__name__)

HC_WANT_TO_READ = 1
HC_CURRENTLY_READING = 2
HC_READ = 3
HC_PAUSED = 4
HC_DNF = 5
HC_IGNORED = 6

PROGRESS_START_THRESHOLD = 0.02
PROGRESS_COMPLETE_THRESHOLD = 0.99

LOCAL_TO_HC_STATUS = {
    "not_started": HC_WANT_TO_READ,
    "active": HC_CURRENTLY_READING,
    "completed": HC_READ,
    "paused": HC_PAUSED,
    "dnf": HC_DNF,
}

# Serialize the scheduler and interactive actions without holding a database transaction over HTTP.
_LINK_LOCKS = tuple(threading.RLock() for _ in range(64))


@contextmanager
def hardcover_lock(book_id, *, blocking=True):
    lock = _LINK_LOCKS[book_id % len(_LINK_LOCKS)]
    if not lock.acquire(blocking=blocking):
        yield False
        return
    try:
        with hardcover_credentials():
            yield True
    finally:
        lock.release()


def progress_mode(book, details):
    return details.progress_mode or ("pages" if book.sync_mode == "ebook_only" else "seconds")


class HardcoverService:
    def __init__(self, hardcover_client: HardcoverClient, database_service, abs_client=None):
        self.hardcover_client = hardcover_client
        self.database_service = database_service
        self.abs_client = abs_client

    def is_configured(self) -> bool:
        return self.hardcover_client.is_configured()

    def _details(self, book_id):
        details = self.database_service.get_hardcover_details(book_id)
        if details and details.hardcover_book_id and details.matched_by != "cover_picker":
            return details
        return None

    def _log(self, book, action, detail=None, error=None, direction="push"):
        log_hardcover_action(
            self.database_service, book_id=book.id, abs_id=book.abs_id, book_title=sanitize_log_data(book.title),
            direction=direction, action=action, detail=detail, success=error is None, error_message=error,
        )

    @staticmethod
    def select_edition_id(book, details):
        mode = progress_mode(book, details)
        if mode == "none":
            return None
        if mode == "seconds" and details.hardcover_audio_edition_id:
            return details.hardcover_audio_edition_id
        return details.hardcover_edition_id

    def resolve_editions(self, details):
        """Fill missing format pairs. A failed lookup leaves unknown values retryable."""
        need_pages = not details.hardcover_pages or (details.hardcover_pages > 0 and not details.hardcover_edition_id)
        need_audio = details.hardcover_audio_seconds is None or (
            details.hardcover_audio_seconds > 0 and not details.hardcover_audio_edition_id
        )
        if details.progress_mode == "none" or not (need_pages or need_audio):
            return True
        editions = self.hardcover_client.get_all_editions(int(details.hardcover_book_id))
        if not isinstance(editions, dict):
            return False
        if need_pages:
            page = next((editions[fmt] for fmt in ("ebook", "physical")
                         if (editions.get(fmt) or {}).get("id") and (editions[fmt].get("pages") or 0) > 0), None)
            details.hardcover_pages = page["pages"] if page else -1
            if page:
                details.hardcover_edition_id = str(page["id"])
        if need_audio:
            audio = editions.get("audio") or {}
            if audio.get("id") and (audio.get("audio_seconds") or 0) > 0:
                details.hardcover_audio_edition_id = str(audio["id"])
                details.hardcover_audio_seconds = audio["audio_seconds"]
            else:
                details.hardcover_audio_seconds = 0
        self.database_service.save_hardcover_details(details)
        return True

    def _check_account(self, details):
        account = self.hardcover_client.get_user_id()
        if not account:
            raise RuntimeError("Could not check the Hardcover account")
        if details.hardcover_user_id and account != details.hardcover_user_id:
            raise RuntimeError("Hardcover account changed. Relink this book to continue.")
        if not details.hardcover_user_id:
            # Verify legacy cached IDs once before binding them to the current account.
            if details.hardcover_user_book_id:
                remote = self.hardcover_client.find_user_book(int(details.hardcover_book_id))
                if not remote or remote["id"] != details.hardcover_user_book_id:
                    raise RuntimeError("Hardcover library entry changed. Relink this book to continue.")
            details.hardcover_user_id = account
            self.database_service.save_hardcover_details(details)

    def _write_status(self, book, details, status_id, action):
        previous = details.hardcover_status_id
        edition = self.select_edition_id(book, details)
        info = {"from": previous, "to": status_id}
        try:
            result = self.hardcover_client.update_status(
                int(details.hardcover_book_id), status_id, int(edition) if edition else None,
            )
            if not result or not result.get("id") or result.get("status_id") != status_id:
                raise RuntimeError("Hardcover did not confirm the status change")
            if details.hardcover_user_book_id and result["id"] != details.hardcover_user_book_id:
                raise RuntimeError("Hardcover returned a different library entry")
        except Exception as exc:
            self._log(book, action, info, sanitize_exception(exc))
            return False

        details.hardcover_user_book_id = result["id"]
        details.hardcover_status_id = status_id
        details.pending_status_id = None
        self.database_service.save_hardcover_details(details)
        self._log(book, action, info)
        record_write("Hardcover", book.id, {"status": status_id})
        return True

    def _ensure_user_book(self, book, details):
        self._check_account(details)
        if details.hardcover_user_book_id:
            if details.pending_link:
                details.pending_link = False
                self.database_service.save_hardcover_details(details)
            return True
        remote = self.hardcover_client.find_user_book(int(details.hardcover_book_id))
        if remote:
            details.hardcover_user_book_id = remote["id"]
            details.hardcover_status_id = remote.get("status_id")
            self._log(book, "adopt_user_book", {"user_book_id": remote["id"]}, direction="pull")
            reads = remote.get("user_book_reads") or []
            if reads and details.pending_link and not book.current_read_start_id:
                read = reads[0]
                if not read.get("finished_at") or book.status == "completed":
                    details.hardcover_user_book_read_id = read.get("id")
                    self._fill_missing_dates(book, read)
        else:
            status = details.pending_status_id or LOCAL_TO_HC_STATUS.get(book.status, HC_WANT_TO_READ)
            action = "status_update" if details.pending_status_id else "create_user_book"
            if not self._write_status(book, details, status, action):
                return False
        details.pending_link = False
        self.database_service.save_hardcover_details(details)
        return True

    def _fill_missing_dates(self, book, read):
        dates = {key: read[key] for key in ("started_at", "finished_at") if read.get(key) and not getattr(book, key)}
        if not dates:
            return
        started = dates.get("started_at", book.started_at)
        finished = dates.get("finished_at", book.finished_at)
        if started and finished and started > finished:
            return
        self.database_service.update_book_reading_fields(book.id, **dates)
        for key, value in dates.items():
            setattr(book, key, value)

    def push_local_status(self, book, status_label):
        status = LOCAL_TO_HC_STATUS.get(status_label)
        if not status:
            return None
        with hardcover_lock(book.id):
            details = self._details(book.id)
            if not details or (not self.is_configured() and not details.has_pending_sync):
                return None
            details.pending_status_id = status
            self.database_service.save_hardcover_details(details)
            if self.is_configured():
                self._deliver(book, details)
            return not details.has_pending_sync

    def push_progress(self, book, percentage):
        if not math.isfinite(percentage) or not 0 <= percentage <= 1:
            return SyncResult()
        with hardcover_lock(book.id):
            details = self._details(book.id)
            if not details or details.read_conflict or (not self.is_configured() and not details.has_pending_sync):
                return SyncResult()
            # A disabled integration must not replay an obsolete pending write when re-enabled.
            details.pending_progress = percentage
            if percentage < PROGRESS_COMPLETE_THRESHOLD:
                details.pending_completion = None
            if percentage >= PROGRESS_COMPLETE_THRESHOLD and book.status == "completed":
                # A completed read supersedes a failed earlier pause or resume.
                details.pending_status_id = None
            if percentage == 0 and book.status in ("not_started", "pending"):
                details.pending_status_id = None
                details.reread_after_id = None
            self.database_service.save_hardcover_details(details)
            return self._deliver(book, details) if self.is_configured() else SyncResult()

    def retry_pending(self, book_id):
        if not self.is_configured():
            return
        with hardcover_lock(book_id):
            details = self._details(book_id)
            if details and details.has_pending_sync:
                book = self.database_service.get_book_by_id(book_id)
                if book:
                    self._deliver(book, details)

    def _start_read(self, book, details):
        """Remember the last read before inserting, so an ambiguous response can be retried safely."""
        latest = self.hardcover_client.get_latest_read(details.hardcover_user_book_id)
        if latest is None:
            raise RuntimeError("Could not check the previous read")
        previous = latest.get("id", -1)
        if details.reread_after_id == 0:
            details.reread_after_id = previous
            self.database_service.save_hardcover_details(details)
        if previous != details.reread_after_id:
            if latest.get("finished_at") or latest.get("started_at") != book.started_at or previous < 1:
                raise RuntimeError("The latest Hardcover read changed. Check the link before retrying.")
            read_id = previous
        else:
            read_id = self.hardcover_client.create_read_with_dates(
                details.hardcover_user_book_id, started_at=book.started_at, edition_id=self.select_edition_id(book, details),
            )
        if not read_id:
            self._log(book, "reread", error="Hardcover did not confirm the new reading session")
            return False
        details.hardcover_user_book_read_id = read_id
        details.reread_after_id = None
        self.database_service.save_hardcover_details(details)
        self._log(book, "reread", {"read_id": read_id})
        return True

    def _deliver(self, book, details):
        try:
            if not self._ensure_user_book(book, details):
                return SyncResult()
            if details.reread_after_id is not None and not self._start_read(book, details):
                return SyncResult()
            if details.pending_status_id:
                self._write_status(book, details, details.pending_status_id, "status_update")
            if details.pending_progress is not None:
                return self._write_progress(book, details)
        except Exception as exc:
            self._log(book, "delivery", error=sanitize_exception(exc))
            logger.warning("Hardcover delivery pending for book %s: %s", book.id, sanitize_exception(exc))
        return SyncResult()

    def _write_progress(self, book, details):
        pct = details.pending_progress
        finished = pct >= PROGRESS_COMPLETE_THRESHOLD
        mode = progress_mode(book, details)
        audio = mode == "seconds"
        if mode == "none":
            units = 0
        else:
            units = details.hardcover_audio_seconds if audio else details.hardcover_pages
            selected = details.hardcover_audio_edition_id if audio else details.hardcover_edition_id
            if units is None or (units > 0 and not selected) or (not audio and not units):
                if not self.resolve_editions(details):
                    self._log(book, "progress", error="Could not load Hardcover editions")
                    return SyncResult()
                units = details.hardcover_audio_seconds if audio else details.hardcover_pages
        edition = self.select_edition_id(book, details)
        result = SyncResult()
        if units > 0 and edition:
            position = units if finished else int(units * pct)
            if not audio and pct > 0:
                position = max(1, position)

            def remember_completion(read_id, started_at, finished_at):
                # Persist the effective dates before the mutation, including any live start or default finish.
                details.hardcover_user_book_read_id = read_id
                details.pending_completion = {**dates, "started_at": started_at, "finished_at": finished_at}
                self.database_service.save_hardcover_details(details)

            dates = details.pending_completion or {"started_at": book.started_at, "finished_at": book.finished_at}
            expected = details.hardcover_user_book_read_id
            if details.pending_completion and not expected:
                expected = 0
            response = self.hardcover_client.update_progress(
                details.hardcover_user_book_id, 0 if audio else position, edition_id=edition,
                is_finished=finished, current_percentage=pct, **dates,
                **({"before_complete": remember_completion} if finished else {}),
                **({"expected_read_id": expected} if expected is not None else {}),
                **({"audio_seconds": units} if audio else {}),
            )
            if response and response.get("protected"):
                if response.get("date_conflict"):
                    details.hardcover_user_book_read_id = response["read_id"]
                details.read_conflict = pct > 0
                details.pending_progress = details.pending_completion = None
                self.database_service.save_hardcover_details(details)
                return SyncResult()
            if not response or not response.get("success") or not response.get("read_id"):
                self._log(book, "progress", {"percentage": pct}, "Hardcover did not confirm progress")
                return result

            actual_pct = position / units
            values = {"progress_seconds": position, "total_seconds": units} if audio else {
                "pages": position, "total_pages": units,
            }
            values["pct"] = actual_pct
            now = time.time()
            self.database_service.save_state(State(
                book_id=book.id, abs_id=book.abs_id, client_name="hardcover",
                percentage=actual_pct, timestamp=now, last_updated=now,
            ))
            details.hardcover_user_book_read_id = response["read_id"]
            record_write("Hardcover", book.id, values)
            result = SyncResult(actual_pct, True, values, state_saved=True)

        details.read_conflict = False
        details.pending_progress = details.pending_completion = None
        current = details.hardcover_status_id
        next_status = None
        if not details.pending_status_id and book.status not in ("paused", "dnf"):
            if finished and current != HC_READ and (current != HC_DNF or book.status == "completed"):
                next_status = HC_READ
            elif pct > PROGRESS_START_THRESHOLD and current in (HC_WANT_TO_READ, HC_PAUSED):
                next_status = HC_CURRENTLY_READING
        if next_status:
            details.pending_status_id = next_status
        self.database_service.save_hardcover_details(details)
        if next_status:
            self._write_status(book, details, next_status, "status_transition")
        result.updated_state["status"] = details.hardcover_status_id
        return result

    def push_local_rating(self, book, rating):
        if not self.is_configured():
            return {"hardcover_synced": False, "hardcover_error": "Hardcover not configured"}
        with hardcover_lock(book.id):
            details = self._details(book.id)
            if not details:
                return {"hardcover_synced": False, "hardcover_error": "Book is not linked to Hardcover"}
            try:
                if not self._ensure_user_book(book, details):
                    raise RuntimeError("Could not resolve Hardcover library entry")
                value = None if rating is None else round(min(max(float(rating), 0), 5) * 2) / 2
                result = self.hardcover_client.update_user_book(details.hardcover_user_book_id, {"rating": value})
                if not result or result.get("id") != details.hardcover_user_book_id:
                    raise RuntimeError("Hardcover rejected rating update")
                record_write("Hardcover", book.id, {"rating": rating})
                self._log(book, "rating", {"rating": rating})
                return {"hardcover_synced": True, "hardcover_error": None}
            except Exception as exc:
                self._log(book, "rating", {"rating": rating}, sanitize_exception(exc))
                return {"hardcover_synced": False, "hardcover_error": sanitize_exception(exc)}

    def unlink(self, book_id):
        with hardcover_lock(book_id):
            return self.database_service.unlink_hardcover(book_id)

    def link(self, book, match, *, matched_by="manual", mode=None):
        with hardcover_lock(book.id):
            # A reread or unlink may have completed while the picker fetched editions.
            book = self.database_service.get_book_by_id(book.id)
            if not book:
                raise ValueError("This book is no longer in PageKeeper.")
            previous = self.database_service.get_hardcover_details(book.id)
            if matched_by != "manual" and (previous or book.hardcover_auto_match_disabled):
                return previous
            if previous and previous.pending_completion:
                raise ValueError("Wait for Hardcover to confirm the finish or unlink to cancel it before changing editions.")
            if previous and previous.read_conflict and previous.hardcover_book_id == str(match["book_id"]):
                raise ValueError("Check the latest Hardcover read, then unlink before matching this book again.")
            edition = str(match["edition_id"]) if match.get("edition_id") else None
            details = HardcoverDetails(
                book_id=book.id, abs_id=book.abs_id, hardcover_book_id=str(match["book_id"]),
                hardcover_slug=match.get("slug"), matched_by=matched_by, isbn=match.get("isbn"), asin=match.get("asin"),
                hardcover_cover_url=match.get("cached_image"),
                hardcover_edition_id=edition if mode != "seconds" else None,
                hardcover_pages=-1 if mode == "seconds" else match.get("pages"),
                hardcover_audio_edition_id=edition if match.get("audio_seconds") else None,
                hardcover_audio_seconds=match.get("audio_seconds"),
            )
            details.progress_mode = mode
            details.pending_link = True
            progress = max_reading_progress(self.database_service.get_states_for_book(book.id))
            if progress > 0 and mode != "none":
                details.pending_progress = progress
            if previous and previous.hardcover_book_id == details.hardcover_book_id:
                details.hardcover_cover_url = details.hardcover_cover_url or previous.hardcover_cover_url
                # Changing format preserves the exact account and reading session, even with an empty queue.
                details.hardcover_user_id = previous.hardcover_user_id
                details.hardcover_user_book_id = previous.hardcover_user_book_id
                details.hardcover_user_book_read_id = previous.hardcover_user_book_read_id
                details.hardcover_status_id = previous.hardcover_status_id
                details.pending_status_id = previous.pending_status_id
                details.reread_after_id = previous.reread_after_id
                if previous.pending_progress is not None:
                    details.pending_progress = previous.pending_progress
            if (book.current_read_start_id and mode != "none" and not details.hardcover_user_book_read_id
                    and details.reread_after_id is None):
                details.reread_after_id = 0
                if book.status == "completed":
                    details.pending_progress = 1.0
            if not details.hardcover_user_id and not details.hardcover_user_book_id:
                details.hardcover_user_id = self.hardcover_client.get_user_id() if self.is_configured() else None
                if not details.hardcover_user_id:
                    raise ValueError("Could not verify the Hardcover account. Try linking again.")
            self.database_service.save_hardcover_details(details, replace=True)
            if self.is_configured():
                self._deliver(book, details)
            return details

    def find_match(self, book, *, preview=False):
        """Use provider identifiers when available, then local metadata. Only preview uncertain hits."""
        metadata = {}
        if (book.abs_id and not book.abs_id.startswith("bf-") and book.sync_mode != "ebook_only"
                and self.abs_client and self.abs_client.is_configured()):
            try:
                item = self.abs_client.get_item_details(book.abs_id) or {}
                metadata = (item.get("media") or {}).get("metadata") or {}
            except Exception as exc:
                logger.debug("Using local metadata for book %s: %s", book.id, sanitize_exception(exc))
        isbn = metadata.get("isbn")
        asin = metadata.get("asin")
        title = book.title_override or book.title or metadata.get("title")
        author = book.author_override or book.author or metadata.get("authorName")
        for key, value, search in (
            ("isbn", isbn, self.hardcover_client.search_by_isbn),
            ("asin", asin, self.hardcover_client.search_by_asin),
        ):
            if value:
                match = search(value)
                if match:
                    return {**match, "isbn": isbn, "asin": asin, "matched_by": key, "author": author}

        if title and author:
            match = self.hardcover_client.search_by_title_author(title, author)
            if match:
                exact = (match.get("title") or "").strip().casefold() == title.strip().casefold()
                authors = {name.strip().casefold() for name in match.get("authors", [])}
                if preview or (exact and author.strip().casefold() in authors):
                    return {**match, "matched_by": "title_author", "author": author}
        if preview and title:
            match = self.hardcover_client.search_by_title_author(title, "")
            if match:
                return {**match, "matched_by": "title", "author": author}
        return None

    def automatch_hardcover(self, book):
        if not self.is_configured() or book.hardcover_auto_match_disabled or self.database_service.get_hardcover_details(book.id):
            return
        match = self.find_match(book)
        if match:
            self.link(book, match, matched_by=match["matched_by"])
