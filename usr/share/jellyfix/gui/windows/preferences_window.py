#!/usr/bin/env python3
#
# gui/windows/preferences_window.py - Preferences window
#

"""
Preferences/Settings window for Jellyfix.

Settings available:
  - Subtitle handling (rename variants, add language codes, remove foreign)
  - Quality tag preferences
  - Metadata fetching
  - Kept subtitle languages
"""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk

from ...utils.i18n import _
from ...utils.config import get_config
from ...utils.config_manager import ConfigManager
from .save_failure import report_save_failure


def _show_image_cache_size(image_cache, row, clear_button):
    """Show what the poster cache holds; subtitle sessions live elsewhere."""
    size = image_cache.get_cache_size()
    row.set_subtitle(GLib.markup_escape_text(_("Posters downloaded from TMDB: %s") % GLib.format_size(size)))
    clear_button.set_sensitive(size > 0)


def _save(row, write) -> bool:
    """Run ``write`` on the settings file; when config.json stays unsaved, tell the person and return False.

    A setting takes effect only once saved, as in the CLI menu, so the row goes
    back to the value still in use.
    """
    try:
        write(ConfigManager())
    except OSError as e:
        report_save_failure(row.get_ancestor(Adw.PreferencesDialog), e)
        return False
    return True


def _restore(row, handler, restore):
    """Put ``row`` back without ``handler`` saving the value it returns to.

    Runs once the change's own signal emission ends: a Gtk.Switch set back from
    inside it applies the click again, and the handler fails over and over.
    """

    def run():
        row.handler_block_by_func(handler)
        try:
            restore()
        finally:
            row.handler_unblock_by_func(handler)
        return GLib.SOURCE_REMOVE

    GLib.idle_add(run)


def _switch_back(row, handler):
    previous = not row.get_active()
    _restore(row, handler, lambda: row.set_active(previous))


def _store_setting(row, _param, key):
    """Keep a switch row's setting in the settings file and for this run."""
    active = row.get_active()
    if _save(row, lambda manager: manager.set(key, active)):
        setattr(get_config(), key, active)
    else:
        _switch_back(row, _store_setting)


def _store_min_pt_words(row, _param):
    config = get_config()
    value = int(row.get_value())
    if _save(row, lambda manager: manager.set("min_pt_words", value)):
        config.min_pt_words = value
    else:
        _restore(row, _store_min_pt_words, lambda: row.set_value(config.min_pt_words))


def _store_kept_language(row, _param, lang_code):
    config = get_config()
    kept = list(config.kept_languages)
    if row.get_active() and lang_code not in kept:
        kept.append(lang_code)
    elif not row.get_active() and lang_code in kept:
        kept.remove(lang_code)
    if _save(row, lambda manager: manager.set("kept_languages", kept)):
        config.kept_languages = kept
    else:
        _switch_back(row, _store_kept_language)


def _store_keep_recent(row, _param):
    active = row.get_active()
    if not _save(row, lambda manager: manager.set_keep_recent_libraries(active)):
        _switch_back(row, _store_keep_recent)


def _on_clear_image_cache(button, image_cache):
    image_cache.clear_all()
    row = button.get_ancestor(Adw.ActionRow)
    # The emptied cache disables the button; focus stays in the dialog, where Escape closes it.
    if button.has_focus():
        row.grab_focus()
    _show_image_cache_size(image_cache, row, button)


