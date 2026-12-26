# gui/history_tab.py
import logging
import os
from PyQt6.QtCore import Qt, QEvent, QSize, pyqtSignal
from PyQt6.QtGui import QMovie, QPixmap
from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QTableWidget,
                             QTableWidgetItem, QHeaderView, QLineEdit,
                             QComboBox, QPushButton, QLabel, QAbstractItemView, QMessageBox, QCheckBox)
from core.preview_handler import MediaPreview
from core.media_handler import ScalableLabel
from core.media_loader import PreviewLoader, ThreadedMediaLoader, classify_media, preview_max_edge
from core.media_utils import AspectRatioWidget, thumbnail_icon
from core.file_delete import paths_equal
from gui.vote_edit_dialog import VoteEditDialog
from gui.vote_tasks import VoteDelete, VoteEdit

logger = logging.getLogger(__name__)

THUMBNAIL_SIZE = QSize(128, 96)
EDIT_COLUMN = 4


class HistoryTab(QWidget):
    votes_deleted = pyqtSignal()
    vote_edited = pyqtSignal()

    def __init__(self, db, media_handler):
        super().__init__()
        self.db = db
        self.media_handler = media_handler
        self.preview = MediaPreview(self)
        self._preview_loader = PreviewLoader()
        self._preview_loader.preview_ready.connect(self._on_preview_ready)
        self._preview_request_id = 0
        self.preview.finished.connect(self._on_preview_dialog_closed)
        self._thumbnail_loader = ThreadedMediaLoader()
        self._thumbnail_loader.media_loaded.connect(self._on_thumbnail_loaded)
        self._thumbnail_items = {}  # path -> table items on this page showing it
        self.current_page = 1
        self.active_album_id = 1
        self.sort_by = "timestamp"
        self.sort_order = "DESC"
        self.per_page = 10
        self.search_query = None
        self._is_programmatic_change = False

        self.selected_votes = set()
        self._vote_delete = None  # running background delete
        self._vote_edit = None  # running background edit
        self.current_vote_ids = []  # Track vote IDs on current page
        self._needs_refresh = False  # Flag for tracking refresh need

        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)

        # Controls
        control_layout = QHBoxLayout()

        # Add selection controls
        control_layout.addWidget(QLabel("Selection:"))

        self.select_all_btn = QPushButton("Select All")
        self.select_all_btn.clicked.connect(self.select_all_on_page)
        control_layout.addWidget(self.select_all_btn)

        self.unselect_all_btn = QPushButton("Unselect All")
        self.unselect_all_btn.clicked.connect(self.unselect_all)
        self.unselect_all_btn.hide()  # Start hidden
        control_layout.addWidget(self.unselect_all_btn)

        self.delete_selected_btn = QPushButton("Delete Selected")
        self.delete_selected_btn.clicked.connect(self.delete_selected_votes)
        control_layout.addWidget(self.delete_selected_btn)

        # Search
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search files...")
        self.search_input.textChanged.connect(self.on_search_changed)
        control_layout.addWidget(self.search_input)

        self.show_thumbnails = QCheckBox("Show thumbnails")
        self.show_thumbnails.toggled.connect(self.on_show_thumbnails_toggled)
        control_layout.addWidget(self.show_thumbnails)

        # Add spacer before pagination controls
        control_layout.addStretch()


        control_layout.addWidget(QLabel("Items per page:"))
        self.items_per_page = QComboBox()
        self.items_per_page.addItems(["10", "20", "50", "100"])
        self.items_per_page.setCurrentText("10")
        self.items_per_page.currentTextChanged.connect(self.change_items_per_page)
        control_layout.addWidget(self.items_per_page)

        control_layout.addWidget(QLabel("Page:"))
        self.page_input = QLineEdit()
        self.page_input.setFixedWidth(50)
        self.page_input.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.page_input.textChanged.connect(self.on_page_input_changed)
        control_layout.addWidget(self.page_input)

        self.go_button = QPushButton("Go")
        self.go_button.setFixedWidth(40)
        self.go_button.clicked.connect(self.go_to_page)
        self.go_button.hide()
        control_layout.addWidget(self.go_button)

        # Existing pagination buttons
        self.first_page_btn = QPushButton("<<")
        self.first_page_btn.clicked.connect(self.go_to_first_page)
        self.prev_btn = QPushButton("Previous")
        self.prev_btn.clicked.connect(self.prev_page)
        self.next_btn = QPushButton("Next")
        self.next_btn.clicked.connect(self.next_page)
        self.last_page_btn = QPushButton(">>")
        self.last_page_btn.clicked.connect(self.go_to_last_page)
        self.page_label = QLabel()

        # Add widgets to layout
        control_layout.addWidget(self.first_page_btn)
        control_layout.addWidget(self.prev_btn)
        control_layout.addWidget(self.next_btn)
        control_layout.addWidget(self.last_page_btn)
        control_layout.addWidget(self.page_label)

        layout.addLayout(control_layout)

        # Table
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["", "Date", "Winner", "Loser", ""])
        self.table.horizontalHeader().setSortIndicatorShown(True)
        self.table.horizontalHeader().sectionClicked.connect(self.on_header_clicked)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.cellDoubleClicked.connect(self.show_history_preview)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(EDIT_COLUMN, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setIconSize(THUMBNAIL_SIZE)
        self._text_row_height = self.table.verticalHeader().defaultSectionSize()

        layout.addWidget(self.table)

        self.load_data()

    def set_needs_refresh(self):
        """Mark that the history needs to be refreshed"""
        self._needs_refresh = True

    def refresh_if_needed(self):
        """Refresh the data only if needed"""
        if self._needs_refresh:
            self.load_data()
            self._needs_refresh = False


    def on_show_thumbnails_toggled(self, checked):
        self.table.verticalHeader().setDefaultSectionSize(
            THUMBNAIL_SIZE.height() + 8 if checked else self._text_row_height
        )
        self.load_data()

    def load_data(self):
        self._thumbnail_loader.stop()
        self._thumbnail_items = {}
        self.table.setRowCount(0)
        self.current_vote_ids = []
        history, total = self.db.get_vote_history_page(
            self.active_album_id,
            self.current_page,
            self.per_page,
            self.sort_by,
            self.sort_order,
            self.search_query
        )

        for row_idx, row in enumerate(history):
            self.table.insertRow(row_idx)
            vote_id = row[0]
            self.current_vote_ids.append(vote_id)

            # Checkbox column
            checkbox = QCheckBox()
            checkbox.setChecked(vote_id in self.selected_votes)
            checkbox.stateChanged.connect(lambda state, vid=vote_id: self.update_selected_votes(state, vid))
            self.table.setCellWidget(row_idx, 0, checkbox)

            # Date column
            self.table.setItem(row_idx, 1, QTableWidgetItem(str(row[1])))

            # Winner column
            winner_item = self.create_media_item(row[2])  # Adjusted index for winner path
            self.table.setItem(row_idx, 2, winner_item)

            # Loser column
            loser_item = self.create_media_item(row[3])  # Adjusted index for loser path
            self.table.setItem(row_idx, 3, loser_item)

            # Edit column
            self.table.setCellWidget(row_idx, EDIT_COLUMN, self.create_edit_cell(row))

        if self._thumbnail_items:
            self._thumbnail_loader.load_media_batch(
                [(None, path, None, None) for path in self._thumbnail_items]
            )

        # Update pagination
        total_pages = max(1, (total + self.per_page - 1) // self.per_page)
        self.page_label.setText(f"Page {self.current_page} of {total_pages}")
        self.prev_btn.setEnabled(self.current_page > 1)
        self.next_btn.setEnabled(self.current_page < total_pages)
        self.first_page_btn.setEnabled(self.current_page > 1)
        self.last_page_btn.setEnabled(self.current_page < total_pages)

        self._is_programmatic_change = True
        self.page_input.setText(str(self.current_page))
        self._is_programmatic_change = False
        self.update_selected_buttons()

    def create_media_item(self, path):
        item = QTableWidgetItem(os.path.basename(path))
        item.setData(Qt.ItemDataRole.UserRole, path)
        if self.show_thumbnails.isChecked():
            item.setIcon(thumbnail_icon(None, THUMBNAIL_SIZE))  # reserves the space
            self._thumbnail_items.setdefault(path, []).append(item)
        return item

    def _on_thumbnail_loaded(self, result):
        if result.generation != self._thumbnail_loader.generation or result.thumbnail is None:
            return
        icon = thumbnail_icon(result.thumbnail, THUMBNAIL_SIZE, self.devicePixelRatioF())
        for item in self._thumbnail_items.get(result.file_path, ()):
            item.setIcon(icon)

    def create_edit_cell(self, vote):
        button = QPushButton("Edit")
        button.clicked.connect(lambda _checked, v=vote: self.edit_vote(v))
        cell = QWidget()  # keeps the button its normal height in tall rows
        cell_layout = QHBoxLayout(cell)
        cell_layout.setContentsMargins(4, 0, 4, 0)
        cell_layout.addWidget(button)
        return cell

    def _on_preview_dialog_closed(self, *_args):
        self._preview_loader.cancel()
        self._preview_request_id = 0

    def show_history_preview(self, row, col):
        if col not in [2, 3]:  # Only preview for winner/loser columns
            return

        path = self.table.item(row, col).data(Qt.ItemDataRole.UserRole)
        self.media_handler.pause_all_videos()
        self._preview_loader.cancel()
        media_type = classify_media(path)

        if media_type == 'gif':
            self._present_history_preview(path, self.media_handler.create_gif_widget(path))
            return

        placeholder = QLabel("Loading...")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        placeholder.setStyleSheet("color: white; font-size: 18px;")
        self.preview.show_media(placeholder, media_path=path)
        self._preview_request_id = self._preview_loader.load(
            path, preview_max_edge(self)
        )

    def _on_preview_ready(self, result):
        if result.request_id != self._preview_request_id:
            return
        path = result.file_path
        if result.media_type == 'video':
            try:
                video_player, player = self.media_handler.create_video_player(
                    path, thumbnail=result.image
                )
            except Exception as e:
                logger.error(f"Error creating history preview player for {path}: {e}")
                return
            wrapped = AspectRatioWidget(video_player, result.aspect_ratio)
            self._present_history_preview(path, (wrapped, player))
            return
        if result.media_type == 'image' and result.image is not None and not result.image.isNull():
            pixmap = QPixmap.fromImage(result.image)
            label = ScalableLabel()
            label.setPixmap(pixmap)
            wrapped = AspectRatioWidget(label, result.aspect_ratio)
            self._present_history_preview(path, wrapped)
            return
        media = self.media_handler.load_media(path)
        self._present_history_preview(path, media)

    def _present_history_preview(self, path, media):
        if media is None:
            return
        media_player = None
        widget = None

        if isinstance(media, tuple):
            widget, player = media
            if hasattr(player, 'play'):  # Video player
                media_player = player
            elif isinstance(player, QMovie):  # GIF
                media_player = player

        if widget and media_player:
            widget.installEventFilter(self)
            widget.setProperty('media_player', media_player)
            widget.setProperty('media_path', path)

        self.preview.show_media(widget if widget else media,
                                media_path=path,
                                video_player=media_player if hasattr(media_player, 'play') and not isinstance(media_player, QMovie) else None,
                                gif_movie=media_player if isinstance(media_player, QMovie) else None)

    def release_media_path(self, file_path: str):
        """Close the history preview if it is showing this file."""
        if self.preview.current_media_path and paths_equal(self.preview.current_media_path, file_path):
            self.preview.close()

    def eventFilter(self, obj, event):
        """Handle video widget events in preview"""
        if event.type() == QEvent.Type.MouseButtonPress:
            media_player = obj.property('media_player')
            preview = self.preview

            if event.button() == Qt.MouseButton.LeftButton:
                # Single click - toggle play/pause
                if media_player:
                    if media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                        media_player.pause()
                    else:
                        media_player.play()
                    return True

            # Double click - stop and close
            elif event.type() == QEvent.Type.MouseButtonDblClick:
                if media_player:
                    media_player.stop()
                self.preview.close()
                return True

        return super().eventFilter(obj, event)

    def update_selected_votes(self, state, vote_id):
        if state == Qt.CheckState.Checked.value:
            self.selected_votes.add(vote_id)
        else:
            self.selected_votes.discard(vote_id)

        # Update buttons visibility
        self.unselect_all_btn.setVisible(len(self.selected_votes) > 0)
        self.delete_selected_btn.setVisible(len(self.selected_votes) > 0)

    def unselect_all(self):
        """Deselect all votes across all pages"""
        self.selected_votes.clear()
        self.update_checkboxes()

        # Update buttons visibility
        self.unselect_all_btn.hide()
        self.delete_selected_btn.hide()

    def select_all_on_page(self):
        for vote_id in self.current_vote_ids:
            self.selected_votes.add(vote_id)
        self.update_checkboxes()
        self.update_selected_buttons()

    def update_selected_buttons(self):
        """Update visibility of selection-related buttons"""
        has_selections = len(self.selected_votes) > 0
        self.unselect_all_btn.setVisible(has_selections)
        self.delete_selected_btn.setVisible(has_selections)

    def update_checkboxes(self):
        for row in range(self.table.rowCount()):
            checkbox = self.table.cellWidget(row, 0)
            if checkbox:  # Add null check
                vote_id = self.current_vote_ids[row]
                checkbox.setChecked(vote_id in self.selected_votes)

    def delete_selected_votes(self):
        if not self.selected_votes:
            return

        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Delete {len(self.selected_votes)} votes? This will recalculate the affected album's ratings.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )

        if reply == QMessageBox.StandardButton.Yes:
            # Replays only the affected albums, but that can take seconds
            self._vote_delete = VoteDelete(
                self, self.db.db_path, self.selected_votes, self._on_votes_deleted
            )

    def _on_votes_deleted(self, error: str):
        self._vote_delete = None
        if not error:
            self.selected_votes.clear()
        # Also after an error: the votes may be gone if only the replay failed
        self.current_page = min(self.current_page, self.get_total_pages())
        self.load_data()
        self.votes_deleted.emit()
        if error:
            QMessageBox.critical(self, "Error", f"Failed to delete votes: {error}")

    def edit_vote(self, vote):
        """Let the user change a vote, given as a row of get_vote_history_page."""
        dialog = VoteEditDialog(vote, self)
        accepted = dialog.exec() == VoteEditDialog.DialogCode.Accepted
        winner_id, weight = dialog.winner_id(), dialog.weight()
        dialog.deleteLater()
        if accepted:
            # Replays the album's votes, which can take seconds
            self._vote_edit = VoteEdit(
                self, self.db.db_path, vote[0], winner_id, weight, self._on_vote_edited
            )

    def _on_vote_edited(self, error: str):
        self._vote_edit = None
        scroll_bar = self.table.verticalScrollBar()
        position = scroll_bar.value()
        self.load_data()
        self.table.doItemsLayout()  # updates the scroll range for the new rows
        scroll_bar.setValue(position)
        self.vote_edited.emit()
        if error:
            QMessageBox.critical(self, "Error", f"Failed to edit vote: {error}")

    def change_items_per_page(self, value):
        """Handle changes to items per page selection"""
        self.per_page = int(value)
        self.current_page = 1  # Reset to first page when changing page size
        self.load_data()

    def on_page_input_changed(self):
        """Handle page input changes"""
        if not self._is_programmatic_change and self.page_input.text().strip():
            self.go_button.show()
        else:
            self.go_button.hide()

    def go_to_page(self):
        """Navigate to specified page"""
        try:
            page_number = int(self.page_input.text())
            total_pages = self.get_total_pages()

            if 1 <= page_number <= total_pages:
                self.current_page = page_number
                self.load_data()
                self.go_button.hide()
            else:
                QMessageBox.warning(self, "Invalid Page",
                                    f"Please enter a page number between 1 and {total_pages}.")
        except ValueError:
            QMessageBox.warning(self, "Invalid Input", "Please enter a valid page number.")


    def on_search_changed(self, text):
        self.search_query = text if text.strip() else None
        self.current_page = 1
        self.load_data()

    def prev_page(self):
        if self.current_page > 1:
            self.current_page -= 1
            self.load_data()

    def next_page(self):
        self.current_page += 1
        self.load_data()

    def set_active_album(self, album_id: int):
        self.active_album_id = album_id
        self.set_needs_refresh()

    def on_header_clicked(self, logical_index):
        sort_mapping = {
            1: "timestamp",
            2: "winner",
            3: "loser"
        }
        if logical_index == EDIT_COLUMN:
            # Not sortable; put back the arrow Qt moved here
            sorted_column = next(c for c, name in sort_mapping.items() if name == self.sort_by)
            self.table.horizontalHeader().setSortIndicator(
                sorted_column,
                Qt.SortOrder.DescendingOrder if self.sort_order == "DESC" else Qt.SortOrder.AscendingOrder
            )
            return
        new_sort_by = sort_mapping.get(logical_index, "timestamp")

        if self.sort_by == new_sort_by:
            self.sort_order = "DESC" if self.sort_order == "ASC" else "ASC"
        else:
            self.sort_by = new_sort_by
            self.sort_order = "DESC"

        self.table.horizontalHeader().setSortIndicator(
            logical_index,
            Qt.SortOrder.DescendingOrder if self.sort_order == "DESC" else Qt.SortOrder.AscendingOrder
        )
        self.load_data()

    # New navigation methods
    def go_to_first_page(self):
        self.current_page = 1
        self.load_data()

    def go_to_last_page(self):
        self.current_page = self.get_total_pages()
        self.load_data()

    def get_total_pages(self):
        _, total = self.db.get_vote_history_page(
            self.active_album_id,
            1,  # Any page number since we just need total count
            self.per_page,  # Use the current per_page value
            self.sort_by,
            self.sort_order,
            self.search_query
        )
        return max(1, (total + self.per_page - 1) // self.per_page)