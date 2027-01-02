"""Service for reading status transitions, progress updates, and related side effects."""

import logging
import os
import time

from src.db.models import State
from src.services.hardcover_service import hardcover_lock
from src.services.mapping_cleanup_service import cleanup_mapping_resources
from src.services.reading_progress import max_reading_progress, push_reading_progress
from src.services.status_machine import StatusMachine

logger = logging.getLogger(__name__)


class ReadingService:
    def __init__(self, database_service):
        self.database_service = database_service
        self.status_machine = StatusMachine(database_service)

    @staticmethod
    def max_progress(states, as_percent=False):
        """Return the highest percentage from a list of State objects.

        If as_percent=True, returns 0-100 (rounded to 1 decimal).
        Otherwise returns 0.0-1.0.
        """
        raw = max_reading_progress(states)
        if as_percent:
            return min(round(raw * 100, 1), 100.0)
        return raw

    def update_status(self, book_id, new_status, container, *, allowed_from=None):
        """Transition a book's status with all appropriate side effects.

        Delegates to StatusMachine for the actual transition logic.

        Returns a dict with 'success', 'status', 'previous_status', and optionally 'error'.
        """
        if new_status == "completed":
            return self.mark_complete_with_sync(book_id, container, allowed_from=allowed_from)

        book = self.database_service.get_book_by_id(book_id)
        if not book:
            return {"success": False, "error": "Book not found"}

        return self.status_machine.transition(
            book,
            new_status,
            "local",
            container=container,
            allowed_from=allowed_from,
        )

    def mark_complete_with_sync(self, book_id: int, container, *, perform_delete=False, allowed_from=None):
        """Keep the same read through the local finish, reader updates and optional deletion."""
        with hardcover_lock(book_id):
            book = self.database_service.get_book_by_ref(book_id)
            if not book:
                return {"success": False, "error": "Book not found"}

            result = self.status_machine.transition(
                book, "completed", "completion_sync", container=container, allowed_from=allowed_from,
            )
            if not result["success"]:
                return result
            result.update(push_reading_progress(self.database_service, book, container, 1.0, completing=True))
            if perform_delete and (result.get("hardcover_pending") or result.get("hardcover_protected")
                                   or "Hardcover" in result.get("failed_clients", [])):
                return {**result, "delete_skipped": True}

            if perform_delete:
                manager = container.sync_manager()
                cleanup_mapping_resources(
                    book,
                    container=container,
                    manager=manager,
                    database_service=self.database_service,
                    abs_service=container.abs_service(),
                    grimmory_client=container.grimmory_client_group(),
                    collection_name=os.environ.get("ABS_COLLECTION_NAME", "Synced with KOReader"),
                )
                manager.background_job_service.stop_job(book.id, deleting=True)

            return result

    def set_progress(self, book_id, percentage, container):
        """Save manual progress and propagate to sync clients.

        Returns a dict with 'success' and 'percentage', or 'success' and 'error'.
        """
        with hardcover_lock(book_id):
            book = self.database_service.get_book_by_id(book_id)
            if not book:
                return {"success": False, "error": "Book not found"}

            if book.status == "completed" and percentage < 1:
                return {"success": False, "error": "Use Read Again to start a new read."}

            if percentage > 0 and book.status not in ("active", "paused", "dnf", "completed"):
                result = self.status_machine.transition(book, "active", "manual_progress", container=container)
                if not result["success"]:
                    return result

            state = State(
                abs_id=book.abs_id,
                book_id=book.id,
                client_name="manual",
                percentage=percentage,
                last_updated=time.time(),
                timestamp=time.time(),
            )
            self.database_service.save_state(state)

            warnings = push_reading_progress(self.database_service, book, container, percentage)
            return {"success": True, "percentage": percentage, **warnings}
