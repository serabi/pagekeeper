import logging
import math
import os
import threading
import time
from datetime import UTC, datetime

from src.api.libby_client import LibbyClient
from src.db.models import Book, State
from src.sync_clients.sync_client_interface import ServiceState, SyncClient, SyncResult, UpdateProgressRequest
from src.utils.ebook_utils import EbookParser
from src.utils.logging_utils import sanitize_log_data

logger = logging.getLogger(__name__)

# Never hit Libby more often than this, even on targeted syncs.
MIN_FETCH_GAP = 60
# Give up (and cool down) after this many consecutive failed refresh cycles.
MAX_CONSECUTIVE_FAILURES = 5
AUTO_DISABLE_COOLDOWN_SECS = 1800


class LibbySyncClient(SyncClient):
    """Libby reader-position client — read-only leader.

    Positions come from two stores, tried in order:
      1. legacy sentry data store (cross-device, works for audiobooks)
      2. reader passport possession (web-reader sessions)

    Polling is throttled to LIBBY_POLL_MINS (default 60, floor 10);
    fetch_bulk_state serves its cache between polls. Consecutive failed
    cycles trigger exponential backoff honoring Retry-After and eventually
    an auto-disable cooldown so the integration degrades to "offline"
    instead of hammering a struggling API.
    """

    def __init__(self, libby_client: LibbyClient, ebook_parser: EbookParser, libby_service=None):
        super().__init__(ebook_parser)
        self.libby_client = libby_client
        self.libby_service = libby_service
        # psn_key -> {"pct": float, "reading_time": int|None}
        self._positions: dict[str, dict] = {}
        # psn_key -> passport response (re-issued near expiry)
        self._passport_cache: dict[str, tuple[dict, float]] = {}
        self._lock = threading.RLock()
        self._last_fetch = None
        self.shelf_status = "Shelf status has not been checked since PageKeeper started."
        self.position_status = "No reading progress refresh attempted."
        self.last_shelf_success = None
        self.last_position_success = None
        self.loan_count = None
        self._consecutive_failures = 0
        self._disabled_until = 0.0
        self._retry_after_until = 0.0

    # ── Capability ─────────────────────────────────────────────────

    def is_configured(self) -> bool:
        if time.time() < self._disabled_until:
            return False
        return self.libby_client.is_configured()

    def check_connection(self):
        if time.time() < max(self._retry_after_until, self._disabled_until):
            return False
        return self.libby_client.check_connection()

    def can_be_leader(self) -> bool:
        return True

    def get_supported_sync_types(self) -> set:
        """Libby loans cover both ebooks and audiobooks."""
        return {"audiobook", "ebook"}

    @property
    def auto_disabled(self) -> bool:
        return time.time() < self._disabled_until

    def _poll_secs(self) -> int:
        return self.libby_client.poll_mins * 60

    # ── Bulk fetch ─────────────────────────────────────────────────

    def status(self):
        shelf = self.shelf_status
        wait = max(self._retry_after_until, self._disabled_until) - time.time()
        if wait > 0:
            shelf += f" Refresh is paused after errors. Try again in {math.ceil(wait / 60)} minute(s)."
        return {
            "shelf": shelf,
            "positions": self.position_status,
            "last_shelf_success": self.last_shelf_success,
            "loan_count": self.loan_count,
            "last_position_success": self.last_position_success,
        }

    def refresh_connection(self, change):
        with self._lock:
            result = change()
            if not result.get("success"):
                return result
            self._last_fetch = None
            self._positions.clear()
            self._passport_cache.clear()
            self._disabled_until = 0
            self._retry_after_until = 0
            self._consecutive_failures = 0
            self.shelf_status = "Shelf connection is off."
            self.position_status = "Reading progress access is off."
            self.fetch_bulk_state()
            return result

    def refresh_shelf(self):
        with self._lock:
            if not self.libby_client.is_configured():
                return {"success": False, "detail": "Connect Libby before refreshing the shelf."}
            wait = max(self._retry_after_until, self._disabled_until) - time.time()
            if wait > 0:
                return {"success": False, "detail": f"Refresh is paused. Try again in {math.ceil(wait / 60)} minute(s)."}
            if self._fetch_bulk_state(force=True) is None:
                return {"success": False, "detail": self.status()["shelf"]}
            return {"success": True}

    def fetch_bulk_state(self, *, force=False) -> dict | None:
        """Poll one shelf snapshot per interval, including empty shelves."""
        with self._lock:
            return self._fetch_bulk_state(force)

    def _fetch_bulk_state(self, force):
        now = time.time()
        if not self.is_configured():
            return None
        if now < self._retry_after_until:
            return None
        if not force and self._last_fetch is not None and now - self._last_fetch < max(self._poll_secs(), MIN_FETCH_GAP):
            return dict(self._positions)

        self.libby_client.position_access_rejected = False
        self.libby_client.reader_throttled = False
        loans = self.libby_client.get_active_loans(force=True)
        if loans is None:
            self.shelf_status = "Shelf refresh failed. Existing loans are kept. Check the setup code connection."
            self.position_status = "Reading progress refresh paused until shelf access recovers."
            if self.libby_client.position_access_rejected is True:
                self.position_status = "Libby rejected reading progress access. Replace browser access and refresh the shelf."
            self._register_failure()
            return None

        fresh = {}
        self._passport_cache = {loan["psn_key"]: self._passport_cache[loan["psn_key"]] for loan in loans
                                if loan["psn_key"] in self._passport_cache}
        can_read = self.libby_client.can_read_positions
        if can_read:
            for loan in loans:
                if self._reader_blocked():
                    break
                try:
                    pct, seconds = self._read_loan_position(loan)
                except (AttributeError, KeyError, TypeError) as e:
                    logger.warning("Libby: unexpected position data for %s: %s",
                                   sanitize_log_data(loan["psn_key"]), type(e).__name__)
                    continue
                if pct is not None or seconds is not None:
                    fresh[loan["psn_key"]] = {"pct": pct, "reading_time": seconds}
            if self.libby_client.reader_throttled is True:
                self._retry_after_until = time.time() + max(self._retry_after_seconds(), MIN_FETCH_GAP)

        self._last_fetch = time.time()
        self._consecutive_failures = 0
        self._positions = fresh
        self.loan_count = len(loans)
        if not can_read:
            self.position_status = "Reading progress access is off. Add optional browser access to import it."
        elif any(position["pct"] is not None for position in fresh.values()):
            self.last_position_success = datetime.now(UTC).isoformat(timespec="seconds")
            self.position_status = "Reading progress fetched. PageKeeper can send percentages to compatible services."
        elif self.libby_client.position_access_rejected:
            self.position_status = "Libby rejected reading progress access. Replace browser access and refresh the shelf."
        elif loans:
            self.position_status = "No reading positions received. If you have read a loan, check or replace browser access."
        else:
            self.position_status = "No current loans to check for reading progress."

        if self.libby_service is not None:
            try:
                self.libby_service.refresh(loans, fresh)
            except Exception:
                logger.exception("Libby shelf processing failed")
                self.shelf_status = "Shelf received, but PageKeeper could not update the inbox. Refresh again to retry."
                return None if force else dict(fresh)
        self.last_shelf_success = datetime.now(UTC).isoformat(timespec="seconds")
        self.shelf_status = f"Shelf refreshed. {len(loans)} active loan(s)."
        if self.libby_service is not None:
            values = {"LIBBY_LAST_SHELF_SUCCESS": self.last_shelf_success}
            if any(position["pct"] is not None for position in fresh.values()):
                values["LIBBY_LAST_POSITION_SUCCESS"] = self.last_position_success
            self.libby_service.db.set_settings(values)
        return dict(fresh)

    def _retry_after_seconds(self):
        retry_after = self.libby_client.retry_after_seconds
        return retry_after if isinstance(retry_after, (int, float)) else 0

    def _register_failure(self):
        self._consecutive_failures += 1
        backoff = MIN_FETCH_GAP * 2 ** (self._consecutive_failures - 1)
        self._retry_after_until = time.time() + max(self._retry_after_seconds(), backoff)
        if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            self._disabled_until = time.time() + AUTO_DISABLE_COOLDOWN_SECS
            self._consecutive_failures = 0
            logger.error(
                "Libby: %d consecutive failed cycles — auto-disabling for %d minutes",
                MAX_CONSECUTIVE_FAILURES,
                AUTO_DISABLE_COOLDOWN_SECS // 60,
            )
        else:
            logger.warning(
                "Libby: cycle failed (%d/%d consecutive)",
                self._consecutive_failures,
                MAX_CONSECUTIVE_FAILURES,
            )

    def _reader_blocked(self):
        return self.libby_client.position_access_rejected is True or self.libby_client.reader_throttled is True

    def _read_loan_position(self, loan: dict) -> tuple[float | None, int | None]:
        """Resolve one loan's position: legacy store first, then possession."""
        card_id, title_id, media_type = loan["card_id"], loan["title_id"], loan["media_type"]

        legacy = self.libby_client.get_legacy_position(card_id, title_id, media_type)
        pct, reading_time = self._extract_position(legacy)
        if pct is not None or self._reader_blocked():
            return pct, reading_time

        passport = self._get_cached_passport(loan)
        if not passport or self._reader_blocked():
            return None, reading_time
        possession = self.libby_client.get_possession(passport["urls"]["possession"])
        pct, possession_reading_time = self._extract_position(possession)
        return pct, possession_reading_time if possession_reading_time is not None else reading_time

    @staticmethod
    def _extract_position(data: dict | None) -> tuple[float | None, int | None]:
        """Pull percentageOfBook + readingTime out of either store's payload."""
        if not isinstance(data, dict):
            return None, None
        pos = data.get("position")
        stats = data.get("statistics") or {}
        reading_time = stats.get("readingTime") if isinstance(stats, dict) else None
        try:
            seconds = float(reading_time) if not isinstance(reading_time, bool) else None
            reading_time = int(seconds) if seconds is not None and math.isfinite(seconds) and seconds >= 0 else None
        except (TypeError, ValueError, OverflowError):
            reading_time = None
        pct = pos.get("percentageOfBook") if isinstance(pos, dict) else None
        if isinstance(pct, bool):
            pct = None
        try:
            pct = float(pct)
        except (ValueError, TypeError):
            pct = None
        if pct is not None and (not math.isfinite(pct) or not 0 <= pct <= 1):
            pct = None
        return pct, reading_time

    def _get_cached_passport(self, loan: dict) -> dict | None:
        psn_key = loan["psn_key"]
        cached = self._passport_cache.get(psn_key)
        if cached:
            passport, issued_at = cached
            expires = passport.get("expires") or 0
            leeway = passport.get("leeway") or 0
            if time.time() < expires - leeway and time.time() - issued_at < 3600:
                return passport

        if not self.libby_client.can_read_positions:
            return None
        passport = self.libby_client.get_passport(loan["card_id"], loan["title_id"], loan.get("media_type") or "book")
        if self._reader_blocked():
            return None
        if isinstance(passport, dict) and isinstance(passport.get("urls"), dict) and passport["urls"].get("possession"):
            self._passport_cache[psn_key] = (passport, time.time())
            return passport
        logger.debug("Libby: no passport for %s", sanitize_log_data(psn_key))
        return None

    # ── SyncClient contract ────────────────────────────────────────

    def get_service_state(
        self, book: Book, prev_state: State | None, title_snip: str = "", bulk_context: dict = None
    ) -> ServiceState | None:
        if not self.is_configured():
            return None
        pct = self.cached_pct(book, bulk_context)
        if pct is None:
            return None

        # Libby rows keep the observed position in percentage and the last synced one in timestamp,
        # so small reads add up across polls instead of resetting the threshold.
        synced = (prev_state.timestamp, prev_state.percentage) if prev_state else ()
        previous = next((value for value in synced if value is not None), pct)
        threshold = float(os.getenv("SYNC_DELTA_KOSYNC_PERCENT", 1)) / 100.0

        return ServiceState(
            current={"pct": pct},
            previous_pct=previous,
            delta=abs(pct - previous),
            threshold=threshold,
            is_configured=self.is_configured(),
            display=("Libby", "{prev:.4%} -> {curr:.4%}"),
            value_formatter=lambda v: f"{v * 100:.4f}%",
        )

    def cached_pct(self, book: Book, bulk_context: dict = None) -> float | None:
        """The book's last polled Libby position, readable even while polling is paused."""
        keys = self.libby_service.loan_keys(book.id) if self.libby_service is not None else [book.libby_psn_key]
        # Targeted syncs read the last poll instead of polling Libby inside the state-fetch timeout.
        context = (bulk_context if bulk_context is not None else self._positions) or {}
        positions = [context.get(key) for key in keys if key]
        return next((position["pct"] for position in positions if position and position.get("pct") is not None), None)

    def get_text_from_current_state(self, book: Book, state: ServiceState) -> str | None:
        # Percentage-only locator: text extraction happens via the shared
        # percentage path in the sync manager when needed.
        return None

    def update_progress(self, book: Book, request: UpdateProgressRequest) -> SyncResult:
        """Read-only: Libby offers no patron write path we exercise."""
        logger.debug("Libby: read-only client; ignoring progress push for '%s'", sanitize_log_data(book.title))
        return SyncResult(None, False, {})
