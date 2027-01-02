"""Serve local covers and proxy configured library images."""

import io
import logging
import re

import requests
from flask import Blueprint, Response, send_from_directory
from itsdangerous import BadSignature
from PIL import Image

from src.api.calibre import CalibreError
from src.blueprints.helpers import get_container, get_covers_dir, get_database_service
from src.blueprints.settings_bp import dashboard_admin_allowed
from src.services.calibre_library import CalibreLibrary
from src.utils.path_utils import is_safe_path_within
from src.utils.runtime_config import get_bool

logger = logging.getLogger(__name__)

covers_bp = Blueprint("covers", __name__)


@covers_bp.route("/covers/<path:filename>")
def serve_cover(filename):
    """Serve cover images with lazy extraction."""
    COVERS_DIR = get_covers_dir()

    if not is_safe_path_within(COVERS_DIR / filename, COVERS_DIR):
        return "Cover not found", 404

    storyteller = re.fullmatch(r"storyteller-([0-9a-fA-F-]{36})[.]jpg", filename)
    if storyteller:
        return _storyteller_cover(storyteller[1])

    doc_hash = filename.replace(".jpg", "")

    # 1. Check if file exists
    cover_path = COVERS_DIR / filename
    if cover_path.exists():
        resp = send_from_directory(COVERS_DIR, filename)
        resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
        return resp

    # 2. Try to extract
    database_service = get_database_service()
    container = get_container()
    book = database_service.get_book_by_kosync_id(doc_hash)

    if book and book.ebook_filename:
        try:
            parser = container.ebook_parser()
            full_book_path = parser.resolve_book_path(book.ebook_filename)

            if parser.extract_cover(full_book_path, cover_path):
                resp = send_from_directory(COVERS_DIR, filename)
                resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
                return resp
        except Exception as e:
            logger.debug(f"Lazy cover extraction failed: {e}")

    return "Cover not found", 404


def _storyteller_cover(book_uuid):
    if not dashboard_admin_allowed():
        return "", 403
    client = get_container().storyteller_client()
    if not client.is_configured():
        return "", 404
    try:
        data = client.download_cover(book_uuid)
        if not data:
            return "", 404
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
            if max(image.size) > 4096:
                return "", 404
            image.thumbnail((320, 320))
            output = io.BytesIO()
            image.convert("RGB").save(output, "JPEG", quality=85)
    except (OSError, RuntimeError, ValueError, Image.DecompressionBombError) as exc:
        logger.debug("Storyteller cover unavailable: %s", exc)
        return "", 404
    return Response(output.getvalue(), mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@covers_bp.get("/api/cover-proxy/calibre/<token>")
def proxy_calibre_cover(token):
    if not dashboard_admin_allowed():
        return "", 403
    if not get_bool("CALIBRE_ENABLED"):
        return "", 404
    try:
        data = CalibreLibrary().thumbnail(token)
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            if max(image.size) > 1024:
                raise ValueError("Oversized thumbnail")
            image.thumbnail((138, 204))
            output = io.BytesIO()
            image.convert("RGB").save(output, "JPEG", quality=85)
    except BadSignature:
        return "", 404
    except (CalibreError, OSError, ValueError, Image.DecompressionBombError):
        return "", 204, {"Cache-Control": "no-store"}
    return Response(output.getvalue(), mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@covers_bp.route("/api/cover-proxy/grimmory/<int:book_id>")
def proxy_grimmory_cover(book_id):
    """Proxy cover access to Grimmory (auth via query-parameter JWT)."""
    container = get_container()
    return _proxy_grimmory_cover_for(container.grimmory_client(), book_id, cache_prefix="bl")


@covers_bp.route("/api/cover-proxy/grimmory2/<int:book_id>")
def proxy_grimmory2_cover(book_id):
    """Proxy cover access to Grimmory 2nd instance."""
    container = get_container()
    return _proxy_grimmory_cover_for(container.grimmory_client_2(), book_id, cache_prefix="bl2")


def _proxy_grimmory_cover_for(bl_client, book_id, cache_prefix="bl"):
    """Shared cover proxy logic with local caching for offline resilience."""
    covers_dir = get_covers_dir()
    cache_file = covers_dir / f"{cache_prefix}-{book_id}.jpg"

    if bl_client.is_configured():
        try:
            token = bl_client._get_fresh_token()
            if token:
                url = f"{bl_client.base_url}/api/v1/media/book/{book_id}/cover"
                req = requests.get(url, params={"token": token}, timeout=10)
                if req.status_code == 200:
                    data = req.content
                    try:
                        cache_file.write_bytes(data)
                    except Exception:
                        logger.debug(f"Failed to cache Grimmory cover for book {book_id}")
                    resp = Response(data, content_type="image/jpeg")
                    resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
                    return resp
        except Exception as e:
            logger.error(f"Error proxying Grimmory cover for book {book_id}: {e}")

    # Fall back to local cache
    if cache_file.exists():
        resp = send_from_directory(covers_dir, cache_file.name)
        resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
        return resp

    return "Cover not found", 404
