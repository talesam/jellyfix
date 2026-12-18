"""The interactive menu: dry-run unless --execute, and its exit status."""

import os
from pathlib import Path

import pytest

from jellyfix.cli import interactive
from jellyfix.cli.interactive import InteractiveCLI
from jellyfix.cli.non_interactive import NonInteractiveCLI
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


def test_interrupted_confirmation_exits_nonzero(library, monkeypatch):
    monkeypatch.setattr(interactive.questionary, "confirm", _answer(None))
    cli = _cli(monkeypatch, dry_run=False)
    cli.config.work_dir = library

    assert cli.run_direct() == 1
    assert (library / VIDEO).exists()


def test_interrupted_main_menu_exits_nonzero(library, monkeypatch):
    monkeypatch.setattr(interactive.questionary, "select", _answer(None))

    assert _cli(monkeypatch, dry_run=True).run() == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the read-only folder")
def test_menu_exit_reports_failed_operations(library, monkeypatch):
    menu = iter(["process", "exit"])
    monkeypatch.setattr(
        interactive.questionary, "select", lambda *a, **kw: type("Question", (), {"ask": lambda self: next(menu)})()
    )
    library.chmod(0o555)
    try:
        status = _cli(monkeypatch, dry_run=False).run()
    finally:
        library.chmod(0o755)

    assert status == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 000 file")
def test_unreadable_config_keeps_settings_open(library, monkeypatch):
    menu = iter(["metadata", "fetch_metadata", "back", "back"])
    monkeypatch.setattr(
        interactive.questionary, "select", lambda *a, **kw: type("Question", (), {"ask": lambda self: next(menu)})()
    )
    errors = []
    monkeypatch.setattr(interactive, "show_error", errors.append)
    cli = _cli(monkeypatch, dry_run=True)
    config_file = cli.config_manager.config_file
    config_file.write_text('{"fetch_metadata": false}', encoding="utf-8")
    config_file.chmod(0o000)
    try:
        cli._settings_menu()
    finally:
        config_file.chmod(0o600)

    assert len(errors) == 1
    assert cli.config.fetch_metadata is False
    assert config_file.read_text(encoding="utf-8") == '{"fetch_metadata": false}'


def test_interrupted_number_prompt_keeps_value(library, monkeypatch):
    menu = iter(["min_pt_words", "back"])
    monkeypatch.setattr(
        interactive.questionary, "select", lambda *a, **kw: type("Question", (), {"ask": lambda self: next(menu)})()
    )
    monkeypatch.setattr(interactive.questionary, "text", _answer(None))
    cli = _cli(monkeypatch, dry_run=True)

    cli._subtitle_settings_menu()

    assert cli.config.min_pt_words == Config().min_pt_words
    assert not cli.config_manager.config_file.exists()


@pytest.fixture
def media_folder(library, monkeypatch) -> Path:
    """A chosen folder the run renames to its title, ``movie name (2023)``."""
    folder = library / "Movie.Name.2023"
    folder.mkdir()
    (library / VIDEO).rename(folder / VIDEO)
    monkeypatch.setattr(InteractiveCLI, "_select_directory", lambda self: folder)
    return folder


@pytest.mark.parametrize("entry", ["process", "direct", "non-interactive"])
def test_execute_follows_the_renamed_chosen_folder(media_folder, monkeypatch, entry):
    cli = _cli(monkeypatch, dry_run=False)
    cli.config.work_dir = media_folder
    cli.config.auto_confirm = True
    if entry == "process":
        cli._process_files()
    elif entry == "direct":
        cli.run_direct()
    else:
        NonInteractiveCLI(cli.config).run()

    renamed = media_folder.parent / "movie name (2023)"
    assert not media_folder.exists()
    assert cli.config.work_dir == renamed.resolve()
