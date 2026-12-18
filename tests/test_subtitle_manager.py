"""Tests for core/subtitle_manager.py language handling."""

import sys
from pathlib import Path

import pytest
from babelfish import Language
from subliminal.subtitle import Subtitle

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "usr" / "share"))

from jellyfix.core.subtitle_manager import SubtitleManager, _patch_opensubtitlescom_languages


class DummyConfig:
    kept_languages = ["por", "eng"]
    subtitle_providers = ["opensubtitlescom"]
    subtitle_extra_providers = []
    subtitle_max_pages = 1
    subtitle_timeout = 15
    opensubtitles_username = ""
    opensubtitles_password = ""
    opensubtitles_apikey = ""
    opensubtitles_accounts = []
    min_pt_words = 5


ENGLISH_SUBTITLE = (
    "1\n00:00:01,000 --> 00:00:04,000\n"
    "You cannot leave this place right now because we still have important work to do. "
    "She will return home when everything is finished, and he wants to speak with everyone. "
    "Where did you find these people and why are they waiting outside the building?\n"
)


class DummySubtitle:
    def __init__(self, language, release_info=""):
        self.language = language
        self.release_info = release_info


def test_build_languages_uses_portugal_variant(monkeypatch):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()

    langs = manager._build_languages(["por-pt"])

    assert Language("por", "PT") in langs
    assert Language("por", "BR") not in langs


def test_opensubtitlescom_provider_allows_portugal_portuguese(monkeypatch):
    import jellyfix.core.subtitle_manager as subtitle_manager
    from subliminal.providers.opensubtitlescom import OpenSubtitlesComProvider

    monkeypatch.setattr(subtitle_manager, "_OSCOM_LANGUAGES_PATCHED", False)
    OpenSubtitlesComProvider.languages.discard(Language("por", "PT"))

    _patch_opensubtitlescom_languages()

    assert Language("por", "PT") in OpenSubtitlesComProvider.languages


def test_build_languages_keeps_existing_portuguese_brazil_behavior(monkeypatch):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()

    langs = manager._build_languages(["por"])

    assert Language("por") in langs
    assert Language("por", "BR") in langs
    assert Language("por", "PT") not in langs


def test_subtitle_language_code_preserves_portugal_variant(monkeypatch):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    sub = DummySubtitle(Language("por", "PT"))

    assert manager._subtitle_language_code(sub) == "por-pt"


def test_generic_portuguese_release_stays_generic(monkeypatch):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    sub = DummySubtitle(Language("por"), release_info="Portuguese subtitles")

    assert manager._subtitle_language_code(sub) == "por"


def test_extract_tmdb_info_cleans_raw_release_filename():
    path = Path("/tmp/a/Barba.Ensopada.De.Sangue.2025.1080p.AMZNWEB.mp4")

    assert SubtitleManager.extract_tmdb_info_from_path(path) == (
        None,
        "Barba Ensopada De Sangue",
        2025,
    )


def test_download_only_searches_for_missing_sidecar_language(monkeypatch, tmp_path):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    (tmp_path / "Movie.eng.srt").write_text("English", encoding="utf-8")
    searched = {}

    def fake_search(video_path, languages, providers, min_score):
        searched["languages"] = languages
        return {}

    monkeypatch.setattr(manager, "_search_by_hash", fake_search)

    result = manager.download_subtitles(video, languages=["eng", "por"])

    assert set(result) == {"eng"}
    assert result["eng"] == []
    assert Language("eng") not in searched["languages"]
    assert Language("por") in searched["languages"]


def test_download_detects_untagged_sidecar_before_search(monkeypatch, tmp_path):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    (tmp_path / "Movie.srt").write_text(ENGLISH_SUBTITLE, encoding="utf-8")
    searched = {}

    def fake_search(video_path, languages, providers, min_score):
        searched["languages"] = languages
        return {}

    monkeypatch.setattr(manager, "_search_by_hash", fake_search)

    result = manager.download_subtitles(video, languages=["eng", "por"])

    assert result["eng"] == []
    assert Language("eng") not in searched["languages"]
    assert Language("por") in searched["languages"]


