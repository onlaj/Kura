"""
Deleting media or votes rebuilds only the affected albums' ratings, and
single deletes from the UI run on a worker thread.
"""
import os
import random

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication, QWidget

from core.media_workers import MediaDeleteWorker
from db.database import Database

SENTINEL = 1234.5  # a rating no replay can produce


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _album(database, name, rating_system, n_items=4, n_votes=6, seed=0):
    """Create an album with media rows and votes (inserted directly; no files needed)."""
    album_id = database.create_album(name, rating_system)
    database.cursor.executemany(
        "INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
        [(f"/x/{name}/{i}.jpg", album_id) for i in range(n_items)],
    )
    ids = [r[0] for r in database.cursor.execute(
        "SELECT id FROM media WHERE album_id = ? ORDER BY id", (album_id,))]
    rng = random.Random(seed)
    votes = []
    for _ in range(n_votes):
        winner, loser = rng.sample(ids, 2)
        votes.append((winner, loser, album_id))
    database.cursor.executemany(
        "INSERT INTO votes (winner_id, loser_id, album_id) VALUES (?, ?, ?)", votes)
    database.cursor.execute("UPDATE albums SET total_media = ? WHERE id = ?", (n_items, album_id))
    database.conn.commit()
    database._recalculate_ratings()
    return album_id, ids


def _mark(database, album_id):
    database.cursor.execute("UPDATE media SET rating = ? WHERE album_id = ?", (SENTINEL, album_id))
    database.conn.commit()


def _ratings(database, album_id):
    return [r[0] for r in database.cursor.execute(
        "SELECT rating FROM media WHERE album_id = ? ORDER BY id", (album_id,))]


class TestScopedRecalculation:
    @pytest.mark.parametrize("rating_system", ["glicko2", "elo"])
    def test_delete_media_rebuilds_only_its_album(self, db, rating_system):
        target, ids = _album(db, "target", rating_system)
        other, _ = _album(db, "other", "glicko2")
        _mark(db, other)
        db.delete_media(ids[0])
        assert _ratings(db, other) == [SENTINEL] * 4
        assert SENTINEL not in _ratings(db, target)

    def test_delete_media_batch_rebuilds_only_touched_albums(self, db):
        a, a_ids = _album(db, "a", "glicko2")
        b, b_ids = _album(db, "b", "elo")
        c, _ = _album(db, "c", "glicko2")
        _mark(db, a)
        _mark(db, b)
        _mark(db, c)
        assert db.delete_media_batch([a_ids[0], b_ids[1]]) == 2
        assert SENTINEL not in _ratings(db, a)
        assert SENTINEL not in _ratings(db, b)
        assert _ratings(db, c) == [SENTINEL] * 4

    def test_delete_votes_rebuilds_only_their_album(self, db):
        target, _ = _album(db, "target", "elo")
        other, _ = _album(db, "other", "glicko2")
        _mark(db, target)
        _mark(db, other)
        vote_id = db.cursor.execute(
            "SELECT id FROM votes WHERE album_id = ? LIMIT 1", (target,)).fetchone()[0]
        db.delete_votes([vote_id])
        assert SENTINEL not in _ratings(db, target)
        assert _ratings(db, other) == [SENTINEL] * 4

    def test_no_argument_still_rebuilds_every_album(self, db):
        a, _ = _album(db, "a", "glicko2")
        b, _ = _album(db, "b", "elo")
        _mark(db, a)
        _mark(db, b)
        db._recalculate_ratings()
        assert SENTINEL not in _ratings(db, a) + _ratings(db, b)

    def test_elo_replay_counts_votes_per_item(self, db):
        album_id, ids = _album(db, "elo", "elo", n_items=6, n_votes=40, seed=3)
        db.cursor.execute("UPDATE media SET votes = 999 WHERE album_id = ?", (album_id,))
        db._recalculate_ratings()
        expected = {
            mid: db.cursor.execute(
                "SELECT COUNT(*) FROM votes WHERE winner_id = ? OR loser_id = ?",
                (mid, mid)).fetchone()[0]
            for mid in ids
        }
        actual = dict(db.cursor.execute(
            "SELECT id, votes FROM media WHERE album_id = ?", (album_id,)).fetchall())
        assert actual == expected

    def test_deleting_missing_media_leaves_no_open_transaction(self, db):
        assert db.delete_media(987654) is None
        assert not db.conn.in_transaction


