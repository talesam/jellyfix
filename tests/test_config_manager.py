"""Tests for utils/config_manager.py — persistent JSON config."""

import errno
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "usr" / "share"))

from jellyfix.utils import config_manager as config_manager_module
from jellyfix.utils.config_manager import ConfigManager
from jellyfix.utils.config import Config

CREDENTIAL_VARIABLES = ("TMDB_API_KEY", "OPENSUBTITLES_USERNAME", "OPENSUBTITLES_PASSWORD", "OPENSUBTITLES_APIKEY")


@pytest.fixture(autouse=True)
def no_credentials_in_environment(monkeypatch):
    for name in CREDENTIAL_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def config_manager(monkeypatch, tmp_path):
    """ConfigManager rooted in tmp_path instead of $HOME."""
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    return ConfigManager()


class TestBasicLoadSave:
    def test_load_returns_empty_when_file_missing(self, config_manager):
        assert config_manager.load() == {}

    def test_save_roundtrip(self, config_manager):
        config_manager.save({"foo": "bar", "n": 42})
        loaded = config_manager.load()
        assert loaded == {"foo": "bar", "n": 42}

    def test_get_default_when_missing(self, config_manager):
        assert config_manager.get("missing", default="fallback") == "fallback"

    def test_set_then_get(self, config_manager):
        config_manager.set("answer", 42)
        assert config_manager.get("answer") == 42

    def test_remove(self, config_manager):
        config_manager.set("k", "v")
        config_manager.remove("k")
        assert config_manager.get("k") is None

    def test_remove_missing_key_is_safe(self, config_manager):
        config_manager.remove("not-there")  # should not raise


class TestApiKeys:
    def test_tmdb_api_key_roundtrip(self, config_manager):
        config_manager.set_tmdb_api_key("abc123")
        assert config_manager.get_tmdb_api_key() == "abc123"
        config_manager.remove_tmdb_api_key()
        assert config_manager.get_tmdb_api_key() is None

    def test_opensubtitles_accounts_append_and_update(self, config_manager):
        config_manager.set_opensubtitles_credentials("first", "one")
        config_manager.set_opensubtitles_credentials("second", "two")
        config_manager.set_opensubtitles_credentials("FIRST", "updated")

        assert config_manager.get_opensubtitles_accounts() == [
            {"username": "FIRST", "password": "updated"},
            {"username": "second", "password": "two"},
        ]
        assert config_manager.get_opensubtitles_credentials() == ("FIRST", "updated")

    def test_opensubtitles_legacy_login_is_migrated(self, config_manager):
        config_manager.save(
            {
                "opensubtitles_username": "legacy",
                "opensubtitles_password": "secret",
            }
        )

        assert config_manager.get_opensubtitles_accounts() == [
            {"username": "legacy", "password": "secret"},
        ]

    def test_remove_opensubtitles_accounts_removes_legacy_keys(self, config_manager):
        config_manager.set_opensubtitles_credentials("first", "one")
        config_manager.set_opensubtitles_credentials("second", "two")

        config_manager.remove_opensubtitles_credentials()

        assert config_manager.get_opensubtitles_accounts() == []


class TestRecentLibraries:
    def test_empty_initially(self, config_manager):
        assert config_manager.get_recent_libraries() == []

    def test_add_recent_library(self, config_manager):
        config_manager.add_recent_library("/path/one")
        libs = config_manager.get_recent_libraries()
        assert len(libs) == 1
        assert libs[0]["path"] == "/path/one"

    def test_add_dedupes_and_moves_to_front(self, config_manager):
        config_manager.add_recent_library("/path/a")
        config_manager.add_recent_library("/path/b")
        config_manager.add_recent_library("/path/a")  # re-add
        libs = config_manager.get_recent_libraries()
        assert len(libs) == 2
        assert libs[0]["path"] == "/path/a"
        assert libs[1]["path"] == "/path/b"

    def test_capped_at_ten(self, config_manager):
        for i in range(15):
            config_manager.add_recent_library(f"/path/{i}")
        libs = config_manager.get_recent_libraries(max_count=100)
        assert len(libs) == 10
        # Most recent first
        assert libs[0]["path"] == "/path/14"

    def test_max_count_param(self, config_manager):
        for i in range(8):
            config_manager.add_recent_library(f"/path/{i}")
        assert len(config_manager.get_recent_libraries(max_count=3)) == 3

    def test_remove_one(self, config_manager):
        config_manager.add_recent_library("/path/a")
        config_manager.add_recent_library("/path/b")
        config_manager.remove_recent_library("/path/a")
        assert [lib["path"] for lib in config_manager.get_recent_libraries()] == ["/path/b"]

    def test_clear(self, config_manager):
        config_manager.add_recent_library("/path/one")
        config_manager.clear_recent_libraries()
        assert config_manager.get_recent_libraries() == []


