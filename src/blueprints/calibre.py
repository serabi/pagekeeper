"""Choose a Calibre EPUB, with optional Audiobookshelf and BookFusion connections."""

import math
import re

from flask import Blueprint, render_template, request
from requests import RequestException

from src.api.bookfusion_client import bookfusion_enabled
from src.blueprints.helpers import EbookResult, dashboard_origin_allowed, get_audiobook_author, get_container
from src.blueprints.settings_bp import dashboard_admin_allowed
from src.services.bookfusion_library import paired_epub, upload_paired_book
from src.services.calibre_library import CalibreLibrary, current_calibre_number
from src.services.calibre_pairing import Audiobook, EditionChange, attach_saved_ebook, save_selection
from src.services.library_browser import LibraryError
from src.utils.runtime_config import get_bool

calibre_bp = Blueprint("calibre", __name__)


def _authorized():
    if not dashboard_admin_allowed() or not dashboard_origin_allowed():
        raise LibraryError("Dashboard administrator access required.", 403)


@calibre_bp.errorhandler(LibraryError)
def pairing_error(error):
    return render_template("calibre_pairing.html", error=str(error)), error.status


def can_browse():
    return get_bool("CALIBRE_ENABLED") and dashboard_admin_allowed() and dashboard_origin_allowed()


def match_results(query, selected_source):
    """Include the exact previously selected edition even after searching for different audio."""
    source = CalibreLibrary()
    editions = source.browse(query[:500]).editions if query else []
    if selected_source.startswith("calibre:"):
        edition_id = selected_source.removeprefix("calibre:")
        if not any(entry.id == edition_id for entry in editions):
            editions = [_lookup(source, edition_id), *editions]
    return [
        EbookResult(
            name=entry.filename,
            title=entry.title,
            authors=entry.authors,
            source=source.label,
            source_id=f"calibre:{entry.id}",
            cover_url=entry.cover_url,
        )
        for entry in editions
    ]


def _audio_items():
    service = get_container().abs_service()
    if not service.is_available():
        return []
    try:
        return service.get_audiobooks()
    except (RequestException, ValueError):
        raise LibraryError("Could not reach Audiobookshelf. Check the connection in Settings.") from None


def _audio(item):
    media = item.get("media") or {}
    metadata = media.get("metadata") or {}
    title = metadata.get("title") or item.get("name") or "Untitled"
    narrator = metadata.get("narratorName") or ", ".join(
        n for n in metadata.get("narrators") or [] if isinstance(n, str)
    )
    duration = media.get("duration")
    if not item.get("id") or type(duration) not in (float, int) or not math.isfinite(duration) or duration <= 0:
        return None
    return Audiobook(item["id"], title, duration, get_audiobook_author(item), narrator)


def _selected_audio(abs_id):
    if not isinstance(abs_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,255}", abs_id) or abs_id in (".", ".."):
        raise LibraryError("Choose an audiobook from Audiobookshelf.", 400)
    if not any(item.get("id") == abs_id for item in _audio_items()):
        raise LibraryError("This audiobook is no longer in the selected libraries.", 409)
    details = get_container().abs_service().get_item_details(abs_id)
    audio = _audio(details) if details and details.get("id") == abs_id else None
    if not audio:
        raise LibraryError("Could not verify the selected audiobook. Check Audiobookshelf and try again.", 409)
    return audio


def _lookup(source, edition_id):
    match = re.fullmatch(r"([0-9]{1,18})-[0-9a-f]{64}", edition_id)
    if not match:
        raise LibraryError("Select an EPUB from Calibre.", 400)
    editions = source.browse(f"id:{match[1]}").editions
    if len(editions) != 1 or editions[0].id != edition_id:
        raise LibraryError("This edition changed. Refresh the library and select it again.", 409)
    return editions[0]


@calibre_bp.get("/library/calibre/<edition_id>")
def select(edition_id):
    _authorized()
    if not get_bool("CALIBRE_ENABLED"):
        raise LibraryError("Connect Calibre in Settings first.", 409)
    source = CalibreLibrary()
    edition = _lookup(source, edition_id)
    container = get_container()
    saved = container.database_service().get_book_by_calibre_source_id(edition.source_item_id)
    search = request.args.get("q", edition.title).strip()[:500]
    audio_enabled = container.abs_service().is_available() and not (saved and saved.abs_id)
    results = []
    audio_error = None
    if search and audio_enabled:
        try:
            for item in _audio_items():
                audio = _audio(item)
                if audio and search.casefold() in f"{audio.title} {audio.author}".casefold():
                    results.append(audio)
        except LibraryError as exc:
            audio_error = str(exc)
    return render_template(
        "calibre_pairing.html",
        edition=edition,
        label=source.label,
        saved=saved,
        audio_enabled=audio_enabled,
        search=search,
        results=results,
        audio_error=audio_error,
        relink_bookfusion=saved
        and audio_enabled
        and container.database_service().get_bookfusion_progress_link(saved.id),
        can_send=bool(container.bookfusion_client().upload_api_key),
    )


