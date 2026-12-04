#!/usr/bin/env python3
#
# gui/windows/search_dialog.py - Manual title search dialog
#

"""
Dialog for manually searching movie/TV show titles on TMDB.
Shows a grid of results with posters for the user to choose.
"""

import threading
from gettext import ngettext
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk, Pango

from ...core.image_manager import ImageManager
from ...core.metadata import Metadata, MetadataFetcher
from ...utils.i18n import _
from ...utils.logger import get_logger
from .dialog_signals import connect_to_dialog


def metadata_from_result(result: dict, is_movie: bool) -> Metadata:
    """Metadata for one TMDB search result, of the kind the search asked for."""
    date = result.get("release_date") or result.get("first_air_date") or ""
    poster_path = result.get("poster_path")
    return Metadata(
        title=result.get("title") or result.get("name") or "Unknown",
        year=int(date[:4]) if len(date) >= 4 else None,
        tmdb_id=result.get("id"),
        overview=result.get("overview"),
        poster_path=poster_path,
        poster_url=f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else None,
        media_type="movie" if is_movie else "tvshow",
    )


class SearchResultItem(Gtk.FlowBoxChild):
    """A single search result item with poster and title"""

    def __init__(self, metadata: Metadata):
        super().__init__()
        self.metadata = metadata

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_spacing(8)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(8)
        box.set_margin_end(8)

        self.poster_frame = Gtk.Frame()
        self.poster_frame.add_css_class("card")
        self.poster_frame.set_size_request(120, 180)
        placeholder = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
        placeholder.set_pixel_size(48)
        placeholder.add_css_class("dim-label")
        self.poster_frame.set_child(placeholder)
        box.append(self.poster_frame)

        title_label = Gtk.Label(label=metadata.title)
        title_label.set_max_width_chars(15)
        title_label.set_ellipsize(Pango.EllipsizeMode.END)
        title_label.set_wrap(True)
        title_label.set_lines(2)
        title_label.add_css_class("heading")
        box.append(title_label)

        if metadata.year:
            year_label = Gtk.Label(label=str(metadata.year))
            year_label.add_css_class("dim-label")
            box.append(year_label)

        self.set_child(box)

    def set_poster(self, path):
        picture = Gtk.Picture.new_for_filename(str(path))
        picture.set_content_fit(Gtk.ContentFit.COVER)
        self.poster_frame.set_child(picture)
        return GLib.SOURCE_REMOVE


def _drop_pending_results(dialog):
    """Stop a closed dialog's search and poster downloads from delivering."""
    dialog._generation += 1


