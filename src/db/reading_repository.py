"""Repository for reading tracker: journals, goals, and reading fields."""

import re
from datetime import date, datetime

from sqlalchemy import case, delete, extract, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .base_repository import BaseRepository
from .models import Book, BookFusionProgressLink, HardcoverDetails, KosyncDocument, ReadingGoal, ReadingJournal, State

VALID_JOURNAL_EVENTS = {"started", "progress", "finished", "paused", "dnf", "resumed", "note", "highlight"}
BOOKFUSION_ENTRY_SPLIT = "\n\u2014 "
BOOKFUSION_CHAPTER_PREFIX = re.compile(r"^#{1,6}\s*")


def bookfusion_entry_key(entry):
    text = (entry or "").removeprefix("\U0001f4d6").lstrip()
    quote, _, chapter = text.rpartition(BOOKFUSION_ENTRY_SPLIT)
    return (quote.strip(), normalize_bookfusion_chapter(chapter)) if quote else (text.strip(), "")


def normalize_bookfusion_chapter(chapter):
    return BOOKFUSION_CHAPTER_PREFIX.sub("", (chapter or "").strip()).strip("*").strip()


class ReadingRepository(BaseRepository):
    def _mutate_and_detach(self, model, *filters, mutate):
        """Look up a single row by ``filters``, apply ``mutate``, and return it detached.

        Returns None when no row matches. On a match, runs ``mutate(obj)`` then the
        shared flush/refresh/expunge finalization so callers get a detached object.
        """
        with self.get_session() as session:
            obj = session.query(model).filter(*filters).first()
            if not obj:
                return None
            mutate(obj)
            session.flush()
            session.refresh(obj)
            session.expunge(obj)
            return obj

    def begin_reread(self, book_id, *, hardcover_status, unlink_bookfusion=False):
        """Archive the previous dates and start a new read in one transaction."""
        with self.get_session() as session:
            book = session.get(Book, book_id)
            if not book or book.status != "completed":
                raise ValueError("Only a completed book can be read again.")
            pairing = session.get(BookFusionProgressLink, book_id)
            if pairing:
                if not unlink_bookfusion:
                    raise ValueError("BookFusion progress is linked. Refresh and confirm unlinking before starting a new read.")
                session.delete(pairing)
            details = session.query(HardcoverDetails).filter_by(book_id=book_id).first()
            linked = details and details.hardcover_book_id and details.matched_by != "cover_picker"
            if linked:
                if details.has_pending_sync:
                    raise ValueError("Sync the previous read or unlink Hardcover before starting a new read.")
                details.read_conflict = False
                details.pending_status_id = hardcover_status
                details.hardcover_user_book_read_id = None
                if details.progress_mode != "none":
                    details.reread_after_id = 0

            for event, value in (("started", book.started_at), ("finished", book.finished_at)):
                if value and not self._current_events(session, book, event).first():
                    session.add(ReadingJournal(
                        book_id=book.id, abs_id=book.abs_id, event=event, created_at=datetime.fromisoformat(value),
                        percentage=1.0 if event == "finished" else None,
                    ))
            today = date.today()
            started = ReadingJournal(
                book_id=book.id, abs_id=book.abs_id, event="started", created_at=datetime.combine(today, datetime.min.time()),
            )
            session.add(started)
            session.flush()
            book.current_read_start_id = started.id
            book.started_at = today.isoformat()
            book.finished_at = None
            book.activity_flag = False
            book.status = "active"
            session.execute(delete(State).where(State.book_id == book.id))
            session.execute(update(KosyncDocument).where(KosyncDocument.linked_book_id == book.id).values(
                percentage=0, progress="", timestamp=None,
            ))
            return bool(linked)

    @staticmethod
    def _current_events(session, book, event):
        return session.query(ReadingJournal).filter_by(book_id=book.id, event=event).filter(
            ReadingJournal.id >= (book.current_read_start_id or 0),
        ).order_by(ReadingJournal.id.desc())

    def reset_book_reading_progress(self, book_id, zero_states=(), *, reprocess=False):
        with self.get_session() as session:
            cleared = session.execute(delete(State).where(State.book_id == book_id)).rowcount
            session.execute(delete(BookFusionProgressLink).where(BookFusionProgressLink.book_id == book_id))
            session.add_all(zero_states)
            session.execute(update(HardcoverDetails).where(HardcoverDetails.book_id == book_id).values(
                pending_progress=None, pending_status_id=None, reread_after_id=None,
                pending_completion=None,
            ))
            session.execute(
                update(Book).where(Book.id == book_id).values(
                    started_at=None,
                    finished_at=None,
                    status="pending" if reprocess else case(
                        (Book.status.in_(("pending", "processing")), Book.status),
                        else_="not_started",
                    ),
                )
            )

            return cleared

    def update_book_reading_fields(self, book_id, **kwargs):
        """Update reading-specific fields on a book (started_at, finished_at, rating, read_count)."""
        allowed = {"started_at", "finished_at", "rating", "read_count"}
        rating = kwargs.get("rating")
        if rating is not None and not (0.0 <= rating <= 5.0):
            raise ValueError("rating must be between 0 and 5")
        read_count = kwargs.get("read_count")
        if read_count is not None and read_count < 1:
            raise ValueError("read_count must be >= 1")

        def _apply(book):
            for key, value in kwargs.items():
                if key in allowed:
                    setattr(book, key, value)

        return self._mutate_and_detach(Book, Book.id == book_id, mutate=_apply)

    def update_book_reading_dates(self, book_id, **updates):
        """Update book dates and the corresponding current timeline entries together."""
        events = {"started_at": "started", "finished_at": "finished"}
        with self.get_session() as session:
            book = session.get(Book, book_id)
            if book is None:
                return None
            started = updates.get("started_at", book.started_at)
            finished = updates.get("finished_at", book.finished_at)
            if started and finished and started > finished:
                raise ValueError("started_at cannot be after finished_at")
            for field, event in events.items():
                if field not in updates:
                    continue
                value = updates[field]
                setattr(book, field, value)
                if value:
                    timestamp = datetime.combine(date.fromisoformat(value), datetime.min.time())
                    journal = self._current_events(session, book, event).first()
                    if journal and journal.created_at.date() != timestamp.date():
                        journal.created_at = timestamp
            session.flush()
            session.expunge(book)
            return book

    def get_reading_journals(self, book_id):
        return self._get_all(
            ReadingJournal,
            ReadingJournal.book_id == book_id,
            order_by=ReadingJournal.created_at.desc(),
        )

    def get_reading_journal_entries_for_book(self, book_id, event=None):
        """Get all journal entries for a book, optionally filtered by event type."""
        with self.get_session() as session:
            query = session.query(ReadingJournal).filter(ReadingJournal.book_id == book_id)
            if event:
                query = query.filter(ReadingJournal.event == event)
            query = query.order_by(ReadingJournal.created_at.desc())
            return self._query_and_expunge(session, query, one=False)

    def get_reading_journal(self, journal_id):
        return self._get_one(ReadingJournal, ReadingJournal.id == journal_id)

    def add_reading_journal(self, book_id, event, entry=None, percentage=None, created_at=None, abs_id=None):
        """Add a journal entry using book_id directly."""
        if event not in VALID_JOURNAL_EVENTS:
            raise ValueError(f"event must be one of {VALID_JOURNAL_EVENTS}")
        if percentage is not None and not (0.0 <= percentage <= 1.0):
            raise ValueError("percentage must be between 0.0 and 1.0")
        return self._save_new(
            ReadingJournal(
                book_id=book_id,
                abs_id=abs_id or "",
                event=event,
                entry=entry,
                percentage=percentage,
                created_at=created_at,
            )
        )

    def update_reading_journal(self, journal_id, *, entry=None, created_at=None):
        def _apply(journal):
            if entry is not None:
                journal.entry = entry
            if created_at is not None:
                journal.created_at = created_at

        return self._mutate_and_detach(ReadingJournal, ReadingJournal.id == journal_id, mutate=_apply)

    def find_journal_by_event(self, book_id, event):
        """Find the most recent journal entry for a book with a given event type."""
        with self.get_session() as session:
            query = (
                session.query(ReadingJournal)
                .filter(
                    ReadingJournal.book_id == book_id,
                    ReadingJournal.event == event,
                )
                .order_by(ReadingJournal.created_at.desc())
            )
            return self._query_and_expunge(session, query, one=True)

    def save_bookfusion_journal_highlight(self, book_id, abs_id, source_id, entry, created_at, *, adopt_legacy):
        """Import one remote highlight or claim a matching legacy entry."""
        with self.get_session() as session:
            insert = sqlite_insert(ReadingJournal).values(
                book_id=book_id, abs_id=abs_id or "", event="highlight",
                entry=entry, bookfusion_highlight_id=source_id,
            )
            if created_at is not None:
                insert = insert.values(created_at=created_at)
            # Acquire the write lock through the idempotent insert before checking legacy rows.
            journal_id = session.execute(insert.on_conflict_do_nothing(
                index_elements=[ReadingJournal.book_id, ReadingJournal.bookfusion_highlight_id]
            ).returning(ReadingJournal.id)).scalar_one_or_none()
            if journal_id is None:
                return False

            if adopt_legacy:
                key = bookfusion_entry_key(entry)
                legacy = [
                    journal for journal in session.query(ReadingJournal).filter(
                        ReadingJournal.book_id == book_id,
                        ReadingJournal.bookfusion_highlight_id.is_(None),
                        ReadingJournal.event.in_(("highlight", "note")),
                    )
                    if (
                        journal.event == "highlight" or (
                            (journal.entry or "").startswith("\U0001f4d6")
                            and created_at is not None
                            and journal.created_at.replace(tzinfo=None) == created_at.replace(tzinfo=None)
                        )
                    ) and bookfusion_entry_key(journal.entry) == key
                ]
                if len(legacy) == 1:
                    session.execute(delete(ReadingJournal).where(ReadingJournal.id == journal_id))
                    journal = legacy[0]
                    journal.event = "highlight"
                    journal.bookfusion_highlight_id = source_id
                    if (journal.entry or "").startswith("\U0001f4d6"):
                        journal.entry = journal.entry[1:].lstrip()
                    if created_at:
                        journal.created_at = created_at
                    return False
            return True

    def delete_reading_journal(self, journal_id):
        return self._delete_one(ReadingJournal, ReadingJournal.id == journal_id)

    def get_reading_goal(self, year):
        return self._get_one(ReadingGoal, ReadingGoal.year == year)

    def save_reading_goal(self, year, target_books):
        if target_books is None or isinstance(target_books, bool) or not isinstance(target_books, int):
            raise ValueError("target_books must be a non-negative integer")
        if target_books < 0:
            raise ValueError("target_books must be a non-negative integer")
        return self._upsert(
            ReadingGoal,
            [ReadingGoal.year == year],
            ReadingGoal(year=year, target_books=target_books),
            ["target_books"],
        )

    @staticmethod
    def _previous_finishes(session, year):
        return session.query(ReadingJournal.created_at, Book.rating).join(
            Book, Book.id == ReadingJournal.book_id,
        ).filter(
            ReadingJournal.event == "finished",
            ReadingJournal.id < Book.current_read_start_id,
            extract("year", ReadingJournal.created_at) == year,
        )

    def get_previous_read_finishes(self, year):
        """Finishes before the current read stay in the journal when the book dates reset."""
        with self.get_session() as session:
            return self._previous_finishes(session, year).all()

    def get_reading_stats(self, year):
        """Backward-compatible lightweight stats summary."""
        with self.get_session() as session:
            books_finished = (
                session.query(Book)
                .filter(
                    Book.status == "completed",
                    Book.finished_at.is_not(None),
                    Book.finished_at.like(f"{year}-%"),
                )
                .count()
            )
            books_finished += self._previous_finishes(session, year).count()
            currently_reading = session.query(Book).filter(Book.status == "active").count()
            total_tracked = (
                session.query(Book)
                .filter(Book.status.in_(["active", "completed", "paused", "dnf", "not_started"]))
                .count()
            )
            goal = session.query(ReadingGoal).filter(ReadingGoal.year == year).first()
            return {
                "books_finished": books_finished,
                "currently_reading": currently_reading,
                "total_tracked": total_tracked,
                "goal_target": goal.target_books if goal else None,
            }
