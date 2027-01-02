"""Repository for BookFusion integration: highlights and library catalog."""

import logging
from datetime import UTC, datetime

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from .base_repository import BaseRepository
from .models import Book, BookfusionBook, BookfusionHighlight, BookFusionProgressLink, State

logger = logging.getLogger(__name__)
PROGRESS_STATES = ("bookfusion", "bookfusion_local")


def remove_progress_links(session, book_ids=None, *, keep_percentage=False):
    """Detach reader accounts without treating a saved percentage as a live position."""
    links = session.query(BookFusionProgressLink)
    states = session.query(State).filter(State.client_name.in_(PROGRESS_STATES))
    if book_ids is not None:
        links = links.filter(BookFusionProgressLink.book_id.in_(book_ids))
        states = states.filter(State.book_id.in_(book_ids))
    if keep_percentage:
        ebooks = session.query(Book.id).filter(Book.sync_mode == "ebook_only")
        states.filter(State.client_name == "bookfusion", State.book_id.in_(ebooks)).update(
            {"client_name": "bookfusion_local", "cfi": None, "xpath": None, "timestamp": None},
            synchronize_session=False,
        )
        states = states.filter(State.client_name == "bookfusion")
    states.delete(synchronize_session=False)
    links.delete(synchronize_session=False)


def _alternate_book_id(book_id: str) -> str:
    return book_id.removeprefix("book-") if book_id.startswith("book-") else f"book-{book_id}"


