from pathlib import Path
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QTextEdit, QFileDialog, QCheckBox, QGroupBox, QFormLayout,
                             QProgressDialog)
from PyQt6.QtCore import Qt
from db.database import get_database_path
from core.folder_sync import list_media_files
from core.media_workers import MediaAddWorker

class LoadTab(QWidget):
    def __init__(self, media_handler, album_id_getter, db, on_files_added=None):
        super().__init__()
        self.db = db
        self.media_handler = media_handler
        self.album_id_getter = album_id_getter  # Function to get current album_id
        self.on_files_added = on_files_added
        self.worker = None
        self.progress_dialog = None
        self.setup_ui()

    def setup_ui(self):
        """Set up the load interface."""
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)

        # Create button layout
        button_layout = QHBoxLayout()

        # Add files button
        self.btn_add_files = QPushButton("Add Files")
        self.btn_add_files.clicked.connect(self.add_files)
        button_layout.addWidget(self.btn_add_files)

        # Add folder button
        self.btn_add_folder = QPushButton("Add Folder")
        self.btn_add_folder.clicked.connect(self.add_folder)
        button_layout.addWidget(self.btn_add_folder)

        layout.addLayout(button_layout)

        # Create options group box
        options_group = QGroupBox("Folder Load Options")
        options_layout = QFormLayout()

        # Recursive search checkbox
        self.recursive_checkbox = QCheckBox("Recursive search")
        self.recursive_checkbox.setChecked(True)
        options_layout.addRow(self.recursive_checkbox)

        # Image checkbox
        self.images_checkbox = QCheckBox("Images")
        self.images_checkbox.setChecked(True)
        options_layout.addRow(self.images_checkbox)

        # GIF checkbox
        self.gifs_checkbox = QCheckBox("GIFs")
        self.gifs_checkbox.setChecked(True)
        options_layout.addRow(self.gifs_checkbox)

        # Video checkbox
        self.videos_checkbox = QCheckBox("Videos")
        self.videos_checkbox.setChecked(True)
        options_layout.addRow(self.videos_checkbox)

        # Sync checkboxes
        self.sync_checkbox = QCheckBox("Keep this album in sync with the folder")
        self.sync_checkbox.setToolTip(
            "Look for new files in the folder when you first open the album after starting Kura.\n"
            "Manage synced folders in the Albums tab."
        )
        options_layout.addRow(self.sync_checkbox)

        self.auto_add_checkbox = QCheckBox("Add new files without review")
        self.auto_add_checkbox.setToolTip("Otherwise you choose which new files to add each time")
        self.auto_add_checkbox.setEnabled(False)
        self.sync_checkbox.toggled.connect(self.auto_add_checkbox.setEnabled)
        options_layout.addRow(self.auto_add_checkbox)

        options_group.setLayout(options_layout)
        layout.addWidget(options_group)

        # Create log text area
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        paths = [url.toLocalFile() for url in urls]

        allowed_exts = {'.jpg', '.jpeg', '.png', '.gif', '.mp4', '.m4v', '.wmv', '.avi', '.mov', '.mkv', '.webp', '.webm'}
        all_files = []

        for path in paths:
            file_path = Path(path)
            if file_path.is_file():
                ext = file_path.suffix.lower()
                if ext in allowed_exts:
                    all_files.append(file_path)
                else:
                    self.log_text.append(f"Skipped (unsupported type): {file_path}")
            elif file_path.is_dir():
                all_files.extend(self._load_folder(str(file_path)))

        self.process_files(all_files)

    def _get_selected_types(self):
        checkboxes = {
            'image': self.images_checkbox,
            'gif': self.gifs_checkbox,
            'video': self.videos_checkbox,
        }
        return [media_type for media_type, box in checkboxes.items() if box.isChecked()]

    def _load_folder(self, folder):
        """List a folder's media files, and keep the album in sync with it if chosen."""
        media_types = self._get_selected_types()
        recursive = self.recursive_checkbox.isChecked()
        if self.sync_checkbox.isChecked() and media_types:
            self.db.save_album_folder(
                self.album_id_getter(), folder, recursive, media_types,
                self.auto_add_checkbox.isChecked()
            )
            self.log_text.append(f"Album is now synced with: {folder}")
        return list_media_files(folder, media_types, recursive) or []

    def add_files(self):
        """Handle adding individual files."""
        file_filter = "Media files (*.jpg *.jpeg *.png *.gif *.mp4 *.m4v *.wmv *.avi *.mov *.mkv *.webp *.webm)"

        filenames, _ = QFileDialog.getOpenFileNames(
            self,
            "Select media files",
            "",
            file_filter
        )

        self.process_files(filenames)

    def add_folder(self):
        """Handle adding a folder of media files."""
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select folder containing media files"
        )
        if folder:
            self.process_files(self._load_folder(folder))

    def process_files(self, files):
        """Process the selected files and add them to the database using background thread."""
        if not files:
            return

        # Cancel any existing worker
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait()

        # Get current album ID
        album_id = self.album_id_getter()

        # Disable UI controls during processing
        self.btn_add_files.setEnabled(False)
        self.btn_add_folder.setEnabled(False)

        # Create progress dialog for large batches
        if len(files) > 10:
            self.progress_dialog = QProgressDialog(
                "Adding files to database...",
                "Cancel",
                0,
                len(files),
                self
            )
            self.progress_dialog.setWindowModality(Qt.WindowModality.WindowModal)
            self.progress_dialog.setAutoClose(False)
            self.progress_dialog.setAutoReset(False)
            self.progress_dialog.show()

        # Create and start worker
        self.worker = MediaAddWorker(
            files,
            self.media_handler,
            album_id,
            get_database_path()
        )

        # Connect signals
        self.worker.file_processed.connect(self._on_file_processed)
        self.worker.progress.connect(self._on_progress)
        self.worker.finished.connect(self._on_finished)
        if self.progress_dialog:
            self.progress_dialog.canceled.connect(self.worker.cancel)

        # Start worker
        self.worker.start()

    def _on_file_processed(self, file_path, success, message):
        """Handle individual file processing result."""
        if success:
            self.log_text.append(f"Added: {file_path} ({message})")
        else:
            self.log_text.append(f"Skipped: {file_path} ({message})")

    def _on_progress(self, current, total):
        """Update progress dialog."""
        if self.progress_dialog:
            self.progress_dialog.setValue(current)

    def _on_finished(self, added_count, skipped_count):
        """Handle completion of file processing."""
        # Re-enable UI controls
        self.btn_add_files.setEnabled(True)
        self.btn_add_folder.setEnabled(True)

        # Close progress dialog
        if self.progress_dialog:
            self.progress_dialog.close()
            self.progress_dialog = None

        # Add summary
        self.log_text.append(
            f"\nSummary: Added {added_count} files, Skipped {skipped_count} files\n"
        )

        if added_count > 0 and self.on_files_added:
            self.on_files_added()

        # Scroll to bottom
        scrollbar = self.log_text.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

        # Clean up worker
        self.worker = None