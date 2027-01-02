"""Check discovery and settings before contacting a Calibre library."""

import os

from test_bookfusion_library import library
from test_calibre_transfer import calibre

from src.blueprints.settings_bp import BOOL_SETTING_KEYS


def test_disabled_calibre_can_save_a_server_before_choosing_a_library(calibre, monkeypatch):
    web, _, settings = calibre
    for key in (*BOOL_SETTING_KEYS, "ABS_COLLECTION_NAME", "TZ"):
        monkeypatch.setenv(key, os.environ.get(key, ""))
    form = {"CALIBRE_URL": settings["CALIBRE_URL"], "CALIBRE_LIBRARY": "", "ABS_COLLECTION_NAME": "Reading"}
    response = web.post("/settings", data=form)
    assert response.status_code == 302
    saved = web.application.config["database_service"].get_all_settings()
    assert saved["CALIBRE_ENABLED"] == "false"
    assert saved["CALIBRE_URL"] == form["CALIBRE_URL"]
    assert saved["ABS_COLLECTION_NAME"] == "Reading"


def test_calibre_discovery_checks_origin_even_for_admins(calibre):
    web, _, settings = calibre
    with web.session_transaction() as session:
        session["is_admin"] = True
    response = web.post("/api/calibre/libraries", json=settings, headers={"Origin": "https://other.example"})
    assert response.status_code == 403


def test_calibre_discovery_rejects_non_text_fields(calibre):
    web, _, settings = calibre
    response = web.post("/api/calibre/libraries", json={**settings, "CALIBRE_USERNAME": None})
    assert response.status_code == 400
    assert "error" in response.json
