"""Local cache of remote images referenced by a TTS save.

Lookup order for a URL:
1. TTS's own mod cache (``<TTS>/Mods/Images``), if the game was opened before.
2. Our cache directory (one file per URL, keyed by a hash of the URL).
3. Download into our cache.

Versioned filenames make uploaded URLs immutable, so a cached file never goes stale.
"""

import hashlib
import re
from pathlib import Path

import requests

_DOWNLOAD_TIMEOUT = 20
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


def tts_cache_name(url: str) -> str:
    """TTS names cached mod files after the URL with every non-alphanumeric char stripped."""
    return re.sub(r"[^A-Za-z0-9]", "", url)


class ImageCache:
    def __init__(self, cache_dir: Path, tts_images_dir: Path | None = None) -> None:
        self._cache_dir = cache_dir
        self._tts_images_dir = tts_images_dir

    def cache_path(self, url: str) -> Path:
        return self._cache_dir / hashlib.sha256(url.encode()).hexdigest()[:32]

    def lookup(self, url: str) -> Path | None:
        """Return a local file for url without touching the network, if one exists."""
        if self._tts_images_dir and self._tts_images_dir.is_dir():
            stem = tts_cache_name(url)
            for ext in _IMAGE_EXTS:
                candidate = self._tts_images_dir / f"{stem}{ext}"
                if candidate.is_file():
                    return candidate
        own = self.cache_path(url)
        return own if own.is_file() else None

    def get(self, url: str) -> Path | None:
        """Return a local file for url, downloading it if needed. None if unreachable."""
        if not url:
            return None
        found = self.lookup(url)
        if found:
            return found
        try:
            r = requests.get(url, timeout=_DOWNLOAD_TIMEOUT)
            r.raise_for_status()
        except requests.RequestException:
            return None
        dest = self.cache_path(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(r.content)
        tmp.replace(dest)
        return dest
