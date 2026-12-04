"""TMDB client lifetime in MetadataFetcher."""

from jellyfix.core.metadata import MetadataFetcher
from jellyfix.utils.config import Config, set_config


def test_new_key_reaches_existing_fetcher(monkeypatch):
    # tmdbv3api stores the key in os.environ; monkeypatch restores it.
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    config = Config(tmdb_api_key="old-key")
    set_config(config)
    fetcher = MetadataFetcher()
    assert fetcher._init_tmdb()["client"].api_key == "old-key"

    config.tmdb_api_key = "new-key"
    assert fetcher._init_tmdb()["client"].api_key == "new-key"

    config.tmdb_api_key = ""
    assert fetcher._init_tmdb() is None
