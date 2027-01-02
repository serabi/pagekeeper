"""Prevent credentials from following a reader to a different server."""

import os

from src.db.database_service import DatabaseService
from src.utils.config_loader import ConfigLoader


def test_saved_anonymous_calibre_does_not_inherit_startup_credentials(tmp_path, monkeypatch):
    db = DatabaseService(str(tmp_path / "settings.db"))
    try:
        db.set_settings({"CALIBRE_URL": "https://new.example", "CALIBRE_USERNAME": "", "CALIBRE_PASSWORD": ""})
        monkeypatch.setenv("CALIBRE_URL", "https://old.example")
        monkeypatch.setenv("CALIBRE_USERNAME", "reader")
        monkeypatch.setenv("CALIBRE_PASSWORD", "old-password")
        ConfigLoader.load_settings(db)
        assert [os.environ[key] for key in ("CALIBRE_URL", "CALIBRE_USERNAME", "CALIBRE_PASSWORD")] == [
            "https://new.example",
            "",
            "",
        ]
    finally:
        db.db_manager.close()
