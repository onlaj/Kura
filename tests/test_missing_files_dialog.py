"""The missing files dialog names the album of each file."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from db.database import Database
from gui.missing_files_dialog import MissingFilesDialog


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


def test_shows_the_album_of_each_file(app, tmp_path):
    db = Database(str(tmp_path / "test.db"))
    cats = db.create_album("Cats <3")
    for album_id in (1, cats):
        path = tmp_path / f"{album_id}.png"
        path.write_bytes(b"x")
        db.add_media(str(path), "image", album_id)
        path.unlink()

    dialog = MissingFilesDialog(db, db.find_missing_media())
    albums = [dialog.table.item(row, dialog.ALBUM_COL).text() for row in range(2)]
    assert albums == ["Default", "Cats <3"]
    assert "2 media files from 2 albums" in dialog.info_label.text()

    default_id = db.get_media_paths_for_scan(1)[0][0]
    dialog._remove_resolved_rows({default_id})
    assert "1 media file from the album “Cats &lt;3”" in dialog.info_label.text()
    dialog.close()
    db.close()
