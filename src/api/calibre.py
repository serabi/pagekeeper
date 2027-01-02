"""Read-only access to Calibre Desktop's Atom OPDS catalog."""

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.etree.ElementTree import ParseError

import requests
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from requests.auth import HTTPDigestAuth

ATOM = "{http://www.w3.org/2005/Atom}"
MAX_FEED = 8 * 1024 * 1024


class CalibreError(Exception):
    """A failure safe to display without disclosing credentials or request URLs."""


@dataclass(frozen=True)
class CalibreBook:
    edition_id: str
    title: str
    authors: str
    path: str
    uuid: str
    thumbnail_version: str = ""


@dataclass(frozen=True)
class CalibreCatalog:
    server: str
    library: str | None
    username: str = ""
    password: str = field(default="", repr=False)

    def __post_init__(self):
        try:
            url = urlsplit(self.server)
            valid = (
                url.scheme in {"http", "https"}
                and url.hostname
                and url.port != 0
                and url.username is None
                and not url.query
                and not url.fragment
                and "\\" not in self.server
                and not any(c.isspace() for c in self.server)
            )
        except ValueError:
            valid = False
        if not valid:
            raise CalibreError("Enter the Calibre Content server URL without credentials, query or fragment.")
        if self.library is not None and (
            not self.library or self.library in {".", ".."} or re.search(r"[/\\?#]", self.library)
        ):
            raise CalibreError("Enter the library ID from Calibre’s OPDS catalog.")
        if bool(self.username) != bool(self.password):
            raise CalibreError("Enter both the Calibre username and password, or leave both blank.")

    def _location(self, href):
        parts = urlsplit(href)
        server = urlsplit(self.server)
        if (parts.scheme and parts.scheme != server.scheme) or (parts.netloc and parts.netloc != server.netloc):
            raise CalibreError("Calibre returned a link to another server.")
        return unquote(parts.path), parse_qs(parts.query)

    def _get(self, path, *, params=None, limit=MAX_FEED):
        # Never request a URL supplied by the browser or feed, even after an auth challenge.
        url = self.server.rstrip("/") + path
        auth = HTTPDigestAuth(self.username, self.password) if self.username else None
        try:
            with requests.Session() as session:
                session.trust_env = False
                options = dict(params=params, timeout=(4, 20), stream=True, allow_redirects=False)
                response = session.get(url, auth=auth, **options)
                if (
                    response.status_code == 401
                    and self.username
                    and response.headers.get("WWW-Authenticate", "").lower().startswith("basic")
                ):
                    response.close()
                    if not url.startswith("https://"):
                        raise CalibreError("Use HTTPS for Calibre Basic authentication or switch to Digest.")
                    response = session.get(url, auth=(self.username, self.password), **options)
                with response:
                    if response.status_code in (401, 403):
                        raise CalibreError("Check the Calibre credentials and library permissions.")
                    if (
                        response.status_code == 404
                        and path.startswith("/opds/search/")
                        and b"No books found" in next(response.iter_content(4096), b"")
                    ):
                        return None
                    if response.status_code != 200:
                        raise CalibreError(
                            f"Calibre returned HTTP {response.status_code}. Check the Content server URL."
                        )
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        if len(data) + len(chunk) > limit:
                            raise CalibreError("Calibre returned more data than PageKeeper can accept.")
                        data.extend(chunk)
                    return bytes(data)
        except (requests.RequestException, UnicodeError, ValueError, KeyError) as exc:
            raise CalibreError("Cannot reach Calibre. Check the Content server and connection settings.") from exc

    @staticmethod
    def _feed(xml):
        try:
            feed = ElementTree.fromstring(xml, forbid_dtd=True)
        except (ParseError, DefusedXmlException, ValueError, LookupError) as exc:
            raise CalibreError("Calibre returned an invalid OPDS catalog.") from exc
        if feed.tag != ATOM + "feed":
            raise CalibreError("Expected an OPDS catalog from the Calibre Content server.")
        return feed

    def libraries(self):
        return self.parse_libraries(self._get("/opds"))

    def parse_libraries(self, xml):
        feed = self._feed(xml)
        prefix = "calibre-library:"
        return [
            identifier.removeprefix(prefix)
            for entry in feed.findall(ATOM + "entry")
            if (identifier := entry.findtext(ATOM + "id", "")).startswith(prefix)
        ]

    def page(self, query="", offset=0):
        if not self.library:
            raise CalibreError("Choose a Calibre library.")
        if not 0 <= offset <= 2**31 - 1:
            raise CalibreError("Invalid Calibre search or page.")
        # Filter before Calibre paginates, so a page of PDFs cannot hide later EPUBs.
        search = f"formats:EPUB and ({query})" if query else "formats:EPUB"
        path = "/opds/search/" + quote(search, safe="")
        xml = self._get(path, params={"library_id": self.library, "offset": offset})
        if xml is None:
            # Calibre signals empty searches with 404. Verify that it did not silently
            # substitute the default library for a missing or inaccessible one.
            root = self._get("/opds", params={"library_id": self.library})
            self.parse_page(root, 0)
            return [], None, None
        return self.parse_page(xml, offset)

    def parse_page(self, xml, offset):
        feed = self._feed(xml)
        try:
            pages = {}
            for link in feed.findall(ATOM + "link"):
                rel = link.get("rel")
                if rel not in {"start", "next", "previous"}:
                    continue
                _, params = self._location(link.get("href", ""))
                if params.get("library_id") != [self.library]:
                    raise CalibreError("Calibre returned another library. Check the library ID.")
                if rel == "start":
                    pages[rel] = True
                    continue
                value = int(params["offset"][0])
                if not 0 <= value <= 2**31 - 1 or (value <= offset if rel == "next" else value >= offset):
                    raise CalibreError("Invalid Calibre page. Refresh the catalog.")
                pages[rel] = str(value)
            if "start" not in pages:
                raise CalibreError("Cannot verify the Calibre library ID.")
            books = [book for entry in feed.findall(ATOM + "entry") if (book := self._book(entry))]
            return books, pages.get("next"), pages.get("previous")
        except (ValueError, LookupError) as exc:
            raise CalibreError("Calibre returned an invalid OPDS catalog.") from exc

    def _book(self, entry):
        for link in entry.findall(ATOM + "link"):
            if link.get("rel") != "http://opds-spec.org/acquisition" or link.get("type") != "application/epub+zip":
                continue
            path, _ = self._location(link.get("href", ""))
            prefix = unquote(urlsplit(self.server).path.rstrip("/"))
            match = re.fullmatch(re.escape(prefix) + r"/get/epub/([0-9]{1,18})/" + re.escape(self.library), path)
            uuid = entry.findtext(ATOM + "id", "")
            if not match or not uuid.startswith("urn:uuid:") or uuid == "urn:uuid:":
                raise CalibreError("Cannot verify the Calibre EPUB. Refresh the catalog.")
            number = match[1]
            identity = (
                self.server.rstrip("/"),
                self.library,
                number,
                uuid,
                link.get("mtime", ""),
                link.get("length", ""),
            )
            digest = hashlib.sha256("\0".join(identity).encode()).hexdigest()
            title = entry.findtext(ATOM + "title") or "Untitled"
            authors = ", ".join(node.text for node in entry.findall(f"{ATOM}author/{ATOM}name") if node.text)
            thumbnail_version = ""
            for image in entry.findall(ATOM + "link"):
                if image.get("rel") not in {"http://opds-spec.org/thumbnail", "http://opds-spec.org/image/thumbnail"}:
                    continue
                try:
                    thumb_path, _ = self._location(image.get("href", ""))
                except (ValueError, CalibreError):
                    continue
                if thumb_path == f"{prefix}/get/thumb/{number}/{self.library}":
                    updated = entry.findtext(ATOM + "updated", "")
                    thumbnail_version = hashlib.sha256(f"{digest}:{updated}".encode()).hexdigest()
                    break
            return CalibreBook(
                f"{number}-{digest}",
                title,
                authors,
                f"/get/epub/{number}/{quote(self.library, safe='')}",
                uuid,
                thumbnail_version,
            )

    def thumbnail(self, number: int):
        if not self.library:
            raise CalibreError("Choose a Calibre library.")
        path = f"/get/thumb/{number}/{quote(self.library, safe='')}"
        return self._get(path, params={"sz": "138x204"}, limit=512 * 1024)

    def download(self, edition_id, *, limit):
        match = re.fullmatch(r"([0-9]{1,18})-[0-9a-f]{64}", edition_id)
        if not match:
            raise CalibreError("Invalid Calibre edition.")
        books, _, _ = self.page(f"id:{match[1]}")
        if len(books) != 1 or books[0].edition_id != edition_id:
            raise CalibreError("This Calibre edition changed or disappeared. Refresh and select it again.")
        return books[0], self._get(books[0].path, limit=limit)
