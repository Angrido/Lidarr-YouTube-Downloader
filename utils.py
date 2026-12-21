"""Shared utility functions for Lidarr YouTube Downloader."""

import json
import logging
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import datetime

import requests
from flask import request

logger = logging.getLogger(__name__)


_MAX_FILENAME_BYTES = 200
IMAGE_MAX_REDIRECTS = 3
IMAGE_MAX_BYTES = 8 * 1024 * 1024
_IMAGE_TYPES = frozenset({
    "image/jpeg", "image/png", "image/webp", "image/gif", "image/avif",
})

_VIDEO_ID_IN_URL_RE = re.compile(
    r"(?:[?&]v=|youtu\.be/|/shorts/|/embed/)([0-9A-Za-z_-]{11})(?![0-9A-Za-z_-])"
)


def video_id_from_url(url):
    """The 11-character YouTube video id in ``url``, or ``""``.

    Understands watch (``?v=``), ``youtu.be``, shorts and embed URLs, so
    ``music.youtube.com`` and ``www.youtube.com`` links to the same video
    give the same id. Dependency-free on purpose: the schema migration
    uses it.
    """
    if not isinstance(url, str) or not url:
        return ""
    match = _VIDEO_ID_IN_URL_RE.search(url)
    return match.group(1) if match else ""


