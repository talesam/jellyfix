"""Tests for the order and the filtering of the GUI operations list."""

from pathlib import Path
from types import SimpleNamespace

from jellyfix.core.renamer import RenameOperation
from jellyfix.gui.widgets.operations_list import OperationsListView, _FILTER_KINDS, _grouped, _mark_indented, _matches


def _op(name, operation_type="rename", destination=None):
    return RenameOperation(Path("/lib", name), Path("/lib", destination or name), operation_type, "")


def test_subtitles_follow_their_video():
    operations = [
        _op("poster.jpg", "delete"),
        _op("Heat.por.srt"),
        _op("Alien.srt"),
        _op("Heat.mkv"),
        _op("Orphan.eng.srt"),
        _op("Alien.mkv"),
        _op("Alien.eng.srt"),
    ]

    order = [(item.operation.source.name, item.indented) for item in _grouped(operations)]

    assert order == [
        ("Heat.mkv", False),
        ("Heat.por.srt", True),
        ("Alien.mkv", False),
        ("Alien.srt", True),
        ("Alien.eng.srt", True),
        ("Orphan.eng.srt", False),
        ("poster.jpg", False),
    ]


def test_indent_follows_shown_video():
    video, subtitle, other = _grouped([_op("Heat.mkv"), _op("Heat.por.srt"), _op("poster.jpg", "delete")])

    _mark_indented([subtitle, other])
    assert subtitle.indented is False

    _mark_indented([video, subtitle, other])
    assert subtitle.indented is True


def test_subtitle_joins_first_video():
    operations = [_op("Movie.mkv"), _op("Movie 2.mkv"), _op("Movie 2.por.srt")]

    order = [item.operation.source.name for item in _grouped(operations)]

    assert order == ["Movie.mkv", "Movie 2.por.srt", "Movie 2.mkv"]


def test_no_operations_make_no_rows():
    assert _grouped([]) == []


def test_search_ignores_case():
    (item,) = _grouped([_op("heat.1995.mkv", destination="Heat (1995).mkv")])

    assert _matches(item, SimpleNamespace(search="heat (", kinds=()))
    assert _matches(item, SimpleNamespace(search=".1995.", kinds=()))
    assert not _matches(item, SimpleNamespace(search="alien", kinds=()))


def test_type_filter_counts_both():
    items = _grouped(
        [_op("a.mkv", "rename"), _op("b.mkv", "move"), _op("c.mkv", "move_rename"), _op("d.nfo", "delete")]
    )

    def shown(kind):
        filters = SimpleNamespace(search="", kinds=_FILTER_KINDS[kind])
        return [item.operation.source.name for item in items if _matches(item, filters)]

    assert shown("all") == ["a.mkv", "b.mkv", "c.mkv", "d.nfo"]
    assert shown("rename") == ["a.mkv", "c.mkv"]
    assert shown("move") == ["b.mkv", "c.mkv"]
    assert shown("delete") == ["d.nfo"]


def test_moved_selection_keeps_preview():
    item = _grouped([_op("Heat.mkv")])[0]
    shown = []
    widget = SimpleNamespace(
        _selected_item=None, on_operation_selected=lambda operation, position: shown.append(position)
    )

    # A search moves the selected row from position 6 to 0 and back.
    for position in (6, 0, 6):
        selection = SimpleNamespace(get_selected_item=lambda: item, get_selected=lambda p=position: p)
        OperationsListView._on_selection_changed(widget, selection, None)

    assert shown == [6]
