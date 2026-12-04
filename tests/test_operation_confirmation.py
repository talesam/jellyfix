"""Tests for the styled operation confirmation summary."""

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from jellyfix.core.renamer import RenameOperation
from jellyfix.gui.windows.main_window import JellyfixMainWindow, execution_problems
from jellyfix.gui.windows.operation_confirmation_window import count_operations


def _operation(operation_type):
    source = Path(f"/media/source-{operation_type}")
    destination = Path(f"/library/destination-{operation_type}")
    return RenameOperation(source, destination, operation_type, "test")


def test_count_operations_groups_all_visual_categories():
    operations = [
        _operation("rename"),
        _operation("move"),
        _operation("move_rename"),
        _operation("move_rename"),
        _operation("delete"),
    ]

    assert count_operations(operations) == {
        "rename": 1,
        "move": 1,
        "move_rename": 2,
        "delete": 1,
    }


def test_count_operations_handles_empty_summary():
    assert count_operations([]) == {}


def test_reset_clears_operations_and_preview():
    window = SimpleNamespace(
        hide_loading=Mock(),
        _close_batch_progress=Mock(),
        operations_list=SimpleNamespace(clear=Mock()),
        operations_handler=SimpleNamespace(
            operations=[object()],
        ),
        preview_panel=SimpleNamespace(clear=Mock()),
        selected_folders=[Path("folder")],
        selected_files=[Path("movie.mp4")],
        dashboard=SimpleNamespace(refresh_recent_libraries=Mock()),
        content_stack=SimpleNamespace(set_visible_child_name=Mock()),
        logger=SimpleNamespace(debug=Mock()),
    )

    JellyfixMainWindow._reset_to_welcome(window)

    window.operations_list.clear.assert_called_once_with()
    window.preview_panel.clear.assert_called_once_with()
    assert window.operations_handler.operations == []
    window.content_stack.set_visible_child_name.assert_called_once_with("welcome")


def test_execution_completion_resets_before_centered_success():
    window = SimpleNamespace(
        hide_loading=Mock(),
        logger=SimpleNamespace(success=Mock()),
        _reset_to_welcome=Mock(),
        show_success=Mock(),
    )
    results = [object(), object(), object()]
    stats = {"renamed": 2, "moved": 1, "deleted": 0, "failed": 0, "skipped": 0, "reverted": 0}

    JellyfixMainWindow.on_execution_complete(window, results, stats=stats)

    window._reset_to_welcome.assert_called_once_with()
    window.show_success.assert_called_once_with(3)


def test_failed_run_reports_and_replans():
    window = SimpleNamespace(
        hide_loading=Mock(),
        _reset_to_welcome=Mock(),
        show_success=Mock(),
        _rescan=Mock(),
    )
    stats = {"renamed": 0, "moved": 0, "deleted": 0, "failed": 1, "skipped": 0, "reverted": 2}

    with patch("jellyfix.gui.windows.main_window.Adw.AlertDialog") as alert:
        JellyfixMainWindow.on_execution_complete(window, [object()] * 5, stats=stats)

    window._reset_to_welcome.assert_not_called()
    window.show_success.assert_not_called()
    window._rescan.assert_called_once_with()
    alert.return_value.present.assert_called_once_with(window)


