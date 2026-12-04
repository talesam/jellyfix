"""Tests for the GUI's manual TMDB correction of one video."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jellyfix.core.metadata import Metadata
from jellyfix.core.renamer import RenameOperation, Renamer
from jellyfix.gui.handlers.operations import OperationsHandler
from jellyfix.gui.windows.main_window import JellyfixMainWindow
from jellyfix.utils.config import Config, set_config

ALIENS = Metadata(title="Aliens", year=1986, tmdb_id=679, media_type="movie")
ALIEN = Metadata(title="Alien", year=1979, tmdb_id=348, media_type="movie")
HEAT = Metadata(title="Heat", year=1995, tmdb_id=949, media_type="movie")
SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello there\n\n"


@pytest.fixture(autouse=True)
def _config(tmp_path):
    config = Config(work_dir=tmp_path, fetch_metadata=True, dry_run=True)
    set_config(config)
    return config


def test_correction_replaces_only_its_files(tmp_path):
    for name in ("Alien.1979.720p.mkv", "Heat.1995.720p.mkv"):
        (tmp_path / name).write_bytes(b"video")
    for name in ("Alien.1979.720p.eng.sdh.srt", "Alien.1979.720p.pt-BR.srt"):
        (tmp_path / name).write_text(SRT, encoding="utf-8")
    (tmp_path / "Heat.1995.720p.nfo").write_text("<movie/>", encoding="utf-8")
    fetcher = Mock()
    fetcher.search_movie.side_effect = lambda title, year=None, **_: (
        ALIENS if title.startswith("Alien") else HEAT
    )
    renamer = Renamer(metadata_fetcher=fetcher)
    operations = renamer.plan_operations(tmp_path)
    heat_nfo = next(op for op in operations if op.source.name == "Heat.1995.720p.nfo")

    OperationsHandler(window=None)._replan_video_ops(
        operations, tmp_path / "Alien.1979.720p.mkv", ALIEN, renamer, tmp_path
    )

    sources = [op.source for op in operations]
    assert len(sources) == len(set(sources))
    assert not any("Aliens" in str(op.destination) for op in operations)
    alien_folders = {
        op.destination.parent.name for op in operations if op.source.name.startswith("Alien")
    }
    assert alien_folders == {"Alien (1979) [tmdbid-348]"}
    assert heat_nfo in operations


def _correct(fetcher, work_dir, corrections):
    """Plan ``work_dir`` and apply ``corrections`` as the GUI's planning worker does."""
    handler = OperationsHandler(window=None)
    handler._metadata_fetcher = fetcher
    operations = Renamer(metadata_fetcher=fetcher).plan_operations(work_dir)
    handler._correct(operations, corrections, work_dir)
    return operations


def test_rescan_keeps_manual_choice(tmp_path):
    (tmp_path / "Alien.1979.720p.mkv").write_bytes(b"video")
    fetcher = Mock()
    fetcher.search_movie.return_value = ALIENS

    operations = _correct(fetcher, tmp_path, {tmp_path / "Alien.1979.720p.mkv": ALIEN})

    assert [op.destination.parent.name for op in operations] == ["Alien (1979) [tmdbid-348]"]


def test_correction_drops_stale_folder_rename(tmp_path):
    chosen = tmp_path / "Aliens (1986)"
    chosen.mkdir()
    (chosen / "alien.1979.720p.mkv").write_bytes(b"video")
    fetcher = Mock()
    fetcher.search_movie.return_value = ALIENS
    planned = Renamer(metadata_fetcher=fetcher).plan_operations(chosen)
    assert any(op.source == chosen for op in planned)

    operations = _correct(fetcher, chosen, {chosen / "alien.1979.720p.mkv": ALIEN})

    assert not any(op.source == chosen for op in operations)
    assert [op.destination.parent for op in operations] == [chosen / "Alien (1979) [tmdbid-348]"]


def test_correction_keeps_linked_folder(tmp_path):
    real = tmp_path / "downloads" / "Alien.1979"
    real.mkdir(parents=True)
    (real / "Alien.1979.720p.mkv").write_bytes(b"video")
    chosen = tmp_path / "library" / "Alien.1979"
    chosen.parent.mkdir()
    chosen.symlink_to(real)
    fetcher = Mock()
    fetcher.search_movie.return_value = ALIENS

    operations = _correct(fetcher, chosen, {chosen / "Alien.1979.720p.mkv": ALIEN})

    assert not any(op.source == real for op in operations)
    assert [op.destination.parent for op in operations] == [real / "Alien (1979) [tmdbid-348]"]


