"""Shared helper functions for PageKeeper blueprints.

All functions access shared state via flask.current_app.config rather than
module-level globals, which allows them to work from any blueprint.
"""

import html
import logging
import os
import re
import signal
import time
from pathlib import Path

from flask import abort, current_app, request

from src.services import ebook_lookup
from src.utils.service_url_helper import get_hardcover_book_url, get_service_web_url  # noqa: F401

logger = logging.getLogger(__name__)


# --------------- Accessors for shared state ---------------


def get_container():
    return current_app.config["container"]


def get_manager():
    return current_app.config["sync_manager"]


def get_database_service():
    return current_app.config["database_service"]


def get_ebook_dir():
    return current_app.config["EBOOK_DIR"]


def get_covers_dir():
    return current_app.config["COVERS_DIR"]


def get_abs_service():
    return current_app.config["abs_service"]


def get_book_or_404(ref):
    """Resolve a book by canonical book_id or legacy abs_id and abort if missing."""
    book = get_database_service().get_book_by_ref(ref)
    if not book:
        abort(404)
    return book


def dashboard_origin_allowed():
    if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
        return False
    trusted_proxy = os.environ.get("PAGEKEEPER_TRUST_DASHBOARD_PROXY", "").lower() == "true"
    expected_origin = request.host_url.rstrip("/")
    if trusted_proxy and request.headers.get("X-Forwarded-Proto") == "https":
        expected_origin = f"https://{request.host}"
    origin = request.headers.get("Origin")
    return not origin or origin == expected_origin


# --------------- Grimmory helpers ---------------


def get_grimmory_client():
    """Return the Grimmory client group (facade over all instances)."""
    return get_container().grimmory_client_group()


def find_in_grimmory(filename, source_id=None, *, container=None):
    return ebook_lookup.find_in_grimmory(filename, source_id, container=container or get_container())


def _resolve_grimmory_instance(instance_id):
    """Return the single GrimmoryClient for the given instance_id."""
    container = get_container()
    if instance_id == "2":
        return container.grimmory_client_2()
    if instance_id == "default":
        return container.grimmory_client()
    return None


def get_enabled_grimmory_server_ids():
    """Return set of server_ids for enabled Grimmory instances."""
    group = get_grimmory_client()
    active = getattr(group, "_active", None)
    if not isinstance(active, (list, tuple)):
        return set()
    return {c.instance_id for c in active}


def grimmory_cover_proxy_prefix(server_id):
    """Return the cover-proxy URL path prefix for a Grimmory instance."""
    if server_id == "2":
        return "/api/cover-proxy/grimmory2"
    return "/api/cover-proxy/grimmory"


def any_grimmory_configured():
    """Return True if any Grimmory server is configured."""
    return get_grimmory_client().is_configured()


def _grimmory_label(instance_id):
    """Return the user-facing label for a Grimmory instance."""
    if instance_id == "2":
        return os.environ.get("GRIMMORY_2_LABEL", "Grimmory 2")
    return os.environ.get("GRIMMORY_LABEL", "Grimmory")


# --------------- Helper functions ---------------


def get_audiobooks_conditionally():
    """Get audiobooks from configured libraries (ABS_LIBRARY_IDS) or all libraries if not set."""
    return get_abs_service().get_audiobooks()


def get_audiobook_author(ab):
    """Extract author from audiobook metadata."""
    media = ab.get("media", {})
    metadata = media.get("metadata", {})
    return metadata.get("authorName") or (metadata.get("authors") or [{}])[0].get("name", "")


def audiobook_matches_search(ab, search_term):
    """Check if audiobook matches search term (searches title AND author)."""
    manager = get_manager()

    def normalize(s):
        return re.sub(r"[^\w\s]", "", s.lower())

    title = normalize(manager.get_audiobook_title(ab))
    author = normalize(get_audiobook_author(ab))
    search_norm = normalize(search_term)

    # 1. Standard Search
    if search_norm in title or search_norm in author:
        return True

    # 2. Reverse Search (enforce minimum length to prevent short matches)
    MIN_LEN = 4
    if len(title) >= MIN_LEN and title in search_norm:
        return True
    if len(author) >= MIN_LEN and author in search_norm:
        return True

    return False


def find_ebook_file(filename, ebook_dir=None):
    return ebook_lookup.find_ebook_file(filename, ebook_dir if ebook_dir is not None else get_ebook_dir())


def get_kosync_id_for_ebook(
    ebook_filename, grimmory_id=None, original_filename=None, bl_client=None, grimmory_file_id=None,
    *, container=None, ebook_dir=None, epub_cache=None,
):
    container = container or get_container()
    return ebook_lookup.get_kosync_id_for_ebook(
        ebook_filename, grimmory_id, original_filename, bl_client, grimmory_file_id,
        container=container,
        ebook_dir=ebook_dir if ebook_dir is not None else get_ebook_dir(),
        epub_cache=epub_cache if epub_cache is not None else container.epub_cache_dir(),
    )