class PreferencesDialog(Adw.PreferencesDialog):
    """Preferences dialog"""

    def __init__(self, image_cache):
        """
        Initialize preferences dialog.

        Args:
            image_cache: CacheManager of the downloaded posters
        """
        super().__init__()

        self.config = get_config()
        self.image_cache = image_cache

        self.config_manager = ConfigManager()

        # Window properties
        self.set_title(_("Preferences"))
        self.set_content_width(650)
        self.set_content_height(730)
        self.set_search_enabled(True)

        # Build UI
        self._build_ui()

    def _build_ui(self):
        """Build preferences UI"""
        # Subtitle preferences page
        subtitle_page = Adw.PreferencesPage(title=_("Subtitles"), icon_name="media-view-subtitles-symbolic")

        # Subtitle handling group
        subtitle_group = Adw.PreferencesGroup(
            title=_("Subtitle Handling"), description=_("Configure how subtitles are processed")
        )

        # Rename language variants
        self.rename_variants_row = Adw.SwitchRow(
            title=_("Rename Language Variants"), subtitle=_("Rename .por2.srt, .eng2.srt to .por.srt, .eng.srt")
        )
        self.rename_variants_row.set_active(self.config.rename_por2)
        self.rename_variants_row.connect("notify::active", _store_setting, "rename_por2")
        subtitle_group.add(self.rename_variants_row)

        # Remove duplicate variants
        self.remove_duplicates_row = Adw.SwitchRow(
            title=_("Remove Duplicate Variants"), subtitle=_("Remove .lang2, .lang3 files after renaming")
        )
        self.remove_duplicates_row.set_active(self.config.remove_language_variants)
        self.remove_duplicates_row.connect("notify::active", _store_setting, "remove_language_variants")
        subtitle_group.add(self.remove_duplicates_row)

        # Add language codes
        self.add_lang_codes_row = Adw.SwitchRow(
            title=_("Add Language Codes"), subtitle=_("Add language codes to subtitles without them")
        )
        self.add_lang_codes_row.set_active(self.config.rename_no_lang)
        self.add_lang_codes_row.connect("notify::active", _store_setting, "rename_no_lang")
        subtitle_group.add(self.add_lang_codes_row)

        # Remove foreign subtitles
        self.remove_foreign_row = Adw.SwitchRow(
            title=_("Remove Foreign Subtitles"), subtitle=_("Remove subtitles not in kept languages list")
        )
        self.remove_foreign_row.set_active(self.config.remove_foreign_subs)
        self.remove_foreign_row.connect("notify::active", _store_setting, "remove_foreign_subs")
        subtitle_group.add(self.remove_foreign_row)

        # Min Portuguese words
        self.min_words_row = Adw.SpinRow.new_with_range(1, 20, 1)
        self.min_words_row.set_title(_("Minimum Portuguese Words"))
        self.min_words_row.set_subtitle(_("Min words to detect Portuguese subtitles"))
        self.min_words_row.set_value(self.config.min_pt_words)
        self.min_words_row.connect("notify::value", _store_min_pt_words)
        subtitle_group.add(self.min_words_row)

        subtitle_page.add(subtitle_group)

        # Kept languages group
        languages_group = Adw.PreferencesGroup(
            title=_("Kept Languages"), description=_("Subtitles in these languages will be kept")
        )

        # Add all languages from config dynamically
        self.language_rows = {}
        for lang_code, lang_name in sorted(self.config.all_languages.items(), key=lambda x: x[1]):
            row = Adw.SwitchRow(
                title=_(lang_name),  # Translate language name
                subtitle=lang_code,
            )
            row.set_active(lang_code in self.config.kept_languages)
            row.connect("notify::active", _store_kept_language, lang_code)
            self.language_rows[lang_code] = row
            languages_group.add(row)

        subtitle_page.add(languages_group)

        self.add(subtitle_page)

        # Video preferences page
        video_page = Adw.PreferencesPage(title=_("Video"), icon_name="video-x-generic-symbolic")

        # Video handling group
        video_group = Adw.PreferencesGroup(
            title=_("Video Handling"), description=_("Configure how videos are processed")
        )

        # Organize in folders
        self.organize_folders_row = Adw.SwitchRow(
            title=_("Organize in Folders"), subtitle=_("Organize TV episodes in Season folders")
        )
        self.organize_folders_row.set_active(self.config.organize_folders)
        self.organize_folders_row.connect("notify::active", _store_setting, "organize_folders")
        video_group.add(self.organize_folders_row)

        # Add quality tags
        self.quality_tag_row = Adw.SwitchRow(
            title=_("Add Quality Tags"), subtitle=_("Add resolution tags (1080p, 720p, etc) to filenames")
        )
        self.quality_tag_row.set_active(self.config.add_quality_tag)
        self.quality_tag_row.connect("notify::active", _store_setting, "add_quality_tag")
        video_group.add(self.quality_tag_row)

        # Use ffprobe
        self.ffprobe_row = Adw.SwitchRow(
            title=_("Use ffprobe for Detection"), subtitle=_("More accurate but slower quality detection")
        )
        self.ffprobe_row.set_active(self.config.use_ffprobe)
        self.ffprobe_row.connect("notify::active", _store_setting, "use_ffprobe")
        video_group.add(self.ffprobe_row)

        video_page.add(video_group)

        self.add(video_page)

        # Metadata preferences page
        metadata_page = Adw.PreferencesPage(title=_("Metadata"), icon_name="network-server-symbolic")

        # Metadata group
        metadata_group = Adw.PreferencesGroup(
            title=_("Metadata Fetching"), description=_("Configure metadata from TMDB")
        )

        # Fetch metadata
        self.fetch_metadata_row = Adw.SwitchRow(
            title=_("Fetch Metadata"), subtitle=_("Download metadata and posters from TMDB")
        )
        self.fetch_metadata_row.set_active(self.config.fetch_metadata)
        self.fetch_metadata_row.connect("notify::active", _store_setting, "fetch_metadata")
        metadata_group.add(self.fetch_metadata_row)

        metadata_page.add(metadata_group)

        self.add(metadata_page)

        # General preferences page
        general_page = Adw.PreferencesPage(title=_("General"), icon_name="preferences-system-symbolic")

        # Application group
        app_group = Adw.PreferencesGroup(title=_("Application"), description=_("General application settings"))

        # Keep recent libraries
        self.keep_recent_row = Adw.SwitchRow(
            title=_("Keep Recent Libraries"), subtitle=_("Remember recently scanned libraries between sessions")
        )
        self.keep_recent_row.set_active(self.config_manager.get_keep_recent_libraries())
        self.keep_recent_row.connect("notify::active", _store_keep_recent)
        app_group.add(self.keep_recent_row)

        general_page.add(app_group)

        # File cleanup group
        cleanup_group = Adw.PreferencesGroup(title=_("File Cleanup"), description=_("Configure which files to remove"))

        # Remove non-media files
        self.remove_non_media_row = Adw.SwitchRow(
            title=_("Remove Non-Media Files"),
            subtitle=_("Remove every file except videos and subtitles (images, NFO and hidden files included)"),
        )
        self.remove_non_media_row.set_active(self.config.remove_non_media)
        self.remove_non_media_row.connect("notify::active", _store_setting, "remove_non_media")
        cleanup_group.add(self.remove_non_media_row)

        # Fix Mirabel files
        self.fix_mirabel_row = Adw.SwitchRow(
            title=_("Fix Mirabel Files"), subtitle=_("Rename .pt-BR.hi.srt, .br.hi.srt to .por.srt")
        )
        self.fix_mirabel_row.set_active(self.config.fix_mirabel_files)
        self.fix_mirabel_row.connect("notify::active", _store_setting, "fix_mirabel_files")
        cleanup_group.add(self.fix_mirabel_row)

        general_page.add(cleanup_group)

        storage_group = Adw.PreferencesGroup(title=_("Storage"))
        image_cache_row = Adw.ActionRow(title=_("Image Cache"))
        clear_cache_button = Gtk.Button(label=_("Clear"), valign=Gtk.Align.CENTER)
        image_cache_row.add_suffix(clear_cache_button)
        storage_group.add(image_cache_row)
        clear_cache_button.connect("clicked", _on_clear_image_cache, self.image_cache)
        _show_image_cache_size(self.image_cache, image_cache_row, clear_cache_button)

        general_page.add(storage_group)

        self.add(general_page)
