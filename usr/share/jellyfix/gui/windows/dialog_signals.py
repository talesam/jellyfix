#!/usr/bin/env python3
"""Signals of a dialog's widgets handled by the dialog, without the handler keeping it alive."""

import gi

gi.require_version('Adw', '1')

from gi.repository import Adw


def connect_to_dialog(widget, signal: str, handler) -> None:
    """Run ``handler``, a function of the dialog holding ``widget``, on its ``signal``.

    The handler gets the dialog from the widget when the signal fires. A method
    bound to the dialog would hold the dialog from its own child, so a closed
    dialog would never be freed.
    """
    widget.connect(signal, _call_on_dialog, handler)


def _call_on_dialog(widget, *args):
    *signal_args, handler = args
    handler(widget.get_ancestor(Adw.Dialog), widget, *signal_args)
