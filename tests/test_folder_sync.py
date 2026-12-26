"""Finding, reviewing and adding new files from an album's synced folders."""
import os
import shutil
import sqlite3
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PyQt6.QtCore import QEventLoop, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

import main
from core.folder_sync import FolderScan, list_media_files, needs_review, scan_folders, still_new
from core.media_handler import MediaHandler
from core.media_workers import MissingFilesScanWorker
from db.database import Database
from gui.album_folders_dialog import AlbumFoldersDialog
from gui.load_tab import LoadTab
from gui.new_files_dialog import NewFilesDialog

ALL = ['image', 'gif', 'video']
CHECKED = Qt.CheckState.Checked
UNCHECKED = Qt.CheckState.Unchecked


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


@pytest.fixture
def folder(tmp_path):
    path = tmp_path.resolve() / "media"
    path.mkdir()
    return path


def make(path, size=100, age=3600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (time.time() - age,) * 2)
    return path


def sync(db, folder, album_id=1, recursive=True, auto_add=False, media_types=ALL):
    db.save_album_folder(album_id, str(folder), recursive, media_types, auto_add)


def scan(db):
    """Run the check the way the app does, but in this thread."""
    worker = MissingFilesScanWorker(db.get_media_paths_for_scan(), db.get_folder_sync_jobs())
    missing = []
    worker.finished.connect(missing.extend)
    worker.run()
    return worker.folder_scan, missing


def names(result):
    return sorted(os.path.basename(f['path']) for f in result.new_files)


