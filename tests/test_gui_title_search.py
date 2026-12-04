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
