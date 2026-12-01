#!/usr/bin/env python3
import pytest

pytestmark = pytest.mark.docker

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

# Add project root to path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, project_root)

from src.db.models import Book
from src.sync_manager import SyncManager


def test_clear_progress_optimization(tmp_path):
    print("[TEST] Testing Clear Progress optimization...")

    # 1. Setup mocks
    from src.db.database_service import DatabaseService

    db_service = DatabaseService(str(tmp_path / "test.db"))
    alignment_service = MagicMock()

    book = Book(abs_id="test_book", title="Test Book", status="active")
    book = db_service.save_book(book)

    sync_manager = SyncManager(database_service=db_service, alignment_service=alignment_service, sync_clients={})

    # CASE A: Smart Reset Enabled (Default), Alignment EXISTS
    print("\n[CASE A] Smart Reset enabled, Alignment EXISTS")
    with patch.dict(os.environ, {"REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT": "true"}):
        alignment_service.has_alignment.return_value = True
        sync_manager.clear_progress("test_book")

        book = db_service.get_book_by_ref("test_book")
        assert book.status == "not_started", "Book should be not_started after clearing progress with alignment"

    # CASE B: Smart Reset Enabled, Alignment MISSING
    print("\n[CASE B] Smart Reset enabled, Alignment MISSING")
    book.status = "active"
    db_service.save_book(book)
    alignment_service.has_alignment.return_value = False

    with patch.dict(os.environ, {"REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT": "true"}):
        sync_manager.clear_progress("test_book")

        book = db_service.get_book_by_ref("test_book")
        assert book.status == "pending", "Book should be marked pending if alignment missing"

    # CASE C: Smart Reset DISABLED
    print("\n[CASE C] Smart Reset DISABLED")
    book.status = "active"
    db_service.save_book(book)
    alignment_service.has_alignment.return_value = False

    with patch.dict(os.environ, {"REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT": "false"}):
        sync_manager.clear_progress("test_book")

        book = db_service.get_book_by_ref("test_book")
        assert book.status == "not_started", (
            "Book should be not_started after clearing progress with smart reset disabled"
        )

    print("\n[PASS] All clear_progress optimization tests passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