class SearchDialog(Adw.Dialog):
    """Dialog for manually searching TMDB"""

    def __init__(
        self,
        image_manager: ImageManager,
        query: str = "",
        is_movie: bool = True,
        on_select: Callable[[Metadata], None] | None = None,
    ):
        super().__init__()

        self.image_manager = image_manager
        self.on_select = on_select
        self.logger = get_logger()
        self.fetcher = MetadataFetcher()
        self.selected_item = None
        # Bumped by every search and type change, so late results of an older one are dropped.
        self._generation = 0

        self.set_title(_("Search Title"))
        self.set_content_width(870)
        self.set_content_height(800)

        self._build_ui(is_movie)
        self.connect("closed", _drop_pending_results)
        self.search_entry.set_text(query)
        self._on_search(None)

    def _build_ui(self, is_movie):
        """Build dialog UI"""
        # Main box
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main_box.set_spacing(12)
        main_box.set_margin_top(16)
        main_box.set_margin_bottom(16)
        main_box.set_margin_start(16)
        main_box.set_margin_end(16)

        # Removida a Adw.HeaderBar (que renderizava a barra escura com o título
        # "Search Title"). O Adw.Dialog já permite fechar via Esc e o botão
        # Cancelar do rodapé. Layout fica mais limpo, focado na busca.

        # Search entry
        search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        search_box.set_spacing(8)
        search_box.set_margin_start(16)
        search_box.set_margin_end(16)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_hexpand(True)
        self.search_entry.set_placeholder_text(_("Enter movie or series name..."))
        connect_to_dialog(self.search_entry, "activate", SearchDialog._on_search)
        # The entry takes Escape for itself, so it would not reach the dialog.
        self.search_entry.connect("stop-search", lambda entry: entry.get_ancestor(Adw.Dialog).close())
        search_box.append(self.search_entry)

        search_button = Gtk.Button(label=_("Search"))
        search_button.add_css_class("suggested-action")
        connect_to_dialog(search_button, "clicked", SearchDialog._on_search)
        search_box.append(search_button)

        main_box.append(search_box)

        # Type toggle (movie vs TV)
        type_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        type_box.set_halign(Gtk.Align.CENTER)
        type_box.set_spacing(8)
        type_box.set_margin_top(8)

        self.movie_toggle = Gtk.ToggleButton(label=_("Movie"))
        self.movie_toggle.set_active(is_movie)
        connect_to_dialog(self.movie_toggle, "toggled", SearchDialog._on_type_toggle)
        type_box.append(self.movie_toggle)

        self.tv_toggle = Gtk.ToggleButton(label=_("TV Series"))
        self.tv_toggle.set_active(not is_movie)
        connect_to_dialog(self.tv_toggle, "toggled", SearchDialog._on_type_toggle)
        type_box.append(self.tv_toggle)

        # Group toggles
        self.movie_toggle.set_group(self.tv_toggle)

        main_box.append(type_box)

        # Results area
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        scrolled.set_margin_start(16)
        scrolled.set_margin_end(16)
        scrolled.set_margin_top(8)
        scrolled.set_margin_bottom(8)

        # FlowBox for results grid
        self.results_flowbox = Gtk.FlowBox()
        self.results_flowbox.set_valign(Gtk.Align.START)
        self.results_flowbox.set_max_children_per_line(4)
        self.results_flowbox.set_min_children_per_line(2)
        self.results_flowbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.results_flowbox.set_homogeneous(True)
        # Single-click selects; double-click / Enter activates and auto-applies
        connect_to_dialog(self.results_flowbox, "selected-children-changed", SearchDialog._on_selection_changed)
        # Double-click or Enter only selects: Apply stays a separate, reviewed step.
        self.results_flowbox.connect("child-activated", lambda flowbox, child: flowbox.select_child(child))

        scrolled.set_child(self.results_flowbox)
        main_box.append(scrolled)

        # Status label
        self.status_label = Gtk.Label()
        self.status_label.add_css_class("dim-label")
        self.status_label.set_margin_start(16)
        self.status_label.set_margin_end(16)
        main_box.append(self.status_label)

        # Spinner for loading
        self.spinner = Gtk.Spinner()
        self.spinner.set_visible(False)
        main_box.append(self.spinner)

        # Action buttons
        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        button_box.set_halign(Gtk.Align.END)
        button_box.set_spacing(8)
        button_box.set_margin_start(16)
        button_box.set_margin_end(16)

        cancel_button = Gtk.Button(label=_("Cancel"))
        cancel_button.connect("clicked", lambda button: button.get_ancestor(Adw.Dialog).close())
        button_box.append(cancel_button)

        self.select_button = Gtk.Button(label=_("Apply"))
        self.select_button.add_css_class("suggested-action")
        self.select_button.set_sensitive(False)
        connect_to_dialog(self.select_button, "clicked", SearchDialog._on_select_clicked)
        button_box.append(self.select_button)

        main_box.append(button_box)

        self.set_child(main_box)

    def _on_type_toggle(self, button):
        """Results of the other kind cannot be applied: search again for this one."""
        if button.get_active():
            self._on_search(button)

    def _clear_results(self):
        self._generation += 1
        self.selected_item = None
        self.select_button.set_sensitive(False)
        while child := self.results_flowbox.get_first_child():
            self.results_flowbox.remove(child)

    def _on_search(self, widget):
        """Search TMDB for the entry's text, as a movie or a series per the toggle."""
        self._clear_results()
        query = self.search_entry.get_text().strip()
        if not query:
            self.status_label.set_text("")
            return

        is_movie = self.movie_toggle.get_active()
        generation = self._generation
        self.spinner.set_visible(True)
        self.spinner.start()
        self.status_label.set_text(_("Searching..."))

        def do_search():
            try:
                tmdb = self.fetcher._init_tmdb()
                if not tmdb:
                    GLib.idle_add(self._show_error, _("TMDB not configured"), generation)
                    return

                # Usa o mesmo padrão de metadata.py: Search.movies() para filmes
                # e TV.search() para séries. Movie().search() retorna o JSON cru,
                # cuja iteração devolve nomes de chave (strings) — não objetos.
                if is_movie:
                    results = tmdb["search"].movies(query)
                else:
                    results = tmdb["tv"].search(query)

                found = []
                for r in results:
                    if len(found) >= 20:
                        break
                    # Defensivo: se por algum motivo o item não tiver atributos
                    # esperados (ex: API mudar formato), pula em vez de quebrar.
                    if not hasattr(r, "id"):
                        continue
                    found.append(
                        metadata_from_result(
                            {
                                "id": r.id,
                                "title": getattr(r, "title", None),
                                "name": getattr(r, "name", None),
                                "release_date": getattr(r, "release_date", None),
                                "first_air_date": getattr(r, "first_air_date", None),
                                "poster_path": getattr(r, "poster_path", None),
                                "overview": getattr(r, "overview", None),
                            },
                            is_movie,
                        )
                    )

                GLib.idle_add(self._show_results, found, generation)

            except Exception as e:  # noqa: BLE001 - worker thread: any failure must reach the UI
                self.logger.error(f"Search error: {e}")
                GLib.idle_add(self._show_error, str(e), generation)

        threading.Thread(target=do_search, daemon=True).start()

    def _show_results(self, results: list, generation: int):
        """Show search results in grid"""
        if generation != self._generation:
            return GLib.SOURCE_REMOVE
        self.spinner.stop()
        self.spinner.set_visible(False)

        if not results:
            self.status_label.set_text(_("No results found"))
            return GLib.SOURCE_REMOVE

        self.status_label.set_text(ngettext("%d result", "%d results", len(results)) % len(results))
        items = [SearchResultItem(metadata) for metadata in results]
        for item in items:
            self.results_flowbox.append(item)

        def load_posters():
            for item in items:
                if generation != self._generation:
                    return
                path = self.image_manager.download_poster(item.metadata, size="small")
                if path and generation == self._generation:
                    GLib.idle_add(item.set_poster, path)

        threading.Thread(target=load_posters, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _show_error(self, message: str, generation: int):
        """Show error message"""
        if generation == self._generation:
            self.spinner.stop()
            self.spinner.set_visible(False)
            self.status_label.set_text(_("Error: {}").format(message))
        return GLib.SOURCE_REMOVE

    def _on_selection_changed(self, flowbox):
        """Handle selection change (single-click)."""
        selected = flowbox.get_selected_children()
        self.selected_item = selected[0] if selected else None
        self.select_button.set_sensitive(self.selected_item is not None)

    def _on_select_clicked(self, button):
        """Apply the selected result, as the kind of title its search asked for."""
        if self.selected_item is None:
            return
        if self.on_select:
            self.on_select(self.selected_item.metadata)
        self.close()
