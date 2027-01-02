"""Library sources supply browsable editions and retrieve one exact EPUB."""

import io
import posixpath
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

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
    source_item_id: str = ""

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
    letters: dict[str, str] = field(default_factory=dict)
    letter: str = ""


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


def _check_reading_order(archive):
    """Reject a broken replacement before discarding positions for the saved EPUB."""
    def read_xml(name):
        if archive.getinfo(name).file_size > 8 * 1024 * 1024:
            raise LibraryError("The EPUB's package metadata is too large to read.", 413)
        return ElementTree.fromstring(archive.read(name))

    root = read_xml("META-INF/container.xml").find(".//{*}rootfile")
    if root is None or not root.get("full-path"):
        raise LibraryError("The EPUB has no package document.", 422)
    path = root.get("full-path")
    package = read_xml(path)
    files = {item.get("id"): item.get("href") for item in package.findall("{*}manifest/{*}item")}
    spine = package.findall("{*}spine/{*}itemref")
    if not spine:
        raise LibraryError("The EPUB has no reading order.", 422)
    for entry in spine:
        href = files.get(entry.get("idref"))
        if not href:
            raise LibraryError("A chapter is missing from the EPUB.", 422)
        chapter = unquote(urlsplit(href).path)
        archive.getinfo(posixpath.normpath(posixpath.join(posixpath.dirname(path), chapter)))


def fetch_edition(source: LibrarySource, edition_id: str, filename: str, *, for_reading=False) -> tuple[LibraryEdition, bytes]:
    if not isinstance(edition_id, str) or not edition_id or not safe_epub_filename(filename):
        raise LibraryError("Select a library EPUB.", 400)
    edition, content = source.fetch_epub(edition_id)
    if edition.id != edition_id or edition.filename != filename:
        raise LibraryError("This edition changed. Refresh the library and select it again.", 409)
    validate_epub(content, for_reading=for_reading)
    return edition, content


def validate_epub(content: bytes, *, for_reading=False):
    if len(content) > MAX_EPUB_BYTES:
        raise LibraryError("Choose an EPUB up to 100 MB.", 413)
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            if for_reading:
                _check_reading_order(archive)
            else:
                archive.getinfo("META-INF/container.xml")
    except (BadZipFile, KeyError, ValueError, ParseError, DefusedXmlException, RuntimeError):
        raise LibraryError("The library did not return a valid EPUB.") from None
