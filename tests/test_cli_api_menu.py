"""The CLI API menu works with the credentials the pipeline uses."""

import pytest

from jellyfix.cli import interactive
from jellyfix.cli.interactive import InteractiveCLI
from jellyfix.utils import config as config_module
from jellyfix.utils.config import Config
from jellyfix.utils.config_manager import ConfigManager

ENV_TMDB_KEY = "e" * 32


def _answer(value):
    return lambda *args, **kwargs: type("Question", (), {"ask": lambda self: value})()


def _picks(*values):
    answers = list(values)
    return lambda *args, **kwargs: type("Question", (), {"ask": lambda self: answers.pop(0)})()


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("TMDB_API_KEY", "OPENSUBTITLES_APIKEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENSUBTITLES_USERNAME", "env-user")
    monkeypatch.setenv("OPENSUBTITLES_PASSWORD", "env-pass")
    monkeypatch.setattr(interactive.questionary, "press_any_key_to_continue", _answer(None))
    monkeypatch.setattr(interactive.questionary, "confirm", _answer(True))
    ConfigManager().set_opensubtitles_credentials("saved-user", "saved-pass")

    def build():
        config = Config()
        config.load_persistent_settings()
        monkeypatch.setattr(config_module, "_config", config)
        return InteractiveCLI(config)

    return build


def _usernames(config):
    return [account["username"] for account in config.opensubtitles_accounts]


def test_account_edits_keep_environment_account(cli, monkeypatch):
    menu = cli()
    monkeypatch.setattr(interactive.questionary, "text", _answer("new-user"))
    monkeypatch.setattr(interactive.questionary, "password", _answer("new-pass"))
    menu._configure_opensubtitles_login()
    assert _usernames(menu.config) == ["env-user", "saved-user", "new-user"]

    monkeypatch.setattr(interactive.questionary, "select",
                        _picks("opensubtitles_remove", "back"))
    menu._api_settings_menu()
    assert _usernames(menu.config) == ["env-user"]
    assert menu.config.opensubtitles_username == "env-user"


def test_tmdb_test_uses_environment_key(cli, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", ENV_TMDB_KEY)
    requested = []

    def fake_get(url, timeout):
        requested.append(url)
        return type("Response", (), {"status_code": 200, "json": lambda self: {}})()

    monkeypatch.setattr("requests.get", fake_get)
    cli()._test_tmdb_connection()

    assert len(requested) == 1 and ENV_TMDB_KEY in requested[0]


def test_saved_key_leaves_environment_key_in_use(cli, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", ENV_TMDB_KEY)
    menu = cli()
    monkeypatch.setattr(interactive.questionary, "select", _picks("tmdb_set", "back"))
    monkeypatch.setattr(interactive.questionary, "text", _answer("s" * 32))
    menu._api_settings_menu()

    assert ConfigManager().get_tmdb_api_key() == "s" * 32
    assert menu.config.tmdb_api_key == ENV_TMDB_KEY
