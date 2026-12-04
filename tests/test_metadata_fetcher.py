"""TMDB client lifetime in MetadataFetcher."""

from jellyfix.core.metadata import MetadataFetcher
from jellyfix.utils import config as config_module
from jellyfix.utils.config import Config


def test_new_key_reaches_existing_fetcher(monkeypatch):
    # tmdbv3api stores the key in os.environ; setenv makes monkeypatch restore it.
    monkeypatch.setenv("TMDB_API_KEY", "")
    config = Config(tmdb_api_key="old-key")
    monkeypatch.setattr(config_module, "_config", config)
    fetcher = MetadataFetcher()
    assert fetcher._init_tmdb()["client"].api_key == "old-key"

    config.tmdb_api_key = "new-key"
    assert fetcher._init_tmdb()["client"].api_key == "new-key"

    config.tmdb_api_key = ""
    assert fetcher._init_tmdb() is None
