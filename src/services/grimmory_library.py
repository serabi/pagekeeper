"""Select exact files from one configured Grimmory server."""

import re
import unicodedata

from src.services.library_browser import (
    MAX_EPUB_BYTES,
    LibraryEdition,
    LibraryError,
    LibraryPage,
    fetch_edition,
    safe_epub_filename,
)
from src.utils.grimmory_labels import grimmory_cover_proxy_prefix, grimmory_label

SOURCE_ID = re.compile(r"(default|2):[0-9]+:[0-9]+")
PAGE_SIZE = 24


def sort_title(title):
    """Shelve "The Élan" under E."""
    folded = unicodedata.normalize("NFKD", title).casefold()
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return re.sub(r"^[\W_]*(?:(?:a|an|the)\s+)?[\W_]*", "", folded) or folded


def shelf_letter(title):
    first = sort_title(title)[:1].upper()
    return first if "A" <= first <= "Z" else "#" if first < "A" else ""


def grimmory_sources(container):
    group = container.grimmory_client_group()
    if not group.is_configured():
        return []
    return [GrimmoryLibrary(client) for client in group.clients if client.is_configured()]


class GrimmoryLibrary:
    def __init__(self, client):
        self.client = client
        self.key = "grimmory-2" if client.instance_id == "2" else "grimmory"
        self.label = grimmory_label(client.instance_id)

    def _edition(self, book):
        source_id = self.client.book_file_source_id(book)
        if not source_id or not SOURCE_ID.fullmatch(source_id) or not safe_epub_filename(book.get("fileName")):
            return None
        if (book.get("bookType") or "").upper() == "AUDIOBOOK":
            return None
        return LibraryEdition(
            id=source_id,
            title=book.get("title") or book["fileName"],
            filename=book["fileName"],
            authors=book.get("authors") or "",
            cover_url=f"{grimmory_cover_proxy_prefix(self.client.instance_id)}/{book['id']}",
        )

    def editions(self, query, *, refresh=False):
        try:
            books = self.client.search_books(query, refresh=refresh, require_available=True)
        except (ConnectionError, ValueError):
            raise LibraryError(f"Could not reach {self.label}. Check the connection in Settings.") from None
        return [edition for book in books if (edition := self._edition(book))]

    def browse(self, query, *, cursor=None, refresh=False):
        if cursor is not None and not re.fullmatch(r"[0-9]{1,9}", cursor):
            raise LibraryError("This page is unavailable. Refresh the library.", 400)
        editions = self.editions(query, refresh=refresh)
        editions.sort(key=lambda item: (sort_title(item.title), item.authors.casefold(), item.id))
        start = int(cursor or 0)
        end = start + PAGE_SIZE
        letters = {}
        if not query and len(editions) > PAGE_SIZE:
            for index, edition in enumerate(editions):
                if letter := shelf_letter(edition.title):
                    letters.setdefault(letter, str(index))
        return LibraryPage(
            editions[start:end],
            next_cursor=str(end) if end < len(editions) else None,
            previous_cursor=str(max(0, start - PAGE_SIZE)) if start else None,
            total=len(editions),
            letters=letters,
            letter=shelf_letter(editions[start].title) if start < len(editions) else "",
        )

    def fetch_epub(self, edition_id):
        if not SOURCE_ID.fullmatch(edition_id):
            raise LibraryError("Select a Grimmory EPUB.", 400)
        book = self.client.find_book_file_by_source_id(edition_id)
        edition = self._edition(book) if book else None
        if not edition or edition.id != edition_id:
            raise LibraryError("This edition is no longer available. Refresh the library and select it again.", 409)
        content = self.client.download_book(
            book["id"], file_id=book["bookFileId"], verify_primary=True, max_bytes=MAX_EPUB_BYTES
        )
        if not content:
            raise LibraryError(f"Could not download this EPUB from {self.label}. Check its availability and size.")
        return edition, content


def unique_grimmory_epub(container, filename):
    """Old reading records only have a filename. Never guess which library owns it."""
    sources = grimmory_sources(container)
    if not sources:
        raise LibraryError("Could not locate ebook file", 500)
    matches = [
        (source, edition) for source in sources for edition in source.editions(filename) if edition.filename == filename
    ]
    if len(matches) != 1:
        raise LibraryError("Could not identify one EPUB. Choose the edition in Library Browser.", 409)
    source, edition = matches[0]
    return fetch_edition(source, edition.id, filename)[1]
