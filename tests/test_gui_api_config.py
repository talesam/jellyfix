"""Tests for the API configuration dialog's connection tests."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

from jellyfix.gui.windows.api_config_dialog import APIConfigDialog
from jellyfix.utils.config import Config, set_config


def test_account_test_leaves_main_loop_free():
    config = Config()
    config.opensubtitles_accounts = [{"username": "user", "password": "secret"}]
    set_config(config)
    release = threading.Event()
    finished = threading.Event()

    def slow_login(_manager, username, password):
        release.wait(5)
        return True, "ok"

    dialog = SimpleNamespace(_toast=Mock(), _on_opensubtitles_tested=Mock())
    button = Mock()
    with (
        patch("jellyfix.core.subtitle_manager.SubtitleManager.test_opensubtitles_login", slow_login),
        patch(
            "jellyfix.gui.windows.api_config_dialog.GLib.idle_add",
            side_effect=lambda callback, *args: callback is dialog._on_opensubtitles_tested and finished.set(),
        ) as idle_add,
    ):
        APIConfigDialog._on_test_opensubtitles(dialog, button)

        button.set_sensitive.assert_called_once_with(False)
        assert not finished.is_set()
        release.set()
        assert finished.wait(5)

    assert idle_add.call_args_list[-2:] == [
        call(button.set_sensitive, True),
        call(dialog._on_opensubtitles_tested, config.opensubtitles_accounts, []),
    ]


def test_toast_text_is_plain():
    dialog = SimpleNamespace(toast_overlay=Mock())

    APIConfigDialog._toast(dialog, "Login failed: <b>401 & co")

    toast = dialog.toast_overlay.add_toast.call_args.args[0]
    assert toast.get_use_markup() is False
    assert toast.get_title() == "Login failed: <b>401 & co"


@pytest.mark.parametrize(
    ("handler", "response", "writer"),
    [
        ("_on_configure_clicked", "save", "set_tmdb_api_key"),
        ("_on_remove_clicked", "remove", "remove_tmdb_api_key"),
        ("_on_configure_opensubtitles", "save", "set_opensubtitles_credentials"),
        ("_on_remove_opensubtitles", "remove", "remove_opensubtitles_credentials"),
    ],
)
def test_unreadable_config_reports_failure(handler, response, writer):
    set_config(Config())
    error = PermissionError(13, "Permission denied")
    config_manager = Mock(**{f"{writer}.side_effect": error})
    dialog = SimpleNamespace(
        config_manager=config_manager,
        _toast=Mock(),
        logger=Mock(),
        status_row=Mock(),
        os_status_row=Mock(),
    )
    module = "jellyfix.gui.windows.api_config_dialog"
    with patch(f"{module}.Adw") as adw, patch(f"{module}.Gtk"), patch(f"{module}.report_save_failure") as report:
        getattr(APIConfigDialog, handler)(dialog, Mock())
        on_response = adw.AlertDialog.return_value.connect.call_args.args[1]
        on_response(None, response)

    report.assert_called_once_with(dialog, error)
    dialog._toast.assert_not_called()
