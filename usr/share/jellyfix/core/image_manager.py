#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# image_manager.py - Poster downloading and caching
#

"""
Image downloading and caching for movie/TV show posters.

This module downloads poster images from TMDB and caches them locally for
faster access.
"""

from pathlib import Path
from typing import Optional, Dict
import requests

from ..utils.cache import CacheManager
from ..utils.logger import get_logger
from ..utils.i18n import _


class ImageManager:
    """Manages poster downloading and caching"""

    # TMDB image sizes
    # https://developers.themoviedb.org/3/getting-started/images
    POSTER_SIZES = {
        'small': 'w185',
        'medium': 'w342',
        'large': 'w500',
        'original': 'original'
    }

    # TMDB image base URL
    IMAGE_BASE_URL = "https://image.tmdb.org/t/p"

    def __init__(self, cache_dir: Optional[Path] = None):
        """
        Initialize image manager.

        Args:
            cache_dir: Directory for image cache (default: ~/.jellyfix/cache/images)
        """
        self.logger = get_logger()
        if cache_dir is None:
            cache_root = Path.home() / '.jellyfix' / 'cache'
            cache_dir = cache_root / 'images'
            # Older versions kept posters and their index directly in
            # cache_root, beside subliminal's files.
            for legacy_file in (*cache_root.glob('*.jpg'), cache_root / 'index.json'):
                legacy_file.unlink(missing_ok=True)
        self.cache = CacheManager(cache_dir)

    def _build_image_url(self, path: str, size: str) -> str:
        """
        Build full TMDB image URL.

        Args:
            path: Image path from TMDB (e.g., '/abc123.jpg')
            size: Image size (e.g., 'w500', 'original')

        Returns:
            Full URL to image
        """
        return f"{self.IMAGE_BASE_URL}/{size}{path}"

    def _download_image(self, url: str, cache_key: str) -> Optional[Path]:
        """
        Download image from URL and cache it.

        Args:
            url: Image URL
            cache_key: Key for caching

        Returns:
            Path to cached image, or None if download failed
        """
        try:
            self.logger.debug(f"Downloading image: {url}")

            # Sessão compartilhada: baixar vários posters seguidos (biblioteca
            # grande, "Baixar Legendas para Todos") reaproveita a conexão com o
            # CDN em vez de refazer o handshake TLS a cada imagem.
            from ..utils.config import get_config
            from ..utils.http import get_session

            session = get_session('tmdb-images', timeout=get_config().image_download_timeout)
            # A transient CDN connection failure should not leave the preview empty.
            for attempt in range(2):
                try:
                    response = session.get(url)
                    break
                except (requests.ConnectionError, requests.Timeout):
                    if attempt == 1:
                        raise
                    self.logger.debug("Retrying image download after a connection failure")
            response.raise_for_status()

            # Save to cache
            local_path = self.cache.save(cache_key, response.content, ext='jpg')
            self.logger.debug(_("Downloaded image: %s") % local_path)

            return local_path

        except requests.RequestException as e:
            self.logger.error(_("Failed to download image: %s") % e)
            return None

        except Exception as e:
            self.logger.error(_("Unexpected error downloading image: %s") % e)
            return None

    def download_poster(self, metadata, size: str = 'medium') -> Optional[Path]:
        """
        Download movie/TV show poster and return local path.

        Args:
            metadata: Metadata object with poster_path and tmdb_id
            size: Poster size ('small', 'medium', 'large', 'original')

        Returns:
            Path to cached poster, or None if unavailable
        """
        # Check if metadata has poster_path
        if not hasattr(metadata, 'poster_path') or not metadata.poster_path:
            self.logger.debug("No poster_path in metadata")
            return None

        if not hasattr(metadata, 'tmdb_id') or not metadata.tmdb_id:
            self.logger.debug("No tmdb_id in metadata")
            return None

        # Movie and show ids are separate TMDB sequences, so the key needs both.
        if not getattr(metadata, 'media_type', None):
            self.logger.debug("No media_type in metadata")
            return None

        # Map size to TMDB size code
        size_code = self.POSTER_SIZES.get(size, 'w342')

        # Generate cache key
        cache_key = f"poster_{metadata.media_type}_{metadata.tmdb_id}_{size_code}"

        # Check cache first
        cached_path = self.cache.get(cache_key)
        if cached_path:
            self.logger.debug(f"Using cached poster: {cached_path}")
            return Path(cached_path)

        # Download image
        url = self._build_image_url(metadata.poster_path, size_code)
        return self._download_image(url, cache_key)

    def get_cached_images(self, media_type: str, tmdb_id: int) -> Dict[str, Optional[str]]:
        """
        Get all cached images for a TMDB ID.

        Args:
            media_type: Metadata.media_type of the id ("movie" or "tvshow")
            tmdb_id: TMDB ID

        Returns:
            Dictionary with 'poster' and 'backdrop' paths (or None)
        """
        result = {
            'poster': None,
            'backdrop': None
        }

        # Check for poster (try medium size)
        poster_key = f"poster_{media_type}_{tmdb_id}_w342"
        poster_path = self.cache.get(poster_key)
        if poster_path:
            result['poster'] = poster_path

        # Check for backdrop (try large size)
        backdrop_key = f"backdrop_{media_type}_{tmdb_id}_w1280"
        backdrop_path = self.cache.get(backdrop_key)
        if backdrop_path:
            result['backdrop'] = backdrop_path

        return result
