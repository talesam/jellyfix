#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# gui/widgets/dashboard.py - Dashboard view with Welcome Screen
#

"""
Dashboard view with intuitive Welcome Screen.

Displays:
  - Drop zone for drag-and-drop folders
  - "Add Library" button
  - Recent libraries history
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from datetime import UTC, datetime
from gettext import ngettext
from pathlib import Path

from gi.repository import Gtk, Adw, Gdk, GLib

from ...utils.i18n import _
from ...utils.config_manager import ConfigManager


def _markup_escape(value) -> str:
    return GLib.markup_escape_text(str(value))


class DashboardView(Gtk.Box):
    """Dashboard view widget with Welcome Screen"""

    def __init__(self, on_add_library, on_open_paths):
        """
        Initialize dashboard.

        Args:
            on_add_library: Called with no argument to choose a folder
            on_open_paths: Called with the list of Paths a drop or a recent library opens
        """
        super().__init__(orientation=Gtk.Orientation.VERTICAL)

        self.on_add_library = on_add_library
        self.on_open_paths = on_open_paths
        self.config_manager = ConfigManager()
        self.recent_group = None

        # Set expansion
        self.set_vexpand(True)
        self.set_hexpand(True)

        # Add CSS class
        self.add_css_class("dashboard-view")

        # Build UI
        self._build_ui()
        self._setup_drag_drop()

    def _build_ui(self):
        """Build dashboard UI with Welcome Screen"""
        # Main content box
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.set_spacing(24)
        content.set_margin_top(32)
        content.set_margin_bottom(32)
        content.set_margin_start(24)
        content.set_margin_end(24)
        content.set_vexpand(True)
        content.set_valign(Gtk.Align.START)

        # Welcome header
        welcome_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        welcome_box.set_spacing(8)
        welcome_box.set_halign(Gtk.Align.CENTER)

        icon = Gtk.Image.new_from_icon_name("folder-videos-symbolic")
        icon.set_pixel_size(48)
        icon.set_opacity(0.6)
        welcome_box.append(icon)

        title = Gtk.Label()
        title.set_markup("<big><b>" + _("Welcome to Jellyfix") + "</b></big>")
        title.set_margin_top(8)
        welcome_box.append(title)

        content.append(welcome_box)

        # Drop zone frame
        self.drop_zone = Gtk.Frame()
        self.drop_zone.add_css_class("card")
        self.drop_zone.set_margin_top(16)

        drop_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        drop_content.set_spacing(16)
        drop_content.set_margin_top(40)
        drop_content.set_margin_bottom(40)
        drop_content.set_margin_start(32)
        drop_content.set_margin_end(32)
        drop_content.set_halign(Gtk.Align.CENTER)

        # Drop icon
        drop_icon = Gtk.Image.new_from_icon_name("folder-download-symbolic")
        drop_icon.set_pixel_size(64)
        drop_icon.set_opacity(0.4)
        drop_content.append(drop_icon)

        # Drop text
        drop_label = Gtk.Label()
        drop_label.set_markup(
            "<span size='large'>" + _("Drop a folder here") + "</span>\n" +
            "<span size='small' alpha='60%'>" + _("or click the button below") + "</span>"
        )
        drop_label.set_justify(Gtk.Justification.CENTER)
        drop_content.append(drop_label)

        # Add library button
        add_button = Gtk.Button()
        add_button.set_label(_("Add Library"))
        add_button.add_css_class("suggested-action")
        add_button.add_css_class("pill")
        add_button.set_margin_top(8)
        add_button.connect("clicked", self._on_add_library_clicked)

        # Button content with icon
        button_content = Adw.ButtonContent()
        button_content.set_icon_name("folder-new-symbolic")
        button_content.set_label(_("Add Library"))
        add_button.set_child(button_content)

        drop_content.append(add_button)

        self.drop_zone.set_child(drop_content)
        content.append(self.drop_zone)

        # Recent libraries section
        self._content = content
        self._build_recent_libraries(content)

        # Scrolled, so the recent list never raises the window's minimum height.
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scrolled.set_child(content)
        self.append(scrolled)

    def _build_recent_libraries(self, parent):
        """Build recent libraries section"""
        recent_libs = self.config_manager.get_recent_libraries(5)

        if not recent_libs:
            return

        # Recent libraries group
        self.recent_group = Adw.PreferencesGroup(
            title=_("Recent Libraries")
        )
        self.recent_group.set_margin_top(16)

        for lib in recent_libs:
            path = lib.get('path', '')
            timestamp = lib.get('timestamp', '')

            # Format time ago
            time_text = self._format_time_ago(timestamp)

            row = Adw.ActionRow(
                title=_markup_escape(Path(path).name),
                subtitle=_markup_escape(path),
                activatable=True
            )
            row.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic"))

            # Time label
            time_label = Gtk.Label(label=time_text)
            time_label.add_css_class("dim-label")
            row.add_suffix(time_label)

            row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))

            # Store path for callback
            row.library_path = path
            row.connect("activated", self._on_recent_library_clicked)

            self.recent_group.add(row)

        # Add clear button
        clear_row = Adw.ActionRow(
            title=_("Clear recent libraries"),
            activatable=True
        )
        clear_row.add_prefix(Gtk.Image.new_from_icon_name("user-trash-symbolic"))
        clear_row.add_css_class("destructive-action")
        clear_row.connect("activated", self._on_clear_recent_clicked)
        self.recent_group.add(clear_row)

        parent.append(self.recent_group)

    def _on_clear_recent_clicked(self, row):
        """Handle clear recent libraries click"""
        self.config_manager.clear_recent_libraries()
        self.refresh_recent_libraries()

    def _format_time_ago(self, timestamp_str: str) -> str:
        """Format timestamp as time ago string"""
        try:
            # A timestamp without an offset was written in local time.
            diff = datetime.now(UTC) - datetime.fromisoformat(timestamp_str).astimezone(UTC)
        except (TypeError, ValueError):
            return ""

        if diff.days >= 7:
            weeks = diff.days // 7
            return ngettext("%d week ago", "%d weeks ago", weeks) % weeks
        if diff.days >= 1:
            return ngettext("%d day ago", "%d days ago", diff.days) % diff.days
        if diff.seconds >= 3600:
            hours = diff.seconds // 3600
            return ngettext("%d hour ago", "%d hours ago", hours) % hours
        if diff.seconds >= 60:
            minutes = diff.seconds // 60
            return ngettext("%d minute ago", "%d minutes ago", minutes) % minutes
        return _("Just now")

    def _setup_drag_drop(self):
        """Setup drag and drop for folder"""
        # Create drop target for multiple files
        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.connect("drop", self._on_drop)
        drop_target.connect("enter", self._on_drag_enter)
        drop_target.connect("leave", self._on_drag_leave)

        self.drop_zone.add_controller(drop_target)

    def _on_drag_enter(self, drop_target, x, y):
        """Handle drag enter"""
        self.drop_zone.add_css_class("drop-active")
        return Gdk.DragAction.COPY

    def _on_drag_leave(self, drop_target):
        """Handle drag leave"""
        self.drop_zone.remove_css_class("drop-active")

    def _on_drop(self, drop_target, value, x, y):
        """Open the dropped files and folders; items without a local path are skipped."""
        self.drop_zone.remove_css_class("drop-active")

        paths = [Path(file.get_path()) for file in value.get_files() if file.get_path()]
        if not paths:
            return False
        self.on_open_paths(paths)
        return True

    def _on_add_library_clicked(self, button):
        """Handle add library button click"""
        self.on_add_library()

    def _on_recent_library_clicked(self, row):
        """Handle recent library click"""
        path = Path(row.library_path)
        if path.is_dir():
            self.on_open_paths([path])
            return

        dialog = Adw.AlertDialog(
            heading=_("Folder Not Found"),
            body=_("“%s” no longer exists. Remove it from the recent libraries?") % path,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove from List"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response):
            if response == "remove":
                self.config_manager.remove_recent_library(row.library_path)
                self.refresh_recent_libraries()

        dialog.connect("response", on_response)
        dialog.present(self)

    def refresh_recent_libraries(self):
        """Refresh the recent libraries list"""
        if self.recent_group is not None:
            self._content.remove(self.recent_group)
            self.recent_group = None
        self._build_recent_libraries(self._content)
