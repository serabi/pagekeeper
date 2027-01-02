"""Library sources supply browsable editions and retrieve one exact EPUB."""

import io
from dataclasses import dataclass
from typing import Protocol
from zipfile import BadZipFile, ZipFile

from src.utils.path_utils import sanitize_filename

MAX_EPUB_BYTES = 100 * 1024 * 1024


class LibraryError(Exception):
    """A user-facing error with no provider credentials or private URLs."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class LibraryEdition:
    id: str
    title: str
    filename: str
    authors: str = ""
    cover_url: str = ""

    def __post_init__(self):
        if self.cover_url and (
            not self.cover_url.startswith("/")
            or self.cover_url.startswith("//")
            or "\\" in self.cover_url
            or not self.cover_url.isprintable()
        ):
            raise LibraryError("Library cover must use a local path.")


@dataclass(frozen=True)
class LibraryPage:
    editions: list[LibraryEdition]
    next_cursor: str | None = None
    previous_cursor: str | None = None
    total: int | None = None


class LibrarySource(Protocol):
    key: str
    label: str

    def browse(self, query: str, *, cursor: str | None = None, refresh: bool = False) -> LibraryPage: ...

    def fetch_epub(self, edition_id: str) -> tuple[LibraryEdition, bytes]: ...


def get_library_sources(container) -> list[LibrarySource]:
    from src.services.calibre_library import CalibreLibrary
    from src.services.grimmory_library import grimmory_sources
    from src.utils.runtime_config import get_bool

    sources: list[LibrarySource] = list(grimmory_sources(container))
    if get_bool("CALIBRE_ENABLED"):
        sources.append(CalibreLibrary())
    return sources


def safe_epub_filename(name):
    return (
        isinstance(name, str)
        and name.lower().endswith(".epub")
        and sanitize_filename(name) == name
        and '"' not in name
        and name.isprintable()
    )


def fetch_edition(source: LibrarySource, edition_id: str, filename: str) -> tuple[LibraryEdition, bytes]:
    if not isinstance(edition_id, str) or not edition_id or not safe_epub_filename(filename):
        raise LibraryError("Select a library EPUB.", 400)
    edition, content = source.fetch_epub(edition_id)
    if edition.id != edition_id or edition.filename != filename:
        raise LibraryError("This edition changed. Refresh the library and select it again.", 409)
    if len(content) > MAX_EPUB_BYTES:
        raise LibraryError("Choose an EPUB up to 100 MB.", 413)
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            archive.getinfo("META-INF/container.xml")
    except (BadZipFile, KeyError):
        raise LibraryError("The library did not return a valid EPUB.") from None
    return edition, content
