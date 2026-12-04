#!/usr/bin/env python3
#
# cache.py - Cache management with automatic expiration
#

"""
File caching system with automatic expiration.

This module provides a cache manager that stores files locally
with automatic expiration after a configurable number of days.

Usage:
    from utils.cache import CacheManager

    cache = CacheManager(Path.home() / '.jellyfix' / 'cache' / 'images')

    # Save content
    path = cache.save("poster_12345", image_bytes, ext='jpg')

    # Retrieve content
    cached_path = cache.get("poster_12345")

    # Clear cache
    cache.clear_all()
"""

from pathlib import Path
from typing import Any
import json
import hashlib
import logging
import threading
from datetime import UTC, datetime, timedelta

from .atomic_write import write_atomically

_log = logging.getLogger(__name__)


def _entry_time(entry: dict) -> datetime:
    """When an index entry was saved; earlier versions wrote local time without its offset."""
    return datetime.fromisoformat(entry['timestamp']).astimezone()


class CacheManager:
    """Manages file caching with automatic expiration.

    Poster threads share one instance: every method that reads or changes
    ``index`` holds ``_lock``.
    """

    def __init__(self, cache_dir: Path, expiration_days: int = 30):
        """
        Initialize cache manager.

        Args:
            cache_dir: Directory the manager owns whole: clear_all empties it
            expiration_days: Days until cached files expire (default: 30)
        """
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.index_file = self.cache_dir / 'index.json'
        self.expiration_days = expiration_days
        self.index: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

        self._load_index()
        self._cleanup_expired()

    def _load_index(self):
        """Load the index; one that cannot be read or parsed starts the cache fresh."""
        try:
            with open(self.index_file, encoding='utf-8') as f:
                index = json.load(f)
            if not isinstance(index, dict):
                raise ValueError(f"top level is {type(index).__name__}, not an object")
        except FileNotFoundError:
            index = {}
        except (ValueError, OSError) as e:
            _log.warning("Cache index %s unreadable (%s) — starting fresh", self.index_file, e)
            index = {}
        self.index = {
            key: entry for key, entry in index.items()
            if isinstance(entry, dict) and isinstance(entry.get('path'), str)
            and 'timestamp' in entry
        }

    def _save_index(self):
        """Atomically replace the index file; the caller holds ``_lock``."""
        content = json.dumps(self.index, indent=2, ensure_ascii=False).encode('utf-8')
        try:
            write_atomically(self.index_file, content)
        except OSError as e:
            _log.warning("Could not save cache index %s: %s", self.index_file, e)

    def _cleanup_expired(self):
        """Remove expired cache entries"""
        expired_keys = []
        now = datetime.now(UTC)

        for key, entry in self.index.items():
            try:
                cached_time = _entry_time(entry)
                if now - cached_time > timedelta(days=self.expiration_days):
                    expired_keys.append(key)
            except (KeyError, ValueError):
                # Invalid entry, mark for removal
                expired_keys.append(key)

        # Remove expired entries
        for key in expired_keys:
            self._remove_entry(key)

        if expired_keys:
            self._save_index()

    def _remove_entry(self, key: str):
        """
        Remove a cache entry and its file.

        Args:
            key: Cache key to remove
        """
        entry = self.index.pop(key, None)
        if entry and entry.get('path'):
            Path(entry['path']).unlink(missing_ok=True)

    def _generate_filename(self, key: str, ext: str = 'dat') -> str:
        """
        Generate a unique filename for a cache key.

        Args:
            key: Cache key
            ext: File extension (without dot)

        Returns:
            Filename (e.g., 'abc123def456.jpg')
        """
        hash_digest = hashlib.sha256(key.encode()).hexdigest()
        return f"{hash_digest}.{ext}"

    def get(self, key: str) -> str | None:
        """
        Get cached file path if exists and not expired.

        Args:
            key: Cache key

        Returns:
            Path to cached file, or None if not found/expired
        """
        with self._lock:
            if key not in self.index:
                return None

            entry = self.index[key]
            file_path = Path(entry['path'])

            # Check if file exists
            if not file_path.exists():
                del self.index[key]
                self._save_index()
                return None

            # Check expiration
            try:
                cached_time = _entry_time(entry)
                if datetime.now(UTC) - cached_time > timedelta(days=self.expiration_days):
                    self._remove_entry(key)
                    self._save_index()
                    return None
            except (KeyError, ValueError):
                # Invalid timestamp, remove entry
                self._remove_entry(key)
                self._save_index()
                return None

            return str(file_path)

    def save(self, key: str, content: bytes, ext: str = 'dat') -> Path:
        """
        Save content to cache and return path.

        Args:
            key: Cache key (unique identifier)
            content: Binary content to cache
            ext: File extension (default: 'dat')

        Returns:
            Path to cached file
        """
        with self._lock:
            filename = self._generate_filename(key, ext)
            file_path = self.cache_dir / filename

            write_atomically(file_path, content)

            # Update index
            self.index[key] = {
                'path': str(file_path),
                'timestamp': datetime.now(UTC).isoformat(),
                'size': len(content),
                'ext': ext
            }
            self._save_index()

            return file_path

    def clear_all(self):
        """Remove every file in the cache directory, indexed or not."""
        with self._lock:
            for file_path in self.cache_dir.iterdir():
                if file_path.is_file():
                    file_path.unlink(missing_ok=True)
            self.index = {}

    def get_cache_size(self) -> int:
        """Bytes on disk of every file clear_all removes."""
        with self._lock:
            return sum(
                file_path.stat().st_size
                for file_path in self.cache_dir.iterdir()
                if file_path.is_file()
            )
