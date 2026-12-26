# db/database.py
import logging
import os
import random
import sqlite3
from pathlib import Path
from typing import Iterable, List, Tuple, Optional

from core.path_key import is_inside
from core.reliability_calculator import ReliabilityCalculator

logger = logging.getLogger(__name__)

# Consistency probes: now and then re-ask a pair that was already voted on, to
# measure how often the voter repeats their answer (docs/noisy_voters_and_cycles.md §5.5).
PROBE_RATE = 0.05        # share of served pairs
PROBE_MIN_GAP = 20       # skip the newest votes, which the voter may still remember
PROBE_MIN_WINDOW = 50    # look back over max(this, album size) votes

# Once an item has met everyone, close opponents are asked again: repeats help
# to order them. No opponent may get further ahead of the least-met one than this.
MAX_EXTRA_MEETINGS = 5

# Change this when the fit changes, so that stored ranking scores are redone.
BT_FIT_VERSION = "2"


def get_database_path():
    """Determine a writable path for the database."""
    if os.name == "nt":  # Windows
        db_dir = Path(os.getenv("LOCALAPPDATA")) / "KuraApp"
    else:  # Linux/macOS
        db_dir = Path.home() / ".kuraapp"

    db_dir.mkdir(parents=True, exist_ok=True)
    return str(db_dir / "media_ratings.db")

def load_album_votes(cursor: sqlite3.Cursor, album_id: int) -> Tuple[list, tuple, tuple, tuple]:
    """
    Read an album's votes for a Bradley-Terry fit.

    Returns:
        media rows (id, bt_score), then winner indices into those rows, loser
        indices and weights, oldest vote first
    """
    cursor.execute("SELECT id, bt_score FROM media WHERE album_id = ? ORDER BY id", (album_id,))
    media = cursor.fetchall()
    index = {media_id: k for k, (media_id, _) in enumerate(media)}
    cursor.execute(
        "SELECT winner_id, loser_id, weight FROM votes WHERE album_id = ? ORDER BY id", (album_id,)
    )
    votes = [
        (index[winner], index[loser], weight)
        for winner, loser, weight in cursor.fetchall()
        if winner in index and loser in index and winner != loser
    ]
    winners, losers, weights = zip(*votes) if votes else ((), (), ())
    return media, winners, losers, weights


