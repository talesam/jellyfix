#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# gui/windows/simulation_window.py - Pré-visualização detalhada (dry-run)
#

"""
Janela de simulação: mostra, arquivo por arquivo, exatamente o que será feito.

O resumo em caixinha de diálogo ("99 operações") não respondia a pergunta que
importa antes de apertar Aplicar: *o que vai acontecer com CADA arquivo?*.
Aqui a informação aparece com o mesmo vocabulário visual do modo CLI —
uma etiqueta colorida por tipo de operação, o nome que sai e o nome que entra.
"""

from gettext import ngettext
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from ...utils.i18n import _

# Mesmo esquema do CLI (cli/non_interactive.py), para quem usa os dois modos
# reconhecer na hora: renomear = accent, mover = sucesso, excluir = erro.
OPERATION_STYLES = {
    'rename': ('✏️', _("RENAME"), 'sim-rename'),
    'move': ('📦', _("MOVE"), 'sim-move'),
    'move_rename': ('📦✏️', _("MOVE+RENAME"), 'sim-move-rename'),
    'delete': ('🗑️', _("DELETE"), 'sim-delete'),
}


class SimulatedOperation(GObject.Object):
    """One planned operation as an item of the simulation's list model."""

    def __init__(self, operation):
        super().__init__()
        self.operation = operation


def _relative(path, work_dir) -> str:
    """Caminho relativo à pasta de trabalho, quando possível."""
    if not work_dir:
        return str(path)
    try:
        return str(Path(path).relative_to(work_dir))
    except (ValueError, TypeError):
        return str(path)


def _path_label(css_class):
    label = Gtk.Label(halign=Gtk.Align.START, wrap=True, xalign=0, selectable=True)
    label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    label.add_css_class("monospace")
    label.add_css_class(css_class)
    return label


def _setup_row(_factory, list_item):
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    row.add_css_class("sim-row")

    row.number = Gtk.Label(width_chars=4, xalign=1.0, valign=Gtk.Align.START)
    row.number.add_css_class("dim-label")
    row.append(row.number)

    row.tag = Gtk.Label(width_chars=16, valign=Gtk.Align.START)
    row.tag.add_css_class("sim-tag")
    row.append(row.tag)

    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
    # O que SAI e o que ENTRA
    row.source = _path_label("sim-source")
    texts.append(row.source)
    row.destination = _path_label("sim-destination")
    texts.append(row.destination)

    # Exclusão não tem destino: o que importa é o alerta
    row.delete_warning = Gtk.Label(
        label="⚠ " + _("This file will be permanently deleted"), halign=Gtk.Align.START
    )
    row.delete_warning.add_css_class("sim-delete-warning")
    texts.append(row.delete_warning)

    row.reason = Gtk.Label(halign=Gtk.Align.START, wrap=True, xalign=0)
    row.reason.add_css_class("dim-label")
    row.reason.add_css_class("caption")
    texts.append(row.reason)

    row.append(texts)
    row.style_class = None
    list_item.set_child(row)


def _bind_row(_factory, list_item, work_dir):
    op = list_item.get_item().operation
    row = list_item.get_child()
    emoji, rotulo, css = OPERATION_STYLES.get(
        op.operation_type, ('•', op.operation_type.upper(), 'sim-rename')
    )
    excluir = op.operation_type == 'delete'

    for widget in (row, row.tag):
        if row.style_class:
            widget.remove_css_class(row.style_class)
        widget.add_css_class(css)
    row.style_class = css

    row.number.set_label(str(list_item.get_position() + 1))
    row.tag.set_label(f"{emoji} {rotulo}")

    row.source.set_label(_relative(op.source, work_dir))
    row.source.set_css_classes(
        ["monospace", "sim-source-deleted" if excluir else "sim-source"]
    )
    row.destination.set_label(f"→ {_relative(op.destination, work_dir)}")
    row.destination.set_visible(not excluir)
    row.delete_warning.set_visible(excluir)

    motivo = getattr(op, 'reason', '')
    row.reason.set_label(motivo)
    row.reason.set_visible(bool(motivo))


def _count_by_type(operations) -> dict:
    counts = {}
    for op in operations:
        counts[op.operation_type] = counts.get(op.operation_type, 0) + 1
    return counts


