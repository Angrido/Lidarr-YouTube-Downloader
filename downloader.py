"""YouTube search, scoring, and download via yt-dlp.

Provides download_track_youtube() which searches YouTube for a track,
scores candidates by title similarity, duration, channel, and view count,
then downloads the best match as MP3.

Public API:
    search_youtube_candidates() -- search and score; returns ranked list
    download_youtube_candidate() -- download a single candidate dict
    download_track_youtube()    -- thin wrapper combining both
"""

import glob
import logging
import math
import os
import platform
import re
import subprocess
import tempfile
import threading
import unicodedata
from difflib import SequenceMatcher

import yt_dlp

import vpn
from config import DEFAULT_FORBIDDEN_WORDS, load_config

logger = logging.getLogger(__name__)


def get_ytdlp_version():
    """Return the installed yt-dlp version string."""
    try:
        import importlib.metadata
        return importlib.metadata.version("yt-dlp")
    except importlib.metadata.PackageNotFoundError:
        pass
    except Exception as e:
        logger.debug("importlib.metadata version lookup failed: %s", e)
    try:
        return yt_dlp.version.__version__
    except AttributeError:
        logger.warning("Could not determine yt-dlp version")
        return "unknown"


_NOISE_PATTERN = re.compile(
    r"\s*[\(\[\|]\s*(?:"
    r"clip\s*officiel?|paroles?|lyrics?\s*(?:vid[eé]o)?|official\s*(?:music\s*)?(?:video|audio|clip)?"
    r"|audio\s*officiel?|vid[eé]o\s*officielle?|hd|4k|vevo|remastered|visualizer"
    r"|feat\.?|ft\.?\s*\w[\w\s]*"
    r")\s*[\)\]\|]",
    re.IGNORECASE,
)
_FEAT_PATTERN = re.compile(r"\s+(?:feat\.?|ft\.?)\s+[\w\s&,]+", re.IGNORECASE)


_DASH_PATTERN = re.compile(r"[–—‐‑‒―]")


def _normalize_dashes(text):
    return _DASH_PATTERN.sub("-", text)


_QUOTE_MAP = str.maketrans({
    "\u2019": "'", "\u2018": "'", "\u02bc": "'",
    "\u201c": '"', "\u201d": '"',
})


def _fold(text):
    text = unicodedata.normalize("NFKD", (text or "").translate(_QUOTE_MAP))
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def _normalize_yt_title(title):
    t = _normalize_dashes(title)
    t = _NOISE_PATTERN.sub("", t)
    t = _FEAT_PATTERN.sub("", t)
    return _fold(re.sub(r"\s+", " ", t).strip())


_COVERAGE_STRIP_RE = re.compile(r"[\[\](){}<>\"'`]")
_GENERIC_TITLES = frozenset({
    "intro", "outro", "interlude", "skit", "untitled", "prelude",
    "prologue", "epilogue", "reprise", "instrumental", "bonus track",
    "hidden track", "track", "introduction", "introduzione", "intermezzo",
})
_GENERIC_NUMBER_RE = re.compile(r"\b(?:\d+|[ivx]+)\b")


def _coverage_text(text):
    folded = _fold(_normalize_dashes(text or ""))
    return " ".join(_COVERAGE_STRIP_RE.sub(" ", folded).split())


def _is_generic_title(title):
    core = re.sub(r"[^\w\s]", " ", _fold(title or ""))
    core = _GENERIC_NUMBER_RE.sub(" ", core)
    core = " ".join(core.split())
    return core in _GENERIC_TITLES


def _title_similarity(yt_title, track_title, artist_name):
    yt_lower = _fold(_normalize_dashes(yt_title))
    track_lower = _fold(_normalize_dashes(track_title))
    artist_lower = _fold(artist_name)

    has_track = track_lower in yt_lower
    has_artist = artist_lower in yt_lower

    if has_track and has_artist:
        return 1.0

    yt_norm = _normalize_yt_title(yt_title)
    track_norm = _normalize_yt_title(track_title)
    artist_norm = _normalize_yt_title(artist_name)

    if track_norm in yt_norm and artist_norm in yt_norm:
        return 1.0

    score = SequenceMatcher(None, yt_norm, f"{artist_norm} {track_norm}").ratio()
    if has_track:
        score += 0.3
    if has_artist:
        score += 0.2
    elif artist_norm in yt_norm:
        score += 0.15
    return min(score, 1.0)


def _is_official_channel(channel_name, artist_name):
    """Check if a YouTube channel looks official for the artist.

    Returns True if the channel name contains the artist name or
    common official suffixes like VEVO, Topic, or Official.
    """
    if not channel_name:
        return False
    ch = _fold(channel_name)
    ar = _fold(artist_name)
    if ar and ar in ch:
        return True
    for suffix in [" - topic", "vevo", " official"]:
        if suffix in ch:
            return True
    return False


_MUSIC_VIDEO_HINT = re.compile(
    r"\b(?:music\s*video|official\s*video|video\s*oficial"
    r"|clip\s*officiel|m/?v)\b",
    re.IGNORECASE,
)


def _looks_like_music_video(title):
    """Heuristic: title advertises a music video rather than the audio."""
    return bool(title) and bool(_MUSIC_VIDEO_HINT.search(title))


def _is_topic_channel(channel_name, artist_name):
    """True for YouTube's auto-generated "<Artist> - Topic" channels.

    Topic channels host the same masters Lidarr already pulls metadata
    for, so they're the highest-quality, most canonical source.
    """
    if not channel_name:
        return False
    ch = _fold(channel_name).strip()
    ar = _fold(artist_name).strip()
    if not ar:
        return False
    return ch.endswith("- topic") and ar in ch


def get_effective_forbidden_words(config):
    """Build the normalized forbidden-word list (built-in + custom).

    Both the built-in selection (``forbidden_words``) and the user's
    additions (``forbidden_words_custom``) are stripped, lower-cased and
    de-duplicated, so matching is case-insensitive and a word configured in
    either list — even via the API/env with stray casing or whitespace — is
    honored. Falls back to ``DEFAULT_FORBIDDEN_WORDS`` only when the
    built-in key is missing or not a list.
    """
    builtin = config.get("forbidden_words")
    if not isinstance(builtin, (list, tuple)):
        builtin = DEFAULT_FORBIDDEN_WORDS
    custom = config.get("forbidden_words_custom")
    if not isinstance(custom, (list, tuple)):
        custom = []
    merged = []
    seen = set()
    for raw in list(builtin) + list(custom):
        word = raw.strip().lower() if isinstance(raw, str) else ""
        if word and word not in seen:
            seen.add(word)
            merged.append(word)
    return merged


def _check_forbidden(yt_title_lower, track_title_lower, forbidden_list):
    """Check if a YouTube title contains a forbidden word.

    Multi-word forbidden terms use substring matching. Single words
    use word-boundary regex. Terms present in the original track
    title are allowed (so a track called "Foo (Live)" still matches
    "Foo (Live)" on YouTube).

    Returns:
        The matched forbidden word, or None if clean.
    """
    for word in forbidden_list:
        if " " in word:
            if word in yt_title_lower and word not in track_title_lower:
                return word
        else:
            pattern = r'\b' + re.escape(word) + r'\b'
            if (
                re.search(pattern, yt_title_lower)
                and not re.search(pattern, track_title_lower)
            ):
                return word
    return None


class _SilentYDLLogger:
    # yt-dlp routes format errors through report_error, which writes to
    # stderr even with quiet=True. We catch them as exceptions and
    # walk the fallback chain, so they don't deserve ERROR-level noise.
    _SUPPRESS_SUBSTRINGS = (
        "requested format is not available",
        "no video formats found",
        # android client commonly returns this even with valid cookies;
        # music/web clients recover on the next attempt.
        "please sign in",
        "postprocessing:",
        "confirm your age",
        "inappropriate for some users",
        "video unavailable",
        "private video",
        "has been removed",
        "not available in your country",
        "members-only",
        "join this channel",
    )

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        logger.debug("yt-dlp warning: %s", msg)

    def error(self, msg):
        text = str(msg or "").lower()
        if any(s in text for s in self._SUPPRESS_SUBSTRINGS):
            logger.debug("yt-dlp (suppressed): %s", msg)
            return
        logger.warning("yt-dlp: %s", msg)


_SILENT_YDL_LOGGER = _SilentYDLLogger()


_NETSCAPE_HEADER = "# Netscape HTTP Cookie File\n"
_NETSCAPE_MAGIC_RE = re.compile(r"#( Netscape)? HTTP Cookie File")
_HTTPONLY_PREFIX = "#HttpOnly_"
_COOKIE_EXPIRY_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_COOKIES_SNAPSHOT_KEEP = 64
_cookies_lock = threading.Lock()
_cookies_warned = set()


def inspect_cookies_text(text):
    text = text or ""
    if text.startswith("﻿"):
        text = text[1:]
    stripped = text.lstrip()
    if not stripped:
        return {
            "valid": False, "entries": 0, "header": False,
            "reason": "the file is empty",
        }
    if stripped[0] in "[{":
        return {
            "valid": False, "entries": 0, "header": False,
            "reason": (
                "this is a JSON export; yt-dlp needs a Netscape-format"
                " cookies.txt"
            ),
        }
    first_line = text.split("\n", 1)[0]
    header = bool(_NETSCAPE_MAGIC_RE.search(first_line))
    entries = 0
    for line in text.splitlines():
        if line.startswith(_HTTPONLY_PREFIX):
            line = line[len(_HTTPONLY_PREFIX):]
        if not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            continue
        if fields[4] and not _COOKIE_EXPIRY_RE.fullmatch(fields[4]):
            continue
        entries += 1
    if not entries:
        return {
            "valid": False, "entries": 0, "header": header,
            "reason": (
                "no Netscape cookie entries found (each line needs 7"
                " tab-separated fields)"
            ),
        }
    return {"valid": True, "entries": entries, "header": header, "reason": ""}


def _read_cookies_text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if text.startswith("﻿"):
        text = text[1:]
    return text


def inspect_cookies_file(path):
    try:
        text = _read_cookies_text(path)
    except OSError as e:
        return {
            "valid": False, "entries": 0, "header": False,
            "reason": f"cannot read the file ({e.strerror or e})",
        }
    return inspect_cookies_text(text)


