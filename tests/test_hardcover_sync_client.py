#!/usr/bin/env python3
"""
Unit tests for HardcoverSyncClient to verify auto-matching and progress sync functionality.
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.db.database_service import DatabaseService
from src.db.models import Book, HardcoverDetails, State
from src.services.hardcover_service import HardcoverService
from src.sync_clients.hardcover_sync_client import (
    HC_CURRENTLY_READING,
    HC_READ,
    HC_WANT_TO_READ,
    HardcoverSyncClient,
)
from src.sync_clients.sync_client_interface import LocatorResult, UpdateProgressRequest


class TestHardcoverSyncClient(unittest.TestCase):
    """Test suite for HardcoverSyncClient auto-matching and progress sync."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.test_db_path = str(Path(self.temp_dir) / "test_hardcover.db")

        self.database_service = DatabaseService(self.test_db_path)

        self.mock_hardcover_client = Mock()
        self.mock_abs_client = Mock()
        self.mock_ebook_parser = Mock()

        self.mock_hardcover_client.is_configured.return_value = True
        self.mock_hardcover_client.update_progress.return_value = {"success": True, "read_id": 101}
        self.mock_hardcover_client.get_latest_read.return_value = {}

        self.hardcover_service = HardcoverService(
            hardcover_client=self.mock_hardcover_client,
            database_service=self.database_service,
            abs_client=self.mock_abs_client,
        )

        self.hardcover_sync_client = HardcoverSyncClient(
            hardcover_client=self.mock_hardcover_client,
            ebook_parser=self.mock_ebook_parser,
            abs_client=self.mock_abs_client,
            database_service=self.database_service,
            hardcover_service=self.hardcover_service,
        )

        self.test_book = Book(
            abs_id="test-hardcover-book",
            title="Test Hardcover Book",
            ebook_filename="test-hardcover.epub",
            status="active",
            duration=7200.0,
        )
        self.test_book = self.database_service.save_book(self.test_book)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _set_test_book_sync_mode(self, sync_mode, kosync_doc_id=None):
        self.test_book.sync_mode = sync_mode
        self.test_book.kosync_doc_id = kosync_doc_id
        self.test_book = self.database_service.save_book(self.test_book)

    def test_basic_interface_compliance(self):
        self.assertTrue(self.hardcover_sync_client.is_configured())
        self.assertFalse(self.hardcover_sync_client.can_be_leader())
        # get_service_state returns None when no hardcover_details exist
        self.assertIsNone(self.hardcover_sync_client.get_service_state(self.test_book, None))

    @patch("src.services.hardcover_service.record_write")
    def test_automatch_successful_isbn_search(self, mock_record_write):
        """Test that automatch_hardcover() correctly matches by ISBN."""
        mock_abs_item = {
            "media": {"metadata": {"title": "Test ISBN Book", "authorName": "Test Author", "isbn": "9781234567890"}}
        }
        self.mock_abs_client.get_item_details.return_value = mock_abs_item

        self.mock_hardcover_client.search_by_isbn.return_value = {
            "book_id": 12345,
            "edition_id": 67890,
            "pages": 300,
            "title": "Test ISBN Book",
        }
        # No existing user_book on Hardcover — will create one
        self.mock_hardcover_client.get_user_book.return_value = None
        # update_status returns user_book result for caching
        self.mock_hardcover_client.update_status.return_value = {"id": 999, "status_id": HC_CURRENTLY_READING}

        # Call automatch directly via HardcoverService
        self.hardcover_service.automatch_hardcover(self.test_book)

        self.mock_abs_client.get_item_details.assert_called_once_with("test-hardcover-book")
        self.mock_hardcover_client.search_by_isbn.assert_called_once_with("9781234567890")

        # Book has status='active' → should map to HC_CURRENTLY_READING (2)
        self.mock_hardcover_client.update_status.assert_any_call(12345, HC_CURRENTLY_READING, 67890)

        saved_details = self.database_service.get_hardcover_details(self.test_book.id)
        self.assertIsNotNone(saved_details)
        self.assertEqual(saved_details.hardcover_book_id, "12345")
        self.assertEqual(saved_details.isbn, "9781234567890")
        self.assertEqual(saved_details.matched_by, "isbn")

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_update_progress_calls_hardcover_api(self, mock_record_write):
        self._set_test_book_sync_mode("ebook_only")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=200,
            matched_by="pre-existing",
            hardcover_user_book_id=789,
            hardcover_status_id=1,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.25))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        # Status should be promoted: Want to Read (1) → Currently Reading (2)
        self.mock_hardcover_client.update_status.assert_called_with(123, 2, 456)

        expected_page = int(200 * 0.25)
        self.mock_hardcover_client.update_progress.assert_called_with(
            789,
            expected_page,
            edition_id="456",
            is_finished=False,
            current_percentage=0.25,
            started_at=None,
            finished_at=None,
            existing_read=None,
        )

        self.assertTrue(result.success)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_audio_only_update_progress_uses_audio_edition_and_seconds(self, mock_record_write):
        self._set_test_book_sync_mode("audiobook")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=300,
            hardcover_audio_edition_id="654",
            hardcover_audio_seconds=7200,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_WANT_TO_READ,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.25))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.mock_hardcover_client.update_status.assert_called_with(123, HC_CURRENTLY_READING, 654)
        self.mock_hardcover_client.update_progress.assert_called_with(
            789,
            0,
            edition_id="654",
            is_finished=False,
            current_percentage=0.25,
            audio_seconds=7200,
            started_at=None,
            finished_at=None,
            existing_read=None,
        )
        self.assertTrue(result.success)
        self.assertEqual(result.updated_state["progress_seconds"], 1800)
        self.assertNotIn("pages", result.updated_state)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_audio_update_with_nan_percentage_fails_cleanly(self, mock_record_write):
        self._set_test_book_sync_mode("audiobook")
        self.database_service.save_hardcover_details(HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_audio_edition_id="654",
            hardcover_audio_seconds=7200,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_CURRENTLY_READING,
        ))

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=float("nan")))
        result = self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertFalse(result.success)
        self.mock_hardcover_client.update_progress.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_linked_audiobook_ebook_update_progress_uses_audio_edition(self, mock_record_write):
        self._set_test_book_sync_mode("audiobook", kosync_doc_id="linked-ebook-doc")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=300,
            hardcover_audio_edition_id="654",
            hardcover_audio_seconds=7200,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_CURRENTLY_READING,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.5))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.mock_hardcover_client.update_status.assert_not_called()
        self.mock_hardcover_client.update_progress.assert_called_with(
            789,
            0,
            edition_id="654",
            is_finished=False,
            current_percentage=0.5,
            audio_seconds=7200,
            started_at=None,
            finished_at=None,
            existing_read=None,
        )
        self.assertTrue(result.success)
        self.assertEqual(result.updated_state["progress_seconds"], 3600)
        self.assertNotIn("pages", result.updated_state)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_ebook_only_update_progress_uses_page_edition_even_when_audio_exists(self, mock_record_write):
        self._set_test_book_sync_mode("ebook_only", kosync_doc_id="ebook-doc")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=200,
            hardcover_audio_edition_id="654",
            hardcover_audio_seconds=7200,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_WANT_TO_READ,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.25))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.mock_hardcover_client.update_status.assert_called_with(123, HC_CURRENTLY_READING, 456)
        self.mock_hardcover_client.update_progress.assert_called_with(
            789,
            50,
            edition_id="456",
            is_finished=False,
            current_percentage=0.25,
            started_at=None,
            finished_at=None,
            existing_read=None,
        )
        self.assertTrue(result.success)
        self.assertEqual(result.updated_state["pages"], 50)
        self.assertNotIn("progress_seconds", result.updated_state)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_audio_only_without_audio_edition_does_not_push_page_progress(self, mock_record_write):
        self._set_test_book_sync_mode("audiobook")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=300,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_CURRENTLY_READING,
        )
        self.database_service.save_hardcover_details(hardcover_details)
        self.mock_hardcover_client.get_all_editions.return_value = {"ebook": {"id": 456, "pages": 300}}

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.25))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.assertFalse(result.success)
        self.mock_hardcover_client.update_progress.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_audio_only_with_resolved_no_audio_edition_does_not_re_resolve(self, mock_record_write):
        self._set_test_book_sync_mode("audiobook")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=300,
            hardcover_audio_seconds=0,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_CURRENTLY_READING,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.25))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.assertFalse(result.success)
        self.mock_hardcover_client.get_all_editions.assert_not_called()
        self.mock_hardcover_client.update_progress.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_audio_progress_lazy_resolves_audio_edition_for_older_page_match(self, mock_record_write):
        self._set_test_book_sync_mode("audiobook")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=300,
            matched_by="legacy",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_CURRENTLY_READING,
        )
        self.database_service.save_hardcover_details(hardcover_details)
        self.mock_hardcover_client.get_all_editions.return_value = {
            "ebook": {"id": 456, "pages": 300},
            "audio": {"id": 654, "audio_seconds": 7200},
        }

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.5))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.mock_hardcover_client.update_progress.assert_called_with(
            789,
            0,
            edition_id="654",
            is_finished=False,
            current_percentage=0.5,
            audio_seconds=7200,
            started_at=None,
            finished_at=None,
            existing_read=None,
        )
        self.assertTrue(result.success)
        saved = self.database_service.get_hardcover_details(self.test_book.id)
        self.assertEqual(saved.hardcover_audio_edition_id, "654")
        self.assertEqual(saved.hardcover_audio_seconds, 7200)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_finished_book_status_promotion(self, mock_record_write):
        self._set_test_book_sync_mode("ebook_only")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=100,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=2,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.995))

        self.hardcover_sync_client.update_progress(self.test_book, update_request)

        # Status should be promoted to Read (3)
        self.mock_hardcover_client.update_status.assert_called_with(123, 3, 456)

        # When is_finished=True, page_num is clamped to total_pages to prevent
        # feedback loops from mismatched cached state
        self.mock_hardcover_client.update_progress.assert_called_with(
            789,
            100,
            edition_id="456",
            is_finished=True,
            current_percentage=0.995,
            started_at=None,
            finished_at=None,
            existing_read=None,
        )

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_automatch_skip_when_already_matched(self, mock_record_write):
        self._set_test_book_sync_mode("ebook_only")
        existing_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="100",
            hardcover_edition_id="200",
            hardcover_pages=200,
            matched_by="manual",
            hardcover_user_book_id=789,
            hardcover_status_id=1,
        )
        self.database_service.save_hardcover_details(existing_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.4))

        self.hardcover_sync_client.update_progress(self.test_book, update_request)

        # ABS should NOT be called since book is already matched
        self.mock_abs_client.get_item_details.assert_not_called()
        self.mock_hardcover_client.search_by_isbn.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_zero_pages_edge_case(self, mock_record_write):
        self._set_test_book_sync_mode("ebook_only")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="300",
            hardcover_edition_id="400",
            hardcover_pages=0,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=1,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.5))

        # Mock get_all_editions to return empty (refresh fails)
        self.mock_hardcover_client.get_all_editions.return_value = {}

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.assertFalse(result.success)
        self.assertIsNone(result.location)
        self.mock_hardcover_client.update_progress.assert_not_called()

    def test_no_configuration_returns_failure(self):
        self.mock_hardcover_client.is_configured.return_value = False

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.5))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)
        self.assertFalse(result.success)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_api_error_handling(self, mock_record_write):
        self._set_test_book_sync_mode("ebook_only")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="error-123",
            hardcover_edition_id="error-456",
            hardcover_pages=150,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=2,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        self.mock_hardcover_client.update_progress.side_effect = Exception("Hardcover API Error")

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.6))

        result = self.hardcover_sync_client.update_progress(self.test_book, update_request)
        self.assertFalse(result.success)

    def test_get_text_from_current_state_returns_none(self):
        text = self.hardcover_sync_client.get_text_from_current_state(self.test_book, None)
        self.assertIsNone(text)

    @patch("src.services.hardcover_service.record_write")
    def test_push_local_status(self, mock_record_write):
        """Test push_local_status pushes to Hardcover and caches status."""
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=200,
            matched_by="test",
        )
        self.database_service.save_hardcover_details(hardcover_details)

        self.hardcover_service.push_local_status(self.test_book, "paused")

        self.mock_hardcover_client.update_status.assert_called_once_with(123, 4, 456)
        mock_record_write.assert_called()

        # Verify cached status was updated
        updated_details = self.database_service.get_hardcover_details(self.test_book.id)
        self.assertEqual(updated_details.hardcover_status_id, 4)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_dnf_status_not_auto_resumed(self, mock_record_write):
        """Test that DNF books are not auto-resumed by progress updates."""
        self._set_test_book_sync_mode("ebook_only")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=200,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=5,  # DNF
        )
        self.database_service.save_hardcover_details(hardcover_details)

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.5))

        self.hardcover_sync_client.update_progress(self.test_book, update_request)

        # Status should NOT change from DNF — update_status should not be called
        self.mock_hardcover_client.update_status.assert_not_called()

    def test_get_service_state_returns_none(self):
        """Push-only client always returns None from get_service_state."""
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=200,
            matched_by="test",
        )
        self.database_service.save_hardcover_details(hardcover_details)

        state = self.hardcover_sync_client.get_service_state(self.test_book, None)
        self.assertIsNone(state)

    def test_fetch_bulk_state_returns_none(self):
        """Push-only client returns None from fetch_bulk_state."""
        result = self.hardcover_sync_client.fetch_bulk_state()
        self.assertIsNone(result)

    @patch("src.services.hardcover_service.record_write")
    def test_push_local_rating_with_cached_user_book(self, mock_record_write):
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=2,
        )
        self.database_service.save_hardcover_details(hardcover_details)
        self.mock_hardcover_client.update_user_book.return_value = {"id": 789, "rating": 4.5}

        result = self.hardcover_service.push_local_rating(self.test_book, 4.5)

        self.assertTrue(result["hardcover_synced"])
        self.mock_hardcover_client.update_user_book.assert_called_once_with(
            789, {"rating": 4.5}
        )  # 4.5 is already valid
        mock_record_write.assert_called()

    @patch("src.services.hardcover_service.record_write")
    def test_push_local_rating_creates_user_book_when_missing(self, mock_record_write):
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            matched_by="test",
        )
        self.database_service.save_hardcover_details(hardcover_details)
        self.mock_hardcover_client.get_user_book.return_value = None
        self.mock_hardcover_client.update_status.return_value = {"id": 999, "status_id": 2}
        self.mock_hardcover_client.update_user_book.return_value = {"id": 999, "rating": 3.5}

        result = self.hardcover_service.push_local_rating(self.test_book, 3.5)

        self.assertTrue(result["hardcover_synced"])
        self.mock_hardcover_client.update_status.assert_called_once_with(123, 2, 456)
        self.mock_hardcover_client.update_user_book.assert_called_once_with(999, {"rating": 3.5})
        saved = self.database_service.get_hardcover_details(self.test_book.id)
        self.assertEqual(saved.hardcover_user_book_id, 999)
        mock_record_write.assert_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_completed_book_forwards_historical_dates(self, mock_record_write):
        """Test that a completed book's started_at/finished_at are forwarded to the API."""
        self._set_test_book_sync_mode("ebook_only")
        hardcover_details = HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=200,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=3,
        )
        self.database_service.save_hardcover_details(hardcover_details)

        self.test_book.started_at = "2024-06-01"
        self.test_book.finished_at = "2024-07-15"

        update_request = UpdateProgressRequest(locator_result=LocatorResult(percentage=1.0))

        self.hardcover_sync_client.update_progress(self.test_book, update_request)

        self.mock_hardcover_client.update_progress.assert_called_with(
            789,
            200,
            edition_id="456",
            is_finished=True,
            current_percentage=1.0,
            started_at="2024-06-01",
            finished_at="2024-07-15",
            existing_read=None,
        )

    @patch("src.services.hardcover_service.record_write")
    def test_automatch_preserves_existing_hardcover_status(self, mock_record_write):
        """If a user_book already exists on Hardcover, adopt it without overwriting status."""
        self.mock_abs_client.get_item_details.return_value = {
            "media": {"metadata": {"title": "Already Read", "authorName": "Author", "isbn": "111"}}
        }
        self.mock_hardcover_client.search_by_isbn.return_value = {
            "book_id": 42,
            "edition_id": 100,
            "pages": 250,
            "title": "Already Read",
        }
        # Existing user_book on Hardcover with status = Read (3)
        self.mock_hardcover_client.get_user_book.return_value = {"id": 555, "status_id": HC_READ}

        self.hardcover_service.automatch_hardcover(self.test_book)

        # update_status should NOT be called — we preserve the existing status
        self.mock_hardcover_client.update_status.assert_not_called()
        mock_record_write.assert_not_called()

        saved = self.database_service.get_hardcover_details(self.test_book.id)
        self.assertEqual(saved.hardcover_user_book_id, 555)
        self.assertEqual(saved.hardcover_status_id, HC_READ)

    @patch("src.services.hardcover_service.record_write")
    def test_automatch_uses_local_status_for_new_user_book(self, mock_record_write):
        """When no user_book exists on Hardcover, map local book.status to HC status."""
        self.test_book.status = "completed"
        self.database_service.save_book(self.test_book)

        self.mock_abs_client.get_item_details.return_value = {
            "media": {"metadata": {"title": "Done Book", "authorName": "A", "isbn": "222"}}
        }
        self.mock_hardcover_client.search_by_isbn.return_value = {
            "book_id": 50,
            "edition_id": 200,
            "pages": 300,
            "title": "Done Book",
        }
        self.mock_hardcover_client.get_user_book.return_value = None
        self.mock_hardcover_client.update_status.return_value = {"id": 600, "status_id": HC_READ}

        self.hardcover_service.automatch_hardcover(self.test_book)

        # 'completed' maps to HC_READ (3)
        self.mock_hardcover_client.update_status.assert_called_once_with(50, HC_READ, 200)
        mock_record_write.assert_called_once_with("Hardcover", self.test_book.id, {"status": HC_READ})

    @patch("src.services.hardcover_service.record_write")
    def test_manual_match_preserves_existing_hardcover_status(self, mock_record_write):
        """Manual match should adopt existing Hardcover status without overwriting."""
        self.mock_hardcover_client.resolve_book_from_input.return_value = {
            "book_id": 77,
            "edition_id": 88,
            "pages": 400,
            "title": "Manual Book",
        }
        self.mock_abs_client.get_item_details.return_value = {"media": {"metadata": {"isbn": "333", "asin": None}}}
        # Existing user_book with status = Read (3)
        self.mock_hardcover_client.get_user_book.return_value = {"id": 700, "status_id": HC_READ}

        result = self.hardcover_service.set_manual_match("test-hardcover-book", "some-slug")

        self.assertTrue(result)
        self.mock_hardcover_client.update_status.assert_not_called()
        mock_record_write.assert_not_called()

        saved = self.database_service.get_hardcover_details(self.test_book.id)
        self.assertEqual(saved.hardcover_user_book_id, 700)
        self.assertEqual(saved.hardcover_status_id, HC_READ)

    def _link_page_edition(self, pages):
        self._set_test_book_sync_mode("ebook_only")
        self.database_service.save_hardcover_details(HardcoverDetails(
            abs_id="test-hardcover-book",
            book_id=self.test_book.id,
            hardcover_book_id="123",
            hardcover_edition_id="456",
            hardcover_pages=pages,
            matched_by="test",
            hardcover_user_book_id=789,
            hardcover_status_id=HC_CURRENTLY_READING,
        ))

    def _save_libby_state(self, pct):
        self.database_service.save_state(State(
            abs_id=self.test_book.abs_id, book_id=self.test_book.id, client_name="libby", percentage=pct,
        ))

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_never_finishes_one_page_edition(self, mock_record_write):
        self._link_page_edition(pages=1)

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        self.hardcover_sync_client.update_progress(self.test_book, request)

        self.mock_hardcover_client.update_status.assert_not_called()
        self.mock_hardcover_client.update_progress.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_initial_push_from_libby_does_not_mark_read(self, mock_record_write):
        self._link_page_edition(pages=300)
        self._save_libby_state(0.996)

        self.hardcover_service.push_initial_progress(self.test_book, self.hardcover_sync_client)

        self.mock_hardcover_client.update_status.assert_not_called()
        _, kwargs = self.mock_hardcover_client.update_progress.call_args
        self.assertFalse(kwargs["is_finished"])

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_skips_when_live_hardcover_read_is_ahead(self, mock_record_write):
        self._link_page_edition(pages=100)
        self.mock_hardcover_client.get_latest_read.return_value = {"id": 5, "edition_id": 456, "progress_pages": 90}

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        result = self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertFalse(result.success)
        self.mock_hardcover_client.update_progress.assert_not_called()
        self.mock_hardcover_client.update_status.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_page_update_skips_live_read_tracked_in_seconds(self, mock_record_write):
        self._link_page_edition(pages=100)
        self.mock_hardcover_client.get_latest_read.return_value = {
            "id": 5, "edition_id": 999, "progress_seconds": 900, "progress_pages": None,
        }

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        result = self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertFalse(result.success)
        self.mock_hardcover_client.update_progress.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_writes_from_the_read_it_checked(self, mock_record_write):
        from src.api.hardcover_client import HardcoverClient

        self._link_page_edition(pages=100)
        hardcover = HardcoverClient()
        checked = {"user_book_reads": [{"id": 5, "edition_id": 456, "progress_pages": 35}]}
        newer = {"user_book_reads": [{"id": 5, "edition_id": 456, "progress_pages": 90}]}
        written = {"update_user_book_read": {"user_book_read": {"id": 5}}}
        hardcover.is_configured = Mock(return_value=True)
        hardcover.query = Mock(side_effect=[checked, newer, written])
        self.hardcover_sync_client.hardcover_client = hardcover

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        self.hardcover_sync_client.update_progress(self.test_book, request)

        lookups = [c for c in hardcover.query.call_args_list if "user_book_reads(" in c.args[0]]
        self.assertEqual(len(lookups), 1)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_moves_a_read_on_another_edition_in_its_own_pages(self, mock_record_write):
        self._link_page_edition(pages=100)
        self.mock_hardcover_client.get_latest_read.return_value = {
            "id": 5, "edition_id": 999, "progress_pages": 35, "edition": {"pages": 200, "audio_seconds": None},
        }

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        self.hardcover_sync_client.update_progress(self.test_book, request)

        args, kwargs = self.mock_hardcover_client.update_progress.call_args
        self.assertEqual((args[1], kwargs["edition_id"]), (84, 999))

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_uses_live_size_of_the_linked_edition(self, mock_record_write):
        self._link_page_edition(pages=100)
        self.mock_hardcover_client.get_latest_read.return_value = {
            "id": 5, "edition_id": 456, "progress_pages": 35, "edition": {"pages": 98, "audio_seconds": None},
        }

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=1.0), from_libby=True)
        self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertLess(self.mock_hardcover_client.update_progress.call_args.args[1], 98)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_uses_live_size_on_a_read_without_progress(self, mock_record_write):
        self._link_page_edition(pages=100)
        self.mock_hardcover_client.get_latest_read.return_value = {
            "id": 5, "edition_id": 456, "progress_pages": 0, "edition": {"pages": 98, "audio_seconds": None},
        }

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=1.0), from_libby=True)
        self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertLess(self.mock_hardcover_client.update_progress.call_args.args[1], 98)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_keeps_the_edition_of_a_read_without_progress(self, mock_record_write):
        self._link_page_edition(pages=100)
        self.mock_hardcover_client.get_latest_read.return_value = {
            "id": 5, "edition_id": 999, "progress_pages": 0, "edition": {"pages": 200, "audio_seconds": None},
        }

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        self.hardcover_sync_client.update_progress(self.test_book, request)

        args, kwargs = self.mock_hardcover_client.update_progress.call_args
        self.assertEqual((args[1], kwargs["edition_id"]), (84, 999))

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_status_change_uses_the_live_read_edition(self, mock_record_write):
        self._link_page_edition(pages=100)
        details = self.database_service.get_hardcover_details(self.test_book.id)
        details.hardcover_status_id = HC_WANT_TO_READ
        self.database_service.save_hardcover_details(details)
        self.mock_hardcover_client.get_latest_read.return_value = {
            "id": 5, "edition_id": 999, "progress_pages": 35, "edition": {"pages": 200, "audio_seconds": None},
        }

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertEqual(self.mock_hardcover_client.update_status.call_args.args[2], 999)

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_skips_live_read_with_unknown_edition(self, mock_record_write):
        self._link_page_edition(pages=100)
        details = self.database_service.get_hardcover_details(self.test_book.id)
        details.hardcover_edition_id = None
        self.database_service.save_hardcover_details(details)
        self.mock_hardcover_client.get_latest_read.return_value = {"id": 5, "edition_id": None, "progress_pages": 35}

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=0.42), from_libby=True)
        result = self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertFalse(result.success)
        self.mock_hardcover_client.update_progress.assert_not_called()

    @patch("src.sync_clients.hardcover_sync_client.record_write")
    def test_libby_update_skips_unchanged_page(self, mock_record_write):
        self._link_page_edition(pages=100)
        self.mock_hardcover_client.get_latest_read.return_value = {"id": 5, "edition_id": 456, "progress_pages": 98}

        request = UpdateProgressRequest(locator_result=LocatorResult(percentage=1.0), from_libby=True)
        result = self.hardcover_sync_client.update_progress(self.test_book, request)

        self.assertFalse(result.success)
        self.mock_hardcover_client.update_progress.assert_not_called()

    def test_backfill_ignores_libby_progress(self):
        self._link_page_edition(pages=300)
        self._save_libby_state(0.996)

        self.hardcover_service.backfill_hardcover_states()

        clients = [s.client_name for s in self.database_service.get_states_for_book(self.test_book.id)]
        self.assertNotIn("hardcover", clients)

    def test_push_local_rating_returns_local_only_for_unlinked_book(self):
        result = self.hardcover_service.push_local_rating(self.test_book, 4.0)
        self.assertFalse(result["hardcover_synced"])
        self.assertIn("not linked", result["hardcover_error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
