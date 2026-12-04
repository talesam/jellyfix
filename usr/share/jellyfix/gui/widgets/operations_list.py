#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# gui/widgets/operations_list.py - Operations list view
#

"""
Operations list view for displaying rename operations.

Shows:
  - Source filename
  - Destination filename
  - Operation type (rename, move, delete)
  - Reason for operation
  - Checkbox for selection
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from bisect import bisect_left
from gettext import ngettext
from types import SimpleNamespace
from typing import Optional, Callable, List

from gi.repository import Adw, Gio, GObject, Gtk, Pango

from ...utils.i18n import _
from ...utils.config import get_config
from ...core.renamer import RenameOperation
from ...utils.helpers import is_image_file, is_subtitle_file, is_video_file


class OperationItem(GObject.Object):
    """One planned operation in the list model."""

    # A subtitle shown right under its video is indented.
    indented = GObject.Property(type=bool, default=False)

    def __init__(self, operation: RenameOperation, video: Optional["OperationItem"] = None):
        super().__init__()
        self.operation = operation
        # The video this subtitle is grouped under, if any.
        self.video = video
        self.indented = video is not None
        self.search_key = f"{operation.source.name}\n{operation.destination.name}".lower()


def _grouped(operations: List[RenameOperation]) -> List[OperationItem]:
    """Each video followed by the subtitles named after it, then the other subtitles, then the rest."""
    videos = [op for op in operations if is_video_file(op.source)]
    subtitles = [op for op in operations if is_subtitle_file(op.source)]
    others = [op for op in operations if not is_video_file(op.source) and not is_subtitle_file(op.source)]

    # Subtitles by stem, sorted, so the ones starting with a video's stem form one range.
    by_stem = sorted(range(len(subtitles)), key=lambda index: subtitles[index].source.stem)
    stems = [subtitles[index].source.stem for index in by_stem]
    claimed = set()
    items = []
    for video in videos:
        video_item = OperationItem(video)
        items.append(video_item)
        stem = video.source.stem
        matches = []
        position = bisect_left(stems, stem)
        while position < len(stems) and stems[position].startswith(stem):
            if by_stem[position] not in claimed:
                matches.append(by_stem[position])
            position += 1
        claimed.update(matches)
        items.extend(OperationItem(subtitles[index], video_item) for index in sorted(matches))
    items.extend(OperationItem(sub) for index, sub in enumerate(subtitles) if index not in claimed)
    items.extend(OperationItem(other) for other in others)
    return items


def _mark_indented(visible) -> None:
    """Indent a subtitle only where the row shown above it is its video."""
    previous = None
    for item in visible:
        indented = item.video is not None and item.video is previous
        if item.indented != indented:
            item.indented = indented
        previous = item


def _matches(item: OperationItem, shown) -> bool:
    if shown.kinds and item.operation.operation_type not in shown.kinds:
        return False
    return not shown.search or shown.search in item.search_key


def _setup_row(_factory, list_item):
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    row.add_css_class("operation-row")
    row.icon = Gtk.Image()
    row.append(row.icon)
    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
    row.title = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    texts.append(row.title)
    row.subtitle = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    row.subtitle.add_css_class("dim-label")
    row.subtitle.add_css_class("caption")
    texts.append(row.subtitle)
    row.append(texts)
    list_item.set_child(row)


def _on_indent_changed(item, _param, row):
    if item.indented:
        row.add_css_class('follows-video')
    else:
        row.remove_css_class('follows-video')


def _unbind_row(_factory, list_item):
    list_item.get_item().disconnect(list_item.get_child().indent_handler)


def _bind_row(_factory, list_item):
    item = list_item.get_item()
    operation = item.operation
    row = list_item.get_child()

    if operation.operation_type == 'delete':
        subtitle = _("Will be deleted")
    else:
        dest_name = operation.destination.name
        if operation.source.parent != operation.destination.parent:
            dest_name = f"{operation.destination.parent.name}/{dest_name}"
        subtitle = f"→ {dest_name}"

    classes = ["operation-row"]
    if is_video_file(operation.source):
        icon_name = 'video-x-generic-symbolic'
        classes.append('video-row')
    elif is_subtitle_file(operation.source):
        icon_name = 'text-x-generic-symbolic'
        classes.append('subtitle-row')
    elif is_image_file(operation.source):
        icon_name = 'image-x-generic-symbolic'
    elif operation.operation_type == 'delete':
        icon_name = 'user-trash-symbolic'
    elif operation.operation_type in ('move', 'move_rename'):
        icon_name = 'folder-symbolic'
    else:
        icon_name = 'document-edit-symbolic'
    if operation.operation_type == 'delete':
        classes.append('error')
    elif operation.will_overwrite:
        classes.append('warning')
    if item.indented:
        classes.append('follows-video')

    row.set_css_classes(classes)
    row.indent_handler = item.connect("notify::indented", _on_indent_changed, row)
    row.icon.set_from_icon_name(icon_name)
    row.title.set_label(operation.source.name)
    row.subtitle.set_label(subtitle)
    list_item.set_accessible_label(f"{operation.source.name}, {subtitle}")


# Rename and move each include the operations that do both.
_FILTER_KINDS = {
    "all": (),
    "rename": ('rename', 'move_rename'),
    "move": ('move', 'move_rename'),
    "delete": ('delete',),
}


class OperationsListView(Gtk.Box):
    """Operations list view widget"""

    def __init__(self, on_operation_selected: Optional[Callable] = None,
                 on_apply_clicked: Optional[Callable] = None,
                 on_download_subs_clicked: Optional[Callable] = None):
        """
        Initialize operations list.

        Args:
            on_operation_selected: Callback when operation is selected
            on_apply_clicked: Callback when apply button is clicked
            on_download_subs_clicked: Callback for batch subtitle download
        """
        super().__init__(orientation=Gtk.Orientation.VERTICAL)

        self.on_operation_selected = on_operation_selected
        self.on_apply_clicked = on_apply_clicked
        self.on_download_subs_clicked = on_download_subs_clicked
        self.operations: List[RenameOperation] = []
        # What the search and the type buttons let through; kinds is empty for All.
        self._shown = SimpleNamespace(search="", kinds=())

        # Set expansion - CRITICAL for layout
        self.set_vexpand(True)
        self.set_hexpand(True)

        # Add CSS class
        self.add_css_class("operations-list")

        # Build UI
        self._build_ui()

    def _build_ui(self):
        """Build operations list UI"""
        # Header bar
        header = Adw.HeaderBar()
        header.add_css_class("flat")

        # Title
        title_label = Gtk.Label()
        title_label.set_markup("<b>" + _("Operations") + "</b>")
        header.set_title_widget(title_label)

        self.append(header)

        # Toolbar with search and filters
        toolbar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        toolbar.set_spacing(6)
        toolbar.set_margin_top(6)
        toolbar.set_margin_bottom(6)
        toolbar.set_margin_start(12)
        toolbar.set_margin_end(12)

        # Search entry
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_("Search..."))
        self.search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Search operations")]
        )
        self.search_entry.connect("search-changed", self._on_search_changed)
        toolbar.append(self.search_entry)

        # Filter buttons — cores semânticas por tipo de operação.
        filter_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        filter_box.set_spacing(4)
        filter_box.set_homogeneous(True)
        filter_box.add_css_class("filter-bar")
        filter_box.add_css_class("linked")

        # All button (neutro)
        self.filter_all_btn = Gtk.ToggleButton(label=_("All"))
        self.filter_all_btn.set_active(True)
        self.filter_all_btn.add_css_class("filter-all")
        self.filter_all_btn.add_css_class("flat")
        self.filter_all_btn.connect("toggled", self._on_filter_changed, "all")
        filter_box.append(self.filter_all_btn)

        # Rename (accent)
        self.filter_rename_btn = Gtk.ToggleButton(label=_("Rename"))
        self.filter_rename_btn.set_group(self.filter_all_btn)
        self.filter_rename_btn.add_css_class("filter-rename")
        self.filter_rename_btn.add_css_class("flat")
        self.filter_rename_btn.connect("toggled", self._on_filter_changed, "rename")
        filter_box.append(self.filter_rename_btn)

        # Move (success)
        self.filter_move_btn = Gtk.ToggleButton(label=_("Move"))
        self.filter_move_btn.set_group(self.filter_all_btn)
        self.filter_move_btn.add_css_class("filter-move")
        self.filter_move_btn.add_css_class("flat")
        self.filter_move_btn.connect("toggled", self._on_filter_changed, "move")
        filter_box.append(self.filter_move_btn)

        # Delete (destructive)
        self.filter_delete_btn = Gtk.ToggleButton(label=_("Delete"))
        self.filter_delete_btn.set_group(self.filter_all_btn)
        self.filter_delete_btn.add_css_class("filter-delete")
        self.filter_delete_btn.add_css_class("flat")
        self.filter_delete_btn.connect("toggled", self._on_filter_changed, "delete")
        filter_box.append(self.filter_delete_btn)

        toolbar.append(filter_box)

        # Download Subtitles Button — visual de ação destacada, mas não primária.
        self.download_subs_btn = Gtk.Button()
        dl_content = Adw.ButtonContent()
        dl_content.set_icon_name("media-view-subtitles-symbolic")
        dl_content.set_label(_("Download Subtitles for All"))
        self.download_subs_btn.set_child(dl_content)
        self.download_subs_btn.set_tooltip_text(_("Search and download subtitles for all listed videos"))
        self.download_subs_btn.add_css_class("batch-action")
        self.download_subs_btn.connect("clicked", self._on_download_batch_clicked)
        toolbar.append(self.download_subs_btn)

        self.append(toolbar)

        # A list view builds rows only for what is on screen, so a plan of
        # thousands of operations loads and filters without delay.
        self._store = Gio.ListStore(item_type=OperationItem)
        self._filter = Gtk.CustomFilter.new(_matches, self._shown)
        self._visible = Gtk.FilterListModel(model=self._store, filter=self._filter)
        self._selection = Gtk.SingleSelection(model=self._visible, autoselect=False, can_unselect=True)
        self._selected_item = None
        self._selection.connect("notify::selected", self._on_selection_changed)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", _setup_row)
        factory.connect("bind", _bind_row)
        factory.connect("unbind", _unbind_row)
        list_view = Gtk.ListView(model=self._selection, factory=factory, show_separators=True)
        list_view.add_css_class("operations")
        list_view.update_property([Gtk.AccessibleProperty.LABEL], [_("Operations")])

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scrolled.add_css_class("card")
        scrolled.set_overflow(Gtk.Overflow.HIDDEN)
        scrolled.set_margin_start(12)
        scrolled.set_margin_end(12)
        scrolled.set_child(list_view)

        self.list_stack = Gtk.Stack(vexpand=True)
        self.list_stack.add_named(Adw.StatusPage(
            icon_name="document-properties-symbolic",
            title=_("No Operations"),
            description=_("Scan a directory to generate operations")
        ), "empty")
        self.list_stack.add_named(scrolled, "list")
        self.append(self.list_stack)

        # Status bar with apply button
        self.status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.status_bar.set_spacing(12)
        self.status_bar.set_margin_top(6)
        self.status_bar.set_margin_bottom(6)
        self.status_bar.set_margin_start(12)
        self.status_bar.set_margin_end(12)

        self.status_label = Gtk.Label()
        self.status_label.set_halign(Gtk.Align.START)
        self.status_label.set_hexpand(True)
        self.status_bar.append(self.status_label)

        # Simulação (dry-run): deixa conferir o que será feito SEM tocar nos
        # arquivos. Fica ao lado do botão Aplicar, que é onde a dúvida aparece.
        self.dry_run_label = Gtk.Label(label=_("Simulation"))
        self.dry_run_label.set_tooltip_text(
            _("Preview every change without touching any file")
        )
        self.status_bar.append(self.dry_run_label)

        self.dry_run_switch = Gtk.Switch()
        self.dry_run_switch.set_valign(Gtk.Align.CENTER)
        self.dry_run_switch.set_tooltip_text(
            _("Preview every change without touching any file")
        )
        self.dry_run_switch.set_active(bool(get_config().dry_run))
        self.dry_run_switch.connect("notify::active", self._on_dry_run_toggled)
        self.status_bar.append(self.dry_run_switch)

        # Apply button
        self.apply_button = Gtk.Button()
        self.apply_content = Adw.ButtonContent()
        self.apply_content.set_icon_name("emblem-ok-symbolic")
        self.apply_content.set_label(_("Apply"))
        self.apply_button.set_child(self.apply_content)
        self.apply_button.add_css_class("suggested-action")
        self.apply_button.set_sensitive(False)
        self.apply_button.connect("clicked", self._on_apply_clicked)
        self.status_bar.append(self.apply_button)

        self.append(self.status_bar)
        self._refresh_apply_button()

    def _on_dry_run_toggled(self, switch, _param):
        """Liga/desliga o modo simulação (lembrado entre sessões)."""
        ativo = switch.get_active()
        get_config().dry_run = ativo
        self._refresh_apply_button()
        try:
            from ...utils.config_manager import ConfigManager
            ConfigManager().set('gui_dry_run', ativo)
        except Exception as e:  # preferência é conveniência, nunca quebra o app
            import logging
            logging.getLogger(__name__).debug("Não foi possível salvar gui_dry_run: %s", e)

    def _refresh_apply_button(self):
        """Deixa explícito no botão se vai simular ou aplicar de verdade."""
        dry = bool(get_config().dry_run)
        self.apply_content.set_label(_("Simulate") if dry else _("Apply"))
        self.apply_content.set_icon_name(
            "view-reveal-symbolic" if dry else "emblem-ok-symbolic"
        )
        if dry:
            self.apply_button.remove_css_class("suggested-action")
        else:
            self.apply_button.add_css_class("suggested-action")

    def _on_apply_clicked(self, button):
        """Handle apply button click"""
        if self.on_apply_clicked and self.operations:
            self.on_apply_clicked(self.operations)

    def _on_download_batch_clicked(self, button):
        """Handle download batch button click"""
        if self.on_download_subs_clicked and self.operations:
            # The videos the filters show, as the user sees them.
            videos = [item.operation for item in self._visible if is_video_file(item.operation.source)]
            self.on_download_subs_clicked(videos)

    def set_operations(self, operations: List[RenameOperation]):
        """
        Set operations to display.

        Args:
            operations: List of RenameOperation instances
        """
        self.operations = operations
        self._store.splice(0, self._store.get_n_items(), _grouped(operations))
        self._update_status()

        # Enable/disable apply button
        self.apply_button.set_sensitive(len(operations) > 0)
        
        # Enable/disable download button
        self.download_subs_btn.set_sensitive(len(operations) > 0)

    def _update_status(self):
        """Show the list or its empty state, and count what the filters show by type."""
        shown_ops = self._visible.get_n_items()
        self.list_stack.set_visible_child_name("list" if shown_ops else "empty")
        if not shown_ops:
            self.status_label.set_text("")
            return

        counts = {}
        for item in self._visible:
            operation_type = item.operation.operation_type
            counts[operation_type] = counts.get(operation_type, 0) + 1

        status_parts = []
        if counts.get('rename'):
            status_parts.append(ngettext("%d rename", "%d renames", counts['rename']) % counts['rename'])
        if counts.get('move'):
            status_parts.append(ngettext("%d move", "%d moves", counts['move']) % counts['move'])
        if counts.get('move_rename'):
            status_parts.append(
                ngettext("%d move and rename", "%d moves and renames", counts['move_rename'])
                % counts['move_rename']
            )
        if counts.get('delete'):
            status_parts.append(ngettext("%d deletion", "%d deletions", counts['delete']) % counts['delete'])

        total_ops = len(self.operations)
        if shown_ops < total_ops:
            status_text = ngettext(
                "Showing %(shown)d of %(total)d operation",
                "Showing %(shown)d of %(total)d operations",
                total_ops,
            ) % {'shown': shown_ops, 'total': total_ops}
        else:
            status_text = ngettext("Total: %d operation", "Total: %d operations", total_ops) % total_ops

        if status_parts:
            status_text += f" ({', '.join(status_parts)})"

        self.status_label.set_text(status_text)

    def _on_selection_changed(self, selection, _param):
        # Filtering moves the selected row and notifies again; the preview only follows a new item.
        item = selection.get_selected_item()
        if item is self._selected_item:
            return
        self._selected_item = item
        if item is None:
            return
        if self.on_operation_selected:
            self.on_operation_selected(item.operation, selection.get_selected())

    def _refilter(self, change):
        self._filter.changed(change)
        _mark_indented(self._visible)
        self._update_status()

    def _on_search_changed(self, entry: Gtk.SearchEntry):
        """
        Handle search text change.

        Args:
            entry: Search entry widget
        """
        old, new = self._shown.search, entry.get_text().lower()
        self._shown.search = new
        if new.startswith(old):
            self._refilter(Gtk.FilterChange.MORE_STRICT)
        elif old.startswith(new):
            self._refilter(Gtk.FilterChange.LESS_STRICT)
        else:
            self._refilter(Gtk.FilterChange.DIFFERENT)

    def _on_filter_changed(self, button: Gtk.ToggleButton, filter_type: str):
        """
        Handle filter button toggle.

        Args:
            button: Toggle button
            filter_type: Filter type (all, rename, move, delete)
        """
        if button.get_active():
            self._shown.kinds = _FILTER_KINDS[filter_type]
            self._refilter(Gtk.FilterChange.DIFFERENT)

    def clear(self):
        """Clear all operations, the search and the type filter."""
        self.search_entry.set_text("")
        self._shown.search = ""
        self.filter_all_btn.set_active(True)
        self.set_operations([])
