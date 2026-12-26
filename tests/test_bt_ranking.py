"""Bradley-Terry ranking: fit correctness and keeping scores current in the database."""
import random
import sqlite3
import time

import numpy as np
import pytest

from core import bradley_terry
from core.album_io import export_album, import_album
from db.database import Database


def _noisy_votes(n, count, seed=0, spread=1.5):
    """Bradley-Terry votes where item 0 is best."""
    rng = random.Random(seed)
    theta = np.linspace(spread, -spread, n)
    winners, losers = [], []
    for _ in range(count):
        a, b = rng.sample(range(n), 2)
        a_wins = rng.random() < 1 / (1 + np.exp(theta[b] - theta[a]))
        winners.append(a if a_wins else b)
        losers.append(b if a_wins else a)
    return winners, losers


class TestFit:
    def test_matches_dense_reference_solver(self):
        from simulate_noisy_voters import fit_bt
        n = 20
        winners, losers = _noisy_votes(n, 400)
        W = np.zeros((n, n))
        np.add.at(W, (winners, losers), 1)
        reference, _ = fit_bt(W, iters=20000)
        assert np.allclose(bradley_terry.fit(winners, losers, n), reference, atol=1e-3)

    def test_vote_order_does_not_matter(self):
        winners, losers = _noisy_votes(15, 200)
        order = random.Random(1).sample(range(200), 200)
        shuffled = bradley_terry.fit([winners[k] for k in order], [losers[k] for k in order], 15)
        assert np.allclose(bradley_terry.fit(winners, losers, 15), shuffled)

    def test_warm_start_reaches_the_same_solution(self):
        winners, losers = _noisy_votes(15, 200)
        cold = bradley_terry.fit(winners, losers, 15)
        previous = bradley_terry.fit(winners[:150], losers[:150], 15)
        warm = bradley_terry.fit(winners, losers, 15, initial=previous)
        assert np.allclose(cold, warm, atol=1e-3)

    def test_double_vote_counts_as_two_wins(self):
        weighted = bradley_terry.fit([0, 1], [1, 2], 3, weights=[2, 1])
        repeated = bradley_terry.fit([0, 0, 1], [1, 1, 2], 3)
        assert np.allclose(weighted, repeated)

    def test_unbeaten_item_stays_finite(self):
        scores = bradley_terry.fit([0] * 50, [1] * 50, 2)
        assert np.isfinite(scores).all() and scores[0] > scores[1]

    def test_no_votes_and_no_items(self):
        assert bradley_terry.fit([], [], 3).tolist() == [0, 0, 0]
        assert len(bradley_terry.fit([], [], 0)) == 0


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _album(database, name="album", system="glicko2", n=6):
    album_id = database.create_album(name, system)
    database.cursor.executemany(
        "INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
        [(f"/x/{name}/{i}.jpg", album_id) for i in range(n)])
    database.conn.commit()
    ids = [r[0] for r in database.cursor.execute(
        "SELECT id FROM media WHERE album_id = ? ORDER BY id", (album_id,))]
    return album_id, ids


def _vote_all(database, album_id, ids):
    """Every pair once; earlier items always win."""
    for a in range(len(ids)):
        for b in range(a + 1, len(ids)):
            database.update_ratings(ids[a], ids[b], album_id)


def _ranked(database, album_id, **kwargs):
    return [row[0] for row in database.get_rankings_page(1, 50, album_id=album_id, **kwargs)[0]]


