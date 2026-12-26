"""Showing a media file in the system file manager."""
import os
import subprocess

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QLabel

from core import file_manager, preview_handler
from core.file_manager import show_in_file_manager


@pytest.fixture(scope="module")
def app():
    yield QApplication.instance() or QApplication([])


class FakeSystem:
    """Records started commands and opened folders instead of running them."""

    def __init__(self):
        self.commands = []
        self.opened = []
        self.exit_code = 0
        self.error = None

    def popen(self, command, **_kwargs):
        if self.error:
            raise self.error
        self.commands.append(command)
        return self

    def wait(self, timeout=None):
        if self.exit_code is None:
            raise subprocess.TimeoutExpired("command", timeout)
        return self.exit_code

    def open_url(self, url):
        self.opened.append(url.toLocalFile())
        return True


@pytest.fixture
def system(monkeypatch):
    fake = FakeSystem()
    monkeypatch.setattr(file_manager.subprocess, "Popen", fake.popen)
    monkeypatch.setattr(file_manager.QDesktopServices, "openUrl", fake.open_url)
    return fake


@pytest.fixture
def media(tmp_path):
    path = tmp_path / "a, b & ż.png"
    path.write_bytes(b"")
    return path


def test_windows_quotes_only_the_path(system, media, monkeypatch):
    monkeypatch.setattr(file_manager.sys, "platform", "win32")
    system.exit_code = 1  # What Explorer returns on success
    assert show_in_file_manager(str(media))
    assert system.commands == [f'explorer /select,"{media}"']
    assert system.opened == []


def test_macos_reveals_in_finder(system, media, monkeypatch):
    monkeypatch.setattr(file_manager.sys, "platform", "darwin")
    assert show_in_file_manager(str(media))
    assert system.commands == [["open", "-R", str(media)]]
    assert system.opened == []


def test_linux_passes_one_escaped_uri(system, media, monkeypatch):
    monkeypatch.setattr(file_manager.sys, "platform", "linux")
    assert show_in_file_manager(str(media))
    uri = system.commands[0][-2]
    assert uri.startswith("array:string:file:///")
    assert uri.endswith("/a%2C%20b%20%26%20%C5%BC.png")
    assert system.opened == []


@pytest.mark.parametrize("failure", ["exit code", "not installed"])
def test_opens_folder_when_selecting_fails(system, media, monkeypatch, failure):
    monkeypatch.setattr(file_manager.sys, "platform", "linux")
    if failure == "exit code":
        system.exit_code = 1
    else:
        system.error = FileNotFoundError("dbus-send")
    assert show_in_file_manager(str(media))
    assert [os.path.normpath(p) for p in system.opened] == [str(media.parent)]


def test_slow_file_manager_is_not_opened_twice(system, media, monkeypatch):
    monkeypatch.setattr(file_manager.sys, "platform", "linux")
    system.exit_code = None
    assert show_in_file_manager(str(media))
    assert system.opened == []


def test_missing_file_opens_nothing(system, tmp_path):
    assert not show_in_file_manager(str(tmp_path / "gone.png"))
    assert system.commands == [] and system.opened == []


def test_preview_button(app, monkeypatch):
    shown, warnings = [], []
    found = True
    monkeypatch.setattr(preview_handler, "show_in_file_manager",
                        lambda path: shown.append(path) or found)
    monkeypatch.setattr(preview_handler.QMessageBox, "warning",
                        lambda *args: warnings.append(args))
    preview = preview_handler.MediaPreview()
    try:
        preview.show_media(QLabel(), media_path="/media/a.png")
        assert preview.show_in_folder_button.isVisible()
        preview.show_in_folder_button.click()
        assert shown == ["/media/a.png"] and warnings == []

        found = False
        preview.show_in_folder_button.click()
        assert len(warnings) == 1
        assert preview.isVisible()
    finally:
        preview.close()
