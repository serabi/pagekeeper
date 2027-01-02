from datetime import date

import pytest
from bs4 import BeautifulSoup

from src.db.database_service import DatabaseService
from src.db.models import Book, State


def test_continue_reading_shows_the_ten_latest_unfinished_books(flask_app, tmp_path):
    database = DatabaseService(tmp_path / "shelf.db")
    flask_app.config["database_service"] = database
    try:
        with database.get_session() as session:
            for index in range(48):
                book = Book(abs_id=f"book-{index}", title=f"Volume {index:02}", status="active", sync_mode="ebook_only")
                session.add(book)
                session.flush()
                session.add(State(
                    book_id=book.id, abs_id=book.abs_id, client_name="abs",
                    percentage=1 if index == 47 else 0.5, last_updated=1000 + index,
                ))

        page = BeautifulSoup(flask_app.test_client().get("/").data, "html.parser")
        shelf = [link.get_text() for link in page.select("#continue-reading .book-title")]
        assert shelf == [f"Volume {index}" for index in range(46, 36, -1)]
    finally:
        database.db_manager.close()


@pytest.mark.parametrize(("goals", "stats"), [(True, True), (True, False), (False, True), (False, False)])
def test_goal_and_stats_settings_control_every_page(flask_app, tmp_path, monkeypatch, goals, stats):
    monkeypatch.setenv("READING_GOALS_ENABLED", str(goals).lower())
    monkeypatch.setenv("READING_STATS_ENABLED", str(stats).lower())
    database = DatabaseService(tmp_path / "year.db")
    flask_app.config["database_service"] = database
    try:
        with database.get_session() as session:
            session.add(Book(abs_id="bf-done", title="Done", status="completed", sync_mode="ebook_only", finished_at=date.today().isoformat()))
        client = flask_app.test_client()
        dashboard = BeautifulSoup(client.get("/").data, "html.parser")
        reading = BeautifulSoup(client.get("/reading").data, "html.parser")

        assert ("Set a goal" in dashboard.get_text()) is goals
        assert bool(dashboard.select(".dash-chart")) is stats
        assert bool(reading.select("#goal-card")) is goals
        assert bool(reading.select("#panel-stats")) is stats
    finally:
        database.db_manager.close()
