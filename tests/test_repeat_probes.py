"""Consistency probes: occasionally re-asking earlier pairs and measuring agreement."""
import random

import pytest

import db.database as database_module
from db.database import PROBE_MIN_GAP, Database


@pytest.fixture
def db(tmp_path):
    random.seed(1)
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _album(database, n=30, system="glicko2"):
    album_id = database.create_album("album", system)
    database.cursor.executemany(
        "INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
        [(f"/x/{i}.jpg", album_id) for i in range(n)])
    database.conn.commit()
    ids = [r[0] for r in database.cursor.execute(
        "SELECT id FROM media WHERE album_id = ? ORDER BY id", (album_id,))]
    return album_id, ids


def _vote(database, album_id, count):
    """Vote on served pairs (lower ID wins); returns them as sorted ID tuples."""
    served = []
    for _ in range(count):
        left, right = database.get_pair_for_voting(album_id)
        pair = tuple(sorted((left[0], right[0])))
        database.update_ratings(pair[0], pair[1], album_id)
        served.append(pair)
    return served


def _spy_probes(database, monkeypatch):
    """Record served probes. Glicko-2 pairing can also repeat a pair on its own,
    once an item has met every other one, so counting repeats is not enough."""
    probes, original = [], database._get_probe_pair

    def spy(*args):
        probe = original(*args)
        if probe:
            probes.append(tuple(sorted((probe[0][0], probe[1][0]))))
        return probe

    monkeypatch.setattr(database, "_get_probe_pair", spy)
    return probes


@pytest.mark.parametrize("system", ["glicko2", "elo"])
def test_about_one_pair_in_twenty_is_a_probe(db, monkeypatch, system):
    album_id, _ = _album(db, n=60, system=system)
    probes = _spy_probes(db, monkeypatch)
    served = _vote(db, album_id, 800)
    assert 20 <= len(probes) <= 60  # expected ~39
    repeats = len(served) - len(set(served))
    assert repeats >= len(probes)
    assert db.get_vote_consistency(album_id) == (repeats, repeats)


def test_probe_choice(db, monkeypatch):
    album_id, _ = _album(db)
    monkeypatch.setattr(database_module, "PROBE_RATE", 0)
    served = _vote(db, album_id, 60)
    assert len(set(served)) == 60  # no repeats without probes

    allowed = set(served[-50:-PROBE_MIN_GAP])
    sides = set()
    for _ in range(200):
        left, right = db._get_probe_pair(album_id, 30)
        pair = tuple(sorted((left[0], right[0])))
        assert pair in allowed                  # neither too old nor too recent
        assert not set(pair) & set(served[-1])  # not the items just shown
        assert len(left) == len(right) == 4     # same shape as normal pairs
        sides.add(left[0] < right[0])
    assert sides == {True, False}


def test_pairs_are_probed_only_once(db, monkeypatch):
    album_id, _ = _album(db)
    monkeypatch.setattr(database_module, "PROBE_RATE", 1)
    probes = _spy_probes(db, monkeypatch)
    _vote(db, album_id, 300)
    assert len(probes) > 100
    assert len(probes) == len(set(probes))


def test_no_probe_without_enough_history(db, monkeypatch):
    album_id, _ = _album(db)
    monkeypatch.setattr(database_module, "PROBE_RATE", 1)
    served = _vote(db, album_id, PROBE_MIN_GAP)
    assert len(set(served)) == PROBE_MIN_GAP


def test_consistency_counts_agreement_with_the_first_answer(db):
    album_id, (a, b, c, *_) = _album(db)
    assert db.get_vote_consistency(album_id) == (0, 0)
    for winner, loser in [(a, b), (b, c), (a, b), (b, c), (b, a)]:
        db.update_ratings(winner, loser, album_id)
    assert db.get_vote_consistency(album_id) == (2, 3)
    newest = db.cursor.execute("SELECT MAX(id) FROM votes").fetchone()[0]
    db.delete_votes([newest])
    assert db.get_vote_consistency(album_id) == (2, 2)


def test_old_style_double_votes_are_not_repeats(db):
    album_id, (a, b, c, *_) = _album(db)
    for winner, loser in [(a, b), (a, b), (b, c)]:  # two rows = one double vote
        db.update_ratings(winner, loser, album_id)
    assert db.get_vote_consistency(album_id) == (0, 0)
