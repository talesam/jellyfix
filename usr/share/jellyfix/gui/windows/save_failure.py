#!/usr/bin/env python3
"""Telling the person that a setting they changed was not written to config.json."""

import gi

gi.require_version("Adw", "1")

from gi.repository import Adw

from ...utils.i18n import _
from ...utils.logger import get_logger


def report_save_failure(parent, error: OSError) -> None:
    """Show why config.json was left as it was; config_manager never writes over a file it cannot read."""
    get_logger().error(f"Could not save the settings: {error}")
    dialog = Adw.AlertDialog(heading=_("Could not save the settings"), body=str(error))
    dialog.add_response("ok", _("OK"))
    dialog.present(parent)
