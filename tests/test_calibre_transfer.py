"""Exercise Calibre and BookFusion through their HTTP boundaries."""

import hashlib
import io
import threading
from zipfile import ZipFile, ZipInfo

import pytest
from bs4 import BeautifulSoup
from flask import Flask, Response, request
from PIL import Image
from test_bookfusion_library import library
from werkzeug.serving import make_server

from src.blueprints.covers import covers_bp
from src.blueprints.settings_bp import settings_bp


@pytest.fixture
def calibre(library, monkeypatch):
    web, events, _ = library
    web.application.register_blueprint(settings_bp)
    web.application.register_blueprint(covers_bp)
    api = Flask("calibre")
    events.thumbnails = []
    events.updated = "2026-01-02"
    content = io.BytesIO()
    Image.new("RGB", (92, 136), "teal").save(content, "JPEG")
    events.cover = content.getvalue()

    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    @api.before_request
    def authenticate():
        auth = request.authorization
        if not auth or auth.type != "digest" or auth.username != "reader":
            return "", 401, {"WWW-Authenticate": 'Digest realm="books", nonce="local", qop="auth", algorithm=SHA-256'}
        identity = digest("reader:books:local")
        resource = digest(f"GET:{auth.uri}")
        if auth.response != digest(f"{identity}:local:{auth.nc}:{auth.cnonce}:auth:{resource}"):
            return "", 403

    @api.get("/prefix/opds")
    def libraries():
        return """<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id>calibre-library:Family Books</id></entry></feed>"""

    @api.get("/prefix/opds/search/<query>")
    def search(query):
        if request.args["library_id"] != "Family Books":
            return "", 404
        if query == "formats:EPUB and (id:8)":
            number, paging = 8, ""
        elif query in ("formats:EPUB", "formats:EPUB and (Home)"):
            if request.args["offset"] == "0":
                number, paging = 7, '<link rel="next" href="?library_id=Family+Books&amp;offset=1"/>'
            else:
                number, paging = 8, '<link rel="previous" href="?library_id=Family+Books&amp;offset=0"/>'
        else:
            return "No books found", 404
        uuid = "replacement" if events.stale else f"book-{number}"
        return f"""<feed xmlns="http://www.w3.org/2005/Atom">
          <link rel="start" href="/prefix/opds?library_id=Family+Books"/>{paging}
          <entry><title>Home</title><id>urn:uuid:{uuid}</id><author><name>A Writer</name></author>
            <updated>{events.updated}</updated>
            <link rel="http://opds-spec.org/thumbnail" href="/prefix/get/thumb/{number}/Family%20Books"/>
            <link rel="http://opds-spec.org/acquisition" type="application/epub+zip"
                  href="/prefix/get/epub/{number}/Family%20Books"/>
          </entry></feed>"""

    @api.get("/prefix/get/thumb/<int:number>/Family Books")
    def thumbnail(number):
        events.thumbnails.append(number)
        return Response(events.cover, mimetype="image/jpeg")

    @api.get("/prefix/get/epub/<int:number>/Family Books")
    def download(number):
        events.downloads.append(number)
        content = io.BytesIO()
        with ZipFile(content, "w") as archive:
            archive.writestr(ZipInfo("META-INF/container.xml"), "<container/>")
            archive.writestr(ZipInfo("title.xhtml"), f"Edition {number}")
        return Response(content.getvalue(), mimetype="application/epub+zip")

    with make_server("127.0.0.1", 0, api) as server:
        settings = {
            "CALIBRE_URL": f"http://127.0.0.1:{server.server_port}/prefix",
            "CALIBRE_LIBRARY": "Family Books",
            "CALIBRE_LABEL": "Family shelf",
            "CALIBRE_USERNAME": "reader",
            "CALIBRE_PASSWORD": "local",
        }
        for key, value in settings.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv("CALIBRE_ENABLED", "true")
        monkeypatch.setenv("GRIMMORY_ENABLED", "false")
        monkeypatch.setenv("GRIMMORY_2_ENABLED", "false")
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield web, events, settings
        finally:
            server.shutdown()
            thread.join()


def test_send_selected_calibre_edition_once(calibre):
    web, events, settings = calibre
    assert web.post("/api/calibre/libraries", json=settings).json == {"libraries": ["Family Books"]}
    first = BeautifulSoup(web.get("/bookfusion?q=Home").data, "html.parser")
    assert [option.text for option in first.select("select[name=source] option")] == ["Family shelf"]
    second = BeautifulSoup(web.get(first.select_one(".bf-pages a")["href"]).data, "html.parser")
    item = second.select_one("input[name=edition]")
    selected = {"source": item["data-source"], "edition_id": item["value"], "filename": item["data-filename"]}
    assert web.post("/api/bookfusion/send", json=selected).json == {"status": "sent"}
    assert events.downloads == [8]
    assert web.post("/api/bookfusion/send", json=selected).json == {"status": "already_present"}
    assert events.files == [b"Edition 8"]
    assert events.finalized == [("Home", "A Writer")]


def test_replaced_calibre_edition_stops_before_download(calibre):
    web, events, _ = calibre
    page = BeautifulSoup(web.get("/bookfusion?source=calibre&cursor=1").data, "html.parser")
    item = page.select_one("input[name=edition]")
    events.stale = True
    response = web.post(
        "/api/bookfusion/send",
        json={"source": "calibre", "edition_id": item["value"], "filename": item["data-filename"]},
    )
    assert response.status_code == 502
    assert events.downloads == []
    assert events.files == []


def thumbnail_url(web):
    page = BeautifulSoup(web.get("/bookfusion?source=calibre").data, "html.parser")
    return page.select_one("[data-thumbnail]")["data-thumbnail"]


def test_calibre_thumbnail_is_deferred_and_scoped(calibre, monkeypatch):
    web, events, _ = calibre
    url = thumbnail_url(web)
    assert events.thumbnails == []
    response = web.get(url)
    assert response.cache_control.private
    with Image.open(io.BytesIO(response.data)) as image:
        assert image.size == (92, 136)
    events.updated = "2026-02-01"
    assert thumbnail_url(web) != url
    monkeypatch.setenv("CALIBRE_LIBRARY", "Other")
    assert web.get(url).status_code == 404
    assert events.thumbnails == [7]


@pytest.mark.parametrize("failure", ["invalid", "oversize"])
def test_calibre_thumbnail_falls_back_without_caching(calibre, failure):
    web, events, _ = calibre
    events.cover = b"<html>login</html>" if failure == "invalid" else events.cover + bytes(512 * 1024)
    response = web.get(thumbnail_url(web))
    assert response.status_code == 204
    assert response.cache_control.no_store
