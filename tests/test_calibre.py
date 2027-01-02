import pytest

from src.api.calibre import CalibreCatalog, CalibreError
from src.blueprints.settings_bp import _calibre_connection

CATALOG = CalibreCatalog("https://books.example/prefix", "Family Books")
FEED = b"""<feed xmlns="http://www.w3.org/2005/Atom">
  <link rel="start" href="/prefix/opds?library_id=Family+Books"/>
  <link rel="next" href="/prefix/opds/navcatalog/4f7469746c65?library_id=Family+Books&amp;offset=30"/>
  <entry><title>Home</title><author><name>A Writer</name></author><id>urn:uuid:first</id>
    <link rel="http://opds-spec.org/acquisition" type="application/epub+zip"
          href="/prefix/get/epub/7/Family%20Books" mtime="2026-01-01"/>
  </entry>
  <entry><title>Home</title><id>urn:uuid:second</id>
    <link rel="http://opds-spec.org/acquisition" type="application/pdf" href="/prefix/get/pdf/8/Family%20Books"/>
  </entry>
</feed>"""


def test_epub_edition_and_pagination():
    books, next_page, previous = CATALOG.parse_page(FEED, 0)
    assert (next_page, previous) == ("30", None)
    assert [(b.title, b.authors, b.path) for b in books] == [("Home", "A Writer", "/get/epub/7/Family%20Books")]
    replaced, _, _ = CATALOG.parse_page(FEED.replace(b"uuid:first", b"uuid:new"), 0)
    assert books[0].edition_id != replaced[0].edition_id


@pytest.mark.parametrize(
    "old, new",
    [
        (b"library_id=Family+Books", b"library_id=Default"),
        (b"/prefix/get/epub", b"https://other.example/prefix/get/epub"),
        (b"/7/Family%20Books", b"/7/Default"),
        (b"offset=30", b"offset=0"),
        (b"<feed ", b"<!DOCTYPE feed><feed "),
    ],
)
def test_rejects_unverifiable_catalog(old, new):
    with pytest.raises(CalibreError):
        CATALOG.parse_page(FEED.replace(old, new), 0)


def test_saved_password_is_scoped_to_server_and_user():
    values = {"CALIBRE_URL": CATALOG.server, "CALIBRE_LIBRARY": CATALOG.library, "CALIBRE_USERNAME": "reader"}
    saved = {**values, "CALIBRE_PASSWORD": "example"}
    assert _calibre_connection(values, saved).password == "example"
    for change in (
        {"CALIBRE_URL": "https://other.example"},
        {"CALIBRE_URL": "https://books.example/other"},
        {"CALIBRE_USERNAME": "different"},
    ):
        with pytest.raises(CalibreError):
            _calibre_connection({**values, **change}, saved)


def test_discovers_library_ids_without_navigation_categories():
    root = b"""<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><id>calibre-navcatalog:Otitle</id></entry>
      <entry><id>calibre-library:Family Books</id><title>Library: Family</title></entry>
      <entry><id>calibre-library:Work</id></entry>
    </feed>"""
    assert CATALOG.parse_libraries(root) == ["Family Books", "Work"]