def _build_summary(operations) -> Gtk.Widget:
    counts = _count_by_type(operations)

    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    box.set_margin_top(12)
    box.set_margin_bottom(6)
    box.set_margin_start(12)
    box.set_margin_end(12)

    total = Gtk.Label(hexpand=True, halign=Gtk.Align.START)
    count = len(operations)
    total.set_markup(
        GLib.markup_escape_text(ngettext("{count} operation", "{count} operations", count)).format(
            count=f"<span size='large' weight='bold'>{count}</span>"
        )
    )
    box.append(total)

    for tipo, (emoji, rotulo, css) in OPERATION_STYLES.items():
        quantidade = counts.get(tipo, 0)
        if not quantidade:
            continue
        chip = Gtk.Label(label=f"{emoji} {rotulo}: {quantidade}")
        chip.add_css_class("sim-chip")
        chip.add_css_class(css)
        box.append(chip)

    return box


def _build_list(operations, work_dir):
    """The operation list and its empty state, plus the callback that filters it by type."""
    # A list view builds rows only for what is on screen, so a plan of
    # thousands of operations opens and filters without delay.
    store = Gio.ListStore(item_type=SimulatedOperation)
    store.splice(0, 0, [SimulatedOperation(op) for op in operations])
    shown = {'type': 'all'}
    type_filter = Gtk.CustomFilter.new(
        lambda item: shown['type'] in ('all', item.operation.operation_type)
    )
    visible = Gtk.FilterListModel(model=store, filter=type_filter)

    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", _setup_row)
    factory.connect("bind", _bind_row, work_dir)
    list_view = Gtk.ListView(model=Gtk.NoSelection(model=visible), factory=factory)
    list_view.add_css_class("sim-list")

    scrolled = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
    scrolled.set_child(list_view)

    stack = Gtk.Stack()
    stack.add_named(scrolled, "list")
    stack.add_named(Adw.StatusPage(
        icon_name="emblem-ok-symbolic",
        title=_("Nothing in this category"),
    ), "empty")

    def show_type(tipo):
        shown['type'] = tipo
        type_filter.changed(Gtk.FilterChange.DIFFERENT)
        stack.set_visible_child_name("list" if visible.get_n_items() else "empty")

    show_type('all')
    return stack, show_type


def _build_filter_bar(operations, show_type) -> Gtk.Widget:
    """Filtro por tipo, para inspecionar só as exclusões, por exemplo."""
    bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    bar.set_margin_start(12)
    bar.set_margin_end(12)
    bar.set_margin_bottom(6)

    counts = _count_by_type(operations)
    opcoes = [('all', _("All"), len(operations))]
    for tipo, (_emoji, rotulo, _css) in OPERATION_STYLES.items():
        if counts.get(tipo):
            opcoes.append((tipo, rotulo, counts[tipo]))

    primeiro = None
    for tipo, rotulo, quantidade in opcoes:
        botao = Gtk.ToggleButton(label=f"{rotulo} ({quantidade})")
        botao.add_css_class("flat")
        if primeiro is None:
            primeiro = botao
            botao.set_active(True)
        else:
            botao.set_group(primeiro)
        botao.connect("toggled", lambda button, tipo=tipo: button.get_active() and show_type(tipo))
        bar.append(botao)

    return bar


def _build_footer() -> Gtk.Widget:
    footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    footer.set_margin_top(8)
    footer.set_margin_bottom(8)
    footer.set_margin_start(12)
    footer.set_margin_end(12)

    aviso = Gtk.Label(halign=Gtk.Align.START, hexpand=True, wrap=True)
    aviso.set_markup(
        f"<b>{GLib.markup_escape_text(_('Nothing was changed on disk.'))}</b> "
        + GLib.markup_escape_text(_("Turn off Simulation to apply for real."))
    )
    footer.append(aviso)

    fechar = Gtk.Button(label=_("Close"))
    fechar.connect("clicked", lambda button: button.get_ancestor(Adw.Dialog).close())
    footer.append(fechar)
    return footer


class SimulationWindow(Adw.Dialog):
    """Pré-visualização detalhada das operações planejadas."""

    def __init__(self, operations, work_dir=None):
        super().__init__()
        operations = list(operations or [])

        self.set_title(_("Simulation — nothing will be changed"))
        self.set_content_width(980)
        self.set_content_height(720)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(
            title=_("Simulation"),
            subtitle=_("Preview only — no file is touched"),
        ))

        operation_list, show_type = _build_list(operations, work_dir)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(_build_summary(operations))
        content.append(_build_filter_bar(operations, show_type))
        content.append(operation_list)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(content)
        toolbar.add_bottom_bar(_build_footer())
        self.set_child(toolbar)
