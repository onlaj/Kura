"""Manage the folders an album is kept in sync with."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                             QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
                             QVBoxLayout)

from core.folder_sync import MEDIA_EXTENSIONS


class AlbumFoldersDialog(QDialog):
    """Edits are saved right away. check_requested tells whether to look for new files."""

    HEADERS = ["Folder", "Subfolders", "Images", "GIFs", "Videos", "Add without review"]
    PATH_COL = 0
    RECURSIVE_COL = 1
    TYPE_COLS = {2: 'image', 3: 'gif', 4: 'video'}
    AUTO_ADD_COL = 5

    def __init__(self, db, album_id: int, album_name: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.album_id = album_id
        self.check_requested = False
        self.setWindowTitle(f"Synced Folders - {album_name}")
        self.setMinimumSize(750, 350)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "Kura looks for new files in these folders when you first open the album after "
            "starting Kura, and when you check for them in the Albums tab. You review new "
            "files before they are added, unless you turn on “Add without review”."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = QTableWidget()
        self.table.setColumnCount(len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(self.PATH_COL, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table)

        buttons = QHBoxLayout()
        self.btn_add = QPushButton("Add Folder…")
        self.btn_add.clicked.connect(self._add_folder)
        self.btn_remove = QPushButton("Stop Syncing Selected")
        self.btn_remove.setToolTip("The album keeps the media it already has")
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_restore = QPushButton()
        self.btn_restore.setToolTip(
            "Offer files again that you chose never to add, or removed from the album"
        )
        self.btn_restore.clicked.connect(self._restore_ignored)
        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.accept)
        buttons.addWidget(self.btn_add)
        buttons.addWidget(self.btn_remove)
        buttons.addWidget(self.btn_restore)
        buttons.addStretch()
        buttons.addWidget(self.btn_close)
        layout.addLayout(buttons)

        self._load()

    def _load(self):
        folders = self.db.get_album_folders(self.album_id)
        self.table.blockSignals(True)
        self.table.setRowCount(len(folders))
        for row, folder in enumerate(folders):
            path_item = QTableWidgetItem(folder['path'])
            path_item.setData(Qt.ItemDataRole.UserRole, folder['id'])
            path_item.setToolTip(folder['path'])
            self.table.setItem(row, self.PATH_COL, path_item)
            self._set_check(row, self.RECURSIVE_COL, folder['recursive'])
            for col, media_type in self.TYPE_COLS.items():
                self._set_check(row, col, media_type in folder['media_types'])
            self._set_check(row, self.AUTO_ADD_COL, folder['auto_add'])
        self.table.blockSignals(False)

        ignored = len(self.db.get_ignored_files(self.album_id))
        self.btn_restore.setText(f"Restore Ignored Files ({ignored})")
        self.btn_restore.setEnabled(ignored > 0)

    def _set_check(self, row: int, col: int, checked: bool):
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                      | Qt.ItemFlag.ItemIsSelectable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.table.setItem(row, col, item)

    def _is_checked(self, row: int, col: int) -> bool:
        return self.table.item(row, col).checkState() == Qt.CheckState.Checked

    def _on_item_changed(self, item):
        row = item.row()
        self.db.save_album_folder(
            self.album_id,
            self.table.item(row, self.PATH_COL).text(),
            self._is_checked(row, self.RECURSIVE_COL),
            [t for col, t in self.TYPE_COLS.items() if self._is_checked(row, col)],
            self._is_checked(row, self.AUTO_ADD_COL),
        )
        self.check_requested = True

    def _add_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Select folder to sync with")
        if not path:
            return
        self.db.save_album_folder(self.album_id, path, True, MEDIA_EXTENSIONS, False)
        self.check_requested = True
        self._load()

    def _remove_selected(self):
        rows = {index.row() for index in self.table.selectionModel().selectedRows()}
        if not rows:
            QMessageBox.information(self, "Nothing Selected", "Please select a folder first.")
            return
        for row in rows:
            self.db.remove_album_folder(self.table.item(row, self.PATH_COL).data(Qt.ItemDataRole.UserRole))
        self._load()

    def _restore_ignored(self):
        self.db.clear_ignored_files(self.album_id)
        self.check_requested = True
        self._load()
