"""The interactive menu changes files only when jellyfix runs with --execute."""

from pathlib import Path

import pytest

from jellyfix.cli import interactive
from jellyfix.cli.interactive import InteractiveCLI
from jellyfix.core.subtitle_manager import SubtitleManager
from jellyfix.utils import config as config_module
from jellyfix.utils.config import Config

VIDEO = "movie.name.2023.1080p.mkv"


def _answer(value):
    return lambda *args, **kwargs: type("Question", (), {"ask": lambda self: value})()


@pytest.fixture
def library(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    folder = tmp_path / "library"
    folder.mkdir()
    (folder / VIDEO).write_bytes(b"")
    monkeypatch.setattr(InteractiveCLI, "_select_directory", lambda self: folder)
    monkeypatch.setattr(interactive.questionary, "confirm", _answer(True))
    monkeypatch.setattr(interactive.questionary, "press_any_key_to_continue", _answer(None))
    return folder


def _cli(monkeypatch, *, dry_run: bool) -> InteractiveCLI:
    config = Config(dry_run=dry_run, fetch_metadata=False)
    monkeypatch.setattr(config_module, "_config", config)
    return InteractiveCLI(config)


def test_process_files_dry_run_keeps_files(library, monkeypatch):
    _cli(monkeypatch, dry_run=True)._process_files()

    assert [p.name for p in library.iterdir()] == [VIDEO]


def test_process_files_execute_moves_files(library, monkeypatch):
    _cli(monkeypatch, dry_run=False)._process_files()

    assert not (library / VIDEO).exists()


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "execute"])
def test_download_subtitles_follows_mode(library, monkeypatch, dry_run):
    downloads = []
    monkeypatch.setattr(SubtitleManager, "is_available", lambda self: True)
    monkeypatch.setattr(SubtitleManager, "resolve_search_titles", lambda self, video, title, **kw: [title])
    monkeypatch.setattr(
        SubtitleManager,
        "download_subtitles_batch",
        lambda self, videos, **kwargs: downloads.append(videos) or {},
    )
    monkeypatch.setattr(interactive.questionary, "checkbox", _answer([library / VIDEO]))

    _cli(monkeypatch, dry_run=dry_run)._download_subtitles_menu()

    assert downloads == ([] if dry_run else [[library / VIDEO]])