class EbookResult:
    """Wrapper to provide consistent interface for ebooks from Grimmory, CWA, ABS, or filesystem."""

    def __init__(
        self,
        name,
        title=None,
        subtitle=None,
        authors=None,
        grimmory_id=None,
        path=None,
        source=None,
        source_id=None,
        cover_url=None,
    ):
        self.name = name
        self.title = title or Path(name).stem
        self.subtitle = subtitle or ""
        self.authors = authors or ""
        self.grimmory_id = grimmory_id
        self.path = path
        self.source = source
        self.source_id = source_id or grimmory_id
        self.cover_url = cover_url
        self.has_metadata = grimmory_id is not None or (title is not None and title != name)

    @property
    def display_name(self):
        """Format: 'Title: Subtitle - Author' for sources with metadata, title for filesystem."""
        if self.has_metadata and self.title:
            full_title = self.title
            if self.subtitle:
                full_title = f"{self.title}: {self.subtitle}"
            if self.authors:
                return f"{full_title} - {self.authors}"
            return full_title
        return self.title

    @property
    def stem(self):
        return Path(self.name).stem

    def __str__(self):
        return self.name


def get_searchable_ebooks(search_term):
    """Get ebooks from Grimmory API, filesystem, ABS, and CWA.
    Returns list of EbookResult objects for consistent interface."""
    container = get_container()
    EBOOK_DIR = get_ebook_dir()

    results = []
    found_filenames = set()
    found_grimmory = set()
    found_stems = set()

    # 1. Grimmory (all configured servers)
    bl_group = get_grimmory_client()
    if bl_group.is_configured():
        try:
            books = bl_group.search_books(search_term)
            if books:
                for b in books:
                    fname = b.get("fileName", "")
                    if fname.lower().endswith(".epub"):
                        instance_id = str(b.get("_instance_id") or "default")
                        book_id = b.get("id")
                        file_id = b.get("bookFileId")
                        if book_id is None or file_id is None:
                            continue
                        qualified_id = f"{instance_id}:{book_id}:{file_id}"
                        dedupe_key = qualified_id
                        if dedupe_key in found_grimmory:
                            continue
                        found_grimmory.add(dedupe_key)
                        found_filenames.add(fname.lower())
                        found_stems.add(Path(fname).stem.lower())
                        bl_id = book_id
                        label = _grimmory_label(instance_id)
                        cover_prefix = "grimmory2" if instance_id == "2" else "grimmory"
                        cover = f"/api/cover-proxy/{cover_prefix}/{bl_id}" if bl_id else None
                        results.append(
                            EbookResult(
                                name=fname,
                                title=b.get("title"),
                                subtitle=b.get("subtitle"),
                                authors=b.get("authors"),
                                grimmory_id=qualified_id,
                                source=label,
                                source_id=qualified_id,
                                cover_url=cover,
                            )
                        )
        except Exception as e:
            logger.warning(f"Grimmory search failed: {e}")

    # 2. ABS ebook libraries
    if search_term:
        try:
            abs_service = get_abs_service()
            abs_ebooks = abs_service.search_ebooks(search_term)
            if abs_ebooks:
                for ab in abs_ebooks:
                    ebook_files = abs_service.get_ebook_files(ab["id"])
                    if ebook_files:
                        ef = ebook_files[0]
                        fname = f"{ab['id']}_abs.{ef['ext']}"
                        if fname.lower() not in found_filenames:
                            results.append(
                                EbookResult(
                                    name=fname,
                                    title=ab.get("title"),
                                    authors=ab.get("author"),
                                    source="ABS",
                                    source_id=ab.get("id"),
                                    cover_url=f"/api/cover-proxy/{ab['id']}",
                                )
                            )
                            found_filenames.add(fname.lower())
                            if ab.get("title"):
                                found_stems.add(ab["title"].lower().strip())
        except Exception as e:
            logger.warning(f"ABS ebook search failed: {e}")

    # 3. CWA (Calibre-Web Automated)
    if search_term:
        try:
            library_service = container.library_service()
            if library_service and library_service.cwa_client and library_service.cwa_client.is_configured():
                cwa_results = library_service.cwa_client.search_ebooks(search_term)
                if cwa_results:
                    for cr in cwa_results:
                        fname = f"cwa_{cr.get('id', 'unknown')}.{cr.get('ext', 'epub')}"
                        if fname.lower() not in found_filenames:
                            results.append(
                                EbookResult(
                                    name=fname,
                                    title=cr.get("title"),
                                    authors=cr.get("author"),
                                    source="CWA",
                                    source_id=cr.get("id"),
                                )
                            )
                            found_filenames.add(fname.lower())
                            if cr.get("title"):
                                found_stems.add(cr["title"].lower().strip())
        except Exception as e:
            logger.warning(f"CWA search failed: {e}")

    # 4. Search filesystem (Local) - LOW PRIORITY
    if EBOOK_DIR.exists():
        try:
            all_epubs = list(EBOOK_DIR.glob("**/*.epub"))
            for eb in all_epubs:
                fname_lower = eb.name.lower()
                stem_lower = eb.stem.lower()

                if fname_lower in found_filenames or stem_lower in found_stems:
                    continue

                if not search_term or search_term.lower() in fname_lower:
                    results.append(EbookResult(name=eb.name, path=eb, source="Local File"))
                    found_filenames.add(fname_lower)
                    found_stems.add(stem_lower)

        except Exception as e:
            logger.warning(f"Filesystem search failed: {e}")

    if not results and not EBOOK_DIR.exists() and not any_grimmory_configured():
        logger.warning(
            "No ebooks available: Neither Grimmory integration nor /books volume is configured. "
            "Enable Grimmory (GRIMMORY_SERVER, GRIMMORY_USER, GRIMMORY_PASSWORD) "
            "or mount the ebooks directory to /books"
        )

    return results


