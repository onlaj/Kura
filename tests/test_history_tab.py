"""Editing votes and showing thumbnails in the history tab."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication, QDialogButtonBox

from core.media_handler import MediaHandler
from db.database import Database
from gui import history_tab
from gui.vote_edit_dialog import VoteEditDialog

RATINGS = "SELECT rating, glicko_phi, votes FROM media WHERE album_id = ? ORDER BY id"
VOTES = "SELECT id, winner_id, loser_id, weight, timestamp FROM votes ORDER BY id"
SAVE = QDialogButtonBox.StandardButton.Save


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _album(db, folder, rating_system="glicko2", votes=((0, 1, 1), (1, 2, 1), (0, 2, 1))):
    album_id = db.create_album(f"album {rating_system}", rating_system)
    ids = []
    for i, color in enumerate(("red", "green", "blue")):
        path = str(folder / f"{rating_system}{i}.png")
        image = QImage(300, 100 + 200 * i, QImage.Format.Format_RGB32)
        image.fill(QColor(color))
        assert image.save(path)
        db.cursor.execute(
            "INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)", (path, album_id))
        ids.append(db.cursor.lastrowid)
    db.conn.commit()
    for winner, loser, weight in votes:
        db.update_ratings(ids[winner], ids[loser], album_id, weight=weight)
    return album_id, ids


def _wait_until(condition):
    loop, timer = QEventLoop(), QTimer()
    timer.timeout.connect(lambda: condition() and loop.quit())
    timer.start(5)
    QTimer.singleShot(10_000, loop.quit)  # safety net
    loop.exec()
    timer.stop()
    assert condition()


class TestEditVote:
    @pytest.mark.parametrize("rating_system", ["glicko2", "elo"])
    def test_ratings_match_having_voted_that_way(self, app, db, tmp_path, rating_system):
        album_id, ids = _album(db, tmp_path, rating_system)
        before = db.cursor.execute(VOTES).fetchall()
        db.edit_vote(before[0][0], ids[1], 2)
        after = db.cursor.execute(VOTES).fetchall()
        assert after[0] == (before[0][0], ids[1], ids[0], 2, before[0][4])
        assert after[1:] == before[1:]

        (tmp_path / "other").mkdir()
        other = Database(str(tmp_path / "other.db"))
        try:
            other_id, _ = _album(other, tmp_path / "other", rating_system,
                                 votes=((1, 0, 2), (1, 2, 1), (0, 2, 1)))
            expected = other.cursor.execute(RATINGS, (other_id,)).fetchall()
        finally:
            other.close()
        for row, wanted in zip(db.cursor.execute(RATINGS, (album_id,)).fetchall(), expected):
            assert row == pytest.approx(wanted)

    def test_displayed_ranking_is_refitted(self, app, db, tmp_path):
        album_id, ids = _album(db, tmp_path, votes=((0, 1, 1),))
        assert db.get_rankings_page(1, album_id=album_id)[0][0][0] == ids[0]
        vote_id = db.cursor.execute(VOTES).fetchone()[0]
        db.edit_vote(vote_id, ids[1], 1)
        assert db.get_rankings_page(1, album_id=album_id)[0][0][0] == ids[1]

    def test_invalid_edits_change_nothing(self, app, db, tmp_path):
        _, ids = _album(db, tmp_path)
        before = db.cursor.execute(VOTES).fetchall()
        with pytest.raises(ValueError):
            db.edit_vote(before[0][0], ids[2], 1)
        with pytest.raises(ValueError):
            db.edit_vote(987654, ids[0], 1)
        assert db.cursor.execute(VOTES).fetchall() == before
        assert not db.conn.in_transaction


class TestDialog:
    def test_save_needs_a_change_and_other_weights_are_kept(self, app):
        dialog = VoteEditDialog((1, "2026-01-01", "/x/a.jpg", "/x/b.jpg", 10, 20, 3))
        save = dialog.buttons.button(SAVE)
        assert not save.isEnabled()
        dialog.choices.button(20).click()
        assert save.isEnabled() and (dialog.winner_id(), dialog.weight()) == (20, 3)
        dialog.choices.button(10).click()
        assert not save.isEnabled()
        dialog.double_vote.click()
        assert save.isEnabled() and dialog.weight() == 1
        dialog.reject()


class TestHistoryTab:
    @pytest.fixture
    def tab(self, app, db, tmp_path):
        album_id, self.ids = _album(db, tmp_path)
        tab = history_tab.HistoryTab(db, MediaHandler())
        tab.set_active_album(album_id)
        tab.load_data()
        yield tab
        tab._thumbnail_loader.stop()
        tab.deleteLater()

    def test_edit_through_the_ui(self, tab, db, monkeypatch):
        def choose_loser(dialog):
            dialog.choices.button(vote[5]).click()
            dialog.double_vote.click()
            return VoteEditDialog.DialogCode.Accepted

        monkeypatch.setattr(VoteEditDialog, "exec", choose_loser)
        edited = []
        tab.vote_edited.connect(lambda: edited.append(1))
        vote = db.get_vote_history_page(tab.active_album_id, 1, 10)[0][0]
        tab.edit_vote(vote)
        _wait_until(lambda: edited)
        assert tab._vote_edit is None
        row = tab.current_vote_ids.index(vote[0])
        assert tab.table.item(row, 2).text() == os.path.basename(vote[3])
        assert tab.table.item(row, 3).text() == os.path.basename(vote[2])
        rows = {v[0]: v for v in db.get_vote_history_page(tab.active_album_id, 1, 10)[0]}
        assert rows[vote[0]][4:] == (vote[5], vote[4], 2)

    def test_cancel_changes_nothing(self, tab, db, monkeypatch):
        monkeypatch.setattr(VoteEditDialog, "exec", lambda _d: VoteEditDialog.DialogCode.Rejected)
        before = db.cursor.execute(VOTES).fetchall()
        tab.edit_vote(db.get_vote_history_page(tab.active_album_id, 1, 10)[0][0])
        assert tab._vote_edit is None
        assert db.cursor.execute(VOTES).fetchall() == before

    def test_thumbnails_are_optional(self, tab):
        def colors():
            size = history_tab.THUMBNAIL_SIZE
            return [
                tab.table.item(row, col).icon().pixmap(size).toImage()
                .pixelColor(size.width() // 2, size.height() // 2).alpha()
                for row in range(3) for col in (2, 3)
            ]

        assert tab.table.item(0, 2).icon().isNull()
        text_height = tab.table.rowHeight(0)
        tab.show_thumbnails.setChecked(True)
        assert tab.table.rowHeight(0) >= history_tab.THUMBNAIL_SIZE.height()
        # Every cell gets one, also when an item appears in several votes
        _wait_until(lambda: colors() == [255] * 6)
        tab.show_thumbnails.setChecked(False)
        assert tab.table.item(0, 2).icon().isNull()
        assert tab.table.rowHeight(0) == text_height

    def test_edit_header_does_not_sort(self, tab):
        tab.on_header_clicked(2)
        tab.on_header_clicked(history_tab.EDIT_COLUMN)
        assert (tab.sort_by, tab.sort_order) == ("winner", "DESC")
        assert tab.table.horizontalHeader().sortIndicatorSection() == 2