def _warn_cookies_once(path, reason):
    key = (path, reason)
    if key in _cookies_warned:
        return
    _cookies_warned.add(key)
    logger.warning("Ignoring YouTube cookies file %s: %s", path, reason)


def _cookies_snapshot_dir():
    path = os.path.join(tempfile.gettempdir(), "lidarr-yt-cookies")
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _prune_cookie_snapshots(directory):
    try:
        names = [
            os.path.join(directory, n) for n in os.listdir(directory)
            if n.startswith("cookies-") and n.endswith(".txt")
        ]
    except OSError:
        return
    if len(names) <= _COOKIES_SNAPSHOT_KEEP:
        return
    names.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0)
    for stale in names[:len(names) - _COOKIES_SNAPSHOT_KEEP]:
        try:
            os.remove(stale)
        except OSError:
            pass


def cookiefile_for_ytdlp(path=None):
    if path is None:
        path = (load_config().get("yt_cookies_file") or "").strip()
    if not path:
        return None
    if not os.path.exists(path):
        _warn_cookies_once(path, "file not found")
        return None
    with _cookies_lock:
        try:
            text = _read_cookies_text(path)
        except OSError as e:
            _warn_cookies_once(path, f"cannot read the file ({e.strerror or e})")
            return None
        info = inspect_cookies_text(text)
        if not info["valid"]:
            _warn_cookies_once(path, info["reason"])
            return None
        if not info["header"]:
            text = _NETSCAPE_HEADER + text
        try:
            directory = _cookies_snapshot_dir()
            snapshot = os.path.join(
                directory,
                f"cookies-{os.getpid()}-{threading.get_ident()}.txt",
            )
            tmp = f"{snapshot}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(tmp, 0o600)
            os.replace(tmp, snapshot)
            _prune_cookie_snapshots(directory)
        except OSError as e:
            _warn_cookies_once(
                path, f"cannot prepare a private copy ({e.strerror or e})",
            )
            return None
    return snapshot


_AGE_GATE_MARKERS = (
    "confirm your age",
    "age-restricted",
    "age restricted",
    "inappropriate for some users",
)
_VIDEO_GONE_MARKERS = (
    "private video",
    "video has been removed",
    "has been removed by the uploader",
    "account associated with this video has been terminated",
    "not available in your country",
    "members-only",
    "join this channel to get access",
)


def _classify_unavailable(msg_low):
    if any(m in msg_low for m in _AGE_GATE_MARKERS):
        return "age"
    if any(m in msg_low for m in _VIDEO_GONE_MARKERS):
        return "gone"
    if "video unavailable" in msg_low and "try again later" not in msg_low:
        return "unavailable"
    return None


def _build_common_opts(player_client=None):
    cfg = load_config()
    # Pacing (Settings > YouTube access): yt-dlp sleeps a random time between
    # min and max before each download; negative values would crash time.sleep.
    sleep_min = max(0, int(cfg.get("yt_sleep_interval", 1)))
    sleep_max = max(sleep_min, int(cfg.get("yt_max_sleep_interval", 5)))
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SILENT_YDL_LOGGER,
        "retries": int(cfg.get("yt_retries", 10)),
        "fragment_retries": int(cfg.get("yt_fragment_retries", 10)),
        "sleep_interval_requests": max(0, int(cfg.get("yt_sleep_requests", 1))),
        "sleep_interval": sleep_min,
        "max_sleep_interval": sleep_max,
        "noplaylist": True,
        # Without this yt-dlp may pick a 128k stream over a 256k one.
        "format_sort": ["abr", "asr"],
    }
    rate_limit_kbs = max(0, int(cfg.get("yt_rate_limit_kbs", 0) or 0))
    if rate_limit_kbs:
        opts["ratelimit"] = rate_limit_kbs * 1024
    cookiefile = cookiefile_for_ytdlp(
        (cfg.get("yt_cookies_file") or "").strip(),
    )
    if cookiefile:
        opts["cookiefile"] = cookiefile
    if cfg.get("yt_force_ipv4", True):
        opts["source_address"] = "0.0.0.0"
    extractor_args = {}
    yt_args = {}
    if player_client:
        yt_args["player_client"] = [player_client]
    # Manual PO token(s) for users hitting "Sign in to confirm you're not a
    # bot" / format-unavailable.
    po_token = (cfg.get("yt_po_token") or "").strip()
    if po_token:
        yt_args["po_token"] = [
            t.strip() for t in po_token.split(",") if t.strip()
        ]
    if yt_args:
        extractor_args["youtube"] = yt_args
    # Automatic PO tokens via a bgutil provider server (run as a sidecar).
    pot_url = (cfg.get("yt_pot_provider_url") or "").strip()
    if pot_url:
        extractor_args["youtubepot-bgutilhttp"] = {"base_url": [pot_url]}
    if extractor_args:
        opts["extractor_args"] = extractor_args
    # Optional VPN (gluetun): every YouTube request goes through its proxy.
    opts.update(vpn.ytdlp_opts(cfg))
    return opts


MAX_CANDIDATES = 10


def _literal_outtmpl(path):
    return path.replace("%", "%%").replace("$", "%(_|$)s")


_ffmpeg_pp_state = None
# Set when a real download's conversion failed. That is proof, unlike the
# probe's approximation, so Re-check must not be able to clear it.
_ffmpeg_pp_observed_broken = False
_ffmpeg_pp_lock = threading.Lock()
_normalize_skip_warned = False


def _run_ffmpeg(args, timeout=30):
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-y", *args],
        capture_output=True, text=True, timeout=timeout,
    )


def _probe_ffmpeg_can_write_audio(probe_dir=None):
    """Return True if ffmpeg can write the audio files a download produces.

    Runs both shapes yt-dlp uses, on the filesystem the downloads land on:
    encoding to m4a, then stream-copying that m4a into another one. A host
    can fail only the second, which is the one a native YouTube stream takes,
    so testing the encode alone reports healthy where downloads still fail.
    """
    probe_dir = probe_dir if (probe_dir and os.path.isdir(probe_dir)) else None
    paths = []
    try:
        for _ in range(2):
            fd, path = tempfile.mkstemp(suffix=".m4a", dir=probe_dir)
            os.close(fd)
            os.remove(path)
            paths.append(path)
    except OSError as e:
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass
        logger.info("Could not set up the ffmpeg probe (%s).", e)
        return True
    encoded, remuxed = paths

    def wrote(path, proc):
        return (
            proc.returncode == 0
            and os.path.exists(path)
            and os.path.getsize(path) > 0
        )

    try:
        # yt-dlp appends +faststart to every output it writes
        # (FFmpegPostProcessor.real_run_ffmpeg); without it the probe tests a
        # different code path and passes on hosts where downloads fail.
        proc = _run_ffmpeg([
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "0.1", "-c:a", "aac", "-movflags", "+faststart", encoded,
        ])
        ok = wrote(encoded, proc)
        if ok:
            proc = _run_ffmpeg([
                "-i", encoded, "-vn", "-acodec", "copy",
                "-movflags", "+faststart", remuxed,
            ])
            ok = wrote(remuxed, proc)
        if not ok:
            logger.info(
                "ffmpeg cannot write audio output on this host; downloads"
                " will keep the native stream (no conversion). This is an"
                " environment issue (often an emulated CPU architecture)."
            )
        return ok
    except Exception as e:
        logger.info(
            "ffmpeg output probe failed (%s); keeping native streams"
            " without conversion.", e,
        )
        return False
    finally:
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass


def _ffmpeg_postprocess_works(probe_dir=None):
    """Cached, thread-safe check of whether ffmpeg can write audio here."""
    global _ffmpeg_pp_state
    with _ffmpeg_pp_lock:
        if _ffmpeg_pp_state is None:
            _ffmpeg_pp_state = _probe_ffmpeg_can_write_audio(probe_dir)
        return _ffmpeg_pp_state


NATIVE_AUDIO_FORMATS = ("m4a",)


def ffmpeg_status(probe_dir=None, refresh=False):
    """Describe whether this host can convert audio, and what to do if not.

    The probe tells us *that* conversion is impossible; this turns it into
    something the user can act on, because the log alone leaves them with an
    errno and no next step. ``refresh`` re-runs the probe so the UI can
    re-check after the user changes something.
    """
    global _ffmpeg_pp_state
    if refresh:
        with _ffmpeg_pp_lock:
            if not _ffmpeg_pp_observed_broken:
                _ffmpeg_pp_state = None
    audio_format = (load_config().get("audio_format", "mp3") or "").lower()
    ok = _ffmpeg_postprocess_works(probe_dir)
    native_ok = audio_format in NATIVE_AUDIO_FORMATS
    status = {
        "ok": bool(ok),
        "machine": platform.machine(),
        "audio_format": audio_format,
        "downloads_work": bool(ok or native_ok),
        "observed": _ffmpeg_pp_observed_broken,
        "native_formats": list(NATIVE_AUDIO_FORMATS),
    }
    if ok:
        status["summary"] = "Audio conversion works on this host."
        status["detail"] = (
            "ffmpeg encoded and wrote a test file successfully, so every"
            " audio format is available — including mp3 — and"
            " loudness normalisation can be applied."
        )
        return status
    status["summary"] = (
        "ffmpeg cannot write audio output on this host."
    )
    status["detail"] = (
        "A download has already failed to convert on this host, so this is"
        " measured, not predicted. Re-checking cannot clear it; restart the"
        " container once you have changed the image. "
        if _ffmpeg_pp_observed_broken else ""
    ) + (
        "ffmpeg fails with ENOSYS (“Function not implemented”) when it"
        " writes a converted file. That error comes from the system, not from"
        " ffmpeg itself, and almost always means the container is running"
        " under CPU emulation — typically an arm64 image on an amd64 host"
        " or vice versa — where some system calls are unavailable."
    )
    if native_ok:
        status["impact"] = (
            f"Downloads still work: the native {audio_format} stream is kept"
            " as-is, with no conversion and no quality loss."
        )
    else:
        status["impact"] = (
            f"Downloads cannot work with {audio_format or 'this format'},"
            " because it has to be produced by converting the stream."
        )
    fixes = []
    if not native_ok:
        fixes.append(
            "Set Audio Format to m4a below — YouTube serves AAC in an m4a"
            " container directly, so nothing has to be converted. This fixes"
            " downloads immediately, without touching your setup. (Opus is"
            " served inside WebM and still needs ffmpeg.)"
        )
    fixes.append(
        "Run an image built for this machine's architecture"
        f" ({platform.machine()}). Pull or build it without emulation, e.g."
        " `docker compose build --no-cache` on this host. That restores"
        " ffmpeg fully, including mp3 and loudness normalisation."
    )
    status["fixes"] = fixes
    return status