def test_download_skips_search_when_all_languages_exist(monkeypatch, tmp_path):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    (tmp_path / "Movie.en.srt").write_text("English", encoding="utf-8")
    (tmp_path / "Movie.pt-BR.ass").write_text("Português", encoding="utf-8")

    def unexpected_search(*args, **kwargs):
        raise AssertionError("provider search must not run")

    monkeypatch.setattr(manager, "_search_by_hash", unexpected_search)

    result = manager.download_subtitles(video, languages=["eng", "por"])

    assert result == {"eng": [], "por": []}


def test_existing_subtitles_ignore_other_video_sidecars(monkeypatch, tmp_path):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    (tmp_path / "Other.eng.srt").write_text("English", encoding="utf-8")

    assert manager._existing_subtitle_languages(video) == {}


@pytest.mark.parametrize(("sidecar", "content"), [("Movie.eng.forced.srt", "Forced"), ("Movie.por.srt", "")])
def test_sidecar_leaves_language_missing(monkeypatch, tmp_path, sidecar, content):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    (tmp_path / sidecar).write_text(content, encoding="utf-8")

    assert manager._existing_subtitle_languages(video) == {}


class FakePool:
    """AsyncProviderPool stand-in: answers list_subtitles from a table, records each call."""

    def __init__(self, answers, listed):
        self.answers = answers
        self.listed = listed

    def __call__(self, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def list_subtitles(self, video, languages):
        self.listed.append((video, set(languages)))
        return list(self.answers.get(getattr(video, "name", video), []))


def test_batch_lists_only_missing_languages(monkeypatch, tmp_path):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    first = tmp_path / "First.mkv"
    second = tmp_path / "Second.mkv"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    (tmp_path / "First.eng.srt").write_text("English", encoding="utf-8")
    listed = []
    monkeypatch.setattr("jellyfix.core.subtitle_manager.scan_video", lambda path: path.name)
    monkeypatch.setattr("subliminal.AsyncProviderPool", FakePool({}, listed))

    result = manager.download_subtitles_batch([first, second], languages=["eng", "por"])

    assert result[first] == {"eng": []}
    assert ("First.mkv", manager._build_languages(["por"])) in listed
    assert ("Second.mkv", manager._build_languages(["eng", "por"])) in listed


def test_empty_download_rotates_to_next_opensubtitles_account(monkeypatch):
    class MultiAccountConfig(DummyConfig):
        opensubtitles_accounts = [
            {"username": "limited", "password": "one"},
            {"username": "available", "password": "two"},
        ]

    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: MultiAccountConfig())
    manager = SubtitleManager()
    sub = DummySubtitle(Language("eng"))
    sub.provider_name = "opensubtitlescom"
    sub.content = None
    attempted = []
    monkeypatch.setattr("jellyfix.core.subtitle_manager.time.sleep", lambda seconds: None)

    def fake_download(subtitles, provider_configs):
        username = provider_configs["opensubtitlescom"]["username"]
        attempted.append(username)
        if username == "available":
            subtitles[0].content = b"subtitle"

    monkeypatch.setattr("subliminal.download_subtitles", fake_download)

    assert manager._retry_with_next_opensubtitles_account(sub) is True
    assert attempted == ["available"]
    assert manager._get_provider_configs()["opensubtitlescom"]["username"] == "available"


def test_build_languages_reads_bibliographic_codes(monkeypatch):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()

    # ISO 639-2 pairs B/T: fre/fra, ger/deu, chi/zho, dut/nld; eng is both.
    assert manager._build_languages(["fre", "ger", "chi", "dut", "eng"]) == {
        Language("fra"),
        Language("deu"),
        Language("zho"),
        Language("nld"),
        Language("eng"),
    }


