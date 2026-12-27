"""Match Libby loans and record shelf changes and reader decisions."""

import logging
from collections import Counter

from sqlalchemy.dialects.sqlite import insert

from src.api.thunder_client import ThunderClient
from src.db.models import Book, HardcoverDetails, LibbyLoan, PendingSuggestion, ReadingJournal, State, TbrItem

logger = logging.getLogger(__name__)
READING_TIME_DELTA_THRESHOLD = 300


class LibbyService:
    def __init__(self, database_service, libby_client, thunder_client=None):
        self.db = database_service
        self.libby = libby_client
        self.thunder = thunder_client or ThunderClient()

    def refresh(self, loans, positions=None):
        self.match_loans(loans)
        self.handle_lifecycle(loans)
        self.sync_hold_suggestions()
        for psn, position in (positions or {}).items():
            self._maybe_journal_reading_time({"psn_key": psn, **position})

    def loan_keys(self, book_id):
        with self.db.get_session() as session:
            return [key for (key,) in session.query(LibbyLoan.psn_key).filter_by(book_id=book_id, active=True).order_by(LibbyLoan.psn_key)]

    def match_loans(self, loans):
        with self.db.get_session() as session:
            known = dict(session.query(LibbyLoan.psn_key, LibbyLoan.active).all())
            retained = {key: status for key, status in session.query(
                PendingSuggestion.source_id, PendingSuggestion.status,
            ).filter_by(source="libby_loan")}
        for loan in loans:
            psn = loan["psn_key"]
            if known.get(psn) and psn in retained:
                continue
            if psn in known:
                with self.db.get_session() as session:
                    existing = session.get(LibbyLoan, psn)
                    if existing is None:
                        continue
                    existing.active = True
                    status = "matched" if existing.book_id is not None else "pending"
                    self._queue_suggestion(session, "libby_loan", psn, loan.get("title"), loan.get("authors"), status=status)
                    session.query(PendingSuggestion).filter_by(
                        source="libby_loan", source_id=psn, status="ended"
                    ).update({"status": status})
                continue
            media = self.thunder.get_media(loan["title_id"])
            isbns = {self._isbn(value) for value in self.thunder.extract_isbns(media)}
            with self.db.get_session() as session:
                prior = retained.get(psn)
                book_id = (
                    self._find_book_for_loan(session, isbns)
                    if prior not in ("dismissed", "hidden", "pending") else None
                )
                session.execute(insert(LibbyLoan).values(psn_key=psn, book_id=book_id).on_conflict_do_nothing())
                self._queue_suggestion(
                    session, "libby_loan", psn, loan.get("title"), loan.get("authors"),
                    self.thunder.extract_cover(media), "matched" if book_id else "pending",
                )
                if prior == "ended":
                    session.query(PendingSuggestion).filter_by(
                        source="libby_loan", source_id=psn, status="ended"
                    ).update({"status": "matched" if book_id else "pending"})

    @staticmethod
    def _isbn(value):
        return str(value or "").replace("-", "").replace(" ", "").upper()

    def _find_book_for_loan(self, session, isbns):
        editions = {book_id for model in (HardcoverDetails, TbrItem)
                    for book_id, isbn in session.query(model.book_id, model.isbn)
                    if book_id and isbn and self._isbn(isbn) in isbns}
        return next(iter(editions)) if len(editions) == 1 else None

    @staticmethod
    def _queue_suggestion(session, source, source_id, title, author, cover=None, status="pending"):
        session.execute(insert(PendingSuggestion).values(
            source=source, source_id=source_id, title=title, author=author, cover_url=cover, status=status,
        ).on_conflict_do_nothing(index_elements=["source_id", "source"]))

    def handle_lifecycle(self, active_loans):
        live = {loan["psn_key"] for loan in active_loans}
        with self.db.get_session() as session:
            ended = session.query(LibbyLoan).filter_by(active=True).filter(LibbyLoan.psn_key.not_in(live)).all()
            for loan in ended:
                # Claim the transition before recording it, including if another refresh ran.
                changed = session.query(LibbyLoan).filter_by(psn_key=loan.psn_key, active=True).update(
                    {"active": False, "journalled_seconds": None},
                )
                if changed and loan.book_id:
                    session.add(ReadingJournal(
                        book_id=loan.book_id, event="note",
                        entry="Libby loan ended (returned or expired) — position sync stopped.",
                    ))
                session.query(PendingSuggestion).filter_by(source="libby_loan", source_id=loan.psn_key).filter(
                    PendingSuggestion.status.in_(("pending", "matched"))
                ).update(
                    {"status": "ended"}
                )

    def _maybe_journal_reading_time(self, loan):
        current = loan.get("reading_time")
        if not isinstance(current, int) or isinstance(current, bool) or current < 0:
            return
        with self.db.get_session() as session:
            link = session.get(LibbyLoan, loan["psn_key"])
            if link is None or not link.active or link.book_id is None:
                return
            previous = link.journalled_seconds
            if previous is None or current < previous:
                link.journalled_seconds = current
            elif current - previous >= READING_TIME_DELTA_THRESHOLD:
                changed = session.query(LibbyLoan).filter_by(
                    psn_key=link.psn_key, journalled_seconds=previous,
                ).update({"journalled_seconds": current})
                if changed:
                    session.add(ReadingJournal(
                        book_id=link.book_id, event="progress",
                        entry=f"Read ~{round((current - previous) / 60)} min in Libby since last check-in.",
                    ))

    def sync_hold_suggestions(self):
        holds = self.libby.get_holds()
        if holds is None:
            return
        live = set()
        with self.db.get_session() as session:
            for hold in holds:
                source_id = f"hold:{hold['cardId']}:{hold['id']}"
                live.add(source_id)
                self._queue_suggestion(session, "libby_hold", source_id, hold["title"], hold.get("firstCreatorName"))
                session.query(PendingSuggestion).filter_by(
                    source="libby_hold", source_id=source_id, status="ended"
                ).update({"status": "pending"})
            session.query(PendingSuggestion).filter_by(source="libby_hold", status="pending").filter(
                PendingSuggestion.source_id.not_in(live)
            ).update({"status": "ended"}, synchronize_session=False)

    def review_items(self, *, include_unlinked=False):
        with self.db.get_session() as session:
            visible = PendingSuggestion.status.in_(("pending", "matched"))
            if include_unlinked:
                active_loans = session.query(LibbyLoan.psn_key).filter_by(active=True)
                visible |= ((PendingSuggestion.source == "libby_loan") & PendingSuggestion.status.in_(("dismissed", "hidden"))
                            & PendingSuggestion.source_id.in_(active_loans))
            items = session.query(PendingSuggestion).filter(
                PendingSuggestion.source.in_(("libby_loan", "libby_hold")),
                visible,
            ).all()
            links = {key: book_id for key, book_id in session.query(LibbyLoan.psn_key, LibbyLoan.book_id)}
            books = session.query(Book).order_by(Book.title, Book.author, Book.id).all()
            labels = {book.id: " — ".join(filter(None, (book.title, book.author))) or "Untitled" for book in books}
            counts = Counter(labels.values())
            choices = {
                book_id: f"{label} (entry {book_id})" if counts[label] > 1 else label
                for book_id, label in labels.items()
            }
            return [(item.id, item.source, item.title, item.author, links.get(item.source_id)) for item in items], choices

    def review_loan(self, suggestion_id, book_id):
        with self.db.get_session() as session:
            item = session.get(PendingSuggestion, suggestion_id)
            if not item or item.source != "libby_loan" or item.status == "ended":
                return False
            loan = session.get(LibbyLoan, item.source_id)
            if loan is None or not loan.active or (book_id is not None and session.get(Book, book_id) is None):
                return False
            if book_id != loan.book_id:
                loan.journalled_seconds = None
                others = session.query(LibbyLoan).filter(
                    LibbyLoan.book_id == loan.book_id, LibbyLoan.active.is_(True), LibbyLoan.psn_key != loan.psn_key,
                )
                if loan.book_id and not others.count():
                    session.query(State).filter_by(book_id=loan.book_id, client_name="libby").delete()
            loan.book_id = book_id
            item.status = "matched" if book_id else "dismissed"
            return True

    def _resolve_holds(self, suggestion_ids, status):
        count = 0
        with self.db.get_session() as session:
            for suggestion_id in set(suggestion_ids):
                query = session.query(PendingSuggestion).filter_by(id=suggestion_id, source="libby_hold", status="pending")
                if not query.update({"status": status}):
                    continue
                count += 1
                if status == "merged":
                    item = session.get(PendingSuggestion, suggestion_id)
                    session.add(TbrItem(item.title, author=item.author, cover_url=item.cover_url, source="libby"))
        return count

    def merge_tbr_items(self, suggestion_ids):
        return self._resolve_holds(suggestion_ids, "merged")

    def dismiss_tbr_items(self, suggestion_ids):
        return self._resolve_holds(suggestion_ids, "dismissed")
