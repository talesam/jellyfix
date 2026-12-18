"""Tests for utils/cache.py — file caching with expiration."""

import json
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "usr" / "share"))

from jellyfix.utils.cache import CacheManager


@pytest.fixture
def cache(tmp_path):
    return CacheManager(cache_dir=tmp_path, expiration_days=30)


class TestSaveAndGet:
    def test_save_returns_path(self, cache):
        path = cache.save("k1", b"hello", ext="txt")
        assert path.exists()
        assert path.read_bytes() == b"hello"

    def test_get_returns_path(self, cache):
        cache.save("k1", b"hello", ext="txt")
        result = cache.get("k1")
        assert result is not None
        assert Path(result).read_bytes() == b"hello"

    def test_get_missing_key(self, cache):
        assert cache.get("never-set") is None

    def test_save_overwrites_index_entry(self, cache):
        cache.save("k1", b"first")
        cache.save("k1", b"second")
        assert Path(cache.get("k1")).read_bytes() == b"second"


class TestExpiration:
    # Earlier versions wrote local time without its offset.
    @pytest.mark.parametrize("zone", [UTC, None], ids=["utc", "naive-local"])
    @pytest.mark.parametrize(("age", "kept"), [(1, True), (60, False)])
    def test_entry_expires_after_its_days(self, tmp_path, zone, age, kept):
        cache = CacheManager(cache_dir=tmp_path, expiration_days=30)
        cache.save("k1", b"x")
        written = datetime.now(UTC).astimezone() - timedelta(days=age)
        cache.index["k1"]["timestamp"] = (
            written.astimezone(zone) if zone else written.replace(tzinfo=None)
        ).isoformat()
        cache._save_index()

        assert (cache.get("k1") is not None) == kept
        assert ("k1" in cache.index) == kept

    def test_cleanup_expired_at_init(self, tmp_path):
        c1 = CacheManager(cache_dir=tmp_path, expiration_days=30)
        c1.save("k1", b"x")
        c1.index["k1"]["timestamp"] = (datetime.now(UTC) - timedelta(days=60)).isoformat()
        c1._save_index()

        # Fresh instance triggers cleanup
        c2 = CacheManager(cache_dir=tmp_path, expiration_days=30)
        assert "k1" not in c2.index


class TestClearOperations:
    def test_clear_all(self, cache):
        cache.save("k1", b"a")
        cache.save("k2", b"b")
        cache.clear_all()
        assert cache.get("k1") is None
        assert cache.get("k2") is None
        assert cache.index == {}

    def test_clear_all_removes_unindexed_files(self, cache, tmp_path):
        cache.save("k1", b"a", ext="jpg")
        (tmp_path / "orphan.jpg").write_bytes(b"lost from the index")
        cache.clear_all()
        assert list(tmp_path.iterdir()) == []

    def test_get_removes_orphan_file_reference(self, cache):
        cache.save("k1", b"x")
        # Delete the underlying file but leave the index entry
        Path(cache.index["k1"]["path"]).unlink()
        assert cache.get("k1") is None
        assert "k1" not in cache.index


class TestConcurrentSaves:
    def test_threads_share_index(self, cache, tmp_path):
        """Guards: concurrency: poster threads share one CacheManager."""
        errors = []
        start = threading.Barrier(8)

        def save_many(worker):
            start.wait()
            try:
                for n in range(80):
                    cache.save(f"poster_{worker}_{n}", b"x" * 64, ext="jpg")
            except Exception as error:  # noqa: BLE001 - collected for the assertion
                errors.append(error)

        threads = [threading.Thread(target=save_many, args=(w,)) for w in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert errors == []
        expected = {f"poster_{w}_{n}" for w in range(8) for n in range(80)}
        assert set(json.loads((tmp_path / "index.json").read_text())) == expected


class TestPosterFiles:
    def test_reader_never_sees_partial_file(self, cache):
        """Guards: concurrency: the preview reads a poster while it is rewritten."""
        size = 1 << 20
        path = cache.save("poster", b"a" * size, ext="jpg")
        sizes = set()
        done = threading.Event()

        def rewrite():
            for n in range(60):
                cache.save("poster", bytes([97 + n % 2]) * size, ext="jpg")
            done.set()

        writer = threading.Thread(target=rewrite)
        writer.start()
        while not done.is_set():
            sizes.add(len(path.read_bytes()))
        writer.join()

        assert sizes == {size}


class TestSize:
    def test_size_counts_every_file(self, cache, tmp_path):
        cache.save("k1", b"x" * 100)
        cache.save("k2", b"y" * 200)
        (tmp_path / "orphan.jpg").write_bytes(b"z" * 50)
        index_size = (tmp_path / "index.json").stat().st_size

        assert cache.get_cache_size() == 350 + index_size
        cache.clear_all()
        assert cache.get_cache_size() == 0


class TestCorruptedIndex:
    def test_corrupted_index_starts_fresh(self, tmp_path):
        (tmp_path / "index.json").write_text("{ not valid json")
        cache = CacheManager(cache_dir=tmp_path, expiration_days=30)
        assert cache.index == {}

    @pytest.mark.parametrize("content", [b"[1, 2]", b'{"k": 1}', b"\xff\xfe{}"])
    def test_unusable_index_starts_fresh(self, tmp_path, content):
        (tmp_path / "index.json").write_bytes(content)
        cache = CacheManager(cache_dir=tmp_path, expiration_days=30)
        assert cache.index == {}

    @pytest.mark.parametrize("entry", [{}, {"path": 5}, {"path": None}])
    def test_entry_without_path_dropped(self, tmp_path, entry):
        entry = {**entry, "timestamp": datetime.now(UTC).isoformat(), "size": 1}
        (tmp_path / "index.json").write_text(json.dumps({"k": entry}))
        cache = CacheManager(cache_dir=tmp_path, expiration_days=30)
        assert cache.get("k") is None
        assert cache.index == {}

    def test_index_with_invalid_timestamp_is_dropped(self, tmp_path):
        index_path = tmp_path / "index.json"
        index_path.write_text(
            json.dumps({"bad": {"path": str(tmp_path / "x.dat"), "timestamp": "not-a-date", "size": 0}})
        )
        cache = CacheManager(cache_dir=tmp_path, expiration_days=30)
        # Invalid timestamp entries are pruned by _cleanup_expired
        assert "bad" not in cache.index
