"""Shared ebook resolution and KoSync hashing for intake callers."""

import glob as glob_module
import logging

from src.utils.path_utils import is_safe_path_within, sanitize_filename

logger = logging.getLogger(__name__)


def find_in_grimmory(filename, source_id=None, *, container):
    """Resolve qualified identities before considering filename-only matches."""
    group = container.grimmory_client_group()
    if not group.is_configured():
        return None, None

    if source_id and ":" in str(source_id):
        instance_id, identity = str(source_id).split(":", 1)
        if instance_id == "default":
            client = container.grimmory_client()
        elif instance_id == "2":
            client = container.grimmory_client_2()
        else:
            return None, None
        if not client or not client.is_configured():
            return None, None
        if filename and identity.lower() == filename.lower():
            book = client.find_unambiguous_file(filename)
        elif ":" in identity:
            book = client.find_book_file_by_source_id(source_id)
        else:
            book = client.find_unambiguous_file(filename, book_id=identity)
        return ({**book, "_instance_id": instance_id}, client) if book else (None, None)

    if filename:
        if not source_id:
            book = group.find_book_by_filename(filename)
        elif str(source_id).lower() == filename.lower():
            book = group.find_unambiguous_file(filename)
        else:
            book = None
        if book:
            client = container.grimmory_client_2() if book.get("_instance_id") == "2" else container.grimmory_client()
            return book, client
    return None, None


def find_ebook_file(filename, ebook_dir):
    if sanitize_filename(filename) != filename:
        logger.warning("Rejected unsafe ebook filename")
        return None
    base = ebook_dir
    escaped_filename = glob_module.escape(filename)
    for match in base.rglob(escaped_filename):
        if match.is_file() and is_safe_path_within(match, base):
            return match
    return None


def get_kosync_id_for_ebook(
    ebook_filename,
    grimmory_id=None,
    original_filename=None,
    bl_client=None,
    grimmory_file_id=None,
    *,
    container,
    ebook_dir,
    epub_cache,
):
    """Get KOSync document ID for an ebook.
    Tries Grimmory API first (if configured and grimmory_id provided),
    falls back to filesystem if needed.
    """
    if sanitize_filename(ebook_filename) != ebook_filename:
        logger.warning("Rejected unsafe ebook filename while computing KoSync ID")
        return None
    if original_filename and sanitize_filename(original_filename) != original_filename:
        original_filename = None

    # Try Grimmory API first — use the specific client that reported the ID
    if grimmory_id and bl_client and bl_client.is_configured():
        try:
            if grimmory_file_id is not None:
                content = bl_client.download_book(grimmory_id, file_id=grimmory_file_id)
            else:
                content = bl_client.download_book(grimmory_id)
            if content:
                kosync_id = container.ebook_parser().get_kosync_id_from_bytes(ebook_filename, content)
                if kosync_id:
                    logger.debug(f"Computed KOSync ID from Grimmory download: '{kosync_id}'")
                    return kosync_id
        except Exception as e:
            logger.warning(f"Failed to get KOSync ID from Grimmory: {e}")

    if grimmory_file_id is not None:
        # A local file with this name can belong to a different edition.
        return None

    # Fall back to filesystem
    ebook_path = find_ebook_file(ebook_filename, ebook_dir)
    if not ebook_path and original_filename:
        logger.debug(f"Primary file '{ebook_filename}' not found, checking original '{original_filename}'")
        ebook_path = find_ebook_file(original_filename, ebook_dir)

    if ebook_path:
        return container.ebook_parser().get_kosync_id(ebook_path)

    # Check Epub Cache explicitly
    cached_path = epub_cache / ebook_filename
    if is_safe_path_within(cached_path, epub_cache) and cached_path.is_file():
        return container.ebook_parser().get_kosync_id(cached_path)

    # On-Demand Fetching: ABS
    if "_abs." in ebook_filename:
        try:
            abs_id = ebook_filename.split("_abs.")[0]
            abs_client = container.abs_client()
            if abs_client and abs_client.is_configured():
                logger.info(f"Attempting on-demand ABS download for '{abs_id}'")
                ebook_files = abs_client.get_ebook_files(abs_id)
                if ebook_files:
                    target = ebook_files[0]
                    if not epub_cache.exists():
                        epub_cache.mkdir(parents=True, exist_ok=True)

                    if abs_client.download_file(target["stream_url"], cached_path):
                        logger.info(f"   Downloaded ABS ebook to '{cached_path}'")
                        return container.ebook_parser().get_kosync_id(cached_path)
                else:
                    logger.warning(f"   No ebook files found in ABS for item '{abs_id}'")
        except Exception as e:
            logger.error(f"   Failed ABS on-demand download: {e}")

    # On-Demand Fetching: CWA
    if "_cwa." in ebook_filename or ebook_filename.startswith("cwa_"):
        try:
            if ebook_filename.startswith("cwa_"):
                cwa_id = ebook_filename[4:].rsplit(".", 1)[0]
            else:
                cwa_id = ebook_filename.split("_cwa.")[0]
                if "_" in cwa_id and not ebook_filename.startswith("cwa_"):
                    pass

            if cwa_id:
                cwa_client = container.cwa_client()
                if cwa_client and cwa_client.is_configured():
                    logger.info(f"Attempting on-demand CWA download for ID '{cwa_id}'")

                    target = None
                    results = cwa_client.search_ebooks(cwa_id)

                    for res in results:
                        if str(res.get("id")) == cwa_id:
                            target = res
                            break

                    if not target and len(results) == 1:
                        target = results[0]

                    if target and target.get("download_url"):
                        logger.info(f"Using direct download link from search for '{target.get('title', 'Unknown')}'")
                    else:
                        logger.debug("Search did not return a usable result, trying direct ID lookup")
                        target = cwa_client.get_book_by_id(cwa_id)

                    if target and target.get("download_url"):
                        if not epub_cache.exists():
                            epub_cache.mkdir(parents=True, exist_ok=True)
                        if cwa_client.download_ebook(target["download_url"], cached_path):
                            logger.info(f"   Downloaded CWA ebook to '{cached_path}'")
                            return container.ebook_parser().get_kosync_id(cached_path)
                    else:
                        logger.warning(f"   Could not find CWA book for ID '{cwa_id}'")
        except Exception as e:
            logger.error(f"   Failed CWA on-demand download: {e}")

    # Neither source available
    if not container.grimmory_client_group().is_configured() and not ebook_dir.exists():
        logger.warning(
            f"Cannot compute KOSync ID for '{ebook_filename}': "
            "Neither Grimmory integration nor /books volume is configured. "
            "Enable Grimmory (GRIMMORY_SERVER, GRIMMORY_USER, GRIMMORY_PASSWORD) "
            "or mount the ebooks directory to /books"
        )
    elif not grimmory_id and not find_ebook_file(ebook_filename, ebook_dir):
        logger.warning(
            f"Cannot compute KOSync ID for '{ebook_filename}': File not found in Grimmory, filesystem, or remote sources"
        )

    return None
