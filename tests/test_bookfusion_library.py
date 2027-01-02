"""Selected Grimmory editions go directly to the BookFusion upload API."""

import io
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from bs4 import BeautifulSoup
from flask import Flask, Response, request
from werkzeug.serving import make_server

from src.app_template_context import inject_global_vars
from src.blueprints.api import api_bp
from src.blueprints.bookfusion_bp import bookfusion_bp
from src.blueprints.dashboard import dashboard_bp
from src.blueprints.reading_bp import reading_bp
from src.db.database_service import DatabaseService
from src.db.models import Book, BookfusionBook, GrimmoryBook, KosyncDocument, State
from src.services.grimmory_library import shelf_letter, sort_title
from src.utils.di_container import Container
from src.utils.markdown import render_markdown_markup, sanitize_html


@pytest.fixture
def library(tmp_path, monkeypatch):
    api = Flask("local_library")
    events = SimpleNamespace(
        downloads=[], files=[], finalized=[], duplicate=False, stale=False, upload_error=None, more=False, offline=False
    )

    @api.post("/<server>/api/v1/auth/login")
    def login(server):
        return {"accessToken": server}

    @api.get("/<server>/api/v1/books")
    def books(server):
        if events.offline:
            return {}, 503
        more = (
            [
                {
                    "id": number,
                    "libraryId": 7,
                    "metadata": {"title": f"Volume {number}"},
                    "primaryFile": {"id": number + 100, "fileName": f"volume-{number}.epub"},
                }
                for number in range(10, 34)
            ]
            if events.more
            else []
        )
        return {
            "last": True,
            "content": [
                *more,
                {
                    "id": 8,
                    "libraryId": 7,
                    "metadata": {"title": f"Winter {server}", "authors": ["A. Writer"]},
                    "primaryFile": {"id": 41, "fileName": "winter.pdf"},
                    "alternativeFormats": [{"id": 42, "fileName": "winter.epub"}],
                },
                {
                    "id": 9,
                    "libraryId": 99,
                    "metadata": {"title": "Outside configured library"},
                    "primaryFile": {"id": 43, "fileName": "outside.epub"},
                },
            ],
        }

    @api.get("/<server>/api/v1/books/8/files/42/download")
    def download(server):
        events.downloads.append(server)
        if events.stale:
            return {}, 404
        content = io.BytesIO()
        with ZipFile(content, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
            archive.writestr("META-INF/container.xml", "<container/>")
            archive.writestr("title.xhtml", f"<p>Winter {server}</p>")
        return Response(content.getvalue(), mimetype="application/epub+zip")

    @api.get("/uploads/<digest>")
    def check(digest):
        if events.upload_error == "check":
            return {}, 503
        return ({"id": 73}, 200) if events.duplicate else ({}, 404)

    @api.post("/uploads/init")
    def initiate():
        if events.upload_error == "init":
            return {"url": request.url_root + "storage", "params": []}
        return {"url": request.url_root + "storage", "params": {"key": "local-object"}}

    @api.post("/storage")
    def storage():
        with ZipFile(request.files["file"].stream) as archive:
            events.files.append(archive.read("title.xhtml"))
        return "", 204

    @api.post("/uploads/finalize")
    def finalize():
        if events.upload_error == "finalize":
            return {"error": "could not finalize", "id": 73}
        events.finalized.append((request.form["metadata[title]"], request.form["metadata[author_list][]"]))
        events.duplicate = True
        return {"id": 73}

    with make_server("127.0.0.1", 0, api) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr("src.api.bookfusion_client.CALIBRE_API", url)
        monkeypatch.setenv("BOOKFUSION_UPLOAD_API_KEY", "local-upload")
        monkeypatch.setenv("BOOKFUSION_ENABLED", "true")
        monkeypatch.setenv("BOOKFUSION_ACCESS_TOKEN", "")
        monkeypatch.setenv("ABS_ENABLED", "false")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.setenv("BOOKS_DIR", str(tmp_path / "books"))
        for prefix, name in (("GRIMMORY", "one"), ("GRIMMORY_2", "two")):
            for key, value in {
                "ENABLED": "true",
                "USER": "local",
                "PASSWORD": "local",
                "SERVER": url + "/" + name,
                "LABEL": "Library " + name,
                "LIBRARY_ID": "7",
            }.items():
                monkeypatch.setenv(f"{prefix}_{key}", value)
        db = DatabaseService(str(tmp_path / "library.db"))
        container = Container()
        container.database_service.override(db)
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
        app.config.update(TESTING=True, SECRET_KEY="local", database_service=db, container=container)
        app.context_processor(inject_global_vars)
        app.register_blueprint(bookfusion_bp)
        app.register_blueprint(api_bp)
        app.register_blueprint(dashboard_bp)
        app.register_blueprint(reading_bp)
        app.jinja_env.filters.update(markdown=render_markdown_markup, sanitize_html=sanitize_html)
        app.config["abs_service"] = container.abs_service()
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield app.test_client(), events, db
        finally:
            server.shutdown()
            thread.join()
            db.db_manager.close()


def test_send_exact_grimmory_edition_without_a_pairing(library):
    web, events, db = library
    page = web.get("/bookfusion")
    assert page.status_code == 200
    html = BeautifulSoup(page.data, "html.parser")
    assert [item["value"] for item in html.select("input[name=edition]")] == ["default:8:42"]
    second = BeautifulSoup(web.get("/bookfusion?source=grimmory-2").data, "html.parser")
    assert [item["value"] for item in second.select("input[name=edition]")] == ["2:8:42"]
    assert "Outside configured library" not in html.get_text()
    assert "winter.pdf" not in html.get_text()
    assert events.downloads == []

    selected = {"source": "grimmory-2", "edition_id": "2:8:42", "filename": "winter.epub"}
    assert web.post("/api/bookfusion/send", json=selected).json == {"status": "sent"}
    assert events.downloads == ["two"]
    assert events.files == [b"<p>Winter two</p>"]
    assert events.finalized == [("Winter two", "A. Writer")]
    assert web.post("/api/bookfusion/send", json=selected).json == {"status": "already_present"}
    assert len(events.files) == 1
    assert db.get_all_books() == []


def test_library_lists_books_to_pair_without_bookfusion(library, monkeypatch):
    web, _, _ = library
    monkeypatch.setenv("BOOKFUSION_ENABLED", "false")
    html = BeautifulSoup(web.get("/bookfusion?source=grimmory-2").data, "html.parser")
    [link] = html.select(".bf-pair")
    assert link["href"] == "/match?search=Winter+two&ebook_filename=winter.epub&ebook_source_id=2%3A8%3A42"
    assert html.select("input[name=edition], #bf-review, #bf-menu-send") == []


def test_letter_jump_opens_the_page_where_that_letter_starts(library):
    web, events, _ = library
    events.more = True
    html = BeautifulSoup(web.get("/bookfusion").data, "html.parser")
    letters = {link.get_text(strip=True): link["href"] for link in html.select(".bf-letters a")}
    assert list(letters) == ["V", "W"]
    jumped = BeautifulSoup(web.get(letters["W"]).data, "html.parser")
    assert [title.get_text() for title in jumped.select(".bf-pair strong")] == ["Winter one"]


def test_shelf_order_ignores_articles_accents_and_punctuation():
    titles = ["Zero", "The Absolute", "'Salem's Lot", "Ezra", "Émile", "1984", "A"]
    assert [(shelf_letter(title), title) for title in sorted(titles, key=sort_title)] == [
        ("#", "1984"),
        ("A", "A"),
        ("A", "The Absolute"),
        ("E", "Émile"),
        ("E", "Ezra"),
        ("S", "'Salem's Lot"),
        ("Z", "Zero"),
    ]


def test_unavailable_or_disabled_edition_never_uses_a_different_file(library, monkeypatch):
    web, events, _ = library
    selected = {"source": "grimmory-2", "edition_id": "2:8:42", "filename": "winter.epub"}
    assert web.post("/api/bookfusion/send", json={**selected, "edition_id": "2:8:41"}).status_code == 409
    assert (
        web.post("/api/bookfusion/send", json=selected, headers={"Origin": "https://other.example"}).status_code == 403
    )
    assert web.post("/api/bookfusion/send", json={**selected, "source": "grimmory"}).status_code == 409
    assert web.post("/api/bookfusion/send", json={**selected, "source": "missing"}).status_code == 409
    assert web.post("/api/bookfusion/send", json={**selected, "filename": "../winter.epub"}).status_code == 400
    events.stale = True
    assert web.post("/api/bookfusion/send", json=selected).status_code == 502
    monkeypatch.setenv("BOOKFUSION_ENABLED", "false")
    assert web.post("/api/bookfusion/send", json=selected).status_code == 409
    assert events.downloads == ["two"]
    assert events.files == []


@pytest.mark.parametrize("stage", ["check", "init", "finalize"])
def test_unconfirmed_uploads_are_never_reported_as_sent(library, stage):
    web, events, _ = library
    events.upload_error = stage
    selected = {"source": "grimmory-2", "edition_id": "2:8:42", "filename": "winter.epub"}
    assert web.post("/api/bookfusion/send", json=selected).status_code == 502
    assert len(events.files) == (1 if stage == "finalize" else 0)
    assert events.finalized == []


def test_existing_book_upload_refuses_ambiguous_grimmory_filename(library):
    web, events, db = library
    book = db.save_book(Book(title="Winter", abs_id="audio", ebook_filename="winter.epub"))
    response = web.post("/api/bookfusion/upload", json={"abs_id": book.id})
    assert response.status_code == 409
    assert events.downloads == []
    assert events.files == []


def test_existing_book_upload_reuses_saved_catalog_entry(library, tmp_path):
    web, events, db = library
    book = db.save_book(Book(title="Winter", abs_id="audio", ebook_filename="winter.epub"))
    db.save_bookfusion_book(BookfusionBook(bookfusion_id="book-73", title="Winter", highlight_count=2))
    events.duplicate = True
    (tmp_path / "books").mkdir()
    with ZipFile(tmp_path / "books" / "winter.epub", "w") as archive:
        archive.writestr("META-INF/container.xml", "<container/>")
    response = web.post("/api/bookfusion/upload", json={"abs_id": book.id})
    assert response.status_code == 200
    assert [(row.bookfusion_id, row.matched_book_id, row.highlight_count) for row in db.get_bookfusion_books()] == [
        ("book-73", book.id, 2)
    ]
    assert events.files == []


@pytest.mark.parametrize(
    ("main", "additional", "expected"),
    [("Grimmory", "", ["Main Library", "Additional Library"]), ("Personal", "Family", ["Personal", "Family"])],
)
def test_grimmory_identity_follows_each_result_and_shortcut(library, monkeypatch, main, additional, expected):
    web, events, _ = library
    monkeypatch.setenv("GRIMMORY_LABEL", main)
    monkeypatch.setenv("GRIMMORY_2_LABEL", additional)
    results = web.get("/api/grimmory/search?q=winter.epub").json
    assert [book["source"] for book in results] == expected
    page = BeautifulSoup(web.get("/bookfusion").data, "html.parser")
    assert [item.get_text(strip=True) for item in page.select("select[name=source] option")] == expected
    assert page.select_one(".bf-file").get_text(strip=True) == expected[0] + " · winter.epub"
    shortcuts = page.select(".sidebar-service-links a:has(img[src='/static/grimmory.png'])")
    assert [(link["title"], link["href"].split("/")[-1]) for link in shortcuts] == list(zip(expected, ["one", "two"]))
    assert events.downloads == []


def test_dashboard_uses_the_matching_library_name_link_and_progress(library):
    web, _, db = library
    db.set_setting("dashboard_date_sync_last_run", time.time())
    book = db.save_book(
        Book(
            title="Spring",
            ebook_filename="spring.epub",
            sync_mode="ebook_only",
            status="active",
            kosync_doc_id="a" * 32,
        )
    )
    db.save_kosync_document(
        KosyncDocument(
            document_hash=book.kosync_doc_id, linked_book_id=book.id, source="grimmory", grimmory_id="2:83:42"
        )
    )
    for server, remote_id in (("default", "82"), ("2", "83")):
        db.save_grimmory_book(
            GrimmoryBook(
                filename="spring.epub",
                title="Spring",
                server_id=server,
                raw_metadata=json.dumps({"id": int(remote_id)}),
                remote_book_id=remote_id,
                remote_file_id="42",
            )
        )
    for client, progress in (("grimmory", 0.15), ("grimmory2", 0.48)):
        db.save_state(State(book_id=book.id, client_name=client, percentage=progress, last_updated=time.time()))
    page = BeautifulSoup(web.get("/").data, "html.parser")
    item = page.select_one('a.service-item[href$="/two/book/83?tab=view"]')
    assert item.select_one(".service-name").get_text(strip=True) == "Library two"
    assert item.select_one(".service-value").get_text(strip=True) == "48.0%"
    detail = BeautifulSoup(web.get(f"/reading/book/{book.id}").data, "html.parser")
    link = detail.select_one('.bp-conn a[href$="/two/book/83?tab=view"]')
    assert link.get_text(strip=True) == "Library two"
    assert link.find_parent(class_="bp-conn").select_one(".bp-conn-value").get_text(strip=True) == "48.0%"


def test_library_pagination_search_and_refresh_stay_on_the_chosen_source(library):
    web, events, _ = library
    events.more = True
    url = "/bookfusion?source=grimmory-2"
    first = BeautifulSoup(web.get(url).data, "html.parser")
    assert len(first.select(".bf-edition")) == 24
    second = BeautifulSoup(web.get(first.select_one(".bf-pages a")["href"]).data, "html.parser")
    assert [item.get_text() for item in second.select(".bf-edition strong")] == ["Winter two"]
    previous = BeautifulSoup(web.get(second.select_one(".bf-pages a")["href"]).data, "html.parser")
    assert len(previous.select(".bf-edition")) == 24
    results = BeautifulSoup(web.get(url + "&q=writer").data, "html.parser")
    assert [item.get_text() for item in results.select(".bf-edition strong")] == ["Winter two"]
    events.offline = True
    error = BeautifulSoup(web.get(results.select_one(".bf-result-heading a")["href"]).data, "html.parser")
    assert "Library two" in error.select_one("[role=alert]").get_text()
    assert not error.select(".bf-edition")
    assert events.downloads == []
