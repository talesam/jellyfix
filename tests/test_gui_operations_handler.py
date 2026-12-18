"""Tests for the GUI operations handler."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from jellyfix.gui.handlers.operations import OperationsHandler


def test_fetcher_follows_fetch_metadata_setting():
    config = SimpleNamespace(fetch_metadata=False)
    with (
        patch("jellyfix.gui.handlers.operations.get_config", return_value=config),
        patch("jellyfix.gui.handlers.operations.MetadataFetcher") as fetcher_class,
    ):
        handler = OperationsHandler(window=None)
        assert handler.metadata_fetcher is None

        config.fetch_metadata = True
        assert handler.metadata_fetcher is fetcher_class.return_value
        assert handler.metadata_fetcher is fetcher_class.return_value
        fetcher_class.assert_called_once_with()


class _Inline:
    """A threading.Thread stand-in that runs its target at start()."""

    def __init__(self, target, daemon=None):
        self.target = target

    def start(self):
        self.target()


def _planning_handler(plans):
    """A handler whose Renamer returns the next of ``plans``; idle callbacks are queued, not run."""
    handler = OperationsHandler(window=None)
    handler.current_directory = "/library"
    renamer = Mock()
    renamer.return_value.plan_operations.side_effect = plans
    return handler, renamer


def test_older_plan_arriving_late_is_dropped():
    handler, renamer = _planning_handler([["old"], ["new"]])
    queued = []
    callback = Mock()
    with (
        patch("jellyfix.gui.handlers.operations.threading.Thread", _Inline),
        patch("jellyfix.gui.handlers.operations.Renamer", renamer),
        patch("jellyfix.gui.handlers.operations.GLib.idle_add", lambda *args: queued.append(args)),
    ):
        handler.generate_operations(complete_callback=callback)
        handler.generate_operations(complete_callback=callback)

    assert handler.operations == []
    for function, *args in reversed(queued):
        function(*args)

    callback.assert_called_once_with(["new"])
    assert handler.operations == ["new"]


def test_execute_runs_given_empty_list():
    handler = OperationsHandler(window=None)
    handler.operations = ["stale"]
    handler.config = SimpleNamespace(dry_run=True)
    callback = Mock()

    handler.execute_operations(operations=["confirmed"], complete_callback=callback)
    handler.execute_operations(operations=[], complete_callback=callback)

    callback.assert_called_once_with(["confirmed"], dry_run=True)


def test_run_drops_plan_started_before_it():
    handler, renamer = _planning_handler([["before the run"]])
    renamer.return_value.execute_operations.return_value = {"failed": 0, "skipped": 0}
    handler.operations = ["confirmed"]
    queued = []
    callback = Mock()
    with (
        patch("jellyfix.gui.handlers.operations.threading.Thread", _Inline),
        patch("jellyfix.gui.handlers.operations.Renamer", renamer),
        patch("jellyfix.gui.handlers.operations.GLib.idle_add", lambda *args: queued.append(args)),
    ):
        handler.generate_operations(complete_callback=callback)
        plan_result = queued.pop()
        handler.config = SimpleNamespace(dry_run=False, fetch_metadata=False)
        handler.execute_operations(operations=["confirmed"], complete_callback=Mock())

    function, *args = plan_result
    function(*args)

    callback.assert_not_called()
    assert handler.operations == ["confirmed"]


def test_run_error_reaches_the_window():
    handler, renamer = _planning_handler([])
    renamer.return_value.execute_operations.side_effect = OSError("disk full")
    handler.window = Mock()
    handler.config = SimpleNamespace(dry_run=False, fetch_metadata=False)
    queued = []
    with (
        patch("jellyfix.gui.handlers.operations.threading.Thread", _Inline),
        patch("jellyfix.gui.handlers.operations.Renamer", renamer),
        patch("jellyfix.gui.handlers.operations.GLib.idle_add", lambda *args: queued.append(args)),
    ):
        handler.execute_operations(operations=["confirmed"], complete_callback=Mock())

    assert queued == [(handler.window.on_execution_failed, "disk full")]
