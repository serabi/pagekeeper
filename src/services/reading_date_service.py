"""Service for reading date sync: pulling/pushing dates, auto-completing finished books."""

import logging
from datetime import UTC, datetime

from src.services.hardcover_log_service import log_hardcover_action
from src.services.hardcover_service import PROGRESS_COMPLETE_THRESHOLD, HardcoverService, hardcover_lock
from src.services.reading_progress import max_reading_progress, push_reading_progress

logger = logging.getLogger(__name__)


def push_grimmory_read_status(book, container, status):
    """Push a read status (READING, READ, etc.) to Grimmory."""
    try:
        bl_client = container.grimmory_client()
        if bl_client.is_configured():
            bl_client.update_read_status(book.ebook_filename, status)
    except Exception as e:
        logger.debug(f"Could not push Grimmory status '{status}': {e}")


class ReadingDateService:
    """Handles reading date synchronization and auto-completion detection.

    Pure date operations (pull/push dates) use injected clients directly.
    Orchestration methods (auto_complete, sync) receive container for sync client access.
    """

    def __init__(self, database_service, hardcover_client, abs_client):
        self.database_service = database_service
        self.hardcover_client = hardcover_client
        self.abs_client = abs_client

    def pull_reading_dates(self, book_id):
        """Pull started_at and finished_at from ABS for a book.

        Hardcover imports are handled at link time or explicitly by the reader.

        Returns dict with 'started_at' and/or 'finished_at' keys (YYYY-MM-DD strings).
        Only includes keys where a date was found.
        """
        dates = {}

        try:
            book = self.database_service.get_book_by_id(book_id)
            if not book or not book.abs_id:
                return dates

            if self.abs_client.is_configured():
                progress = self.abs_client.get_progress(book.abs_id)
                if progress:
                    if progress.get("startedAt"):
                        dates["started_at"] = (
                            datetime.fromtimestamp(progress["startedAt"] / 1000, tz=UTC).date().isoformat()
                        )
                    if progress.get("finishedAt"):
                        dates["finished_at"] = (
                            datetime.fromtimestamp(progress["finishedAt"] / 1000, tz=UTC).date().isoformat()
                        )
                    if dates:
                        logger.debug(f"Pulled dates from ABS for '{book.abs_id}': {dates}")
        except Exception as e:
            logger.debug(f"Could not pull dates from ABS for book_id={book_id}: {e}")

        return dates

    def _date_target(self, book_id, *, confirm_finish=False):
        if not self.hardcover_client.is_configured():
            raise ValueError("Hardcover is not configured")
        details = self.database_service.get_hardcover_details(book_id)
        if not details or not details.hardcover_book_id or details.matched_by == "cover_picker":
            raise ValueError("Book is not linked to Hardcover")
        book = self.database_service.get_book_by_id(book_id)
        if not book:
            raise ValueError("Book not found")
        if details.read_conflict and not (confirm_finish and book.status == "completed" and details.hardcover_user_book_read_id):
            raise ValueError("Check the latest Hardcover read before syncing dates.")
        if details.reread_after_id is not None or details.pending_link or details.pending_completion:
            raise ValueError("Wait for the reading session to sync before changing dates.")
        if book.current_read_start_id and not details.hardcover_user_book_read_id:
            raise ValueError("This reread has no linked Hardcover session. Select an edition and sync progress first.")
        if details.hardcover_user_id and details.hardcover_user_id != self.hardcover_client.get_user_id():
            raise ValueError("Hardcover account changed. Relink this book to continue.")
        return book, details

    def _remote_read(self, details):
        user_book = self.hardcover_client.find_user_book(int(details.hardcover_book_id))
        if not user_book:
            raise ValueError("Book not found in your Hardcover library. Try relinking.")
        if details.hardcover_user_book_id and user_book.get("id") != details.hardcover_user_book_id:
            raise ValueError("Hardcover library entry changed. Relink this book to continue.")
        reads = user_book.get("user_book_reads") or []
        read = reads[0] if reads else {}
        if details.hardcover_user_book_read_id and read.get("id") != details.hardcover_user_book_read_id:
            raise ValueError("The latest Hardcover read changed. Check this book before syncing dates.")
        return user_book, read

    def push_dates_to_hardcover(self, book_id, *, force=False, clear_missing=False):
        """Fill empty dates by default. Only a confirmed manual push may remove dates."""
        with hardcover_lock(book_id):
            try:
                book, details = self._date_target(book_id, confirm_finish=force)
                clear = force and clear_missing
                if not clear and not book.started_at and not book.finished_at:
                    return False, "No local dates to sync"
                user_book, read = self._remote_read(details)
                if read.get("finished_at") and book.status != "completed" and not details.hardcover_user_book_read_id:
                    return False, "This Hardcover read is already finished. Check the link before changing dates."
                started = read.get("started_at")
                finished = read.get("finished_at")
                new_start = book.started_at if force and (clear or book.started_at) else started or book.started_at
                new_finish = book.finished_at if force and (clear or book.finished_at) else finished or book.finished_at
                if (new_start, new_finish) == (started, finished):
                    return False, "Dates already match Hardcover"
                if new_start and new_finish and new_start > new_finish:
                    return False, "The start date cannot be after the finish date."
                read_id = read.get("id")
                if details.read_conflict:
                    if finished or not new_finish:
                        return False, "Check the latest Hardcover read before syncing dates."
                    # Deliver the confirmed dates and final position together, before marking the book read.
                    details.pending_completion = {"started_at": new_start, "finished_at": new_finish, "replace_start": True}
                    details.pending_progress = 1.0
                    details.read_conflict = False
                    self.database_service.save_hardcover_details(details)
                    HardcoverService(self.hardcover_client, self.database_service).retry_pending(book_id)
                    details = self.database_service.get_hardcover_details(book_id)
                    if details.read_conflict:
                        return False, "The latest Hardcover read changed. Check the link before syncing dates."
                    if details.has_pending_sync:
                        return False, "Hardcover has not confirmed the finish. PageKeeper will retry."
                elif read_id:
                    if not self.hardcover_client.update_read_dates(read_id, started_at=new_start, finished_at=new_finish):
                        return False, "Hardcover rejected the date update"
                else:
                    read_id = self.hardcover_client.create_read_with_dates(
                        user_book["id"], started_at=new_start, finished_at=new_finish,
                        edition_id=HardcoverService.select_edition_id(book, details) or user_book.get("edition_id"),
                    )
                    if not read_id:
                        return False, "Failed to create reading session on Hardcover"
                if not details.hardcover_user_book_read_id:
                    details.hardcover_user_book_read_id = read_id
                    self.database_service.save_hardcover_details(details)
                log_hardcover_action(
                    self.database_service, book_id=book.id, abs_id=book.abs_id, direction="push", action="date_push",
                    detail={"started_at": new_start, "finished_at": new_finish, "created_read": not read, "force": force},
                )
                return True, "Dates synced to Hardcover" if read else "Created reading session and synced dates to Hardcover"
            except ValueError as exc:
                return False, str(exc)
            except Exception as exc:
                logger.debug("Could not push dates to Hardcover for book %s: %s", book_id, exc)
                return False, "Unexpected error syncing dates"

    def pull_dates_from_hardcover(self, book_id):
        """Apply the linked session's nonempty dates to the current local read."""
        with hardcover_lock(book_id):
            return self._pull_dates(book_id)

    def _pull_dates(self, book_id):
        try:
            book, details = self._date_target(book_id)
            _, read = self._remote_read(details)
            if not read:
                return False, "No reading sessions found on Hardcover", {}
            hc_started = read.get("started_at")
            hc_finished = read.get("finished_at")

            if not hc_started and not hc_finished:
                return False, "No dates found on Hardcover", {}

            # Truncate to YYYY-MM-DD (HC may return full ISO timestamps)
            if hc_started:
                hc_started = hc_started[:10]
            if hc_finished:
                hc_finished = hc_finished[:10]

            updates = {}
            if hc_started and hc_started != book.started_at:
                updates["started_at"] = hc_started
            if hc_finished and hc_finished != book.finished_at:
                updates["finished_at"] = hc_finished

            if not updates:
                return False, "Local dates already match Hardcover", {}

            updated_book = self.database_service.update_book_reading_dates(book_id, **updates)
            if not updated_book:
                return False, "Book not found", {}

            log_hardcover_action(
                self.database_service,
                abs_id=book.abs_id,
                book_id=book.id,
                direction="pull",
                action="date_pull",
                detail=updates,
            )
            logger.info(f"Pulled dates from Hardcover for '{book.abs_id}': {updates}")

            # Return the full date state after update
            result_dates = {
                "started_at": updated_book.started_at,
                "finished_at": updated_book.finished_at,
            }
            return True, "Dates pulled from Hardcover", result_dates

        except ValueError as exc:
            return False, str(exc), {}
        except Exception as e:
            logger.debug(f"Could not pull dates from Hardcover for book_id={book_id}: {e}")
            return False, "Unexpected error pulling dates", {}

    def auto_complete_finished_books(self, container):
        """Detect active books at 100% progress and mark them completed.

        Uses local sync state (no external API calls for detection). Only books
        with >= 99% progress on at least one client are eligible.

        Returns dict with counts: {'completed': N, 'errors': N}.
        """
        from src.services.status_machine import StatusMachine

        books = self.database_service.get_all_books()
        stats = {"completed": 0, "errors": 0}
        machine = StatusMachine(self.database_service)

        for candidate in books:
            if candidate.status != "active":
                continue
            try:
                with hardcover_lock(candidate.id):
                    if not self._is_finished_by_state(candidate.id):
                        continue
                    book = self.database_service.get_book_by_id(candidate.id)
                    if not book or book.status != "active":
                        continue
                    dates = {} if book.current_read_start_id else self.pull_reading_dates(book.id)
                    machine.transition(book, "completed", "auto_complete", container=container, dates=dates)
                    self._push_completion_to_clients(book, container)
                    stats["completed"] += 1
                    logger.info(f"Marked '{book.title}' as completed (client progress >= 99%)")
            except Exception as e:
                stats["errors"] += 1
                logger.debug(f"Could not auto-complete '{candidate.title}': {e}")

        return stats

    def _max_state_progress(self, book_id):
        """Return the maximum percentage across all sync clients."""
        states = self.database_service.get_states_for_book(book_id)
        return max_reading_progress(states)

    def _is_finished_by_state(self, book_id):
        """Check if any sync client reports >= 99% progress for this book."""
        return self._max_state_progress(book_id) >= PROGRESS_COMPLETE_THRESHOLD

    def _push_completion_to_clients(self, book, container):
        """Push 100% progress to all sync clients and set Grimmory read status."""
        warnings = push_reading_progress(self.database_service, book, container, 1.0, completing=True)
        if warnings:
            logger.warning("Book %s completed locally with delivery warnings: %s", book.id, warnings)

        if book.ebook_filename:
            push_grimmory_read_status(book, container, "READ")