def wait_until(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        loop = QEventLoop()
        QTimer.singleShot(10, loop.quit)
        loop.exec()


class TestScan:
    def test_finds_only_files_the_album_lacks(self, db, folder):
        db.add_media(str(make(folder / "old.png")), "image", 1)
        make(folder / "new.JPG")
        make(folder / "sub" / "deep.mp4")
        make(folder / "notes.txt")
        make(folder / "._new.jpg")
        sync(db, folder)
        result, missing = scan(db)
        assert names(result) == ["deep.mp4", "new.JPG"]
        assert missing == []

    def test_respects_subfolder_and_type_settings(self, db, folder):
        make(folder / "a.png")
        make(folder / "b.gif")
        make(folder / "sub" / "c.png")
        sync(db, folder, recursive=False, media_types=['image'])
        assert names(scan(db)[0]) == ["a.png"]

    def test_overlapping_folders_offer_a_file_once(self, db, folder):
        make(folder / "sub" / "a.png")
        sync(db, folder)
        sync(db, folder / "sub", auto_add=True)
        assert names(scan(db)[0]) == ["a.png"]

    def test_symlinked_file_already_in_album_is_not_new(self, db, folder, tmp_path):
        target = make(tmp_path / "elsewhere.png")
        try:
            (folder / "link.png").symlink_to(target)
        except OSError:
            pytest.skip("symlinks not available")
        db.add_media(str(folder / "link.png"), "image", 1)
        sync(db, folder)
        assert names(scan(db)[0]) == []

    def test_unavailable_folder_is_reported_not_treated_as_empty(self, db, folder):
        sync(db, folder)
        folder.rmdir()
        result, _ = scan(db)
        assert result.unreachable == [str(folder)] and result.new_files == []

    def test_files_still_being_copied_wait_for_the_next_scan(self, db, folder):
        make(folder / "copying.png", age=1)
        make(folder / "empty.png", size=0)
        sync(db, folder)
        result, _ = scan(db)
        assert result.new_files == [] and result.unsettled == {1: 2}

        os.utime(folder / "copying.png", (time.time() - 60,) * 2)
        assert names(scan(db)[0]) == ["copying.png"]

    def test_cancelled_scan_stops(self, db, folder):
        make(folder / "a.png")
        sync(db, folder)
        result = FolderScan()
        scan_folders(db.get_folder_sync_jobs()[0], [], result, lambda: True)
        assert result.new_files == [] and result.unreachable == []

    def test_albums_are_independent(self, db, folder):
        other = db.create_album("Other")
        db.add_media(str(make(folder / "a.png")), "image", 1)
        sync(db, folder)
        sync(db, folder, album_id=other)
        assert [f['album_id'] for f in scan(db)[0].new_files] == [other]


class TestMissingMatches:
    def move(self, db, folder, source, target, **kwargs):
        db.add_media(str(make(folder / source, **kwargs)), "image", 1)
        (folder / target).parent.mkdir(exist_ok=True)
        shutil.move(folder / source, folder / target)

    def test_moved_file(self, db, folder):
        self.move(db, folder, "a.png", "sub/a.png")
        sync(db, folder, auto_add=True)
        result, missing = scan(db)
        file, = result.new_files
        assert file['match_kind'] == 'moved' and file['match']['id'] == missing[0]['id']
        assert needs_review(file)  # even though the folder adds automatically

    def test_renamed_file(self, db, folder):
        self.move(db, folder, "a.png", "b.png", size=123)
        make(folder / "unrelated.png", size=456)
        sync(db, folder)
        kinds = {os.path.basename(f['path']): f['match_kind'] for f in scan(db)[0].new_files}
        assert kinds == {"b.png": 'renamed', "unrelated.png": None}

    def test_ambiguous_rename_is_not_guessed_or_added_automatically(self, db, folder):
        self.move(db, folder, "a.png", "b.png")
        make(folder / "c.png")
        sync(db, folder, auto_add=True)
        files = scan(db)[0].new_files
        assert [f['match'] for f in files] == [None, None]
        assert all(f['uncertain'] and needs_review(f) for f in files)

    def test_missing_file_of_another_album_is_not_matched(self, db, folder):
        other = db.create_album("Other")
        db.add_media(str(make(folder / "a.png")), "image", other)
        shutil.move(folder / "a.png", folder / "b.png")
        sync(db, folder)
        assert scan(db)[0].new_files[0]['match'] is None


class TestIgnored:
    @pytest.mark.parametrize("batch", [False, True])
    def test_removed_file_does_not_come_back(self, db, folder, batch):
        path = str(make(folder / "a.png"))
        sync(db, folder)
        db.add_media(path, "image", 1)
        media_id = db.get_media_paths_for_scan(1)[0][0]
        db.delete_media_batch([media_id]) if batch else db.delete_media(media_id)
        assert names(scan(db)[0]) == []

        db.clear_ignored_files(1)
        assert names(scan(db)[0]) == ["a.png"]

    def test_file_deleted_from_disk_is_not_ignored(self, db, folder):
        path = make(folder / "a.png")
        sync(db, folder)
        db.add_media(str(path), "image", 1)
        path.unlink()
        db.delete_media(db.get_media_paths_for_scan(1)[0][0])
        assert db.get_ignored_files(1) == []

    def test_only_synced_folders_are_tracked(self, db, folder, tmp_path):
        sync(db, folder)
        db.add_media(str(make(tmp_path / "media2" / "a.png")), "image", 1)
        db.delete_media(db.get_media_paths_for_scan(1)[0][0])
        assert db.get_ignored_files(1) == []

    def test_adding_a_file_by_hand_stops_ignoring_it(self, db, folder):
        path = str(make(folder / "a.png"))
        db.ignore_files(1, [path])
        db.add_media(path, "image", 1)
        assert db.get_ignored_files(1) == []


class TestDatabase:
    def test_deleting_an_album_forgets_its_folders(self, db, folder):
        # The default album is recreated under the same id
        sync(db, folder)
        db.ignore_files(1, ["/x.png"])
        assert db.delete_album(1)
        assert db.get_folder_sync_jobs() == [] and db.get_ignored_files(1) == []

    def test_saving_a_folder_again_updates_it(self, db, folder):
        sync(db, folder)
        sync(db, folder, recursive=False, auto_add=True, media_types=['gif'])
        saved, = db.get_album_folders(1)
        assert (saved['recursive'], saved['auto_add'], saved['media_types']) == (False, True, ['gif'])

    def test_failed_relink_does_not_keep_the_database_locked(self, db, folder):
        for name in ("a.png", "b.png"):
            db.add_media(str(make(folder / name)), "image", 1)
        first = db.get_media_paths_for_scan(1)[0][0]
        assert not db.update_media_path(first, str(folder / "b.png"))
        other = sqlite3.connect(db.db_path, timeout=0)
        other.execute("UPDATE media SET votes = 0")
        other.rollback()
        other.close()

    def test_still_new_drops_what_changed_since_the_scan(self, db, folder):
        paths = [str(make(folder / f"{n}.png")) for n in "abc"]
        sync(db, folder)
        files = scan(db)[0].new_files
        db.add_media(paths[0], "image", 1)
        db.ignore_files(1, [paths[1]])
        assert [f['path'] for f in still_new(db, files)] == [paths[2]]
        db.remove_album_folder(db.get_album_folders(1)[0]['id'])
        assert still_new(db, files) == []


class TestReviewDialog:
    @pytest.fixture
    def dialog(self, app, db, folder):
        """One moved, one renamed and two plain new files."""
        for name, size in (("moved.png", 10), ("before.png", 20)):
            db.add_media(str(make(folder / name, size=size)), "image", 1)
        self.ids = {os.path.basename(p): i for i, p, _ in db.get_media_paths_for_scan(1)}
        (folder / "sub").mkdir()
        shutil.move(folder / "moved.png", folder / "sub" / "moved.png")
        shutil.move(folder / "before.png", folder / "after.png")
        make(folder / "new1.png", size=30)
        make(folder / "new2.png", size=40)
        sync(db, folder)
        dialog = NewFilesDialog(db, MediaHandler(), scan(db)[0].new_files)
        self.changes = []
        dialog.files_changed.connect(lambda: self.changes.append(1))
        yield dialog
        dialog.done(0)

    @staticmethod
    def rows(dialog):
        return {
            dialog.table.item(r, dialog.NAME_COL).text(): dialog.table.item(r, dialog.CHECK_COL)
            for r in range(dialog.table.rowCount())
        }

    def test_adds_and_relinks_but_leaves_guesses_unselected(self, dialog, db, folder):
        checked = {n: i.checkState() == CHECKED for n, i in self.rows(dialog).items()}
        assert checked == {"moved.png": True, "after.png": False, "new1.png": True, "new2.png": True}

        dialog._add_selected()
        wait_until(lambda: dialog._add is None)
        assert list(self.rows(dialog)) == ["after.png"]
        assert self.changes == [1]
        assert db.get_media_path(self.ids["moved.png"]) == str(folder / "sub" / "moved.png")
        assert db.get_total_media_count(1) == 4

    def test_match_can_be_added_as_a_new_file(self, dialog, db):
        dialog._set_all_checked(True)
        for row in range(2):
            dialog.table.cellWidget(row, dialog.ACTION_COL).setCurrentIndex(1)
        dialog._add_selected()
        wait_until(lambda: dialog._add is None)
        assert db.get_total_media_count(1) == 6
        assert dialog.result() == QDialog.DialogCode.Accepted

    def test_never_add(self, dialog, db):
        dialog._set_all_checked(False)
        self.rows(dialog)["new1.png"].setCheckState(CHECKED)
        dialog._ignore_selected()
        assert "new1.png" not in self.rows(dialog)
        assert names(scan(db)[0]) == ["after.png", "moved.png", "new2.png"]
        assert self.changes == []

    def test_thumbnails_are_loaded_only_for_visible_rows(self, app, db, folder):
        for n in range(60):
            Image.new("RGB", (40, 30), "red").save(folder / f"{n:02}.png")
            os.utime(folder / f"{n:02}.png", (1, 1))
        sync(db, folder)
        dialog = NewFilesDialog(db, MediaHandler(), scan(db)[0].new_files)
        dialog.show()
        dialog.show_thumbnails.setChecked(True)
        wait_until(lambda: dialog._thumbnails and not dialog._loading)
        assert 1 <= len(dialog._thumbnails) < 20

        def is_red(row):
            image = dialog.table.item(row, dialog.NAME_COL).icon().pixmap(128, 96).toImage()
            return image.pixelColor(image.width() // 2, image.height() // 2).red() > 200
        assert is_red(0) and not is_red(59)
        dialog.table.scrollToBottom()
        wait_until(lambda: is_red(59))
        dialog.done(0)

    def test_large_file_sizes_survive_the_table(self, app, db, folder):
        file = dict(album_id=1, album_name="Default", path=str(folder / "a.mp4"), file_size=5 * 2**30,
                    auto_add=False, match=None, match_kind=None, uncertain=False)
        dialog = NewFilesDialog(db, MediaHandler(), [file])
        assert dialog._files() == [file]
        dialog.done(0)


def test_folders_dialog_saves_edits(app, db, folder):
    sync(db, folder)
    dialog = AlbumFoldersDialog(db, 1, "Default")
    assert not dialog.check_requested
    dialog.table.item(0, dialog.AUTO_ADD_COL).setCheckState(CHECKED)
    dialog.table.item(0, 4).setCheckState(UNCHECKED)
    saved, = db.get_album_folders(1)
    assert saved['auto_add'] and saved['media_types'] == ['image', 'gif']
    assert dialog.check_requested

    dialog.table.selectRow(0)
    dialog._remove_selected()
    assert db.get_album_folders(1) == []


def test_load_tab_syncs_only_when_chosen(app, db, folder):
    make(folder / "a.png")
    tab = LoadTab(MediaHandler(), lambda: 1, db)
    assert tab._load_folder(str(folder)) == list_media_files(str(folder), ALL)
    assert db.get_album_folders(1) == []

    tab.sync_checkbox.setChecked(True)
    tab.auto_add_checkbox.setChecked(True)
    tab.gifs_checkbox.setChecked(False)
    tab._load_folder(str(folder))
    saved, = db.get_album_folders(1)
    assert saved['auto_add'] and saved['media_types'] == ['image', 'video']


class TestApplication:
    @pytest.fixture
    def kura(self, app, tmp_path, monkeypatch):
        import db.database as database
        monkeypatch.setattr(database, "get_database_path", lambda: str(tmp_path / "app.db"))
        monkeypatch.setattr(main, "setup_logging", lambda: None)
        monkeypatch.setattr(main, "QApplication", lambda _argv: app)
        self.shown = []
        for name in ("NewFilesDialog", "MissingFilesDialog"):
            monkeypatch.setattr(getattr(main, name), "exec", self.record(name))
        self.messages = []
        monkeypatch.setattr(QMessageBox, "information", lambda *a: self.messages.append(a[2]))
        kura = main.Application()
        assert kura.db.db_path == str(tmp_path / "app.db")
        yield kura
        wait_until(lambda: not kura._scan_workers)
        kura.cleanup()

    def record(self, name):
        def show(dialog):
            self.shown.append((name, dialog.table.rowCount()))
            if name == "NewFilesDialog" and self.accept:
                dialog._add_selected()
                wait_until(lambda: dialog._add is None)
        return show

    accept = False

    def check(self, kura, **kwargs):
        kura.check_missing_files(**kwargs)
        wait_until(lambda: not kura._scan_workers)

    def test_review_is_the_default_and_runs_once_per_session(self, kura, folder):
        make(folder / "a.png")
        sync(kura.db, folder)
        self.check(kura, album_id=1)
        self.check(kura, album_id=1)
        assert self.shown == [("NewFilesDialog", 1)]
        assert kura.db.get_total_media_count(1) == 0

    def test_automatic_add_shows_a_notice(self, kura, folder):
        make(folder / "a.png")
        sync(kura.db, folder, auto_add=True)
        self.check(kura, album_id=1)
        wait_until(lambda: kura.db.get_total_media_count(1) == 1)
        wait_until(lambda: "1 new file added" in kura.main_window.statusBar().currentMessage())
        assert self.shown == []

    def test_relinked_files_are_not_reported_missing(self, kura, folder):
        self.accept = True
        kura.db.add_media(str(make(folder / "a.png")), "image", 1)
        (folder / "sub").mkdir()
        shutil.move(folder / "a.png", folder / "sub" / "a.png")
        sync(kura.db, folder)
        self.check(kura, album_id=1)
        assert self.shown == [("NewFilesDialog", 1)]
        assert kura.db.get_total_media_count(1) == 1

    def test_album_with_unsettled_files_is_checked_again(self, kura, folder):
        make(folder / "a.png", age=1)
        sync(kura.db, folder)
        self.check(kura, album_id=1)
        os.utime(folder / "a.png", (1, 1))
        self.check(kura, album_id=1)
        assert self.shown == [("NewFilesDialog", 1)]

    def test_manual_check_reports_unavailable_folders(self, kura, folder):
        sync(kura.db, folder)
        folder.rmdir()
        self.check(kura, manual=True)
        assert str(folder) in self.messages[0]
