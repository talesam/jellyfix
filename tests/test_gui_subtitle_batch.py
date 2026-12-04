"""Tests for the plan rebuilt after the GUI downloads subtitles."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from jellyfix.core.renamer import RenameOperation
from jellyfix.gui.windows.main_window import JellyfixMainWindow

VIDEO = RenameOperation(Path("/m/Alien.mkv"), Path("/m/Alien (1979)/Alien.mkv"), "move", "")


def _summary_response(window, tally, cancelled=False):
    """Run the batch summary and return the response its dialog would emit."""
    with patch("jellyfix.gui.windows.main_window.Adw.AlertDialog") as alert:
        JellyfixMainWindow._on_batch_complete(window, window.batch_progress, [VIDEO], tally, cancelled)
    (_signal, on_response), _ = alert.return_value.connect.call_args
    return on_response


def _window():
    return SimpleNamespace(
        batch_progress={}, _close_batch_progress=Mock(), _rescan=Mock(), _open_manual_subtitle_search=Mock()
    )


@pytest.mark.parametrize(("downloaded", "rescans"), [(0, 0), (2, 1)])
def test_summary_ok_rescans_downloads(downloaded, rescans):
    window = _window()
    tally = {"success": 1, "downloaded": downloaded, "partial_ops": [], "failed_ops": []}

    _summary_response(window, tally)(None, "ok")

    assert window._rescan.call_count == rescans


def test_manual_search_defers_rescan():
    window = _window()
    tally = {"success": 0, "downloaded": 1, "partial_ops": [{"op": VIDEO, "missing": {"eng"}}],
             "failed_ops": []}

    _summary_response(window, tally)(None, "manual")

    window._rescan.assert_not_called()
    window._open_manual_subtitle_search.assert_called_once_with(VIDEO, rescan=True)


@pytest.mark.parametrize(("downloads", "rescans"), [([], 0), ([Path("/m/Alien.por.srt")], 1)])
def test_manual_download_rescans_on_close(downloads, rescans):
    window = SimpleNamespace(_rescan=Mock(), _destroyed=False, _on_manual_subtitle_downloaded=Mock())

    with patch("jellyfix.gui.windows.subtitle_search_dialog.SubtitleSearchDialog") as dialog:
        JellyfixMainWindow._open_manual_subtitle_search(window, VIDEO)
    on_download = dialog.call_args.kwargs["on_download"]
    (_signal, on_closed), _ = dialog.return_value.connect.call_args
    for path in downloads:
        on_download(path)
    window._rescan.assert_not_called()
    on_closed(dialog.return_value)

    assert window._rescan.call_count == rescans


def test_manual_download_after_close_rescans():
    window = SimpleNamespace(_rescan=Mock(), _destroyed=False, _on_manual_subtitle_downloaded=Mock())

    with patch("jellyfix.gui.windows.subtitle_search_dialog.SubtitleSearchDialog") as dialog:
        JellyfixMainWindow._open_manual_subtitle_search(window, VIDEO)
    on_download = dialog.call_args.kwargs["on_download"]
    (_signal, on_closed), _ = dialog.return_value.connect.call_args
    on_closed(dialog.return_value)
    window._rescan.assert_not_called()

    on_download(Path("/m/Alien.por.srt"))

    window._rescan.assert_called_once_with()


def test_late_callbacks_of_a_cancelled_batch_leave_the_next_batch_alone():
    cancelled_batch = {"dialog": Mock(), "status": Mock(), "file": Mock(), "bar": Mock(), "total": 2}
    next_batch = {"dialog": Mock(), "status": Mock(), "file": Mock(), "bar": Mock(), "total": 3}
    window = SimpleNamespace(batch_progress=next_batch, _rescan=Mock())
    window._close_batch_progress = lambda progress=None: JellyfixMainWindow._close_batch_progress(window, progress)
    tally = {"success": 1, "downloaded": 0, "partial_ops": [], "failed_ops": []}

    JellyfixMainWindow._update_batch_status(window, cancelled_batch, 1, "Alien.mkv")
    JellyfixMainWindow._update_batch_progress(window, cancelled_batch, 2)
    with patch("jellyfix.gui.windows.main_window.Adw.AlertDialog"):
        JellyfixMainWindow._on_batch_complete(window, cancelled_batch, [VIDEO], tally, True)
        JellyfixMainWindow._on_batch_error(window, cancelled_batch, "late")

    assert window.batch_progress is next_batch
    for widget in next_batch.values():
        if isinstance(widget, Mock):
            assert not widget.method_calls
