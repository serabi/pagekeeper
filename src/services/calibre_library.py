"""Calibre Desktop adapter for the BookFusion library browser."""

import re

from flask import current_app, has_app_context
from itsdangerous import Signer

from src.api.calibre import CalibreBook, CalibreCatalog, CalibreError
from src.services.library_browser import MAX_EPUB_BYTES, LibraryEdition, LibraryError, LibraryPage
from src.utils.runtime_config import get_str


def _thumbnail_signer(catalog: CalibreCatalog) -> Signer:
    scope = "\0".join(("calibre-thumbnail", catalog.server, catalog.library, catalog.username, catalog.password))
    return Signer(current_app.secret_key, salt=scope)


def _edition(book: CalibreBook, catalog: CalibreCatalog) -> LibraryEdition:
    number = book.edition_id.partition("-")[0]
    title = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", book.title)[:100]
    title = "".join(c if c.isprintable() else " " for c in title)
    cover_url = ""
    if book.thumbnail_version and has_app_context():
        token = _thumbnail_signer(catalog).sign(f"{number}-{book.thumbnail_version}").decode()
        cover_url = f"/api/cover-proxy/calibre/{token}"
    return LibraryEdition(
        cover_url=cover_url,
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
            catalog = self._catalog()
            books, following, previous = catalog.page(query, int(cursor or 0))
        except CalibreError as exc:
            raise LibraryError(str(exc)) from exc
        return LibraryPage(
            editions=[_edition(book, catalog) for book in books],
            next_cursor=following,
            previous_cursor=previous,
        )

    def fetch_epub(self, edition_id: str) -> tuple[LibraryEdition, bytes]:
        try:
            catalog = self._catalog()
            book, data = catalog.download(edition_id, limit=MAX_EPUB_BYTES)
        except CalibreError as exc:
            raise LibraryError(str(exc)) from exc
        return _edition(book, catalog), data

    def thumbnail(self, token: str) -> bytes:
        catalog = self._catalog()
        value = _thumbnail_signer(catalog).unsign(token)
        number, _, _ = value.partition(b"-")
        return catalog.thumbnail(int(number))
