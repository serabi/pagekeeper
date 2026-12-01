import logging
import os
import threading
import time

from src.db.models import State
from src.sync_clients.sync_client_interface import (
    LocatorResult,
    UpdateProgressRequest,
)
from src.utils.logging_utils import sanitize_log_data

logger = logging.getLogger(__name__)


class ProgressResetService:
    """Handles clearing progress and resetting sync clients to 0%."""

    def __init__(
        self,
        database_service,
        alignment_service,
        sync_clients: dict,
        sync_lock: threading.Lock,
        pending_clears: set,
        pending_clears_lock: threading.Lock,
    ):
        self.database_service = database_service
        self.alignment_service = alignment_service
        self.sync_clients = sync_clients
        self._sync_lock = sync_lock
        self._pending_clears = pending_clears
        self._pending_clears_lock = pending_clears_lock

    def clear_progress(self, book_id):
        """Reset immediately under the sync lock, or queue the canonical book ID."""
        book = self.database_service.get_book_by_ref(book_id)
        if not book:
            raise RuntimeError(f"Failed to clear progress for book {sanitize_log_data(str(book_id))}")

        with self._pending_clears_lock:
            self._pending_clears.add(book.id)
            if not self._sync_lock.acquire(blocking=False):
                return {"book_id": book_id, "book_title": book.title, "deferred": True}

        try:
            return self._clear_under_lock(book.id, book_id)
        finally:
            self.finish_sync_cycle()

    def finish_sync_cycle(self):
        """Drain queued requests and release the sync lock atomically with enqueueing."""
        while True:
            with self._pending_clears_lock:
                pending = tuple(self._pending_clears)
                if not pending:
                    self._sync_lock.release()
                    return
            for book_id in pending:
                try:
                    self._clear_under_lock(book_id, book_id)
                except Exception:
                    logger.exception("Deferred clear failed for book %s", book_id)

    def _clear_under_lock(self, book_id, requested_ref):
        try:
            book = self.database_service.get_book_by_id(book_id)
            if not book:
                return {"book_id": requested_ref, "missing": True}

            now = time.time()
            states = [
                State(
                    abs_id=book.abs_id, book_id=book.id, client_name=name.lower(),
                    percentage=0.0, timestamp=now, last_updated=now,
                )
                for name in self.sync_clients
                if name != "ABS" or book.sync_mode != "ebook_only"
            ]
            cleared = self.database_service.reset_book_reading_progress(book.id, states)
            reset_results = self._reset_external_clients(book.id)
            self._finalize_clear_status(book.id)
            self._delete_kosync_documents(book)
            return {
                "book_id": requested_ref,
                "book_title": book.title,
                "database_states_cleared": cleared,
                "client_reset_results": reset_results,
                "successful_resets": sum(result["success"] for result in reset_results.values()),
                "total_clients": len(reset_results),
            }
        except Exception as exc:
            logger.exception("Failed to clear progress for book %s", book_id)
            raise RuntimeError(f"Failed to clear progress for book {book_id}") from exc
        finally:
            with self._pending_clears_lock:
                self._pending_clears.discard(book_id)

    def _delete_kosync_documents(self, book):
        """Delete KOSync document records for a book to prevent stale re-sync.

        Must run only after all ``save_book`` status writes for this clear have
        completed; ``save_book`` calls ``_ensure_book_kosync_document``, which
        would otherwise resurrect a document deleted earlier in the process.
        """
        sibling_docs = self.database_service.get_kosync_documents_for_book_by_book_id(book.id)
        for doc in sibling_docs:
            self.database_service.delete_kosync_document(doc.document_hash)
            logger.info(f"Deleted KOSync document record: {doc.document_hash[:8]}...")
        if not sibling_docs and book.kosync_doc_id:
            self.database_service.delete_kosync_document(book.kosync_doc_id)
            logger.info(f"Deleted KOSync document record: {book.kosync_doc_id[:8]}...")

    def _finalize_clear_status(self, book_id):
        """Handle smart-reset status finalization after clearing progress."""
        smart_reset = os.getenv("REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT", "true").lower() == "true"
        if not smart_reset:
            logger.info("   Reset progress to 0% (Smart re-process disabled)")
            return

        book = self.database_service.get_book_by_ref(book_id)
        has_alignment = bool(book and self.alignment_service and self.alignment_service.has_alignment(book.id))
        if has_alignment:
            logger.info(f"   Alignment map exists for '{sanitize_log_data(str(book_id))}' — no re-transcription needed")
        else:
            if book:
                book.status = "pending"
                self.database_service.save_book(book)
                logger.info(f"   Book '{sanitize_log_data(str(book_id))}' marked 'pending' for alignment check")

    def _reset_external_clients(self, book_id):
        """Push 0% progress to all external sync clients for a book.

        Returns:
            dict: Mapping of client_name -> {'success': bool, 'message': str}.
                  Empty dict if book not found.
        """
        from src.services.write_tracker import record_write

        book = self.database_service.get_book_by_ref(book_id)
        if not book:
            return {}
        reset_results = {}
        locator = LocatorResult(percentage=0.0)
        request = UpdateProgressRequest(locator_result=locator, txt="", previous_location=None)
        for client_name, client in self.sync_clients.items():
            if client_name == "ABS" and book.sync_mode == "ebook_only":
                logger.debug(f"'{book.title}' Ebook-only mode - skipping ABS progress reset")
                continue
            try:
                result = client.update_progress(book, request)
                reset_results[client_name] = {
                    "success": result.success,
                    "message": "Reset to 0%" if result.success else "Failed to reset",
                }
                if result.success:
                    record_write(client_name, book.id)
                    logger.info(f"Reset '{client_name}' to 0%")
                else:
                    logger.warning(f"Failed to reset '{client_name}'")
            except Exception as e:
                reset_results[client_name] = {"success": False, "message": str(e)}
                logger.warning(f"Error resetting '{client_name}': {e}")
        return reset_results