@pytest.mark.parametrize(
    ("language", "code", "name"),
    [
        (Language("fra"), "fre", "Français"),
        (Language("deu"), "ger", "Deutsch"),
        (Language("zho"), "chi", "中文"),
        (Language("eng"), "eng", "English"),
        # Cantonese has an ISO 639-3 code only.
        (Language("yue"), "yue", "YUE"),
    ],
)
def test_subtitle_language_uses_bibliographic_code(monkeypatch, language, code, name):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    sub = DummySubtitle(language)

    assert manager._subtitle_language_code(sub) == code
    assert manager._get_language_display_info(sub)[0] == name


class DownloadedSubtitle(Subtitle):
    """A provider's subtitle; content stays None until a download fills it."""

    provider_name = "podnapisi"

    def __init__(self, language, content, release_info=""):
        super().__init__(language)
        self.release_info = release_info
        if content is not None:
            self.content = content


SRT_HEADER = b"1\n00:00:01,000 --> 00:00:04,000\n"
# Bytes chardet finds no encoding for (it answers None).
UNDETECTABLE = bytes([0x81, 0x8D, 0x8F, 0x90, 0x9D]) * 20
ASS_SUBTITLE = (
    "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
    "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:01.00,0:00:04.00,Default,,0,0,0,,Olá, mundo\n"
).encode()


def _save_downloaded(manager, sub, video, path):
    """Save sub next to video through the manual or the hash-search path."""
    if path == "manual":
        from jellyfix.core.subtitle_manager import SubtitleResult

        result = SubtitleResult(
            id="1",
            language="por",
            provider=sub.provider_name,
            release_name="",
            score=0,
            subtitle_obj=sub,
        )
        return manager.download_selected_subtitle(result, video)
    saved = manager._save_subtitles(None, video, [sub])
    return saved["por"][0] if saved.get("por") else None


@pytest.mark.parametrize("path", ["manual", "hash"])
@pytest.mark.parametrize(
    ("content", "file_name", "text"),
    [
        # A provider error page is no subtitle: nothing is written.
        (b"<html><body>Too many requests</body></html>\n", None, None),
        # latin-1 maps each byte to the code point of the same value.
        (SRT_HEADER + UNDETECTABLE + b"\n", "Movie.por.srt", (SRT_HEADER + UNDETECTABLE + b"\n").decode("latin-1")),
        (ASS_SUBTITLE, "Movie.por.ass", ASS_SUBTITLE.decode("utf-8")),
        # MPL2 times are deciseconds ([10] = 1 s); Jellyfin reads no .mpl, so it is stored as SRT.
        ("[10][40]Olá, mundo\n".encode(), "Movie.por.srt", "1\n00:00:01,000 --> 00:00:04,000\nOlá, mundo\n\n"),
    ],
)
def test_downloaded_subtitle_written_as_its_format(monkeypatch, tmp_path, path, content, file_name, text):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    monkeypatch.setattr("subliminal.download_subtitles", lambda subtitles, provider_configs: None)
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")

    saved = _save_downloaded(manager, DownloadedSubtitle(Language("por"), content), video, path)

    if file_name is None:
        assert saved is None
        assert sorted(p.name for p in tmp_path.iterdir()) == ["Movie.mkv"]
    else:
        assert saved == tmp_path / file_name
        assert saved.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("path", ["manual", "hash"])
def test_existing_sidecar_kept(monkeypatch, tmp_path, path):
    """Guards: data loss: a download never replaces the user's subtitle."""
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    downloads = []
    monkeypatch.setattr(
        "subliminal.download_subtitles",
        lambda subtitles, provider_configs: downloads.extend(subtitles),
    )
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    sidecar = tmp_path / "Movie.por.srt"
    sidecar.write_bytes(b"user subtitle")

    saved = _save_downloaded(manager, DownloadedSubtitle(Language("por"), None), video, path)

    assert sidecar.read_bytes() == b"user subtitle"
    assert downloads == []
    assert saved in (sidecar, None)


