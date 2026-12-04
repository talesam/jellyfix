"""Tests for the order and the filtering of the GUI operations list."""

from pathlib import Path
from types import SimpleNamespace

from jellyfix.core.renamer import RenameOperation
from jellyfix.gui.widgets.operations_list import _FILTER_KINDS, _grouped, _matches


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

    order = [(item.operation.source.name, item.follows_video) for item in _grouped(operations)]

    assert order == [
        ("Heat.mkv", False),
        ("Heat.por.srt", True),
        ("Alien.mkv", False),
        ("Alien.srt", True),
        ("Alien.eng.srt", True),
        ("Orphan.eng.srt", False),
        ("poster.jpg", False),
    ]


def test_a_subtitle_goes_to_the_first_video_it_names():
    operations = [_op("Movie.mkv"), _op("Movie 2.mkv"), _op("Movie 2.por.srt")]

    order = [item.operation.source.name for item in _grouped(operations)]

    assert order == ["Movie.mkv", "Movie 2.por.srt", "Movie 2.mkv"]


def test_no_operations_make_no_rows():
    assert _grouped([]) == []


def test_search_matches_source_or_destination_ignoring_case():
    (item,) = _grouped([_op("heat.1995.mkv", destination="Heat (1995).mkv")])

    assert _matches(item, SimpleNamespace(search="heat (", kinds=()))
    assert _matches(item, SimpleNamespace(search=".1995.", kinds=()))
    assert not _matches(item, SimpleNamespace(search="alien", kinds=()))


def test_type_buttons_include_the_operations_that_do_both():
    items = _grouped([_op("a.mkv", "rename"), _op("b.mkv", "move"), _op("c.mkv", "move_rename"), _op("d.nfo", "delete")])

    def shown(kind):
        filters = SimpleNamespace(search="", kinds=_FILTER_KINDS[kind])
        return [item.operation.source.name for item in items if _matches(item, filters)]

    assert shown("all") == ["a.mkv", "b.mkv", "c.mkv", "d.nfo"]
    assert shown("rename") == ["a.mkv", "c.mkv"]
    assert shown("move") == ["b.mkv", "c.mkv"]
    assert shown("delete") == ["d.nfo"]
