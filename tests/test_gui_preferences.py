"""Tests for the Preferences dialog."""

from unittest.mock import Mock

from jellyfix.gui.windows.preferences_window import _on_clear_image_cache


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
