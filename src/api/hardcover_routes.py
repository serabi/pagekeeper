# pyright: reportMissingImports=false
# Hardcover Routes - Flask Blueprint for Hardcover API endpoints
import ipaddress
import logging
import socket
from typing import Any, cast
from urllib.parse import urlparse

from flask import Blueprint, current_app, flash, jsonify, redirect, request, url_for

from src.services.hardcover_service import progress_mode
from src.utils.http import json_error

logger = logging.getLogger(__name__)

# Create Blueprint for Hardcover endpoints
hardcover_bp = Blueprint("hardcover", __name__)


def _local_book(database, ref):
    # The edition picker sends PageKeeper IDs. Older form links can still carry provider IDs.
    if ref.isdecimal():
        book = database.get_book_by_id(int(ref))
        if book:
            return book
    return database.get_book_by_ref(ref)


def _get_dependencies():
    database_service = current_app.config.get("database_service")
    container = current_app.config.get("container")
    if database_service is None or container is None:
        logger.error("Hardcover routes not initialized")
        return (
            None,
            None,
            (
                jsonify({"found": False, "message": "Hardcover routes not initialized"}),
                500,
            ),
        )
    return cast(Any, database_service), cast(Any, container), None


def _validate_custom_cover_url(raw_url):
    parsed = urlparse(raw_url)
    if parsed.scheme not in {"http", "https"}:
        return "Custom cover URL must start with http:// or https://"
    if not parsed.netloc or not parsed.hostname:
        return "Custom cover URL must include a valid host"

    hostname = parsed.hostname.strip().lower()
    if hostname == "localhost":
        return "Custom cover URL cannot use a local address"

    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_unspecified:
            return "Custom cover URL cannot use a local or private address"
        return None
    except ValueError:
        if "." not in hostname:
            return "Custom cover URL must use a fully qualified public hostname"

    try:
        resolved = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return "Custom cover URL host could not be resolved"

    for _family, _socktype, _proto, _canonname, sockaddr in resolved:
        address = sockaddr[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_unspecified:
            return "Custom cover URL cannot use a local or private address"

    return None


@hardcover_bp.route("/api/hardcover/resolve", methods=["GET"])
def api_hardcover_resolve():
    """
    Resolve a Hardcover book and return all editions.
    Auto-matches using book metadata if no input provided.

    GET /api/hardcover/resolve?abs_id={abs_id}&input={optional_url_or_id}
    """
    database_service, container, error_response = _get_dependencies()
    if error_response:
        return error_response
    database_service = cast(Any, database_service)
    container = cast(Any, container)

    abs_id = request.args.get("abs_id", "").strip()
    manual_input = request.args.get("input", "").strip()

    if not abs_id:
        return json_error(
            "Missing abs_id parameter",
            400,
            found=False,
            message="Missing abs_id parameter",
            user_message="Missing abs_id parameter",
        )

    hardcover_client = container.hardcover_client()
    if not hardcover_client.is_configured():
        return json_error(
            "Hardcover not configured",
            400,
            found=False,
            message="Hardcover not configured",
            user_message="Hardcover not configured",
        )

    book = _local_book(database_service, abs_id)
    if not book:
        return json_error("Book not found", 404, found=False, user_message="Book not found")
    service = container.hardcover_service()
    existing = database_service.get_hardcover_details(book.id)
    if existing and existing.matched_by == "cover_picker":
        existing = None
    if manual_input or existing:
        book_data = hardcover_client.resolve_book_from_input(manual_input or existing.hardcover_book_id)
    else:
        book_data = service.find_match(book, preview=True)
    if not book_data:
        return jsonify(found=False, message="Could not find book. Please enter Hardcover URL or ID."), 404

    book_id = book_data["book_id"]
    editions = hardcover_client.get_book_editions(book_id)
    if editions is None:
        return jsonify(found=False, message="Could not load Hardcover editions. Try again."), 502
    same_book = existing and str(existing.hardcover_book_id) == str(book_id)
    mode = progress_mode(book, existing) if same_book else ("pages" if book.sync_mode == "ebook_only" else "seconds")
    return jsonify(
        found=True, book_id=book_id, title=book_data.get("title"),
        author=hardcover_client.get_book_author(book_id) or book_data.get("author") or "",
        slug=book_data.get("slug"), cached_image=book_data.get("cached_image"), editions=editions,
        linked_edition_id=service.select_edition_id(book, existing) if same_book else None,
        progress_mode=mode,
    )


@hardcover_bp.route("/link-hardcover/<abs_id>", methods=["POST", "DELETE"])
def link_hardcover(abs_id):
    """Link an explicit edition or legacy URL, or forget the local link without touching Hardcover."""
    database, container, error = _get_dependencies()
    if error:
        return error
    book = _local_book(database, abs_id)
    if not book:
        return jsonify(error="Book not found"), 404
    service = container.hardcover_service()
    if request.method == "DELETE":
        service.unlink(book.id)
        return jsonify(success=True)
    if not service.is_configured():
        return jsonify(error="Hardcover not configured"), 400

    client = container.hardcover_client()
    mode = None
    if request.is_json:
        data = request.get_json()
        if not isinstance(data, dict) or not data.get("book_id"):
            return jsonify(error="Missing book_id"), 400
        try:
            book_id = int(data["book_id"])
            if book_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify(error="Invalid book_id"), 400
        match = {key: data.get(key) for key in ("title", "slug", "cached_image")}
        match["book_id"] = book_id
        edition_id = data.get("edition_id")
        if edition_id:
            editions = client.get_book_editions(book_id)
            if editions is None:
                return jsonify(error="Could not verify the edition. Try again."), 502
            edition = next((ed for ed in editions if str(ed["id"]) == str(edition_id)), None)
            if not edition:
                return jsonify(error="This edition is no longer available. Choose another edition."), 400
            if (edition.get("audio_seconds") or 0) > 0:
                mode = "seconds"
            elif (edition.get("pages") or 0) > 0:
                mode = "pages"
            else:
                return jsonify(error="Choose an edition with pages or a duration, or no specific edition."), 400
            match.update(edition_id=edition["id"], pages=edition.get("pages"), audio_seconds=edition.get("audio_seconds"))
        elif "edition_id" in data:
            mode = "none"
    else:
        url = request.form.get("hardcover_url", "").strip()
        if not url:
            return redirect(url_for("dashboard.index"))
        match = client.resolve_book_from_input(url)
        if not match:
            flash("Could not find that book on Hardcover.", "error")
            return redirect(url_for("dashboard.index"))

    try:
        details = service.link(book, match, mode=mode)
    except ValueError as exc:
        if request.is_json:
            return json_error(str(exc), 409)
        flash(str(exc), "warning")
        return redirect(url_for("dashboard.index"))
    if request.is_json:
        return jsonify(success=True, title=match.get("title"), hardcover_pending=details.has_pending_sync,
                       hardcover_protected=bool(details.read_conflict))
    if details.read_conflict:
        flash("The Hardcover read has changed. Its progress was left alone.", "warning")
    elif details.has_pending_sync:
        flash("Linked locally. PageKeeper will retry the Hardcover sync.", "warning")
    else:
        flash(f"Linked Hardcover: {match.get('title')}", "success")
    return redirect(url_for("dashboard.index"))


@hardcover_bp.route("/api/hardcover/cover-search", methods=["GET"])
def api_cover_search():
    """Search Hardcover for books with cover images (cover picker)."""
    database_service, container, error_response = _get_dependencies()
    if error_response:
        return error_response
    container = cast(Any, container)

    query = request.args.get("query", "").strip()
    if not query:
        return jsonify({"results": []}), 400

    hardcover_client = container.hardcover_client()
    if not hardcover_client.is_configured():
        return jsonify({"results": [], "error": "Hardcover not configured"}), 200

    results = hardcover_client.search_books_with_covers(query)
    return jsonify({"results": results})


@hardcover_bp.route("/api/book/<abs_id>/cover", methods=["POST"])
def set_book_cover(abs_id):
    """Set or update a book's cover image from Hardcover or a custom URL."""
    database_service, container, error_response = _get_dependencies()
    if error_response:
        return error_response
    database_service = cast(Any, database_service)

    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    book = _local_book(database_service, abs_id)
    if not book:
        return jsonify({"error": "Book not found"}), 404

    source = data.get("source")
    cover_url = None

    if source == "hardcover":
        cached_image = data.get("cached_image", "")
        if not cached_image:
            return jsonify({"error": "No image URL provided"}), 400
        cover_url = cached_image
        book.custom_cover_url = cover_url
        database_service.save_book(book)

    elif source == "custom":
        url = (data.get("url") or "").strip()
        if not url:
            return jsonify({"error": "No URL provided"}), 400
        validation_error = _validate_custom_cover_url(url)
        if validation_error:
            return jsonify({"error": validation_error}), 400
        book.custom_cover_url = url
        database_service.save_book(book)
        cover_url = url

    else:
        return jsonify({"error": "Invalid source"}), 400

    return jsonify({"success": True, "cover_url": cover_url})


@hardcover_bp.route("/api/book/<abs_id>/cover", methods=["DELETE"])
def delete_book_cover(abs_id):
    """Clear custom and Hardcover cover URLs for a book."""
    database_service, container, error_response = _get_dependencies()
    if error_response:
        return error_response
    database_service = cast(Any, database_service)

    book = _local_book(database_service, abs_id)
    if not book:
        return jsonify({"error": "Book not found"}), 404

    if book.custom_cover_url:
        book.custom_cover_url = None
        database_service.save_book(book)

    return jsonify({"success": True})
