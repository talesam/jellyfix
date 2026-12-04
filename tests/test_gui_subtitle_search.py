"""Tests for how the manual subtitle search shows a release."""

import pytest

from jellyfix.gui.windows.subtitle_search_dialog import release_display_name


@pytest.mark.parametrize(
    ("release", "shown"),
    [
        ("suburbicon.2017.1080p.WEB-DL.subrip", "suburbicon.2017.1080p.WEB-DL"),
        ("Subway.Stories.1997.DVDRip.srt", "Subway.Stories.1997.DVDRip"),
        ("Alien.1979.REMASTERED.1080p.BluRay.SRT", "Alien.1979.REMASTERED.1080p.BluRay"),
        ("The.Substance.2024.WEBRip", "The.Substance.2024.WEBRip"),
    ],
)
def test_release_keeps_title_words(release, shown):
    assert release_display_name(release) == shown
