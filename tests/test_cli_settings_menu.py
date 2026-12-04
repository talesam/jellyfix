"""The interactive settings menus act on the chosen item in any language."""

import json

import pytest
import questionary

from jellyfix.cli import interactive
from jellyfix.cli.interactive import InteractiveCLI
from jellyfix.utils.config import Config


def _translate(msgid: str) -> str:
    # A catalog whose label for a toggle does not contain the translation of a
    # shorter msgid, as in most real catalogs.
    return f"T({msgid})"


class _Menu:
    """Stands in for questionary.select, choosing items by their visible title."""

    def __init__(self, picks):
        self.picks = list(picks)

    def __call__(self, message, choices, **kwargs):
        wanted = _translate(self.picks.pop(0))
        for choice in choices:
            title = choice.title if isinstance(choice, questionary.Choice) else choice
            if wanted in title:
                answer = choice.value if isinstance(choice, questionary.Choice) else choice
                return type("Question", (), {"ask": lambda self: answer})()
        raise AssertionError(f"no menu item titled {wanted!r}")


@pytest.mark.parametrize(
    ("menu", "label", "key"),
    [
        ("_subtitle_settings_menu", "Rename language variants (lang2→lang, lang3→lang)", "rename_por2"),
        ("_subtitle_settings_menu", "Remove duplicate variants (lang2, lang3)", "remove_language_variants"),
        ("_subtitle_settings_menu", "Add language code to subtitles", "rename_no_lang"),
        ("_subtitle_settings_menu", "Remove foreign subtitles", "remove_foreign_subs"),
        ("_subtitle_settings_menu", "Fix Mirabel files (.pt-BR.hi → .por)", "fix_mirabel_files"),
        ("_metadata_settings_menu", "Fetch metadata (TMDB/TVDB)", "fetch_metadata"),
        ("_metadata_settings_menu", "Ask when multiple TMDB results", "ask_on_multiple_results"),
        ("_file_org_settings_menu", "Organize in folders (Season XX)", "organize_folders"),
        ("_file_org_settings_menu", "Add quality tags (1080p, 720p, etc)", "add_quality_tag"),
        ("_file_org_settings_menu", "Use ffprobe for quality detection", "use_ffprobe"),
        ("_file_org_settings_menu", "Rename NFO files to match video", "rename_nfo"),
        ("_file_org_settings_menu", "Remove non-media files (keep only videos/subtitles)", "remove_non_media"),
    ],
)
def test_toggle_saves_chosen_setting(tmp_path, monkeypatch, menu, label, key):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(interactive, "_", _translate)
    monkeypatch.setattr(interactive.questionary, "select", _Menu([label, "Back"]))
    config = Config()
    before = getattr(config, key)

    getattr(InteractiveCLI(config), menu)()

    assert getattr(config, key) is (not before)
    saved = json.loads((tmp_path / ".jellyfix" / "config.json").read_text(encoding="utf-8"))
    assert saved[key] is (not before)
