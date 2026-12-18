"""Tests for the Nautilus extension, loaded with a stand-in gi.repository."""

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

EXTENSION = (
    Path(__file__).resolve().parent.parent
    / "usr"
    / "share"
    / "nautilus-python"
    / "extensions"
    / "jellyfix_extension.py"
)


class _FileInfo:
    def __init__(self, uri: str):
        self.uri = uri

    def get_uri(self) -> str:
        return self.uri

    def is_directory(self) -> bool:
        return True


@pytest.fixture
def extension(monkeypatch):
    """The extension module, imported without Nautilus or GTK."""
    repository = types.ModuleType("gi.repository")
    repository.GObject = types.SimpleNamespace(GObject=type("GObject", (), {}))
    repository.Nautilus = types.SimpleNamespace(
        MenuProvider=type("MenuProvider", (), {}), MenuItem=object, FileInfo=object
    )
    gi = types.ModuleType("gi")
    gi.require_version = lambda namespace, version: None
    gi.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)

    spec = importlib.util.spec_from_file_location("jellyfix_extension", EXTENSION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _count(extension, *folders):
    return extension.JellyfixExtension()._count_media_in_folders([_FileInfo(f) for f in folders])


def test_folder_scan_counts_media(extension, tmp_path):
    season = tmp_path / "Show" / "Season 01"
    season.mkdir(parents=True)
    (season / "Show - S01E01.mkv").write_bytes(b"")
    (season / "Show - S01E01.por.srt").write_bytes(b"")
    (tmp_path / "Show" / "Movie.mp4").write_bytes(b"")
    hidden = tmp_path / "Show" / ".trash"
    hidden.mkdir()
    (hidden / "old.mkv").write_bytes(b"")

    assert _count(extension, (tmp_path / "Show").as_uri()) == (2, 1)


def test_folder_scan_stops_past_entry_limit(extension, tmp_path, monkeypatch):
    monkeypatch.setattr(extension, "FOLDER_SCAN_MAX_SECONDS", 60)
    for index in range(extension.FOLDER_SCAN_MAX_ENTRIES + 1):
        (tmp_path / f"{index}.mkv").write_bytes(b"")

    assert _count(extension, tmp_path.as_uri()) is None


def test_folder_scan_stops_past_time_limit(extension, tmp_path, monkeypatch):
    monkeypatch.setattr(extension, "FOLDER_SCAN_MAX_SECONDS", -1)
    (tmp_path / "movie.mkv").write_bytes(b"")

    assert _count(extension, tmp_path.as_uri()) is None


def test_folder_scan_refuses_remote_folder(extension):
    assert _count(extension, "smb://server/share/Movies") is None


def test_launch_logs_to_private_state_file(extension, tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    launched = []
    monkeypatch.setattr(
        extension.subprocess,
        "Popen",
        lambda cmd, stdout, stderr, **kwargs: launched.append(os.readlink(f"/proc/self/fd/{stdout.fileno()}")),
    )
    media = tmp_path / "Movies"
    media.mkdir()

    extension.JellyfixExtension()._launch_application(None, [_FileInfo(media.as_uri())])

    log = state / "jellyfix" / "nautilus.log"
    assert launched == [str(log)]
    assert log.stat().st_mode & 0o777 == 0o600
    assert str(media) in log.read_text(encoding="utf-8")
    assert str(media) not in capsys.readouterr().out


def test_launch_without_writable_log_still_starts(extension, tmp_path, monkeypatch):
    blocked = tmp_path / "state"
    blocked.write_bytes(b"")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocked))
    launched, errors = [], []
    monkeypatch.setattr(extension.subprocess, "Popen", lambda cmd, stdout, stderr, **kwargs: launched.append(stdout))
    monkeypatch.setattr(
        extension.JellyfixExtension, "_show_error_notification", lambda self, title, message: errors.append(title)
    )
    media = tmp_path / "Movies"
    media.mkdir()

    extension.JellyfixExtension()._launch_application(None, [_FileInfo(media.as_uri())])

    assert launched == [extension.subprocess.DEVNULL]
    assert errors == []