@calibre_bp.post("/library/calibre/<edition_id>")
def save(edition_id):
    action = request.form.get("action")
    abs_id = request.form.get("audiobook_id")
    if action == "save":
        action = _selection_action(pair=bool(abs_id))
    return save_from_form(edition_id, action, abs_id)


def _selection_action(*, pair):
    action = "pair" if pair else "track"
    return "send_" + action if request.form.get("send_bookfusion") == "1" else action


def save_match(source, action):
    _authorized()
    abs_id = request.form.get("audiobook_id")
    expected_id = None
    if action == "attach_ebook":
        target = get_container().database_service().get_book_by_ref(request.form.get("attach_abs_id"))
        if not target or not target.abs_id:
            raise LibraryError("Choose an existing audiobook.", 409)
        abs_id, expected_id = target.abs_id, target.id
    elif action not in ("", "ebook_only"):
        raise LibraryError("Choose a Calibre ebook to pair or track.", 400)
    save_action = _selection_action(pair=action != "ebook_only")
    return save_from_form(source.removeprefix("calibre:"), save_action, abs_id, expected_id=expected_id)


def save_from_form(edition_id, action, abs_id, *, expected_id=None):
    _authorized()
    if action not in {"track", "pair", "send_track", "send_pair"}:
        raise LibraryError("Choose how to save this book.", 400)
    audio = _selected_audio(abs_id) if action in {"pair", "send_pair"} else None
    return _save_edition(edition_id, request.form.get("ebook_filename"), action, audio, expected_id=expected_id)


@calibre_bp.post("/library/calibre/saved/<int:book_id>/check")
def check_saved(book_id):
    _authorized()
    book = get_container().database_service().get_book_by_id(book_id)
    number = current_calibre_number(book.calibre_source_id) if book else None
    if not number or not get_bool("CALIBRE_ENABLED"):
        raise LibraryError("Reconnect the Calibre library that supplied this EPUB.", 409)
    editions = CalibreLibrary().browse(f"id:{number}").editions
    if len(editions) != 1 or editions[0].source_item_id != book.calibre_source_id:
        raise LibraryError("This book is no longer in that Calibre library. Your saved copy is unchanged.", 409)
    edition = editions[0]
    return _save_edition(edition.id, edition.filename, "track", None, expected_id=book_id, checking=True)


def _save_edition(edition_id, filename, action, audio, *, expected_id, checking=False):
    container = get_container()
    sending = action.startswith("send_")
    if sending and not container.bookfusion_client().upload_api_key:
        raise LibraryError("Enable BookFusion and save an upload key first.", 409)
    try:
        book, content = save_selection(
            container,
            edition_id,
            filename,
            audio,
            confirmation=None if checking else request.form.get("revision"),
            expected_id=expected_id,
        )
    except EditionChange as change:
        return render_template(
            "calibre_pairing.html",
            change=change.review,
            action=action,
            audio=audio,
            edition_id=edition_id,
            filename=filename,
            sending=sending,
        ), 409
    return _result(book, content if sending else None, checked=checking)


def attach_from_form(book, abs_id):
    _authorized()
    if book.sync_mode != "ebook_only" or book.abs_id:
        raise LibraryError("This book is already paired. Open its reading record.", 409)
    audio = _selected_audio(abs_id)
    saved = attach_saved_ebook(get_container(), book, audio)
    return _result(saved)


@calibre_bp.post("/library/calibre/saved/<int:book_id>/send")
def retry_send(book_id):
    _authorized()
    container = get_container()
    book = container.database_service().get_book_by_id(book_id)
    if not book or not book.calibre_source_id or request.form.get("edition") != book.ebook_filename:
        raise LibraryError("Your saved edition changed. Open the book to review it.", 409)
    if not container.bookfusion_client().upload_api_key:
        raise LibraryError("Enable BookFusion and save an upload key first.", 409)
    return _result(book, paired_epub(container, book, book.ebook_filename))


def _result(book, content=None, *, checked=False):
    upload = upload_error = None
    retry = False
    if content is not None:
        try:
            upload, _ = upload_paired_book(get_container(), book, book.calibre_filename, content)
        except LibraryError as exc:
            upload_error = str(exc)
            retry = exc.status >= 500
    bookfusion = bookfusion_enabled()
    return render_template(
        "calibre_pairing.html",
        book=book,
        checked=checked,
        upload=upload,
        upload_error=upload_error,
        retry=retry,
        bookfusion=bookfusion,
        progress_linked=bookfusion and get_container().database_service().get_bookfusion_progress_link(book.id),
    )
