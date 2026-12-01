"""Route tests for reading stats and rating sync behavior."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.db.models import Book, State  # noqa: E402


class MockABSService:
    def is_available(self):
        return True

    def get_audiobooks(self):
        return []

    def get_item_details(self, abs_id):
        """Return None so build_book_metadata falls back to stored book fields in route tests."""
        return None

    def get_cover_proxy_url(self, abs_id):
        return f"/covers/{abs_id}.jpg"


class MockContainer:
    def __init__(self):
        self.mock_database_service = Mock()
        self.mock_database_service.get_all_settings.return_value = {}
        self.mock_database_service.get_book_by_ref.return_value = None
        self.mock_hardcover_sync_client = Mock()
        self.mock_hardcover_sync_client.is_configured.return_value = False
        self.mock_hardcover_client = Mock()
        self.mock_hardcover_client.is_configured.return_value = False
        self.mock_abs_client = Mock()
        self.mock_abs_service = MockABSService()
        self.mock_grimmory_client = Mock()
        self.mock_grimmory_client.is_configured.return_value = False
        self.mock_storyteller_client = Mock()
        self.mock_storyteller_client.is_configured.return_value = False
        self.mock_bookfusion_client = Mock()
        self.mock_bookfusion_client.is_configured.return_value = False
        self.mock_hardcover_service = Mock()
        self.mock_hardcover_service.is_configured.return_value = False
        self.mock_reading_date_service = Mock()
        self.mock_reading_date_service.pull_reading_dates.return_value = {}
        self.mock_reading_date_service.push_dates_to_hardcover.return_value = (True, "Dates synced")

    def database_service(self):
        return self.mock_database_service

    def abs_client(self):
        return self.mock_abs_client

    def abs_service(self):
        return self.mock_abs_service

    def hardcover_client(self):
        return self.mock_hardcover_client

    def hardcover_sync_client(self):
        return self.mock_hardcover_sync_client

    def hardcover_service(self):
        return self.mock_hardcover_service

    def reading_date_service(self):
        return self.mock_reading_date_service

    def grimmory_client(self):
        return self.mock_grimmory_client

    def grimmory_client_group(self):
        return self.mock_grimmory_client

    def storyteller_client(self):
        return self.mock_storyteller_client

    def bookfusion_client(self):
        return self.mock_bookfusion_client

    def sync_manager(self):
        return Mock()

    def ebook_parser(self):
        return Mock()

    def sync_clients(self):
        return {}

    def data_dir(self):
        return Path(tempfile.gettempdir()) / "test_data"

    def books_dir(self):
        return Path(tempfile.gettempdir()) / "test_books"

    def epub_cache_dir(self):
        return Path(tempfile.gettempdir()) / "test_epub_cache"


class TestReadingRoutes(unittest.TestCase):
    def setUp(self):
        import shutil

        import src.db.migration_utils

        # Scope nh3 stub to this test class
        self._nh3_original = sys.modules.get("nh3")
        sys.modules["nh3"] = SimpleNamespace(clean=lambda value, tags=None, attributes=None: value)

        self.temp_dir = tempfile.mkdtemp()
        original_data_dir = os.environ.get("DATA_DIR")
        original_books_dir = os.environ.get("BOOKS_DIR")
        original_template_dir = os.environ.get("TEMPLATE_DIR")
        original_static_dir = os.environ.get("STATIC_DIR")
        project_root = str(Path(__file__).parent.parent)
        os.environ["DATA_DIR"] = self.temp_dir
        os.environ["BOOKS_DIR"] = self.temp_dir
        os.environ["TEMPLATE_DIR"] = str(Path(project_root) / "templates")
        os.environ["STATIC_DIR"] = str(Path(project_root) / "static")
        self.mock_container = MockContainer()

        original_init_db = src.db.migration_utils.initialize_database
        src.db.migration_utils.initialize_database = lambda data_dir: self.mock_container.mock_database_service

        # Register cleanup so it runs even if setUp raises after this point
        def cleanup():
            src.db.migration_utils.initialize_database = original_init_db
            if original_data_dir is None:
                os.environ.pop("DATA_DIR", None)
            else:
                os.environ["DATA_DIR"] = original_data_dir
            if original_books_dir is None:
                os.environ.pop("BOOKS_DIR", None)
            else:
                os.environ["BOOKS_DIR"] = original_books_dir
            if original_template_dir is None:
                os.environ.pop("TEMPLATE_DIR", None)
            else:
                os.environ["TEMPLATE_DIR"] = original_template_dir
            if original_static_dir is None:
                os.environ.pop("STATIC_DIR", None)
            else:
                os.environ["STATIC_DIR"] = original_static_dir
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            if self._nh3_original is None:
                sys.modules.pop("nh3", None)
            else:
                sys.modules["nh3"] = self._nh3_original

        self.addCleanup(cleanup)

        from src.web_server import create_app

        self.app, _ = create_app(test_container=self.mock_container)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.db = self.mock_container.mock_database_service
        self.db.get_hardcover_details.return_value = None
        self.db.get_grimmory_by_filename.return_value = {}
        self.db.get_bookfusion_book_by_book_id.return_value = None
        from src.blueprints import reading_bp

        reading_bp._abs_reading_metadata_cache["loaded_at"] = 0.0
        reading_bp._abs_reading_metadata_cache["metadata_by_id"] = None

    def test_stats_endpoint_returns_rich_payload(self):
        self.db.get_all_books.return_value = [
            Book(abs_id="done", title="Done", status="completed"),
            Book(abs_id="active", title="Active", status="active"),
            Book(abs_id="dnf", title="DNF", status="dnf"),
        ]
        self.db.get_all_books.return_value[0].finished_at = "2026-03-01"
        self.db.get_all_books.return_value[0].rating = 4.5
        self.db.get_all_books.return_value[2].finished_at = "2026-04-01"
        self.db.get_all_states.return_value = [
            State(abs_id="active", client_name="manual", percentage=0.4),
        ]
        self.db.get_reading_goal.return_value = SimpleNamespace(target_books=12)

        resp = self.client.get("/api/reading/stats/2026")
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(data["books_finished"], 1)
        self.assertEqual(data["currently_reading"], 1)
        self.assertEqual(data["total_tracked"], 3)
        self.assertEqual(data["goal_target"], 12)
        self.assertEqual(data["goal_completed"], 1)
        self.assertEqual(data["monthly_finished"][2], 1)
        self.assertAlmostEqual(data["average_rating"], 4.5)

    def test_rating_endpoint_returns_local_success_when_hardcover_sync_fails(self):
        book = Book(abs_id="book-1", title="Test", status="completed")
        book.id = 101
        book.rating = 3.5
        self.db.get_book_by_ref.return_value = book
        self.db.update_book_reading_fields.return_value = book
        self.mock_container.mock_hardcover_service.is_configured.return_value = True
        self.mock_container.mock_hardcover_service.push_local_rating.return_value = {
            "hardcover_synced": False,
            "hardcover_error": "boom",
        }

        resp = self.client.post("/api/reading/book/book-1/rating", json={"rating": 3.5})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["rating"], book.rating)
        self.assertFalse(data["hardcover_synced"])
        self.assertEqual(data["hardcover_error"], "boom")

    def test_rating_endpoint_accepts_half_stars(self):
        book = Book(abs_id="book-1", title="Test", status="completed")
        book.id = 101
        book.rating = 4.5
        self.db.get_book_by_ref.return_value = book
        self.db.update_book_reading_fields.return_value = book

        resp = self.client.post("/api/reading/book/book-1/rating", json={"rating": 4.5})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.db.update_book_reading_fields.assert_called_once_with(101, rating=4.5)

    def test_rating_endpoint_rejects_non_half_increment(self):
        book = Book(abs_id="book-1", title="Test", status="completed")
        book.id = 101
        self.db.get_book_by_ref.return_value = book
        resp = self.client.post("/api/reading/book/book-1/rating", json={"rating": 4.3})
        self.assertEqual(resp.status_code, 400)

    def test_rating_endpoint_accepts_numeric_book_ref(self):
        book = Book(abs_id="book-1", title="Test", status="completed")
        book.id = 42
        book.rating = 5.0
        self.db.get_book_by_ref.return_value = book
        self.db.update_book_reading_fields.return_value = book

        resp = self.client.post("/api/reading/book/42/rating", json={"rating": 5.0})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.db.get_book_by_ref.assert_called_with("42")
        self.db.update_book_reading_fields.assert_called_with(42, rating=5.0)

    def test_metadata_overrides_endpoint_saves_trimmed_values(self):
        book = Book(abs_id="book-1", title="Source Title", author="Source Author", status="active")
        book.id = 101
        updated = Book(
            abs_id="book-1",
            title="Source Title",
            author="Source Author",
            status="active",
            title_override="Clean Title",
            author_override="Clean Author",
        )
        updated.id = 101
        self.db.get_book_by_ref.return_value = book
        self.db.update_book_metadata_overrides.return_value = updated

        resp = self.client.post(
            "/api/reading/book/101/metadata-overrides",
            json={"title_override": "  Clean Title  ", "author_override": "  Clean Author  "},
        )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["title"], "Clean Title")
        self.assertEqual(data["author"], "Clean Author")
        self.db.update_book_metadata_overrides.assert_called_once_with(
            101,
            title_override="Clean Title",
            author_override="Clean Author",
        )

    def test_metadata_overrides_endpoint_clears_blank_values(self):
        book = Book(
            abs_id="book-1",
            title="Source Title",
            author="Source Author",
            status="active",
            title_override="Old Title",
            author_override="Old Author",
        )
        book.id = 101
        updated = Book(abs_id="book-1", title="Source Title", author="Source Author", status="active")
        updated.id = 101
        self.db.get_book_by_ref.return_value = book
        self.db.update_book_metadata_overrides.return_value = updated

        resp = self.client.post(
            "/api/reading/book/101/metadata-overrides",
            json={"title_override": "", "author_override": "   "},
        )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["title"], "Source Title")
        self.assertEqual(data["author"], "Source Author")
        self.db.update_book_metadata_overrides.assert_called_once_with(
            101,
            title_override=None,
            author_override=None,
        )

    def test_metadata_overrides_endpoint_rejects_no_allowed_fields(self):
        book = Book(abs_id="book-1", title="Source Title", status="active")
        book.id = 101
        self.db.get_book_by_ref.return_value = book

        resp = self.client.post("/api/reading/book/101/metadata-overrides", json={"title": "Nope"})

        self.assertEqual(resp.status_code, 400)

    def test_metadata_overrides_endpoint_rejects_empty_save_without_existing_override(self):
        book = Book(abs_id="book-1", title="Source Title", status="active")
        book.id = 101
        self.db.get_book_by_ref.return_value = book

        resp = self.client.post(
            "/api/reading/book/101/metadata-overrides",
            json={"title_override": "", "author_override": ""},
        )

        self.assertEqual(resp.status_code, 400)

    def test_metadata_overrides_endpoint_rejects_long_title(self):
        book = Book(abs_id="book-1", title="Source Title", status="active")
        book.id = 101
        self.db.get_book_by_ref.return_value = book

        resp = self.client.post(
            "/api/reading/book/101/metadata-overrides",
            json={"title_override": "x" * 501},
        )

        self.assertEqual(resp.status_code, 400)

    def test_metadata_overrides_endpoint_rejects_long_author(self):
        book = Book(abs_id="book-1", title="Source Title", status="active")
        book.id = 101
        self.db.get_book_by_ref.return_value = book

        resp = self.client.post(
            "/api/reading/book/101/metadata-overrides",
            json={"author_override": "x" * 501},
        )

        self.assertEqual(resp.status_code, 400)

    def test_metadata_overrides_endpoint_missing_book_returns_404(self):
        self.db.get_book_by_ref.return_value = None

        resp = self.client.post(
            "/api/reading/book/missing/metadata-overrides",
            json={"title_override": "Clean Title"},
        )

        self.assertEqual(resp.status_code, 404)

    def test_metadata_overrides_response_includes_grimmory_title_when_only_author_changes(self):
        bl = SimpleNamespace(title="Enriched From Grimmory", authors="")
        self.db.get_grimmory_by_filename.return_value = {"bar.epub": [bl]}
        book = Book(
            abs_id="abs-99",
            title="bar",
            ebook_filename="bar.epub",
            author="Shelf Author",
            status="active",
        )
        book.id = 101
        updated = Book(
            abs_id="abs-99",
            title="bar",
            ebook_filename="bar.epub",
            author="Shelf Author",
            status="active",
            author_override="Override Author",
        )
        updated.id = 101
        self.db.get_book_by_ref.return_value = book
        self.db.update_book_metadata_overrides.return_value = updated

        resp = self.client.post(
            "/api/reading/book/101/metadata-overrides",
            json={"author_override": "Override Author"},
        )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["title"], "Enriched From Grimmory")
        self.assertEqual(data["author"], "Override Author")

    def test_abs_reading_metadata_cache_reuses_bulk_author_map_until_ttl_expires(self):
        from src.blueprints import reading_bp

        abs_row = {"id": "bulk-abs-1", "media": {"metadata": {"authorName": "Audiobookshelf Author"}}}
        abs_service = Mock()
        abs_service.get_audiobooks.return_value = [abs_row]

        with patch("src.blueprints.reading_bp.time.monotonic", side_effect=[100.0, 200.0, 401.0]):
            first = reading_bp._load_abs_reading_metadata_by_id(abs_service)
            second = reading_bp._load_abs_reading_metadata_by_id(abs_service)
            third = reading_bp._load_abs_reading_metadata_by_id(abs_service)

        self.assertEqual(first, {"bulk-abs-1": {"author": "Audiobookshelf Author"}})
        self.assertIs(second, first)
        self.assertEqual(third, first)
        self.assertEqual(abs_service.get_audiobooks.call_count, 2)

    def test_metadata_overrides_response_uses_warm_abs_author_when_stored_author_empty(self):
        from src.blueprints import reading_bp

        abs_row = {"id": "bulk-abs-1", "media": {"metadata": {"authorName": "Audiobookshelf Author"}}}
        with patch.object(self.mock_container.mock_abs_service, "get_audiobooks", return_value=[abs_row]):
            reading_bp._load_abs_reading_metadata_by_id(self.mock_container.mock_abs_service)
            book = Book(abs_id="bulk-abs-1", title="T", author="", status="active")
            book.id = 42
            updated = Book(abs_id="bulk-abs-1", title="T", author="", status="active", title_override="T2")
            updated.id = 42
            self.db.get_book_by_ref.return_value = book
            self.db.update_book_metadata_overrides.return_value = updated

            resp = self.client.post(
                "/api/reading/book/42/metadata-overrides",
                json={"title_override": "T2"},
            )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["title"], "T2")
        self.assertEqual(data["author"], "Audiobookshelf Author")

    def test_metadata_overrides_response_skips_cold_abs_bulk_author_lookup(self):
        book = Book(abs_id="bulk-abs-1", title="T", author="", ebook_filename="fallback.epub", status="active")
        book.id = 42
        updated = Book(abs_id="bulk-abs-1", title="T", author="", ebook_filename="fallback.epub", status="active")
        updated.id = 42
        self.db.get_book_by_ref.return_value = book
        self.db.update_book_metadata_overrides.return_value = updated

        with patch.object(self.mock_container.mock_abs_service, "get_audiobooks") as get_audiobooks:
            resp = self.client.post(
                "/api/reading/book/42/metadata-overrides",
                json={"title_override": "T"},
            )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["author"], "fallback.epub")
        get_audiobooks.assert_not_called()

    def test_reading_page_renders_log_and_stats_tabs(self):
        book = Book(abs_id="book-1", title="Test Book", status="active")
        state = State(abs_id="book-1", client_name="manual", percentage=0.5)
        self.db.get_all_books.return_value = [book]
        self.db.get_all_states.return_value = [state]
        self.db.get_states_by_book.return_value = {None: [state]}
        self.db.get_grimmory_by_filename.return_value = {}
        self.db.get_all_grimmory_books.return_value = []
        self.db.get_all_hardcover_details.return_value = []
        self.db.get_reading_goal.return_value = None

        resp = self.client.get("/reading")

        self.assertEqual(resp.status_code, 200)
        self.assertIn(b">Log<", resp.data)
        self.assertIn(b">Stats<", resp.data)
        self.assertIn(b"Monthly Completions", resp.data)

    def test_reading_page_uses_metadata_overrides_for_cards(self):
        book = Book(
            abs_id="book-1",
            title="Source Title",
            author="Source Author",
            status="active",
            title_override="Override Title",
            author_override="Override Author",
        )
        book.id = 1
        state = State(abs_id="book-1", book_id=1, client_name="manual", percentage=0.5)
        self.db.get_all_books.return_value = [book]
        self.db.get_all_states.return_value = [state]
        self.db.get_states_by_book.return_value = {1: [state]}
        self.db.get_grimmory_by_filename.return_value = {}
        self.db.get_all_grimmory_books.return_value = []
        self.db.get_all_hardcover_details.return_value = []
        self.db.get_reading_goal.return_value = None
        self.db.get_tbr_items.return_value = []
        self.db.get_tbr_count.return_value = 0

        resp = self.client.get("/reading")

        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Override Title", resp.data)
        self.assertIn(b"Override Author", resp.data)
        self.assertIn(b'data-title="Override Title"', resp.data)
        self.assertIn(b'data-author="Override Author"', resp.data)

    def test_reading_detail_uses_metadata_overrides_for_hero(self):
        book = Book(
            abs_id="book-1",
            title="Source Title",
            author="Source Author",
            status="active",
            title_override="Override Title",
            author_override="Override Author",
        )
        book.id = 1
        self.db.get_book_by_ref.return_value = book
        self.db.get_states_for_book.return_value = []
        self.db.get_grimmory_by_filename.return_value = {}
        self.db.get_hardcover_details.return_value = None
        self.db.get_reading_journals.return_value = []
        self.db.get_bookfusion_highlights_for_book_by_book_id.return_value = []
        self.db.is_bookfusion_linked_by_book_id.return_value = False
        self.db.find_tbr_by_book_id.return_value = None
        self.db.get_bookfusion_book_by_book_id.return_value = None

        resp = self.client.get("/reading/book/1")

        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Override Title", resp.data)
        self.assertIn(b"Override Author", resp.data)
        self.assertIn(b"PageKeeper override", resp.data)
        self.assertIn(b"Edit PageKeeper Metadata", resp.data)

    def test_reading_detail_omits_hero_subtitle_when_metadata_override_active(self):
        book = Book(
            abs_id="book-1",
            title="Source Title",
            author="Source Author",
            subtitle="Catalog Subtitle",
            status="active",
            title_override="Override Title",
            author_override="Override Author",
        )
        book.id = 1
        self.db.get_book_by_ref.return_value = book
        self.db.get_states_for_book.return_value = []
        self.db.get_grimmory_by_filename.return_value = {}
        self.db.get_hardcover_details.return_value = None
        self.db.get_reading_journals.return_value = []
        self.db.get_bookfusion_highlights_for_book_by_book_id.return_value = []
        self.db.is_bookfusion_linked_by_book_id.return_value = False
        self.db.find_tbr_by_book_id.return_value = None
        self.db.get_bookfusion_book_by_book_id.return_value = None

        resp = self.client.get("/reading/book/1")

        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b"Override Title: Catalog Subtitle", resp.data)
        self.assertIn(b'<h1 class="r-detail-title">Override Title</h1>', resp.data)

    def test_reading_detail_includes_hero_subtitle_without_metadata_override(self):
        book = Book(
            abs_id="book-1",
            title="Source Title",
            author="Source Author",
            subtitle="Catalog Subtitle",
            status="active",
        )
        book.id = 1
        self.db.get_book_by_ref.return_value = book
        self.db.get_states_for_book.return_value = []
        self.db.get_grimmory_by_filename.return_value = {}
        self.db.get_hardcover_details.return_value = None
        self.db.get_reading_journals.return_value = []
        self.db.get_bookfusion_highlights_for_book_by_book_id.return_value = []
        self.db.is_bookfusion_linked_by_book_id.return_value = False
        self.db.find_tbr_by_book_id.return_value = None
        self.db.get_bookfusion_book_by_book_id.return_value = None

        resp = self.client.get("/reading/book/1")

        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'<h1 class="r-detail-title">Source Title: Catalog Subtitle</h1>', resp.data)

    def test_reading_detail_keeps_subtitle_with_author_only_override(self):
        book = Book(
            abs_id="book-1",
            title="Source Title",
            author="Source Author",
            subtitle="Catalog Subtitle",
            status="active",
            author_override="Override Author",
        )
        book.id = 1
        self.db.get_book_by_ref.return_value = book
        self.db.get_states_for_book.return_value = []
        self.db.get_grimmory_by_filename.return_value = {}
        self.db.get_hardcover_details.return_value = None
        self.db.get_reading_journals.return_value = []
        self.db.get_bookfusion_highlights_for_book_by_book_id.return_value = []
        self.db.is_bookfusion_linked_by_book_id.return_value = False
        self.db.find_tbr_by_book_id.return_value = None
        self.db.get_bookfusion_book_by_book_id.return_value = None

        resp = self.client.get("/reading/book/1")

        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'<h1 class="r-detail-title">Source Title: Catalog Subtitle</h1>', resp.data)
        self.assertIn(b"Override Author", resp.data)