def _mark_ffmpeg_postprocess_broken():
    """Record that a real conversion failed, which settles the question."""
    global _ffmpeg_pp_state, _ffmpeg_pp_observed_broken
    with _ffmpeg_pp_lock:
        _ffmpeg_pp_state = False
        _ffmpeg_pp_observed_broken = True


_LOUDNORM_FILTER = "loudnorm=I=-14:TP=-1.5:LRA=11"
_LOUDNORM_ENCODERS = {"mp3": "libmp3lame", "m4a": "aac", "opus": "libopus"}


def _encoder_quality_args(encoder, audio_quality):
    try:
        quality = float(audio_quality)
    except (TypeError, ValueError):
        return []
    if quality > 10:
        if encoder == "libopus":
            quality = min(quality, 256)
        return ["-b:a", f"{int(quality)}k"]
    limits = {"libmp3lame": (10, 0), "aac": (0.1, 4)}.get(encoder)
    if not limits:
        return []
    return ["-q:a", str(limits[1] + (limits[0] - limits[1]) * quality / 10)]


def _normalize_loudness(path, audio_format, audio_quality):
    encoder = _LOUDNORM_ENCODERS.get(audio_format)
    if not encoder or not os.path.exists(path):
        return False
    root, ext = os.path.splitext(path)
    temp_path = f"{root}.loudnorm{ext}"
    args = [
        "-i", path, "-vn", "-af", _LOUDNORM_FILTER, "-ar", "48000",
        "-c:a", encoder, *_encoder_quality_args(encoder, audio_quality),
    ]
    if audio_format == "m4a":
        args += ["-movflags", "+faststart"]
    args.append(temp_path)
    try:
        proc = _run_ffmpeg(args, timeout=600)
        if (
            proc.returncode == 0
            and os.path.exists(temp_path)
            and os.path.getsize(temp_path) > 0
        ):
            os.replace(temp_path, path)
            return True
        reason = ((proc.stderr or "").strip().splitlines() or [""])[-1]
    except Exception as e:
        reason = str(e)
    try:
        os.remove(temp_path)
    except OSError:
        pass
    logger.warning(
        "   Loudness normalisation failed for %s (%s); keeping the"
        " un-normalised file.",
        os.path.basename(path), reason[:160] or "unknown error",
    )
    return False


_plugins_preloaded = False
_plugins_preload_lock = threading.Lock()


def preload_ytdlp_plugins_quietly():
    """Load yt-dlp's plugins once with stderr muted.

    The bgutil PO-token provider registers under both of yt-dlp's plugin
    mechanisms, so the first plugin load prints a harmless (but alarming)
    "PoTokenProvider ... already registered" import error with a traceback.
    Trigger that one-time load here with stderr captured, so it never
    surfaces mid-download. The provider still ends up registered (the first
    registration wins), so PO-token support is unaffected. Idempotent and
    thread-safe.
    """
    global _plugins_preloaded
    import contextlib
    import io
    with _plugins_preload_lock:
        if _plugins_preloaded:
            return
        _plugins_preloaded = True
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                plugins = getattr(yt_dlp, "plugins", None)
                if plugins and hasattr(plugins, "load_all_plugins"):
                    plugins.load_all_plugins()
                else:  # older yt-dlp: YoutubeDL construction triggers load
                    with yt_dlp.YoutubeDL(
                        {"quiet": True, "no_warnings": True,
                         "logger": _SILENT_YDL_LOGGER}
                    ):
                        pass
        except Exception:
            pass

# YouTube Music auto-generates an album-browse playlist for every release
# uploaded by a label; its id always starts with this prefix. Discovering
# this playlist is the most reliable way to identify the canonical track
# list before doing any per-song search.
_YTM_ALBUM_PLAYLIST_PREFIX = "OLAK5uy_"
_YTM_ALBUM_LIST_PATTERN = re.compile(r"list=(OLAK5uy_[A-Za-z0-9_-]+)")

# YouTube Music search-filter params (base64 protobuf, stable values
# also used by ytmusicapi). Forcing the "Albums" filter makes YT Music
# return album shelves only, which yt-dlp's search extractor surfaces as
# entries whose id/url contains the album playlist id (OLAK5uy_...).
_YTM_PARAMS_ALBUMS = "EgWKAQIYAWoMEA4QChADEAQQCRAF"


def _ytdl_for_album_browse(player_client, flat_mode=True):
    """YDL options for browsing YT Music albums / search shelves."""
    opts = _build_common_opts(player_client=player_client)
    opts.update({
        "extract_flat": flat_mode,
        "skip_download": True,
        # _build_common_opts sets noplaylist=True for per-video extraction;
        # album browse needs the playlist contents.
        "noplaylist": False,
    })
    return opts


def _ytm_search_url(query, params=None):
    import urllib.parse as _urlparse
    url = (
        "https://music.youtube.com/search?q="
        + _urlparse.quote(query)
    )
    if params:
        url += "&sp=" + _urlparse.quote(params)
    return url


def _scan_for_olak_id(obj, depth=0):
    """Recursively scan a yt-dlp result for an OLAK5uy_ album playlist id.

    YT Music search results can wrap album playlists in nested shelves /
    structured fields; a flat ``entries`` iteration misses them. This
    walks the whole structure (capped depth) and inspects id, playlist_id,
    url, webpage_url, original_url, and any string value that contains a
    ``list=OLAK5uy_...`` substring.
    """
    if depth > 6 or obj is None:
        return None
    if isinstance(obj, dict):
        for key in ("id", "playlist_id", "browse_id"):
            val = obj.get(key) or ""
            if isinstance(val, str) and val.startswith(
                _YTM_ALBUM_PLAYLIST_PREFIX
            ):
                return val
        for key in ("url", "webpage_url", "original_url"):
            val = obj.get(key) or ""
            if isinstance(val, str):
                m = _YTM_ALBUM_LIST_PATTERN.search(val)
                if m:
                    return m.group(1)
        for v in obj.values():
            if isinstance(v, (dict, list)):
                found = _scan_for_olak_id(v, depth + 1)
                if found:
                    return found
            elif isinstance(v, str):
                m = _YTM_ALBUM_LIST_PATTERN.search(v)
                if m:
                    return m.group(1)
    elif isinstance(obj, list):
        for item in obj:
            found = _scan_for_olak_id(item, depth + 1)
            if found:
                return found
    return None


def _discover_ytm_album_playlist_id(search_url, player_client, flat_mode=True):
    """Scan a YouTube Music search URL for an OLAK5uy_ album playlist."""
    try:
        with yt_dlp.YoutubeDL(
            _ytdl_for_album_browse(player_client, flat_mode=flat_mode)
        ) as ydl:
            res = ydl.extract_info(search_url, download=False) or {}
    except Exception as exc:
        logger.debug(
            "YT Music album discovery failed for %s (flat=%s): %s",
            search_url, flat_mode, exc,
        )
        return None
    return _scan_for_olak_id(res)


def _extract_ytm_album_entries(playlist_url, player_client):
    """Extract the track list from a YT Music album playlist URL."""
    try:
        with yt_dlp.YoutubeDL(_ytdl_for_album_browse(player_client)) as ydl:
            res = ydl.extract_info(playlist_url, download=False) or {}
    except Exception as exc:
        logger.debug("YT Music playlist extraction failed for %s: %s", playlist_url, exc)
        return []
    raw_entries = res.get("entries") or []
    out = []
    for raw in raw_entries:
        if not isinstance(raw, dict):
            continue
        vid = raw.get("id") or ""
        if not vid:
            continue
        out.append({
            "url": f"https://music.youtube.com/watch?v={vid}",
            "title": (raw.get("title") or "").strip(),
            "duration": int(raw.get("duration") or 0),
            "channel": (
                raw.get("uploader")
                or raw.get("channel")
                or raw.get("artist")
                or ""
            ),
        })
    return out


def _ytmusicapi_client(language=None, location=None, via_vpn=False):
    """Lazy-import ytmusicapi; return YTMusic instance or None.

    ``via_vpn`` sends its requests through the VPN proxy (the album lookups a
    download makes); Explore keeps browsing directly.
    """
    try:
        from ytmusicapi import YTMusic
    except Exception as exc:
        logger.debug("ytmusicapi not available: %s", exc)
        return None
    kwargs = {}
    if language:
        kwargs["language"] = language
    if location:
        kwargs["location"] = location
    proxies = vpn.requests_proxies() if via_vpn else None
    if proxies:
        kwargs["proxies"] = proxies
    try:
        return YTMusic(**kwargs)
    except Exception as exc:
        logger.debug("ytmusicapi client init failed: %s", exc)
        return None


def _parse_ytmusicapi_duration(dur_str):
    """Parse 'M:SS' / 'H:MM:SS' duration strings from ytmusicapi."""
    if not dur_str:
        return 0
    parts = dur_str.strip().split(":")
    try:
        parts = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 0


_EDITION_WORDS = frozenset({
    "deluxe", "edition", "remaster", "remastered", "expanded", "anniversary",
    "special", "super", "bonus", "track", "tracks", "version", "collector",
    "collectors", "complete", "reissue",
})
_ORDINAL_RE = re.compile(r"^\d+(?:st|nd|rd|th)?$")


def _differs_only_by_edition(a, b):
    """True when one title is the other plus edition words only.

    "Nevermind" vs "Nevermind (30th Anniversary Deluxe Edition)" is the
    same album; "Nevermind (Live)" or "Alive 2007" for "Live" is not.
    Whole words, so "live" never matches inside "alive".
    """
    wa, wb = re.findall(r"\w+", a), re.findall(r"\w+", b)
    short, long_ = sorted((wa, wb), key=len)
    if not short or not set(short) <= set(long_):
        return False
    extra = [w for w in long_ if w not in short]
    return bool(extra) and any(w in _EDITION_WORDS for w in extra) and all(
        w in _EDITION_WORDS or _ORDINAL_RE.match(w) for w in extra
    )


