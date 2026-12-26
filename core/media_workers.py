import os
import sqlite3
import logging
from pathlib import Path
from PyQt6.QtCore import QThread, pyqtSignal

from db.database import Database, get_database_path
from core.album_io import export_album, import_album
from core.file_delete import BATCH_ATTEMPTS, delete_file
from core.folder_sync import FolderScan, scan_folders

logger = logging.getLogger(__name__)


class MediaAddWorker(QThread):
    """Worker thread for adding multiple media files to the database."""
    file_processed = pyqtSignal(str, bool, str)  # file_path, success, message
    progress = pyqtSignal(int, int)  # current, total
    finished = pyqtSignal(int, int)  # added_count, skipped_count

    def __init__(self, file_paths, media_handler, album_id, db_path=None):
        super().__init__()
        self.file_paths = file_paths
        self.media_handler = media_handler
        self.album_id = album_id
        self.db_path = db_path or get_database_path()
        self._cancelled = False

    def cancel(self):
        """Cancel the operation."""
        self._cancelled = True

    def run(self):
        """Process files in background thread."""
        added_count = 0
        skipped_count = 0
        total = len(self.file_paths)

        # Create a new database connection for this thread
        db = Database(self.db_path)

        try:
            for index, file_path in enumerate(self.file_paths):
                if self._cancelled:
                    break

                try:
                    file_path_str = str(file_path)
                    if not self.media_handler.is_valid_media(file_path_str):
                        self.file_processed.emit(
                            file_path_str, False, "Invalid media type"
                        )
                        skipped_count += 1
                        continue

                    media_type = self.media_handler.get_media_type(file_path_str)
                    if db.add_media(file_path_str, media_type, self.album_id):
                        self.file_processed.emit(
                            file_path_str, True, f"Added ({media_type})"
                        )
                        added_count += 1
                    else:
                        self.file_processed.emit(
                            file_path_str, False, "Already exists"
                        )
                        skipped_count += 1
                except Exception as e:
                    logger.error(f"Error processing file {file_path}: {e}")
                    self.file_processed.emit(
                        file_path_str, False, f"Error: {str(e)}"
                    )
                    skipped_count += 1

                # Emit progress
                self.progress.emit(index + 1, total)

        finally:
            db.close()
            self.finished.emit(added_count, skipped_count)


class MissingFilesScanWorker(QThread):
    """
    Worker thread that checks whether media files still exist on disk, and then
    looks for new files in synced folders.

    Existence checks run off the main thread because they can block for
    seconds on disconnected network drives or slow external disks.
    """
    progress = pyqtSignal(int, int)  # current, total
    finished = pyqtSignal(list)  # list of dicts: id, original_path, filename, file_size

    def __init__(self, media_rows, sync_jobs=()):
        """
        Args:
            media_rows: List of (media_id, path, file_size) tuples to check.
            sync_jobs: Albums to look for new files for, from
                Database.get_folder_sync_jobs.
        """
        super().__init__()
        self.media_rows = media_rows
        self.sync_jobs = sync_jobs
        self.folder_scan = FolderScan()  # complete once finished is emitted
        self._cancelled = False

    def cancel(self):
        """Cancel the operation."""
        self._cancelled = True

    def was_cancelled(self) -> bool:
        """Whether the scan was cancelled (its result is partial and stale)."""
        return self._cancelled

    def run(self):
        """Check file existence in background thread."""
        missing = []
        total = len(self.media_rows) + len(self.sync_jobs)
        for index, (media_id, path, file_size) in enumerate(self.media_rows):
            if self._cancelled:
                break
            try:
                exists = os.path.exists(path)
            except OSError:
                exists = False
            if not exists:
                missing.append({
                    'id': media_id,
                    'original_path': path,
                    'filename': os.path.basename(path),
                    'file_size': file_size
                })
            self.progress.emit(index + 1, total)

        for index, job in enumerate(self.sync_jobs):
            if self._cancelled:
                break
            try:
                scan_folders(job, missing, self.folder_scan, self.was_cancelled)
            except Exception as e:
                logger.error(f"Error looking for new files: {e}")
            self.progress.emit(len(self.media_rows) + index + 1, total)
        self.finished.emit(missing)


class FileSearchWorker(QThread):
    """Worker thread for searching files in the filesystem."""
    file_found = pyqtSignal(int, list)  # media_id, matches
    progress = pyqtSignal(int, int)  # current, total
    finished = pyqtSignal()

    def __init__(self, missing_files, search_dir):
        super().__init__()
        self.missing_files = missing_files  # List of dicts with id, filename, file_size
        self.search_dir = search_dir
        self._cancelled = False

    def cancel(self):
        """Cancel the operation."""
        self._cancelled = True

    def run(self):
        """Search for files in background thread."""
        total = len(self.missing_files)

        for index, media in enumerate(self.missing_files):
            if self._cancelled:
                break

            matches = []
            target_name = media['filename']
            target_size = media['file_size']

            # Recursive search
            try:
                for root, _, files in os.walk(self.search_dir):
                    if self._cancelled:
                        break

                    for file in files:
                        if file == target_name:
                            full_path = os.path.join(root, file)
                            try:
                                if os.path.getsize(full_path) == target_size:
                                    matches.append(full_path)
                            except OSError:
                                continue

                # Emit result
                self.file_found.emit(media['id'], matches)
            except Exception as e:
                logger.error(f"Error searching for {target_name}: {e}")
                self.file_found.emit(media['id'], [])

            # Emit progress
            self.progress.emit(index + 1, total)

        self.finished.emit()


