import base64
import json
import logging
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from urllib.parse import quote, urlsplit
from uuid import uuid4

import requests

from src.api import storyteller_readium as readium
from src.sync_clients.sync_client_interface import LocatorResult
from src.utils.cover_resolver import storyteller_cover_url

logger = logging.getLogger(__name__)


def request_token(http, url, username, password):
    """Use the same sign-in form for Settings and the sync client."""
    return http.post(
        f"{url}/api/v2/token",
        data={"usernameOrEmail": username, "password": password},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
        allow_redirects=False,
    )


def access_token(response):
    data = response.json()
    token = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise ValueError("Storyteller did not return an access token")
    return token


def _book_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Invalid Storyteller book identifier")
    return value


class StorytellerAPIClient:
    def __init__(self):
        self._bulk_positions = None
        self._cache_timestamp = 0
        self._v3 = None
        self._credentials = None
        self._login_lock = Lock()
        self._token = None
        self._token_timestamp = 0
        self._token_max_age = 30
        self._connection_retry_after = 0.0
        self._failure_signature: str | None = None
        self._failure_logged_at = 0.0
        self._suppressed_failure_count = 0
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json"})

    @property
    def base_url(self) -> str:
        raw_url = os.environ.get("STORYTELLER_API_URL", "http://localhost:8001").rstrip("/")
        if raw_url and not raw_url.lower().startswith(("http://", "https://")):
            raw_url = f"http://{raw_url}"
        return raw_url

    @property
    def username(self) -> str | None:
        return os.environ.get("STORYTELLER_USER")

    @property
    def password(self) -> str | None:
        return os.environ.get("STORYTELLER_PASSWORD")

    def clear_cache(self):
        """Call at start of each sync cycle to refresh."""
        self._bulk_positions = None
        self._v3 = None

    @property
    def _failure_cooldown_seconds(self) -> int:
        try:
            return max(1, int(os.environ.get("STORYTELLER_RETRY_COOLDOWN_SECONDS", "60")))
        except ValueError:
            return 60

    def is_configured(self):
        enabled_val = os.environ.get("STORYTELLER_ENABLED", "").lower()
        return enabled_val != "false" and bool(self.base_url and self.username and self.password)

    def _connection_backoff_active(self) -> bool:
        return time.time() < self._connection_retry_after

    def _mark_connection_success(self) -> None:
        self._connection_retry_after = 0.0
        self._failure_signature = None
        self._failure_logged_at = 0.0
        self._suppressed_failure_count = 0

    def _mark_connection_failure(self, message: str) -> None:
        now = time.time()
        if message == self._failure_signature and now < (self._failure_logged_at + self._failure_cooldown_seconds):
            self._suppressed_failure_count += 1
        else:
            suffix = ""
            if message == self._failure_signature and self._suppressed_failure_count:
                suffix = f" (suppressed {self._suppressed_failure_count} similar errors)"
            logger.error(f"{message}{suffix}")
            self._failure_signature = message
            self._failure_logged_at = now
            self._suppressed_failure_count = 0
        self._connection_retry_after = now + self._failure_cooldown_seconds

    def _get_fresh_token(self) -> str | None:
        with self._login_lock:
            return self._token_for((self.base_url, self.username, self.password))

    def _token_for(self, credentials) -> str | None:
        if credentials != self._credentials:
            self._credentials = credentials
            self._token = None
            self.session.cookies.clear()
            self.clear_cache()
            self._mark_connection_success()
        if self._token and (time.time() - self._token_timestamp) < self._token_max_age:
            return self._token
        if not all(credentials):
            return None
        if self._connection_backoff_active():
            return None
        try:
            response = request_token(self.session, *credentials)
            if response.status_code == 200:
                self._token = access_token(response)
                self._token_timestamp = time.time()
                self._mark_connection_success()
                return self._token
            self._mark_connection_failure(f"Storyteller login failed: HTTP {response.status_code}")
        except Exception as e:
            self._mark_connection_failure(f"Storyteller login error: {e}")
        return None

    def _make_request(
        self, method: str, endpoint: str, json_data: dict = None, *, headers=None, data=None, timeout=10, stream=False
    ) -> requests.Response | None:
        credentials = (self.base_url, self.username, self.password)
        for attempt in range(2):
            with self._login_lock:
                token = self._token_for(credentials)
            if not token or self._connection_backoff_active():
                return None
            try:
                response = self.session.request(
                    method,
                    f"{credentials[0]}{endpoint}",
                    headers={"Authorization": f"Bearer {token}", **(headers or {})},
                    json=json_data,
                    data=data,
                    timeout=timeout,
                    allow_redirects=False,
                    stream=stream,
                )
            except requests.RequestException as exc:
                self._mark_connection_failure(f"Storyteller API request failed ('{method}' '{endpoint}'): {exc}")
                return None
            if response.status_code == 401 and not attempt:
                response.close()
                with self._login_lock:
                    if self._token == token:
                        self._token = None
                continue
            self._mark_connection_success()
            return response

    def check_connection(self) -> bool:
        return bool(self._get_fresh_token())

    def _required_get(self, endpoint):
        response = self._make_request("GET", endpoint)
        if response is None:
            raise ConnectionError("Storyteller request unavailable")
        if response.status_code != 200:
            raise RuntimeError(f"Storyteller request failed: HTTP {response.status_code}")
        return response

    def supports_v3(self):
        """Storyteller advertises native progression support on the authenticated server endpoint."""
        if self._v3 is None or self._credentials != (self.base_url, self.username, self.password):
            response = self._make_request("GET", "/api/v2/server/details")
            if response is None:
                raise ConnectionError("Storyteller server details unavailable")
            if response.status_code == 404:
                self._v3 = False
            elif response.status_code == 200:
                self._v3 = "progress-sync/v3" in response.json()["capabilities"]
            else:
                raise RuntimeError(f"Storyteller server details failed: HTTP {response.status_code}")
        return self._v3

    def get_position_details(
        self, book_uuid: str, book=None
    ) -> tuple[float | None, int | None, str | None, str | None]:
        """Use the newest format, preferring read-aloud text on equal timestamps."""
        if self.supports_v3():
            if book is None:
                book = self._required_get(f"/api/v2/books/{_book_id(book_uuid)}").json()
            positions = []
            for fmt in readium.available_formats(book):
                response = self._make_request("GET", f"/api/v3/books/{_book_id(book_uuid)}/progress?format={fmt}")
                if response is None:
                    raise ConnectionError("Storyteller progress request unavailable")
                if response.status_code == 404 and response.json().get("message") == "No progression found":
                    continue
                if response.status_code != 200:
                    raise RuntimeError(f"Storyteller progress request failed: HTTP {response.status_code}")
                positions.append(readium.parse_progress(response.json()))
            if positions:
                return max(positions, key=lambda position: position[1])
            if not book.get("position"):
                return None, None, None, None

        # Some pre-upgrade percentage-only positions cannot be converted to a native reference.
        if book is not None and "position" in book:
            data = book["position"]
        else:
            response = self._make_request("GET", f"/api/v2/books/{_book_id(book_uuid)}/positions")
            if response is None:
                raise ConnectionError("Storyteller positions request unavailable")
            if response.status_code == 404:
                return None, None, None, None
            if response.status_code != 200:
                raise RuntimeError(f"Storyteller positions request failed: HTTP {response.status_code}")
            data = response.json()
        if not data:
            return None, None, None, None
        locator = data["locator"]
        locations = locator["locations"]
        fragments = locations.get("fragments") or []
        return (
            float(locations["totalProgression"]),
            int(data["timestamp"]),
            locator.get("href"),
            fragments[0] if fragments else None,
        )

    def get_audio_tracks(self, book_uuid):
        if not self.supports_v3():
            return []
        book = self._required_get(f"/api/v2/books/{_book_id(book_uuid)}").json()
        if "audiobook" not in readium.available_formats(book):
            return []
        return (book["audiobook"].get("manifest") or {}).get("readingOrder", [])

    def get_audio_percentage(self, book_uuid, timestamp, duration):
        """Use precise track time only if it describes the same update and audio edition."""
        tracks = self.get_audio_tracks(book_uuid)
        if not tracks:
            return None
        document = self._required_get(f"/api/v3/books/{_book_id(book_uuid)}/progress?format=audiobook").json()
        pct, modified, _, _ = readium.parse_progress(document)
        if timestamp != modified:
            return None
        # The generated audio reference for a finished ebook points to its last sentence.
        if pct in (0, 1):
            return pct
        return readium.audio_fraction(tracks, document["references"], duration)

    def get_all_positions_bulk(self) -> dict:
        """Share a single discovery pass between suggestion sources, keyed by edition."""
        if not self.is_configured():
            return {}
        if (
            self._bulk_positions is not None
            and time.monotonic() - self._cache_timestamp < 30
            and self._credentials == (self.base_url, self.username, self.password)
        ):
            return self._bulk_positions
        positions = {}
        for book in self._required_get("/api/v2/books").json():
            # A native write can change the reading status even when Storyteller
            # cannot mirror its reference into the legacy position field.
            if "position" in book and book["position"] is None:
                if not self.supports_v3() or (book.get("status") or {}).get("name") in (None, "To read"):
                    continue
            uuid = book["uuid"]
            try:
                pct, ts, href, frag = self.get_position_details(uuid, book)
            except (RuntimeError, ValueError, KeyError, TypeError) as exc:
                logger.warning("Skipping unreadable Storyteller position for %s: %s", uuid, exc)
                continue
            if pct is not None:
                formats = set(readium.available_formats(book))
                positions[uuid] = {
                    "media_format": "audiobook" if formats and "ebook" not in formats else "ebook",
                    "pct": pct,
                    "ts": ts,
                    "href": href,
                    "frag": frag,
                    "uuid": uuid,
                    "title": book["title"],
                    "author": ", ".join(a["name"] for a in book.get("authors", [])),
                    "cover_url": storyteller_cover_url(uuid)
                    if any((book.get(fmt) or {}).get("cover") for fmt in readium.FORMATS)
                    else "",
                }
        self._bulk_positions = positions
        self._cache_timestamp = time.monotonic()
        return positions

    def _read_chapter(self, book_uuid, href):
        path = readium.resource_path(href)
        return self._required_get(f"/api/v2/books/{_book_id(book_uuid)}/read/{path}").content

    def get_readaloud_transcript(self, book, progress_callback):
        """Read only the text and media overlays, leaving the embedded audio on the server."""
        uuid = book["uuid"]
        asset = book["readaloud"]
        manifest = (
            asset.get("manifest") or self._required_get(f"/api/v2/books/{_book_id(uuid)}/read/manifest.json").json()
        )
        chapters = [
            entry["href"]
            for entry in manifest["readingOrder"]
            if any(alt.get("type") == "application/guided-navigation+json" for alt in entry.get("alternate", []))
        ]
        if not chapters:
            raise ValueError("Read-aloud book has no guided navigation")

        def clips():
            for index, href in enumerate(chapters):
                progress_callback(index / len(chapters))
                ref = quote(readium.resource_path(href), safe="")
                navigation = self._required_get(
                    f"/api/v2/books/{_book_id(uuid)}/read/~readium/guided-navigation.json?ref={ref}"
                )
                yield from readium.chapter_clips(navigation.json(), self._read_chapter(uuid, href))

        tracks = ((book.get("audiobook") or {}).get("manifest") or {}).get("readingOrder", [])
        transcript = readium.transcript_from_clips(clips(), tracks)
        progress_callback(1.0)
        return transcript

    def get_position_text(self, book_uuid, href, fragment):
        text = readium.chapter_text(self._read_chapter(book_uuid, href))
        return readium.text_at_offset(text, int(fragment.removeprefix("char=")))

    def _progress_reference(self, book, percentage, locator):
        fmt = next(readium.available_formats(book), None)
        if not fmt:
            raise ValueError("No readable Storyteller format")
        if fmt == "audiobook":
            tracks = book["audiobook"]["manifest"]["readingOrder"]
            return "audiobook", readium.audio_reference(tracks, percentage)
        uuid = book["uuid"]
        positions = self._required_get(f"/api/v2/books/{_book_id(uuid)}/read/~readium/positions.json").json()[
            "positions"
        ]
        href, fraction = readium.chapter_location(positions, percentage, locator)
        text = readium.chapter_text(self._read_chapter(uuid, href))
        offset = readium.character_offset(text, fraction)
        return fmt, f"{readium.resource_path(href)}#char={offset}"

    def update_position(
        self, book_uuid: str, percentage: float, rich_locator: LocatorResult = None, *, audio_tracks=None
    ) -> bool:
        if not 0 <= percentage <= 1:
            return False
        try:
            if not self.supports_v3():
                return self._update_legacy_position(book_uuid, percentage, rich_locator)
            if audio_tracks:
                fmt, reference = "audiobook", readium.audio_reference(audio_tracks, percentage)
            else:
                book = self._required_get(f"/api/v2/books/{_book_id(book_uuid)}").json()
                fmt, reference = self._progress_reference(book, percentage, rich_locator)
            document = {
                "modified": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "device": {"id": "https://github.com/serabi/pagekeeper", "name": "PageKeeper"},
                "progression": percentage,
                "references": [reference],
            }
            endpoint = f"/api/v3/books/{_book_id(book_uuid)}/progress?format={fmt}"
            response = self._make_request("POST", endpoint, document)
            if response is not None and response.status_code == 201:
                self._bulk_positions = None
                return True
            if response is not None and response.status_code == 200:
                # Same timestamp is a no-op, even if the two positions differ.
                saved = self._required_get(endpoint).json()
                return saved["progression"] == percentage and reference in saved["references"]
            logger.warning(
                "Storyteller progress rejected: %s", response.status_code if response is not None else "offline"
            )
            return False
        except (ConnectionError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Could not update Storyteller progress: %s", exc)
            return False

    def _update_legacy_position(self, book_uuid, percentage, rich_locator):
        new_ts = int(time.time() * 1000)

        # Base Payload with UUID (critical)
        payload = {
            "uuid": book_uuid,
            "timestamp": new_ts,
            "locator": {
                "href": "",
                "type": "application/xhtml+xml",
                "locations": {"totalProgression": float(percentage)},
            },
        }

        if rich_locator:
            # 1. Href
            if rich_locator.href:
                payload["locator"]["href"] = rich_locator.href

            # 2. CSS Selector
            if rich_locator.css_selector:
                payload["locator"]["locations"]["cssSelector"] = rich_locator.css_selector

            # 3. Fragments (List)
            if rich_locator.fragment:
                payload["locator"]["locations"]["fragments"] = [rich_locator.fragment]
            elif rich_locator.fragments:  # Check if list already populated (future proof)
                payload["locator"]["locations"]["fragments"] = rich_locator.fragments

            # 4. Chapter Progress (Critical for Storyteller)
            if rich_locator.chapter_progress is not None:
                payload["locator"]["locations"]["progression"] = rich_locator.chapter_progress
            else:
                # Fallback: if we don't have chapter progress, maybe default to 0 or omit?
                # Storyteller logs show it as distinct.
                # If we omit, it might calculate it?
                # For now, let's leave it out if None to avoid sending null.
                pass

            # 5. Position (Global Integer)
            if rich_locator.match_index is not None:
                payload["locator"]["locations"]["position"] = rich_locator.match_index

            # 6. CFI
            if rich_locator.cfi:
                payload["locator"]["locations"]["cfi"] = rich_locator.cfi

        else:
            # Fallback for simple percentage update (legacy)
            try:
                r = self._make_request("GET", f"/api/v2/books/{_book_id(book_uuid)}/positions")
                if r and r.status_code == 200:
                    old = r.json().get("locator", {})
                    if old.get("href"):
                        payload["locator"]["href"] = old["href"]
                    if old.get("type"):
                        payload["locator"]["type"] = old["type"]
            except Exception as e:
                logger.debug(f"Failed to fetch existing locator for fallback: {e}")

        response = self._make_request("POST", f"/api/v2/books/{_book_id(book_uuid)}/positions", payload)

        if response is not None and response.status_code == 204:
            self._bulk_positions = None
            return True
        return False

    def _download(self, endpoint, max_bytes):
        response = self._make_request("GET", endpoint, stream=True, timeout=60)
        if response is None:
            raise ConnectionError("Storyteller file unavailable")
        with response:
            if response.status_code != 200:
                raise RuntimeError(f"Storyteller download failed: HTTP {response.status_code}")
            content = bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content) > max_bytes:
                    raise ValueError("Storyteller file exceeds the download limit")
            return bytes(content)

    def download_ebook(self, book_uuid, max_bytes):
        """Fetch the original EPUB only, never the much larger narrated edition."""
        return self._download(f"/api/v2/books/{_book_id(book_uuid)}/files?format=ebook", max_bytes)

    def download_cover(self, book_uuid):
        if self.supports_v3():
            book = self.get_book_details(book_uuid)
            if not book:
                return None
            for fmt in readium.available_formats(book):
                digest = (book[fmt].get("cover") or {}).get("sha256")
                if digest and re.fullmatch(r"[a-f0-9]{64}", digest):
                    return self._download(f"/api/v2/images/{digest}?s=320", 4 * 1024 * 1024)
            return None
        return self._download(f"/api/v2/books/{_book_id(book_uuid)}/cover?w=320", 4 * 1024 * 1024)

    def upload_book(self, files: list[Path]) -> str:
        """Send one batch through Storyteller's tus endpoint, using its book UUID for tracking."""
        book_uuid = str(uuid4())
        endpoint = "/api/v2/books/upload"
        tus = {"Tus-Resumable": "1.0.0"}
        limit = self._required_get("/api/v2/settings/maxUploadChunkSize").json().get("maxUploadChunkSize")
        chunk_size = min(4 * 1024 * 1024, limit) if limit and limit > 0 else 4 * 1024 * 1024
        for path in files:
            size = path.stat().st_size
            metadata = {"bookUuid": book_uuid, "filename": path.name, "totalFiles": str(len(files))}
            encoded = ",".join(f"{k} {base64.b64encode(v.encode()).decode()}" for k, v in metadata.items())
            response = self._make_request(
                "POST",
                endpoint,
                headers={**tus, "Upload-Length": str(size), "Upload-Metadata": encoded},
            )
            if response is None or response.status_code != 201:
                raise RuntimeError("Storyteller could not start the upload. Check book creation permission.")
            # A reverse proxy may supply an internal origin. Only use the file ID on our configured server.
            file_id = urlsplit(response.headers["Location"]).path.split("/")[-1]
            if not re.fullmatch(r"[A-Za-z0-9_-]+(?:[.][A-Za-z0-9]+)?", file_id):
                raise ValueError("Invalid Storyteller upload location")
            offset = 0
            with path.open("rb") as stream:
                while chunk := stream.read(chunk_size):
                    response = self._make_request(
                        "PATCH",
                        f"{endpoint}/{file_id}",
                        data=chunk,
                        timeout=300,
                        headers={
                            **tus,
                            "Upload-Offset": str(offset),
                            "Content-Type": "application/offset+octet-stream",
                        },
                    )
                    offset += len(chunk)
                    if (
                        response is None
                        or response.status_code != 204
                        or response.headers.get("Upload-Offset") != str(offset)
                    ):
                        raise RuntimeError("Storyteller did not accept the complete upload.")
            if not offset or offset != size:
                raise ValueError("Storyteller upload file was empty or changed size.")
        return book_uuid

    def trigger_processing(self, book_uuid: str) -> bool:
        """Request alignment after both the EPUB and audio have arrived."""
        response = self._make_request("POST", f"/api/v2/books/{_book_id(book_uuid)}/process")
        if response and response.status_code == 204:
            logger.info(f"Storyteller: triggered processing for {book_uuid[:8]}...")
            return True
        status = response.status_code if response is not None else "no response"
        logger.warning(f"Storyteller: failed to trigger processing for {book_uuid[:8]}... (status: {status})")
        return False

    def find_imports(self, title):
        """Only exact matches may identify a watched-folder submission."""
        books = self._required_get("/api/v2/books").json()
        return [b for b in books if b["title"].strip().casefold() == title.strip().casefold()]

    def search_books(self, query: str) -> list:
        """Search for books in Storyteller."""
        if not self.is_configured():
            return []
        response = self._make_request("GET", "/api/v2/books", None)
        if response and response.status_code == 200:
            all_books = response.json()
            stopwords = {"the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "of", "is"}
            query_lower = query.lower()
            query_tokens = [w for w in re.split(r"\W+", query_lower) if w and w not in stopwords]

            if not query_tokens:
                query_tokens = [w for w in re.split(r"\W+", query_lower) if w]
            if not query_tokens:
                return []

            query_set = set(query_tokens)
            results = []
            for book in all_books:
                title = book.get("title", "")
                author_names = " ".join(a.get("name", "") for a in book.get("authors", []))
                searchable = f"{title} {author_names}".lower()

                if len(query_tokens) == 1:
                    matched = query_tokens[0] in searchable
                    overlap = 1 if matched else 0
                else:
                    searchable_tokens = set(w for w in re.split(r"\W+", searchable) if w and w not in stopwords)
                    overlap = len(query_set & searchable_tokens)
                    min_size = min(len(query_set), len(searchable_tokens))
                    if min_size <= 1:
                        matched = overlap >= 1
                    else:
                        matched = overlap >= max(round(min_size * 0.67), 2)

                if matched:
                    overlap_ratio = overlap / max(len(query_set), 1)
                    results.append(
                        (
                            overlap_ratio,
                            {
                                "uuid": book.get("uuid") or book.get("id"),
                                "title": title,
                                "subtitle": book.get("subtitle"),
                                "alignment": readium.alignment_status(book),
                                "authors": [a.get("name") for a in book.get("authors", [])],
                                "cover_url": storyteller_cover_url(book.get("uuid") or book.get("id")),
                            },
                        )
                    )
            results.sort(key=lambda x: x[0], reverse=True)
            return [book for _, book in results]
        return []

    def get_book_details(self, book_uuid: str) -> dict | None:
        """Fetch full book details from Storyteller API."""
        try:
            response = self._make_request("GET", f"/api/v2/books/{_book_id(book_uuid)}")
            if response and response.status_code == 200:
                return response.json()
        except Exception as e:
            logger.error(f"Error fetching book details: {e}")
        return None

    def get_word_timeline_chapters(self, book_uuid: str, title_hint: str = None) -> list[dict] | None:
        """Load wordTimeline data from Storyteller's assets directory.

        Storyteller organizes assets by book title (with optional suffix for
        duplicates), not by UUID. This method fetches the book's title via
        the API, then looks for transcript files in:
            {STORYTELLER_ASSETS_DIR}/assets/{title}{suffix}/transcriptions/

        If the API is unavailable and title_hint is provided, falls back to
        globbing for directories matching the title prefix (handles Storyteller's
        deduplication suffix like "[Ru93Xoc2]").

        Accepts any 5-digit prefix chapter files (e.g. 00000-00001.json).
        Returns a list of chapter dicts with 'words' entries, or None if unavailable.
        """
        import glob as glob_module

        assets_dir = os.environ.get("STORYTELLER_ASSETS_DIR", "").strip()
        if not assets_dir:
            return None

        assets_root = (Path(assets_dir) / "assets").resolve()

        # Resolve book title via API to find the correct directory name
        book_details = self.get_book_details(book_uuid) if book_uuid else None
        if book_details:
            title = book_details.get("title", "")
            suffix = book_details.get("suffix", "")
            if not title:
                return None

            dir_name = book_details.get("assetDir") or f"{title}{suffix}"
            transcripts_dir = (assets_root / dir_name / "transcriptions").resolve()
            if assets_root not in transcripts_dir.parents:
                logger.warning("Storyteller: Refusing out-of-root transcript path")
                return None
            if transcripts_dir.is_dir():
                return self._scan_transcription_dir(transcripts_dir, assets_root)

        # Fallback: API failed or dir not found — try globbing by title hint
        if title_hint and Path(title_hint).name == title_hint:
            escaped = glob_module.escape(title_hint)
            candidates = [
                p
                for p in assets_root.glob(f"{escaped}*/transcriptions")
                if p.is_dir()
                and assets_root in p.resolve().parents
                and (p.parent.name == title_hint or p.parent.name.startswith(f"{title_hint} ["))
            ]
            if len(candidates) == 1:
                result = self._scan_transcription_dir(candidates[0].resolve(), assets_root)
                if result:
                    logger.info(f"Storyteller: filesystem fallback found transcriptions at {candidates[0].parent.name}")
                    return result

        if not book_details:
            logger.debug(f"Storyteller: Could not fetch details for UUID {book_uuid}")
        else:
            logger.debug(f"Storyteller: No transcriptions dir for '{book_details.get('title', '')}'")
        return None

    @staticmethod
    def _scan_transcription_dir(transcripts_dir: Path, assets_root: Path) -> list[dict] | None:
        """Scan a transcriptions directory for chapter timeline files.

        Returns a list of chapter dicts with 'words' entries, or None if empty.
        """
        chapters = []
        pattern = re.compile(r"^\d{5}-\d{5}\.json$")
        for filename in sorted(os.listdir(transcripts_dir)):
            if not pattern.match(filename):
                continue
            filepath = (transcripts_dir / filename).resolve()
            if (
                transcripts_dir.resolve() not in filepath.parents
                and filepath.parent.resolve() != transcripts_dir.resolve()
            ):
                logger.warning(f"Storyteller: Refusing out-of-root transcript file: {filename}")
                continue
            try:
                with filepath.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                timeline = data.get("wordTimeline") or data.get("timeline")
                if timeline and isinstance(timeline, list):
                    chapters.append(
                        {
                            "filename": filename,
                            "words": timeline,
                        }
                    )
            except (json.JSONDecodeError, OSError) as e:
                logger.warning(f"Storyteller: Failed to read transcript {filename}: {e}")

        return chapters if chapters else None
