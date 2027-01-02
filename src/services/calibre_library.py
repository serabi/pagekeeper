"""Calibre Desktop adapter for the BookFusion library browser."""

import re

from src.api.calibre import CalibreBook, CalibreCatalog, CalibreError
from src.services.library_browser import MAX_EPUB_BYTES, LibraryEdition, LibraryError, LibraryPage
from src.utils.runtime_config import get_str


def _edition(book: CalibreBook) -> LibraryEdition:
    number = book.edition_id.partition("-")[0]
    title = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", book.title)[:100]
    title = "".join(c if c.isprintable() else " " for c in title)
    return LibraryEdition(
        id=book.edition_id,
        title=book.title,
        authors=book.authors,
        filename=f"Calibre {number} - {title}.epub",
    )


class CalibreLibrary:
    key = "calibre"

    def __init__(self):
        self.label = get_str("CALIBRE_LABEL") or get_str("CALIBRE_LIBRARY") or "Calibre"

    @staticmethod
    def _catalog():
        return CalibreCatalog(
            get_str("CALIBRE_URL"),
            get_str("CALIBRE_LIBRARY"),
            get_str("CALIBRE_USERNAME"),
            get_str("CALIBRE_PASSWORD"),
        )

    def browse(self, query: str, *, cursor: str | None = None, refresh: bool = False) -> LibraryPage:
        if cursor and not re.fullmatch(r"[0-9]{1,10}", cursor):
            raise LibraryError("Invalid Calibre page.", status=400)
        try:
            books, following, previous = self._catalog().page(query, int(cursor or 0))
        except CalibreError as exc:
            raise LibraryError(str(exc)) from exc
        return LibraryPage(
            editions=[_edition(book) for book in books],
            next_cursor=following,
            previous_cursor=previous,
        )

    def fetch_epub(self, edition_id: str) -> tuple[LibraryEdition, bytes]:
        try:
            book, data = self._catalog().download(edition_id, limit=MAX_EPUB_BYTES)
        except CalibreError as exc:
            raise LibraryError(str(exc)) from exc
        return _edition(book), data