class AlbumExportWorker(QThread):
    """Worker thread for exporting albums."""
    progress = pyqtSignal(str)  # status message
    finished = pyqtSignal(bool, str)  # success, message

    def __init__(self, db_path, album_id, file_path):
        super().__init__()
        self.db_path = db_path
        self.album_id = album_id
        self.file_path = file_path

    def run(self):
        """Export album in background thread."""
        # Create a new database connection for this thread
        db = Database(self.db_path)
        try:
            self.progress.emit("Exporting album data...")
            export_album(db, self.album_id, self.file_path)
            self.finished.emit(True, "Album exported successfully.")
        except Exception as e:
            logger.error(f"Error exporting album: {e}")
            self.finished.emit(False, f"Export failed: {str(e)}")
        finally:
            db.close()


class AlbumImportWorker(QThread):
    """Worker thread for importing albums."""
    progress = pyqtSignal(str)  # status message
    finished = pyqtSignal(bool, str)  # success, message

    def __init__(self, db_path, file_path, new_name):
        super().__init__()
        self.db_path = db_path
        self.file_path = file_path
        self.new_name = new_name

    def run(self):
        """Import album in background thread."""
        # Create a new database connection for this thread
        db = Database(self.db_path)
        try:
            self.progress.emit("Reading backup file...")
            success, message = import_album(db, self.file_path, self.new_name)
            self.finished.emit(success, message)
        except Exception as e:
            logger.error(f"Error importing album: {e}")
            self.finished.emit(False, f"Import failed: {str(e)}")
        finally:
            db.close()


class VoteDeleteWorker(QThread):
    """Worker thread for deleting votes and rebuilding the affected albums' ratings."""

    def __init__(self, vote_ids, db_path=None):
        super().__init__()
        self.vote_ids = list(vote_ids)
        self.db_path = db_path or get_database_path()
        self.error = ""  # set before finished is emitted; empty on success

    def run(self):
        try:
            db = Database(self.db_path)
            try:
                db.delete_votes(self.vote_ids)
            finally:
                db.close()
        except Exception as e:
            logger.error(f"Error deleting votes: {e}")
            self.error = str(e) or type(e).__name__


class VoteEditWorker(QThread):
    """Worker thread for changing a vote and rebuilding its album's ratings."""

    def __init__(self, vote_id, winner_id, weight, db_path=None):
        super().__init__()
        self.vote_id = vote_id
        self.winner_id = winner_id
        self.weight = weight
        self.db_path = db_path or get_database_path()
        self.error = ""  # set before finished is emitted; empty on success

    def run(self):
        try:
            db = Database(self.db_path)
            try:
                db.edit_vote(self.vote_id, self.winner_id, self.weight)
            finally:
                db.close()
        except Exception as e:
            logger.error(f"Error editing vote {self.vote_id}: {e}")
            self.error = str(e) or type(e).__name__


class MediaDeleteWorker(QThread):
    """Worker thread for deleting multiple media files."""
    file_deleted = pyqtSignal(int, bool, str)  # media_id, success, error_message
    progress = pyqtSignal(int, int)  # current, total
    finished = pyqtSignal(int, int)  # success_count, error_count

    def __init__(self, media_items, delete_from_disk, db_path=None, attempts=BATCH_ATTEMPTS):
        """
        Initialize the worker.
        
        Args:
            media_items: List of tuples (media_id, file_path)
            delete_from_disk: Whether to delete files from disk
            db_path: Path to database (optional)
            attempts: Disk-delete attempts per file. Batches use BATCH_ATTEMPTS
                so one locked file cannot stall the run; a single delete can
                afford the default retries (the UI thread keeps processing
                events meanwhile, so released handles still close).
        """
        super().__init__()
        self.media_items = media_items
        self.delete_from_disk = delete_from_disk
        self.db_path = db_path or get_database_path()
        self.attempts = attempts
        self._cancelled = False

    def cancel(self):
        """Cancel the operation."""
        self._cancelled = True

    def run(self):
        """Delete media items in background thread."""
        success_count = 0
        error_count = 0
        total = len(self.media_items)

        # Create a new database connection for this thread
        db = Database(self.db_path)

        try:
            touched_albums = set()
            for index, (media_id, file_path) in enumerate(self.media_items):
                if self._cancelled:
                    break

                error_message = None
                success = False

                try:
                    if self.delete_from_disk and file_path:
                        ok, disk_error = delete_file(
                            file_path, pump_events=False, attempts=self.attempts
                        )
                        if not ok:
                            error_message = disk_error or "File still exists after delete"
                            error_count += 1
                            logger.error(f"Error deleting file {file_path}: {error_message}")
                            self.file_deleted.emit(media_id, False, error_message)
                            self.progress.emit(index + 1, total)
                            continue

                    album_id = db.get_media_album_id(media_id)
                    deleted_path = db.delete_media(media_id, recalculate=False)
                    if deleted_path is None and db.get_media_path(media_id):
                        raise RuntimeError("Database record could not be removed")
                    if album_id is not None:
                        touched_albums.add(album_id)
                    success = True
                    success_count += 1
                except Exception as e:
                    error_message = str(e)
                    error_count += 1
                    logger.error(f"Error deleting media {media_id}: {e}")

                # Emit result
                self.file_deleted.emit(media_id, success, error_message or "")

                # Emit progress
                self.progress.emit(index + 1, total)

            # Recalculate the affected albums once after all deletions
            if touched_albums:
                try:
                    db._recalculate_ratings(touched_albums)
                except Exception as e:
                    logger.error(f"Error recalculating ratings: {e}")

        finally:
            db.close()
            self.finished.emit(success_count, error_count)

