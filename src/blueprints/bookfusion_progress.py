"""Dashboard controls for BookFusion device authorization and progress pairing."""

from flask import Blueprint, jsonify, request, session
from sqlalchemy.exc import IntegrityError

from src.api.bookfusion_reader import ReaderError
from src.blueprints.helpers import dashboard_origin_allowed, get_container, get_database_service
from src.blueprints.settings_bp import dashboard_admin_allowed
from src.db.models import BookFusionProgressLink
from src.utils.bookfusion_position import verified_epub

progress_bp = Blueprint("bookfusion_progress", __name__, url_prefix="/api/bookfusion/progress")


@progress_bp.before_request
def authorize():
    if not dashboard_origin_allowed() or not dashboard_admin_allowed():
        return jsonify(error="Dashboard administrator access required."), 403


@progress_bp.after_request
def prevent_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@progress_bp.errorhandler(ReaderError)
def reader_error(error):
    return jsonify(error=str(error)), error.status


@progress_bp.post("/device")
def device():
    owner, details = get_container().bookfusion_reader().start()
    session["bookfusion_login"] = owner
    return jsonify(details)


@progress_bp.post("/poll")
def poll():
    result = get_container().bookfusion_reader().poll(session.get("bookfusion_login"))
    if result["status"] == "connected":
        session.pop("bookfusion_login", None)
    return jsonify(result)


@progress_bp.post("/disconnect")
def disconnect():
    get_container().bookfusion_reader().disconnect()
    session.pop("bookfusion_login", None)
    return jsonify(success=True)


def _search():
    data = request.get_json(silent=True)
    query = data.get("query") if isinstance(data, dict) else None
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
        raise ReaderError("Enter a book title.", 400)
    return get_container().bookfusion_reader().search(query.strip())


@progress_bp.post("/search")
def search():
    return jsonify(books=_search())


@progress_bp.post("/<int:book_id>/link")
def link(book_id):
    db = get_database_service()
    reader = get_container().bookfusion_reader()
    with reader.lock:
        book = db.get_book_by_id(book_id)
        if not BookFusionProgressLink.can_link(book):
            return jsonify(error="Choose a book with a local EPUB first."), 409
        data = request.get_json(silent=True)
        if isinstance(data, dict) and "ebook" in data and (
            data["ebook"] != book.ebook_filename or data.get("audio") != (book.abs_id or "")
        ):
            return jsonify(error="The pairing changed. Reload the book before linking BookFusion."), 409
        _, digest = verified_epub(get_container().ebook_parser(), book)
        results = _search()
        user_id = data.get("id")
        selected = next((item for item in results if item["id"] == user_id), None)
        if not selected:
            return jsonify(error="Search again and select a BookFusion edition."), 400
        try:
            db.link_bookfusion_progress(book, user_id, selected["title"], digest)
        except IntegrityError:
            return jsonify(error="One of these books already has a progress link. Unlink it first."), 409
    return jsonify(success=True)


@progress_bp.post("/<int:book_id>/unlink")
def unlink(book_id):
    with get_container().bookfusion_reader().lock:
        get_database_service().unlink_bookfusion_progress(book_id)
    return jsonify(success=True)