class TestKeepRecentLibraries:
    def test_default_is_false(self, config_manager):
        assert config_manager.get_keep_recent_libraries() is False

    def test_set_then_get(self, config_manager):
        config_manager.set_keep_recent_libraries(True)
        assert config_manager.get_keep_recent_libraries() is True

    def test_legacy_clear_recent_on_start_migration(self, config_manager):
        # Legacy: clear_recent_on_start=False means user wanted to keep libraries
        config_manager.set("clear_recent_on_start", False)
        assert config_manager.get_keep_recent_libraries() is True

        # When setting via the new API, the legacy key is dropped
        config_manager.set_keep_recent_libraries(False)
        assert "clear_recent_on_start" not in config_manager.load()


class TestCorruptedFile:
    def test_corrupted_json_returns_empty(self, config_manager):
        config_manager.config_file.write_text("{ not valid")
        assert config_manager.load() == {}

    def test_corrupt_file_survives_saves(self, config_manager):
        """Guards: recovery: a damaged config.json keeps its keys for the owner."""
        damaged = b'{"tmdb_api_key": "secret", '
        config_manager.config_file.write_bytes(damaged)

        config_manager.set("first", 1)
        config_manager.set("second", 2)

        assert config_manager.load() == {"first": 1, "second": 2}
        kept = [path for path in config_manager.config_dir.iterdir() if path.read_bytes() == damaged]
        assert kept, "the damaged config.json was overwritten"

    def test_corrupt_file_restores_backup(self, config_manager):
        config_manager.set("a", 1)
        config_manager.set("b", 2)
        config_manager.config_file.write_text("{ not valid")

        assert config_manager.load() == {"a": 1}
        config_manager.set("c", 3)
        assert config_manager.load() == {"a": 1, "c": 3}

    def test_each_corruption_kept_private(self, config_manager):
        """Guards: recovery: a second corruption keeps the first one's copy."""
        damaged = [b'{"tmdb_api_key": "one", ', b'{"tmdb_api_key": "two", ']
        for content in damaged:
            config_manager.config_file.write_bytes(content)
            config_manager.config_file.chmod(0o644)
            assert config_manager.load() == {}

        kept = {path.read_bytes(): stat.S_IMODE(path.stat().st_mode) for path in config_manager.config_dir.iterdir()}
        assert {content: kept.get(content) for content in damaged} == {
            damaged[0]: 0o600,
            damaged[1]: 0o600,
        }

    def test_corrupt_copy_survives_chmod_failure(self, config_manager, monkeypatch):
        """Guards: recovery: the moved copy is the only one of the keys."""
        damaged = b'{"tmdb_api_key": "secret", '
        config_manager.config_file.write_bytes(damaged)

        def failing_chmod(*args, **kwargs):
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(config_manager_module.os, "chmod", failing_chmod)
        assert config_manager.load() == {}
        assert [path for path in config_manager.config_dir.iterdir() if path.read_bytes() == damaged]

    def test_read_error_blocks_saves(self, config_manager, monkeypatch):
        """Guards: data loss: a read error must not turn into a one-key save."""
        config_manager.set("tmdb_api_key", "secret")
        saved = config_manager.config_file.read_bytes()

        def failing_open(*args, **kwargs):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(config_manager_module, "open", failing_open, raising=False)
        assert config_manager.get("tmdb_api_key", "default") == "default"
        with pytest.raises(OSError):
            config_manager.set("other", 1)
        with pytest.raises(OSError):
            config_manager.remove("tmdb_api_key")
        assert config_manager.config_file.read_bytes() == saved

    @pytest.mark.parametrize(
        "remember",
        [
            lambda manager: manager.add_recent_library("/media/movies"),
            lambda manager: manager.remove_recent_library("/media/movies"),
            lambda manager: manager.clear_recent_libraries(),
            lambda manager: manager.set_last_directory("/media/movies"),
        ],
        ids=["add-recent", "remove-recent", "clear-recent", "last-directory"],
    )
    def test_read_error_skips_program_state(self, config_manager, monkeypatch, remember):
        """Guards: data loss: remembered folders neither overwrite nor stop the program."""
        config_manager.set("tmdb_api_key", "secret")
        saved = config_manager.config_file.read_bytes()

        def failing_open(*args, **kwargs):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(config_manager_module, "open", failing_open, raising=False)
        remember(config_manager)
        assert config_manager.config_file.read_bytes() == saved

    def test_non_object_json_returns_empty(self, config_manager):
        config_manager.config_file.write_text("[1, 2]")
        assert config_manager.load() == {}
        assert config_manager.get("tmdb_api_key") is None


