"""Exercise the Calibre, Audiobookshelf and BookFusion boundaries against local HTTP services."""

import io
import threading
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import pytest
from bs4 import BeautifulSoup
from flask import Flask, Response
from test_bookfusion_library import library
from test_bookfusion_progress import services
from werkzeug.serving import make_server

from src.blueprints.bookfusion_progress import progress_bp
from src.blueprints.calibre import calibre_bp
from src.blueprints.matching_bp import matching_bp
from src.db.models import Book, State
from src.services.cache_cleanup_service import CacheCleanupService


def _epub(text):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr(ZipInfo("mimetype"), "application/epub+zip")
        archive.writestr(
            ZipInfo("META-INF/container.xml"),
            """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
          <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""",
        )
        archive.writestr(
            ZipInfo("content.opf"),
            """<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
          <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Winter</dc:title></metadata>
          <manifest><item href="title.xhtml" id="one" media-type="application/xhtml+xml"/></manifest>
          <spine><itemref idref="one"/></spine></package>""",
        )
        archive.writestr(
            ZipInfo("title.xhtml"), f'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>{text}</p></body></html>'
        )
    return data.getvalue()


@pytest.fixture
def shelf(library, services, tmp_path, monkeypatch):
    web, events, db = library
    app = web.application
    container = app.config["container"]
    api = Flask("desktop_and_audio")
    events.epub = _epub("The first snowfall.")
    audio = {
        "id": "audio",
        "media": {"duration": 3600, "metadata": {"title": "Winter", "authorName": "A Writer"}},
        "libraryFiles": [{"ino": "other", "ext": "epub"}],
    }

    @api.get("/opds/search/<query>")
    def catalog(query):
        if events.offline:
            return "", 503
        return """<feed xmlns="http://www.w3.org/2005/Atom">
          <link rel="start" href="/opds?library_id=Books"/>
          <entry><title>Winter</title><id>urn:uuid:winter</id><author><name>A Writer</name></author>
            <link rel="http://opds-spec.org/acquisition" type="application/epub+zip" href="/get/epub/8/Books"/>
          </entry></feed>"""

    @api.get("/get/epub/8/Books")
    def download():
        events.downloads.append(8)
        return Response(events.epub, mimetype="application/epub+zip")

    @api.get("/api/me")
    def account():
        return {"username": "reader"}

    @api.get("/api/libraries")
    def libraries():
        return {"libraries": [{"id": "spoken", "name": "Spoken", "mediaType": "book"}]}

    @api.get("/api/libraries/spoken/items")
    def items():
        return {"results": [audio]}

    @api.get("/api/items/audio")
    def details():
        return audio

    @api.get("/api/items/audio/file/other")
    def other():
        return Response(_epub("A different edition."), mimetype="application/epub+zip")

    with make_server("127.0.0.1", 0, api) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        for key, value in {
            "CALIBRE_URL": url,
            "CALIBRE_LIBRARY": "Books",
            "CALIBRE_ENABLED": "true",
            "GRIMMORY_ENABLED": "false",
            "GRIMMORY_2_ENABLED": "false",
            "ABS_SERVER": url,
            "ABS_KEY": "local",
            "ABS_ENABLED": "true",
            "ABS_LIBRARY_IDS": "",
            "KOSYNC_ENABLED": "false",
            "STORYTELLER_ENABLED": "false",
            "HARDCOVER_ENABLED": "false",
            "BOOKFUSION_ACCESS_TOKEN": "local-reader-token",
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr("src.api.bookfusion_reader.USER_API", services.url + "/api/user")
        for blueprint in (calibre_bp, matching_bp, progress_bp):
            app.register_blueprint(blueprint)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            app.config.update(
                sync_manager=container.sync_manager(), EBOOK_DIR=tmp_path / "books", ABS_COLLECTION_NAME=""
            )
            browser = BeautifulSoup(web.get("/bookfusion?source=calibre").data, "html.parser")
            path = browser.select_one(".bf-pair")["href"]
            page = BeautifulSoup(web.get(path).data, "html.parser")
            yield SimpleNamespace(
                web=web,
                db=db,
                events=events,
                container=container,
                reader=services,
                path=path,
                form={"ebook_filename": page.select_one("input[name=ebook_filename]")["value"]},
            )
        finally:
            server.shutdown()
            thread.join()


def test_send_and_pair_retries_the_exact_saved_edition(shelf):
    shelf.events.upload_error = "check"
    response = shelf.web.post(
        shelf.path,
        data={
            **shelf.form,
            "audiobook_id": "audio",
            "action": "save",
            "send_bookfusion": "1",
        },
    )
    retry = BeautifulSoup(response.data, "html.parser").select_one("form")
    book = shelf.db.get_book_by_abs_id("audio")
    assert (book.sync_mode, book.status, book.duration) == ("audiobook", "pending", 3600)
    assert shelf.db.get_bookfusion_progress_link(book.id) is None
    shelf.events.offline = True
    shelf.events.upload_error = None
    CacheCleanupService(shelf.db, shelf.container.epub_cache_dir()).cleanup()
    path, _ = shelf.container.background_job_service()._phase_acquire_epub(book, lambda *_: None)
    assert path.read_bytes() == shelf.events.epub
    response = shelf.web.post(retry["action"], data={"edition": retry.select_one("input")["value"]})
    assert response.status_code == 200
    assert shelf.events.downloads == [8]
    assert shelf.events.files == [ZipFile(io.BytesIO(shelf.events.epub)).read("title.xhtml")]
    assert shelf.db.get_bookfusion_book_by_book_id(book.id).bookfusion_id == "73"
    assert shelf.db.get_bookfusion_progress_link(book.id) is None


def test_tracked_ebook_can_gain_audio_offline_without_reusing_reader_position(shelf, monkeypatch):
    monkeypatch.setenv("ABS_ENABLED", "false")
    page = BeautifulSoup(shelf.web.get("/match?search=Winter").data, "html.parser")
    option = page.select_one(".eb-option[data-source-id^='calibre:']")
    response = shelf.web.post(
        "/match",
        data={
            "ebook_source_id": option["data-pairing-id"],
            "ebook_filename": option.select_one("input")["value"],
            "action": "ebook_only",
        },
    )
    assert response.status_code == 200
    (book,) = shelf.db.get_all_books()
    assert book.abs_id is None
    # A separate KOReader copy can be linked before BookFusion is connected.
    book.kosync_doc_id = "a" * 32
    shelf.db.save_book(book)
    link = f"/api/bookfusion/progress/{book.id}/link"
    assert shelf.web.post(link, json={"query": "Winter", "id": "73"}).json == {"success": True}
    shelf.reader.position = {"percentage": 27.5}
    shelf.container.bookfusion_progress().sync_linked(book.id, set(), shelf.container)
    assert shelf.db.get_state(book.id, "bookfusion").percentage == 0.275

    monkeypatch.setenv("ABS_ENABLED", "true")
    monkeypatch.setenv("CALIBRE_ENABLED", "false")
    response = shelf.web.post(
        "/match",
        data={
            "action": "attach_audiobook",
            "link_book_id": book.id,
            "audiobook_id": "audio",
        },
    )
    assert response.status_code == 200
    (paired,) = shelf.db.get_all_books()
    assert (paired.id, paired.abs_id, paired.status) == (book.id, "audio", "pending")
    assert [(j.event, j.abs_id) for j in shelf.db.get_reading_journals(book.id)] == [("started", "audio")]
    assert shelf.db.get_bookfusion_progress_link(book.id) is None
    assert shelf.db.get_state(book.id, "bookfusion") is None
    assert shelf.events.downloads == [8] and shelf.events.files == []


def test_changed_edition_requires_fresh_consent_before_rebuilding_alignment(shelf):
    book = shelf.db.save_book(Book(title="Winter", abs_id="audio"))
    form = {**shelf.form, "action": "pair", "audiobook_id": "audio"}
    assert shelf.web.post(shelf.path, data=form).status_code == 200
    book = shelf.db.get_book_by_id(book.id)
    assert (book.author, book.duration) == ("A Writer", 3600)
    book.status = "active"
    shelf.db.save_book(book)
    shelf.container.alignment_service()._save_alignment(book.id, [{"ts": 0, "char": 0}])
    shelf.db.add_reading_journal(book.id, "note", entry="Keep me")
    shelf.db.save_state(State(book_id=book.id, client_name="kosync", percentage=0.8))
    shelf.db.save_state(State(book_id=book.id, client_name="abs", percentage=0.7))
    assert shelf.web.post(f"/api/bookfusion/progress/{book.id}/link", json={"query": "Winter", "id": "73"}).json == {
        "success": True
    }

    check = f"/library/calibre/saved/{book.id}/check"
    form = {}
    for text in ("A second edition.", "An entirely different revision."):
        shelf.events.epub = _epub(text)
        response = shelf.web.post(check, data=form)
        assert response.status_code == 409
        review = BeautifulSoup(response.data, "html.parser").select_one("form")
        check = review["action"]
        form = {field["name"]: field["value"] for field in review.select("[name]")}
        assert shelf.db.get_book_by_id(book.id).ebook_filename == book.ebook_filename
        assert shelf.db.get_bookfusion_progress_link(book.id).user_book_id == "73"
        assert shelf.container.alignment_service()._get_alignment(book.id) == [{"ts": 0, "char": 0}]

    assert shelf.web.post(check, data=form).status_code == 200
    (updated,) = shelf.db.get_all_books()
    assert (updated.id, updated.abs_id, updated.status) == (book.id, "audio", "pending")
    assert shelf.container.ebook_parser().resolve_book_path(updated.ebook_filename).read_bytes() == shelf.events.epub
    assert shelf.db.get_bookfusion_progress_link(book.id) is None
    stale = {"query": "Winter", "id": "73", "ebook": book.ebook_filename, "audio": "audio"}
    assert shelf.web.post(f"/api/bookfusion/progress/{book.id}/link", json=stale).status_code == 409
    assert shelf.container.alignment_service()._get_alignment(book.id) is None
    assert [(s.client_name, s.percentage) for s in shelf.db.get_states_for_book(book.id)] == [("abs", 0.7)]
    assert [j.entry for j in shelf.db.get_reading_journals(book.id)] == ["Keep me"]


def test_damaged_cache_never_redirects_an_upload_to_a_namesake(shelf):
    assert shelf.web.post(shelf.path, data={**shelf.form, "action": "track"}).status_code == 200
    (book,) = shelf.db.get_all_books()
    cache = shelf.container.epub_cache_dir() / book.ebook_filename
    cache.write_bytes(_epub("Wrong saved file."))
    books = shelf.container.books_dir()
    books.mkdir(exist_ok=True)
    (books / book.ebook_filename).write_bytes(_epub("Same filename, another book."))
    response = shelf.web.post("/api/bookfusion/upload", json={"abs_id": book.id})
    assert response.status_code == 409
    assert shelf.events.files == []