def _opening_window():
    return SimpleNamespace(
        _start_scan=Mock(), _report_open_failure=Mock(), _is_busy=lambda: False, get_visible_dialog=lambda: None
    )


def test_open_paths_scans_common_folder(tmp_path):
    first = tmp_path / "Movies" / "Alien"
    second = tmp_path / "Movies" / "Heat.1995.mkv"
    first.mkdir(parents=True)
    second.write_bytes(b"video")
    window = _opening_window()

    JellyfixMainWindow.load_paths(window, [first, second, tmp_path / "gone.mkv"])

    window._start_scan.assert_called_once_with(tmp_path / "Movies", [first, second])
    window._report_open_failure.assert_called_once()


def test_open_paths_refuses_missing_only(tmp_path):
    window = _opening_window()

    JellyfixMainWindow.load_paths(window, [tmp_path / "gone"])

    window._start_scan.assert_not_called()
    window._report_open_failure.assert_called_once()


def test_open_paths_scans_one_folder_whole(tmp_path):
    window = _opening_window()

    JellyfixMainWindow.load_paths(window, [tmp_path])

    window._start_scan.assert_called_once_with(tmp_path)


def test_choice_planned_in_worker(tmp_path):
    video = RenameOperation(tmp_path / "Alien.1979.mkv", tmp_path / "Aliens (1986)" / "Aliens.mkv", "move", "")
    window = SimpleNamespace(
        logger=Mock(),
        show_loading=Mock(),
        _manual_metadata={},
        operations_handler=SimpleNamespace(operations=[video], correct_operations=Mock()),
    )

    JellyfixMainWindow._on_metadata_changed(window, video, ALIEN)

    window.show_loading.assert_called_once()
    operations, corrections = window.operations_handler.correct_operations.call_args.args
    assert operations == [video]
    assert corrections == {video.source: ALIEN}


def test_failed_correction_drops_choice(tmp_path):
    video = RenameOperation(tmp_path / "Alien.1979.mkv", tmp_path / "Aliens (1986)" / "Aliens.mkv", "move", "")
    window = SimpleNamespace(
        logger=Mock(),
        show_loading=Mock(),
        _manual_metadata={},
        operations_handler=SimpleNamespace(operations=[video], correct_operations=Mock()),
    )
    window._restore_manual_choices = lambda *args, **kwargs: JellyfixMainWindow._restore_manual_choices(
        window, *args, **kwargs
    )
    JellyfixMainWindow._on_metadata_changed(window, video, ALIEN)

    window.operations_handler.correct_operations.call_args.kwargs["failed_callback"]()

    assert window._manual_metadata == {}


def test_unusable_choice_keeps_plan(tmp_path):
    clip = tmp_path / "clip.mkv"
    window = SimpleNamespace(
        hide_loading=Mock(), _show_toast=Mock(), _manual_metadata={clip: ALIEN}, operations_list=Mock()
    )

    window._restore_manual_choices = lambda *args, **kwargs: JellyfixMainWindow._restore_manual_choices(
        window, *args, **kwargs
    )
    JellyfixMainWindow._on_correction_planned(window, clip, HEAT, {clip: ALIENS}, [], {})

    window._show_toast.assert_called_once()
    window.operations_list.set_operations.assert_not_called()
    assert window._manual_metadata == {clip: ALIENS}


def test_rescan_during_correction_keeps_it(tmp_path):
    video = RenameOperation(tmp_path / "Alien.1979.mkv", tmp_path / "Aliens (1986)" / "Aliens.mkv", "move", "")
    handler = SimpleNamespace(operations=[video], correct_operations=Mock(), generate_operations=Mock())
    window = SimpleNamespace(
        logger=Mock(),
        show_loading=Mock(),
        _manual_metadata={},
        selected_folders=[],
        selected_files=[],
        on_operations_generated=Mock(),
        operations_handler=handler,
    )
    JellyfixMainWindow._on_metadata_changed(window, video, ALIEN)

    JellyfixMainWindow.on_scan_complete(window, SimpleNamespace(total_files=1))

    assert handler.generate_operations.call_args.kwargs["corrections"] == {video.source: ALIEN}
