"""Exporting and importing an album keeps its rating system."""
import sqlite3

import pytest

from core.album_io import export_album, import_album
from db.database import Database


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _round_trip(db, tmp_path, system, votes, old_backup=False):
    """Export an album and import it as a copy; returns (original ID, copy ID)."""
    album_id = db.create_album("album", system)
    db.cursor.executemany("INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
                          [(f"/x/{i}.jpg", album_id) for i in range(4)])
    db.conn.commit()
    ids = [r[0] for r in db.cursor.execute("SELECT id FROM media WHERE album_id = ?", (album_id,))]
    for winner, loser in votes:
        db.update_ratings(ids[winner], ids[loser], album_id)

    backup = str(tmp_path / "backup.db")
    export_album(db, album_id, backup)
    if old_backup:
        conn = sqlite3.connect(backup)
        conn.execute("ALTER TABLE albums DROP COLUMN rating_system")
        conn.commit()
        conn.close()
    assert import_album(db, backup, "copy") == (True, "Album imported successfully.")
    copy_id = db.cursor.execute("SELECT id FROM albums WHERE name = 'copy'").fetchone()[0]
    return album_id, copy_id


def _ratings(db, album_id):
    return db.cursor.execute(
        "SELECT path, rating, glicko_phi, glicko_sigma, votes FROM media WHERE album_id = ? ORDER BY path",
        (album_id,)).fetchall()


@pytest.mark.parametrize("old_backup", [False, True])
@pytest.mark.parametrize("system", ["glicko2", "elo"])
def test_rating_system_survives(db, tmp_path, system, old_backup):
    # Item 3 has no votes, so its phi is untouched in both systems
    album_id, copy_id = _round_trip(db, tmp_path, system, [(0, 1), (1, 2), (0, 2)], old_backup)
    assert db.get_album_rating_system(copy_id) == system
    # Rebuilding the copy's ratings gives the original's, so it keeps behaving the same
    db._recalculate_ratings([copy_id])
    assert _ratings(db, copy_id) == _ratings(db, album_id)


def test_new_backup_without_votes_keeps_elo(db, tmp_path):
    assert db.get_album_rating_system(_round_trip(db, tmp_path, "elo", [])[1]) == "elo"


def test_old_backup_without_votes_uses_the_default(db, tmp_path):
    copy_id = _round_trip(db, tmp_path, "elo", [], old_backup=True)[1]
    assert db.get_album_rating_system(copy_id) == "glicko2"
