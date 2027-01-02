"""Repository for Storyteller submission tracking."""

import logging

from sqlalchemy import func

from .base_repository import BaseRepository
from .models import Book, BookAlignment, State, StorytellerSubmission

logger = logging.getLogger(__name__)


class StorytellerRepository(BaseRepository):
    def set_storyteller_link(self, book_id, storyteller_uuid):
        """Changing editions invalidates that reader's state and any outstanding uploads."""
        with self.get_session() as session:
            book = session.get(Book, book_id)
            if not book:
                return False
            if storyteller_uuid and book.storyteller_uuid == storyteller_uuid:
                return True
            session.query(State).filter_by(book_id=book_id, client_name="storyteller").delete()
            session.query(StorytellerSubmission).filter_by(book_id=book_id).update({"status": "superseded"})
            book.storyteller_uuid = storyteller_uuid
            if book.sync_mode == "audiobook" and book.abs_id and book.ebook_filename:
                assembling = book.status in ("pending", "processing", "failed_retry_later", "failed_permanent")
                if storyteller_uuid and (assembling or book.status in ("active", "transcription_cancelled")):
                    book.status = "pending"
                elif not storyteller_uuid and assembling:
                    aligned = session.query(BookAlignment.id).filter_by(book_id=book_id).first()
                    book.status = "active" if aligned else "transcription_cancelled"
            return True

    def attach_ready_storyteller_submission(self, book_id, submission_id):
        """An upload completing after an explicit link change must not overwrite it."""
        with self.get_session() as session:
            submission = (
                session.query(StorytellerSubmission)
                .filter_by(id=submission_id, book_id=book_id, status="ready")
                .first()
            )
            if not submission or not submission.storyteller_uuid:
                return None
            updated = (
                session.query(Book)
                .filter(Book.id == book_id, (Book.storyteller_uuid.is_(None) | (Book.storyteller_uuid == "")))
                .update({"storyteller_uuid": submission.storyteller_uuid})
            )
            return submission.storyteller_uuid if updated else None

    def save_storyteller_submission(self, submission):
        """Save a storyteller submission. Supersedes any existing active submission for the same book."""
        with self.get_session() as session:
            # Use book_id if available, else fall back to abs_id
            if submission.book_id:
                filt = StorytellerSubmission.book_id == submission.book_id
            else:
                filt = StorytellerSubmission.abs_id == submission.abs_id
            session.query(StorytellerSubmission).filter(
                filt,
                StorytellerSubmission.status.in_(["queued", "processing"]),
            ).update({StorytellerSubmission.status: "superseded"}, synchronize_session=False)
            session.add(submission)
            session.flush()
            session.refresh(submission)
            session.expunge(submission)
            return submission

    def get_active_storyteller_submission_by_book_id(self, book_id):
        with self.get_session() as session:
            query = (
                session.query(StorytellerSubmission)
                .filter(
                    StorytellerSubmission.book_id == book_id,
                    StorytellerSubmission.status.in_(["queued", "processing"]),
                )
                .order_by(StorytellerSubmission.submitted_at.desc(), StorytellerSubmission.id.desc())
            )
            return self._query_and_expunge(session, query, one=True)

    def update_storyteller_submission_status(
        self, submission_id, status, last_checked_at=None, storyteller_uuid=None, submission_dir=None
    ):
        """Update an existing submission's status without creating a new record."""
        with self.get_session() as session:
            changes = {"status": status}
            if last_checked_at is not None:
                changes["last_checked_at"] = last_checked_at
            if storyteller_uuid is not None:
                changes["storyteller_uuid"] = storyteller_uuid
            if submission_dir is not None:
                changes["submission_dir"] = submission_dir
            return (
                session.query(StorytellerSubmission)
                .filter(
                    StorytellerSubmission.id == submission_id,
                    StorytellerSubmission.status.in_(["queued", "processing"]),
                )
                .update(changes)
                == 1
            )

    def get_storyteller_submission_by_book_id(self, book_id):
        with self.get_session() as session:
            query = (
                session.query(StorytellerSubmission)
                .filter(StorytellerSubmission.book_id == book_id)
                .order_by(StorytellerSubmission.submitted_at.desc(), StorytellerSubmission.id.desc())
            )
            return self._query_and_expunge(session, query, one=True)

    def get_all_storyteller_submissions_latest(self, book_ids=None):
        """Get the most recent submission per book (for dashboard bulk display).

        Returns a dict of {book_id: StorytellerSubmission}.
        """
        with self.get_session() as session:
            owner = StorytellerSubmission.book_id
            latest_query = session.query(owner, func.max(StorytellerSubmission.submitted_at).label("max_ts")).filter(
                owner.isnot(None)
            )
            if book_ids is not None:
                latest_query = latest_query.filter(owner.in_(book_ids))
            latest = latest_query.group_by(owner).subquery()

            query = (
                session.query(StorytellerSubmission)
                .join(
                    latest,
                    (StorytellerSubmission.book_id == latest.c.book_id)
                    & (StorytellerSubmission.submitted_at == latest.c.max_ts),
                )
                .order_by(StorytellerSubmission.id)
            )
            rows = self._query_and_expunge(session, query, one=False)

            result = {}
            for sub in rows:
                result[sub.book_id] = sub
            return result
