import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path


def test_backup_includes_committed_wal_and_reports_failure(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "backup_db.sh"
    env = {**os.environ, "DATA_DIR": str(tmp_path)}
    missing = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert missing.returncode != 0
    assert "Backup created" not in missing.stdout

    with closing(sqlite3.connect(tmp_path / "database.db")) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("PRAGMA wal_autocheckpoint=0")
        live.execute("CREATE TABLE check_wal (value TEXT)")
        live.execute("INSERT INTO check_wal VALUES ('committed in WAL')")
        live.commit()
        result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        [backup] = (tmp_path / "backups").iterdir()
        assert backup.suffix == ".db"
        with closing(sqlite3.connect(backup)) as snapshot:
            assert snapshot.execute("SELECT value FROM check_wal").fetchall() == [("committed in WAL",)]