class TestPrivateFiles:
    def test_read_only_home_still_loads(self, monkeypatch, tmp_path):
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        config_dir = tmp_path / ".jellyfix"
        config_dir.mkdir()
        config_dir.chmod(0o755)
        (config_dir / "config.json").write_text('{"tmdb_api_key": "saved"}')

        def read_only_chmod(path, mode):
            raise OSError(errno.EROFS, "Read-only file system")

        monkeypatch.setattr(Path, "chmod", read_only_chmod)
        assert ConfigManager().get("tmdb_api_key") == "saved"

    def test_read_only_home_without_folder(self, monkeypatch, tmp_path):
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

        def read_only_mkdir(path, mode=0o777, parents=False, exist_ok=False):
            raise OSError(errno.EROFS, "Read-only file system")

        monkeypatch.setattr(Path, "mkdir", read_only_mkdir)
        manager = ConfigManager()
        assert manager.get("tmdb_api_key", "default") == "default"
        with pytest.raises(OSError):
            manager.set("tmdb_api_key", "new")

    def test_saved_files_owner_only(self, monkeypatch, tmp_path):
        """Guards: security: config.json holds API keys and passwords."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        config_dir = tmp_path / ".jellyfix"
        config_dir.mkdir()
        config_dir.chmod(0o755)
        (config_dir / "config.json").write_text("{}")
        (config_dir / "config.json").chmod(0o644)
        manager = ConfigManager()
        manager.set("tmdb_api_key", "secret")

        def mode(path):
            return stat.S_IMODE(path.stat().st_mode)

        assert mode(config_dir) == 0o700
        assert mode(manager.config_file) == 0o600
        assert mode(manager.config_file.with_suffix(".bak")) == 0o600
        assert [path.name for path in config_dir.iterdir() if path.suffix == ".tmp"] == []


class TestMinPtWords:
    def test_default(self, config_manager):
        assert config_manager.get_min_pt_words() == 5

    def test_custom(self, config_manager):
        config_manager.set_min_pt_words(10)
        assert config_manager.get_min_pt_words() == 10


class TestConfigPersistentSettings:
    def test_kept_languages_are_normalized(self, config_manager):
        config_manager.set("kept_languages", ["pt-PT", "pt_BR", "eng"])

        config = Config()
        config.load_persistent_settings()

        assert config.kept_languages == ["por-pt", "por", "eng"]

    def test_startup_reads_file_once(self, config_manager, monkeypatch):
        config_manager.set("fetch_metadata", False)
        reads = []
        load = ConfigManager.load
        monkeypatch.setattr(ConfigManager, "load", lambda manager: reads.append(1) or load(manager))

        config = Config()
        config.load_persistent_settings()

        assert config.fetch_metadata is False
        assert len(reads) == 1

    def test_opensubtitles_accounts_are_loaded(self, config_manager):
        config_manager.set_opensubtitles_credentials("first", "one")
        config_manager.set_opensubtitles_credentials("second", "two")

        config = Config()
        config.load_persistent_settings()

        assert config.opensubtitles_accounts == [
            {"username": "first", "password": "one"},
            {"username": "second", "password": "two"},
        ]
        assert config.opensubtitles_username == "first"

    def test_environment_beats_saved_credentials(self, config_manager, monkeypatch):
        config_manager.set_tmdb_api_key("saved-key")
        config_manager.set_opensubtitles_credentials("first", "one")
        config_manager.set_opensubtitles_credentials("second", "saved")
        monkeypatch.setenv("TMDB_API_KEY", "env-key")
        monkeypatch.setenv("OPENSUBTITLES_USERNAME", "second")
        monkeypatch.setenv("OPENSUBTITLES_PASSWORD", "env")

        config = Config()
        config.load_persistent_settings()

        assert config.tmdb_api_key == "env-key"
        assert config.tmdb_api_key_from_env
        assert config.opensubtitles_accounts == [
            {"username": "second", "password": "env"},
            {"username": "first", "password": "one"},
        ]
        assert (config.opensubtitles_username, config.opensubtitles_password) == ("second", "env")

    def test_saved_key_source_is_file(self, config_manager):
        config_manager.set_tmdb_api_key("saved-key")

        config = Config()
        config.load_persistent_settings()

        assert config.tmdb_api_key == "saved-key"
        assert not config.tmdb_api_key_from_env


class TestOpenSubtitlesAccounts:
    def test_add_reads_file_once(self, config_manager, monkeypatch):
        """Guards: data loss: a second, failing read must not drop saved accounts."""
        config_manager.set_opensubtitles_credentials("first", "one")
        real_load = ConfigManager.load
        calls = []

        def load_failing_after_first(self):
            calls.append(None)
            if len(calls) > 1:
                raise OSError(5, "Input/output error")
            return real_load(self)

        monkeypatch.setattr(ConfigManager, "load", load_failing_after_first)
        config_manager.set_opensubtitles_credentials("second", "two")
        monkeypatch.setattr(ConfigManager, "load", real_load)

        assert [account["username"] for account in config_manager.get_opensubtitles_accounts()] == [
            "first",
            "second",
        ]
