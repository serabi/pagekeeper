"""Repository for KoSync document operations."""

from datetime import UTC, datetime

from sqlalchemy import func, or_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .base_repository import BaseRepository
from .models import Book, KosyncDocument


class KoSyncRepository(BaseRepository):
    def ensure_kosync_document(self, book):
        if not book or not book.kosync_doc_id or not book.id:
            return
        with self.get_session() as session:
            self.ensure_book_kosync_document_in_session(session, book)

    @staticmethod
    def ensure_book_kosync_document_in_session(session, book):
        stmt = sqlite_insert(KosyncDocument).values(
            document_hash=book.kosync_doc_id,
            linked_book_id=book.id,
            linked_abs_id=book.abs_id,
            filename=book.ebook_filename,
        )
        session.execute(stmt.on_conflict_do_update(
            index_elements=[KosyncDocument.document_hash],
            set_={
                "linked_book_id": book.id,
                "linked_abs_id": book.abs_id,
                "filename": func.coalesce(func.nullif(KosyncDocument.filename, ""), book.ebook_filename),
            },
            where=or_(
                KosyncDocument.linked_book_id.is_(None),
                KosyncDocument.linked_book_id == book.id,
            ),
        ))

    def get_kosync_document(self, document_hash):
        return self._get_one(KosyncDocument, KosyncDocument.document_hash == document_hash)

    def get_grimmory_sources_by_book(self, book_ids):
        """Read exact library identities for the current documents in one query."""
        if not book_ids:
            return {}
        with self.get_session() as session:
            rows = (
                session.query(Book.id, KosyncDocument.grimmory_id)
                .join(KosyncDocument, Book.kosync_doc_id == KosyncDocument.document_hash)
                .filter(
                    Book.id.in_(book_ids),
                    KosyncDocument.grimmory_id.isnot(None),
                    or_(KosyncDocument.linked_book_id == Book.id, KosyncDocument.linked_book_id.is_(None)),
                )
            )
            return {book_id: source for book_id, source in rows if source.count(":") == 2}

    def save_kosync_document(self, doc):
        doc.last_updated = datetime.now(UTC)
        return self._merge_save(doc)

    def get_all_kosync_documents(self):
        return self._get_all(KosyncDocument, order_by=KosyncDocument.last_updated.desc())

    def get_unlinked_kosync_documents(self):
        return self._get_all(
            KosyncDocument,
            KosyncDocument.linked_book_id == None,
            order_by=KosyncDocument.last_updated.desc(),
        )

    def _mutate_kosync_link(self, document_hash, *, linked_book_id, linked_abs_id):
        """Set link fields on an existing document. Returns True if it existed."""
        with self.get_session() as session:
            doc = session.query(KosyncDocument).filter(KosyncDocument.document_hash == document_hash).first()
            if doc:
                doc.linked_book_id = linked_book_id
                doc.linked_abs_id = linked_abs_id
                doc.last_updated = datetime.now(UTC)
                return True
            return False

    def link_kosync_document(self, document_hash, book_id, abs_id=None):
        return self._mutate_kosync_link(document_hash, linked_book_id=book_id, linked_abs_id=abs_id)

    def unlink_kosync_document(self, document_hash):
        return self._mutate_kosync_link(document_hash, linked_book_id=None, linked_abs_id=None)

    def delete_kosync_document(self, document_hash):
        return self._delete_one(KosyncDocument, KosyncDocument.document_hash == document_hash)

    def get_kosync_documents_for_book_by_book_id(self, book_id):
        return self._get_all(KosyncDocument, KosyncDocument.linked_book_id == book_id)

    def get_kosync_doc_by_filename(self, filename):
        if filename is None:
            return None
        return self._get_one(KosyncDocument, KosyncDocument.filename == filename)

    def get_kosync_doc_by_grimmory_id(self, grimmory_id):
        if grimmory_id is None:
            return None
        return self._get_one(KosyncDocument, KosyncDocument.grimmory_id == str(grimmory_id))

    def get_orphaned_kosync_books(self):
        """Get books with kosync_doc_id set but no matching KosyncDocument."""
        with self.get_session() as session:
            subq = session.query(KosyncDocument.document_hash)
            query = session.query(Book).filter(Book.kosync_doc_id != None).filter(~Book.kosync_doc_id.in_(subq))
            return self._query_and_expunge(session, query, one=False)
