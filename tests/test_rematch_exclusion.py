"""Rematch avoidance must exclude exactly the opponents already faced, and stay fast."""
import random

import pytest

from db.database import Database


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _album(database, name, n):
    album_id = database.create_album(name, "glicko2")
    database.cursor.executemany(
        "INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
        [(f"/{name}/{i}.jpg", album_id) for i in range(n)])
    return album_id, [r[0] for r in database.cursor.execute(
        "SELECT id FROM media WHERE album_id = ? ORDER BY id", (album_id,))]


def test_excludes_exactly_the_items_already_faced(db):
    rng = random.Random(3)
    album_id, ids = _album(db, "a", 40)
    votes = [tuple(rng.sample(ids, 2)) for _ in range(300)]
    db.cursor.executemany(
        "INSERT INTO votes (winner_id, loser_id, album_id) VALUES (?, ?, ?)",
        [(w, l, album_id) for w, l in votes])
    for item in ids:
        faced = {w if l == item else l for w, l in votes if item in (w, l)}
        db.cursor.execute(
            "SELECT id FROM media WHERE album_id = ? " + db._rematch_exclusion_sql(item),
            (album_id, album_id, item, album_id, item))
        assert {r[0] for r in db.cursor.fetchall()} == set(ids) - faced


def test_votes_are_not_rescanned_for_every_candidate(db):
    album_id, ids = _album(db, "a", 3)
    plan = " ".join(r[3] for r in db.cursor.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM media WHERE album_id = ? "
        + db._rematch_exclusion_sql(ids[0]),
        (album_id, album_id, ids[0], album_id, ids[0])))
    assert "LIST SUBQUERY" in plan and "CORRELATED" not in plan
