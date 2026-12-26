"""Show a file selected in the system file manager (Explorer, Finder, Nautilus, ...)."""
import logging
import os
import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices

logger = logging.getLogger(__name__)

# How long the UI may wait for the file manager to answer
_REPLY_TIMEOUT = 2


def show_in_file_manager(file_path: str) -> bool:
    """
    Open the folder containing file_path with the file selected.

    Falls back to just opening the folder when selecting is not supported.
    Returns False if the file does not exist or nothing could be opened.
    """
    path = os.path.abspath(file_path)
    if not os.path.exists(path):
        return False

    if sys.platform == "win32":
        selected = _select_windows(path)
    elif sys.platform == "darwin":
        selected = _run(["open", "-R", path])
    else:
        selected = _select_linux(path)

    if selected:
        return True
    return QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


def _select_windows(path: str) -> bool:
    # Explorer parses its own command line and needs the quotes around the path
    # only, which list arguments would not produce. Quotes are not allowed in
    # Windows file names, so the path cannot break out of them.
    try:
        subprocess.Popen(f'explorer /select,"{path}"')
    except OSError as e:
        logger.warning("Could not start Explorer: %s", e)
        return False
    # Explorer exits with 1 even on success, so its exit code says nothing
    return True


def _select_linux(path: str) -> bool:
    # Implemented by Nautilus, Dolphin, Nemo, Caja, Thunar and others.
    # as_uri() also escapes commas, which dbus-send would split the array on.
    return _run([
        "dbus-send", "--session", "--print-reply",
        "--dest=org.freedesktop.FileManager1",
        "/org/freedesktop/FileManager1",
        "org.freedesktop.FileManager1.ShowItems",
        f"array:string:{Path(path).as_uri()}",
        "string:",
    ])


def _run(command: list) -> bool:
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except OSError as e:
        logger.warning("Could not run %s: %s", command[0], e)
        return False
    try:
        return process.wait(timeout=_REPLY_TIMEOUT) == 0
    except subprocess.TimeoutExpired:
        # Still starting up. Leave it running, as D-Bus drops the request
        # if the sender disconnects before the file manager is ready.
        return True
