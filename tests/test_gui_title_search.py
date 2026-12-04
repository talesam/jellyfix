"""Tests for the GUI's manual TMDB title search."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jellyfix.gui.windows.search_dialog import SearchDialog, metadata_from_result

DARK = {"id": 70523, "name": "Dark", "first_air_date": "2017-12-01", "poster_path": "/d.jpg"}


@pytest.mark.parametrize(("is_movie", "media_type"), [(True, "movie"), (False, "tvshow")])
def test_result_keeps_search_kind(is_movie, media_type):
    metadata = metadata_from_result(DARK, is_movie)

    assert (metadata.title, metadata.year, metadata.tmdb_id) == ("Dark", 2017, 70523)
    assert metadata.media_type == media_type


def test_apply_uses_result_kind():
    selected = metadata_from_result(DARK, is_movie=False)
    dialog = SimpleNamespace(
        selected_item=SimpleNamespace(metadata=selected),
        movie_toggle=SimpleNamespace(get_active=lambda: True),
        on_select=Mock(),
        close=Mock(),
    )

    SearchDialog._on_select_clicked(dialog, None)

    dialog.on_select.assert_called_once_with(selected)
    assert dialog.on_select.call_args.args[0].media_type == "tvshow"


def test_stale_results_are_dropped():
    dialog = SimpleNamespace(_generation=2, results_flowbox=Mock(), spinner=Mock())

    SearchDialog._show_results(dialog, [metadata_from_result(DARK, False)], generation=1)

    dialog.results_flowbox.append.assert_not_called()


@pytest.mark.parametrize(
    ("source", "destination", "offered"),
    [
        ("/lib/movie.2023.mkv", "/lib/Movie (2023)/Movie (2023).mkv", True),
        ("/lib/movie.2023.por.srt", "/lib/Movie (2023)/Movie (2023).por.srt", False),
        ("/lib/Movie.2023", "/Movie (2023)", False),
    ],
    ids=["video", "companion", "folder"],
)
def test_title_search_is_offered_on_video_rows_only(source, destination, offered):
    from pathlib import Path

    from jellyfix.core.renamer import RenameOperation
    from jellyfix.gui.widgets.preview_panel import PreviewPanel

    panel = Mock()
    PreviewPanel.show_operation(panel, RenameOperation(Path(source), Path(destination), "rename", "test"))

    panel.search_button.set_visible.assert_called_once_with(offered)


def test_title_search_is_not_offered_on_a_folder_named_like_a_video(tmp_path):
    from jellyfix.core.renamer import RenameOperation
    from jellyfix.gui.widgets.preview_panel import PreviewPanel

    folder = tmp_path / "Movie.2023.mkv"
    folder.mkdir()
    panel = Mock()
    PreviewPanel.show_operation(panel, RenameOperation(folder, tmp_path / "Movie (2023)", "rename", "test"))

    panel.search_button.set_visible.assert_called_once_with(False)


def test_escape_in_the_search_entry_closes_the_dialog():
    from unittest.mock import patch

    dialog = Mock()
    with patch("jellyfix.gui.windows.search_dialog.Gtk") as gtk:
        SearchDialog._build_ui(dialog, is_movie=True)
    handlers = {call.args[0]: call.args[1] for call in gtk.SearchEntry.return_value.connect.call_args_list}
    entry = Mock()

    handlers["stop-search"](entry)

    entry.get_ancestor.return_value.close.assert_called_once_with()
