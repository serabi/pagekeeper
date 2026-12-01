#!/bin/bash
set -euo pipefail

python3 - "${DATA_DIR:-/data}" <<'PY'
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

data_dir = Path(sys.argv[1]).resolve()
source = data_dir / "database.db"
backup_dir = data_dir / "backups"
backup_dir.mkdir(parents=True, exist_ok=True)

with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fd, filename = tempfile.mkstemp(prefix=f"pagekeeper_{timestamp}_", suffix=".tmp", dir=backup_dir)
    os.close(fd)
    snapshot = Path(filename)
    try:
        with closing(sqlite3.connect(snapshot)) as target:
            live.backup(target)
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as target:
            if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("SQLite backup failed integrity check")
        backup = snapshot.with_suffix(".db")
        snapshot.rename(backup)
    finally:
        snapshot.unlink(missing_ok=True)
print(f"Backup created: {backup}")
PY