@pytest.mark.parametrize("search", ["hash", "batch", "title"])
def test_one_download_per_language(monkeypatch, tmp_path, search):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    downloads = []

    def fake_download(subtitles, provider_configs):
        for sub in subtitles:
            downloads.append(sub)
            sub.content = SRT_HEADER + sub.release_info.encode() + b"\n"

    monkeypatch.setattr("subliminal.download_subtitles", fake_download)
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    # A search for por and por-BR answers one subtitle each, best first, and a pt-PT one nobody asked for.
    best = DownloadedSubtitle(Language("por"), None, release_info="best")
    other = DownloadedSubtitle(Language("por", "BR"), None, release_info="other")
    portugal = DownloadedSubtitle(Language("por"), None, release_info="Movie [PT]")
    monkeypatch.setattr("jellyfix.core.subtitle_manager.scan_video", lambda path: path.name)
    monkeypatch.setattr("subliminal.AsyncProviderPool", FakePool({"Movie.mkv": [best, other, portugal]}, []))

    if search == "hash":
        saved = manager._search_by_hash(video, manager._build_languages(["por"]))
    elif search == "title":
        saved = manager._search_by_title(video, "Movie", None, manager._build_languages(["por"]))
    else:
        saved = manager.download_subtitles_batch([video], languages=["por"])[video]

    assert downloads == [best]
    assert saved == {"por": [tmp_path / "Movie.por.srt"]}
    assert (tmp_path / "Movie.por.srt").read_bytes().endswith(b"best\n")


def test_download_replaces_empty_sidecar(monkeypatch, tmp_path):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())

    def fake_download(subtitles, provider_configs):
        for sub in subtitles:
            sub.content = SRT_HEADER + b"best\n"

    monkeypatch.setattr("subliminal.download_subtitles", fake_download)
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    (tmp_path / "Movie.pt-BR.srt").write_bytes(b"")
    (tmp_path / "Movie.eng.srt").write_bytes(b"")
    monkeypatch.setattr("jellyfix.core.subtitle_manager.scan_video", lambda path: path.name)
    best = DownloadedSubtitle(Language("por"), None, release_info="best")
    monkeypatch.setattr("subliminal.AsyncProviderPool", FakePool({"Movie.mkv": [best]}, []))

    manager._search_by_hash(video, manager._build_languages(["por"]))

    # The empty English sidecar is no Portuguese one, so it waits for its own download.
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["Movie.eng.srt", "Movie.mkv", "Movie.por.srt"]


def test_account_edit_reaches_existing_manager(monkeypatch):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    manager.config.opensubtitles_accounts = [{"username": "old", "password": "one"}]
    assert manager._get_provider_configs()["opensubtitlescom"].get("username") == "old"

    manager.config.opensubtitles_accounts = [{"username": "new", "password": "two"}]

    assert manager._get_provider_configs()["opensubtitlescom"]["username"] == "new"
    assert manager._has_opensubtitles_login()


def test_failed_write_leaves_no_subtitle(monkeypatch, tmp_path):
    """Guards: data loss: a half-written file would count as present forever."""
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")

    def disk_full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("os.replace", disk_full)
    sub = DownloadedSubtitle(Language("por"), SRT_HEADER + b"Ola\n")

    assert manager._save_subtitles(None, video, [sub]) == {}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Movie.mkv"]


def test_subtitle_as_readable_as_video(monkeypatch, tmp_path):
    monkeypatch.setattr("jellyfix.core.subtitle_manager.get_config", lambda: DummyConfig())
    manager = SubtitleManager()
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"video")
    # A media server usually reads the library under its own account.
    video.chmod(0o644)

    saved = manager._save_subtitles(None, video, [DownloadedSubtitle(Language("por"), SRT_HEADER + b"Ola\n")])

    assert saved["por"][0].stat().st_mode & 0o777 == 0o644