class TestDeleteWorker:
    def test_worker_rebuilds_only_the_deleted_items_album(self, tmp_path):
        path = str(tmp_path / "w.db")
        database = Database(path)
        target, ids = _album(database, "target", "glicko2")
        other, _ = _album(database, "other", "elo")
        _mark(database, target)
        _mark(database, other)
        database.close()

        results = []
        worker = MediaDeleteWorker([(ids[0], None)], False, path)
        worker.finished.connect(lambda ok, err: results.append((ok, err)))
        worker.run()  # synchronously, in this thread

        database = Database(path)
        try:
            assert results == [(1, 0)]
            assert database.get_media_path(ids[0]) is None
            assert SENTINEL not in _ratings(database, target)
            assert _ratings(database, other) == [SENTINEL] * 4
        finally:
            database.close()


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


class TestSingleDeleteOffUiThread:
    def test_event_loop_keeps_running_during_replay(self, app, tmp_path):
        from gui.single_delete import SingleMediaDelete

        path = str(tmp_path / "ui.db")
        database = Database(path)
        _, ids = _album(database, "big", "glicko2", n_items=300, n_votes=20_000, seed=1)
        database.close()

        parent = QWidget()
        ticks = []
        done = []
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)

        def on_done(deleted, error):
            done.append((deleted, error))
            loop.quit()

        SingleMediaDelete(parent, path, ids[0], "/x/big/0.jpg", False, on_done)
        QTimer.singleShot(30_000, loop.quit)  # safety net
        loop.exec()
        timer.stop()

        assert done == [(True, "")]
        # The UI thread processed timer events while the album was replayed
        assert len(ticks) >= 5, f"event loop starved: {len(ticks)} ticks"
        database = Database(path)
        try:
            assert database.get_media_path(ids[0]) is None
        finally:
            database.close()
        parent.deleteLater()


class TestVoteDeleteOffUiThread:
    @pytest.fixture
    def tab(self, app, db, monkeypatch):
        from core.media_handler import MediaHandler
        from gui import history_tab

        yes = history_tab.QMessageBox.StandardButton.Yes
        self.errors = []
        monkeypatch.setattr(history_tab.QMessageBox, "question", lambda *a, **k: yes)
        monkeypatch.setattr(history_tab.QMessageBox, "critical", lambda *a, **k: self.errors.append(a[2]))
        history = history_tab.HistoryTab(db, MediaHandler())
        yield history
        history.deleteLater()

    @staticmethod
    def _delete_and_wait(tab):
        """Delete the selected votes; returns timer ticks seen while it ran."""
        loop, ticks, timer = QEventLoop(), [], QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)
        tab.votes_deleted.connect(loop.quit)
        tab.delete_selected_votes()
        assert tab._vote_delete.dialog.isModal()
        QTimer.singleShot(30_000, loop.quit)  # safety net
        loop.exec()
        timer.stop()
        assert tab._vote_delete is None
        return len(ticks)

    def test_event_loop_keeps_running_and_ratings_match_a_full_replay(self, db, tab):
        album_id, _ = _album(db, "big", "glicko2", n_items=300, n_votes=20_000, seed=1)
        tab.set_active_album(album_id)
        tab.load_data()
        tab.select_all_on_page()
        deleted = set(tab.selected_votes)

        assert self._delete_and_wait(tab) >= 5
        assert db.get_total_votes(album_id) == 20_000 - len(deleted)
        assert not tab.selected_votes and not deleted & set(tab.current_vote_ids)
        query = "SELECT rating, votes FROM media WHERE album_id = ? ORDER BY id"
        after = db.cursor.execute(query, (album_id,)).fetchall()
        db._recalculate_ratings([album_id])
        assert db.cursor.execute(query, (album_id,)).fetchall() == after
        assert self.errors == []

    def test_emptied_last_page_shows_the_page_before(self, db, tab):
        album_id, _ = _album(db, "small", "elo", n_votes=11)
        tab.set_active_album(album_id)
        tab.go_to_last_page()
        assert tab.current_page == 2
        tab.select_all_on_page()
        self._delete_and_wait(tab)
        assert tab.current_page == 1 and len(tab.current_vote_ids) == 10

    def test_failure_is_shown_and_keeps_the_votes(self, db, tab, monkeypatch):
        album_id, _ = _album(db, "small", "elo")
        tab.set_active_album(album_id)
        tab.load_data()
        tab.select_all_on_page()

        def fail(*_args):
            raise RuntimeError("replay failed")

        monkeypatch.setattr(Database, "_recalculate_ratings", fail)
        self._delete_and_wait(tab)
        assert self.errors == ["Failed to delete votes: replay failed"]
        assert db.get_total_votes(album_id) == 6
        assert len(tab.selected_votes) == 6
