"""
Hardcover.app GraphQL API Client

Handles book tracking, progress updates, and reading dates for Hardcover.app integration.

Key features:
- Auto-sets started_at when creating a new read
- Auto-sets finished_at when marking as finished (at 99% progress)
- Supports ISBN and title/author search for book matching


"""

import logging
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date

from src.api.http_client_base import JsonHttpClientBase
from src.utils.string_utils import calculate_similarity, clean_book_title

logger = logging.getLogger(__name__)


def normalize_hardcover_token(value: str | None) -> str | None:
    token = (value or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token or None


_delivery_token = ContextVar("hardcover_delivery_token", default=None)


def _current_token():
    token = _delivery_token.get()
    return normalize_hardcover_token(os.environ.get("HARDCOVER_TOKEN")) if token is None else token or None


@contextmanager
def hardcover_credentials():
    """Keep verification, mutations and retries on the account that began this delivery."""
    snapshot = _delivery_token.set(_current_token() or "")
    try:
        yield
    finally:
        _delivery_token.reset(snapshot)


class HardcoverClient(JsonHttpClientBase):
    def __init__(self):
        self.api_url = "https://api.hardcover.app/v1/graphql"
        self._account = None

        # Rate limiter: 1 req/sec gives comfortable headroom under 60 req/min limit
        self._last_request_time = 0.0
        self._rate_lock = threading.Lock()
        self._min_interval = 1.0

    def reload_from_env(self):
        """Re-read configuration from os.environ so settings changes take effect without restart."""
        self._account = None

    @property
    def token(self) -> str | None:
        return _current_token()

    @property
    def headers(self) -> dict:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "PageKeeper/1.0",
        }

    def is_configured(self):
        enabled_val = os.environ.get("HARDCOVER_ENABLED", "").lower()
        if enabled_val == "false":
            return False
        return bool(self.token)

    def check_connection(self):
        """Test connection to Hardcover API by trying to get user ID."""
        if not self.is_configured():
            raise Exception("Hardcover not configured - HARDCOVER_TOKEN not set")

        user_id = self.get_user_id()
        if not user_id:
            raise Exception("Failed to fetch user ID from Hardcover API")

        logger.info(f"Hardcover client connection verified, user id: {user_id}")
        return True

    def _rate_limit(self):
        """Enforce minimum interval between API requests."""
        wait = 0.0
        with self._rate_lock:
            now = time.monotonic()
            elapsed = now - self._last_request_time
            if elapsed < self._min_interval:
                wait = self._min_interval - elapsed
                self._last_request_time = now + wait
            else:
                self._last_request_time = now
        if wait > 0:
            time.sleep(wait)

    def query(self, query: str, variables: dict | None = None) -> dict | None:
        if not self.token:
            return None

        self._rate_limit()

        try:
            payload = {"query": query, "variables": variables or {}}

            def _mark_retry(_attempt, _response):
                with self._rate_lock:
                    self._last_request_time = time.monotonic()

            r = self.post_json_with_retries(
                self.api_url,
                json_body=payload,
                headers=self.headers,
                timeout=20,
                max_retries=3,
                retry_statuses={429},
                backoff_seconds=5,
                retry_label="Hardcover request",
                on_retry=_mark_retry,
            )

            if r.status_code == 429:
                logger.error("Hardcover rate limit persisted after 3 retries, giving up")
                return None

            if r.status_code == 200:
                data = r.json()
                if data.get("errors"):
                    logger.error("Hardcover returned GraphQL errors")
                    return None
                return data.get("data")
            else:
                logger.error("Hardcover returned HTTP %s", r.status_code)
        except Exception as e:
            logger.error(f"Hardcover query failed: {e}")

        return None

    def get_user_id(self) -> int | None:
        with hardcover_credentials():
            token = self.token
            account = self._account
            if account and account[0] == token:
                return account[1]
            result = self.query("{ me { id } }")
            if not result or not result.get("me"):
                return None
            user_id = result["me"][0]["id"]
            self._account = (token, user_id)
            return user_id

    def _extract_cover_url(self, cached_image) -> str | None:
        """Extract a cover image URL from the cached_image jsonb field.
        The field is a JSON object like {"url": "https://...", "color": "#hex"} or similar.
        """
        if not cached_image:
            return None
        if isinstance(cached_image, dict):
            return cached_image.get("url")
        if isinstance(cached_image, str):
            return cached_image
        return None

    def _extract_cover_color(self, cached_image) -> str | None:
        """Extract the dominant color from cached_image (hex string like '#1a2b3c')."""
        if isinstance(cached_image, dict):
            return cached_image.get("color")
        return None

    def _normalize_book(self, book: dict) -> dict:
        """Extract standard book metadata from a Hardcover book object.

        Returns dict with book_id, title, author, cached_image, slug,
        and optional enrichment fields (pages, rating, release_year).
        """
        authors = self._extract_authors_from_cached(book.get("cached_contributors"))

        raw_rating = book.get("rating")
        try:
            parsed_rating = round(float(raw_rating), 2) if raw_rating else None
        except (TypeError, ValueError):
            parsed_rating = None

        return {
            "book_id": book.get("id"),
            "title": book.get("title", ""),
            "author": authors[0] if authors else "",
            "cached_image": self._extract_cover_url(book.get("cached_image")),
            "cover_color": self._extract_cover_color(book.get("cached_image")),
            "slug": book.get("slug"),
            "pages": book.get("pages"),
            "rating": parsed_rating,
            "release_year": book.get("release_year"),
        }

    def _extract_authors_from_cached(self, cached_contributors) -> list[str]:
        """
        Parses the JSON list of contributors from Hardcover API.
        Handles both formats: {'author': {'name': '...'}} or {'name': '...'}
        """
        if not cached_contributors or not isinstance(cached_contributors, list):
            return []

        authors = []
        for item in cached_contributors:
            if not isinstance(item, dict):
                continue

            # Case 1: {'author': {'name': 'Author Name'}}
            if "author" in item and isinstance(item["author"], dict):
                name = item["author"].get("name")
                if name:
                    authors.append(name)
            # Case 2: {'name': 'Author Name'}
            elif "name" in item:
                authors.append(item["name"])

        return authors

    def search_by_isbn(self, isbn: str) -> dict | None:
        return self._search_by_identifier("isbn_13" if len(str(isbn)) == 13 else "isbn_10", str(isbn))

    def search_by_asin(self, asin: str) -> dict | None:
        return self._search_by_identifier("asin", str(asin))

    def _search_by_identifier(self, field, identifier):
        query = """
        query ($value: String!) {
            editions(where: { FIELD: { _eq: $value } }) {
                id pages audio_seconds
                book { id title slug cached_image }
            }
        }
        """.replace("FIELD", field)
        result = self.query(query, {"value": identifier})
        if not result or not result.get("editions"):
            return None
        edition = result["editions"][0]
        book = edition["book"]
        return {
            "book_id": book["id"], "slug": book.get("slug"), "title": book["title"],
            "edition_id": edition["id"], "pages": edition.get("pages"), "audio_seconds": edition.get("audio_seconds"),
            "cached_image": self._extract_cover_url(book.get("cached_image")),
        }

    def search_by_title_author(self, title: str, author: str | None = None) -> dict | None:
        """Search by title and author, returning the best fuzzy match."""
        # Clean the input title for better matching comparison
        clean_input_title = clean_book_title(title)
        clean_input_author = author.lower().strip() if author else ""

        # Construct search query
        search_query = f"{clean_input_title} {author or ''}".strip()

        query = """
        query ($query: String!) {
            search(
                query: $query,
                per_page: 10,
                page: 1,
                query_type: "Book"
            ) {
                ids
            }
        }
        """

        result = self.query(query, {"query": search_query})
        if not result or not result.get("search") or not result["search"].get("ids"):
            return None

        book_ids = result["search"]["ids"]
        if not book_ids:
            return None

        # Fetch details for up to 10 books to compare
        book_query = """
        query ($ids: [Int!]) {
            books(where: { id: { _in: $ids }}) {
                id
                title
                slug
                cached_image
                cached_contributors
            }
        }
        """

        book_result = self.query(book_query, {"ids": book_ids})
        if not book_result or not book_result.get("books"):
            return None

        candidates = book_result["books"]
        best_match = None
        best_score = 0.0

        for book in candidates:
            # Score match
            candidate_title = clean_book_title(book["title"])
            title_score = calculate_similarity(clean_input_title, candidate_title)

            # Author Score
            author_score = 0.0
            if clean_input_author:
                # Get all authors for this book from cached_contributors
                authors = [
                    a.lower().strip() for a in self._extract_authors_from_cached(book.get("cached_contributors"))
                ]
                if authors:
                    # Find best similarity among all authors
                    author_score = max(calculate_similarity(clean_input_author, a) for a in authors)
                else:
                    # If book has no authors and we provided one, penalize?
                    # For now, let's keep it 0.0
                    author_score = 0.0
            else:
                # If no author provided, author matching shouldn't hurt or help disproportionally
                author_score = 1.0

            # Combined Score logic:
            # Title is primary, but author acts as a strong multiplier/filter.
            # If author matches well (>0.8), we trust the match more.
            # If author is way off (<0.4), it's likely a different book with same title.

            if clean_input_author:
                # Weights: 60% Title, 40% Author
                score = (title_score * 0.6) + (author_score * 0.4)

                # Boost if author is an excellent match
                if author_score > 0.9:
                    score += 0.1
            else:
                score = title_score

            logger.debug(
                f"Matches for '{title}' by '{author}': '{book['title']}' (Score: {score:.2f}, Title: {title_score:.2f}, Author: {author_score:.2f})"
            )

            if score > best_score:
                best_score = score
                best_match = book

        # Threshold check
        if best_match and best_score > 0.5:
            logger.info(f"Selected best match: '{best_match['title']}' (Score: {best_score:.2f})")

            edition = self.get_default_edition(best_match["id"])

            return {
                "book_id": best_match["id"],
                "slug": best_match.get("slug"),
                "edition_id": edition.get("id") if edition else None,
                "pages": edition.get("pages") if edition else None,
                "title": best_match["title"],
                "authors": self._extract_authors_from_cached(best_match.get("cached_contributors")),
                "audio_seconds": edition.get("audio_seconds") if edition else None,
                "cached_image": self._extract_cover_url(best_match.get("cached_image")),
            }

        return None

    def get_default_edition(self, book_id: int) -> dict | None:
        """Get default edition for a book. Tries ebook, physical, then audiobook."""
        editions = self.get_all_editions(book_id) or {}
        return editions.get("ebook") or editions.get("physical") or editions.get("audio")

    def get_book_author(self, book_id: int) -> str | None:
        """Fetch the primary author name for a book."""
        query = """
        query ($bookId: Int!) {
            books_by_pk(id: $bookId) {
                cached_contributors
            }
        }
        """
        result = self.query(query, {"bookId": book_id})
        if result and result.get("books_by_pk"):
            cached_contributors = result["books_by_pk"].get("cached_contributors", [])
            authors = self._extract_authors_from_cached(cached_contributors)
            if authors:
                return authors[0]
        return None

    READING_FORMAT_LABELS = {1: "Physical", 2: "Audiobook", 3: "Physical + Audio", 4: "eBook"}

    def get_book_editions(self, book_id: int) -> list | None:
        """Fetch all editions for a book with format, pages, duration, and year."""
        query = """
        query ($bookId: Int!) {
            editions(where: { book_id: { _eq: $bookId } }) {
                id
                pages
                audio_seconds
                reading_format_id
                edition_format
                physical_format
                release_date
            }
        }
        """
        result = self.query(query, {"bookId": book_id})
        if not result or not isinstance(result.get("editions"), list):
            return None
        if result["editions"]:
            editions = []
            for ed in result["editions"]:
                format_label = self.READING_FORMAT_LABELS.get(ed.get("reading_format_id"))
                if not format_label:
                    format_label = ed.get("edition_format") or ed.get("physical_format")
                if not format_label:
                    if ed.get("audio_seconds") and ed.get("audio_seconds") > 0:
                        format_label = "Audiobook"
                    elif ed.get("pages") and ed.get("pages") > 0:
                        format_label = "Book"
                    else:
                        format_label = "Unknown"
                elif format_label not in self.READING_FORMAT_LABELS.values():
                    format_lower = format_label.lower()
                    if format_lower == "ebook":
                        format_label = "eBook"
                    else:
                        format_label = format_label.capitalize()
                # Extract year from release_date (format: "YYYY-MM-DD")
                release_date = ed.get("release_date")
                year = int(release_date[:4]) if release_date and len(release_date) >= 4 else None

                editions.append(
                    {
                        "id": ed.get("id"),
                        "format": format_label,
                        "pages": ed.get("pages"),
                        "audio_seconds": ed.get("audio_seconds"),
                        "year": year,
                    }
                )
            return editions
        return []

    def resolve_book_from_input(self, input_str: str) -> dict | None:
        """
        Resolve a Hardcover book from a URL, numeric ID, or slug.
        Returns dict: { 'book_id', 'edition_id', 'pages', 'title' } or None.
        """
        if not input_str:
            return None

        from urllib.parse import urlparse

        s = input_str.strip()
        # If it's a URL, try to extract the last segment of the path
        try:
            parsed = urlparse(s)
            if parsed.scheme and parsed.netloc and parsed.path:
                path = parsed.path.rstrip("/")
                if "/" in path:
                    s = path.split("/")[-1]
                else:
                    s = path
        except Exception:
            pass

        # If it looks numeric, treat as book ID
        book = None
        if s.isdigit():
            try:
                book_id = int(s)
                query = """
                query ($id: Int!) {
                    books_by_pk(id: $id) {
                        id
                        title
                        slug
                        cached_image
                        default_ebook_edition {
                            id
                            pages
                        }
                        default_physical_edition {
                            id
                            pages
                        }
                        default_audio_edition {
                            id
                            audio_seconds
                        }
                    }
                }
                """
                result = self.query(query, {"id": book_id})
                if result and result.get("books_by_pk"):
                    book = result["books_by_pk"]
                else:
                    return None
            except Exception as e:
                logger.error(f"resolve_book_from_input error (id): {e}")
                return None
        else:
            # Treat as slug
            slug = s
            query = """
            query ($slug: String!) {
                books(where: { slug: { _eq: $slug }}, limit: 1) {
                    id
                    title
                    slug
                    cached_image
                    default_ebook_edition {
                        id
                        pages
                    }
                    default_physical_edition {
                        id
                        pages
                    }
                    default_audio_edition {
                        id
                        audio_seconds
                    }
                }
            }
            """
            result = self.query(query, {"slug": slug})
            if result and result.get("books") and len(result["books"]) > 0:
                book = result["books"][0]
            else:
                return None

        edition = None
        audio_seconds = None
        if book.get("default_ebook_edition"):
            edition = book["default_ebook_edition"]
        elif book.get("default_physical_edition"):
            edition = book["default_physical_edition"]
        elif book.get("default_audio_edition"):
            edition = book["default_audio_edition"]
            audio_seconds = edition.get("audio_seconds")

        return {
            "book_id": book.get("id"),
            "slug": book.get("slug"),
            "edition_id": edition.get("id") if edition else None,
            "pages": edition.get("pages") if edition else None,
            "audio_seconds": audio_seconds,
            "title": book.get("title"),
            "cached_image": self._extract_cover_url(book.get("cached_image")),
        }

    def find_user_book(self, book_id: int) -> dict | None:
        """Find existing user_book with read info."""
        query = """
        query ($bookId: Int!, $userId: Int!) {
            user_books(where: { book_id: { _eq: $bookId }, user_id: { _eq: $userId }}, distinct_on: book_id) {
                id
                status_id
                edition_id
                user_book_reads(order_by: {id: desc}, limit: 1) {
                    id
                    started_at
                    finished_at
                    progress_pages
                    progress_seconds
                }
            }
        }
        """

        user_id = self.get_user_id()
        if not user_id:
            raise RuntimeError("Could not identify the Hardcover account")
        result = self.query(query, {"bookId": int(book_id), "userId": user_id})
        books = result.get("user_books") if result else None
        if not isinstance(books, list):
            raise RuntimeError("Could not check the Hardcover library")
        if not books:
            return None
        book = books[0]
        if not book or not book.get("id") or not isinstance(book.get("user_book_reads"), list):
            raise RuntimeError("Incomplete Hardcover library response")
        for read in book["user_book_reads"]:
            if not read or not read.get("id") or "started_at" not in read or "finished_at" not in read:
                raise RuntimeError("Incomplete Hardcover reading session")
        return book

    def update_status(self, book_id: int, status_id: int, edition_id: int | None = None) -> dict | None:
        """
        Create/update user_book status.

        Status IDs:
        - 1: Want to Read
        - 2: Currently Reading
        - 3: Read (Finished)
        - 4: Paused
        - 5: Did Not Finish
        """
        query = """
        mutation ($object: UserBookCreateInput!) {
            insert_user_book(object: $object) {
                error
                user_book {
                    id
                    status_id
                    edition_id
                }
            }
        }
        """

        update_args = {
            "book_id": int(book_id),
            "status_id": status_id,
        }

        if edition_id:
            update_args["edition_id"] = int(edition_id)

        result = self.query(query, {"object": update_args})
        if result and result.get("insert_user_book"):
            error = result["insert_user_book"].get("error")
            if error:
                logger.error(f"Hardcover update_status error: {error}")
                return None
            book = result["insert_user_book"].get("user_book")
            if book and book.get("id") and book.get("status_id") == status_id:
                return book
        return None

    def update_user_book(self, user_book_id: int, updates: dict) -> dict | None:
        """Update user_book metadata such as rating or status."""
        query = """
        mutation ($id: Int!, $object: UserBookUpdateInput!) {
            update_user_book(id: $id, object: $object) {
                error
                user_book {
                    id
                    rating
                    review
                    review_has_spoilers
                    status_id
                    read_count
                }
            }
        }
        """

        result = self.query(query, {"id": int(user_book_id), "object": updates})
        if result and result.get("update_user_book"):
            error = result["update_user_book"].get("error")
            if error:
                logger.error(f"Hardcover update_user_book error: {error}")
                return None
            book = result["update_user_book"].get("user_book")
            if book and book.get("id") == user_book_id:
                return book
        return None

    def _get_today_date(self) -> str:
        """Get today's date in YYYY-MM-DD format for Hardcover API."""
        return date.today().isoformat()

    def update_read_dates(self, user_book_read_id: int, started_at: str = None, finished_at: str = None) -> bool:
        """Update only the dates on an existing user_book_read. No progress fields touched."""
        query = """
        mutation UpdateReadDates($id: Int!, $startedAt: date, $finishedAt: date) {
            update_user_book_read(id: $id, object: {
                started_at: $startedAt,
                finished_at: $finishedAt
            }) {
                error
                user_book_read { id started_at finished_at }
            }
        }
        """
        variables = {"id": user_book_read_id, "startedAt": started_at, "finishedAt": finished_at}
        result = self.query(query, variables)
        if result and result.get("update_user_book_read"):
            if result["update_user_book_read"].get("error"):
                logger.error(f"Hardcover update_read_dates error: {result['update_user_book_read']['error']}")
                return False
            read = result["update_user_book_read"].get("user_book_read")
            return bool(read and read.get("id") == user_book_read_id)
        return False

    def create_read_with_dates(
        self, user_book_id: int, started_at: str = None, finished_at: str = None, edition_id: int = None
    ) -> int | None:
        """Create a new user_book_read with dates only (no progress).
        Returns the new read ID, or None on failure."""
        query = """
        mutation InsertUserBookRead($id: Int!, $editionId: Int, $startedAt: date, $finishedAt: date) {
            insert_user_book_read(user_book_id: $id, user_book_read: {
                progress_pages: null,
                progress_seconds: null,
                edition_id: $editionId,
                started_at: $startedAt,
                finished_at: $finishedAt
            }) {
                error
                user_book_read { id }
            }
        }
        """
        variables = {
            "id": user_book_id,
            "editionId": int(edition_id) if edition_id else None,
            "startedAt": started_at,
            "finishedAt": finished_at,
        }
        result = self.query(query, variables)
        if result and result.get("insert_user_book_read"):
            if result["insert_user_book_read"].get("error"):
                logger.error(f"HC create_read_with_dates error: {result['insert_user_book_read']['error']}")
                return None
            read = result["insert_user_book_read"].get("user_book_read")
            return read["id"] if read else None
        return None

    def get_latest_read(self, user_book_id: int) -> dict | None:
        """Return the newest read, {} when the book has none, or None when the lookup fails."""
        read_query = """
        query ($userBookId: Int!) {
            user_book_reads(where: { user_book_id: { _eq: $userBookId }}, order_by: {id: desc}, limit: 1) {
                id
                started_at
                finished_at
                edition_id
                progress_pages
                progress_seconds
            }
        }
        """
        result = self.query(read_query, {"userBookId": user_book_id})
        if not result or not isinstance(result.get("user_book_reads"), list):
            return None
        if not result["user_book_reads"]:
            return {}
        read = result["user_book_reads"][0]
        if not read or not read.get("id") or "started_at" not in read or "finished_at" not in read:
            return None
        return read

    def update_progress(
        self,
        user_book_id: int,
        page: int,
        edition_id: int = None,
        is_finished: bool = False,
        current_percentage: float = 0.0,
        audio_seconds: int = None,
        started_at: str = None,
        finished_at: str = None,
        expected_read_id: int = None,
        before_complete=None,
        replace_start: bool = False,
    ) -> dict | None:
        """
        Update reading progress. Returns {"success": bool, "read_id": int} or None.

        Uses current_percentage > 0.02 (2%) to decide when to set 'started_at'.
        For audiobook editions, pass audio_seconds to use progress_seconds instead of progress_pages.

        Optional started_at/finished_at (YYYY-MM-DD strings) override the default
        of using today's date when filling missing dates on the Hardcover read.
        """
        existing = self.get_latest_read(user_book_id)
        if existing is None:
            return None
        if expected_read_id == 0 and existing and not existing.get("finished_at"):
            # An unconfirmed insert cannot own a different, open read.
            return {"success": False, "protected": True, "read_id": existing["id"]}
        if expected_read_id and existing.get("id") != expected_read_id:
            return {"success": False, "protected": True, "read_id": existing.get("id")}
        if existing.get("finished_at"):
            # A completion can land even when the HTTP response is lost. Only
            # acknowledge an exact match, and never mutate a finished session.
            same_progress = (existing.get("progress_seconds") == audio_seconds if audio_seconds
                             else existing.get("progress_pages") == page)
            if (is_finished and edition_id and existing.get("edition_id") == int(edition_id)
                    and existing["finished_at"] == finished_at and existing["started_at"] == started_at
                    and same_progress):
                return {"success": True, "read_id": existing["id"]}
            return {"success": False, "protected": True, "read_id": existing["id"]}
        if not existing and current_percentage <= 0:
            return {"success": False, "protected": True, "read_id": None}

        today = self._get_today_date()
        finished = (finished_at or today) if is_finished else None
        # A confirmed date correction may replace the start of this exact, still-open read.
        replace_start = replace_start and is_finished and bool(expected_read_id)
        started = started_at if replace_start else existing.get("started_at")
        if started and finished and started > finished:
            return {"success": False, "protected": True, "date_conflict": True, "read_id": existing["id"]}
        if not started and not replace_start and current_percentage > 0.02:
            candidate = started_at or today
            if not finished or candidate <= finished:
                started = candidate
        variables = {
            "id": existing.get("id", user_book_id),
            "editionId": int(edition_id) if edition_id else None,
            "pages": None if audio_seconds else page,
            "seconds": int(audio_seconds * (1 if is_finished else current_percentage)) if audio_seconds else None,
            "startedAt": started,
            "finishedAt": finished,
        }
        if is_finished and before_complete:
            before_complete(existing.get("id"), variables["startedAt"], variables["finishedAt"])
        if existing:
            action = "update_user_book_read"
            query = """
            mutation UpdateBookProgress($id: Int!, $pages: Int, $seconds: Int, $editionId: Int,
                                        $startedAt: date, $finishedAt: date) {
                update_user_book_read(id: $id, object: {
                    progress_pages: $pages, progress_seconds: $seconds, edition_id: $editionId,
                    started_at: $startedAt, finished_at: $finishedAt
                }) { error user_book_read { id } }
            }
            """
        else:
            action = "insert_user_book_read"
            query = """
            mutation InsertUserBookRead($id: Int!, $pages: Int, $seconds: Int, $editionId: Int,
                                        $startedAt: date, $finishedAt: date) {
                insert_user_book_read(user_book_id: $id, user_book_read: {
                    progress_pages: $pages, progress_seconds: $seconds, edition_id: $editionId,
                    started_at: $startedAt, finished_at: $finishedAt
                }) { error user_book_read { id } }
            }
            """
        result = self.query(query, variables)
        mutation = result.get(action) if result else None
        if not mutation or mutation.get("error"):
            return None
        read_id = (mutation.get("user_book_read") or {}).get("id")
        if not read_id or (existing and read_id != existing["id"]):
            return None
        return {"success": True, "read_id": read_id}

    def get_book_metadata(self, book_id: int) -> dict | None:
        """Fetch enrichment metadata for a book.

        Returns description, genres, tags, release_year, subtitle, pages, rating, ratings_count.
        """
        query = """
        query ($bookId: Int!) {
            books_by_pk(id: $bookId) {
                description
                cached_tags
                release_year
                subtitle
                pages
                rating
                ratings_count
            }
        }
        """
        result = self.query(query, {"bookId": book_id})
        if not result or not result.get("books_by_pk"):
            return None
        book = result["books_by_pk"]

        def _normalize_tag_name(value):
            if isinstance(value, str):
                return value.strip()
            return ""

        ignored_category_labels = {
            "genre",
            "genres",
            "mood",
            "moods",
            "content warning",
            "content warnings",
            "tag",
            "tags",
        }

        def _normalize_category_label(value):
            normalized = _normalize_tag_name(value).lower()
            singular_map = {
                "genres": "genre",
                "moods": "mood",
                "content warnings": "content warning",
                "tags": "tag",
            }
            return singular_map.get(normalized, normalized)

        def _normalize_category(raw_tag):
            if not isinstance(raw_tag, dict):
                return ""

            category = raw_tag.get("tag_category")
            if isinstance(category, dict):
                return _normalize_category_label(
                    category.get("slug") or category.get("category") or category.get("name") or ""
                )

            if isinstance(category, str):
                return _normalize_category_label(category)

            return _normalize_category_label(
                raw_tag.get("category")
                or raw_tag.get("tag_category_slug")
                or raw_tag.get("tag_category_name")
                or raw_tag.get("type")
                or ""
            )

        genres = []
        tags = []
        source_tags = book.get("cached_tags") or []

        def _append_tag(name, category=""):
            clean_name = _normalize_tag_name(name)
            if not clean_name:
                return
            if clean_name.lower() in ignored_category_labels:
                return
            if _normalize_category_label(category) == "genre":
                genres.append(clean_name)
            else:
                tags.append(clean_name)

        if isinstance(source_tags, dict):
            for raw_category, values in source_tags.items():
                category = _normalize_category_label(raw_category)
                if isinstance(values, list):
                    for value in values:
                        if isinstance(value, dict):
                            _append_tag(
                                value.get("tag") or value.get("name") or value.get("label") or value.get("value"),
                                category,
                            )
                        else:
                            _append_tag(value, category)
                elif isinstance(values, dict):
                    _append_tag(
                        values.get("tag") or values.get("name") or values.get("label") or values.get("value"),
                        category,
                    )
                else:
                    _append_tag(values, category)
        else:
            for t in source_tags:
                if isinstance(t, dict):
                    name = _normalize_tag_name(t.get("tag") or t.get("name") or t.get("label") or t.get("value"))
                    category = _normalize_category(t)
                    if not name:
                        continue
                    if name.strip().lower() in ignored_category_labels:
                        continue
                    if _normalize_category_label(category) == "genre":
                        genres.append(name)
                    else:
                        tags.append(name)
                elif isinstance(t, str):
                    name = t.strip()
                    if name and name.lower() not in ignored_category_labels:
                        tags.append(name)

        genres = list(dict.fromkeys(t for t in genres if t))
        tags = list(dict.fromkeys(t for t in tags if t))

        # Parse rating to float — HC returns it as numeric/string
        raw_rating = book.get("rating")
        try:
            parsed_rating = round(float(raw_rating), 2) if raw_rating else None
        except (TypeError, ValueError):
            parsed_rating = None

        return {
            "description": book.get("description"),
            "genres": genres,
            "tags": tags,
            "release_year": book.get("release_year"),
            "subtitle": book.get("subtitle"),
            "pages": book.get("pages"),
            "rating": parsed_rating,
            "ratings_count": book.get("ratings_count"),
        }

    def search_books_with_covers(self, query_str: str, limit: int = 5) -> list[dict]:
        """Search for books and return results with cover images (for cover picker)."""
        search_query = """
        query ($query: String!, $per_page: Int!) {
            search(
                query: $query,
                per_page: $per_page,
                page: 1,
                query_type: "Book"
            ) {
                ids
            }
        }
        """

        result = self.query(search_query, {"query": query_str, "per_page": max(limit, 10)})
        if not result or not result.get("search") or not result["search"].get("ids"):
            return []

        book_ids = [int(bid) for bid in result["search"]["ids"][:limit]]
        if not book_ids:
            return []

        book_query = """
        query ($ids: [Int!]) {
            books(where: { id: { _in: $ids }}) {
                id
                title
                slug
                cached_image
                cached_contributors
                pages
                rating
                release_year
            }
        }
        """

        book_result = self.query(book_query, {"ids": book_ids})
        if not book_result or not book_result.get("books"):
            return []

        # Create lookup for quick access
        books_by_id = {book["id"]: book for book in book_result["books"]}

        return [self._normalize_book(books_by_id[bid]) for bid in book_ids if bid in books_by_id]

    def get_all_editions(self, book_id: int) -> dict | None:
        """Fetch all default editions for a book, keyed by format type.

        Returns dict like {'ebook': {...}, 'audio': {...}, 'physical': {...}}.
        """
        query = """
        query ($bookId: Int!) {
            books_by_pk(id: $bookId) {
                default_ebook_edition {
                    id
                    pages
                }
                default_physical_edition {
                    id
                    pages
                }
                default_audio_edition {
                    id
                    audio_seconds
                }
            }
        }
        """
        result = self.query(query, {"bookId": book_id})
        book = result.get("books_by_pk") if result else None
        formats = ("ebook", "physical", "audio")
        if not book or any(f"default_{fmt}_edition" not in book for fmt in formats):
            return None
        return {fmt: book[f"default_{fmt}_edition"] for fmt in formats if book[f"default_{fmt}_edition"]}

    # ── TBR / Want-to-Read methods ──

    def get_want_to_read_books(self) -> list[dict]:
        """Fetch all user_books with status_id=1 (Want to Read), with book metadata."""
        query = """
        query {
            me {
                user_books(where: {status_id: {_eq: 1}}) {
                    id
                    book_id
                    book {
                        id
                        title
                        slug
                        cached_image
                        cached_contributors
                        pages
                        rating
                        release_year
                    }
                }
            }
        }
        """
        result = self.query(query)
        me = result.get("me") if result else None
        if isinstance(me, list):
            me = me[0] if me else None
        if not isinstance(me, dict) or not isinstance(me.get("user_books"), list):
            raise RuntimeError("Hardcover Want to Read shelf was unavailable")

        results = []
        for ub in me["user_books"]:
            book = ub.get("book") or {}
            normalized = self._normalize_book(book)
            # Fallback to user_book's book_id if book object lacks it
            if not normalized["book_id"]:
                normalized["book_id"] = ub.get("book_id")
            results.append(normalized)
        return results

    def get_user_lists(self) -> list[dict]:
        """Fetch all custom lists for the current user."""
        user_id = self.get_user_id()
        if not user_id:
            return []

        query = """
        query ($userId: Int!) {
            lists(
                where: {user_id: {_eq: $userId}},
                order_by: {updated_at: desc}
            ) {
                id
                name
                description
                books_count
                privacy_setting_id
                updated_at
            }
        }
        """
        result = self.query(query, {"userId": user_id})
        if not result or not result.get("lists"):
            return []

        return [
            {
                "id": lst["id"],
                "name": lst.get("name", ""),
                "description": lst.get("description", ""),
                "books_count": lst.get("books_count", 0),
                "privacy_setting_id": lst.get("privacy_setting_id", 3),
                "public": lst.get("privacy_setting_id") == 1,
                "updated_at": lst.get("updated_at"),
            }
            for lst in result["lists"]
        ]

    def get_list_books(self, list_id: int) -> dict | None:
        """Fetch all books in a specific Hardcover list with metadata."""
        query = """
        query ($listId: Int!) {
            lists(where: {id: {_eq: $listId}}) {
                name
                description
                list_books {
                    position
                    date_added
                    book {
                        id
                        title
                        slug
                        cached_image
                        cached_contributors
                        pages
                        rating
                        release_year
                    }
                }
            }
        }
        """
        result = self.query(query, {"listId": list_id})
        lists = result.get("lists") if result else None
        if not lists:
            return None

        lst = lists[0]
        books = []
        for lb in lst.get("list_books", []):
            book = lb.get("book") or {}
            normalized = self._normalize_book(book)
            normalized["position"] = lb.get("position")
            normalized["date_added"] = lb.get("date_added")
            books.append(normalized)

        return {
            "name": lst.get("name", ""),
            "description": lst.get("description", ""),
            "books": books,
        }