def cleanup_mapping_resources(book):
    """Delete external artifacts and membership data for a mapped book."""
    if not book:
        return

    from src.services.mapping_cleanup_service import cleanup_mapping_resources as cleanup_resources

    cleanup_resources(
        book,
        container=get_container(),
        manager=get_manager(),
        database_service=get_database_service(),
        abs_service=get_abs_service(),
        grimmory_client=get_grimmory_client(),
        collection_name=os.environ.get("ABS_COLLECTION_NAME", "Synced with KOReader"),
    )


def restart_server():
    """Triggers a graceful restart by sending SIGTERM to the current process.
    The start.sh supervisor loop will catch the exit and restart the application.
    """
    logger.info("Stopping application (Supervisor will restart it)...")
    time.sleep(1.0)
    logger.info("Sending SIGTERM to trigger restart...")
    os.kill(os.getpid(), signal.SIGTERM)


def _has_bookfusion_evidence(match_dict):
    """Check if a match dict has BookFusion-related evidence."""
    if match_dict.get("source_family") == "bookfusion":
        return True
    return any(ev.startswith("bookfusion") for ev in (match_dict.get("evidence") or []))


def serialize_suggestion(s):
    """Shared serializer for PendingSuggestion → JSON-ready dict."""
    matches = []
    for m in s.matches:
        # Skip provenance-only entries (e.g. abs_audiobook markers from reverse suggestions)
        if m.get("source") == "abs_audiobook" and not m.get("action_kind"):
            continue
        matches.append(
            {
                **m,
                "evidence": m.get("evidence") or [],
                "has_bookfusion": _has_bookfusion_evidence(m),
            }
        )

    has_bookfusion_evidence = any(m.get("has_bookfusion") for m in matches)
    return {
        "id": s.id,
        "source_id": s.source_id,
        "source": s.source or "unknown",
        "title": s.title,
        "author": s.author,
        "cover_url": s.cover_url,
        "matches": matches,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "has_bookfusion_evidence": has_bookfusion_evidence,
        "top_match": matches[0] if matches else None,
        "status": "hidden" if s.status == "dismissed" else s.status,
        "hidden": s.status in ("hidden", "dismissed"),
    }


def find_grimmory_metadata(book, grimmory_by_filename):
    """Find best Grimmory metadata entry for a book by filename."""
    for fn in (book.ebook_filename, book.original_ebook_filename):
        if fn:
            candidates = grimmory_by_filename.get(fn.lower(), [])
            match = next((b for b in candidates if b.title), candidates[0] if candidates else None)
            if match:
                return match
    return None


def attempt_hardcover_automatch(container, book):
    """Best-effort Hardcover automatch after book creation."""
    try:
        hc_service = container.hardcover_service()
        if hc_service.is_configured():
            hc_service.automatch_hardcover(book, hardcover_sync_client=container.hardcover_sync_client())
    except Exception as e:
        logger.warning(f"Hardcover automatch failed (book saved): {e}")


def safe_folder_name(name: str) -> str:
    """Sanitize folder name for file system safe usage."""
    invalid = '<>:"/\\|?*'
    name = html.escape(str(name).strip())[:150]
    for c in invalid:
        name = name.replace(c, "_")
    return name.strip() or "Unknown"
