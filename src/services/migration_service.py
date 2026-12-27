"""
Migration Service.
Handles legacy data migration from file-based storage to SQLite.
"""

import json
import logging
from pathlib import Path

from src.db.models import Book, BookAlignment, GrimmoryBook
from src.services.alignment_service import AlignmentService

logger = logging.getLogger(__name__)


class MigrationService:
    def __init__(self, database_service, alignment_service: AlignmentService, data_dir: Path):
        self.database_service = database_service
        self.alignment_service = alignment_service
        self.data_dir = data_dir
        self.transcripts_dir = data_dir / "transcripts"

    def migrate_legacy_data(self):
        """
        Migrate legacy JSON transcript files to the database.

        Strategy:
        1. Look for *.json in transcripts/
        2. Check if we already have an entry in 'book_alignments' table.
        3. If not, we can't easily "align" without the book text!
           Legacy files only contain the transcript segments.

           Option A: Load the transcript into a temporary structure? No, we want unified structure.
        Migrate all legacy JSON data to database:
        1. Transcripts/Alignments
        2. Grimmory Cache
        3. Clean up obsolete files
        """
        self._migrate_alignments()
        self._migrate_grimmory_cache()

    def _migrate_alignments(self):
        """Migrate alignment JSONs to DB."""
        if not self.transcripts_dir.exists():
            return

        try:
            # Find all alignment files
            files = list(self.transcripts_dir.glob("*_alignment.json"))
            if not files:
                return

            logger.info(f"Found {len(files)} legacy alignment files to migrate...")

            count = 0
            with self.database_service.get_session() as session:
                for map_file in files:
                    abs_id = map_file.name.removesuffix("_alignment.json")
                    try:
                        with session.begin_nested():
                            book = session.query(Book).filter_by(abs_id=abs_id).first()
                            if not book or session.query(BookAlignment).filter_by(book_id=book.id).first():
                                continue
                            data = json.loads(map_file.read_text(encoding="utf-8"))
                            session.add(BookAlignment(
                                abs_id=abs_id, book_id=book.id, alignment_map_json=json.dumps(data)
                            ))
                            session.flush()
                        count += 1
                    except Exception as e:
                        logger.error("Failed to migrate %s: %s", map_file.name, e)

            if count > 0:
                logger.info(f"Migrated {count} alignment maps to database")

        except Exception as e:
            logger.error(f"Migration error: {e}")

    def _migrate_grimmory_cache(self):
        """Migrate grimmory_cache.json (or legacy booklore_cache.json) to grimmory_books table."""
        cache_file = self.data_dir / "grimmory_cache.json"
        if not cache_file.exists():
            cache_file = self.data_dir / "booklore_cache.json"
        if not cache_file.exists():
            return

        try:
            books = json.loads(cache_file.read_text(encoding="utf-8"))["books"]
            archive = cache_file.with_suffix(".json.bak")
            if archive.exists():
                raise FileExistsError(f"Legacy cache archive already exists: {archive}")
            with self.database_service.get_session() as session:
                for filename, info in books.items():
                    if not isinstance(info, dict):
                        raise ValueError(f"Invalid legacy cache entry: {filename}")
                    if session.query(GrimmoryBook).filter_by(
                        server_id="default", filename=filename.lower()
                    ).first():
                        continue
                    session.add(GrimmoryBook(
                        filename=filename.lower(), title=info.get("title"),
                        authors=info.get("authors"), raw_metadata=json.dumps(info),
                        server_id="default",
                    ))
                session.flush()
            cache_file.rename(archive)
            logger.info("Archived migrated cache %s", cache_file.name)
        except Exception as e:
            logger.error("Grimmory migration failed: %s", e)
