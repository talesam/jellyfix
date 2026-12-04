"""Tests for the GUI's manual TMDB correction of one video."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jellyfix.core.metadata import Metadata
from jellyfix.core.renamer import Renamer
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
    window = SimpleNamespace(
        logger=Mock(), operations_handler=SimpleNamespace(current_directory=tmp_path)
    )

    JellyfixMainWindow._replan_video_ops(
        window, operations, tmp_path / "Alien.1979.720p.mkv", ALIEN, renamer
    )

    sources = [op.source for op in operations]
    assert len(sources) == len(set(sources))
    assert not any("Aliens" in str(op.destination) for op in operations)
    alien_folders = {
        op.destination.parent.name for op in operations if op.source.name.startswith("Alien")
    }
    assert alien_folders == {"Alien (1979) [tmdbid-348]"}
    assert heat_nfo in operations
