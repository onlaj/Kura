"""Pairs in albums where items have already met everyone."""
import random
from collections import Counter

import pytest

import db.database as database_module
from db.database import MAX_EXTRA_MEETINGS, Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database_module, "PROBE_RATE", 0)  # ordinary pairs only
    random.seed(1)
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _album(database, n, system):
    album_id = database.create_album("album", system)
    database.cursor.executemany(
        "INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
        [(f"/x/{i}.jpg", album_id) for i in range(n)])
    database.conn.commit()
    return album_id


def _vote(database, album_id, count):
    """Vote consistently (lower ID wins); returns how often each pair was served."""
    met = Counter()
    for _ in range(count):
        left, right = database.get_pair_for_voting(album_id)
        pair = tuple(sorted((left[0], right[0])))
        database.update_ratings(*pair, album_id)
        met[pair] += 1
    return met


@pytest.mark.parametrize("system", ["glicko2", "elo"])
@pytest.mark.parametrize("n", [5, 10])
def test_no_pair_is_repeated_far_more_than_others(db, n, system):
    album_id = _album(db, n, system)
    met = _vote(db, album_id, 30 * n)
    assert len(met) == n * (n - 1) // 2  # every pair was asked
    # The limit is per item, so pairs of different items may differ a bit more
    assert max(met.values()) <= min(met.values()) + 2 * MAX_EXTRA_MEETINGS


def test_an_item_that_met_everyone_does_not_starve_the_others(db):
    album_id = _album(db, 12, "glicko2")
    ids = [r[0] for r in db.cursor.execute("SELECT id FROM media WHERE album_id = ?", (album_id,))]
    done = ids[0]
    for other in ids[1:]:
        db.update_ratings(done, other, album_id)
    db.cursor.execute("UPDATE media SET glicko_phi = 350 WHERE id = ?", (done,))  # most uncertain
    left, right = db.get_pair_for_voting(album_id)
    assert done not in (left[0], right[0])


def test_repeat_prefers_the_nearest_opponent_until_the_limit(db):
    album_id = _album(db, 4, "elo")
    a, b, c, d = [r[0] for r in db.cursor.execute(
        "SELECT id FROM media WHERE album_id = ? ORDER BY id", (album_id,))]

    def meet(winner, loser, times):
        db.cursor.executemany("INSERT INTO votes (winner_id, loser_id, album_id) VALUES (?, ?, ?)",
                              [(winner, loser, album_id)] * times)

    for item, rating in ((a, 1200), (b, 1210), (c, 1300), (d, 1500)):
        db.cursor.execute("UPDATE media SET rating = ? WHERE id = ?", (rating, item))
    meet(a, b, 1 + MAX_EXTRA_MEETINGS)
    meet(c, a, 1)
    meet(a, d, 1)
    first = (a, "", 1200, 0)
    assert db._get_repeat_opponent(album_id, first)[0] == b
    meet(b, a, 1)  # both directions count
    assert db._get_repeat_opponent(album_id, first)[0] == c
    db.last_pairs[album_id] = (c, d)
    assert db._get_repeat_opponent(album_id, first)[0] == b