def sanitize_filename(name):
    """Remove special characters that are invalid in filenames."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "", name)
    name = name.replace("..", "").replace("~", "")
    name = name.strip(". ")
    encoded = name.encode("utf-8", "surrogatepass")
    if len(encoded) > _MAX_FILENAME_BYTES:
        name = encoded[:_MAX_FILENAME_BYTES].decode("utf-8", "ignore")
        name = name.strip(". ")
    if not name:
        name = "untitled"
    return name


def artist_folder_name(artist):
    """Folder Lidarr uses for the artist (basename of its path), else the name."""
    path = (artist.get("path") or "").rstrip("/\\")
    return sanitize_filename(
        re.split(r"[/\\]", path)[-1] or artist.get("artistName") or "Unknown"
    )


def format_bytes(size_bytes):
    """Format byte count as a human-readable string (B, KB, MB, GB, TB)."""
    if size_bytes <= 0:
        return ""
    for unit in ["B", "KB", "MB", "GB"]:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


def check_rate_limit(key, store, window=2, max_requests=5):
    """Check whether a request is allowed under a sliding-window rate limit.

    Args:
        key: Identifier for the rate-limited resource.
        store: Dict mapping keys to lists of timestamps.
        window: Time window in seconds.
        max_requests: Maximum requests allowed within the window.

    Returns:
        True if the request is allowed, False if rate-limited.
    """
    now = time.time()
    with _rate_limit_lock:
        if len(store) > _RATE_LIMIT_MAX_KEYS:
            for stale in [k for k, seen in store.items() if now - seen[-1] >= 60]:
                del store[stale]
        recent = [t for t in store.get(key, ()) if now - t < window]
        allowed = len(recent) < max_requests
        if allowed:
            recent.append(now)
        if recent:
            store[key] = recent
        return allowed


def get_umask():
    """Parse UMASK from environment variable. Defaults to 002 (775/664 permissions)."""
    umask_str = os.getenv("UMASK", "002").strip()
    try:
        if umask_str.startswith(("0o", "0O")):
            return int(umask_str, 0)
        return int(umask_str, 8)
    except ValueError:
        return 0o002


class BaseNotMountedError(PermissionError):
    def __init__(self, base_dir):
        self.base_dir = base_dir
        super().__init__(
            f"Base directory '{base_dir}' does not exist inside the container. "
            f"Mount it as a volume or correct the path in settings."
        )


def _try_relax_dir(path):
    try:
        mode = os.stat(path).st_mode & 0o777
        os.chmod(path, mode | 0o070)
    except OSError:
        pass


def relax_dir_permissions(path):
    """Best-effort: make an existing directory group-writable.

    Used before creating a subfolder inside a pre-existing artist
    directory that may have been created by another service (e.g. Lidarr
    or root) with restrictive permissions. Only succeeds when the current
    user owns the directory; otherwise it is a no-op.
    """
    _try_relax_dir(path)


def makedirs_within(base_dir, target_path):
    if not os.path.isdir(base_dir):
        try:
            os.makedirs(base_dir, exist_ok=True)
        except (PermissionError, OSError) as exc:
            raise BaseNotMountedError(base_dir) from exc
    try:
        rel = os.path.relpath(target_path, base_dir)
    except ValueError:
        os.makedirs(target_path, exist_ok=True)
        return
    current = base_dir
    for part in rel.split(os.sep):
        if part in ("", ".", ".."):
            continue
        current = os.path.join(current, part)
        try:
            os.mkdir(current)
        except FileExistsError:
            _try_relax_dir(current)
        except PermissionError:
            parent = os.path.dirname(current)
            if parent:
                _try_relax_dir(parent)
            try:
                os.mkdir(current)
            except FileExistsError:
                _try_relax_dir(current)
            except PermissionError as exc:
                owner = "?"
                try:
                    st = os.stat(parent)
                    owner = (
                        f"uid={st.st_uid} gid={st.st_gid} "
                        f"mode={oct(st.st_mode & 0o777)}"
                    )
                except OSError:
                    pass
                raise PermissionError(
                    f"Cannot create '{current}': parent '{parent}' is not writable "
                    f"by uid={os.geteuid()} gid={os.getegid()} (parent {owner}). "
                    f"Fix host ownership or set PUID/PGID to match."
                ) from exc


def makedirs_safe(target_path, known_bases):
    real_target = os.path.realpath(target_path)
    for base in known_bases:
        if not base:
            continue
        try:
            real_base = os.path.realpath(base)
        except OSError:
            continue
        if not (
            real_target.startswith(real_base + os.sep)
            or real_target == real_base
        ):
            continue
        if not os.path.isdir(real_base):
            # Base directory absent: try to create it (normal first-run
            # case). If that fails (e.g. unmounted Docker volume on a
            # read-only filesystem), surface a typed error so the
            # operator knows to mount the volume.
            try:
                os.makedirs(real_base, exist_ok=True)
            except OSError as exc:
                raise BaseNotMountedError(base) from exc
        makedirs_within(base, target_path)
        return
    os.makedirs(target_path, exist_ok=True)


def set_permissions(path):
    """Set permissions based on UMASK environment variable.

    Default UMASK=002 results in:
    - Directories: 775 (rwxrwxr-x)
    - Files: 664 (rw-rw-r--)
    """
    try:
        umask = get_umask()
        dir_mode = 0o777 & ~umask
        file_mode = 0o666 & ~umask

        if os.path.isdir(path):
            os.chmod(path, dir_mode)
            for root, dirs, files in os.walk(path):
                for d in dirs:
                    os.chmod(os.path.join(root, d), dir_mode)
                for f in files:
                    os.chmod(os.path.join(root, f), file_mode)
        else:
            os.chmod(path, file_mode)
    except Exception as e:
        logger.debug(f"Failed to set permissions on {path}: {e}")


# --- Shared by app.py and youtube_import.py ---

DOWNLOAD_DIR = os.getenv("DOWNLOAD_PATH", "")


rate_limit_store = {}
_rate_limit_lock = threading.Lock()
_RATE_LIMIT_MAX_KEYS = 500


class InvalidRequestBody(ValueError):
    pass


def _json_object():
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise InvalidRequestBody("Request body must be a JSON object")
    try:
        json.dumps(data, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        raise InvalidRequestBody("Request body has invalid characters") from None
    return data


def _str_field(data, key, nullable=False):
    value = data.get(key)
    if value is None and (nullable or key not in data):
        return ""
    if not isinstance(value, str):
        raise InvalidRequestBody(f"{key} must be a string")
    return value.strip()


class _YtdlpSilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def _synthetic_album_data(title, artist, track_count=0):
    """A minimal Lidarr-album-shaped dict for content with no real Lidarr
    album — YouTube playlist imports and their retries. Carries enough for
    tagging, path building and ``_resolve_track_info``; ``artist.id`` is 0
    so ``_refresh_lidarr_artist`` safely no-ops.
    """
    return {
        "title": title or "",
        "artist": {
            "artistName": artist or "",
            "id": 0,
            "foreignArtistId": "",
        },
        "releaseDate": "",
        "trackCount": track_count,
        "foreignAlbumId": "",
        "releases": [],
        "images": [],
    }


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


_HOST_FORBIDDEN_CHARS = re.compile(r"[@/\\?#\s]")


def _host_of(value):
    """Lower-case host name of a Host header / allow-list entry, or None.

    A real Host header is ``name[:port]``: anything carrying userinfo, a
    path, a query, a fragment, a backslash or whitespace is refused rather
    than interpreted (``user@host`` would otherwise read as ``host``).
    """
    value = value.strip()
    if _HOST_FORBIDDEN_CHARS.search(value):
        return None
    try:
        return urllib.parse.urlsplit("//" + value).hostname or None
    except ValueError:
        return None


def parse_allowed_hosts(raw):
    """Parse the comma-separated ``ALLOWED_HOSTS`` setting.

    Entries are host names or addresses (a ``:port`` suffix or a pasted
    ``http://`` prefix is ignored); ``*.example.com`` matches any sub-domain.
    Empty means "no restriction". An entry that is not a host is skipped
    with a warning so a typo does not silently disable the allow-list.
    """
    hosts = []
    for item in (raw or "").split(","):
        item = re.sub(r"^[a-z][a-z0-9+.-]*://", "", item.strip(), flags=re.I)
        item = item.rstrip("/")
        if not item:
            continue
        host = _host_of(item)
        if host:
            hosts.append(host)
        else:
            logger.warning("Ignoring invalid ALLOWED_HOSTS entry %r", item[:100])
    return tuple(hosts)


def host_is_allowed(host_header, allowed):
    """Whether a request's Host header names a host the operator allows.

    Without this check a DNS-rebinding page (its own name pointed at the
    app's address) is same-origin as far as the browser, the Origin check
    and Sec-Fetch-Site are concerned. An empty ``allowed`` allows every
    host. Loopback names are always allowed: a page cannot reach them on
    someone else's machine, and the container health check uses them.
    """
    if not allowed:
        return True
    hostname = _host_of(host_header or "")
    if hostname is None:
        return False
    if hostname in _LOOPBACK_HOSTS:
        return True
    for entry in allowed:
        if entry.startswith("*."):
            if hostname.endswith(entry[1:]):
                return True
        elif hostname == entry:
            return True
    return False


_AMBIGUOUS_URL_CHARS = re.compile(r"[\\\s\x00-\x1f\x7f]")


def url_hostname(url):
    if not isinstance(url, str) or _AMBIGUOUS_URL_CHARS.search(url):
        return ""
    try:
        parsed = urllib.parse.urlsplit(url)
        hostname = parsed.hostname or ""
    except ValueError:
        return ""
    if "@" in parsed.netloc:
        return ""
    return hostname.lower()


def _is_safe_stream_url(stream_url):
    if not isinstance(stream_url, str) or not stream_url:
        return False
    parsed = urllib.parse.urlparse(stream_url)
    if parsed.scheme not in ("http", "https"):
        return False
    hostname = url_hostname(stream_url)
    safe_domains = (
        ".googlevideo.com",
        ".youtube.com",
        ".ytimg.com",
        ".googleusercontent.com",
        ".gvt1.com",
        ".ggpht.com",
    )
    return any(
        hostname.endswith(domain) or hostname == domain.lstrip(".")
        for domain in safe_domains
    )


class ImageFetchError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def _read_capped(resp, limit):
    chunks = []
    size = 0
    for chunk in resp.iter_content(chunk_size=65536):
        size += len(chunk)
        if size > limit:
            resp.close()
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def fetch_image(url, is_allowed, timeout=10):
    """Bytes and MIME type of a raster image, every redirect checked with ``is_allowed``."""
    for _ in range(IMAGE_MAX_REDIRECTS + 1):
        if not is_allowed(url):
            raise ImageFetchError("Invalid thumbnail URL", 400)
        resp = requests.get(
            url,
            timeout=timeout,
            stream=True,
            allow_redirects=False,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Referer": "https://music.youtube.com/",
                "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
            },
        )
        if not resp.is_redirect:
            break
        url = urllib.parse.urljoin(url, resp.headers.get("Location", ""))
        resp.close()
    mime = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip().lower()
    if resp.status_code != 200 or mime not in _IMAGE_TYPES:
        resp.close()
        raise ImageFetchError(f"HTTP {resp.status_code} ({mime[:40]})")
    body = _read_capped(resp, IMAGE_MAX_BYTES)
    if body is None:
        raise ImageFetchError("Image too large")
    if not body:
        raise ImageFetchError("Empty image")
    return body, mime


def _validate_youtube_url(youtube_url):
    if not youtube_url.startswith("http"):
        if not re.match(r"^[a-zA-Z0-9_-]{11}$", youtube_url):
            return None
        return f"https://www.youtube.com/watch?v={youtube_url}"  # nosemgrep
    allowed_hosts = {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "www.youtu.be",
        "music.youtube.com",
    }
    if url_hostname(youtube_url) not in allowed_hosts:
        return None
    return youtube_url


def _writable_path_bases(config):
    """Configured write bases (existence is checked later by makedirs_safe)."""
    bases = []
    seen = set()
    for candidate in (DOWNLOAD_DIR, config.get("lidarr_path", "")):
        if not candidate:
            continue
        try:
            real = os.path.realpath(candidate)
        except OSError:
            continue
        if real in seen:
            continue
        seen.add(real)
        bases.append(candidate)
    return bases


def _resolve_write_base(config):
    """Primary write base for new downloads (same priority as processing.py)."""
    for candidate in (DOWNLOAD_DIR, config.get("lidarr_path", "")):
        if candidate:
            return candidate
    return ""


def _makedirs_bases_for(target_path, config):
    """Bases under which target_path lives; must match makedirs_safe allowlist."""
    real_target = os.path.realpath(target_path)
    matching = []
    for base in _writable_path_bases(config):
        try:
            real_base = os.path.realpath(base)
        except OSError:
            continue
        if real_target.startswith(real_base + os.sep) or real_target == real_base:
            matching.append(base)
    if matching:
        return matching
    write_base = _resolve_write_base(config)
    return [write_base] if write_base else []


def _validate_target_path(target_path, config):
    real_target = os.path.realpath(target_path)
    return any(
        real_target.startswith(os.path.realpath(base) + os.sep)
        or real_target == os.path.realpath(base)
        for base in _writable_path_bases(config)
    )


def _cleanup_temp_files(temp_file):
    for ext in [".mp3", ".opus", ".flac", ".aac", ".ogg", ".webm", ".m4a", ".part"]:
        tmp = temp_file + ext
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError as rm_err:
                logger.debug("Failed to remove temp file %s: %s", tmp, rm_err)


def thread_stacks():
    names = {t.ident: t.name for t in threading.enumerate()}
    return "\n".join(
        f"Thread {names.get(ident, ident)}:\n"
        + "".join(traceback.format_stack(frame))
        for ident, frame in sys._current_frames().items()
    )


def _clock_minutes(clock):
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", (clock or "").strip())
    return int(match[1]) * 60 + int(match[2]) if match else None


def outside_download_window(cfg, now=None):
    start = _clock_minutes(cfg.get("download_window_start"))
    end = _clock_minutes(cfg.get("download_window_end"))
    if start is None or end is None or start == end:
        return False
    now = now or datetime.now()
    minute = now.hour * 60 + now.minute
    if start < end:
        return not start <= minute < end
    return end <= minute < start
