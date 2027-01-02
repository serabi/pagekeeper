"""Exercise the real HTTP clients, SQLite state, EPUB parser and sync cycle offline."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from flask import Flask

from src.db.database_service import DatabaseService
from src.db.models import Book, Setting
from src.utils.settings_crypto import SettingsCrypto, reset_settings_crypto


@pytest.fixture
def services():
    state = SimpleNamespace(
        requests=[],
        position={"percentage": 0},
        time=0.0,
        poll="authorization_pending",
        position_error=None,
        writes=[],
        reject_write=False,
        audio_updates=[],
        audio_error=None,
        item_id="audio",
        advance_audio=None,
        before_write=None,
        change_epub=None,
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, data, status=200):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            self.handle_request("GET")

        def do_POST(self):
            self.handle_request("POST")

        def handle_request(self, method):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = parse_qs(raw.decode()) if self.path.startswith("/api/user/auth/") else json.loads(raw or "{}")
            state.requests.append((method, self.path, body))
            if self.path == "/api/user/auth/device":
                return self.respond(
                    {"device_code": "private-example", "user_code": "ABCD", "expires_in": 60, "interval": 1}
                )
            if self.path == "/api/user/auth/token":
                if state.poll:
                    return self.respond({"error": state.poll}, 400)
                if body.get("device_code") == ["private-example"]:
                    return self.respond({"access_token": "local-reader-token"})
                return self.respond({}, 403)
            if self.path.startswith("/api/user/"):
                if self.headers.get("Authorization") != "Bearer local-reader-token":
                    return self.respond({}, 401)
                if self.path == "/api/user/books/search":
                    return self.respond(
                        [
                            {
                                "id": 73,
                                "title": "Winter",
                                "authors": ["A. Writer"],
                                "read_url": "https://reader.bookfusion.com/books/42-winter",
                            }
                        ]
                    )
                if self.path == "/api/user/books/73/reading_position":
                    if state.position_error:
                        return self.respond({"error": "private-example"}, state.position_error)
                    if method == "POST":
                        if state.reject_write:
                            return self.respond({"error": "denied"}, 403)
                        state.writes.append(body)
                        state.position = body
                    elif state.before_write:
                        position = state.position
                        state.position = state.before_write
                        state.before_write = None
                        return self.respond(position)
                    return self.respond(state.position)
            if self.path == "/api/me":
                return self.respond({"username": "reader"})
            if self.path == "/api/me/progress/audio":
                if state.audio_error:
                    return self.respond({}, state.audio_error)
                if state.change_epub:
                    with state.change_epub.open("ab") as file:
                        file.write(b"new edition")
                    state.change_epub = None
                current = state.time
                if state.advance_audio:
                    state.time = state.advance_audio
                    state.advance_audio = None
                return self.respond({"currentTime": current})
            if self.path == "/api/items/audio":
                return self.respond({"id": state.item_id})
            if self.path == "/api/items/audio/play":
                return self.respond({"id": "playback"})
            if self.path == "/api/session/playback/sync":
                state.time = body["currentTime"]
                state.audio_updates.append(state.time)
                return self.respond({})
            if self.path == "/api/session/playback/close":
                return self.respond({})
            return self.respond({}, 404)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        state.url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def reader(tmp_path, monkeypatch, services):
    from src.blueprints.bookfusion_progress import progress_bp
    from src.blueprints.books import books_bp
    from src.utils.di_container import Container

    for key, value in {
        "DATA_DIR": str(tmp_path),
        "BOOKS_DIR": str(tmp_path / "books"),
        "PAGEKEEPER_SETTINGS_ENCRYPTION_KEY": "local-test-key",
        "BOOKFUSION_ENABLED": "true",
        "BOOKFUSION_ACCESS_TOKEN": "",
        "ABS_ENABLED": "true",
        "ABS_SERVER": services.url,
        "ABS_KEY": "local-abs",
        "ABS_PROGRESS_OFFSET_SECONDS": "0",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("src.api.bookfusion_reader.USER_API", services.url + "/api/user")
    reset_settings_crypto()
    db = DatabaseService(str(tmp_path / "reader.db"))
    container = Container()
    container.database_service.override(db)
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test-session", container=container, database_service=db)
    app.register_blueprint(progress_bp)
    app.register_blueprint(books_bp)
    try:
        yield SimpleNamespace(db=db, app=app, web=app.test_client(), container=container)
    finally:
        db.db_manager.close()
        reset_settings_crypto()


ROOT = "/api/bookfusion/progress"


def test_device_login_is_private_and_respects_poll_interval(reader, services, monkeypatch):
    now = [100.0]
    monkeypatch.setattr("src.api.bookfusion_reader.monotonic", lambda: now[0])
    start = reader.web.post(ROOT + "/device")
    assert start.json["user_code"] == "ABCD"
    assert "private-example" not in start.text
    assert reader.app.test_client().post(ROOT + "/poll").status_code == 409
    assert reader.web.post(ROOT + "/poll").json["status"] == "pending"
    assert len(services.requests) == 1
    now[0] += 1
    assert reader.web.post(ROOT + "/poll").json["status"] == "pending"
    services.poll = None
    now[0] += 1
    response = reader.web.post(ROOT + "/poll")
    assert response.json == {"status": "connected"}
    with reader.db.get_session() as session:
        token = session.query(Setting).filter_by(key="BOOKFUSION_ACCESS_TOKEN").one()
        assert SettingsCrypto.is_encrypted(token.value)
    assert reader.db.get_setting("BOOKFUSION_ACCESS_TOKEN") == "local-reader-token"
    assert reader.web.post(ROOT + "/poll").status_code == 409


def test_cross_origin_cannot_initiate_account_link(reader, services):
    with reader.web.session_transaction() as session:
        session["is_admin"] = True
    assert reader.web.post(ROOT + "/device", headers={"Origin": "https://other.example"}).status_code == 403
    assert services.requests == []


@pytest.fixture
def linked(reader, services, tmp_path, monkeypatch):
    from ebooklib import epub

    from src.sync_manager import SyncManager

    monkeypatch.setenv("BOOKFUSION_ACCESS_TOKEN", "local-reader-token")
    epub_book = epub.EpubBook()
    epub_book.set_identifier("winter")
    epub_book.set_title("Winter")
    epub_book.set_language("en")
    chapters = []
    for n in (1, 2):
        chapter = epub.EpubHtml(title=f"Part {n}", file_name=f"part{n}.xhtml", lang="en")
        chapter.content = (
            '<p id="snow">The snow fell. <em>Cold</em> \U00010400 wind carried it away.</p><p>Silence.</p>'
        )
        epub_book.add_item(chapter)
        chapters.append(chapter)
    epub_book.add_item(epub.EpubNcx())
    epub_book.spine = chapters
    reader.epub = tmp_path / "epub_cache" / "winter.epub"
    reader.epub.parent.mkdir(exist_ok=True)
    epub.write_epub(str(reader.epub), epub_book)
    c = reader.container
    text, _ = c.ebook_parser().extract_text_and_map(reader.epub)
    reader.book = reader.db.save_book(
        Book(
            title="Winter",
            abs_id="audio",
            ebook_filename="winter.epub",
            transcript_file="DB_MANAGED",
            status="active",
            duration=1000,
        )
    )
    c.alignment_service()._save_alignment(
        reader.book.id,
        [
            {"char": 0, "ts": 0},
            {"char": text.rindex("wind"), "ts": 405},
            {"char": text.rindex("away"), "ts": 710},
            {"char": len(text), "ts": 1000},
        ],
    )
    reader.manager = SyncManager(
        abs_client=c.abs_client(),
        database_service=reader.db,
        ebook_parser=c.ebook_parser(),
        alignment_service=c.alignment_service(),
        sync_clients={"ABS": c.abs_sync_client()},
        bookfusion_progress=c.bookfusion_progress(),
        data_dir=tmp_path,
        books_dir=tmp_path / "books",
    )
    reader.app.config["sync_manager"] = reader.manager
    reader.url = f"{ROOT}/{reader.book.id}"
    selected = {"query": "Winter", "id": "73"}
    response = reader.web.post(reader.url + "/link", json=selected)
    assert response.status_code == 200, response.json
    return reader


def test_handoff_uses_cfi_and_alignment_in_both_directions(linked, services):
    services.position = {
        "percentage": 78,
        "chapter_index": 1,
        "cfi": "epubcfi(/6/4[part2]!/4/2[snow],/3:4,/3:8)",
    }
    assert linked.web.post(f"/api/sync-now/{linked.book.id}").json == {"success": True, "reload": True}
    assert services.audio_updates == [405]
    assert services.writes == []
    services.time = 710
    linked.manager.sync_cycle(linked.book.id)
    assert len(services.writes) == 1
    outgoing = services.writes[0]
    assert outgoing["cfi"] == "epubcfi(/6/4!/4/2/3:20)"
    assert outgoing["chapter_index"] == 1
    assert 0.75 < outgoing["page_position_in_book"] < 1.0
    assert outgoing["percentage"] > 80
    linked.manager.sync_cycle(linked.book.id)
    assert services.audio_updates == [405]
    assert services.writes == [outgoing]
    assert linked.db.get_state(linked.book.id, "bookfusion").cfi == outgoing["cfi"]


@pytest.mark.parametrize(
    "fault",
    [
        "unavailable",
        "stale",
        "stale_audio",
        "invalid_cfi",
        "malformed",
        "rejected",
        "disabled",
        "unlinked",
        "changed_edition",
        "wrong_audio_item",
        "shadow",
        "replaced",
        "changed_during_read",
    ],
)
def test_unsafe_handoff_does_not_advance_saved_progress(linked, services, monkeypatch, fault):
    services.time = 710
    if fault == "unavailable":
        services.position_error = 503
    elif fault == "stale":
        services.before_write = {"percentage": 97}
    elif fault == "stale_audio":
        services.advance_audio = 815
    elif fault == "malformed":
        services.position = {"error": "not authorized", "percentage": 0}
    elif fault == "wrong_audio_item":
        services.audio_error = 404
        services.item_id = "another-audiobook"
        services.position = {"percentage": 78}
    elif fault == "invalid_cfi":
        services.position = {"percentage": 95, "cfi": "epubcfi(/6/40!/4/2/1:3)"}
    elif fault == "rejected":
        services.reject_write = True
    elif fault == "disabled":
        monkeypatch.setenv("BOOKFUSION_ENABLED", "false")
    elif fault == "unlinked":
        assert linked.web.post(linked.url + "/unlink").status_code == 200
    elif fault == "changed_edition":
        linked.db.migrate_book_data("audio", "another-audiobook")
    elif fault == "shadow":
        other = linked.container.ebook_parser().books_dir / "winter.epub"
        other.parent.mkdir(exist_ok=True)
        other.write_bytes(linked.epub.read_bytes() + b"different edition")
    elif fault == "replaced":
        linked.epub.write_bytes(linked.epub.read_bytes() + b"different edition")
    elif fault == "changed_during_read":
        services.time = 0
        services.position = {"percentage": 78}
        services.change_epub = linked.epub
    services.requests.clear()
    linked.manager.sync_cycle(linked.book.id)
    assert services.writes == []
    assert services.audio_updates == []
    assert linked.db.get_state(linked.book.id, "bookfusion") is None
    if fault != "rejected":
        assert not any(method == "POST" and path.endswith("/reading_position") for method, path, _ in services.requests)
    if fault in ("disabled", "unlinked", "changed_edition", "shadow", "replaced"):
        assert not any(path.startswith("/api/user/") for _, path, _ in services.requests)
    elif fault == "rejected":
        assert any(method == "POST" and path.endswith("/reading_position") for method, path, _ in services.requests)
        services.reject_write = False
        linked.manager.sync_cycle(linked.book.id)
        assert len(services.writes) == 1


def test_first_handoff_activates_unstarted_audiobook_without_a_progress_row(linked, services):
    linked.book.status = "not_started"
    linked.db.save_book(linked.book)
    services.audio_error = 404
    services.position = {"percentage": 78, "chapter_index": 1, "cfi": "epubcfi(/6/4!/4/2/3:4)"}
    linked.manager.sync_cycle()
    assert services.audio_updates == [405]
    assert linked.db.get_book_by_id(linked.book.id).status == "active"


@pytest.mark.parametrize("action", ["disconnect", "reset"])
def test_account_change_or_reset_does_not_restore_old_progress(linked, services, action):
    services.time = 710
    linked.manager.sync_cycle(linked.book.id)
    assert len(services.writes) == 1
    if action == "disconnect":
        assert linked.web.post(ROOT + "/disconnect").status_code == 200
        assert linked.db.get_setting("BOOKFUSION_ACCESS_TOKEN") == ""
    else:
        linked.db.reset_book_reading_progress(linked.book.id)
    assert linked.db.get_bookfusion_progress_link(linked.book.id) is None
    assert linked.db.get_state(linked.book.id, "bookfusion") is None
    assert services.position == services.writes[0]


def test_link_refuses_an_epub_that_no_longer_matches_the_pairing(linked):
    assert linked.web.post(linked.url + "/unlink").status_code == 200
    linked.book.kosync_doc_id = "a" * 32
    linked.db.save_book(linked.book)
    response = linked.web.post(linked.url + "/link", json={"query": "Winter", "id": "73"})
    assert response.status_code == 409
    assert linked.db.get_bookfusion_progress_link(linked.book.id) is None
