"""Tests for the Preferences dialog."""

from types import SimpleNamespace
from unittest.mock import Mock

from jellyfix.gui.windows import preferences_window
from jellyfix.gui.windows.preferences_window import _on_clear_image_cache, _store_kept_language, _store_setting
from jellyfix.utils import config as config_module
from jellyfix.utils.config import Config, get_config
from jellyfix.utils.config_manager import ConfigManager


def test_clear_moves_focus_before_disabling():
    events = Mock()
    button = events.button
    button.has_focus.return_value = True
    button.get_ancestor.return_value = events.row
    image_cache = Mock()
    image_cache.get_cache_size.return_value = 0

    _on_clear_image_cache(button, image_cache)

    calls = [name for name, *_ in events.mock_calls]
    assert calls.index("row.grab_focus") < calls.index("button.set_sensitive")
    button.set_sensitive.assert_called_once_with(False)


def test_switch_settings_are_saved(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(config_module, "_config", Config(organize_folders=True, kept_languages=["por"]))

    _store_setting(SimpleNamespace(get_active=lambda: False), None, "organize_folders")
    _store_kept_language(SimpleNamespace(get_active=lambda: True), None, "eng")

    assert get_config().organize_folders is False
    assert get_config().kept_languages == ["por", "eng"]
    assert ConfigManager().get("organize_folders") is False
    assert ConfigManager().get("kept_languages") == ["por", "eng"]


def test_unsaved_setting_switches_back(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(config_module, "_config", Config(fetch_metadata=True))
    error = PermissionError(13, "Permission denied")
    monkeypatch.setattr(ConfigManager, "set", Mock(side_effect=error))
    report = Mock()
    monkeypatch.setattr(preferences_window, "report_save_failure", report)
    monkeypatch.setattr(preferences_window.GLib, "idle_add", lambda run: run())
    row = Mock(**{"get_active.return_value": False})

    _store_setting(row, None, "fetch_metadata")

    report.assert_called_once_with(row.get_ancestor.return_value, error)
    assert get_config().fetch_metadata is True
    restore = [name for name, *_ in row.mock_calls if name.startswith(("handler_", "set_active"))]
    assert restore == ["handler_block_by_func", "set_active", "handler_unblock_by_func"]
    row.set_active.assert_called_once_with(True)
