"""Books blueprint — delete, clear_progress, sync_now, mark_complete, pause, dnf, resume, update_hash."""

import logging
import threading

from flask import Blueprint, flash, jsonify, redirect, request, url_for

from src.api.bookfusion_reader import BookFusionReader
from src.blueprints.helpers import (
    cleanup_mapping_resources,
    dashboard_origin_allowed,
    find_in_grimmory,
    get_book_or_404,
    get_container,
    get_database_service,
    get_kosync_id_for_ebook,
    get_manager,
)
from src.services.reading_service import ReadingService
from src.utils.logging_utils import sanitize_log_data
from src.utils.managed_epub import MISSING_EPUB, is_calibre_book, managed_path

logger = logging.getLogger(__name__)


def _get_reading_service():
    return ReadingService(get_database_service())


books_bp = Blueprint("books", __name__)


@books_bp.route("/delete/<book_ref>", methods=["POST"])
def delete_mapping(book_ref):
    book = get_book_or_404(book_ref)
    jobs = get_manager().background_job_service
    jobs.stop_job(book.id)
    cleanup_mapping_resources(book)
    jobs.stop_job(book.id, deleting=True)
    next_url = request.args.get("next") or request.form.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect(url_for("dashboard.index"))


@books_bp.route("/clear-progress/<book_ref>", methods=["POST"])
def clear_progress(book_ref):
    """Clear progress for a mapping by setting all systems to 0%"""
    manager = get_manager()
    book = get_book_or_404(book_ref)

    title = sanitize_log_data(book.title or str(book.id))

    def _run():
        try:
            logger.info(f"Clearing progress for {title}")
            result = manager.clear_progress(book.id)
            if result.get("deferred"):
                logger.info("Progress clear queued for %s", title)
            else:
                logger.info("Progress clear completed for %s", title)
        except Exception as e:
            logger.error(f"Failed to clear progress for book {book.id}: {e}")

    threading.Thread(target=_run, daemon=True).start()
    flash("Progress reset requested. It will run after any ongoing sync.", "info")
    return redirect(url_for("dashboard.index"))


@books_bp.route("/api/retry-transcription/<book_ref>", methods=["POST"])
def retry_transcription(book_ref):
    book = get_book_or_404(book_ref)
    if not get_manager().background_job_service.retry_job(book.id):
        return jsonify({"success": False, "error": "The book is not ready to retry. Try again when the current work stops."}), 409
    return jsonify({"success": True})


@books_bp.route("/api/cancel-transcription/<book_ref>", methods=["POST"])
def cancel_transcription(book_ref):
    if not dashboard_origin_allowed():
        return jsonify({"success": False, "error": "Cross-site request denied."}), 403
    book = get_book_or_404(book_ref)
    if not get_manager().background_job_service.stop_job(book.id):
        return jsonify({"success": False, "error": "This book no longer has a transcription to cancel."}), 409
    return jsonify({"success": True})


@books_bp.route("/api/realign/<book_ref>", methods=["POST"])
def realign_book(book_ref):
    """Delete existing alignment and requeue book for re-processing."""
    book = get_book_or_404(book_ref)

    if book.sync_mode == "ebook_only":
        return jsonify({"success": False, "error": "Ebook-only books do not use alignment"}), 400

    container = get_container()
    alignment_service = container.alignment_service()

    logger.info(f"Re-aligning '{sanitize_log_data(book.title or str(book.id))}'")
    jobs = get_manager().background_job_service
    # Hold the job lock so neither a late result nor a retry can land between the stop and the requeue.
    with jobs._job_lock:
        jobs.stop_job(book.id)
        if request.args.get("fresh") == "1":
            jobs.transcriber.forget_transcript(f"book-{book.id}")
            jobs.transcriber.discard_audio_checkpoint(f"book-{book.id}")
        alignment_service.realign_book(book.id)
    return jsonify({"success": True})


@books_bp.route("/api/sync-now/<book_ref>", methods=["POST"])
def sync_now(book_ref):
    if not dashboard_origin_allowed():
        return jsonify(success=False, error="Cross-site request denied."), 403
    manager = get_manager()
    book = get_book_or_404(book_ref)

    if book.status == "completed":
        container = get_container()
        result = _get_reading_service().mark_complete_with_sync(book.id, container)
        return jsonify({**result, "reload": True})
    if (
        book.status in ("active", "not_started")
        and BookFusionReader.is_configured()
        and get_database_service().get_bookfusion_progress_link(book.id)
    ):
        # The reader is switching formats now. Wait for the handoff before reloading the positions.
        if not manager.sync_cycle(target_book_id=book.id):
            return jsonify(success=False, error="Could not start sync. Try again in a moment."), 503
        return jsonify(success=True, reload=True)
    threading.Thread(target=manager.sync_cycle, kwargs={"target_book_id": book.id}, daemon=True).start()
    return jsonify({"success": True})