class Database:
    def __init__(self, db_path: str = None):
        """
        Initialize database connection and create tables if they don't exist.

        Args:
            db_path: Path to the SQLite database file (optional)
        """
        self.db_path = db_path or get_database_path()
        self.conn = sqlite3.connect(self.db_path)
        self.cursor = self.conn.cursor()
        self._create_tables()
        self._update_schema()
        self._create_indices()
        self._ensure_default_album()

        self.last_pairs = {}

    def _create_indices(self):
        """Create indices for efficient sorting and filtering."""
        indices = [
            "CREATE INDEX IF NOT EXISTS idx_media_rating ON media (rating)",
            "CREATE INDEX IF NOT EXISTS idx_media_bt_score ON media (album_id, bt_score)",
            "CREATE INDEX IF NOT EXISTS idx_media_votes ON media (votes)",
            "CREATE INDEX IF NOT EXISTS idx_media_path ON media (path)",  # For filename sorting
            "CREATE INDEX IF NOT EXISTS idx_media_file_size ON media (file_size)",
            "CREATE INDEX IF NOT EXISTS idx_media_type ON media (type)",  # Already existed
            "CREATE INDEX IF NOT EXISTS idx_media_album ON media (album_id)",  # For album filtering
            "CREATE INDEX IF NOT EXISTS idx_media_glicko_phi ON media (glicko_phi)",
            "CREATE INDEX IF NOT EXISTS idx_votes_album ON votes (album_id)",
            "CREATE INDEX IF NOT EXISTS idx_votes_winner ON votes (winner_id)",
            "CREATE INDEX IF NOT EXISTS idx_votes_loser ON votes (loser_id)",
            "CREATE INDEX IF NOT EXISTS idx_votes_pair ON votes (album_id, winner_id, loser_id)",
            "CREATE INDEX IF NOT EXISTS idx_media_created_at ON media (created_at)",
            "CREATE INDEX IF NOT EXISTS idx_media_modified_at ON media (modified_at)"
        ]

        for index in indices:
            self.cursor.execute(index)
        self.conn.commit()

    def _update_schema(self):
        """Check and update the database schema if necessary."""
        try:
            # Check for 'created_at' column in 'media' table
            self.cursor.execute("PRAGMA table_info(media)")
            columns = [info[1] for info in self.cursor.fetchall()]
            
            if 'created_at' not in columns:
                logger.info("Adding 'created_at' column to 'media' table.")
                # Add column without default first
                self.cursor.execute("ALTER TABLE media ADD COLUMN created_at DATETIME")
                # Update existing rows with current timestamp
                self.cursor.execute("UPDATE media SET created_at = datetime('now') WHERE created_at IS NULL")
                self.conn.commit()
            
            if 'modified_at' not in columns:
                logger.info("Adding 'modified_at' column to 'media' table.")
                self.cursor.execute("ALTER TABLE media ADD COLUMN modified_at DATETIME")
                self.conn.commit()

            # Bradley-Terry ranking score, derived from the votes table.
            # NULL until the album is first ranked (see refresh_bt_scores).
            if 'bt_score' not in columns:
                logger.info("Adding 'bt_score' column to 'media' table.")
                self.cursor.execute("ALTER TABLE media ADD COLUMN bt_score REAL")
                self.conn.commit()

            self.cursor.execute("PRAGMA table_info(albums)")
            if 'bt_signature' not in [info[1] for info in self.cursor.fetchall()]:
                logger.info("Adding 'bt_signature' column to 'albums' table.")
                self.cursor.execute("ALTER TABLE albums ADD COLUMN bt_signature TEXT")
                self.conn.commit()

            self.cursor.execute("PRAGMA table_info(votes)")
            if 'weight' not in [info[1] for info in self.cursor.fetchall()]:
                logger.info("Adding 'weight' column to 'votes' table.")
                self.cursor.execute("ALTER TABLE votes ADD COLUMN weight INTEGER NOT NULL DEFAULT 1")
                self.conn.commit()

        except sqlite3.Error as e:
            logger.error(f"Error updating schema: {e}")
            # Depending on the severity, you might want to raise the exception
            # or handle it more gracefully, e.g., by notifying the user.
            raise # Re-raise the exception to halt initialization if schema update fails

    def _create_tables(self):
        """Create necessary database tables if they don't exist."""
        # Albums table
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS albums (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                total_media INTEGER DEFAULT 0,
                rating_system TEXT DEFAULT 'glicko2'
            )
        """)

        # Media table with album support
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL,
                rating REAL DEFAULT 1200,
                glicko_phi REAL DEFAULT 350,
                glicko_sigma REAL DEFAULT 0.06,
                votes INTEGER DEFAULT 0,
                type TEXT NOT NULL,
                album_id INTEGER NOT NULL,
                file_size INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                modified_at DATETIME,
                FOREIGN KEY (album_id) REFERENCES albums (id),
                UNIQUE(path, album_id)
            )
        """)

        # Create an index on the type column for faster filtering
        self.cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_media_type ON media (type)
        """)

        # Votes history table
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS votes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                winner_id INTEGER NOT NULL,
                loser_id INTEGER NOT NULL,
                album_id INTEGER NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                weight INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (winner_id) REFERENCES media (id),
                FOREIGN KEY (loser_id) REFERENCES media (id),
                FOREIGN KEY (album_id) REFERENCES albums (id)
            )
        """)

        # Folders that are checked for new files
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS album_folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                album_id INTEGER NOT NULL,
                path TEXT NOT NULL,
                recursive INTEGER NOT NULL DEFAULT 1,
                media_types TEXT NOT NULL DEFAULT 'image,gif,video',
                auto_add INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (album_id) REFERENCES albums (id),
                UNIQUE(album_id, path)
            )
        """)

        # Files in those folders that the user does not want in the album
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS ignored_files (
                album_id INTEGER NOT NULL,
                path TEXT NOT NULL,
                PRIMARY KEY (album_id, path),
                FOREIGN KEY (album_id) REFERENCES albums (id)
            )
        """)

        self.conn.commit()

    def _ensure_default_album(self):
        """Ensure default album exists"""
        self.cursor.execute("""
            INSERT OR IGNORE INTO albums (id, name) VALUES (1, 'Default')
        """)
        self.conn.commit()

    def create_album(self, name: str, rating_system: str = "glicko2") -> int:
        try:
            self.cursor.execute(
                "INSERT INTO albums (name, rating_system) VALUES (?, ?)",
                (name, rating_system)
            )
            self.conn.commit()
            return self.cursor.lastrowid
        except sqlite3.IntegrityError:
            return None

    def rename_album(self, album_id: int, new_name: str) -> bool:
        """Rename an album."""
        if album_id == 1:  # Default album can't be renamed
            return False
        try:
            self.cursor.execute("UPDATE albums SET name = ? WHERE id = ?", (new_name, album_id))
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def delete_album(self, album_id: int) -> bool:
        """Delete an album and all its media. If deleting the default album (id=1), creates a new one."""
        try:
            was_default = album_id == 1

            self.conn.execute("BEGIN")

            # Delete all votes involving media from this album
            self.cursor.execute("""
                DELETE FROM votes WHERE winner_id IN 
                (SELECT id FROM media WHERE album_id = ?)
                OR loser_id IN (SELECT id FROM media WHERE album_id = ?)
            """, (album_id, album_id))

            # Delete all media in the album
            self.cursor.execute("DELETE FROM media WHERE album_id = ?", (album_id,))

            self.cursor.execute("DELETE FROM album_folders WHERE album_id = ?", (album_id,))
            self.cursor.execute("DELETE FROM ignored_files WHERE album_id = ?", (album_id,))

            # Delete the album
            self.cursor.execute("DELETE FROM albums WHERE id = ?", (album_id,))

            # If we just deleted the default album, create a new one
            if was_default:
                self.cursor.execute("""
                    INSERT INTO albums (id, name, created_at)
                    VALUES (1, 'Default', datetime('now'))
                """)

            self.conn.commit()
            return True

        except Exception as e:
            self.conn.rollback()
            logger.warning(f"Error deleting album: {e}")
            return False

    def get_albums(self) -> List[tuple]:
        """Get all albums."""
        self.cursor.execute("SELECT id, name FROM albums ORDER BY id")
        return self.cursor.fetchall()

    def add_media(self, file_path: str, media_type: str, album_id: int) -> bool:
        """
        Add a new media file to the database.

        Args:
            file_path: Path to the media file
            media_type: Type of media (image, gif, video)
            album_id: ID of the album to add the media to

        Returns:
            bool: True if media was added successfully, False if it already exists
        """
        try:
            # Normalize the path to handle different path formats
            normalized_path = str(Path(file_path).resolve())

            # Get the file size
            file_size = os.path.getsize(normalized_path)
            # Get the file modification time
            modified_time = os.path.getmtime(normalized_path)

            ext = Path(file_path).suffix.lower()
            if ext in ['.jpg', '.jpeg', '.png', '.webp']:
                media_type = 'image'
            elif ext == '.gif':
                media_type = 'gif'
            elif ext in ['.mp4', '.avi', '.m4v', '.wmv', '.mov', '.mkv', '.webm']:
                media_type = 'video'

            # Check if the file already exists in the database
            self.cursor.execute(
                "SELECT id FROM media WHERE path = ? AND album_id = ?",
                (normalized_path, album_id)
            )
            if self.cursor.fetchone():
                return False

            self.cursor.execute(
                "INSERT INTO media (path, type, album_id, file_size, modified_at) VALUES (?, ?, ?, ?, ?)",
                (normalized_path, media_type, album_id, file_size, modified_time)
            )

            # Adding a file again takes back an earlier decision to leave it out
            self.cursor.execute(
                "DELETE FROM ignored_files WHERE album_id = ? AND path = ?",
                (album_id, normalized_path)
            )

            # Increment total_media for the album
            self.cursor.execute(
                "UPDATE albums SET total_media = total_media + 1 WHERE id = ?",
                (album_id,)
            )
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def get_album_folders(self, album_id: int) -> List[dict]:
        """Get the folders an album is kept in sync with."""
        self.cursor.execute(
            """SELECT id, path, recursive, media_types, auto_add FROM album_folders
            WHERE album_id = ? ORDER BY path""",
            (album_id,)
        )
        return [
            {
                'id': folder_id,
                'path': path,
                'recursive': bool(recursive),
                'media_types': [t for t in media_types.split(",") if t],
                'auto_add': bool(auto_add),
            }
            for folder_id, path, recursive, media_types, auto_add in self.cursor.fetchall()
        ]

    def save_album_folder(self, album_id: int, path: str, recursive: bool,
                          media_types: Iterable[str], auto_add: bool):
        """Keep an album in sync with a folder, or change how it is done."""
        self.cursor.execute(
            """INSERT INTO album_folders (album_id, path, recursive, media_types, auto_add)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (album_id, path) DO UPDATE SET recursive = excluded.recursive,
                media_types = excluded.media_types, auto_add = excluded.auto_add""",
            (album_id, str(Path(path).resolve()), int(recursive), ",".join(media_types), int(auto_add))
        )
        self.conn.commit()

    def remove_album_folder(self, folder_id: int):
        """Stop syncing an album with a folder. The album keeps its media."""
        self.cursor.execute("DELETE FROM album_folders WHERE id = ?", (folder_id,))
        self.conn.commit()

    def ignore_files(self, album_id: int, paths: Iterable[str]):
        """Stop offering files from synced folders for an album."""
        self._insert_ignored(album_id, paths)
        self.conn.commit()

    def _insert_ignored(self, album_id: int, paths: Iterable[str]):
        self.cursor.executemany(
            "INSERT OR IGNORE INTO ignored_files (album_id, path) VALUES (?, ?)",
            [(album_id, path) for path in paths]
        )

    def get_ignored_files(self, album_id: int) -> List[str]:
        self.cursor.execute("SELECT path FROM ignored_files WHERE album_id = ?", (album_id,))
        return [row[0] for row in self.cursor.fetchall()]

    def clear_ignored_files(self, album_id: int):
        """Offer all ignored files of an album again."""
        self.cursor.execute("DELETE FROM ignored_files WHERE album_id = ?", (album_id,))
        self.conn.commit()

    def _ignore_removed(self, album_id: int, paths: Iterable[str]):
        """
        Keep files removed from an album from coming back with the next sync.

        Files that no longer exist are not ignored, so a later file with the
        same name is still offered. Does not commit.
        """
        paths = [path for path in paths if path]
        for folder in self.get_album_folders(album_id):
            inside = [path for path in paths if is_inside(path, folder['path'])]
            # Checking the folder first avoids a slow check per file on a lost drive
            if inside and os.path.isdir(folder['path']):
                self._insert_ignored(album_id, [path for path in inside if os.path.exists(path)])

    def get_folder_sync_jobs(self, album_id: Optional[int] = None) -> List[dict]:
        """
        Get what is needed to look for new files, per album with synced folders.

        Args:
            album_id: Album to check, or None for all albums
        """
        self.cursor.execute(
            """SELECT id, name FROM albums
            WHERE id IN (SELECT album_id FROM album_folders) AND (? IS NULL OR id = ?)
            ORDER BY id""",
            (album_id, album_id)
        )
        return [
            {
                'album_id': found_id,
                'album_name': name,
                'folders': self.get_album_folders(found_id),
                'media': self.get_media_paths_for_scan(found_id),
                'ignored': self.get_ignored_files(found_id),
            }
            for found_id, name in self.cursor.fetchall()
        ]

    def _recalculate_ratings(self, album_ids: Optional[Iterable[int]] = None):
        """
        Replay the vote history to rebuild ratings.

        Args:
            album_ids: Albums to rebuild. None rebuilds every album; callers
                that know which albums changed should pass them, because a
                replay costs time proportional to each album's vote count.
        """
        if album_ids is None:
            album_ids = [album[0] for album in self.get_albums()]
        for album_id in sorted(set(album_ids)):
            rating_system = self.get_album_rating_system(album_id)

            if rating_system == "elo":
                self._recalculate_elo(album_id)
            else:
                self._recalculate_glicko2(album_id)

    def get_album_rating_system(self, album_id: int) -> str:
        """Get the rating system used by an album"""
        self.cursor.execute("SELECT rating_system FROM albums WHERE id = ?", (album_id,))
        result = self.cursor.fetchone()
        return result[0] if result else "glicko2"

    def _recalculate_elo(self, album_id: int):

        from core.elo import Rating

        # Reset ratings for this album only
        self.cursor.execute(
            "UPDATE media SET rating = 1200, votes = 0 WHERE album_id = ?", (album_id,)
        )

        media_count = self.get_total_media_count(album_id)

        self.cursor.execute("""
            SELECT winner_id, loser_id, weight
            FROM votes
            WHERE album_id = ?
            ORDER BY timestamp ASC, id ASC
        """, (album_id,))
        votes = self.cursor.fetchall()

        ratings = {row[0]: 1200 for row in
                   self.cursor.execute("SELECT id FROM media WHERE album_id = ?", (album_id,))}
        vote_counts = dict.fromkeys(ratings, 0)

        # Process each vote with historical context
        for idx, (winner_id, loser_id, weight) in enumerate(votes):
            if winner_id not in ratings or loser_id not in ratings:
                continue

            v = idx + 1
            reliability = ReliabilityCalculator.calculate_reliability(
                media_count, v, rating_system="elo"
            )
            k_factor = (32 if reliability < 85 else 16) * weight

            rating = Rating(
                ratings[winner_id],
                ratings[loser_id],
                Rating.WIN,
                Rating.LOST,
                k_factor
            )
            new_ratings = rating.get_new_ratings()
            ratings[winner_id] = new_ratings['a']
            ratings[loser_id] = new_ratings['b']
            vote_counts[winner_id] += 1
            vote_counts[loser_id] += 1

        # Write final ratings and vote counts in one pass
        self.cursor.executemany(
            "UPDATE media SET rating = ?, votes = ? WHERE id = ?",
            [(rating, vote_counts[media_id], media_id) for media_id, rating in ratings.items()]
        )

        self.conn.commit()

    def _recalculate_glicko2(self, album_id: int):
        from core.glicko2 import Glicko2Rating

        # Reset all Glicko2 parameters and vote counts for this album
        self.cursor.execute("""
            UPDATE media 
            SET rating = 1200,
                glicko_phi = 350,
                glicko_sigma = 0.06,
                votes = 0
            WHERE album_id = ?
        """, (album_id,))

        # Get all media IDs in this album
        media = {}
        vote_counts = {}
        self.cursor.execute("SELECT id FROM media WHERE album_id = ?", (album_id,))
        for (media_id,) in self.cursor.fetchall():
            media[media_id] = (1200.0, 350.0, 0.06)  # (mu, phi, sigma)
            vote_counts[media_id] = 0

        # Process votes in chronological order
        self.cursor.execute("""
            SELECT winner_id, loser_id, weight
            FROM votes
            WHERE album_id = ?
            ORDER BY timestamp ASC, id ASC
        """, (album_id,))

        for winner_id, loser_id, weight in self.cursor.fetchall():
            if winner_id not in media or loser_id not in media:
                continue

            # A weighted vote repeats the update, matching update_ratings
            for _ in range(weight):
                # Get current parameters
                w_mu, w_phi, w_sigma = media[winner_id]
                l_mu, l_phi, l_sigma = media[loser_id]

                # Calculate updates
                gr = Glicko2Rating(
                    w_mu, w_phi, w_sigma,
                    l_mu, l_phi, l_sigma,
                    1.0, 0.0  # Winner gets 1.0, loser 0.0
                )
                new_ratings = gr.get_new_ratings()

                # Update in-memory state
                media[winner_id] = (
                    new_ratings['a']['mu'],
                    new_ratings['a']['phi'],
                    new_ratings['a']['sigma']
                )
                media[loser_id] = (
                    new_ratings['b']['mu'],
                    new_ratings['b']['phi'],
                    new_ratings['b']['sigma']
                )
            vote_counts[winner_id] += 1
            vote_counts[loser_id] += 1

        # Save final ratings and recomputed vote counts
        for media_id, (mu, phi, sigma) in media.items():
            self.cursor.execute("""
                UPDATE media SET
                    rating = ?,
                    glicko_phi = ?,
                    glicko_sigma = ?,
                    votes = ?
                WHERE id = ?
            """, (mu, phi, sigma, vote_counts[media_id], media_id))

        self.conn.commit()


    def get_media_album_id(self, media_id: int) -> Optional[int]:
        """Album that a media record belongs to, or None if it does not exist."""
        self.cursor.execute("SELECT album_id FROM media WHERE id = ?", (media_id,))
        row = self.cursor.fetchone()
        return row[0] if row else None

    def delete_media(self, media_id: int, recalculate: bool = True) -> Optional[str]:
        """
        Delete a media file and optionally recalculate its album's ratings.

        Args:
            media_id: ID of the media to delete
            recalculate: Whether to recalculate ratings after deletion (default: True)

        Returns:
            Optional[str]: Path of the deleted media file, or None if not found
        """
        try:
            # Start transaction
            self.conn.execute("BEGIN")
            # Get media path and album_id
            self.cursor.execute("SELECT path, album_id FROM media WHERE id = ?", (media_id,))
            result = self.cursor.fetchone()
            if not result:
                self.conn.rollback()
                return None
            media_path, album_id = result
            self._ignore_removed(album_id, [media_path])

            # Delete related votes
            self.cursor.execute("""
                DELETE FROM votes 
                WHERE winner_id = ? OR loser_id = ?
            """, (media_id, media_id))

            # Delete the media record
            self.cursor.execute("DELETE FROM media WHERE id = ?", (media_id,))

            # Rebuild ratings for the item's own album only (if requested)
            if recalculate:
                self._recalculate_ratings([album_id])

            self.cursor.execute(
                "UPDATE albums SET total_media = total_media - 1 WHERE id = ?",
                (album_id,)
            )

            # Commit transaction
            self.conn.commit()

            # Return path for file deletion
            return media_path if media_path else None

        except Exception as e:
            self.conn.rollback()
            raise e

    def update_ratings(self, winner_id: int, loser_id: int, album_id: int, weight: int = 1):
        """
        Update ratings after a vote. Handles both ELO and Glicko2 systems.

        Args:
            winner_id: Winning media ID
            loser_id: Losing media ID
            album_id: Album containing the pair
            weight: Conviction strength (1 = normal vote, 2 = double vote).
                    Applies a stronger rating update but records a single vote edge.
        """
        weight = max(1, int(weight))
        try:
            self.conn.execute("BEGIN")

            # Get rating system from album
            rating_system = self.get_album_rating_system(album_id)

            if rating_system == "elo":
                # ELO SYSTEM ======================================================
                # Get current ratings
                self.cursor.execute("SELECT rating FROM media WHERE id = ?", (winner_id,))
                winner_rating = self.cursor.fetchone()[0]
                self.cursor.execute("SELECT rating FROM media WHERE id = ?", (loser_id,))
                loser_rating = self.cursor.fetchone()[0]

                # Calculate ELO updates
                from core.elo import Rating
                n = self.get_total_media_count(album_id)
                v = self.get_total_votes(album_id)
                mean_phi = None
                reliability = ReliabilityCalculator.calculate_reliability(
                    n, v + 1, rating_system=rating_system, mean_phi=mean_phi
                )
                k_factor = (32 if reliability < 85 else 16) * weight

                elo = Rating(winner_rating, loser_rating,
                             Rating.WIN, Rating.LOST, k_factor)
                new_ratings = elo.get_new_ratings()

                # Update winner
                self.cursor.execute("""
                    UPDATE media 
                    SET rating = ?, votes = votes + 1 
                    WHERE id = ?
                """, (new_ratings['a'], winner_id))

                # Update loser
                self.cursor.execute("""
                    UPDATE media 
                    SET rating = ?, votes = votes + 1 
                    WHERE id = ?
                """, (new_ratings['b'], loser_id))

            else:
                # GLICKO2 SYSTEM ==================================================
                from core.glicko2 import Glicko2Rating

                # Get current Glicko2 parameters for both items
                self.cursor.execute("""
                    SELECT rating, glicko_phi, glicko_sigma 
                    FROM media 
                    WHERE id IN (?, ?)
                    ORDER BY CASE WHEN id = ? THEN 1 ELSE 2 END
                """, (winner_id, loser_id, winner_id))

                winner_mu, winner_phi, winner_sigma = self.cursor.fetchone()
                loser_mu, loser_phi, loser_sigma = self.cursor.fetchone()

                # Apply a stronger update for weight>1 without inserting rematch rows
                new_a = {'mu': winner_mu, 'phi': winner_phi, 'sigma': winner_sigma}
                new_b = {'mu': loser_mu, 'phi': loser_phi, 'sigma': loser_sigma}
                for _ in range(weight):
                    gr = Glicko2Rating(
                        mu_a=new_a['mu'], phi_a=new_a['phi'], sigma_a=new_a['sigma'],
                        mu_b=new_b['mu'], phi_b=new_b['phi'], sigma_b=new_b['sigma'],
                        score_a=1.0, score_b=0.0
                    )
                    updated = gr.get_new_ratings()
                    new_a, new_b = updated['a'], updated['b']

                # Update winner
                self.cursor.execute("""
                    UPDATE media SET
                        rating = ?,
                        glicko_phi = ?,
                        glicko_sigma = ?,
                        votes = votes + 1
                    WHERE id = ?
                """, (
                    new_a['mu'],
                    new_a['phi'],
                    new_a['sigma'],
                    winner_id
                ))

                # Update loser
                self.cursor.execute("""
                    UPDATE media SET
                        rating = ?,
                        glicko_phi = ?,
                        glicko_sigma = ?,
                        votes = votes + 1
                    WHERE id = ?
                """, (
                    new_b['mu'],
                    new_b['phi'],
                    new_b['sigma'],
                    loser_id
                ))

            # Record a single vote edge (even for weighted/double votes)
            self.cursor.execute("""
                INSERT INTO votes (winner_id, loser_id, album_id, weight)
                VALUES (?, ?, ?, ?)
            """, (winner_id, loser_id, album_id, weight))

            self.conn.commit()

        except Exception as e:
            self.conn.rollback()
            logger.error(f"Error updating ratings: {str(e)}")
            raise e

    def get_total_votes(self, album_id: int) -> int:
        """Get total number of votes cast in an album."""
        self.cursor.execute("SELECT COUNT(*) FROM votes WHERE album_id = ?", (album_id,))
        return self.cursor.fetchone()[0]

    def get_total_media_count(self, active_album_id) -> int:
        """Get the total number of media items in the database."""
        self.cursor.execute("SELECT COUNT(*) FROM media WHERE album_id = ?", (active_album_id,))
        return self.cursor.fetchone()[0]

    def get_media_type_counts(self, album_id: int) -> dict:
        """Get media type counts and total size for an album."""
        self.cursor.execute("""
            SELECT 
                type,
                COUNT(*) as count,
                SUM(file_size) as total_size
            FROM media 
            WHERE album_id = ?
            GROUP BY type
        """, (album_id,))

        result = {
            'image': 0,
            'gif': 0,
            'video': 0,
            'total_size': 0
        }

        for row in self.cursor.fetchall():
            media_type = row[0]
            result[media_type] = row[1]
            result['total_size'] += row[2]

        return result

    def find_missing_media(self, album_id: Optional[int] = None) -> List[dict]:
        """
        Find media entries where the file doesn't exist.

        Args:
            album_id: If given, only check media in this album; otherwise check all albums.
        """
        rows = self.get_media_paths_for_scan(album_id)
        missing = []
        for media_id, path, file_size in rows:
            if not os.path.exists(path):
                missing.append({
                    'id': media_id,
                    'original_path': path,
                    'filename': os.path.basename(path),
                    'file_size': file_size
                })
        return missing

    def get_media_paths_for_scan(self, album_id: Optional[int] = None) -> List[tuple]:
        """Get (id, path, file_size) rows for existence checks, optionally scoped to an album."""
        if album_id is None:
            self.cursor.execute("SELECT id, path, file_size FROM media")
        else:
            self.cursor.execute(
                "SELECT id, path, file_size FROM media WHERE album_id = ?",
                (album_id,)
            )
        return self.cursor.fetchall()

    def get_media_album_names(self) -> dict:
        """Get the album name of every media item, by media ID."""
        self.cursor.execute(
            "SELECT media.id, albums.name FROM media JOIN albums ON albums.id = media.album_id"
        )
        return dict(self.cursor.fetchall())

    def get_media_path(self, media_id: int) -> Optional[str]:
        """Get the file path for a media item by its ID."""
        self.cursor.execute("SELECT path FROM media WHERE id = ?", (media_id,))
        result = self.cursor.fetchone()
        return result[0] if result else None

    def update_media_path(self, media_id: int, new_path: str) -> bool:
        """Update a media file's path, refreshing file size and modification time."""
        try:
            normalized_path = str(Path(new_path).resolve())
            try:
                file_size = os.path.getsize(normalized_path)
                modified_time = os.path.getmtime(normalized_path)
            except OSError:
                file_size = None
                modified_time = None

            if file_size is not None:
                self.cursor.execute(
                    "UPDATE media SET path = ?, file_size = ?, modified_at = ? WHERE id = ?",
                    (normalized_path, file_size, modified_time, media_id)
                )
            else:
                self.cursor.execute(
                    "UPDATE media SET path = ? WHERE id = ?",
                    (normalized_path, media_id)
                )
            self.conn.commit()
            return True
        except Exception as e:
            self.conn.rollback()  # A failed update would keep the database locked
            logger.warning(f"Error updating path: {e}")
            return False

    def delete_media_batch(self, media_ids: List[int], recalculate: bool = True) -> int:
        """
        Delete multiple media records (and their votes) in a single transaction,
        with at most one rating recalculation at the end.

        Args:
            media_ids: IDs of the media records to delete
            recalculate: Whether to recalculate ratings after deletion

        Returns:
            int: Number of media records actually deleted
        """
        if not media_ids:
            return 0
        try:
            self.conn.execute("BEGIN")

            placeholders = ",".join(["?"] * len(media_ids))
            self.cursor.execute(
                f"SELECT id, album_id, path FROM media WHERE id IN ({placeholders})",
                media_ids
            )
            rows = self.cursor.fetchall()
            if not rows:
                self.conn.rollback()
                return 0

            existing_ids = [row[0] for row in rows]
            paths_by_album = {}
            for _, album_id, path in rows:
                paths_by_album.setdefault(album_id, []).append(path)
            for album_id, paths in paths_by_album.items():
                self._ignore_removed(album_id, paths)

            existing_placeholders = ",".join(["?"] * len(existing_ids))

            self.cursor.execute(
                f"""
                DELETE FROM votes
                WHERE winner_id IN ({existing_placeholders})
                OR loser_id IN ({existing_placeholders})
                """,
                existing_ids + existing_ids
            )

            self.cursor.execute(
                f"DELETE FROM media WHERE id IN ({existing_placeholders})",
                existing_ids
            )

            # Decrement album counters by the number of deletions per album
            album_counts = {}
            for _, album_id, _ in rows:
                album_counts[album_id] = album_counts.get(album_id, 0) + 1
            for album_id, count in album_counts.items():
                self.cursor.execute(
                    "UPDATE albums SET total_media = total_media - ? WHERE id = ?",
                    (count, album_id)
                )

            if recalculate:
                self._recalculate_ratings(album_counts.keys())

            self.conn.commit()
            return len(existing_ids)

        except Exception as e:
            self.conn.rollback()
            raise e

    def get_albums_page(self, page: int, per_page: int, sort_by: str = "name", sort_order: str = "ASC") -> Tuple[
        List[tuple], int]:
        valid_columns = {"id", "name", "total_media", "rating_system", "created_at"}
        sort_by = sort_by if sort_by in valid_columns else "name"
        sort_order = sort_order.upper() if sort_order.upper() in ("ASC", "DESC") else "ASC"

        offset = (page - 1) * per_page
        query = f"""
            SELECT id, name, total_media, created_at, rating_system
            FROM albums
            ORDER BY {sort_by} {sort_order}
            LIMIT ? OFFSET ?
        """
        self.cursor.execute(query, (per_page, offset))
        albums = self.cursor.fetchall()

        self.cursor.execute("SELECT COUNT(*) FROM albums")
        total = self.cursor.fetchone()[0]
        return albums, total

    def _bt_signature(self, album_id: int) -> str:
        """
        Identify the votes and items an album's BT scores were fitted to.

        IDs are AUTOINCREMENT, so any added or deleted vote or item changes a
        count or a maximum ID. Editing a vote in place changes neither, so
        edit_vote clears the stored signature instead.
        """
        parts = [f"v{BT_FIT_VERSION}"]
        for table in ("votes", "media"):
            self.cursor.execute(
                f"SELECT COUNT(*), COALESCE(MAX(id), 0) FROM {table} WHERE album_id = ?", (album_id,)
            )
            parts.extend(self.cursor.fetchone())
        return ":".join(str(part) for part in parts)

    def refresh_bt_scores(self, album_id: int) -> bool:
        """
        Refit an album's Bradley-Terry scores if its votes or items changed.

        Elo/Glicko ratings are untouched: they keep steering pair selection.

        Returns:
            bool: True if the scores were refitted, False if already current
                or if another connection is writing (retried on the next call)
        """
        signature = self._bt_signature(album_id)
        self.cursor.execute("SELECT bt_signature FROM albums WHERE id = ?", (album_id,))
        row = self.cursor.fetchone()
        if row is None or row[0] == signature:
            return False

        from core import bradley_terry

        media, winners, losers, weights = load_album_votes(self.cursor, album_id)

        # Start from the previous scores: a few new votes then converge quickly
        previous = [bradley_terry.RATING_CENTER if score is None else score for _, score in media]
        scores = bradley_terry.to_rating(bradley_terry.fit(
            winners, losers, len(media), weights=weights,
            initial=bradley_terry.from_rating(previous),
        ))

        # Viewing the ranking must not hang or fail while a background worker
        # holds the write lock, so give up quickly and keep the old scores.
        busy_timeout = self.cursor.execute("PRAGMA busy_timeout").fetchone()[0]
        self.cursor.execute("PRAGMA busy_timeout = 250")
        try:
            self.cursor.executemany(
                "UPDATE media SET bt_score = ? WHERE id = ?",
                [(float(score), media_id) for score, (media_id, _) in zip(scores, media)]
            )
            self.cursor.execute(
                "UPDATE albums SET bt_signature = ? WHERE id = ?", (signature, album_id)
            )
            self.conn.commit()
        except sqlite3.OperationalError as e:
            self.conn.rollback()
            if "locked" not in str(e):
                raise
            logger.warning(f"Ranking scores not updated, database busy: {e}")
            return False
        finally:
            self.cursor.execute(f"PRAGMA busy_timeout = {int(busy_timeout)}")
        return True

    def get_rankings_page(self, page: int, per_page: int = 50, media_type: str = "all",
                          album_id: int = 1, sort_by: str = "rating", sort_order: str = "DESC",
                          search_query: str = None) -> Tuple[List[tuple], int]:
        """
        Get a page of ranked media items with sorting and search options.

        The rating returned (and sorted by) is the Bradley-Terry score, which
        is brought up to date first if the album changed since the last fit.

        Args:
            page: Page number (1-based)
            per_page: Number of items per page
            media_type: Type of media to filter by (all, image, gif, video)
            album_id: ID of the album to filter by
            sort_by: Column to sort by (rating, votes, path, file_size)
            sort_order: Sort order (ASC or DESC)
            search_query: Search string to filter by filename
        """
        # Validate and sanitize sort parameters
        valid_sort_columns = {
            'rating': 'bt_score',
            'votes': 'votes',
            'file_name': 'path',  # Sort by path for file name
            'file_size': 'file_size',
            'created_at': 'created_at',
            'modified_at': 'modified_at'
        }
        sort_column = valid_sort_columns.get(sort_by, 'bt_score')
        sort_direction = 'DESC' if sort_order.upper() == 'DESC' else 'ASC'

        self.refresh_bt_scores(album_id)

        # Build query components
        where_clauses = ["album_id = ?"]
        params = [album_id]

        # Media type filter
        if media_type != "all":
            where_clauses.append("type = ?")
            params.append(media_type)

        # Search filter
        if search_query:
            where_clauses.append("(path LIKE ?)")
            params.append(f"%{search_query}%")

        # Combine WHERE clauses
        where_statement = " AND ".join(where_clauses) if where_clauses else "1=1"

        # Get total count
        count_query = f"""
            SELECT COUNT(*) 
            FROM media 
            WHERE {where_statement}
        """
        self.cursor.execute(count_query, params)
        total_items = self.cursor.fetchone()[0]

        # Build main query
        query = f"""
            SELECT id, path, COALESCE(bt_score, 1200), votes 
            FROM media 
            WHERE {where_statement}
            ORDER BY {sort_column} {sort_direction}, id
            LIMIT ? OFFSET ?
        """

        # Add pagination parameters
        offset = (page - 1) * per_page
        params.extend([per_page, offset])

        # Execute query
        self.cursor.execute(query, params)
        return self.cursor.fetchall(), total_items

    def get_vote_history_page(self, album_id: int, page: int, per_page: int,
                              sort_by: str = "timestamp", sort_order: str = "DESC",
                              search_query: str = None) -> Tuple[List[tuple], int]:
        """
        Get paginated vote history with sorting and filtering.

        Returns:
            rows (vote_id, timestamp, winner_path, loser_path, winner_id,
            loser_id, weight) and the total number of matching votes
        """
        valid_sort = {
            "timestamp": "v.timestamp",
            "winner": "winner_path",
            "loser": "loser_path"
        }
        sort_column = valid_sort.get(sort_by, "v.timestamp")

        base_query = """
            SELECT 
                v.id,
                v.timestamp,
                winner.path as winner_path,
                loser.path as loser_path,
                v.winner_id,
                v.loser_id,
                v.weight
            FROM votes v
            JOIN media winner ON v.winner_id = winner.id
            JOIN media loser ON v.loser_id = loser.id
            WHERE v.album_id = ?
        """
        params = [album_id]

        if search_query:
            base_query += " AND (winner.path LIKE ? OR loser.path LIKE ?)"
            params.extend([f"%{search_query}%", f"%{search_query}%"])

        # Get total count
        count_query = f"SELECT COUNT(*) FROM ({base_query})"
        self.cursor.execute(count_query, params)
        total = self.cursor.fetchone()[0]

        # Add sorting and pagination
        base_query += f" ORDER BY {sort_column} {sort_order} LIMIT ? OFFSET ?"
        offset = (page - 1) * per_page
        params.extend([per_page, offset])

        self.cursor.execute(base_query, params)
        return self.cursor.fetchall(), total

    def delete_votes(self, vote_ids: List[int]):
        """Delete multiple votes and recalculate the affected albums once"""
        vote_ids = list(vote_ids)
        try:
            self.conn.execute("BEGIN")
            album_ids = set()
            for start in range(0, len(vote_ids), 500):
                chunk = vote_ids[start:start + 500]
                placeholders = ",".join(["?"] * len(chunk))
                self.cursor.execute(
                    f"SELECT DISTINCT album_id FROM votes WHERE id IN ({placeholders})", chunk
                )
                album_ids.update(row[0] for row in self.cursor.fetchall())
            # Delete votes
            self.cursor.executemany("DELETE FROM votes WHERE id = ?", [(vid,) for vid in vote_ids])
            # Recalculate only the albums that lost votes
            self._recalculate_ratings(album_ids)
            self.conn.commit()
            return True
        except Exception as e:
            self.conn.rollback()
            raise e

    def edit_vote(self, vote_id: int, winner_id: int, weight: int):
        """
        Change a vote's winner and weight, then recalculate its album.

        The vote keeps its ID and timestamp, so it stays at its place in the
        history that ratings are replayed from.

        Args:
            winner_id: The item that should win; must be one of the vote's two items
            weight: 1 = normal vote, 2 = double vote
        """
        try:
            self.conn.execute("BEGIN")
            self.cursor.execute(
                "SELECT winner_id, loser_id, album_id FROM votes WHERE id = ?", (vote_id,)
            )
            row = self.cursor.fetchone()
            if row is None:
                raise ValueError("The vote no longer exists")
            old_winner, old_loser, album_id = row
            if winner_id not in (old_winner, old_loser):
                raise ValueError("The winner must be one of the two compared items")
            loser_id = old_loser if winner_id == old_winner else old_winner
            self.cursor.execute(
                "UPDATE votes SET winner_id = ?, loser_id = ?, weight = ? WHERE id = ?",
                (winner_id, loser_id, max(1, int(weight)), vote_id)
            )
            # Counts and IDs are unchanged, so force the next Bradley-Terry refit
            self.cursor.execute("UPDATE albums SET bt_signature = NULL WHERE id = ?", (album_id,))
            self._recalculate_ratings([album_id])
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def get_pair_for_voting(self, album_id: int = 1) -> Tuple[Optional[tuple], Optional[tuple]]:
        """
        Get a high-information voting pair.

        Primary item: high Glicko uncertainty (phi) then least-voted for Glicko
        albums; least-voted for Elo. Opponent: always rating-nearby, preferring
        uncertain / under-voted items, excluding previously compared edges when
        alternatives exist.

        About one pair in 20 is instead a repeat of an earlier one (see
        _get_probe_pair). It is drawn at random rather than counted, because
        pairs are preloaded before the current vote is stored.
        """
        media_count = self.get_total_media_count(album_id)
        if media_count < 2:
            return None, None

        if random.random() < PROBE_RATE:
            probe = self._get_probe_pair(album_id, media_count)
            if probe:
                self.last_pairs[album_id] = (probe[0][0], probe[1][0])
                return probe

        rating_system = self.get_album_rating_system(album_id)
        first_item = self._get_primary_item(album_id, rating_system)
        if not first_item:
            return None, None

        second_item = self._get_new_opponent(album_id, first_item, rating_system)
        if not second_item and rating_system != "elo":
            # The most uncertain item has met everyone. Asking about it again
            # and again would starve the others, so use the least-voted item.
            first_item = self._get_primary_item(album_id, "elo")
            second_item = self._get_new_opponent(album_id, first_item, rating_system)
        if not second_item:
            second_item = self._get_repeat_opponent(album_id, first_item)
        if not second_item:
            return None, None

        self.last_pairs[album_id] = (first_item[0], second_item[0])
        return first_item, second_item

    def _get_probe_pair(self, album_id: int, media_count: int) -> Optional[Tuple[tuple, tuple]]:
        """
        Pick an earlier pair to ask again, or None if there is no suitable one.

        Fairly recent pairs are used because they were close in rating, which
        is where voters are inconsistent. Pairs already repeated, and items
        from the previous pair, are skipped. Sides are shuffled so the answer
        cannot be repeated by position.
        """
        self.cursor.execute(
            "SELECT winner_id, loser_id FROM votes WHERE album_id = ? "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (album_id, max(PROBE_MIN_WINDOW, media_count) - PROBE_MIN_GAP, PROBE_MIN_GAP)
        )
        last_ids = set(self.last_pairs.get(album_id, ()))
        candidates = [pair for pair in self.cursor.fetchall() if not last_ids & set(pair)]
        random.shuffle(candidates)

        for pair in candidates[:20]:
            a, b = pair
            self.cursor.execute(
                # Two lookups: an OR would make SQLite scan all the album's votes
                "SELECT (SELECT COUNT(*) FROM votes WHERE album_id = ? AND winner_id = ? AND loser_id = ?)"
                " + (SELECT COUNT(*) FROM votes WHERE album_id = ? AND winner_id = ? AND loser_id = ?)",
                (album_id, a, b, album_id, b, a)
            )
            if self.cursor.fetchone()[0] != 1:
                continue
            self.cursor.execute(
                "SELECT id, path, rating, votes FROM media WHERE id IN (?, ?)", (a, b)
            )
            items = self.cursor.fetchall()
            if len(items) == 2:
                random.shuffle(items)
                return items[0], items[1]
        return None

    def get_vote_consistency(self, album_id: int) -> Tuple[int, int]:
        """
        How often the voter gave the same answer when a pair came up again.

        Derived from the vote history, so it stays correct after deletions and
        also counts repeats from small albums that ran out of new pairs. Each
        later vote on a pair is compared with the pair's first vote. A repeat
        directly after the same pair is ignored: older versions stored a double
        vote as two rows, which would look like a perfect repeat.

        Reads the whole history; do not call it on every vote.

        Returns:
            Tuple[int, int]: (repeats answered the same way, all repeats)
        """
        from core.reliability_estimator import find_repeats

        _, winners, losers, _ = load_album_votes(self.cursor, album_id)
        repeats, _, agreed = find_repeats(winners, losers)
        return agreed, len(repeats)

    def _get_primary_item(self, album_id: int, rating_system: str):
        """
        Pick the most informative under-compared item for this album.

        Items from the previous pair are skipped when anything else is left;
        in tiny albums (2 items) the exclusion is dropped so voting continues.
        """
        last_ids = list(self.last_pairs.get(album_id, ()))

        if rating_system == "elo":
            order_clause = "votes ASC, RANDOM()"
        else:
            # Prefer uncertain (high phi), then under-voted
            order_clause = "glicko_phi DESC, votes ASC, RANDOM()"

        for exclude_ids in ((last_ids, []) if last_ids else ([],)):
            exclude_clause = ""
            params = [album_id]
            if exclude_ids:
                placeholders = ",".join(["?"] * len(exclude_ids))
                exclude_clause = f"AND id NOT IN ({placeholders})"
                params += exclude_ids

            query = f"""
                SELECT id, path, rating, votes
                FROM media
                WHERE album_id = ?
                {exclude_clause}
                ORDER BY {order_clause}
                LIMIT 1
            """
            self.cursor.execute(query, params)
            result = self.cursor.fetchone()
            if result:
                return result
        return None

    def _rematch_exclusion_sql(self, first_id: int):
        """
        SQL fragment excluding media already compared with first_id in this album.
        Caller must append album_id, first_id, album_id, first_id to params (in
        that order relative to the placeholders below — see _get_new_opponent).

        Two lookups on purpose: a single one with OR makes SQLite rescan all the
        album's votes for every candidate (seconds per pair in large albums).
        """
        return """
            AND id NOT IN (
                SELECT loser_id FROM votes
                WHERE album_id = ? AND winner_id = ? AND loser_id IS NOT NULL
            )
            AND id NOT IN (
                SELECT winner_id FROM votes
                WHERE album_id = ? AND loser_id = ? AND winner_id IS NOT NULL
            )
        """

    def _get_new_opponent(self, album_id: int, first_item: tuple, rating_system: str):
        """
        Pick an informative opponent the item has not met yet: rating-nearby,
        prefer high uncertainty / low votes.

        Items from the previous pair are skipped. Returns None if that leaves
        nobody new.
        """
        exclude_ids = [i for i in self.last_pairs.get(album_id, ()) if i != first_item[0]]
        exclude_clause = ""
        if exclude_ids:
            exclude_clause = f"AND id NOT IN ({','.join('?' * len(exclude_ids))})"

        if rating_system == "elo":
            order_tiebreak = "votes ASC, RANDOM()"
        else:
            order_tiebreak = "glicko_phi DESC, votes ASC, RANDOM()"

        for max_diff in (100, 200, None):
            rating_clause = ""
            params = [first_item[0], album_id, *exclude_ids]
            if max_diff is not None:
                rating_clause = "AND ABS(rating - ?) <= ?"
                params += [first_item[2], max_diff]
            params += [album_id, first_item[0], album_id, first_item[0]]  # rematch exclusion
            params += [first_item[2]]  # ORDER BY

            self.cursor.execute(f"""
                SELECT id, path, rating, votes
                FROM media
                WHERE id != ?
                AND album_id = ?
                {exclude_clause}
                {rating_clause}
                {self._rematch_exclusion_sql(first_item[0])}
                ORDER BY ABS(rating - ?) ASC, {order_tiebreak}
                LIMIT 1
            """, params)
            result = self.cursor.fetchone()
            if result:
                return result
        return None

    def _get_repeat_opponent(self, album_id: int, first_item: tuple):
        """
        Pick an opponent for an item that has nobody new to meet: the nearest in
        rating, unless they met far more often than others (MAX_EXTRA_MEETINGS).

        Items from the previous pair are skipped when any other opponent
        exists; in tiny albums (2-3 items) they are allowed so voting continues.
        """
        first_id = first_item[0]
        self.cursor.execute("""
            SELECT m.id, m.path, m.rating, m.votes, COALESCE(met.times, 0)
            FROM media m
            LEFT JOIN (
                SELECT opponent, COUNT(*) AS times FROM (
                    SELECT loser_id AS opponent FROM votes WHERE album_id = ? AND winner_id = ?
                    UNION ALL
                    SELECT winner_id FROM votes WHERE album_id = ? AND loser_id = ?
                ) GROUP BY opponent
            ) met ON met.opponent = m.id
            WHERE m.album_id = ? AND m.id != ?
        """, (album_id, first_id, album_id, first_id, album_id, first_id))
        opponents = self.cursor.fetchall()
        last_ids = self.last_pairs.get(album_id, ())
        opponents = [o for o in opponents if o[0] not in last_ids] or opponents
        if not opponents:
            return None

        limit = min(o[4] for o in opponents) + MAX_EXTRA_MEETINGS
        random.shuffle(opponents)  # random tie-break
        return min((o for o in opponents if o[4] <= limit),
                   key=lambda o: abs(o[2] - first_item[2]))[:4]

    def close(self):
        """Close the database connection."""
        self.conn.close()