class TestDatabaseRanking:
    @pytest.mark.parametrize("system", ["glicko2", "elo"])
    def test_ranking_follows_votes(self, db, system):
        album_id, ids = _album(db, system=system)
        _vote_all(db, album_id, ids)
        assert _ranked(db, album_id) == ids
        assert _ranked(db, album_id, sort_order="ASC") == ids[::-1]
        shown = [row[2] for row in db.get_rankings_page(1, 50, album_id=album_id)[0]]
        assert shown == sorted(shown, reverse=True)

    def test_refits_only_when_something_changed(self, db):
        album_id, ids = _album(db)
        assert db.refresh_bt_scores(album_id)
        assert not db.refresh_bt_scores(album_id)
        db.update_ratings(ids[0], ids[1], album_id)
        assert db.refresh_bt_scores(album_id)
        assert not db.refresh_bt_scores(album_id)
        vote_id = db.cursor.execute("SELECT id FROM votes").fetchone()[0]
        db.delete_votes([vote_id])
        assert db.refresh_bt_scores(album_id)
        db.delete_media(ids[-1])
        assert db.refresh_bt_scores(album_id)

    def test_replacing_the_newest_vote_is_noticed(self, db):
        album_id, ids = _album(db)
        db.update_ratings(ids[0], ids[1], album_id)
        assert _ranked(db, album_id)[0] == ids[0]
        vote_id = db.cursor.execute("SELECT id FROM votes").fetchone()[0]
        db.delete_votes([vote_id])
        db.update_ratings(ids[1], ids[0], album_id)
        assert _ranked(db, album_id)[0] == ids[1]

    def test_pairing_ratings_and_other_albums_are_untouched(self, db):
        album_id, ids = _album(db)
        other_id, other = _album(db, "other")
        _vote_all(db, album_id, ids)
        query = "SELECT id, rating, glicko_phi, glicko_sigma, votes FROM media ORDER BY id"
        before = db.cursor.execute(query).fetchall()
        db.refresh_bt_scores(album_id)
        assert db.cursor.execute(query).fetchall() == before
        scores = db.cursor.execute(
            "SELECT bt_score FROM media WHERE album_id = ?", (other_id,)).fetchall()
        assert scores == [(None,)] * len(other)

    def test_items_without_votes_sit_in_the_middle(self, db):
        album_id, ids = _album(db, n=3)
        db.update_ratings(ids[0], ids[1], album_id)
        assert _ranked(db, album_id) == [ids[0], ids[2], ids[1]]

    def test_imported_album_is_ranked_from_its_votes(self, db, tmp_path):
        album_id, ids = _album(db)
        _vote_all(db, album_id, ids)
        export_album(db, album_id, str(tmp_path / "backup.db"))
        assert import_album(db, str(tmp_path / "backup.db"), "copy")[0]
        copy_id = db.cursor.execute("SELECT id FROM albums WHERE name = 'copy'").fetchone()[0]
        original = [r[1:] for r in db.get_rankings_page(1, 50, album_id=album_id)[0]]
        copy = [r[1:] for r in db.get_rankings_page(1, 50, album_id=copy_id)[0]]
        assert [r[0] for r in copy] == [r[0] for r in original]
        assert np.allclose([r[1] for r in copy], [r[1] for r in original], atol=0.1)

    def test_existing_database_is_migrated(self, tmp_path):
        path = str(tmp_path / "old.db")
        database = Database(path)
        album_id, ids = _album(database)
        _vote_all(database, album_id, ids)
        database.cursor.execute("DROP INDEX idx_media_bt_score")
        database.cursor.execute("ALTER TABLE media DROP COLUMN bt_score")
        database.cursor.execute("ALTER TABLE albums DROP COLUMN bt_signature")
        database.conn.commit()
        database.close()
        database = Database(path)
        try:
            assert _ranked(database, album_id) == ids
        finally:
            database.close()

    def test_ranking_still_loads_while_another_connection_writes(self, db):
        album_id, ids = _album(db)
        _vote_all(db, album_id, ids)
        writer = sqlite3.connect(db.db_path)
        writer.execute("BEGIN IMMEDIATE")
        started = time.perf_counter()
        assert sorted(_ranked(db, album_id)) == ids
        assert time.perf_counter() - started < 2
        writer.rollback()
        writer.close()
        assert _ranked(db, album_id) == ids  # caught up once the lock is gone
        assert db.cursor.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


class TestSolverSettles:
    """Many consistent votes used to make the fit flip between two wrong orders."""

    @pytest.mark.parametrize("n", [3, 8, 20])
    @pytest.mark.parametrize("times", [1, 9, 40])
    def test_repeated_consistent_round_robin_is_in_order(self, n, times):
        winners = [i for i in range(n) for _ in range(i) for _ in range(times)]
        losers = [j for i in range(n) for j in range(i) for _ in range(times)]
        assert (np.diff(bradley_terry.fit(winners, losers, n)) > 0).all()

    def test_result_does_not_depend_on_the_iteration_limit(self):
        winners = [i for i in range(8) for _ in range(i) for _ in range(20)]
        losers = [j for i in range(8) for j in range(i) for _ in range(20)]
        a = bradley_terry.fit(winners, losers, 8, max_iterations=2000)
        b = bradley_terry.fit(winners, losers, 8, max_iterations=2001)
        assert np.allclose(a, b)


def test_scores_from_an_older_fit_are_redone(tmp_path, monkeypatch):
    database = Database(str(tmp_path / "old.db"))
    try:
        database.refresh_bt_scores(1)
        assert not database.refresh_bt_scores(1)
        monkeypatch.setattr("db.database.BT_FIT_VERSION", "next")
        assert database.refresh_bt_scores(1)
    finally:
        database.close()