@books_bp.route("/api/mark-complete/<book_ref>", methods=["POST"])
def mark_complete(book_ref):
    book = get_book_or_404(book_ref)
    perform_delete = request.json.get("delete", False) if request.json else False
    container = get_container()
    result = _get_reading_service().mark_complete_with_sync(book.id, container, perform_delete=perform_delete)
    if not result["success"]:
        return jsonify(result), 404
    return jsonify(result)


@books_bp.route("/api/pause/<book_ref>", methods=["POST"])
def pause_book(book_ref):
    book = get_book_or_404(book_ref)
    container = get_container()
    result = _get_reading_service().update_status(book.id, "paused", container, allowed_from=("active", "not_started"))
    if not result["success"]:
        status_code = 404 if result["error"] == "Book not found" else 400
        return jsonify(result), status_code
    return jsonify(result)


@books_bp.route("/api/dnf/<book_ref>", methods=["POST"])
def dnf_book(book_ref):
    book = get_book_or_404(book_ref)
    container = get_container()
    result = _get_reading_service().update_status(
        book.id, "dnf", container, allowed_from=("active", "paused", "not_started")
    )
    if not result["success"]:
        status_code = 404 if result["error"] == "Book not found" else 400
        return jsonify(result), status_code
    return jsonify(result)


@books_bp.route("/api/resume/<book_ref>", methods=["POST"])
def resume_book(book_ref):
    book = get_book_or_404(book_ref)
    container = get_container()
    result = _get_reading_service().update_status(
        book.id, "active", container, allowed_from=("paused", "dnf", "not_started")
    )
    if not result["success"]:
        status_code = 404 if result["error"] == "Book not found" else 400
        return jsonify(result), status_code
    return jsonify(result)


@books_bp.route("/update-hash/<book_ref>", methods=["POST"])
def update_hash(book_ref):
    manager = get_manager()
    book = get_book_or_404(book_ref)

    new_hash = request.form.get("new_hash", "").strip()

    old_hash = book.kosync_doc_id

    if not new_hash and is_calibre_book(book):
        container = get_container()
        try:
            path = managed_path(container.epub_cache_dir(), book.ebook_filename)
            new_hash = container.ebook_parser().get_kosync_id_from_bytes(book.calibre_filename, path.read_bytes())
        except OSError:
            flash(MISSING_EPUB, "error")
            return redirect(url_for("reading.reading_detail", book_ref=book.id))
        if not new_hash:
            flash("Could not recalculate the hash for this EPUB.", "error")
            return redirect(url_for("reading.reading_detail", book_ref=book.id))

    if new_hash:
        book.kosync_doc_id = new_hash
        get_database_service().save_book(book)
        logger.info(f"Updated KoSync hash for '{sanitize_log_data(book.title)}' to '{new_hash}'")
        updated = True
    else:
        target_filename = book.original_ebook_filename or book.ebook_filename

        grimmory_id = None
        bl_book, matched_bl_client = find_in_grimmory(target_filename)
        if bl_book:
            grimmory_id = bl_book.get("id")
        grimmory_file_id = bl_book.get("bookFileId") if bl_book and bl_book.get("isPrimary") is False else None

        recalc_hash = get_kosync_id_for_ebook(
            target_filename,
            grimmory_id,
            original_filename=book.ebook_filename,
            bl_client=matched_bl_client,
            grimmory_file_id=grimmory_file_id,
        )

        if recalc_hash:
            book.kosync_doc_id = recalc_hash
            get_database_service().save_book(book)
            logger.info(f"Auto-regenerated KoSync hash for '{sanitize_log_data(book.title)}': '{recalc_hash}'")
            updated = True
        else:
            flash("Could not recalculate hash (file not found?)", "error")
            return redirect(url_for("reading.reading_detail", book_ref=book.id))

    if updated:
        from src.services.kosync_service import ensure_kosync_document

        ensure_kosync_document(book, get_database_service())
        if book.kosync_doc_id != old_hash:
            logger.info(
                f"Hash changed for '{sanitize_log_data(book.title)}' -- triggering instant sync to reconcile progress"
            )
            threading.Thread(target=manager.sync_cycle, kwargs={"target_book_id": book.id}, daemon=True).start()

    flash(f"Updated KoSync Hash for {book.title}", "success")
    return redirect(url_for("reading.reading_detail", book_ref=book.id))
