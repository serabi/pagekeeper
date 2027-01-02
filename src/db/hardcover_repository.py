"""Repository for Hardcover integration: details and sync logs."""

import logging

from sqlalchemy import delete, or_, update

from .base_repository import BaseRepository
from .models import Book, HardcoverDetails, HardcoverSyncLog, State

logger = logging.getLogger(__name__)


class HardcoverRepository(BaseRepository):
    # ── Hardcover Details ──

    def get_hardcover_details(self, book_id):
        return self._get_one(HardcoverDetails, HardcoverDetails.book_id == book_id)

    def save_hardcover_details(self, details, *, replace=False):
        if replace:
            with self.get_session() as session:
                self._remove_link(session, details.book_id)
                session.execute(update(Book).where(Book.id == details.book_id).values(hardcover_auto_match_disabled=False))
                session.add(details)
                session.flush()
                session.expunge(details)
                return details

        # Prefer book_id for lookup; fall back to abs_id
        if details.book_id:
            lookup = [HardcoverDetails.book_id == details.book_id]
        else:
            lookup = [HardcoverDetails.abs_id == details.abs_id]
        return self._upsert(
            HardcoverDetails,
            lookup,
            details,
            [
                "abs_id",
                "hardcover_book_id",
                "hardcover_slug",
                "hardcover_edition_id",
                "hardcover_pages",
                "hardcover_audio_seconds",
                "isbn",
                "asin",
                "matched_by",
                "hardcover_cover_url",
                "hardcover_user_book_id",
                "hardcover_user_book_read_id",
                "hardcover_status_id",
                "hardcover_audio_edition_id",
                "progress_mode",
                "hardcover_user_id",
                "pending_link",
                "pending_status_id",
                "pending_progress",
                "pending_completion",
                "read_conflict",
                "reread_after_id",
            ],
        )

    def pending_hardcover_book_ids(self):
        with self.get_session() as session:
            rows = session.query(HardcoverDetails.book_id).filter(or_(
                HardcoverDetails.pending_link.is_(True),
                HardcoverDetails.pending_status_id.is_not(None),
                HardcoverDetails.pending_progress.is_not(None),
                HardcoverDetails.reread_after_id.is_not(None),
            ))
            return [book_id for book_id, in rows]

    def unlink_hardcover(self, book_id):
        with self.get_session() as session:
            removed = self._remove_link(session, book_id)
            if removed:
                session.execute(update(Book).where(Book.id == book_id).values(hardcover_auto_match_disabled=True))
            return removed

    @staticmethod
    def _remove_link(session, book_id):
        session.execute(delete(State).where(State.book_id == book_id, State.client_name == "hardcover"))
        return session.execute(delete(HardcoverDetails).where(HardcoverDetails.book_id == book_id)).rowcount > 0

    def get_hardcover_details_for_books(self, book_ids):
        return self._get_all(HardcoverDetails, HardcoverDetails.book_id.in_(book_ids)) if book_ids else []

    def get_all_hardcover_details(self):
        return self._get_all(HardcoverDetails)

    # ── Hardcover Sync Logs ──

    def add_hardcover_sync_log(self, entry):
        return self._save_new(entry)

    def get_hardcover_sync_logs(self, page=1, per_page=50, direction=None, action=None, search=None):
        with self.get_session() as session:
            query = session.query(HardcoverSyncLog)
            if direction:
                query = query.filter(HardcoverSyncLog.direction == direction)
            if action:
                query = query.filter(HardcoverSyncLog.action == action)
            if search:
                like = f"%{search}%"
                query = query.filter(
                    (HardcoverSyncLog.book_title.ilike(like))
                    | (HardcoverSyncLog.detail.ilike(like))
                    | (HardcoverSyncLog.error_message.ilike(like))
                )
            items, total = self._paginate(
                query.order_by(HardcoverSyncLog.created_at.desc()), page=page, per_page=per_page
            )
            return self._expunge_items(session, items), total

    def prune_hardcover_sync_logs(self, before_date):
        with self.get_session() as session:
            deleted = (
                session.query(HardcoverSyncLog)
                .filter(HardcoverSyncLog.created_at < before_date)
                .delete(synchronize_session=False)
            )
            return deleted