class BookFusionRepository(BaseRepository):
    def get_bookfusion_progress_link(self, book_id):
        return self._get_one(BookFusionProgressLink, BookFusionProgressLink.book_id == book_id)

    def get_bookfusion_progress_book_ids(self, book_ids):
        with self.get_session() as session:
            key = BookFusionProgressLink.book_id
            return {row[0] for row in session.query(key).filter(key.in_(book_ids))}

    def get_bookfusion_progress_candidates(self, book_id=None):
        with self.get_session() as session:
            query = session.query(BookFusionProgressLink).join(Book).filter(
                Book.status.in_(("active", "not_started")), Book.sync_mode.in_(("audiobook", "ebook_only")),
            )
            if book_id is not None:
                query = query.filter(Book.id == book_id)
            return self._query_and_expunge(session, query)

    def set_bookfusion_progress_error(self, link, message):
        if link.last_error == message:
            return
        with self.get_session() as session:
            session.query(BookFusionProgressLink).filter_by(
                book_id=link.book_id, user_book_id=link.user_book_id, ebook_sha256=link.ebook_sha256,
            ).update({"last_error": message})

    def link_bookfusion_progress(self, book, user_book_id, title, ebook_sha256):
        link = BookFusionProgressLink(
            book_id=book.id, user_book_id=user_book_id, title=title,
            abs_id=None if book.sync_mode == "ebook_only" else book.abs_id,
            ebook_filename=book.ebook_filename, ebook_sha256=ebook_sha256,
        )
        with self.get_session() as session:
            session.add(link)
            session.query(State).filter(State.book_id == book.id, State.client_name.in_(PROGRESS_STATES)).delete()

    def unlink_bookfusion_progress(self, book_id):
        with self.get_session() as session:
            remove_progress_links(session, [book_id], keep_percentage=True)

    # ── BookFusion Highlights ──

    def save_bookfusion_highlights(self, highlights):
        saved = 0
        new_ids = []
        with self.get_session() as session:
            all_ids = [h["highlight_id"] for h in highlights if h.get("highlight_id")]
            existing_rows = (
                session.query(BookfusionHighlight).filter(BookfusionHighlight.highlight_id.in_(all_ids)).all()
                if all_ids
                else []
            )
            lookup = {row.highlight_id: row for row in existing_rows}

            book_ids = {str(h["bookfusion_book_id"]) for h in highlights if h.get("bookfusion_book_id")}
            lookup_ids = book_ids | {_alternate_book_id(book_id) for book_id in book_ids}
            linked_books = dict(
                session.query(BookfusionBook.bookfusion_id, BookfusionBook.matched_book_id)
                .filter(BookfusionBook.bookfusion_id.in_(lookup_ids), BookfusionBook.matched_book_id.isnot(None))
                .all()
            )

            for book_id in book_ids:
                if book_id not in linked_books and _alternate_book_id(book_id) in linked_books:
                    linked_books[book_id] = linked_books[_alternate_book_id(book_id)]

            seen_in_batch = set()
            for h in highlights:
                highlight_id = h.get("highlight_id")
                if not highlight_id or highlight_id in seen_in_batch:
                    continue
                seen_in_batch.add(highlight_id)
                existing = lookup.get(highlight_id)
                if existing:
                    if existing.matched_book_id is None:
                        existing.matched_book_id = linked_books.get(existing.bookfusion_book_id)
                    existing.content = h.get("content", "")
                    existing.chapter_heading = h.get("chapter_heading")
                    existing.book_title = h.get("book_title")
                    existing.highlighted_at = h.get("highlighted_at")
                    existing.quote_text = h.get("quote_text")
                else:
                    try:
                        nested = session.begin_nested()
                        session.add(
                            BookfusionHighlight(
                                bookfusion_book_id=h.get("bookfusion_book_id"),
                                highlight_id=highlight_id,
                                matched_book_id=linked_books.get(str(h.get("bookfusion_book_id"))),
                                content=h.get("content", ""),
                                book_title=h.get("book_title"),
                                chapter_heading=h.get("chapter_heading"),
                                highlighted_at=h.get("highlighted_at"),
                                quote_text=h.get("quote_text"),
                            )
                        )
                        session.flush()
                        saved += 1
                        new_ids.append(highlight_id)
                    except IntegrityError:
                        nested.rollback()
                        logger.warning("Duplicate BookFusion highlight %s, updating instead", highlight_id)
                        existing = (
                            session.query(BookfusionHighlight)
                            .filter(BookfusionHighlight.highlight_id == highlight_id)
                            .first()
                        )
                        if existing:
                            existing.content = h.get("content", "")
                            existing.chapter_heading = h.get("chapter_heading")
                            existing.book_title = h.get("book_title")
                            existing.highlighted_at = h.get("highlighted_at")
                            existing.quote_text = h.get("quote_text")
                            session.flush()
        return {"saved": saved, "new_ids": new_ids}

    def get_bookfusion_highlights(self):
        with self.get_session() as session:
            query = session.query(BookfusionHighlight).order_by(BookfusionHighlight.book_title, BookfusionHighlight.id)
            return self._query_and_expunge(session, query, one=False)

    def get_unmatched_bookfusion_highlights(self):
        with self.get_session() as session:
            query = (
                session.query(BookfusionHighlight)
                .filter(BookfusionHighlight.matched_book_id.is_(None))
                .order_by(BookfusionHighlight.book_title, BookfusionHighlight.id)
            )
            return self._query_and_expunge(session, query, one=False)

    def link_bookfusion_highlights_by_book_id(self, bookfusion_book_id, book_id):
        """Link all highlights for a BookFusion book to a library book by book_id."""
        with self.get_session() as session:
            session.query(BookfusionHighlight).filter(
                BookfusionHighlight.bookfusion_book_id.in_([bookfusion_book_id, _alternate_book_id(bookfusion_book_id)])
            ).update({BookfusionHighlight.matched_book_id: book_id}, synchronize_session=False)

    def get_bookfusion_highlights_for_book_by_book_id(self, book_id):
        """Get highlights matched to a book by book_id."""
        with self.get_session() as session:
            query = (
                session.query(BookfusionHighlight)
                .filter(BookfusionHighlight.matched_book_id == book_id)
                .order_by(BookfusionHighlight.highlighted_at.desc().nullslast(), BookfusionHighlight.id)
            )
            return self._query_and_expunge(session, query, one=False)

    # ── BookFusion Books (Library Catalog) ──

    @staticmethod
    def _catalog_entry(session, bookfusion_id):
        key = str(bookfusion_id)
        return (
            session.query(BookfusionBook)
            .filter(BookfusionBook.bookfusion_id.in_([key, _alternate_book_id(key)]))
            .order_by((BookfusionBook.bookfusion_id == key).desc())
            .first()
        )

    def save_bookfusion_books(self, books):
        saved = 0
        with self.get_session() as session:
            for b in books:
                bookfusion_id = b.get("bookfusion_id")
                if not bookfusion_id:
                    continue
                existing = self._catalog_entry(session, bookfusion_id)
                title = b.get("title") or ""
                if title.endswith(".md"):
                    title = title[:-3].strip()

                if existing:
                    existing.title = title or existing.title
                    existing.authors = b.get("authors") or existing.authors
                    existing.filename = b.get("filename") or existing.filename
                    existing.frontmatter = b.get("frontmatter") or existing.frontmatter
                    existing.tags = b.get("tags") or existing.tags
                    existing.series = b.get("series") or existing.series
                    existing.highlight_count = b.get("highlight_count", existing.highlight_count)
                    existing.last_updated = datetime.now(UTC)
                else:
                    session.add(
                        BookfusionBook(
                            bookfusion_id=bookfusion_id,
                            title=title,
                            authors=b.get("authors"),
                            filename=b.get("filename"),
                            frontmatter=b.get("frontmatter"),
                            tags=b.get("tags"),
                            series=b.get("series"),
                            highlight_count=b.get("highlight_count", 0),
                        )
                    )
                    saved += 1
        return saved

    def get_bookfusion_books(self):
        return self._get_all(BookfusionBook, order_by=BookfusionBook.title)

    def is_bookfusion_linked_by_book_id(self, book_id):
        """Check if a book has a linked BookFusion catalog entry by book_id."""
        with self.get_session() as session:
            return session.query(BookfusionBook).filter(BookfusionBook.matched_book_id == book_id).first() is not None

    def set_bookfusion_book_match_by_book_id(self, bookfusion_id, book_id):
        """Match a BookFusion catalog book to a library book by book_id."""
        with self.get_session() as session:
            bf_book = session.query(BookfusionBook).filter(BookfusionBook.bookfusion_id == bookfusion_id).first()
            if bf_book:
                bf_book.matched_book_id = book_id

    def get_bookfusion_book_by_book_id(self, book_id):
        return self._get_one(BookfusionBook, BookfusionBook.matched_book_id == book_id)

    def get_bookfusion_books_by_book_id(self, book_id):
        """Get all BookFusion catalog entries linked to a specific PageKeeper book."""
        with self.get_session() as session:
            query = session.query(BookfusionBook).filter(BookfusionBook.matched_book_id == book_id)
            return self._query_and_expunge(session, query, one=False)

    def save_bookfusion_book(self, bookfusion_book):
        """Attach an upload to the catalog without replacing an existing match or metadata."""
        with self.get_session() as session:
            entry = self._catalog_entry(session, bookfusion_book.bookfusion_id)
            if not entry:
                entry = bookfusion_book
                session.add(entry)
            elif bookfusion_book.matched_book_id is not None:
                if entry.matched_book_id not in (None, bookfusion_book.matched_book_id):
                    return None
                entry.matched_book_id = bookfusion_book.matched_book_id
            session.flush()
            if entry.matched_book_id is not None:
                key = str(entry.bookfusion_id)
                session.query(BookfusionHighlight).filter(
                    BookfusionHighlight.bookfusion_book_id.in_([key, _alternate_book_id(key)]),
                    BookfusionHighlight.matched_book_id.is_(None),
                ).update({BookfusionHighlight.matched_book_id: entry.matched_book_id}, synchronize_session=False)
            session.expunge(entry)
            return entry

    def unlink_bookfusion_by_book_id(self, book_id):
        with self.get_session() as session:
            session.query(BookfusionBook).filter(BookfusionBook.matched_book_id == book_id).update(
                {BookfusionBook.matched_book_id: None}, synchronize_session=False
            )
            session.query(BookfusionHighlight).filter(BookfusionHighlight.matched_book_id == book_id).update(
                {BookfusionHighlight.matched_book_id: None}, synchronize_session=False
            )

    def get_bookfusion_highlight_date_range(self, bookfusion_book_ids):
        with self.get_session() as session:
            result = (
                session.query(
                    func.min(BookfusionHighlight.highlighted_at),
                    func.max(BookfusionHighlight.highlighted_at),
                    func.count(BookfusionHighlight.id),
                )
                .filter(
                    BookfusionHighlight.bookfusion_book_id.in_(bookfusion_book_ids),
                    BookfusionHighlight.highlighted_at.isnot(None),
                )
                .first()
            )
            if result and result[2] > 0:
                return result
            return None

    def get_bookfusion_linked_book_ids(self, owner_ids=None):
        with self.get_session() as session:
            matches = set()
            for model in (BookfusionBook, BookfusionHighlight):
                owner = model.matched_book_id
                query = session.query(owner).filter(owner.isnot(None))
                if owner_ids is not None:
                    query = query.filter(owner.in_(owner_ids))
                matches.update(row[0] for row in query.distinct())
            return matches

    def get_bookfusion_highlight_counts_by_book_id(self, owner_ids=None):
        """Return highlight counts keyed by book_id."""
        with self.get_session() as session:
            owner = BookfusionHighlight.matched_book_id
            query = session.query(owner, func.count(BookfusionHighlight.id)).filter(owner.isnot(None))
            if owner_ids is not None:
                query = query.filter(owner.in_(owner_ids))
            return dict(query.group_by(owner).all())

    def auto_link_by_title(self, book):
        """Auto-link unmatched BookFusion highlights to a book by title similarity."""
        if not book.title:
            return
        try:
            import difflib

            from src.utils.title_utils import clean_book_title, normalize_title

            unmatched = self.get_unmatched_bookfusion_highlights()
            if not unmatched:
                return
            norm_book = normalize_title(book.title)
            for hl in unmatched:
                bf_title = clean_book_title(hl.book_title or "")
                norm_bf = normalize_title(bf_title)
                if norm_bf == norm_book or difflib.SequenceMatcher(None, norm_bf, norm_book).ratio() > 0.85:
                    if hl.bookfusion_book_id:
                        self.link_bookfusion_highlights_by_book_id(hl.bookfusion_book_id, book.id)
                        logger.info(f"Auto-linked BookFusion highlights for '{bf_title}' to book {book.id}")
        except (AttributeError, TypeError) as e:
            logger.warning(f"BookFusion auto-link failed: {e}")