def _ytmusicapi_pick_album(results, artist, album):
    """Pick the album result that best matches (artist, album).

    ytmusicapi may return multiple albums with similar titles; we require
    the artist field to match and use title similarity to break ties.
    """
    if not results:
        return None
    artist_lower = artist.lower()
    album_norm = _normalize_yt_title(album)
    best = None
    best_score = 0.0
    for r in results:
        if not isinstance(r, dict):
            continue
        if r.get("resultType") not in (None, "album"):
            continue
        r_artist_field = r.get("artist") or ""
        r_artists_list = r.get("artists") or []
        r_artist_names = " ".join(
            (a.get("name", "") if isinstance(a, dict) else str(a))
            for a in r_artists_list
        )
        r_artist_blob = (r_artist_field + " " + r_artist_names).lower()
        if artist_lower not in r_artist_blob:
            continue
        r_title = r.get("title", "") or ""
        r_norm = _normalize_yt_title(r_title)
        sim = SequenceMatcher(None, album_norm, r_norm).ratio()
        if album_norm and _differs_only_by_edition(album_norm, r_norm):
            sim = max(sim, 0.95)
        if r_norm == album_norm:
            sim = 1.0
        if sim > best_score:
            best_score = sim
            best = r
    # Its tracks are trusted as the official album (an AcoustID mismatch is
    # accepted), so a loose look-alike must fail here and fall back to the
    # per-track search: "Nevermind (Live)" scores 0.78 for "Nevermind".
    if best and best_score >= 0.85:
        return best
    return None


def _find_album_via_ytmusicapi(artist, album, skip_check=None):
    """Use ytmusicapi (InnerTube) to resolve OLAK5uy_ + track list.

    yt-dlp can't reliably resolve YT Music album browse URLs (upstream
    issue yt-dlp/yt-dlp#16241), but ytmusicapi returns the playlistId
    and full track list directly from the InnerTube API.
    """
    yt = _ytmusicapi_client(via_vpn=True)
    if yt is None:
        return None
    queries = [f"{artist} {album}", album]
    chosen = None
    for q in queries:
        if skip_check and skip_check():
            return None
        try:
            logger.info(
                "   Album lookup [ytmusicapi albums-filter]: \"%s\"", q,
            )
            results = yt.search(q, filter="albums", limit=20)
        except Exception as exc:
            logger.debug("ytmusicapi search failed (%s): %s", q, exc)
            continue
        chosen = _ytmusicapi_pick_album(results, artist, album)
        if chosen:
            break
    if not chosen:
        return None
    browse_id = chosen.get("browseId") or ""
    playlist_id = chosen.get("playlistId") or ""
    if not browse_id and not playlist_id:
        return None
    if skip_check and skip_check():
        return None
    album_details = {}
    try:
        if browse_id:
            album_details = yt.get_album(browse_id) or {}
    except Exception as exc:
        logger.debug("ytmusicapi get_album(%s) failed: %s", browse_id, exc)
    if not playlist_id:
        playlist_id = album_details.get("audioPlaylistId", "") or ""
    if not playlist_id:
        return None
    result = _ytm_album_result(playlist_id, album_details, artist)
    if result:
        logger.info(
            "   Resolved official YT Music album via ytmusicapi: %s (%d tracks)",
            result["playlist_url"], len(result["entries"]),
        )
    return result


def _ytm_album_entries(album_details, artist):
    entries = []
    for t in album_details.get("tracks", []) or []:
        if not isinstance(t, dict):
            continue
        vid = t.get("videoId") or ""
        if not vid:
            continue
        t_artists = t.get("artists") or []
        channel_name = " / ".join(
            (a.get("name", "") if isinstance(a, dict) else str(a))
            for a in t_artists
        ) or artist
        duration = t.get("duration_seconds")
        if not isinstance(duration, int) or duration <= 0:
            duration = _parse_ytmusicapi_duration(t.get("duration", "") or "")
        entries.append({
            "url": f"https://music.youtube.com/watch?v={vid}",
            "title": (t.get("title") or "").strip(),
            "duration": duration,
            "channel": channel_name,
        })
    return entries


def _ytm_album_result(playlist_id, album_details, artist):
    entries = _ytm_album_entries(album_details or {}, artist)
    playlist_url = f"https://music.youtube.com/playlist?list={playlist_id}"
    if not entries:
        cfg = load_config()
        player_client = cfg.get("yt_player_client", "android") or None
        entries = _extract_ytm_album_entries(playlist_url, player_client)
    if not entries:
        return None
    return {
        "playlist_url": playlist_url,
        "playlist_id": playlist_id,
        "entries": entries,
    }


_HINT_PLAYLIST_RE = re.compile(r"^(?:OLAK5uy_|RDCLAK5uy_|PL)[A-Za-z0-9_-]{6,80}$")
_HINT_BROWSE_RE = re.compile(r"^MPREb_[A-Za-z0-9_-]{4,40}$")


def album_from_ytmusic_hint(playlist_id, browse_id="", artist=""):
    playlist_id = (playlist_id or "").strip()
    if not _HINT_PLAYLIST_RE.match(playlist_id):
        return None
    album_details = {}
    if browse_id and _HINT_BROWSE_RE.match(browse_id):
        yt = _ytmusicapi_client(via_vpn=True)
        if yt is not None:
            try:
                album_details = yt.get_album(browse_id) or {}
            except Exception as exc:
                logger.debug("ytmusicapi get_album(%s) failed: %s", browse_id, exc)
    hinted = album_details.get("audioPlaylistId") or ""
    if hinted and hinted != playlist_id:
        album_details = {}
    return _ytm_album_result(playlist_id, album_details, artist)


def find_album_on_ytmusic(artist, album, skip_check=None):
    """Discover the official YouTube Music album playlist for (artist, album).

    Returns dict {"playlist_url", "playlist_id", "entries"} or None.
    Each entry is {"url", "title", "duration", "channel"}.

    Primary: ytmusicapi (InnerTube; returns OLAK5uy_ playlistId and the
    full track list directly).
    Fallback: yt-dlp scan of music.youtube.com/search results (works only
    when YT Music exposes the OLAK5uy_ id in the page payload).
    """
    if skip_check and skip_check():
        return None
    artist = (artist or "").strip()
    album = (album or "").strip()
    if not artist or not album:
        return None

    via_api = _find_album_via_ytmusicapi(artist, album, skip_check=skip_check)
    if via_api:
        return via_api

    cfg = load_config()
    player_client = cfg.get("yt_player_client", "android") or None
    strategies = [
        (f"{artist} {album}", _YTM_PARAMS_ALBUMS, True),
        (f"{artist} {album} album", _YTM_PARAMS_ALBUMS, True),
        (f"{artist} {album}", _YTM_PARAMS_ALBUMS, "in_playlist"),
        (f"{artist} {album}", None, True),
        (f"{artist} {album} album", None, True),
        (f"{artist} {album}", None, "in_playlist"),
    ]
    playlist_id = None
    for q, sp_filter, flat_mode in strategies:
        if skip_check and skip_check():
            return None
        url = _ytm_search_url(q, params=sp_filter)
        label = "albums-filter" if sp_filter else "plain"
        logger.info(
            "   Album lookup [ytdlp %s flat=%s]: \"%s\"",
            label, flat_mode, url,
        )
        playlist_id = _discover_ytm_album_playlist_id(
            url, player_client, flat_mode=flat_mode,
        )
        if playlist_id:
            break
    if not playlist_id:
        logger.info(
            "   No official YT Music album playlist found for %s - %s",
            artist, album,
        )
        return None

    playlist_url = (
        f"https://music.youtube.com/playlist?list={playlist_id}"
    )
    entries = _extract_ytm_album_entries(playlist_url, player_client)
    if not entries:
        logger.info(
            "   YT Music album playlist %s yielded no tracks", playlist_url,
        )
        return None
    logger.info(
        "   Official YT Music album (ytdlp fallback): %s (%d tracks)",
        playlist_url, len(entries),
    )
    return {
        "playlist_url": playlist_url,
        "playlist_id": playlist_id,
        "entries": entries,
    }


def _album_entry_candidate(entry, matched_by="title"):
    return {
        "url": entry["url"],
        "title": entry["title"],
        "duration": int(entry.get("duration") or 0),
        "channel": entry.get("channel", ""),
        "score": 1.0,
        "source": "ytmusic",
        "from_album_playlist": True,
        "matched_by": matched_by,
    }


def _positional_album_entry(album_entries, expected_sec, position, total_tracks):
    try:
        position = int(position or 0)
        total_tracks = int(total_tracks or 0)
    except (TypeError, ValueError):
        return None
    if not expected_sec or position < 1 or total_tracks != len(album_entries):
        return None
    entry = album_entries[position - 1]
    duration = entry.get("duration")
    if not entry.get("url") or not duration:
        return None
    if abs(float(duration) - expected_sec) > max(5.0, expected_sec * 0.05):
        return None
    return entry


def match_album_track(
    album_entries, track_title, expected_duration_ms=None,
    position=None, total_tracks=None,
):
    """Find the YT Music album entry that best matches a track.

    Returns a candidate dict ready for download_youtube_candidate(), or
    None if no entry passes the similarity gate.
    """
    if not album_entries:
        return None
    expected_sec = None
    if expected_duration_ms:
        try:
            expected_sec = float(expected_duration_ms) / 1000.0
        except (TypeError, ValueError):
            expected_sec = None

    track_norm = _normalize_yt_title(track_title)
    track_lower = _normalize_dashes(track_title).lower().strip()
    track_bare = _coverage_text(track_title)
    best = None
    best_key = None

    for e in album_entries:
        title = e.get("title", "") or ""
        e_norm = _normalize_yt_title(title)
        if not e_norm:
            continue
        e_lower = _normalize_dashes(title).lower().strip()
        if (
            track_lower == e_lower
            or track_norm == e_norm
            or (track_bare and track_bare == _coverage_text(title))
        ):
            sim = 1.0
        elif track_norm and (
            track_norm in e_norm or e_norm in track_norm
        ):
            sim = 0.95
        else:
            sim = SequenceMatcher(None, track_norm, e_norm).ratio()

        ddiff = None
        if expected_sec and e.get("duration"):
            ddiff = abs(e["duration"] - expected_sec)
            # Album versions can differ from singles; 30s is a generous gate.
            if ddiff > 30:
                continue

        key = (sim, -(ddiff if ddiff is not None else 30.0))
        if best_key is None or key > best_key:
            best_key = key
            best = e

    if best and best_key[0] >= 0.80:
        return _album_entry_candidate(best)
    positional = _positional_album_entry(
        album_entries, expected_sec, position, total_tracks,
    )
    if positional:
        return _album_entry_candidate(positional, matched_by="position")
    return None


