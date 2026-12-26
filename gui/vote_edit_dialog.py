"""Dialog for changing the winner and the strength of an earlier vote."""
import os

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QDialogButtonBox,
                             QHBoxLayout, QLabel, QToolButton, QVBoxLayout)

from core.media_loader import ThreadedMediaLoader
from core.media_utils import thumbnail_icon

THUMBNAIL_SIZE = QSize(320, 240)


class VoteEditDialog(QDialog):
    """Shows both items of a vote (a row of get_vote_history_page); click one to make it win."""

    def __init__(self, vote, parent=None):
        super().__init__(parent)
        _, timestamp, winner_path, loser_path, winner_id, loser_id, weight = vote
        self._original = (winner_id, weight)
        self.setWindowTitle("Edit Vote")

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Vote from {timestamp}. Click the item that should win:"))

        self.choices = QButtonGroup(self)  # exclusive; button IDs are media IDs
        items_layout = QHBoxLayout()
        for media_id, path in ((winner_id, winner_path), (loser_id, loser_path)):
            button = QToolButton()
            button.setCheckable(True)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(THUMBNAIL_SIZE)
            button.setIcon(thumbnail_icon(None, THUMBNAIL_SIZE))
            button.setFixedWidth(THUMBNAIL_SIZE.width() + 24)
            button.setStyleSheet(
                "QToolButton { border: 3px solid transparent; border-radius: 6px; padding: 6px; }"
                "QToolButton:hover { border-color: palette(mid); }"
                "QToolButton:checked { border-color: #2e9e4f; }"
            )
            button.setToolTip(path)
            button.setProperty("file_name", os.path.basename(path))
            self.choices.addButton(button, media_id)
            items_layout.addWidget(button)
        layout.addLayout(items_layout)

        self.double_vote = QCheckBox("Double vote")
        self.double_vote.setChecked(weight > 1)
        layout.addWidget(self.double_vote)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        self.choices.button(winner_id).setChecked(True)
        self.choices.idToggled.connect(self._update)
        self.double_vote.toggled.connect(self._update)
        self._update()

        self._loader = ThreadedMediaLoader()
        self._loader.media_loaded.connect(self._on_thumbnail_loaded)
        self._loader.load_media_batch(
            [(winner_id, winner_path, None, None), (loser_id, loser_path, None, None)]
        )

    def winner_id(self) -> int:
        return self.choices.checkedId()

    def weight(self) -> int:
        original = self._original[1]
        if self.double_vote.isChecked() == (original > 1):
            return original
        return 2 if self.double_vote.isChecked() else 1

    def _update(self, *_args):
        for button in self.choices.buttons():
            name = button.fontMetrics().elidedText(
                button.property("file_name"), Qt.TextElideMode.ElideMiddle,
                THUMBNAIL_SIZE.width() - 80
            ).replace("&", "&&")
            button.setText(f"Winner: {name}" if button.isChecked() else name)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(
            (self.winner_id(), self.weight()) != self._original
        )

    def _on_thumbnail_loaded(self, result):
        if result.generation == self._loader.generation and result.thumbnail is not None:
            self.choices.button(result.media_id).setIcon(
                thumbnail_icon(result.thumbnail, THUMBNAIL_SIZE, self.devicePixelRatioF())
            )

    def done(self, result):
        self._loader.stop()
        super().done(result)
