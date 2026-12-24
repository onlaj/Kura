import time
import os
import logging

from PyQt6.QtCore import Qt, QTimer, QObject
from PyQt6.QtGui import QMovie, QKeyEvent
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QLabel, QFrame, QSizePolicy, QCheckBox, QMessageBox,
                             QApplication)

from core.reliability_calculator import ReliabilityCalculator
from core.media_utils import set_file_info, handle_video_single_click, handle_video_events
from core.preview_handler import MediaPreview
from core.media_utils import AspectRatioWidget
from core.video_player import VideoPlayer
from core.file_delete import paths_equal, release_qmediaplayer, release_qmovie
from gui.failed_delete_dialog import FailedDeleteDialog, failed_file_entry
from gui.single_delete import SingleMediaDelete

logger = logging.getLogger(__name__)


class MediaFrame(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameStyle(QFrame.Shape.Box | QFrame.Shadow.Raised)

        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(0)

        # Media display widget (will be set later)
        self.media_widget = None
        self.media_player = None
        self.gif_movie = None  # GIF animation movie player

        # File info label
        self.file_info_label = QLabel()
        self.file_info_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.file_info_label.setStyleSheet("font-size: 10px; color: white;")
        self.layout.addWidget(self.file_info_label)

        # Vote button container
        self.button_container = QWidget()
        self.button_layout = QHBoxLayout(self.button_container)
        self.button_layout.setContentsMargins(0, 0, 0, 0)
        self.button_layout.setSpacing(5)  # Set spacing between buttons

        # Regular Vote button
        self.vote_button = QPushButton("Vote")
        self.vote_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Disable focus
        self.button_layout.addWidget(self.vote_button)

        # Double Vote button
        self.double_vote_button = QPushButton("Double Vote")
        self.double_vote_button.setFixedWidth(80)  # Smaller width
        self.double_vote_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Disable focus
        self.button_layout.addWidget(self.double_vote_button)

        # Delete button
        self.delete_button = QPushButton("Delete")
        self.delete_button.setStyleSheet("background-color: #ff0000; color: white;")
        self.delete_button.setFixedWidth(60)  # Smaller width
        self.delete_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Disable focus
        self.button_layout.addWidget(self.delete_button)

        self.layout.addWidget(self.button_container)

        # Set size policy for the frame
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(400, 400)  # Set a minimum size for the media container

        self.default_style = self.styleSheet()

    def set_file_info(self, file_path):
        set_file_info(file_path, self.file_info_label)

    def set_cooldown_style(self, on_cooldown):
        """Set the button style when on cooldown."""
        if on_cooldown:
            self.vote_button.setStyleSheet("background-color: grey; color: white;")
            self.vote_button.setText("Cooldown...")
            self.double_vote_button.setStyleSheet("background-color: grey; color: white;")
            self.double_vote_button.setText("Cooldown...")
        else:
            self.vote_button.setStyleSheet("")
            self.vote_button.setText("Vote")
            self.double_vote_button.setStyleSheet("")
            self.double_vote_button.setText("Double Vote")

    def flash_winner(self):
        """Create a subtle flash effect for winning media"""
        self.setStyleSheet("QFrame { background-color: rgba(255, 255, 255, 30); }")
        QTimer.singleShot(150, self.reset_style)

    def reset_style(self):
        """Reset frame style after flash"""
        self.setStyleSheet(self.default_style)


class PreloadPair(QObject):
    def __init__(self, media_handler):
        super().__init__()
        self.media_handler = media_handler
        self.left_data = None  # (id, path, rating, votes)
        self.right_data = None
        self.left_media = None  # Loaded media widget
        self.right_media = None
        self.is_loaded = False

    def load_pair(self, left_data, right_data):
        """Load media pair in memory with error handling"""
        try:
            self.left_data = left_data
            self.right_data = right_data
            if left_data and right_data:
                self.left_media = self.media_handler.load_media(left_data[1]) or None
                self.right_media = self.media_handler.load_media(right_data[1]) or None
                self.is_loaded = bool(self.left_media and self.right_media)
            else:
                self.is_loaded = False
        except Exception as e:
            self.is_loaded = False

    def cleanup(self):
        """Clean up loaded media"""
        for media in [self.left_media, self.right_media]:
            self._release_loaded_media(media)
            if isinstance(media, tuple):
                media[0].deleteLater()
            elif media:
                media.deleteLater()
        self.left_media = None
        self.right_media = None
        self.left_data = None
        self.right_data = None
        self.is_loaded = False

    @staticmethod
    def _release_loaded_media(media):
        if isinstance(media, tuple) and media[1] is not None:
            backend = media[1]
            if hasattr(backend, 'setSource'):
                release_qmediaplayer(backend)
            elif hasattr(backend, 'setFileName'):
                release_qmovie(backend)

    def release_path(self, file_path: str):
        """Release backends for a specific file without destroying the pair."""
        for data, media in (
            (self.left_data, self.left_media),
            (self.right_data, self.right_media),
        ):
            if data and paths_equal(data[1], file_path):
                self._release_loaded_media(media)


class VotingTab(QWidget):
    def __init__(self, get_pair_callback, update_ratings_callback, media_handler,
                 ranking_tab, get_total_media_count, get_total_votes,
                 get_album_rating_system=None, get_mean_glicko_phi=None):
        super().__init__()
        self.get_pair_callback = get_pair_callback
        self.update_ratings_callback = update_ratings_callback
        self.media_handler = media_handler
        self.ranking_tab = ranking_tab  # Store reference to RankingTab
        self.preview = MediaPreview(self)
        self.release_callback = None
        self.ui_refresh_callback = None
        self.get_album_rating_system = get_album_rating_system
        self.get_mean_glicko_phi = get_mean_glicko_phi

        self.current_left = None
        self.current_right = None
        self._pair_stale = True
        self._counts_stale = True
        self.last_vote_time = 0
        # Cooldown ends when the next pair is ready, capped at this duration
        self.vote_cooldown = 0.3
        self.cooldown_timer = QTimer(self)
        self.cooldown_timer.setSingleShot(True)
        self.cooldown_timer.timeout.connect(self.end_cooldown)
        self.active_album_id = 1  # Default album
        self._on_cooldown = False

        self.reliability_label = QLabel()
        self.required_votes_label = QLabel()

        self.get_total_media_count = get_total_media_count
        self.get_total_votes = get_total_votes
        self.total_media = 0
        self.total_votes = 0
        self.rating_system = "glicko2"
        self.mean_phi = None

        self.single_click_timer = QTimer(self)
        self.single_click_timer.setSingleShot(True)
        self.single_click_timer.timeout.connect(lambda: handle_video_single_click(self.pending_video_click))
        self.pending_video_click = []

        self.current_pair = PreloadPair(media_handler)
        self.next_pair = PreloadPair(media_handler)
        self.preload_timer = QTimer(self)
        self.preload_timer.setSingleShot(True)
        self.preload_timer.timeout.connect(self._finish_preload)

        # Delayed preload timer
        self.delayed_preload_timer = QTimer(self)
        self.delayed_preload_timer.setSingleShot(True)
        self.delayed_preload_timer.timeout.connect(self._start_preload)

        self.history_tab = None

        self.autoplay_videos_checkbox = None
        self.autoplay_videos = False

        self.autoloop_videos_checkbox = None
        self.autoloop_videos = False

        # Track deletion errors
        self.deletion_errors = []
        self._single_delete = None

        self.setup_ui()

    def setup_ui(self):
        """Set up the voting interface."""
        layout = QVBoxLayout(self)

        # Status label
        self.status_label = QLabel()
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet("font-size: 16px;")
        layout.addWidget(self.status_label)

        # Autoplay and Autoloop checkboxes in a horizontal layout
        checkbox_layout = QHBoxLayout()
        checkbox_layout.setContentsMargins(0, 0, 0, 0) # Minimal top/bottom margins

        self.autoplay_videos_checkbox = QCheckBox("Autoplay Videos")
        self.autoplay_videos_checkbox.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.autoplay_videos_checkbox.stateChanged.connect(self.toggle_autoplay)
        checkbox_layout.addWidget(self.autoplay_videos_checkbox)

        self.autoloop_videos_checkbox = QCheckBox("Autoloop Videos")
        self.autoloop_videos_checkbox.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.autoloop_videos_checkbox.stateChanged.connect(self.toggle_autoloop)
        checkbox_layout.addWidget(self.autoloop_videos_checkbox)

        checkbox_layout.setAlignment(Qt.AlignmentFlag.AlignCenter) # Center the checkboxes horizontally
        layout.addLayout(checkbox_layout) # Add the horizontal layout to the main vertical layout

        # Create horizontal layout for media frames
        media_layout = QHBoxLayout()
        media_layout.setContentsMargins(0, 0, 0, 0)
        media_layout.setSpacing(10)  # Set spacing between media frames

        # Left media frame
        self.left_frame = MediaFrame()
        self.left_frame.vote_button.clicked.connect(
            lambda: self.handle_vote("left", 1))
        self.left_frame.double_vote_button.clicked.connect(
            lambda: self.handle_vote("left", 2))
        self.left_frame.delete_button.clicked.connect(
            lambda: self.handle_delete("left"))
        media_layout.addWidget(self.left_frame, 1)  # Equal stretch for both frames

        # Right media frame
        self.right_frame = MediaFrame()
        self.right_frame.vote_button.clicked.connect(
            lambda: self.handle_vote("right", 1))
        self.right_frame.double_vote_button.clicked.connect(
            lambda: self.handle_vote("right", 2))
        self.right_frame.delete_button.clicked.connect(
            lambda: self.handle_delete("right"))
        media_layout.addWidget(self.right_frame, 1)  # Equal stretch for both frames

        layout.addLayout(media_layout)

        # Skip button
        self.skip_button = QPushButton("Skip Pair")
        self.skip_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Disable focus
        self.skip_button.clicked.connect(self.load_new_pair)
        layout.addWidget(self.skip_button)

        #  Reliability info widgets
        reliability_layout = QHBoxLayout()

        self.reliability_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reliability_label.setStyleSheet("color: #AAAAAA;")
        reliability_layout.addWidget(self.reliability_label)

        self.required_votes_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.required_votes_label.setStyleSheet("color: #AAAAAA;")
        reliability_layout.addWidget(self.required_votes_label)

        layout.addLayout(reliability_layout)

        # Enable focus for keyboard events
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()  # Ensure widget has focus on tab activation

    def toggle_autoplay(self, state):
        """Toggle autoplay videos state."""
        self.autoplay_videos = state == Qt.CheckState.Checked.value

    def toggle_autoloop(self, state):
        """Toggle autoloop videos state and apply to current videos."""
        self.autoloop_videos = state == Qt.CheckState.Checked.value
        for frame_widget in [self.left_frame, self.right_frame]:
            # frame_widget.media_widget is AspectRatioWidget if media is loaded
            if frame_widget.media_widget and hasattr(frame_widget.media_widget, 'layout') and frame_widget.media_widget.layout().count() > 0:
                inner_widget = frame_widget.media_widget.layout().itemAt(0).widget()
                if isinstance(inner_widget, VideoPlayer):
                    inner_widget.setLooping(self.autoloop_videos)

    def set_history_tab(self, history_tab):
        """Set reference to history tab"""
        self.history_tab = history_tab

    def eventFilter(self, obj, event):
        """Handle video widget events using shared utility."""
        handled = handle_video_events(
            event, obj,
            self.single_click_timer,
            self.pending_video_click,
            self.show_preview
        )
        if handled:
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent):
        """Handle keyboard voting using arrow keys."""
        if event.key() == Qt.Key.Key_Left:
            self.handle_vote("left", 1)  # Regular vote for left image
        elif event.key() == Qt.Key.Key_Right:
            self.handle_vote("right", 1)  # Regular vote for right image

    def load_new_pair(self):
        """Load initial pairs"""
        if not self.active_album_id:
            self.status_label.setText("No active album selected")
            self.disable_voting()
            self._pair_stale = True
            return

        # Retrieve first media pair
        media_pair = self.get_pair_callback(self.active_album_id)
        if not media_pair or None in media_pair:
            self._clear_frames()
            self.status_label.setText("No media items in this album")
            self.disable_voting()
            self.left_frame.button_container.hide()
            self.right_frame.button_container.hide()
            self.skip_button.hide()

            # Hide file info label
            self.left_frame.file_info_label.hide()
            self.right_frame.file_info_label.hide()

            # Stay stale so a later visit retries after files are added
            self._pair_stale = True
            return

        self.status_label.setText("")

        self.left_frame.button_container.show()
        self.right_frame.button_container.show()
        self.skip_button.show()
        self.left_frame.file_info_label.show()
        self.right_frame.file_info_label.show()


        # Load and display current media pair
        self.current_pair.load_pair(*media_pair)
        self._display_current_pair()

        # Schedule preloading next pair with delay
        self.delayed_preload_timer.start(100)

    def _start_preload(self):
        """Start preloading next pair in the background"""
        media_pair = self.get_pair_callback(self.active_album_id)
        if media_pair and None not in media_pair:
            # Use a new timer to enable voting once preload is complete
            QTimer.singleShot(0, lambda: self._do_preload(media_pair))

    def _do_preload(self, media_pair):
        """ Perform media preloading"""
        self.next_pair.load_pair(*media_pair)
        self.enable_voting()

    def _display_current_pair(self):
        """Display current pair in frames"""
        if not self.current_pair.is_loaded:
            return

        # Clear existing media from frames
        self._clear_frames()

        def setup_frame(frame, media, path):
            """Helper function to set up a single frame with its media"""
            if not media:
                frame.file_info_label.setText(f"Failed to load: {path}")
                frame.media_widget = None
                return

            if isinstance(media, tuple):
                frame.media_widget = media[0]

                if isinstance(media[1], QMovie):  # GIF
                    frame.gif_movie = media[1]
                    frame.layout.insertWidget(0, media[0])
                    media[0].mousePressEvent = lambda e, p=path: self.show_preview(p)
                else:  # Video
                    frame.media_player = media[1]
                    frame.layout.insertWidget(0, media[0])

                    # Set video-specific properties
                    frame.media_widget.setProperty('is_video', True)
                    frame.media_widget.setProperty('media_player', frame.media_player)
                    frame.media_widget.setProperty('media_path', path)
                    frame.media_widget.installEventFilter(self)

                    # Get the VideoPlayer instance from AspectRatioWidget (media[0])
                    # media[0] is AspectRatioWidget, its child is VideoPlayer
                    actual_video_player_widget = media[0].layout().itemAt(0).widget()
                    if isinstance(actual_video_player_widget, VideoPlayer):
                        actual_video_player_widget.setLooping(self.autoloop_videos)
                        
                        if self.autoplay_videos:
                            # Use request_autoplay() which waits for media to be ready before playing
                            # This prevents audio from playing while video rendering isn't ready
                            actual_video_player_widget.request_autoplay()
            else:
                frame.media_widget = media

            if frame.media_widget:
                frame.layout.insertWidget(0, frame.media_widget)
                frame.media_widget.mousePressEvent = lambda e, p=path: self.show_preview(p)
            else:
                frame.file_info_label.setText(f"Failed to load: {path}")

            frame.set_file_info(path)

        # Set up left frame
        left_path = self.current_pair.left_data[1] if self.current_pair.left_data else ""
        setup_frame(self.left_frame, self.current_pair.left_media, left_path)

        # Set up right frame
        right_path = self.current_pair.right_data[1] if self.current_pair.right_data else ""
        setup_frame(self.right_frame, self.current_pair.right_media, right_path)

        self._pair_stale = False

    def _clear_frames(self):
        """Clear media from frames"""
        for frame in [self.left_frame, self.right_frame]:
            if frame.media_widget:
                if frame.media_player:
                    release_qmediaplayer(frame.media_player)
                    frame.media_player.deleteLater()
                if frame.gif_movie:
                    release_qmovie(frame.gif_movie)
                    frame.gif_movie.deleteLater()
                frame.media_widget.deleteLater()
                frame.media_widget = None
                frame.media_player = None
                frame.gif_movie = None

    def set_active_album(self, album_id: int):
        """Switch album and mark counts/pair stale. Load happens on tab visit."""
        self.active_album_id = album_id
        self.mark_stale()

    def mark_stale(self):
        """Mark counts and the current pair as needing a reload."""
        self._counts_stale = True
        self._pair_stale = True
        self.delayed_preload_timer.stop()
        self.preload_timer.stop()
        self.current_pair.cleanup()
        self.next_pair.cleanup()
        self._clear_frames()

    def refresh_if_needed(self):
        """Reload counts and/or pair if they were marked stale."""
        if self._counts_stale:
            self._refresh_counts()
            self._counts_stale = False
        if self._pair_stale:
            self.load_new_pair()

    def _refresh_counts(self):
        """Refresh media and vote counts from database"""
        self.total_media = self.get_total_media_count(self.active_album_id)
        self.total_votes = self.get_total_votes(self.active_album_id)
        if self.get_album_rating_system:
            self.rating_system = self.get_album_rating_system(self.active_album_id) or "glicko2"
        else:
            self.rating_system = "glicko2"
        if self.rating_system != "elo" and self.get_mean_glicko_phi:
            self.mean_phi = self.get_mean_glicko_phi(self.active_album_id)
        else:
            self.mean_phi = None
        self.update_reliability_info()

    def update_reliability_info(self):
        """Update reliability information using cached values"""
        if self.total_media == 0:
            current_reliability = 0.0
            target = None
        else:
            current_reliability = ReliabilityCalculator.calculate_reliability(
                self.total_media,
                self.total_votes,
                rating_system=self.rating_system,
                mean_phi=self.mean_phi,
            )
            # Determine next target based on current reliability
            if current_reliability < 85:
                target = 85
            elif current_reliability < 94:
                target = 94
            else:
                target = None

        # Update reliability labels
        reliability_text = f"Current Reliability: {current_reliability:.1f}%"

        if target:
            needed_votes = ReliabilityCalculator.calculate_required_votes(
                self.total_media,
                target,
                rating_system=self.rating_system,
                mean_phi=self.mean_phi,
            )
            remaining = max(0, needed_votes - self.total_votes)
            votes_text = f"Votes to {target}%: {remaining}"
        else:
            if self.total_media == 0:
                votes_text = "Add media to calculate reliability"
            else:
                votes_text = "Maximum Reliability (94%) Reached!"

        self.reliability_label.setText(reliability_text)
        self.required_votes_label.setText(votes_text)

    def show_preview(self, media_path, media_player=None):
        """Show media preview overlay"""
        media = self.media_handler.load_media(media_path)
        self.media_handler.pause_all_videos()
        if isinstance(media, AspectRatioWidget):
            self.preview.show_media(media, media_path=media_path)
        elif isinstance(media, tuple) and media[0].__class__.__name__ == 'AspectRatioWidget':
            if isinstance(media[1], QMovie):  # GIF
                self.preview.show_media(media[0], gif_movie=media[1], media_path=media_path)
            else:  # Video
                self.preview.show_media(media[0], video_player=media[1], media_path=media_path,
                                        thumbnail_media_player=media_player)

    def handle_vote(self, vote, vote_count):
        """Handle voting for a media item. vote_count>1 applies a stronger single update."""
        if not self.current_pair.is_loaded:
            return

        if self._on_cooldown:
            return

        self.last_vote_time = time.time()
        self._on_cooldown = True
        self.left_frame.set_cooldown_style(True)
        self.right_frame.set_cooldown_style(True)

        # Flash the winning frame
        if vote == "left":
            winner = self.current_pair.left_data
            loser = self.current_pair.right_data
            self.left_frame.flash_winner()
        else:
            winner = self.current_pair.right_data
            loser = self.current_pair.left_data
            self.right_frame.flash_winner()

        # Single DB write: weight amplifies the rating delta without rematch rows
        self.update_ratings_callback(
            winner[0], loser[0], self.active_album_id, weight=vote_count
        )

        self.ranking_tab.set_new_votes_flag()
        self.total_votes += 1
        if self.rating_system != "elo" and self.get_mean_glicko_phi:
            self.mean_phi = self.get_mean_glicko_phi(self.active_album_id)

        # Delay the pair replacement
        QTimer.singleShot(150, self._replace_current_pair)

        # Cap cooldown at vote_cooldown; end early once the next pair is ready
        self.cooldown_timer.start(int(self.vote_cooldown * 1000))
        self.update_reliability_info()

        if self.history_tab:
            self.history_tab.set_needs_refresh()

    def _replace_current_pair(self):
        """Replace current pair with preloaded pair"""
        if self.next_pair.is_loaded:
            self.current_pair.cleanup()
            self.current_pair, self.next_pair = self.next_pair, self.current_pair
            self._display_current_pair()

            # Schedule preload with a slight delay
            self.delayed_preload_timer.start(100)
            # Next pair already shown — release cooldown early
            self.end_cooldown()
        else:
            # If next pair isn't loaded, load new pair
            self.load_new_pair()
            self.end_cooldown()

    def end_cooldown(self):
        """End the cooldown period and revert button styles."""
        self._on_cooldown = False
        self.left_frame.set_cooldown_style(False)
        self.right_frame.set_cooldown_style(False)
        if self.cooldown_timer.isActive():
            self.cooldown_timer.stop()

    def enable_voting(self):
        """Enable voting buttons."""
        self.left_frame.vote_button.setEnabled(True)
        self.right_frame.vote_button.setEnabled(True)
        self.skip_button.setEnabled(True)

    def disable_voting(self):
        """Disable voting buttons."""
        self.left_frame.vote_button.setEnabled(False)
        self.right_frame.vote_button.setEnabled(False)
        self.skip_button.setEnabled(False)

    def _finish_preload(self):
        """Called when preload is complete"""
        if self.next_pair.is_loaded:
            self.enable_voting()

    def handle_delete(self, side):
        """Handle delete button click for left or right media"""
        if not self.current_pair.is_loaded:
            return
        
        if side == "left" and self.current_pair.left_data:
            media_id, file_path, rating, votes = self.current_pair.left_data
            self.confirm_delete(media_id, file_path)
        elif side == "right" and self.current_pair.right_data:
            media_id, file_path, rating, votes = self.current_pair.right_data
            self.confirm_delete(media_id, file_path)

    def confirm_delete(self, media_id: int, file_path: str):
        """Show delete confirmation dialog for a single item."""
        msg = QMessageBox()
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(f"Are you sure you want to delete:\n{os.path.basename(file_path)}?")
        msg.setWindowTitle("Confirm Delete")

        delete_file_checkbox = QCheckBox("Also permanently delete file from disk", msg)
        delete_file_checkbox.setChecked(False)
        msg.setCheckBox(delete_file_checkbox)

        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes |
            QMessageBox.StandardButton.No
        )

        if msg.exec() == QMessageBox.StandardButton.Yes:
            self._start_single_delete(media_id, file_path, delete_file_checkbox.isChecked())

    def _start_single_delete(self, media_id: int, file_path: str, delete_from_disk: bool):
        """
        Delete one item on a worker thread (disk first when requested; the
        database row is removed only if the file is gone). Its album's ratings
        are rebuilt there too, so a large album does not freeze voting.
        """
        if delete_from_disk:
            self._release_for_delete(file_path)
        self._single_delete = SingleMediaDelete(
            self, self.ranking_tab.db.db_path, media_id, file_path, delete_from_disk,
            lambda deleted, error: self._on_single_delete_done(media_id, file_path, deleted, error),
        )

    def _on_single_delete_done(self, media_id: int, file_path: str, deleted: bool, error: str):
        self._single_delete = None
        if deleted:
            # The worker used its own connection: mark views stale, reload this tab
            if self.ui_refresh_callback:
                self.ui_refresh_callback()
            else:
                self.load_new_pair()
            return
        self.deletion_errors.append(failed_file_entry(media_id, file_path, error))
        self._show_deletion_errors()
        if not self.ranking_tab.db.get_media_path(media_id):
            self.load_new_pair()
        else:
            self._reload_current_pair_display()

    def _reload_current_pair_display(self):
        """Reload the current pair after handles were released for a failed disk delete."""
        left = self.current_pair.left_data
        right = self.current_pair.right_data
        if not left or not right:
            self.load_new_pair()
            return
        self.current_pair.cleanup()
        self.current_pair.load_pair(left, right)
        self._display_current_pair()

    def release_media_path(self, file_path: str):
        """Release voting-tab players, GIFs, preload, and preview for a media file."""
        self.media_handler.release_path(file_path)
        for frame, data in (
            (self.left_frame, self.current_pair.left_data),
            (self.right_frame, self.current_pair.right_data),
        ):
            if data and paths_equal(data[1], file_path):
                if frame.gif_movie:
                    release_qmovie(frame.gif_movie)
                if frame.media_player:
                    release_qmediaplayer(frame.media_player)

        self.current_pair.release_path(file_path)
        self.next_pair.release_path(file_path)

        if self.preview.current_media_path and paths_equal(self.preview.current_media_path, file_path):
            self.preview.close()

    def _release_for_delete(self, file_path: str):
        """Release this file everywhere in the app, then let Qt close OS handles."""
        if self.release_callback:
            self.release_callback(file_path)
        else:
            self.release_media_path(file_path)
            QApplication.processEvents()

    def _show_deletion_errors(self):
        """Show the review dialog for files that could not be deleted from disk."""
        if not self.deletion_errors:
            return
        dialog = FailedDeleteDialog(
            self.ranking_tab.db,
            self.deletion_errors,
            parent=self,
            release_callback=self.release_callback or self._release_for_delete,
        )
        if self.ui_refresh_callback:
            dialog.files_changed.connect(self.ui_refresh_callback)
        else:
            dialog.files_changed.connect(self.ranking_tab.refresh_rankings)
        dialog.exec()
        self.deletion_errors.clear()