# A flat search result can lack the duration (and the credited artist), which
# leaves a candidate scored on its title alone. These bound how many full
# lookups one search spends to turn such a guess into facts: per search pass,
# and for the whole track.
RESOLVES_PER_SEARCH = 3
MAX_RESOLVES_PER_TRACK = 8


def _fetch_video_metadata(url, player_client=None):
    """Read one video's own metadata (duration, channel, artist) — no formats.

    Returns ``{}`` when it cannot be read; the caller then keeps the
    candidate provisional instead of failing the search.
    """
    opts = {
        **_build_common_opts(player_client=player_client),
        "extract_flat": False,
        "skip_download": True,
        "ignore_no_formats_error": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
    except Exception as e:
        vpn.note_block(e)
        logger.debug("   Could not read the metadata of %s: %s", url, e)
        return {}
    return info if isinstance(info, dict) else {}


def _merge_resolved_metadata(entry, info):
    """Overlay what the video itself says onto a flat search entry."""
    merged = dict(entry)
    for key in ("duration", "channel", "uploader", "view_count"):
        if info.get(key):
            merged[key] = info[key]
    artists = info.get("artists")
    if not artists and info.get("artist"):
        artists = [info["artist"]]
    if artists:
        merged["artists"] = artists
    return merged


def search_youtube_candidates(
    query, track_title_original,
    expected_duration_ms=None, skip_check=None, banned_urls=None,
):
    """Search YouTube and return scored, ranked candidates (up to MAX_CANDIDATES).

    Args:
        query: Search query string (typically "Artist Track official audio").
        track_title_original: Original track title for scoring and filtering.
        expected_duration_ms: Expected duration in milliseconds, or None.
        skip_check: Optional callable; if it returns True, abort early and
            return an empty list.
        banned_urls: Optional set of YouTube URLs to exclude.

    Returns:
        List of candidate dicts sorted by score descending, each with keys:
        url, title, duration, channel, score. Empty list on no match or skip.
    """
    if skip_check and skip_check():
        return []

    config = load_config()
    first_client = config.get("yt_player_client", "android") or None
    ydl_opts_search = {
        **_build_common_opts(player_client=first_client),
        "format": "bestaudio/best",
        "extract_flat": True,
    }

    forbidden_words = get_effective_forbidden_words(config)
    duration_tolerance = config.get("duration_tolerance", 15)

    expected_duration_sec = None
    if expected_duration_ms:
        expected_duration_sec = expected_duration_ms / 1000.0
        mins = int(expected_duration_sec // 60)
        secs = int(expected_duration_sec % 60)
        logger.info(
            f"   Expected track duration: {mins}:{secs:02d}"
            f" ({int(expected_duration_sec)}s)"
        )

    artist_part = query.split(" ")[0] if " " in query else query
    base_track = track_title_original
    base_artist = query.replace(
        f" {track_title_original} official audio", ""
    ).replace(f" {track_title_original}", "").strip()
    if not base_artist:
        base_artist = artist_part

    added = {query}
    import urllib.parse as _urlparse

    def _ytmusic_url(q):
        return (
            "https://music.youtube.com/search?q=" + _urlparse.quote(q)
        )

    search_queries = [
        ("ytmusic", _ytmusic_url(f"{base_artist} {base_track}")),
        ("ytmusic", _ytmusic_url(f"{base_artist} {base_track} official audio")),
        ("ytsearch", f"{base_artist} - Topic {base_track}"),
        ("ytsearch", f'"{base_artist}" {base_track} official audio'),
        ("ytsearch", query),
    ]
    added.update(sq for kind, sq in search_queries if kind == "ytsearch")

    for candidate_q in [
        f"{base_artist} - {base_track}",
        f"{base_artist} {base_track}",
        f"{base_artist} {base_track} audio officiel",
        f"{base_track} {base_artist}",
        f"{base_track} audio",
    ]:
        if candidate_q not in added:
            added.add(candidate_q)
            search_queries.append(("ytsearch", candidate_q))

    seen_ids = {}
    fetched_results = {}
    generic_title = _is_generic_title(track_title_original)
    candidates = []
    GOOD_SCORE = 0.80
    banned_ids = {
        _extract_video_id(b) or b for b in (banned_urls or ()) if b
    }

    def _evaluate_entry(entry, kind, official_only):
        """Score one search entry; ``None`` when it is rejected.

        A candidate whose duration the flat result did not carry (while the
        expected one is known) comes back ``provisional``: its duration score
        is a neutral guess and its artist may be unproven, so it must not end
        the search until its real metadata has been looked at.
        """
        title = (entry.get("title") or "").lower()
        url = entry.get("url")
        duration = entry.get("duration") or 0
        channel = (
            entry.get("channel", "")
            or entry.get("uploader", "")
            or ""
        )
        view_count = entry.get("view_count", 0) or 0

        # ytmusic credits the artist via ``artists``; absent
        # means unverifiable (lenient), present-and-wrong
        # means reject.
        entry_artists = entry.get("artists") or []
        if isinstance(entry_artists, str):
            entry_artists = [entry_artists]
        artists_blob = " ".join(
            a if isinstance(a, str) else (a.get("name", "") if isinstance(a, dict) else "")
            for a in entry_artists
        )
        artists_blob = _fold(artists_blob)
        artist_in_artists = bool(
            base_artist and artists_blob
            and _fold(base_artist) in artists_blob
        )
        uploader_field = entry.get("uploader", "") or ""

        ytmusic_source = kind == "ytmusic"
        is_topic = _is_topic_channel(channel, base_artist)
        is_official = _is_official_channel(channel, base_artist)
        channel_artist_match = is_topic or is_official
        uploader_artist_match = (
            _is_official_channel(uploader_field, base_artist)
            or _is_topic_channel(uploader_field, base_artist)
        )
        ytmusic_artist_proven = ytmusic_source and (
            artist_in_artists or uploader_artist_match
        )

        # Reject explicit-mismatch ytmusic entries: homonym
        # songs / same-title covers by other artists are
        # the main failure mode.
        has_explicit_mismatch = False
        if base_artist:
            ba_lower = _fold(base_artist)
            if artists_blob and ba_lower not in artists_blob:
                has_explicit_mismatch = True
            elif (
                channel
                and ba_lower not in _fold(channel)
                and not is_topic
                and not is_official
            ):
                # Non-matching channel counts as mismatch
                # only if no other artist field rescues it.
                if not artist_in_artists and not uploader_artist_match:
                    has_explicit_mismatch = ytmusic_source

        if official_only and has_explicit_mismatch:
            logger.debug(
                "   Rejected '%s' (channel '%s', artists=%s)"
                " - phase 1 explicit artist mismatch",
                entry.get("title", ""), channel, entry_artists,
            )
            return None

        # Lenient phase 1: positive proof OR ytmusic source
        # (YT Music's catalogue is artist-curated).
        artist_official = (
            channel_artist_match
            or ytmusic_artist_proven
            or ytmusic_source
        )
        if official_only and not artist_official:
            logger.debug(
                "   Rejected '%s' (channel '%s', artists=%s)"
                " - phase 1 accepts artist's official"
                " or Topic channel or ytmusic source",
                entry.get("title", ""), channel, entry_artists,
            )
            return None
        if not channel_artist_match:
            blocked = _check_forbidden(
                title, track_title_original.lower(),
                forbidden_words,
            )
            if blocked:
                logger.debug(
                    f"   Rejected '{entry.get('title', '')}'"
                    f" - forbidden word '{blocked}'"
                )
                return None

        duration_known = bool(duration) and duration > 0
        effective_tolerance = duration_tolerance
        if artist_official:
            effective_tolerance = max(
                duration_tolerance, duration_tolerance * 2, 30
            )
        if expected_duration_sec and duration_known:
            min_dur = max(
                0, expected_duration_sec - effective_tolerance
            )
            max_dur = expected_duration_sec + effective_tolerance
            if duration < min_dur or duration > max_dur:
                logger.debug(
                    f"   Rejected '{entry.get('title', '')}'"
                    f" - duration {int(duration)}s outside"
                    f" [{int(min_dur)}s - {int(max_dur)}s]"
                )
                return None
            dur_diff = abs(duration - expected_duration_sec)
            duration_score = max(
                0, 1.0 - (dur_diff / max(effective_tolerance, 1))
            )
        elif expected_duration_sec and not duration_known:
            duration_score = 0.5
        else:
            if duration_known and (duration < 15 or duration > 7200):
                return None
            duration_score = 0.5

        if banned_urls and (
            url in banned_urls
            or (_extract_video_id(url) or url) in banned_ids
        ):
            logger.debug(
                "   Rejected '%s' - URL banned by user",
                entry.get("title", ""),
            )
            return None

        # Hard requirement: the track title must actually
        # appear in the YouTube title (or cover ≥85% of it
        # by longest common substring, to allow tiny
        # punctuation/normalisation differences). Just
        # matching the artist name is the same-artist
        # wrong-song trap.
        yt_title_raw = entry.get("title") or ""
        yt_norm = _coverage_text(yt_title_raw)
        track_norm = _coverage_text(track_title_original)
        if generic_title and not (
            channel_artist_match
            or ytmusic_artist_proven
            or uploader_artist_match
            or (
                base_artist
                and _fold(base_artist) in _fold(yt_title_raw)
            )
        ):
            logger.debug(
                "   Rejected '%s' - generic title '%s' needs"
                " the artist's channel or name",
                yt_title_raw, track_title_original,
            )
            return None
        if track_norm and track_norm not in yt_norm:
            match = SequenceMatcher(
                None, track_norm, yt_norm,
            ).find_longest_match(
                0, len(track_norm), 0, len(yt_norm),
            )
            coverage = match.size / max(len(track_norm), 1)
            if coverage < 0.85:
                logger.debug(
                    f"   Rejected '{yt_title_raw}'"
                    f" - track title not present"
                    f" (coverage {coverage:.0%})"
                )
                return None

        title_score = _title_similarity(
            yt_title_raw,
            track_title_original, base_artist,
        )
        if has_explicit_mismatch:
            # Penalty large enough to outweigh any
            # title/duration/view boost in phase 2.
            official_bonus = 0.0
            artist_mismatch_penalty = 0.55
        elif channel_artist_match or ytmusic_artist_proven:
            official_bonus = 0.45
            artist_mismatch_penalty = 0.0
        elif is_official:
            official_bonus = 0.40
            artist_mismatch_penalty = 0.0
        elif ytmusic_source:
            official_bonus = 0.20
            artist_mismatch_penalty = 0.0
        else:
            official_bonus = 0.0
            artist_mismatch_penalty = 0.0
        if view_count > 0:
            view_score = min(
                0.1, math.log10(max(view_count, 1)) / 100
            )
        else:
            view_score = 0.0
        certainty_bonus = 0.15 if title_score >= 1.0 else 0.0
        # Nudge toward the audio version when a title looks
        # like a music video (videos are often louder/longer
        # and lower audio quality than the Topic/audio upload).
        video_penalty = (
            0.12 if _looks_like_music_video(yt_title_raw)
            else 0.0
        )
        total_score = (
            (duration_score * 0.25)
            + (title_score * 0.50)
            + official_bonus
            + view_score
            + certainty_bonus
            - artist_mismatch_penalty
            - video_penalty
        )

        if not url:
            return None
        provisional = bool(expected_duration_sec) and not duration_known
        logger.debug(
            f"   Candidate '{entry.get('title', '')}'"
            f" -- score={total_score:.2f}"
            f" (dur={duration_score:.2f}"
            f" title={title_score:.2f}"
            f" official={official_bonus:.2f}"
            f" certainty={certainty_bonus:.2f}"
            f" views={view_score:.3f})"
            + (" [duration not verified]" if provisional else "")
        )
        return {
            "url": url,
            "title": yt_title_raw,
            "duration": duration,
            "channel": channel,
            "score": total_score,
            "source": kind,
            "provisional": provisional,
        }

    def _has_good():
        return any(
            c["score"] >= GOOD_SCORE
            and not c["provisional"]
            and not c.get("dropped")
            for c in candidates
        )

    resolved_ids = set()
    resolves_used = 0

    def _settle_provisional():
        """Look at the real metadata of the strongest provisional candidates.

        ``extract_flat`` search results (YT Music's above all) often carry
        neither a duration nor the credited artist, so a same-title song by
        someone else could reach ``GOOD_SCORE`` on its title alone. A few
        full lookups per search turn those guesses into facts: the candidate
        is scored again, and the duration window or the artist check may
        now reject it (issue #118).
        """
        nonlocal resolves_used
        pending = sorted(
            (
                c for c in candidates
                if c["provisional"] and not c.get("dropped")
            ),
            key=lambda c: c["score"], reverse=True,
        )
        looked_at = 0
        for cand in pending:
            if (
                looked_at >= RESOLVES_PER_SEARCH
                or resolves_used >= MAX_RESOLVES_PER_TRACK
                or (skip_check and skip_check())
            ):
                break
            video_id = _extract_video_id(cand["url"]) or cand["url"]
            if video_id in resolved_ids:
                continue
            resolved_ids.add(video_id)
            resolves_used += 1
            looked_at += 1
            info = _fetch_video_metadata(cand["url"], first_client)
            if not info:
                continue
            entry, kind, official_only = cand["_ctx"]
            merged = _merge_resolved_metadata(entry, info)
            fresh = _evaluate_entry(merged, kind, official_only)
            if fresh is None:
                cand["dropped"] = True
                logger.debug(
                    "   Dropped '%s' after reading the video's own"
                    " metadata (duration %ss, channel '%s')",
                    cand["title"], info.get("duration"),
                    info.get("channel") or info.get("uploader") or "",
                )
                continue
            fresh["source"] = cand["source"]
            fresh["url"] = cand["url"]
            fresh["_ctx"] = (merged, kind, official_only)
            candidates[seen_ids[video_id]] = fresh

    # Phase 1: only accept entries from the artist's official/Topic channel
    # on YouTube Music or YouTube. Phase 2 (any source) runs only if Phase 1
    # fails to surface a candidate at or above GOOD_SCORE.
    search_phases = [
        ("artist-channel", True),
        ("any-source", False),
    ]
    for phase_name, official_only in search_phases:
        if _has_good():
            break
        logger.info(
            "   Search phase: %s",
            (
                "artist channel only (music.youtube + Topic)"
                if official_only
                else "any source (fallback)"
            ),
        )
        for qi, (kind, sq) in enumerate(search_queries):
            if skip_check and skip_check():
                return []

            if _has_good():
                break

            if kind == "ytmusic":
                search_target = sq
                search_limit = 10
            else:
                search_target = f"ytsearch15:{sq}"
                search_limit = None
            try:
                if search_target in fetched_results:
                    search_results = fetched_results[search_target]
                    logger.debug(
                        "   Search (%d/%d) [%s] reused from the previous"
                        " phase: \"%s\"",
                        qi + 1, len(search_queries), kind, sq,
                    )
                else:
                    logger.info(
                        f"   Search ({qi+1}/{len(search_queries)}) [{kind}]:"
                        f' "{sq}"'
                    )
                    with yt_dlp.YoutubeDL(ydl_opts_search) as ydl:
                        search_results = ydl.extract_info(
                            search_target, download=False,
                        )
                    if (
                        search_limit is not None
                        and isinstance(search_results, dict)
                        and search_results.get("entries")
                    ):
                        search_results = {
                            "entries": list(search_results["entries"])[:search_limit]
                        }
                    elif isinstance(search_results, dict):
                        search_results = {
                            "entries": list(search_results.get("entries") or [])
                        }
                    fetched_results[search_target] = search_results
                entries_total = (
                    len(search_results.get("entries", []) or [])
                    if isinstance(search_results, dict) else 0
                )
                accepted_before = len(candidates)
                for entry in (search_results or {}).get("entries") or []:
                    if not isinstance(entry, dict):
                        continue
                    cand = _evaluate_entry(entry, kind, official_only)
                    if cand is None:
                        continue
                    video_id = _extract_video_id(cand["url"]) or cand["url"]
                    if video_id in seen_ids:
                        existing = candidates[seen_ids[video_id]]
                        # Same video found by both ytmusic and ytsearch
                        # passes — keep the ytmusic source so the UI
                        # link reflects YouTube Music.
                        if kind == "ytmusic" and existing.get("source") != "ytmusic":
                            existing["source"] = "ytmusic"
                            existing["url"] = cand["url"]
                        continue
                    seen_ids[video_id] = len(candidates)
                    cand["_ctx"] = (entry, kind, official_only)
                    candidates.append(cand)
                logger.info(
                    f"   [{kind}] {entries_total} entries"
                    f" -> {len(candidates) - accepted_before} accepted"
                )
                _settle_provisional()
            except Exception as e:
                vpn.note_block(e)
                logger.error(f'   Search failed for "{sq}": {e}')

    ranked = [c for c in candidates if not c.get("dropped")]
    for cand in ranked:
        cand.pop("_ctx", None)
        cand.pop("provisional", None)
    ranked.sort(key=lambda x: x["score"], reverse=True)
    return ranked[:MAX_CANDIDATES]


_VIDEO_ID_RE = re.compile(r"(?:v=|/)([0-9A-Za-z_-]{11})(?:[?&#]|$)")


def _extract_video_id(url):
    if not url:
        return None
    match = _VIDEO_ID_RE.search(url)
    if match:
        return match.group(1)
    if re.fullmatch(r"[0-9A-Za-z_-]{11}", url):
        return url
    return None


def _candidate_display_url(candidate):
    raw = candidate.get("url", "")
    video_id = _extract_video_id(raw)
    if not video_id:
        return raw
    if candidate.get("source") == "ytmusic":
        return f"https://music.youtube.com/watch?v={video_id}"
    return f"https://www.youtube.com/watch?v={video_id}"


def _client_fallback_chain(config, is_music=False):
    """Ordered yt-dlp ``player_client`` fallback chain.

    Single source for both the real download path and the format lister,
    so the lister can't recommend a format from a client the download path
    never tries. Music clients lead for YT Music candidates (they honor
    cookies more reliably and expose higher-tier audio); web-family clients
    are promoted when a PO token or a format override is configured — PO
    tokens are only honored by web clients, and premium-quality formats
    (e.g. 141) are only exposed to them.
    """
    chain = []

    def _add(*clients):
        for client in clients:
            if client and client not in chain:
                chain.append(client)

    if is_music:
        _add("web_music", "android_music", "ios_music")
    has_po_token = bool(
        (config.get("yt_po_token") or "").strip()
        or (config.get("yt_pot_provider_url") or "").strip()
    )
    custom_format = (config.get("ytdlp_format") or "").strip()
    if has_po_token or custom_format:
        _add("web", "web_music")
    _add(config.get("yt_player_client", "android"))
    _add("web", "ios", "web_creator", "tv_embedded")
    return chain


def list_video_formats(url):
    """List the audio-capable formats for a YouTube video URL.

    Powers the Settings "yt-dlp Format Override" tester: paste a video and
    see which format IDs it exposes (e.g. ``141`` = 256 kbps AAC) so you
    know what to put in the override. Expects a full, validated YouTube URL
    (the API route normalizes bare 11-char ids through its allowlist).
    Uses the configured cookies / PO token and mirrors ``yt-dlp -F``
    (default clients first, full processing), then falls back through the
    same client chain the download path uses. Video-only streams are
    omitted (this is an audio app).

    Returns:
        dict ``{"title": str, "formats": [{format_id, ext, acodec, abr,
        filesize, audio_only, note}, ...]}`` sorted audio-only first then by
        bitrate descending.
    """
    target = (url or "").strip()
    cfg = load_config()
    # ``ignore_no_formats_error`` keeps full processing (so acodec/abr are
    # populated like `yt-dlp -F`) while not raising "Requested format is not
    # available" when the default selector can't pick a stream. We try
    # yt-dlp's own default clients first (what `-F` uses), then fall back
    # through the shared chain — the configured client often is ``android``,
    # which returns few/no formats without a PO token. For a music.youtube
    # URL the music clients (which honor cookies) lead, matching how the
    # eventual ytmusic-sourced download is resolved.
    is_music = "music.youtube.com" in target.lower()
    clients = [None] + _client_fallback_chain(cfg, is_music=is_music)
    info = {}
    last_err = None
    for pc in clients:
        opts = {
            **_build_common_opts(player_client=pc),
            "skip_download": True,
            "extract_flat": False,
            "ignore_no_formats_error": True,
        }
        opts.pop("format_sort", None)  # irrelevant when only listing
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=False) or {}
        except Exception as exc:
            last_err = exc
            vpn.note_block(exc)
            info = {}
            continue
        if info.get("entries"):  # playlist/search: use the first real entry
            entries = [e for e in info["entries"] if e]
            info = entries[0] if entries else {}
        if info.get("formats"):
            break
    if not info.get("formats") and last_err is not None:
        raise last_err
    out = []
    for f in info.get("formats") or []:
        if (f.get("acodec") or "none") == "none":
            continue  # skip video-only streams
        out.append({
            "format_id": str(f.get("format_id", "")),
            "ext": f.get("ext", "") or "",
            "acodec": f.get("acodec", "") or "",
            "abr": round(f.get("abr") or 0),
            "filesize": int(
                f.get("filesize") or f.get("filesize_approx") or 0
            ),
            "audio_only": (f.get("vcodec") or "none") == "none",
            "note": f.get("format_note", "") or "",
        })
    out.sort(key=lambda x: (not x["audio_only"], -(x["abr"] or 0)))
    return {"title": info.get("title", "") or "", "formats": out}


def _is_postprocess_error(msg_low):
    """True when a yt-dlp failure comes from the ffmpeg postprocessing step
    (audio extraction/conversion) rather than the download itself.

    These are local ffmpeg/filesystem problems (e.g. "Error opening output
    files: Function not implemented") that are independent of the source
    stream, the player client and the format selector, so retrying those
    dimensions just repeats the identical failure.
    """
    return (
        "postprocessing" in msg_low
        or "conversion failed" in msg_low
        or "error opening output" in msg_low
    )


def _conversion_failure_is_host_wide(msg_low, probe_dir):
    if "function not implemented" in msg_low:
        return True
    if "no space left" in msg_low:
        return False
    return not _probe_ffmpeg_can_write_audio(probe_dir)


def _format_source_quality(fmt):
    """Human-readable summary of the downloaded source stream for the
    per-track quality report, e.g. ``"140 · m4a · 128 kbps"``. Empty when
    nothing was captured.
    """
    if not fmt:
        return ""
    parts = []
    if fmt.get("format_id"):
        parts.append(str(fmt["format_id"]))
    if fmt.get("ext"):
        parts.append(str(fmt["ext"]))
    abr = fmt.get("abr")
    if abr:
        try:
            parts.append(f"{round(float(abr))} kbps")
        except (TypeError, ValueError):
            pass
    return " · ".join(parts)


def _download_raw_audio(
    candidate, output_path, audio_format, is_music, config,
    progress_hook=None, skip_check=None, captured_fmt=None,
):
    """Download the native audio stream with NO ffmpeg postprocessing.

    Last-resort fallback for when ffmpeg postprocessing fails locally (e.g.
    a broken/emulated ffmpeg that can't open output files). For m4a targets
    the matching YouTube stream (format 140 = m4a) is already in the wanted
    container, so downloading it directly — with the
    automatic ffmpeg fixups disabled — yields a valid file without invoking
    ffmpeg at all. Returns the produced ``output_path.<audio_format>`` path,
    or None when no native stream matches the target container.
    """
    if audio_format == "m4a":
        selector = "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]"
    else:
        return None

    target_file = f"{output_path}.{audio_format}"
    if captured_fmt is None:
        captured_fmt = {}

    def _cap(d, _c=captured_fmt):
        if d.get("status") in ("downloading", "finished"):
            info = d.get("info_dict") or {}
            if info.get("format_id") or info.get("abr"):
                _c["format_id"] = info.get("format_id")
                _c["ext"] = info.get("ext")
                _c["abr"] = info.get("abr")
                _c["acodec"] = info.get("acodec")

    hooks = [_cap]
    if progress_hook:
        hooks.append(progress_hook)

    for pc in _client_fallback_chain(config, is_music) + [None]:
        if skip_check and skip_check():
            return None
        for leftover in glob.glob(glob.escape(output_path) + ".*"):
            try:
                os.remove(leftover)
            except OSError:
                pass
        opts = {
            **_build_common_opts(player_client=pc),
            "outtmpl": _literal_outtmpl(output_path) + ".%(ext)s",
            "format": selector,
            # Disable yt-dlp's automatic FFmpegFixup* postprocessors — they
            # would invoke the same broken ffmpeg we are trying to avoid.
            "fixup": "never",
            "progress_hooks": hooks,
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([candidate["url"]])
        except Exception as e:
            logger.debug(
                "   Raw-audio fallback failed (client=%s): %s",
                pc or "default", str(e)[:160],
            )
            continue
        if os.path.exists(target_file):
            return target_file
        for leftover in glob.glob(glob.escape(output_path) + ".*"):
            try:
                os.remove(leftover)
            except OSError:
                pass
        return None
    return None


def download_youtube_candidate(
    candidate, output_path, progress_hook=None, skip_check=None,
):
    preload_ytdlp_plugins_quietly()
    if skip_check and skip_check():
        return {"skipped": True}

    config = load_config()
    audio_format = config.get("audio_format", "mp3")
    audio_quality = str(config.get("audio_quality", "320"))
    normalize_audio = bool(config.get("audio_normalize", False))
    download_url = candidate["url"]
    display_url = _candidate_display_url(candidate)

    # Ordered from strictest to broadest. Trailing "" lets yt-dlp pick
    # its default, covering HLS-only / live / unusual streams.
    if audio_format == "m4a":
        format_selectors = [
            "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]",
            "bestaudio",
            "bestaudio/best",
            "bestaudio*[acodec!=none]/best*[acodec!=none]",
            "best",
            "",
        ]
    elif audio_format == "opus":
        format_selectors = [
            "bestaudio[acodec=opus]/bestaudio[ext=webm]",
            "bestaudio",
            "bestaudio/best",
            "bestaudio*[acodec!=none]/best*[acodec!=none]",
            "best",
            "",
        ]
    else:
        format_selectors = [
            "bestaudio/best",
            "bestaudio",
            "bestaudio*[acodec!=none]/best*[acodec!=none]",
            "best",
            "",
        ]

    # Optional user override (e.g. "141" for the 256 kbps AAC stream on
    # Premium accounts — issue #58). Folded into the first selector with a
    # slash-fallback: yt-dlp picks the override when the video exposes it
    # and otherwise falls back to best audio in the same request, so a
    # video without the format doesn't cost a wasted sweep of every client.
    # _client_fallback_chain promotes the web-family clients (the ones that
    # expose premium formats) when an override is set. With no override the
    # selectors are untouched.
    custom_format = (config.get("ytdlp_format") or "").strip()
    if custom_format:
        format_selectors = (
            [f"{custom_format}/{format_selectors[0]}"] + format_selectors
        )

    is_music = candidate.get("source") == "ytmusic"
    has_po_token = bool(
        (config.get("yt_po_token") or "").strip()
        or (config.get("yt_pot_provider_url") or "").strip()
    )
    clients_to_try = _client_fallback_chain(config, is_music) + [None]

    probe_dir = os.path.dirname(output_path)
    ffmpeg_ok = _ffmpeg_postprocess_works(probe_dir)
    if not ffmpeg_ok and audio_format in NATIVE_AUDIO_FORMATS:
        global _normalize_skip_warned
        if normalize_audio and not _normalize_skip_warned:
            _normalize_skip_warned = True
            logger.warning(
                "Loudness normalisation needs ffmpeg, which cannot write"
                " output on this host \u2014 downloading without it."
            )
        raw_captured = {}
        raw_file = _download_raw_audio(
            candidate, output_path, audio_format, is_music, config,
            progress_hook=progress_hook, skip_check=skip_check,
            captured_fmt=raw_captured,
        )
        if raw_file:
            logger.info(
                "   Downloaded '%s' as native %s (ffmpeg postprocessing is"
                " unavailable on this host).",
                candidate["title"], audio_format,
            )
            return {
                "success": True,
                "youtube_url": display_url,
                "youtube_title": candidate["title"],
                "match_score": round(candidate["score"], 4),
                "duration_seconds": int(candidate.get("duration") or 0),
                "source_format": _format_source_quality(raw_captured),
            }

    # Selector-outer / client-inner: ``android`` often only sees the
    # combined 360p mp4 (22k audio) while ``web`` exposes the 130k DASH
    # m4a. The obvious "exhaust selectors per client" order would
    # download the 22k stream from android and never try web.
    last_err = None
    any_403 = False
    format_unavailable_errors = 0
    conversion_errors = 0
    conversion_msg = ""
    abort_conversion = False
    blocked_clients = set()
    blocked_reason = None
    blocked_msg = ""
    cookies_used = False
    abort_unavailable = False
    # With a VPN that answers a block with a new IP, retrying on this one is
    # pointless: a whole pass of clients refused means the address is burnt.
    # Give up on the candidate at once instead of spending every selector x
    # client combination (many minutes) on attempts it will refuse, so the
    # rotation is not held back by a track that cannot finish.
    stop_on_block = vpn.rotates_on_block(config)
    ip_block_hits = 0
    abort_blocked = False
    blocked_line = ""
    extract_pp = [
        {
            "key": "FFmpegExtractAudio",
            "preferredcodec": audio_format,
            "preferredquality": audio_quality,
        }
    ]
    for sel_idx, selector in enumerate(format_selectors):
        if abort_conversion or abort_unavailable or abort_blocked:
            break
        if not _ffmpeg_postprocess_works(probe_dir):
            break
        pp_variants = [extract_pp]
        if sel_idx >= len(format_selectors) - 2:
            pp_variants.append(None)
        for postprocessors in pp_variants:
            if abort_conversion or abort_unavailable or abort_blocked:
                break
            for pc in clients_to_try:
                if pc in blocked_clients:
                    continue
                if skip_check and skip_check():
                    return {"skipped": True}
                ydl_opts_download = {
                    **_build_common_opts(player_client=pc),
                    "outtmpl": _literal_outtmpl(output_path),
                }
                cookies_used = cookies_used or bool(
                    ydl_opts_download.get("cookiefile")
                )
                if postprocessors:
                    ydl_opts_download["postprocessors"] = postprocessors
                if selector:
                    ydl_opts_download["format"] = selector
                # Streams without abr/asr metadata get rejected by
                # format_sort, so drop it on the last two fallbacks.
                if sel_idx >= len(format_selectors) - 2:
                    ydl_opts_download.pop("format_sort", None)
                captured_fmt = {}

                def _capture_source_format(d, _c=captured_fmt):
                    if d.get("status") in ("downloading", "finished"):
                        info = d.get("info_dict") or {}
                        if info.get("format_id") or info.get("abr"):
                            _c["format_id"] = info.get("format_id")
                            _c["ext"] = info.get("ext")
                            _c["abr"] = info.get("abr")
                            _c["acodec"] = info.get("acodec")

                hooks = [_capture_source_format]
                if progress_hook:
                    hooks.append(progress_hook)
                ydl_opts_download["progress_hooks"] = hooks
                try:
                    with yt_dlp.YoutubeDL(ydl_opts_download) as ydl_dl:
                        ydl_dl.download([download_url])
                    logger.info(
                        "   Downloaded '%s' via player_client=%s",
                        candidate["title"], pc or "default",
                    )
                    if normalize_audio:
                        _normalize_loudness(
                            f"{output_path}.{audio_format}",
                            audio_format, audio_quality,
                        )
                    return {
                        "success": True,
                        "youtube_url": display_url,
                        "youtube_title": candidate["title"],
                        "match_score": round(candidate["score"], 4),
                        "duration_seconds": int(candidate.get("duration") or 0),
                        "source_format": _format_source_quality(captured_fmt),
                    }
                except Exception as e:
                    last_err = e
                    msg = str(e)
                    msg_low = msg.lower()
                    if vpn.note_block(msg) and stop_on_block:
                        ip_block_hits += 1
                        blocked_line = (msg.strip().splitlines() or [msg])[-1]
                        if ip_block_hits >= max(2, len(clients_to_try)):
                            abort_blocked = True
                            break
                    if "403" in msg:
                        any_403 = True
                        logger.debug(
                            f"   403 with player_client={pc or 'default'};"
                            " ensure cookies are provided"
                            " (YT_COOKIES_FILE) and try again"
                        )
                        continue
                    if (
                        "requested format is not available" in msg_low
                        or "no video formats" in msg_low
                    ):
                        format_unavailable_errors += 1
                        logger.debug(
                            "   Format '%s' not available with player_client=%s;"
                            " trying next client/selector",
                            selector, pc or "default",
                        )
                        continue
                    gate = _classify_unavailable(msg_low)
                    if gate:
                        blocked_clients.add(pc)
                        blocked_reason = gate
                        blocked_msg = (msg.strip().splitlines() or [msg])[-1]
                        logger.debug(
                            "   %s with player_client=%s: %s",
                            gate, pc or "default", blocked_msg[:180],
                        )
                        if (
                            gate == "gone"
                            or (gate == "age" and not cookies_used)
                            or len(blocked_clients) >= len(clients_to_try)
                        ):
                            abort_unavailable = True
                            break
                        continue
                    if _is_postprocess_error(msg_low):
                        conversion_errors += 1
                        conversion_msg = msg_low
                        last_line = (msg.strip().splitlines() or [msg])[-1]
                        if conversion_errors == 1:
                            logger.warning(
                                "   Audio postprocessing failed for '%s': %s",
                                candidate["title"], last_line[:160],
                            )
                        abort_conversion = True
                        break
                    logger.debug(
                        f"   Failed with player_client={pc or 'default'}"
                        f" selector='{selector}'; {msg[:180]}"
                    )
                    continue

    if abort_blocked:
        logger.warning(
            "   YouTube is refusing requests from this IP (%s): giving up on"
            " '%s' until the VPN has a new one.",
            blocked_line[:140], candidate["title"],
        )
        return {
            "success": False,
            "ip_blocked": True,
            "error_message": (
                f"YouTube refused requests from this IP: {blocked_line[:140]}"
            ),
        }

    if conversion_errors and not _conversion_failure_is_host_wide(
        conversion_msg, probe_dir,
    ):
        last_line = (
            (str(last_err).strip().splitlines() or [str(last_err)])[-1]
            if last_err else "unknown error"
        )
        logger.warning(
            "   ffmpeg still works on this host, so the conversion failure"
            " for '%s' is specific to this source; trying the next candidate.",
            candidate["title"],
        )
        return {
            "success": False,
            "error_message": (
                f"Audio conversion failed for this video ({last_line[:140]})."
            ),
        }

    if conversion_errors:
        _mark_ffmpeg_postprocess_broken()
        raw_captured = {}
        raw_file = _download_raw_audio(
            candidate, output_path, audio_format, is_music, config,
            progress_hook=progress_hook, skip_check=skip_check,
            captured_fmt=raw_captured,
        )
        if raw_file:
            logger.info(
                "   Downloaded '%s' without conversion (ffmpeg postprocessing"
                " unavailable) — kept the native %s stream.",
                candidate["title"], audio_format,
            )
            return {
                "success": True,
                "youtube_url": display_url,
                "youtube_title": candidate["title"],
                "match_score": round(candidate["score"], 4),
                "duration_seconds": int(candidate.get("duration") or 0),
                "source_format": _format_source_quality(raw_captured),
            }
        last_line = (
            (str(last_err).strip().splitlines() or [str(last_err)])[-1]
            if last_err else "unknown error"
        )
        logger.warning(
            "Giving up on '%s': audio postprocessing failed %d time(s)"
            " — local ffmpeg/filesystem issue, not a source problem.",
            candidate["title"], conversion_errors,
        )
        return {
            "success": False,
            "postprocess_error": True,
            "error_message": (
                "Audio postprocessing failed — ffmpeg could not write the"
                f" converted file ({last_line[:140]}). This is a local"
                " ffmpeg/filesystem problem (not a YouTube one); check the"
                " ffmpeg build and that the download path supports the"
                " operation."
            ),
        }

    if abort_unavailable or (blocked_reason == "age" and not any_403):
        if blocked_reason == "age":
            hint = (
                "the cookies file is not signed in to YouTube — export it"
                " again while logged in, then use Settings → Test cookies"
                if cookies_used
                else "upload a cookies.txt from a signed-in YouTube account"
                " (Settings → YouTube cookies)"
            )
            logger.warning(
                "   '%s' is age-restricted on YouTube; %s",
                candidate["title"], hint,
            )
            return {
                "success": False,
                "unavailable": True,
                "error_message": f"Age-restricted video: {hint}.",
            }
        logger.warning(
            "   '%s' is not available on YouTube: %s",
            candidate["title"], blocked_msg[:160],
        )
        return {
            "success": False,
            "unavailable": True,
            "error_message": f"Video unavailable: {blocked_msg[:160]}",
        }

    if last_err:
        # Surface PO-token state on failure so users can tell whether a
        # configured token/provider was actually in play (issue #64).
        logger.info(
            "   Failed to download '%s' after trying clients %s"
            " (po_token=%s, %d format-unavailable, %s403)",
            candidate["title"],
            [c or "default" for c in clients_to_try],
            "yes" if has_po_token else "no",
            format_unavailable_errors,
            "" if any_403 else "no ",
        )

    last_error_msg = str(last_err)[:120] if last_err else "Unknown error"
    if any_403:
        return {
            "success": False,
            "error_message": (
                "HTTP 403 Forbidden"
                " - try providing/refreshing YouTube cookies"
            ),
        }
    # Only blame format gating when the *final* attempt was a format error,
    # so an earlier hiccup doesn't mis-report an unrelated last failure.
    if format_unavailable_errors and (
        "requested format is not available" in last_error_msg.lower()
        or "no video formats" in last_error_msg.lower()
    ):
        return {
            "success": False,
            "error_message": (
                "No downloadable audio format available for this video."
                " YouTube is likely gating formats behind sign-in — upload a"
                " cookies.txt (Settings → YouTube cookies) and keep yt-dlp"
                " updated."
            ),
        }
    return {
        "success": False,
        "error_message": f"Download failed after all attempts: {last_error_msg}",
    }


def download_track_youtube(
    query, output_path, track_title_original,
    expected_duration_ms=None, progress_hook=None, skip_check=None,
    banned_urls=None,
):
    """Search YouTube and download the best matching track as MP3.

    Args:
        query: Search query string (typically "Artist Track official audio").
        output_path: Output file path template (without .mp3 extension).
        track_title_original: Original track title for scoring.
        expected_duration_ms: Expected duration in milliseconds, or None.
        progress_hook: Optional callback for yt-dlp progress events.
        skip_check: Optional callable; if it returns True, abort and return
            {"skipped": True}.
        banned_urls: Optional set of YouTube URLs to exclude from candidates.

    Returns:
        Dict with result info on success/failure, or {"skipped": True}.
    """
    candidates = search_youtube_candidates(
        query, track_title_original, expected_duration_ms, skip_check,
        banned_urls,
    )
    if not candidates:
        if skip_check and skip_check():
            return {"skipped": True}
        return {
            "success": False,
            "error_message": (
                "No suitable YouTube match found"
                " (filtered by duration/forbidden words)"
            ),
        }

    if skip_check and skip_check():
        return {"skipped": True}
    best = candidates[0]
    logger.info(
        f"   Best match: '{best['title']}'"
        f" (score={best['score']:.2f},"
        f" duration={int(best.get('duration') or 0)}s,"
        f" channel='{best.get('channel', '')}')"
    )

    last_error = "Download failed after all candidates"
    for candidate in candidates:
        result = download_youtube_candidate(
            candidate, output_path, progress_hook, skip_check,
        )
        if result.get("skipped"):
            return result
        if result.get("success"):
            return result
        last_error = result.get("error_message", "unknown")
        logger.debug(
            "   Failed to download '%s': %s", candidate["title"], last_error
        )

    return {"success": False, "error_message": last_error}
