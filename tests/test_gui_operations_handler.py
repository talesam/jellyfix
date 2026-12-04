"""Tests for the GUI operations handler."""

from types import SimpleNamespace
from unittest.mock import patch

from jellyfix.gui.handlers.operations import OperationsHandler


def test_fetcher_follows_fetch_metadata_setting():
    config = SimpleNamespace(fetch_metadata=False)
    with patch("jellyfix.gui.handlers.operations.get_config", return_value=config), \
            patch("jellyfix.gui.handlers.operations.MetadataFetcher") as fetcher_class:
        handler = OperationsHandler(window=None)
        assert handler.metadata_fetcher is None

        config.fetch_metadata = True
        assert handler.metadata_fetcher is fetcher_class.return_value
        assert handler.metadata_fetcher is fetcher_class.return_value
        fetcher_class.assert_called_once_with()
