"""Poster downloads tolerate transient failures without caching errors."""

from unittest.mock import Mock

import pytest
import requests

from jellyfix.core.image_manager import ImageManager
from jellyfix.core.metadata import Metadata
from jellyfix.utils.config import Config, set_config


@pytest.fixture
def image_download(tmp_path, monkeypatch):
    set_config(Config(fetch_metadata=False))
    session = Mock()
    monkeypatch.setattr("jellyfix.utils.http.get_session", lambda *args, **kwargs: session)
    return ImageManager(tmp_path / "cache"), session


@pytest.mark.parametrize("error", [requests.ConnectionError, requests.Timeout])
def test_poster_retries_transient_failure_and_caches_success(image_download, error):
    manager, session = image_download
    response = Mock(content=b"poster image")
    session.get.side_effect = [error("temporary failure"), response]
    metadata = Metadata(title="Movie", tmdb_id=637649, poster_path="/poster.jpg", media_type="movie")

    path = manager.download_poster(metadata)

    assert path.read_bytes() == b"poster image"
    assert session.get.call_count == 2
    response.raise_for_status.assert_called_once_with()
    assert manager.download_poster(metadata) == path
    assert session.get.call_count == 2


def test_poster_stops_after_second_connection_failure(image_download):
    manager, session = image_download
    session.get.side_effect = requests.ConnectionError("unreachable")

    assert (
        manager.download_poster(Metadata(title="Movie", tmdb_id=637649, poster_path="/poster.jpg", media_type="movie"))
        is None
    )
    assert session.get.call_count == 2
    assert manager.cache.index == {}


def test_poster_http_error_fails_once(image_download):
    manager, session = image_download
    session.get.return_value.raise_for_status.side_effect = requests.HTTPError("404")

    assert (
        manager.download_poster(Metadata(title="Movie", tmdb_id=637649, poster_path="/missing.jpg", media_type="movie"))
        is None
    )
    session.get.assert_called_once()
    assert manager.cache.index == {}


def test_default_cache_leaves_subliminal_files(tmp_path, monkeypatch):
    """Guards: destructive cleanup: only the old poster cache is removed."""
    monkeypatch.setattr("pathlib.Path.home", staticmethod(lambda: tmp_path))
    cache_root = tmp_path / ".jellyfix" / "cache"
    cache_root.mkdir(parents=True)
    for name in ("0123abcd.jpg", "index.json", "subliminal.dbm", "oscom_user"):
        (cache_root / name).write_bytes(b"x")

    manager = ImageManager()

    assert manager.cache.cache_dir == cache_root / "images"
    assert sorted(path.name for path in cache_root.iterdir()) == [
        "images",
        "oscom_user",
        "subliminal.dbm",
    ]


def test_movie_and_show_posters_cached_apart(image_download):
    manager, session = image_download
    session.get.side_effect = lambda url: Mock(content=url.encode())
    movie = Metadata(title="Movie", tmdb_id=1399, poster_path="/movie.jpg", media_type="movie")
    show = Metadata(title="Show", tmdb_id=1399, poster_path="/show.jpg", media_type="tvshow")

    movie_poster = manager.download_poster(movie)
    show_poster = manager.download_poster(show)

    assert movie_poster.read_bytes().endswith(b"/movie.jpg")
    assert show_poster.read_bytes().endswith(b"/show.jpg")
    assert manager.get_cached_images("tvshow", 1399)["poster"] == str(show_poster)