def test_partial_run_replans_the_renamed_library(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    from jellyfix.utils.config_manager import ConfigManager

    old = tmp_path / "Movie.Name.2023"
    new = tmp_path / "Movie Name (2023)"
    ConfigManager().add_recent_library(str(old))
    window = SimpleNamespace(
        hide_loading=Mock(),
        _scan=Mock(),
        operations_handler=SimpleNamespace(current_directory=old),
        selected_folders=[old / "Extras"],
        selected_files=[old / "movie.mkv"],
        _manual_metadata={old / "movie.mkv": "chosen"},
    )
    window._follow_renamed_library = lambda work_dir: JellyfixMainWindow._follow_renamed_library(window, work_dir)
    window._rescan = lambda: JellyfixMainWindow._rescan(window)
    window._is_busy = lambda: False
    stats = {"renamed": 2, "moved": 0, "deleted": 0, "failed": 1, "skipped": 0, "reverted": 0}

    with patch("jellyfix.gui.windows.main_window.Adw.AlertDialog"):
        JellyfixMainWindow.on_execution_complete(window, [object()] * 3, stats=stats, work_dir=new)

    window._scan.assert_called_once_with(new)
    assert window.selected_folders == [new / "Extras"]
    assert window.selected_files == [new / "movie.mkv"]
    assert window._manual_metadata == {new / "movie.mkv": "chosen"}
    assert [lib["path"] for lib in ConfigManager().get_recent_libraries()] == [str(new)]


def test_stale_poster_cannot_restore_cleared_preview():
    selected = object()
    preview = SimpleNamespace(
        current_operation=None,
        load_poster=Mock(),
    )
    window = SimpleNamespace(preview_panel=preview)

    JellyfixMainWindow._load_poster_if_current(window, Path("poster.jpg"), selected)
    preview.load_poster.assert_not_called()

    preview.current_operation = selected
    JellyfixMainWindow._load_poster_if_current(window, Path("poster.jpg"), selected)
    preview.load_poster.assert_called_once_with(Path("poster.jpg"))


def test_execution_problems_name_each_count():
    stats = {"failed": 1, "reverted": 3, "skipped": 2}

    counts = [int(re.search(r"\d+", line).group()) for line in execution_problems(stats)]

    assert counts == [1, 3, 2]
    assert execution_problems({"failed": 0, "skipped": 0, "reverted": 0}) == []


def test_poster_kind_follows_plan(tmp_path):
    source = tmp_path / "Dark.2017.1080p.mkv"
    destination = tmp_path / "Dark (2017) [tmdbid-70523]" / "Season 01" / "Dark - S01E01.mkv"
    images = SimpleNamespace(get_cached_images=Mock(return_value={"poster": "/cache/dark.jpg"}))
    window = SimpleNamespace(
        _poster_generation=0,
        logger=Mock(),
        operations_handler=SimpleNamespace(image_manager=images),
        preview_panel=SimpleNamespace(load_poster=Mock()),
    )

    JellyfixMainWindow._try_fetch_poster(window, RenameOperation(source, destination, "move", ""))

    images.get_cached_images.assert_called_once_with("tvshow", 70523)


def test_confirmation_applies_the_list_it_showed():
    from jellyfix.gui.windows.operation_confirmation_window import OperationConfirmationWindow

    shown = [_operation("rename")]
    dialog = SimpleNamespace(operations=shown, on_confirm=Mock(), close=Mock())

    OperationConfirmationWindow._on_apply_clicked(dialog, None)

    dialog.on_confirm.assert_called_once_with(shown)


def test_confirmed_list_is_executed():
    confirmed = [_operation("rename")]
    window = SimpleNamespace(
        logger=SimpleNamespace(info=Mock()),
        show_loading=Mock(),
        on_execution_complete=Mock(),
        operations_handler=SimpleNamespace(operations=[_operation("delete")], execute_operations=Mock()),
    )

    JellyfixMainWindow._execute_operations_with_loading(window, confirmed)

    window.operations_handler.execute_operations.assert_called_once_with(
        operations=confirmed, complete_callback=window.on_execution_complete
    )


def _busy_window(*, confirming=False, loading=False, dialog=None):
    window = SimpleNamespace(
        _confirming=confirming,
        split_view=SimpleNamespace(get_sensitive=lambda: not loading),
        get_visible_dialog=lambda: dialog,
        _report_open_failure=Mock(),
        _start_scan=Mock(),
        _scan=Mock(),
        _destroyed=False,
        _rescan_pending=False,
        operations_handler=SimpleNamespace(current_directory=Path("/library")),
    )
    window._is_busy = lambda: JellyfixMainWindow._is_busy(window)
    window._rescan = lambda: JellyfixMainWindow._rescan(window)
    return window


@pytest.mark.parametrize("busy", [{"confirming": True}, {"loading": True}, {"dialog": object()}])
def test_open_is_refused_while_busy(tmp_path, busy):
    window = _busy_window(**busy)

    JellyfixMainWindow.load_paths(window, [str(tmp_path)])

    window._start_scan.assert_not_called()
    window._report_open_failure.assert_called_once()


def test_toast_file_name_is_plain():
    window = SimpleNamespace(toast_overlay=Mock(), logger=SimpleNamespace(success=Mock()))
    window._show_toast = lambda *args, **kwargs: JellyfixMainWindow._show_toast(window, *args, **kwargs)

    JellyfixMainWindow._on_manual_subtitle_downloaded(window, Path("/lib/Tom & Jerry <1>.por.srt"))

    toast = window.toast_overlay.add_toast.call_args.args[0]
    assert toast.get_use_markup() is False
    assert toast.get_title().endswith("Tom & Jerry <1>.por.srt")


def test_rescan_during_run_waits():
    window = _busy_window(loading=True)

    JellyfixMainWindow._rescan(window)
    window._scan.assert_not_called()

    window.split_view = SimpleNamespace(get_sensitive=lambda: True)
    JellyfixMainWindow._run_deferred_rescan(window)

    window._scan.assert_called_once_with(Path("/library"))
    assert window._rescan_pending is False


def test_success_drops_deferred_rescan():
    window = Mock(_rescan_pending=True)

    JellyfixMainWindow._reset_to_welcome(window)

    assert window._rescan_pending is False


def test_failed_run_plans_again():
    window = SimpleNamespace(hide_loading=Mock(), _rescan=Mock())

    with patch("jellyfix.gui.windows.main_window.Adw.AlertDialog") as alert:
        JellyfixMainWindow.on_execution_failed(window, "disk full")

    alert.return_value.present.assert_called_once_with(window)
    window._rescan.assert_called_once_with()


def test_new_plan_clears_the_preview():
    window = SimpleNamespace(
        hide_loading=Mock(),
        logger=SimpleNamespace(success=Mock()),
        _show_toast=Mock(),
        operations_list=Mock(),
        preview_panel=Mock(),
        content_stack=Mock(),
    )

    JellyfixMainWindow.on_operations_generated(window, [_operation("rename")])

    window.preview_panel.clear.assert_called_once_with()


def test_renamed_library_keeps_the_linked_spelling(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    from jellyfix.utils.config_manager import ConfigManager

    (tmp_path / "disk" / "Movie Name (2023)").mkdir(parents=True)
    (tmp_path / "media").symlink_to(tmp_path / "disk")
    chosen = tmp_path / "media" / "Movie.Name.2023"
    ConfigManager().add_recent_library(str(chosen))
    window = SimpleNamespace(
        operations_handler=SimpleNamespace(current_directory=chosen),
        selected_folders=[],
        selected_files=[chosen / "movie.mkv"],
        _manual_metadata={},
    )

    JellyfixMainWindow._follow_renamed_library(window, (tmp_path / "disk" / "Movie Name (2023)").resolve())

    renamed = tmp_path / "media" / "Movie Name (2023)"
    assert window.operations_handler.current_directory == renamed
    assert window.selected_files == [renamed / "movie.mkv"]
    assert [lib["path"] for lib in ConfigManager().get_recent_libraries()] == [str(renamed)]
