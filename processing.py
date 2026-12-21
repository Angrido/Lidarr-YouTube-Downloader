"""Download processing: album downloads, queue management, progress tracking.

Manages the active download process state, orchestrates per-album
downloads (search, download, tag, import to Lidarr), and processes
the download queue.
"""

import contextlib
import contextvars
import copy
import logging
import os
import re
import shutil
import threading
import time
import uuid

import dedupe
import logutil
import models
import vpn
from config import (
    ConfigFileError, load_config, retry_cooldown_seconds, update_config,
    MIN_MATCH_SCORE_DEFAULT,
)
from models import CandidateOutcome
from downloader import (
    _extract_video_id,
    download_youtube_candidate,
    album_from_ytmusic_hint,
    find_album_on_ytmusic,
    match_album_track,
    search_youtube_candidates,
)
from fingerprint import fingerprint_track, verify_fingerprint
from lidarr import (
    get_valid_release_id,
    lidarr_request,
    lidarr_request_with_retry,
    tag_artist,
)
from metadata import (
    apply_file_extras,
    create_xml_metadata,
    ensure_artist_image,
    tag_audio_file,
    get_artwork_from_url,
    get_cover_art_archive_artwork,
    get_deezer_artwork,
    get_itunes_artwork,
    get_itunes_tracks,
    get_musicbrainz_recording_artist,
)
from notifications import (
    build_musicbrainz_link,
    md2_link,
    md2_escape,
    send_notifications,
)
from utils import (
    BaseNotMountedError,
    makedirs_safe,
    outside_download_window,
    relax_dir_permissions,
    sanitize_filename,
    set_permissions,
    thread_stacks,
)

logger = logging.getLogger(__name__)

DOWNLOAD_DIR = os.getenv("DOWNLOAD_PATH", "")

def _make_download_state():
    """Create a fresh per-download state container.

    Single source of truth for the state shape: ``process_album_download``
    resets a state from this factory at start and end, so a field added
    here can't go stale between runs. The module-level ``download_process``
    is the foreground/primary state that manual single-track downloads and
    the scheduler use. Lidarr download-client album jobs each get their own
    state from this factory so their per-track progress doesn't collide.
    """
    return {
        "active": False,
        "stop": False,
        "album_id": None,
        "album_title": "",
        "artist_name": "",
        "cover_url": "",
        "tracks": [],
        "current_track_index": -1,
        "ytmusic_album": None,
        "is_client": False,
    }


download_process = _make_download_state()

queue_lock = threading.Lock()

# Set while a self-restart (yt-dlp update) waits for the running download to
# finish, so the queue starts nothing that os.execv would kill.
restart_pending = threading.Event()


def automatic_downloads_held():
    """True while nothing automatic may start.

    The queue is paused, a restart is pending, or the VPN is being restarted
    to get a new IP (a download started now would lose its connection).
    """
    cfg = load_config()
    return (
        restart_pending.is_set()
        or bool(cfg.get("queue_paused"))
        or outside_download_window(cfg)
        or vpn.rotating()
    )

# Every in-flight album download (the foreground one plus any background
# download-client jobs), keyed by album_id and guarded by queue_lock. Lets
# the SABnzbd queue report per-album progress and stop_download() reach
# every running download.
_active_states = {}

# Downloads that run inside an HTTP request (the failed-tracks retry) and so
# hold no slot above. Guarded by queue_lock; any_download_active() counts them.
_inline_downloads = 0

# Foreground albums whose last run stopped because YouTube blocked the IP
# (see _download_tracks), and how many times in a row each was put back in
# the queue for it. Guarded by queue_lock.
_blocked_albums = set()
_block_requeues = {}
MAX_BLOCK_REQUEUES = 3


def _new_verify_stats():
    """Initial mutable container for per-album AcoustID telemetry.

    Tracked under ``_results_lock`` while ``_download_tracks`` runs and
    surfaced in success/failure notifications. ``best_rejected_score``
    is the highest AcoustID confidence among *rejected* candidates,
    which lets a user tell "no fingerprint hit at all" apart from
    "the closest match was 0.62 — almost the right track".
    """
    return {
        "verified_count": 0,
        "accepted_acoustid_scores": [],
        "mismatch_count": 0,
        "best_rejected_score": 0.0,
    }


def _send_album_notification(
    *, log_type, title, color, artist_name, album_title,
    album_mbid="", cover_url="", fields=None, extra_md2_lines=None,
    disable_notification=False,
):
    """Send a structured album notification to all channels.

    Builds parallel Telegram (MarkdownV2) and Discord (embed) payloads
    from the same set of fields so the two channels stay in sync. The
    Telegram body uses MarkdownV2 with inline links to Lidarr and
    MusicBrainz when ``album_mbid`` is available; Discord receives the
    cover URL as the embed thumbnail and the same deep link as the
    embed ``url``.

    Args:
        log_type: Notification filter key matching ``*_log_types`` in
            config.
        title: Headline shown as the Discord embed title and the
            bold first line of the Telegram message.
        color: Discord embed color (24-bit int).
        artist_name: Album artist (will be MD2-escaped).
        album_title: Album title (will be MD2-escaped).
        album_mbid: MusicBrainz release-group MBID; used to build
            Lidarr / MusicBrainz deep links when present.
        cover_url: Optional cover artwork URL.
        fields: Optional list of Discord embed field dicts.
        extra_md2_lines: Optional pre-escaped MarkdownV2 lines appended
            to the Telegram body. Callers are responsible for escaping
            any literal MD2 specials.
        disable_notification: If true, deliver Telegram silently.
    """
    plain_lines = [
        title,
        f"Album: {album_title}",
        f"Artist: {artist_name}",
    ]
    md2_lines = [
        f"*{md2_escape(title)}*",
        f"*Album:* {md2_escape(album_title)}",
        f"*Artist:* {md2_escape(artist_name)}",
    ]
    if extra_md2_lines:
        md2_lines.extend(extra_md2_lines)

    mb_link = build_musicbrainz_link(album_mbid)
    if mb_link:
        md2_lines.append(mb_link)

    embed_data = {
        "title": title,
        "description": f"{artist_name} — {album_title}",
        "color": color,
    }
    if cover_url:
        embed_data["thumbnail"] = cover_url
    if fields:
        embed_data["fields"] = fields
    if album_mbid:
        embed_data["url"] = (
            f"https://musicbrainz.org/release-group/{album_mbid}"
        )

    send_notifications(
        "\n".join(plain_lines),
        log_type=log_type,
        embed_data=embed_data,
        telegram_message="\n".join(md2_lines),
        telegram_parse_mode="MarkdownV2",
        photo_url=cover_url or None,
        disable_notification=disable_notification,
    )


def _pause_queue_for_full_disk(album_ctx):
    """Pause the queue when the download disk is full, so the next albums
    don't each fail the same way. Notifies only on the transition."""
    paused_now = []

    def _pause(cfg):
        # Checked under update_config's lock: concurrent tracks notify once.
        if not cfg.get("queue_paused"):
            cfg["queue_paused"] = True
            paused_now.append(True)

    try:
        update_config(_pause)
    except (OSError, ConfigFileError) as e:
        logger.error("   Download disk is full and the queue could not be paused: %s", e)
        return
    if not paused_now:
        return
    logger.warning(
        "   Download disk is full: queue paused."
        " Free some space, then resume the queue."
    )
    send_notifications(
        "Download disk is full: the queue was paused. Free some space,"
        " then resume the queue.",
        log_type="album_error",
        embed_data={
            "title": "Queue paused: download disk is full",
            "description": (
                f"{album_ctx.get('artist_name', '')} —"
                f" {album_ctx.get('album_title', '')}"
            ),
            "color": 0xE74C3C,
        },
    )


class TrackSkippedException(Exception):
    """Raised from yt-dlp progress hook when track skip is requested."""


def _make_progress_hook(idx, state=None):
    """Create a yt-dlp progress hook bound to a track index and state."""
    if state is None:
        state = download_process

    def hook(d):
        if d["status"] == "downloading":
            if 0 <= idx < len(state["tracks"]):
                track = state["tracks"][idx]
                track["status"] = "downloading"
                track["progress_percent"] = (
                    d.get("_percent_str", "0%").strip()
                )
                track["progress_speed"] = (
                    d.get("_speed_str", "N/A").strip()
                )
                if track.get("skip"):
                    logger.debug(
                        "Skip flag detected for track %d: %s",
                        idx, track.get("track_title", ""),
                    )
                    raise TrackSkippedException()

    return hook


def _snapshot_locked(state):
    """Copy a state for external readers; caller must hold queue_lock."""
    snapshot = dict(state)
    snapshot["tracks"] = copy.deepcopy(state["tracks"])
    return snapshot


def _displayed_state_locked():
    """The state the dashboard shows; caller must hold queue_lock.

    The foreground download has priority; when it is idle, an active
    background download-client job is shown instead, so concurrent client
    downloads aren't invisible in the UI.
    """
    if download_process["active"]:
        return download_process
    for state in _active_states.values():
        if state.get("active"):
            return state
    return download_process


def get_download_status():
    """Return a snapshot of the most relevant in-flight download."""
    with queue_lock:
        return _snapshot_locked(_displayed_state_locked())


def get_download_status_for_album(album_id):
    """Return a snapshot of the in-flight download for ``album_id``, or None.

    Covers background download-client jobs that aren't the foreground state,
    so the SABnzbd queue can report their per-album progress.
    """
    with queue_lock:
        state = _active_states.get(album_id)
        if state is None:
            return None
        return _snapshot_locked(state)


def album_track_progress(album_id):
    """(finished, total) track counts for an in-flight album, or None.

    Cheap status tally for the SABnzbd queue poll — no track-list copy.
    """
    with queue_lock:
        state = _active_states.get(album_id)
        if state is None or not state.get("active"):
            return None
        tracks = state.get("tracks") or []
        finished = sum(
            1 for t in tracks
            if t.get("status") in ("done", "failed", "skipped")
        )
        return finished, len(tracks)


def skip_track(track_index):
    """Flag a track of the displayed download to be skipped.

    Targets the same state ``get_download_status`` shows, so the dashboard
    skip button acts on the download the user is looking at.

    Returns:
        None on success, or an ``(error_message, http_status)`` tuple.
    """
    with queue_lock:
        state = _displayed_state_locked()
        if not state["active"]:
            return ("No active download", 409)
        tracks = state.get("tracks", [])
        if track_index < 0 or track_index >= len(tracks):
            return ("Invalid track_index", 400)
        tracks[track_index]["skip"] = True
        return None


def is_album_active(album_id):
    """True if the album is currently being downloaded (any slot)."""
    with queue_lock:
        return album_id in _active_states


def _active_state_is_client(album_id):
    with queue_lock:
        state = _active_states.get(album_id)
        return bool(state and state.get("is_client"))


def any_download_active():
    with queue_lock:
        return (
            bool(download_process["active"])
            or _inline_downloads > 0
            or any(s.get("active") for s in _active_states.values())
        )


@contextlib.contextmanager
def inline_download():
    """Count a download that runs inside an HTTP request as active.

    The failed-tracks retry downloads in the request thread and takes no
    slot, so without this a VPN rotation or a restart would cut it off.
    Enter it *before* looking at ``vpn.rotating()``: a rotation that starts
    afterwards then sees the download and refuses, one that started before is
    seen by the caller, so the two can never both go ahead.
    """
    global _inline_downloads
    with queue_lock:
        _inline_downloads += 1
    try:
        yield
    finally:
        with queue_lock:
            _inline_downloads -= 1


def active_client_album_count():
    """Number of in-flight download-client album jobs."""
    with queue_lock:
        return sum(1 for s in _active_states.values() if s.get("is_client"))


def stop_download(clear_queue=True):
    """Signal every active download to stop and clear the queue.

    With ``clear_queue=False`` only the album the dashboard shows stops;
    concurrent Lidarr grabs keep running.
    """
    with queue_lock:
        if clear_queue:
            states = [download_process] + [
                s for s in _active_states.values() if s is not download_process
            ]
        else:
            states = [_displayed_state_locked()]
        for state in states:
            state["stop"] = True
            for track in state.get("tracks", []):
                if track.get("status") in (
                    "pending", "searching", "downloading", "verifying",
                ):
                    track["skip"] = True
        if clear_queue:
            models.clear_queue()


def _match_itunes_track(itunes_tracks, track):
    """Find the iTunes track dict matching a Lidarr/local track by number
    or, failing that, by normalized title."""
    track_num = track.get("trackNumber")
    if track_num is not None:
        for it in itunes_tracks:
            if it.get("trackNumber") == track_num:
                return it
    title = (track.get("title") or "").strip().lower()
    if title:
        for it in itunes_tracks:
            if (it.get("title") or "").strip().lower() == title:
                return it
    return None


def _resolve_track_artists(tracks, artist_name, album_title, source):
    """Resolve a per-track artist for each track, per ``search_artist_source``.

    Lidarr's track resource has no per-track artist field, so for
    compilation albums (Lidarr artist "Various Artists") the YouTube search
    otherwise has no real artist to search for. Depending on ``source``,
    resolve one via MusicBrainz and/or iTunes, in the configured order;
    sets ``track["artist"]`` when found.
    """
    if source == "album" or not tracks:
        return

    use_mb = source in ("mb_itunes", "itunes_mb", "mb")
    use_itunes = source in ("mb_itunes", "itunes_mb", "itunes")
    mb_first = source in ("mb_itunes", "mb")

    itunes_tracks = None

    def _try_itunes(track):
        nonlocal itunes_tracks
        if itunes_tracks is None:
            itunes_tracks = get_itunes_tracks(artist_name, album_title) or []
        match = _match_itunes_track(itunes_tracks, track)
        return (match or {}).get("artist")

    def _try_mb(track):
        return get_musicbrainz_recording_artist(track.get("foreignRecordingId"))

    for track in tracks:
        resolved = None
        if mb_first:
            if use_mb:
                resolved = _try_mb(track)
            if not resolved and use_itunes:
                resolved = _try_itunes(track)
        else:
            if use_itunes:
                resolved = _try_itunes(track)
            if not resolved and use_mb:
                resolved = _try_mb(track)
        if resolved:
            track["artist"] = resolved
            logger.info(
                "   Track artist resolved (%s): '%s' -> '%s'"
                " (album artist: '%s')",
                source, track.get("title", "?"), resolved, artist_name,
            )
        else:
            logger.info(
                "   Track artist not resolved (%s): '%s'"
                " -> keeping album artist '%s'",
                source, track.get("title", "?"), artist_name,
            )


def _log_album_error(album_id, album_title, artist_name, details):
    try:
        models.add_log(
            log_type="album_error",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details=details,
        )
    except Exception:
        logger.debug(
            "Could not log album error for %s", album_id, exc_info=True,
        )


def _is_multi_disc(album_tracks):
    discs = {_int_or(t.get("mediumNumber"), 1) for t in album_tracks or ()}
    return len(discs) > 1


def _track_number(track, album_tracks=(), fallback=0):
    """The number used for a track's file name and history row.

    trackNumber restarts on every disc, so on a multi-disc album the
    album-wide absoluteTrackNumber comes first: disc 1 #1 and disc 2 #1
    would otherwise both be ``01 - Title``. Tags keep the per-disc number
    plus a disc tag (metadata._disc_position).
    """
    keys = ("trackNumber", "absoluteTrackNumber")
    if _is_multi_disc(album_tracks):
        keys = keys[::-1]
    for key in keys:
        try:
            number = int(track.get(key))
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    for position, other in enumerate(album_tracks or ()):
        if other is track:
            return position + 1
    return fallback


def _int_or(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _album_position(track, album_tracks):
    ordered = sorted(
        album_tracks or (),
        key=lambda t: (
            _int_or(t.get("mediumNumber"), 1),
            _int_or(
                t.get("absoluteTrackNumber"),
                _int_or(t.get("trackNumber"), 0),
            ),
        ),
    )
    track_id = track.get("id")
    for index, other in enumerate(ordered):
        if other is track or (
            track_id is not None and other.get("id") == track_id
        ):
            return index + 1, len(ordered)
    return None, len(ordered)


def _hinted_ytmusic_album(album_id, artist_name):
    try:
        hint = models.get_album_source_hint(album_id)
    except Exception as exc:
        logger.debug("Album source hint lookup failed: %s", exc)
        return None
    if not hint:
        return None
    try:
        album = album_from_ytmusic_hint(
            hint["playlist_id"], hint.get("browse_id") or "", artist_name,
        )
    except Exception as exc:
        logger.debug("Hinted YT Music album failed: %s", exc)
        album = None
    if album:
        logger.info(
            "   Using the YT Music album picked in Explore: %s (%d tracks)",
            album["playlist_url"], len(album["entries"]),
        )
    else:
        logger.info(
            "   The YT Music album picked in Explore is unavailable;"
            " searching instead",
        )
    return album


def process_album_download(
    album_id, force=False, client_grab=False, state=None,
    ignore_backoff=False,
):
    """Download all tracks for an album and import into Lidarr.

    Args:
        album_id: Lidarr album ID to download.
        force: If True, re-download tracks that already exist.
        ignore_backoff: If True, attempt every missing track even if it is
            currently backing off after repeated failures. Set for albums
            the user queued by hand and for Lidarr download-client grabs,
            which are both explicit "do it now" requests.
        client_grab: Whether this is a Lidarr download-client grab (skip
            copy-to-library so Lidarr imports the files itself). The queue
            dispatcher decides this once and passes it through explicitly,
            so the routing can't race the in-memory job registry.
        state: Per-download state container. Defaults to the foreground
            ``download_process``; concurrent download-client jobs pass their
            own state so their progress doesn't collide.

    Returns:
        Dict with "success", "error", or "stopped" key. A user stop is
        reported as ``{"stopped": True}`` on every exit path so callers
        never mistake it for a failure.
    """
    if state is None:
        state = download_process
    ignore_backoff = bool(ignore_backoff or client_grab)
    with queue_lock:
        if state["active"] or album_id in _active_states:
            return {"error": "Busy"}
        state.update(_make_download_state())
        state["active"] = True
        state["album_id"] = album_id
        state["is_client"] = bool(client_grab)
        _active_states[album_id] = state
        _blocked_albums.discard(album_id)
        _stall_stopped_albums.discard(album_id)

    failed_tracks = []
    album = {}
    album_title = ""
    artist_name = ""
    album_path = ""
    cover_data = None
    lidarr_album_path = ""
    total_downloaded_size = 0
    album_mbid = ""
    run_start = time.time()

    try:
        album = lidarr_request(f"album/{album_id}")
        if "error" in album:
            logger.error(
                f"Error fetching album {album_id}: {album['error']}"
            )
            _log_album_error(
                album_id, "", "",
                f"Error fetching album from Lidarr: {album['error']}",
            )
            return album

        logutil.section(
            logger,
            "%s \u2014 %s",
            album.get("artist", {}).get("artistName", "Unknown"),
            album.get("title", "Unknown"),
            icon=logutil.ICON_ALBUM,
        )

        if not DOWNLOAD_DIR:
            logger.error(
                "DOWNLOAD_PATH is not set; cannot download. Set the"
                " DOWNLOAD_PATH env var / Download Path in settings."
            )
            _log_album_error(
                album_id, album.get("title", ""),
                album.get("artist", {}).get("artistName", ""),
                "DOWNLOAD_PATH is not set",
            )
            return {
                "error": (
                    "DOWNLOAD_PATH is not set. Configure the Download Path"
                    " (env DOWNLOAD_PATH) and restart."
                )
            }

        tracks = album.get("tracks", [])
        if not tracks:
            tracks_res = lidarr_request(f"track?albumId={album_id}")
            if isinstance(tracks_res, dict) and "error" in tracks_res:
                logger.warning(
                    "Lidarr track fetch for album %s failed: %s",
                    album_id, tracks_res["error"],
                )
            elif isinstance(tracks_res, list) and len(tracks_res) > 0:
                tracks = tracks_res

        if not tracks:
            logger.info(
                "No tracks from Lidarr for album %s, using iTunes fallback",
                album_id,
            )
            tracks = get_itunes_tracks(
                album["artist"]["artistName"], album["title"]
            )

        if not tracks:
            logger.error(
                "No tracklist available for album %s from Lidarr or iTunes",
                album_id,
            )
            _log_album_error(
                album_id, album.get("title", ""),
                album["artist"].get("artistName", ""),
                "No tracklist available (Lidarr and iTunes returned no tracks)",
            )
            return {"error": "No tracklist available for this album."}

        album["tracks"] = tracks

        artist_name = album["artist"]["artistName"]
        artist_id = album["artist"]["id"]
        artist_mbid = album["artist"].get("foreignArtistId", "")
        album_title = album["title"]
        release_year = str(album.get("releaseDate", ""))[:4]

        state["album_title"] = album_title
        state["artist_name"] = artist_name
        state["cover_url"] = next(
            (
                img["remoteUrl"]
                for img in album.get("images", [])
                if img.get("coverType") == "cover" and img.get("remoteUrl")
            ),
            "",
        )

        release_id = get_valid_release_id(album)
        if release_id == 0:
            logger.warning(
                "No valid release found for album %s (%s - %s); skipping. "
                "Lidarr returned no usable release id for this album.",
                album_id, artist_name, album_title,
            )
            _log_album_error(
                album_id, album_title, artist_name,
                "No valid releases found for this album",
            )
            return {"error": "No valid releases found for this album."}

        album_mbid = album.get("foreignAlbumId", "")

        # Prefer the artist folder name Lidarr actually uses (basename of
        # its artist.path) so chars like "/" survive as "+" instead of
        # being stripped — e.g. K/DA stays "K+DA" matching Lidarr and
        # avoids duplicate "KDA" folders.
        lidarr_artist_path_field = album["artist"].get("path", "") or ""
        lidarr_artist_folder = re.split(
            r"[/\\]", lidarr_artist_path_field.rstrip("/\\")
        )[-1]
        sanitized_artist = sanitize_filename(
            lidarr_artist_folder or artist_name
        )
        sanitized_album = sanitize_filename(album_title)

        artist_path = os.path.join(DOWNLOAD_DIR, sanitized_artist)
        if release_year:
            album_folder_name = f"{sanitized_album} ({release_year})"
        else:
            album_folder_name = sanitized_album
        album_path = os.path.join(artist_path, album_folder_name)

        cfg = load_config()
        deferred = (
            {} if (force or ignore_backoff)
            else _compute_deferred_tracks(album_id, tracks, cfg)
        )
        tracks_to_download = _filter_tracks(
            tracks, force, album_path, deferred,
        )
        dedupe_plan = _plan_dedupe(
            album_id, artist_name, album_title, tracks, tracks_to_download, cfg,
            force=force, client_grab=client_grab, deferred=deferred,
            album_path=album_path,
        )
        tracks_to_download = dedupe_plan.keep
        if dedupe_plan.acting and dedupe_plan.library_folder:
            return _finish_in_library(
                album_id, album_title, artist_name,
                dedupe_plan.library_folder, len(tracks_to_download),
            )

        if len(tracks_to_download) == 0:
            library_path = ""
            _log_nothing_to_download(
                album_id, album_title, artist_name, tracks, deferred,
                album_path,
            )
            if all(t.get("hasFile") for t in tracks):
                models.remove_missing_album(album_id)
            elif not client_grab:
                library_path = _import_leftover_files(
                    album_id, album_title, artist_name,
                    cfg.get("lidarr_path", ""), album_path, sanitized_artist,
                )
            if not client_grab:
                lidarr_request_with_retry(
                    "command",
                    data={"name": "RefreshArtist", "artistId": artist_id},
                )
            skip_path = library_path or (
                album_path if _dir_has_audio(album_path) else ""
            )
            if client_grab and not skip_path:
                skip_path = _grab_library_folder(
                    album_id, album_title, artist_name, tracks, cfg,
                )
            return {
                "success": True,
                "message": "Skipped",
                "album_path": skip_path,
            }

        # A pre-existing artist folder (e.g. created by Lidarr/root) can
        # block creating the new album subfolder. Best-effort relax it to
        # group-writable first (no-op unless we own it). (Issue #66.)
        if os.path.isdir(artist_path):
            relax_dir_permissions(artist_path)
        try:
            makedirs_safe(album_path, [DOWNLOAD_DIR])
        except BaseNotMountedError as exc:
            logger.error(
                "DOWNLOAD_PATH (%s) is not mounted inside the container: %s",
                DOWNLOAD_DIR, exc,
            )
            _log_album_error(
                album_id, album_title, artist_name,
                f"DOWNLOAD_PATH '{DOWNLOAD_DIR}' is not mounted: {exc}",
            )
            return {
                "error": (
                    f"DOWNLOAD_PATH '{DOWNLOAD_DIR}' is not mounted. "
                    "Add a volume mount in docker-compose.yml or correct the path in settings."
                )
            }
        except PermissionError as exc:
            puid = os.getenv("PUID", "?")
            logger.error(
                "Permission denied creating %s: %s. "
                "Ensure DOWNLOAD_PATH (%s) is owned by uid=%s "
                "(set PUID/PGID correctly and check host directory ownership).",
                album_path, exc, DOWNLOAD_DIR, puid,
            )
            _log_album_error(
                album_id, album_title, artist_name,
                f"Permission denied creating {album_path}: {exc}",
            )
            return {
                "error": (
                    f"Permission denied: cannot create {album_path}. "
                    f"{exc}"
                )
            }

        search_artist_source = cfg.get("search_artist_source", "album")
        _resolve_track_artists(
            dedupe_plan.download, artist_name, album_title,
            search_artist_source,
        )

        logger.info(f"   Fetching album cover: {artist_name} - {album_title}")
        cover_sources = [
            ("iTunes (Apple Music)", lambda: get_itunes_artwork(
                artist_name, album_title,
            )),
            ("Cover Art Archive", lambda: get_cover_art_archive_artwork(
                artist_name, album_title,
            )),
            ("Deezer", lambda: get_deezer_artwork(
                artist_name, album_title,
            )),
        ]
        if state.get("cover_url"):
            cover_sources.append((
                "Lidarr cover URL",
                lambda: get_artwork_from_url(
                    state["cover_url"],
                ),
            ))
        cover_data = None
        for source_name, fetcher in cover_sources:
            try:
                cover_data = fetcher()
            except Exception as exc:
                logger.debug(
                    "Cover source %s raised: %s", source_name, exc,
                )
                cover_data = None
            if cover_data:
                logger.info(
                    "   Album cover fetched from %s (%d KB)",
                    source_name, len(cover_data) // 1024,
                )
                break
            logger.info("   No album cover from %s", source_name)
        if not cover_data:
            logger.info("   No album cover found in any source")

        ytmusic_album = _hinted_ytmusic_album(album_id, artist_name)
        if ytmusic_album is None:
            try:
                ytmusic_album = find_album_on_ytmusic(artist_name, album_title)
            except Exception as exc:
                logger.debug("YT Music album discovery raised: %s", exc)
        state["ytmusic_album"] = ytmusic_album

        if cover_data and cfg.get("save_cover_art_file", True):
            _write_cover_art(
                cover_data, album_path, cfg.get("lidarr_path", "") or "",
                sanitized_artist, album_folder_name,
            )
        cover_url = state.get("cover_url", "")

        models.add_log(
            log_type="download_started",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details=(
                f"Starting download of {len(tracks_to_download)} track(s)"
            ),
        )
        _send_album_notification(
            log_type="download_started",
            title="Download Started",
            color=0x3498DB,
            artist_name=artist_name,
            album_title=album_title,
            album_mbid=album_mbid,
            cover_url=cover_url,
            fields=[
                {"name": "Tracks", "value": str(len(tracks_to_download)),
                 "inline": True},
            ],
            extra_md2_lines=[
                f"*Tracks:* {md2_escape(len(tracks_to_download))}",
            ],
            disable_notification=True,
        )

        logger.info(f"   Total tracks to download: {len(tracks_to_download)}")

        album_ctx = {
            "artist_name": artist_name,
            "album_title": album_title,
            "album_id": album_id,
            "album_mbid": album_mbid,
            "artist_mbid": artist_mbid,
            "cover_data": cover_data,
            "cover_url": state.get("cover_url", ""),
            "lidarr_album_path": lidarr_album_path,
            "ytmusic_album": ytmusic_album,
            "recording_ids": {
                (_track_number(t, tracks), t.get("title", "")):
                    str(t.get("foreignRecordingId") or "")
                for t in tracks
            },
        }
        run_tracks, reused = _apply_dedupe_reuse(
            dedupe_plan, tracks, album, album_path, album_ctx,
        )
        state["tracks"] = [
            {
                "track_title": t["title"],
                "track_number": _track_number(t, tracks, i + 1),
                "status": "pending",
                "youtube_url": "",
                "youtube_title": "",
                "progress_percent": "",
                "progress_speed": "",
                "error_message": "",
                "skip": False,
            }
            for i, t in enumerate(run_tracks)
        ]
        state["tracks"].extend(reused["states"])
        (
            failed_tracks, succeeded_tracks, total_downloaded_size,
            verify_stats,
        ) = _download_tracks(
            run_tracks, album_path, album, album_ctx, state,
        )
        copies = _copy_repeat_positions(
            dedupe_plan, tracks, album, album_path, album_ctx,
            succeeded_tracks, state,
        )
        succeeded_tracks.extend(reused["succeeded"] + copies["succeeded"])
        total_downloaded_size += reused["size"] + copies["size"]
        state["tracks"].extend(copies["states"])
        if reused["succeeded"] and isinstance(verify_stats, dict):
            # a reused file is as verified as the one it was copied from
            verify_stats["verified_count"] = (
                verify_stats.get("verified_count", 0)
                + len(reused["succeeded"])
            )
        if state.get("stop"):
            with queue_lock:  # stopped by the user: it must not come back
                _blocked_albums.discard(album_id)

        set_permissions(artist_path)

        # A user stop is reported as "stopped" — never success/failure — for
        # a client grab (so the wrapper drops the job; a 'Failed' slot would
        # be blocklisted by Lidarr) and whenever nothing finished, so a stop
        # before the first track completes can't fall through to the success
        # path and log a phantom "0 tracks" import. A manual/scheduler stop
        # with some tracks already done still falls through, so the finished
        # tracks are logged and imported (a partial download).
        if state.get("stop") and (client_grab or not succeeded_tracks):
            logger.info(
                "Download stopped by user; aborting album %s", album_id,
            )
            return {"stopped": True}

        if not succeeded_tracks and not failed_tracks:
            logger.info("   Every track was skipped; nothing to import")
            models.add_log(
                log_type="download_skipped",
                album_id=album_id,
                album_title=album_title,
                artist_name=artist_name,
                details="Every track was skipped",
            )
            return {"stopped": True}

        vpn.note_album_finished()  # tracks were attempted: this run used the IP
        result = _handle_post_download(
            failed_tracks, succeeded_tracks,
            tracks_to_download, album_id,
            album_title, artist_name, total_downloaded_size,
            verify_stats=verify_stats,
            album_mbid=album_mbid,
            cover_url=state.get("cover_url", ""),
            state=state,
        )
        if result is not None:
            return result

        if succeeded_tracks:
            _tag_artist_quietly(artist_id)

        # Lidarr-grabbed albums: leave files in the download folder and
        # let Lidarr's completed-download handling import them. Skip the
        # copy-to-library, RefreshArtist, rename and cleanup steps.
        if client_grab:
            logutil.milestone(
                logger,
                "Album complete: %s \u2014 %s (Lidarr will import)",
                artist_name, album_title, icon=logutil.ICON_DONE,
            )
            _log_import_result(
                failed_tracks, album_id, album_title, artist_name,
                total_downloaded_size,
                album_mbid=album_mbid,
                cover_url=state.get("cover_url", ""),
            )
            return {
                "success": True,
                "album_path": album_path,
                "total_size": total_downloaded_size,
            }

        config = load_config()
        lidarr_path = config.get("lidarr_path", "")
        import_path, lidarr_album_path, copy_succeeded = _copy_to_lidarr(
            lidarr_path, album_path, sanitized_artist,
            album_folder_name,
        )
        if copy_succeeded:
            # The download folder is deleted below; history must find the library copy.
            models.set_lidarr_album_path(album_id, run_start, lidarr_album_path)

        if succeeded_tracks and import_path:
            _ensure_artist_image(os.path.dirname(import_path), artist_name, album)

        logutil.milestone(
            logger,
            "Album complete: %s \u2014 %s",
            artist_name, album_title, icon=logutil.ICON_DONE,
        )

        if lidarr_album_path and not copy_succeeded:
            _log_failed_copy(
                album_id, album_title, artist_name, album_path, lidarr_album_path,
            )
        else:
            _log_import_result(
                failed_tracks, album_id, album_title, artist_name,
                total_downloaded_size,
                album_mbid=album_mbid,
                cover_url=state.get("cover_url", ""),
            )

        lidarr_request_with_retry(
            "command",
            data={"name": "RefreshArtist", "artistId": artist_id},
        )

        if config.get("lidarr_rename_after_import", False):
            logger.info(
                "   Triggering Lidarr RenameFiles for albumId=%s", album_id
            )
            lidarr_request_with_retry(
                "command",
                data={
                    "name": "RenameFiles",
                    "artistId": artist_id,
                    "albumIds": [album_id],
                },
            )

        if lidarr_path and copy_succeeded and os.path.exists(album_path):
            _remove_download_folder(album_path)

        return {"success": True, "album_path": lidarr_album_path or album_path}

    except Exception as e:
        if state.get("stop"):
            # A stop can surface as an exception from a torn-down download;
            # report the stop, not a failure (and skip the error alert).
            logger.info(
                "Download stopped by user during album %s", album_id,
            )
            return {"stopped": True}
        logger.error("Error during album download: %s", e, exc_info=True)
        _artist = state.get("artist_name", "Unknown")
        _album = state.get("album_title", "Unknown")
        _send_album_notification(
            log_type="album_error",
            title="Download Failed",
            color=0xE74C3C,
            artist_name=_artist,
            album_title=_album,
            album_mbid=album_mbid,
            cover_url=state.get("cover_url", ""),
            extra_md2_lines=[
                f"_Error:_ {md2_escape(str(e))}",
            ],
        )
        models.add_log(
            log_type="album_error",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details=f"Error: {e}",
        )
        return {"error": str(e)}
    finally:
        with queue_lock:
            state.update(_make_download_state())
            _active_states.pop(album_id, None)


_AUDIO_EXTS = (".mp3", ".m4a", ".opus", ".flac", ".aac", ".ogg")


def _dir_has_audio(path):
    """True if the directory exists and contains at least one audio file."""
    try:
        return any(
            f.lower().endswith(_AUDIO_EXTS) and not f.startswith("temp_")
            for f in os.listdir(path)
        )
    except OSError:
        return False


_TRACK_BACKOFF_MAX_SECONDS = 30 * 24 * 3600
_TRACK_BACKOFF_MAX_EXPONENT = 20


def _format_retry_eta(retry_at):
    """Human-readable wait until a deferred track is tried again."""
    if not retry_at:
        return "permanently (max retries reached)"
    remaining = max(retry_at - time.time(), 0)
    if remaining >= 86400:
        return f"~{remaining / 86400:.0f}d"
    return f"~{max(remaining / 3600, 1):.0f}h"


def _log_nothing_to_download(
    album_id, album_title, artist_name, tracks, deferred, album_path,
):
    """Explain why an album ended up with nothing to download.

    Without this the album silently reports "Skipped" and the user has no
    idea whether it is already complete or whether tracks are backing off.
    """
    if deferred:
        detail = ", ".join(
            f"'{title}' ({info['failures']}x, retry {_format_retry_eta(info['retry_at'])})"
            for title, info in list(deferred.items())[:5]
        )
        more = "" if len(deferred) <= 5 else f" (+{len(deferred) - 5} more)"
        logger.info(
            "Nothing to download for %s - %s: %d of %d track(s) keep failing "
            "and are backing off — %s%s. They will be retried automatically; "
            "use Add to Queue to try them now.",
            artist_name, album_title, len(deferred), len(tracks),
            detail, more,
        )
    else:
        already_have = sum(1 for t in tracks if t.get("hasFile", False))
        logger.info(
            "Nothing to download for %s - %s: %d track(s) considered, "
            "none need downloading (%d already marked hasFile in Lidarr, "
            "the rest already exist on disk under %s). If you expected a "
            "fresh download, the album is likely already complete in "
            "Lidarr, or leftover files from a previous run are present.",
            artist_name, album_title, len(tracks), already_have,
            album_path,
        )
    # The scheduler's retry cooldown keys off *any* download_logs row for
    # the album; without this the album would be re-queued every cycle.
    try:
        models.add_log(
            log_type="download_skipped",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details=(
                f"Nothing to download ({len(deferred)} track(s) backing off)"
                if deferred else "Nothing to download (album already complete)"
            ),
        )
    except Exception:
        logger.debug("Could not log skipped album %s", album_id, exc_info=True)


def _compute_deferred_tracks(album_id, tracks, cfg=None):
    """Tracks to skip this run because they keep failing (issue #90).

    A song that simply isn't on YouTube fails identically every time, yet
    the scheduler re-queues its album forever. Each consecutive failure
    doubles the wait before that track is tried again
    (``scheduler_retry_after_hours * 2^(k-1)``, capped at 30 days), so the
    futile work decays instead of repeating daily — while still retrying
    eventually, in case the track appears later. With ``max_track_retries``
    set, a track past that many consecutive failures is dropped for good.

    Returns ``{track_title: {"failures": int, "retry_at": float|None}}``;
    ``retry_at`` is None for tracks given up on permanently.
    """
    if cfg is None:
        cfg = load_config()
    if album_id is None or album_id < 0:
        return {}
    backoff_on = bool(cfg.get("track_retry_backoff", True))
    try:
        max_retries = int(cfg.get("max_track_retries", 0) or 0)
    except (TypeError, ValueError):
        max_retries = 0
    if not backoff_on and max_retries <= 0:
        return {}
    try:
        counts = models.get_track_failure_counts(album_id)
    except Exception:
        logger.debug(
            "Could not read track failure counts for album %s",
            album_id, exc_info=True,
        )
        return {}
    if not counts:
        return {}

    now = time.time()
    deferred = {}
    for track in tracks:
        title = track.get("title", "")
        info = counts.get(title)
        if not info:
            continue
        failures = info["failures"]
        retry_at = _track_retry_at(failures, info["last_failure"], cfg)
        if retry_at is None or now < retry_at:
            deferred[title] = {"failures": failures, "retry_at": retry_at}
    return deferred


def _track_retry_at(failures, last_failure, cfg):
    """When a failing track may be tried again (issue #90).

    Returns None when it is given up on (``max_track_retries`` reached),
    0.0 when backoff is off, else ``last_failure`` plus
    ``scheduler_retry_after_hours * 2^(failures-1)``, capped at 30 days.
    """
    try:
        max_retries = int(cfg.get("max_track_retries", 0) or 0)
    except (TypeError, ValueError):
        max_retries = 0
    if max_retries > 0 and failures >= max_retries:
        return None
    if not cfg.get("track_retry_backoff", True):
        return 0.0
    base = retry_cooldown_seconds(cfg) or 24 * 3600
    exponent = min(max(failures - 1, 0), _TRACK_BACKOFF_MAX_EXPONENT)
    wait = min(base * (2 ** exponent), _TRACK_BACKOFF_MAX_SECONDS)
    return last_failure + wait


def _filter_tracks(tracks, force, album_path, deferred=None):
    """Filter tracks that need downloading.

    ``deferred`` is an optional map from _compute_deferred_tracks of tracks
    that keep failing and are backing off this run; they count as "nothing
    to do" without any disk or network work.
    """
    audio_ext = load_config().get("audio_format", "mp3")
    tracks_to_download = []
    for t in tracks:
        if not force:
            if t.get("hasFile", False):
                continue
            if deferred and t.get("title", "") in deferred:
                continue
            track_num = _track_number(t, tracks)
            track_title = t["title"]
            sanitized_track = sanitize_filename(track_title)
            final_file = os.path.join(
                album_path, f"{track_num:02d} - {sanitized_track}.{audio_ext}"
            )
            if os.path.exists(final_file):
                continue
        tracks_to_download.append(t)
    return tracks_to_download


def _local_track_file(track, album_tracks, album_path):
    """The finished file of ``track`` in the download folder, or ``""``."""
    ext = load_config().get("audio_format", "mp3")
    path = os.path.join(
        album_path,
        f"{_track_number(track, album_tracks):02d} - "
        f"{sanitize_filename(track.get('title', ''))}.{ext}",
    )
    return path if os.path.isfile(path) else ""


def _finish_in_library(album_id, album_title, artist_name, folder, count):
    """End a Lidarr grab on the library folder that already holds every
    track it was missing (``dedupe_mode=reuse``): the job completes
    without downloading and Lidarr imports from there."""
    logger.info(
        "   Dedupe: %d missing track(s) of %s - %s are already verified in"
        " %s; finishing the Lidarr job without downloading",
        count, artist_name, album_title, folder,
    )
    try:
        models.add_log(
            log_type="download_skipped", album_id=album_id,
            album_title=album_title, artist_name=artist_name,
            details=(
                f"Already in the library ({count} track(s) verified);"
                " finished without downloading"
            ),
        )
    except Exception:
        logger.debug("Could not log album %s", album_id, exc_info=True)
    return {
        "success": True, "message": "Already in library",
        "album_path": folder, "total_size": dedupe.folder_size(folder),
    }


def _grab_library_folder(album_id, album_title, artist_name, tracks, cfg):
    """Where a Lidarr grab with nothing left to download can finish.

    The album is complete in Lidarr (every track ``hasFile``) and an earlier
    run of this app copied it to the library, so there is nothing in the job
    folder: without this the job fails with "No files available to import"
    and Lidarr blocklists the release. Only in ``dedupe_mode=reuse``;
    ``log`` records what would have happened. Returns ``""`` to fail as
    before.
    """
    mode = dedupe.mode_of(cfg)
    if mode == dedupe.MODE_OFF or not tracks:
        return ""
    if not all(t.get("hasFile") for t in tracks):
        return ""
    folder = dedupe.library_folder_with_audio(
        album_id, cfg.get("lidarr_path", "") or "",
    )
    if not folder:
        return ""
    if mode == dedupe.MODE_LOG:
        logger.info(
            "   Dedupe (log only): the Lidarr job for %s - %s would finish on"
            " %s instead of failing with 'No files available to import'",
            artist_name, album_title, folder,
        )
        return ""
    logger.info(
        "   Dedupe: %s - %s is complete in Lidarr and in %s; finishing the"
        " Lidarr job there", artist_name, album_title, folder,
    )
    return folder


def _plan_dedupe(
    album_id, artist_name, album_title, album_tracks, tracks_to_download,
    cfg, *, force, client_grab, deferred, album_path,
):
    """``dedupe.plan_album`` that can never stop an album from downloading:
    on any error the plan is "download everything", as before."""
    try:
        plan = dedupe.plan_album(
            album_id, album_tracks, tracks_to_download, cfg,
            force=force, client_grab=client_grab, deferred=deferred,
            local_file=lambda t: _local_track_file(t, album_tracks, album_path),
            library_root=cfg.get("lidarr_path", "") or "",
            download_dir=DOWNLOAD_DIR,
            audio_ext=cfg.get("audio_format", "mp3"),
            artist_name=artist_name, album_title=album_title,
        )
    except Exception:
        logger.warning(
            "Dedupe planning failed for album %s; downloading everything",
            album_id, exc_info=True,
        )
        plan = dedupe.Plan(
            download=list(tracks_to_download), keep=list(tracks_to_download),
        )
    dedupe.log_plan(plan, album_title)
    return plan


def _copy_track_for_album(
    track, source_path, source, *, album_tracks, album, album_path,
    album_ctx,
):
    """Write ``track`` into this album from an existing file of the same
    recording: copy, tag for this album, then the normal accept step (XML,
    extras, history row). Returns ``(succeeded_entry, size, state_entry)``,
    or ``None`` if anything fails (the track is then downloaded normally).
    """
    cfg = load_config()
    audio_ext = cfg.get("audio_format", "mp3")
    title = track.get("title", "")
    track_num = _track_number(track, album_tracks)
    sanitized = sanitize_filename(title)
    temp = os.path.join(album_path, f"temp_{track_num:02d}_reuse.{audio_ext}")
    track_state = {
        "track_title": title, "track_number": track_num, "status": "tagging",
        "youtube_url": source.get("youtube_url", ""),
        "youtube_title": source.get("youtube_title", ""),
        "progress_percent": "", "progress_speed": "", "error_message": "",
        "skip": False,
    }
    try:
        shutil.copyfile(source_path, temp)
        dedupe.strip_tags(temp)
        if tag_audio_file(temp, track, album, album_ctx["cover_data"]) is False:
            raise RuntimeError("could not tag the copy")
        duration = int((track.get("duration") or 0) / 1000)
        size, td_id = _accept_track_file(
            temp, track_num, sanitized,
            {
                "youtube_url": source.get("youtube_url", ""),
                "youtube_title": source.get("youtube_title", ""),
                "match_score": source.get("match_score", 0.0),
                "duration_seconds": duration,
                "source_format": "reused",
            },
            {
                "acoustid_fingerprint_id": source.get(
                    "acoustid_fingerprint_id", "",
                ),
                "acoustid_score": source.get("acoustid_score", 0.0),
                "acoustid_recording_id": source.get(
                    "acoustid_recording_id", "",
                ),
                "acoustid_recording_title": source.get(
                    "acoustid_recording_title", "",
                ),
            },
            track_state=track_state, track_title=title,
            album_path=album_path, album_ctx=album_ctx,
            track_artist=track.get("artist") or album_ctx["artist_name"],
            recording_id=dedupe.recording_key(track),
            reused_from=source.get("id") or 0,
        )
    except Exception as exc:
        logger.warning(
            "   Could not reuse the file of '%s' (%s); it will be downloaded"
            " instead", title, exc,
        )
        _cleanup_temp_files(os.path.splitext(temp)[0])
        return None
    entry = {
        "title": title, "track_num": track_num, "track_download_id": td_id,
        "youtube_url": source.get("youtube_url", ""),
        "youtube_title": source.get("youtube_title", ""),
    }
    return entry, size, track_state


def _apply_dedupe_reuse(plan, album_tracks, album, album_path, album_ctx):
    """Copy the tracks the plan found in other albums (``dedupe_mode=reuse``).

    Returns ``(tracks_still_to_download, result)``; a track whose copy
    fails stays in the list.
    """
    result = {"succeeded": [], "size": 0, "states": []}
    run_tracks = list(plan.download)
    for reuse in plan.reuse:
        done = _copy_track_for_album(
            reuse.track, reuse.path, reuse.source,
            album_tracks=album_tracks, album=album, album_path=album_path,
            album_ctx=album_ctx,
        )
        if done is None:
            run_tracks.append(reuse.track)
            continue
        entry, size, track_state = done
        result["succeeded"].append(entry)
        result["size"] += size
        track_state["status"] = "done"
        result["states"].append(track_state)
        logger.info(
            "   Reused '%s' from %s - %s (no download)",
            entry["title"], reuse.source.get("artist_name", ""),
            reuse.source.get("album_title", ""),
        )
    return run_tracks, result


def _copy_repeat_positions(
    plan, album_tracks, album, album_path, album_ctx, succeeded_tracks,
    state,
):
    """Write the other positions of a recording that repeats in this
    release (``dedupe_same_album=copy``) once the first one has its file."""
    result = {"succeeded": [], "size": 0, "states": []}
    if state.get("stop"):
        return result
    ids = {s["title"]: s.get("track_download_id") for s in succeeded_tracks}
    for track, leader, path in plan.repeats:
        source_path = path or _local_track_file(
            leader, album_tracks, album_path,
        )
        if not source_path:
            logger.debug(
                "   '%s' repeats '%s', which has no file yet; left for the"
                " next run", track.get("title", ""), leader.get("title", ""),
            )
            continue
        done = _copy_track_for_album(
            track, source_path,
            {"id": ids.get(leader.get("title", "")) or 0},
            album_tracks=album_tracks, album=album, album_path=album_path,
            album_ctx=album_ctx,
        )
        if done is None:
            continue
        entry, size, track_state = done
        result["succeeded"].append(entry)
        result["size"] += size
        track_state["status"] = "done"
        result["states"].append(track_state)
    return result


def _cleanup_temp_files(temp_file):
    """Remove temp download files for all common extensions."""
    for ext in [".mp3", ".opus", ".flac", ".aac", ".ogg", ".webm", ".m4a", ".part", ""]:
        tmp = temp_file + ext
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError as rm_err:
                logger.debug(
                    "Failed to remove temp file %s: %s", tmp, rm_err,
                )


def _cleanup_track_temp_files(album_path, track_num):
    prefix = f"temp_{track_num:02d}_"
    try:
        names = os.listdir(album_path)
    except OSError:
        return
    for name in names:
        if name.startswith(prefix):
            try:
                os.remove(os.path.join(album_path, name))
            except OSError as rm_err:
                logger.debug(
                    "Failed to remove temp file %s: %s", name, rm_err,
                )


_SKIP_JOIN_TIMEOUT = 120


def _download_candidate_threaded(
    candidate, attempt_temp, progress_hook, skip_check, track_state,
):
    """Download a candidate in a background thread with skip support.

    Returns:
        (dl_result, actual_file) on success, or None on skip/failure.
    """
    dl_result_box = [None]
    dl_error_box = [None]

    def _run_dl(cand=candidate, tmp=attempt_temp):
        try:
            dl_result_box[0] = download_youtube_candidate(
                cand, tmp,
                progress_hook=progress_hook,
                skip_check=skip_check,
            )
        except TrackSkippedException:
            dl_error_box[0] = "skipped"
        except Exception as exc:
            dl_error_box[0] = exc

    dl_thread = threading.Thread(
        target=contextvars.copy_context().run, args=(_run_dl,), daemon=True,
    )
    dl_thread.start()

    while dl_thread.is_alive():
        dl_thread.join(timeout=0.5)
        if dl_thread.is_alive() and skip_check():
            track_state["status"] = "skipped"
            dl_thread.join(timeout=_SKIP_JOIN_TIMEOUT)
            _cleanup_temp_files(attempt_temp)
            return None

    if dl_error_box[0] == "skipped":
        _cleanup_temp_files(attempt_temp)
        track_state["status"] = "skipped"
        return None

    if isinstance(dl_error_box[0], Exception):
        logger.warning(
            "Download exception for '%s': %s",
            candidate.get("title", ""), dl_error_box[0],
        )
        _cleanup_temp_files(attempt_temp)
        return None

    dl_result = dl_result_box[0]
    if dl_result is None:
        logger.warning(
            "Download returned None for '%s'",
            candidate.get("title", ""),
        )
        _cleanup_temp_files(attempt_temp)
        return None

    if dl_result.get("skipped"):
        _cleanup_temp_files(attempt_temp)
        track_state["status"] = "skipped"
        return None

    if not dl_result.get("success"):
        track_state["last_download_error"] = dl_result.get("error_message", "")
        if dl_result.get("ip_blocked"):
            track_state["ip_blocked"] = True
        if dl_result.get("postprocess_error"):
            track_state["postprocess_error"] = True
            track_state["error_message"] = dl_result.get("error_message", "")
        _cleanup_temp_files(attempt_temp)
        return None

    audio_ext = load_config().get("audio_format", "mp3")
    actual_file = attempt_temp + f".{audio_ext}"
    if not os.path.exists(actual_file):
        logger.warning(
            "Download reported success but file not found: %s",
            actual_file,
        )
        return None

    return dl_result, actual_file


def _build_candidate_attempt(
    candidate, outcome, expected_recording_id,
    fp_data=None, error_message="",
):
    """Build a candidate attempt dict for buffering."""
    fp = fp_data or {}
    return {
        "youtube_url": candidate.get("url", ""),
        "youtube_title": candidate.get("title", ""),
        "match_score": candidate.get("score", 0.0),
        "duration_seconds": candidate.get("duration", 0),
        "outcome": outcome,
        "acoustid_matched_id": fp.get(
            "acoustid_recording_id", "",
        ),
        "acoustid_matched_title": fp.get(
            "acoustid_recording_title", "",
        ),
        "acoustid_score": fp.get("acoustid_score", 0.0),
        "expected_recording_id": expected_recording_id or "",
        "error_message": error_message,
        "timestamp": time.time(),
    }


def _accept_track_file(
    src_file, track_num, sanitized_track, dl_result, fp_data,
    *, track_state, track_title, album_path, album_ctx,
    candidate_attempts=None, track_artist=None,
    recording_id="", reused_from=0,
):
    """Accept a downloaded file: XML metadata, move, record in DB.

    ``recording_id`` (the MusicBrainz recording Lidarr expects; by default
    looked up in ``album_ctx["recording_ids"]``) and ``reused_from`` (the
    history row a copied file came from) feed the "never fetch the same
    recording twice" lookup, see ``dedupe``.

    Returns:
        Tuple of (file_size_bytes, track_download_id or None).
    """
    cfg = load_config()
    recording_id = recording_id or album_ctx.get("recording_ids", {}).get(
        (track_num, track_title), "",
    )
    if cfg.get("xml_metadata_enabled", True):
        logger.info("Creating XML metadata file...")
        create_xml_metadata(
            album_path, album_ctx["artist_name"],
            album_ctx["album_title"], track_num, track_title,
            album_ctx["album_mbid"], album_ctx["artist_mbid"],
        )

    audio_ext = cfg.get("audio_format", "mp3")
    final_file = os.path.join(
        album_path,
        f"{track_num:02d} - {sanitized_track}.{audio_ext}",
    )
    try:
        file_size = os.path.getsize(src_file)
    except OSError:
        file_size = 0
    shutil.move(src_file, final_file)
    track_state["status"] = "done"

    apply_file_extras(
        final_file, cfg,
        artist=track_artist or album_ctx["artist_name"],
        title=track_title, album=album_ctx["album_title"],
        duration=dl_result.get("duration_seconds", 0),
    )

    try:
        track_download_id = models.add_track_download(
            album_id=album_ctx["album_id"],
            album_title=album_ctx["album_title"],
            artist_name=album_ctx["artist_name"],
            track_artist=track_artist or album_ctx["artist_name"],
            track_title=track_title,
            track_number=track_num, success=True,
            error_message="",
            youtube_url=dl_result.get("youtube_url", ""),
            youtube_title=dl_result.get("youtube_title", ""),
            match_score=dl_result.get("match_score", 0.0),
            duration_seconds=dl_result.get(
                "duration_seconds", 0,
            ),
            album_path=album_path,
            lidarr_album_path=album_ctx["lidarr_album_path"],
            cover_url=album_ctx["cover_url"],
            acoustid_fingerprint_id=fp_data.get(
                "acoustid_fingerprint_id", "",
            ),
            acoustid_score=fp_data.get("acoustid_score", 0.0),
            acoustid_recording_id=fp_data.get(
                "acoustid_recording_id", "",
            ),
            acoustid_recording_title=fp_data.get(
                "acoustid_recording_title", "",
            ),
            source_format=dl_result.get("source_format", ""),
            recording_id=recording_id, file_path=final_file,
            file_size=file_size, reused_from=reused_from,
        )
    except Exception:
        logger.error(
            "Failed to record track download for '%s' (album %d)",
            track_title, album_ctx["album_id"], exc_info=True,
        )
        return file_size, None

    if candidate_attempts and track_download_id is not None:
        try:
            models.flush_candidate_attempts(
                track_download_id, candidate_attempts,
            )
        except Exception:
            logger.error(
                "Failed to flush candidate attempts for '%s'"
                " (track_download_id %d)",
                track_title, track_download_id, exc_info=True,
            )

    return file_size, track_download_id


def _record_track_failure(
    fail_reason, track_state, track_title, track_num,
    *, album_path, album_ctx, failed_tracks, _results_lock,
    candidate_attempts=None, track_artist=None,
):
    """Record a track failure in state, failed_tracks list, and DB."""
    track_state["status"] = "failed"
    track_state["error_message"] = fail_reason
    track_download_id = None
    with _results_lock:
        failed_tracks.append({
            "title": track_title,
            "reason": fail_reason,
            "track_num": track_num,
            "track_download_id": track_download_id,
        })
    try:
        track_download_id = models.add_track_download(
            album_id=album_ctx["album_id"],
            album_title=album_ctx["album_title"],
            artist_name=album_ctx["artist_name"],
            track_artist=track_artist or album_ctx["artist_name"],
            track_title=track_title,
            track_number=track_num, success=False,
            error_message=fail_reason,
            youtube_url="", youtube_title="",
            match_score=0.0, duration_seconds=0,
            album_path=album_path,
            lidarr_album_path=album_ctx["lidarr_album_path"],
            cover_url=album_ctx["cover_url"],
        )
    except Exception:
        logger.error(
            "Failed to record track download for '%s' (album %d)",
            track_title, album_ctx["album_id"], exc_info=True,
        )
        return

    if candidate_attempts and track_download_id is not None:
        try:
            models.flush_candidate_attempts(
                track_download_id, candidate_attempts,
            )
        except Exception:
            logger.error(
                "Failed to flush candidate attempts for '%s'"
                " (track_download_id %d)",
                track_title, track_download_id, exc_info=True,
            )

    with _results_lock:
        for entry in failed_tracks:
            if (
                entry["track_num"] == track_num
                and entry["track_download_id"] is None
            ):
                entry["track_download_id"] = track_download_id
                break


def _download_tracks(
    tracks_to_download, album_path, album, album_ctx, state=None,
):
    """Download each track, tag, and create XML metadata.

    Uses a ThreadPoolExecutor with ``concurrent_tracks`` workers so
    multiple tracks download in parallel.

    Args:
        tracks_to_download: List of track dicts to download.
        album_path: Local directory for downloaded files.
        album: Full album data dict from Lidarr.
        album_ctx: Dict with keys: artist_name, album_title, album_id,
            album_mbid, artist_mbid, cover_data, cover_url,
            lidarr_album_path.
        state: Per-download state container holding the live track list and
            stop flag (the foreground ``download_process`` or a concurrent
            client job's own state).

    Returns:
        Tuple of (failed_tracks list, total_downloaded_size int).
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    if state is None:
        state = download_process
    artist_name = album_ctx["artist_name"]
    album_title = album_ctx["album_title"]
    album_id = album_ctx["album_id"]
    cover_data = album_ctx["cover_data"]

    failed_tracks = []
    succeeded_tracks = []
    total_downloaded_size = 0
    verify_stats = _new_verify_stats()
    _results_lock = threading.Lock()

    config = load_config()
    concurrent_tracks = max(
        1, min(5, config.get("concurrent_tracks", 2)),
    )
    # With a VPN that gets a new IP after a block, a track that fails while
    # YouTube is refusing requests failed because of the IP, not the track:
    # it is tagged so it does not count toward its retry backoff, and the
    # tracks not yet started wait for the new IP instead of failing the same
    # way. Without one nothing changes.
    rotates_on_block = vpn.rotates_on_block(config)
    blocked_run = threading.Event()

    def _label_block(fail_reason, blocks_before):
        if (
            not rotates_on_block
            or vpn.blocks_seen() <= blocks_before
            or fail_reason.startswith(
                (models.HOST_FAILURE_PREFIX, models.DISK_FULL_PREFIX)
            )
        ):
            return fail_reason
        if not blocked_run.is_set():
            blocked_run.set()
            if not state.get("is_client"):  # Lidarr retries its own grabs
                with queue_lock:
                    _blocked_albums.add(album_id)
            logger.warning(
                "   YouTube blocked this IP: the tracks not started yet wait"
                " for the VPN to get a new one",
            )
        return f"{models.BLOCKED_PREFIX}: {fail_reason}"

    def _process_single_track(idx, track):
        label = f"{_track_number(track, album.get('tracks'), idx + 1):02d}"
        with logutil.track_label(label):
            _process_track_body(idx, track)

    def _process_track_body(idx, track):
        nonlocal total_downloaded_size

        track_state = state["tracks"][idx]
        state["current_track_index"] = idx
        track_title = track.get("title", f"Track {idx + 1}")
        track_num = _track_number(track, album.get("tracks"), idx + 1)
        track_duration_ms = track.get("duration")
        expected_recording_id = track.get("foreignRecordingId")
        track_artist = track.get("artist") or artist_name
        sanitized_track = sanitize_filename(track_title)

        def _skip_check():
            return (
                track_state.get("skip")
                or state.get("stop")
            )

        if _skip_check():
            track_state["status"] = "skipped"
            return
        if blocked_run.is_set():
            track_state["status"] = "skipped"
            return
        blocks_before = vpn.blocks_seen()

        progress_hook = _make_progress_hook(idx, state)
        track_state["status"] = "searching"

        try:
            banned_url_set = models.get_banned_urls_for_track(
                album_id, track_title,
            )
        except Exception:
            logger.warning(
                "Failed to fetch banned URLs for track '%s',"
                " proceeding without ban filter",
                track_title, exc_info=True,
            )
            banned_url_set = set()

        # Map directly to a discovered album entry to stay inside the
        # artist's official catalogue (avoids high-view non-canonical
        # uploads).
        ytm_album = album_ctx.get("ytmusic_album")
        album_candidate = None
        if ytm_album:
            album_position, album_total = _album_position(
                track, album.get("tracks"),
            )
            album_candidate = match_album_track(
                ytm_album.get("entries", []),
                track_title,
                track_duration_ms,
                position=album_position,
                total_tracks=album_total,
            )
            banned_ids = {
                _extract_video_id(u) or u for u in banned_url_set
            }
            if album_candidate and (
                _extract_video_id(album_candidate.get("url"))
                or album_candidate.get("url")
            ) in banned_ids:
                logger.info(
                    "   Album-playlist match for '%s' is banned, falling"
                    " back to search", track_title,
                )
                album_candidate = None

        base_query = f"{track_artist} {track_title} official audio"
        searched = [False]

        def _search_candidates():
            searched[0] = True
            logger.info(
                "   Per-track search query for '%s': \"%s\""
                " (track_artist='%s')",
                track_title, base_query, track_artist,
            )
            return search_youtube_candidates(
                base_query,
                track_title, track_duration_ms,
                skip_check=_skip_check, banned_urls=banned_url_set,
            )

        if album_candidate:
            if album_candidate.get("matched_by") == "position":
                logger.info(
                    "   Album-first match by position: '%s' (#%d of %d,"
                    " same duration) from official playlist %s",
                    album_candidate["title"], album_position, album_total,
                    ytm_album.get("playlist_url", ""),
                )
            else:
                logger.info(
                    "   Album-first match: '%s' from official playlist %s",
                    album_candidate["title"],
                    ytm_album.get("playlist_url", ""),
                )
                # Coming from the artist's official YT Music album playlist,
                # the song mapping is already canonical. AcoustID's job here
                # is only to catch wrong/garbage uploads, so a recording-id
                # mismatch (same song, different MusicBrainz recording) must
                # not reject it. (Issue #58.)
                album_candidate["from_official_album"] = True
            candidates = [album_candidate]
        else:
            if ytm_album:
                logger.info(
                    "   No album-playlist match for '%s';"
                    " falling back to per-track search", track_title,
                )
            candidates = _search_candidates()

        def _extend_with_search():
            if searched[0] or _skip_check():
                return False
            logger.info(
                "   Album-playlist track for '%s' was not usable;"
                " searching YouTube for another upload", track_title,
            )
            tried = {
                _extract_video_id(c.get("url")) or c.get("url")
                for c in candidates
            }
            extra = [
                c for c in _search_candidates()
                if (_extract_video_id(c.get("url")) or c.get("url"))
                not in tried
            ]
            candidates.extend(extra)
            return bool(extra)

        def _iter_candidates():
            position = 0
            while True:
                if position >= len(candidates):
                    if not _extend_with_search():
                        return
                    continue
                yield position, candidates[position]
                position += 1

        if not candidates:
            if _skip_check():
                track_state["status"] = "skipped"
                return
            _record_track_failure(
                _label_block(
                    "No suitable YouTube match found"
                    " (filtered by duration/forbidden words)",
                    blocks_before,
                ),
                track_state, track_title, track_num,
                album_path=album_path, album_ctx=album_ctx,
                failed_tracks=failed_tracks,
                _results_lock=_results_lock,
                track_artist=track_artist,
            )
            return

        cfg_loop = load_config()
        # load_config() already validates and clamps min_match_score; this
        # just guards against tests/callers that bypass it.
        try:
            min_match_score = float(cfg_loop.get("min_match_score", MIN_MATCH_SCORE_DEFAULT))
        except (TypeError, ValueError):
            min_match_score = MIN_MATCH_SCORE_DEFAULT
        will_verify = bool(
            cfg_loop.get("acoustid_enabled", True)
            and cfg_loop.get("acoustid_api_key", "")
            and expected_recording_id
        )
        # Reason verification is unavailable, used in rejection messages so
        # users can tell why the score gate is being enforced.
        if not will_verify:
            if not cfg_loop.get("acoustid_enabled", True):
                no_verify_reason = "AcoustID disabled"
            elif not cfg_loop.get("acoustid_api_key", ""):
                no_verify_reason = "AcoustID API key not set"
            elif not expected_recording_id:
                no_verify_reason = "no MusicBrainz recording id"
            else:
                no_verify_reason = "verification unavailable"
        else:
            no_verify_reason = ""

        best_unverified_candidate = None
        accepted = False
        any_downloaded = False
        any_low_score_skipped = False
        candidate_attempts_buf = []

        held_unverified = None

        def _drop_held_unverified():
            nonlocal held_unverified
            if held_unverified:
                _cleanup_temp_files(held_unverified[2])
            held_unverified = None

        for ci, candidate in _iter_candidates():
            if _skip_check():
                _drop_held_unverified()
                track_state["status"] = "skipped"
                return

            if (
                not will_verify
                and candidate.get("score", 0.0) < min_match_score
            ):
                candidate_attempts_buf.append(
                    _build_candidate_attempt(
                        candidate,
                        CandidateOutcome.REJECTED_LOW_SCORE,
                        expected_recording_id,
                        error_message=(
                            f"score {candidate.get('score', 0.0):.2f}"
                            f" < min_match_score {min_match_score:.2f}"
                            f" ({no_verify_reason})"
                        ),
                    )
                )
                logger.info(
                    "   Rejected '%s' for '%s': score %.2f < min %.2f (%s)",
                    candidate.get("title", ""), track_title,
                    candidate.get("score", 0.0), min_match_score,
                    no_verify_reason,
                )
                any_low_score_skipped = True
                continue

            track_state["status"] = "downloading"
            attempt_temp = os.path.join(
                album_path,
                f"temp_{track_num:02d}_{uuid.uuid4().hex[:8]}",
            )

            dl_out = _download_candidate_threaded(
                candidate, attempt_temp, progress_hook,
                _skip_check, track_state,
            )
            if dl_out is None:
                candidate_attempts_buf.append(
                    _build_candidate_attempt(
                        candidate,
                        CandidateOutcome.DOWNLOAD_FAILED,
                        expected_recording_id,
                        error_message=(
                            track_state.get("error_message")
                            or track_state.get("last_download_error", "")
                        ),
                    )
                )
                if track_state["status"] == "skipped":
                    _drop_held_unverified()
                    return
                if track_state.get("ip_blocked"):
                    logger.warning(
                        "   Aborting remaining candidates for '%s': YouTube is"
                        " refusing this IP", track_title,
                    )
                    break
                if track_state.get("postprocess_error"):
                    logger.error(
                        "   Aborting remaining candidates for '%s': %s",
                        track_title,
                        track_state.get("error_message", ""),
                    )
                    break
                continue
            dl_result, actual_file = dl_out

            any_downloaded = True
            track_state["status"] = "tagging"
            track_state["youtube_url"] = dl_result.get(
                "youtube_url", "",
            )
            track_state["youtube_title"] = dl_result.get(
                "youtube_title", "",
            )
            tag_audio_file(actual_file, track, album, cover_data)

            cfg = load_config()
            should_verify = (
                cfg.get("acoustid_enabled", True)
                and cfg.get("acoustid_api_key", "")
                and expected_recording_id
            )

            fp_data = {}

            if should_verify:
                track_state["status"] = "verifying"
                vresult = verify_fingerprint(
                    actual_file,
                    expected_recording_id,
                    cfg["acoustid_api_key"],
                    expected_release_group_id=album_ctx.get("album_mbid"),
                    accept_score_threshold=cfg.get(
                        "acoustid_accept_score", 0.98,
                    ),
                )

                if vresult is None:
                    pass
                elif vresult["status"] == "verified":
                    fp_data = vresult["fp_data"]
                    candidate_attempts_buf.append(
                        _build_candidate_attempt(
                            candidate,
                            CandidateOutcome.VERIFIED,
                            expected_recording_id,
                            fp_data=fp_data,
                        )
                    )
                    with _results_lock:
                        verify_stats["verified_count"] += 1
                        verify_stats[
                            "accepted_acoustid_scores"
                        ].append(
                            float(fp_data.get("acoustid_score", 0.0))
                        )
                elif (
                    vresult["status"] == "mismatch"
                    and candidate.get("from_official_album")
                ):
                    # Official album-playlist track: keep it despite the
                    # recording-id mismatch, recording the fingerprint as
                    # metadata. (Issue #58.)
                    fp_data = vresult["fp_data"]
                    candidate_attempts_buf.append(
                        _build_candidate_attempt(
                            candidate,
                            CandidateOutcome.ACCEPTED_NO_VERIFY,
                            expected_recording_id,
                            fp_data=fp_data,
                        )
                    )
                    logger.info(
                        "   AcoustID recording-id mismatch for '%s' accepted"
                        " (official album playlist, score=%.2f)",
                        track_title,
                        fp_data.get("acoustid_score", 0.0),
                    )
                elif vresult["status"] == "mismatch":
                    mismatch_fp = vresult["fp_data"]
                    with _results_lock:
                        verify_stats["mismatch_count"] += 1
                        mismatch_score = float(
                            mismatch_fp.get("acoustid_score", 0.0)
                        )
                        if (
                            mismatch_score
                            > verify_stats["best_rejected_score"]
                        ):
                            verify_stats[
                                "best_rejected_score"
                            ] = mismatch_score
                    mismatch_attempt = _build_candidate_attempt(
                        candidate,
                        CandidateOutcome.MISMATCH,
                        expected_recording_id,
                        fp_data=mismatch_fp,
                    )
                    mismatch_attempt["acoustid_matched_id"] = (
                        vresult.get("matched_id", "")
                    )
                    candidate_attempts_buf.append(
                        mismatch_attempt,
                    )
                    remaining = len(candidates) - ci - 1
                    if remaining > 0:
                        next_msg = (
                            f"Trying next candidate"
                            f" ({ci + 2}/{len(candidates)})."
                        )
                    elif not searched[0]:
                        next_msg = "Searching YouTube for alternatives."
                    else:
                        next_msg = "No more candidates."
                    logger.info(
                        "   AcoustID verification failed for"
                        " '%s': expected=%s, got=%s"
                        " (score=%.2f). %s",
                        track_title,
                        expected_recording_id,
                        vresult["matched_id"],
                        mismatch_fp.get(
                            "acoustid_score", 0,
                        ),
                        next_msg,
                    )
                    _cleanup_temp_files(attempt_temp)
                    try:
                        models.add_banned_url(
                            youtube_url=candidate["url"],
                            youtube_title=candidate["title"],
                            album_id=album_id,
                            album_title=album_title,
                            artist_name=artist_name,
                            track_title=track_title,
                            track_number=track_num,
                        )
                    except Exception:
                        logger.warning(
                            "Failed to ban URL %s",
                            candidate["url"],
                            exc_info=True,
                        )
                    track_state["youtube_url"] = ""
                    track_state["youtube_title"] = ""
                    continue
                elif (
                    vresult["status"] == "unverified"
                    and candidate.get("from_official_album")
                ):
                    candidate_attempts_buf.append(
                        _build_candidate_attempt(
                            candidate,
                            CandidateOutcome.ACCEPTED_NO_VERIFY,
                            expected_recording_id,
                        )
                    )
                    logger.info(
                        "   AcoustID has no data for '%s'; kept (official"
                        " album playlist)", track_title,
                    )
                elif vresult["status"] == "unverified":
                    candidate_attempts_buf.append(
                        _build_candidate_attempt(
                            candidate,
                            CandidateOutcome.UNVERIFIED,
                            expected_recording_id,
                        )
                    )
                    logger.debug(
                        "AcoustID returned no data for '%s'"
                        " candidate '%s'",
                        track_title, candidate["title"],
                    )
                    if best_unverified_candidate is None:
                        best_unverified_candidate = candidate
                        held_unverified = (
                            actual_file, dl_result, attempt_temp,
                        )
                    else:
                        _cleanup_temp_files(attempt_temp)
                    continue
            else:
                if cfg.get("acoustid_enabled", True):
                    api_key = cfg.get("acoustid_api_key", "")
                    if api_key:
                        track_state["status"] = "fingerprinting"
                        fp_result = fingerprint_track(
                            actual_file, api_key,
                        )
                        if fp_result:
                            fp_data = fp_result
                candidate_attempts_buf.append(
                    _build_candidate_attempt(
                        candidate,
                        CandidateOutcome.ACCEPTED_NO_VERIFY,
                        expected_recording_id,
                        fp_data=fp_data,
                    )
                )

            _drop_held_unverified()
            file_size, td_id = _accept_track_file(
                actual_file, track_num, sanitized_track,
                dl_result, fp_data,
                track_state=track_state,
                track_title=track_title,
                album_path=album_path,
                album_ctx=album_ctx,
                candidate_attempts=candidate_attempts_buf,
                track_artist=track_artist,
            )
            with _results_lock:
                total_downloaded_size += file_size
                succeeded_tracks.append({
                    "title": track_title,
                    "track_num": track_num,
                    "track_download_id": td_id,
                    "youtube_url": dl_result.get("youtube_url", ""),
                    "youtube_title": dl_result.get(
                        "youtube_title", ""
                    ),
                })
            accepted = True
            break

        low_score_fallback = False
        # Note: best_unverified_candidate is only ever assigned in the
        # AcoustID "unverified" branch (where no fingerprint match exists).
        # Mismatched candidates are banned via add_banned_url and never
        # become the fallback, so removing the old all_unverified gate is
        # safe — a known-bad URL cannot reach this path.
        if not accepted:
            if (
                best_unverified_candidate is not None
                and best_unverified_candidate.get("score", 0.0)
                < min_match_score
            ):
                candidate_attempts_buf.append(
                    _build_candidate_attempt(
                        best_unverified_candidate,
                        CandidateOutcome.REJECTED_LOW_SCORE,
                        expected_recording_id,
                        error_message=(
                            f"fallback score"
                            f" {best_unverified_candidate.get('score', 0.0):.2f}"
                            f" < min_match_score {min_match_score:.2f}"
                        ),
                    )
                )
                logger.info(
                    "   Skipping unverified fallback for '%s':"
                    " best score %.2f < min %.2f",
                    track_title,
                    best_unverified_candidate.get("score", 0.0),
                    min_match_score,
                )
                low_score_fallback = True
                best_unverified_candidate = None
                _drop_held_unverified()
            if best_unverified_candidate:
                if held_unverified and os.path.exists(held_unverified[0]):
                    fb_file, fb_result, fallback_temp = held_unverified
                    held_unverified = None
                    logger.info(
                        "   Keeping unverified '%s' for '%s' (no verified"
                        " match among %d candidates)",
                        best_unverified_candidate["title"], track_title,
                        len(candidates),
                    )
                else:
                    _drop_held_unverified()
                    track_state["status"] = "downloading"
                    fallback_temp = os.path.join(
                        album_path,
                        f"temp_{track_num:02d}"
                        f"_{uuid.uuid4().hex[:8]}",
                    )
                    fb_result = download_youtube_candidate(
                        best_unverified_candidate, fallback_temp,
                        progress_hook=progress_hook,
                        skip_check=_skip_check,
                    )
                    if fb_result.get("skipped"):
                        _cleanup_temp_files(fallback_temp)
                        track_state["status"] = "skipped"
                        return
                    fb_file = fallback_temp + f".{load_config().get('audio_format', 'mp3')}"
                if (
                    fb_result.get("success")
                    and os.path.exists(fb_file)
                ):
                    candidate_attempts_buf.append(
                        _build_candidate_attempt(
                            best_unverified_candidate,
                            CandidateOutcome
                            .ACCEPTED_UNVERIFIED_FALLBACK,
                            expected_recording_id,
                        )
                    )
                    track_state["status"] = "tagging"
                    track_state["youtube_url"] = fb_result.get(
                        "youtube_url", "",
                    )
                    track_state["youtube_title"] = fb_result.get(
                        "youtube_title", "",
                    )
                    tag_audio_file(fb_file, track, album, cover_data)
                    file_size, td_id = _accept_track_file(
                        fb_file, track_num, sanitized_track,
                        fb_result, {},
                        track_state=track_state,
                        track_title=track_title,
                        album_path=album_path,
                        album_ctx=album_ctx,
                        candidate_attempts=(
                            candidate_attempts_buf
                        ),
                        track_artist=track_artist,
                    )
                    with _results_lock:
                        total_downloaded_size += file_size
                        succeeded_tracks.append({
                            "title": track_title,
                            "track_num": track_num,
                            "track_download_id": td_id,
                            "youtube_url": fb_result.get(
                                "youtube_url", ""
                            ),
                            "youtube_title": fb_result.get(
                                "youtube_title", ""
                            ),
                        })
                    return
                else:
                    candidate_attempts_buf.append(
                        _build_candidate_attempt(
                            best_unverified_candidate,
                            CandidateOutcome.DOWNLOAD_FAILED,
                            expected_recording_id,
                            error_message=fb_result.get(
                                "error_message",
                                "file not found",
                            ),
                        )
                    )
                    logger.warning(
                        "Fallback re-download of '%s' failed"
                        " for '%s': %s",
                        best_unverified_candidate["title"],
                        track_title,
                        fb_result.get(
                            "error_message", "file not found",
                        ),
                    )
                    _cleanup_temp_files(fallback_temp)

            if track_state.get("postprocess_error"):
                fail_reason = track_state.get("error_message") or ""
                if not fail_reason.startswith(models.HOST_FAILURE_PREFIX):
                    fail_reason = (
                        "Audio postprocessing failed (local ffmpeg error)"
                        + (f": {fail_reason}" if fail_reason else "")
                    )
            elif low_score_fallback:
                fail_reason = (
                    f"Unverified fallback below"
                    f" min_match_score={min_match_score:.2f}"
                    f" (tried {len(candidates)} candidates)"
                )
            elif any_low_score_skipped and not any_downloaded:
                fail_reason = (
                    f"No candidate met min_match_score={min_match_score:.2f}"
                    f" ({no_verify_reason};"
                    f" tried {len(candidates)} candidates)"
                )
            elif not any_downloaded:
                fail_reason = (
                    "All candidate downloads failed"
                    f" (tried {len(candidates)} candidates)"
                )
                last_error = track_state.get("last_download_error")
                if last_error:
                    fail_reason += f": {last_error}"
            else:
                fail_reason = (
                    "AcoustID verification failed: no"
                    " candidate matched expected recording"
                    f" {expected_recording_id}"
                    f" (tried {len(candidates)} candidates)"
                )
            last_error = track_state.get("last_download_error") or ""
            if "no space left" in last_error.lower():
                fail_reason = f"{models.DISK_FULL_PREFIX}: {fail_reason}"
                _pause_queue_for_full_disk(album_ctx)
            fail_reason = _label_block(fail_reason, blocks_before)
            _record_track_failure(
                fail_reason,
                track_state, track_title, track_num,
                album_path=album_path, album_ctx=album_ctx,
                failed_tracks=failed_tracks,
                _results_lock=_results_lock,
                candidate_attempts=candidate_attempts_buf,
                track_artist=track_artist,
            )

    with ThreadPoolExecutor(max_workers=concurrent_tracks) as executor:
        futures = {
            executor.submit(_process_single_track, idx, track): idx
            for idx, track in enumerate(tracks_to_download)
        }
        for future in as_completed(futures):
            if state["stop"]:
                logger.warning("Download stopped by user")
                break
            try:
                future.result()
            except Exception as e:
                logger.warning("Track worker exception: %s", e, exc_info=True)
                idx = futures[future]
                track = tracks_to_download[idx]
                track_num = _track_number(track, album.get("tracks"), idx + 1)
                _cleanup_track_temp_files(album_path, track_num)
                _record_track_failure(
                    f"Internal error: {e}",
                    state["tracks"][idx],
                    track.get("title", f"Track {idx + 1}"),
                    track_num,
                    album_path=album_path, album_ctx=album_ctx,
                    failed_tracks=failed_tracks,
                    _results_lock=_results_lock,
                    track_artist=track.get("artist") or artist_name,
                )

    return (
        failed_tracks, succeeded_tracks, total_downloaded_size,
        verify_stats,
    )


def _format_failed_tracks_field(failed_tracks, *, limit=1024):
    """Format failed tracks with their reasons for an embed field.

    Each entry shows ``• <title> — <reason>``. Truncates to ``limit``
    characters so we never exceed Discord's per-field cap.
    """
    lines = []
    for ft in failed_tracks:
        reason = ft.get("reason", "") or "unknown error"
        lines.append(f"• {ft['title']} — {reason}")
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _format_failed_tracks_md2(failed_tracks):
    """MarkdownV2-escaped failed-track lines for the Telegram body."""
    lines = []
    for ft in failed_tracks:
        reason = ft.get("reason", "") or "unknown error"
        lines.append(
            f"• *{md2_escape(ft['title'])}* — "
            f"_{md2_escape(reason)}_"
        )
    return lines


def _tag_artist_quietly(artist_id):
    try:
        tag_artist(artist_id)
    except Exception as e:
        logger.warning("Lidarr tag step failed: %s", e)


def _format_youtube_links_field(succeeded_tracks, *, limit=1024):
    """Plain-text YouTube links for a Discord embed field.

    Each line shows ``• <youtube title> — <url>``. Tracks without a URL
    are skipped. Truncates to ``limit`` characters.
    """
    lines = []
    for st in succeeded_tracks:
        url = st.get("youtube_url", "")
        if not url:
            continue
        label = (
            st.get("youtube_title")
            or st.get("title")
            or url
        )
        lines.append(f"• {label} — {url}")
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _format_youtube_links_md2(succeeded_tracks):
    """MarkdownV2 lines of clickable YouTube links for Telegram.

    Each line renders the YouTube video title as the link label, with
    the underlying href pointing at the actual YouTube URL. Tracks
    without a URL are skipped.
    """
    lines = []
    for st in succeeded_tracks:
        url = st.get("youtube_url", "")
        if not url:
            continue
        label = (
            st.get("youtube_title")
            or st.get("title")
            or url
        )
        lines.append(f"• {md2_link(label, url)}")
    return lines


def _verify_summary_lines(verify_stats, verified_total):
    """Build (plain_field_value, md2_lines) describing AcoustID stats.

    Returns ``(None, [])`` when there is nothing interesting to report
    (no AcoustID activity at all).
    """
    if not verify_stats:
        return None, []
    verified = verify_stats.get("verified_count", 0)
    mismatches = verify_stats.get("mismatch_count", 0)
    best_rejected = verify_stats.get("best_rejected_score", 0.0)
    scores = verify_stats.get("accepted_acoustid_scores", [])

    if verified == 0 and mismatches == 0:
        return None, []

    parts = []
    if verified_total > 0:
        parts.append(f"{verified}/{verified_total} verified")
    if scores:
        avg = sum(scores) / len(scores)
        parts.append(f"avg {avg:.2f}")
    if mismatches:
        parts.append(f"{mismatches} auto-banned")
    if best_rejected > 0:
        parts.append(f"best rejected {best_rejected:.2f}")
    field_value = ", ".join(parts) if parts else None
    md2_lines = (
        [f"*AcoustID:* {md2_escape(field_value)}"]
        if field_value else []
    )
    return field_value, md2_lines


def _handle_post_download(
    failed_tracks, succeeded_tracks, tracks_to_download,
    album_id, album_title, artist_name, total_downloaded_size,
    *, verify_stats=None, album_mbid="", cover_url="", state=None,
):
    """Log and notify about download results.

    Returns:
        A result dict if download should stop (all failed), else None.
    """
    if state is None:
        state = download_process
    skipped_count = sum(
        1 for t in state.get("tracks", [])
        if t.get("status") == "skipped"
    )
    attempted_count = len(tracks_to_download) - skipped_count
    verified_total = attempted_count - len(failed_tracks)
    verify_field, verify_md2_lines = _verify_summary_lines(
        verify_stats, verified_total,
    )
    yt_links_field = _format_youtube_links_field(succeeded_tracks)
    yt_links_md2 = _format_youtube_links_md2(succeeded_tracks)

    if failed_tracks:
        failed_field = _format_failed_tracks_field(failed_tracks)
        failed_md2 = _format_failed_tracks_md2(failed_tracks)
        best_rejected = (
            verify_stats.get("best_rejected_score", 0.0)
            if verify_stats else 0.0
        )

        if attempted_count > 0 and len(failed_tracks) == attempted_count:
            extra_md2 = []
            extra_md2.extend(verify_md2_lines)
            if best_rejected > 0:
                extra_md2.append(
                    f"*Best rejected score:*"
                    f" {md2_escape(f'{best_rejected:.2f}')}"
                )
            extra_md2.append("*Failed tracks:*")
            extra_md2.extend(failed_md2)
            embed_fields = []
            if verify_field:
                embed_fields.append({
                    "name": "AcoustID",
                    "value": verify_field, "inline": False,
                })
            if best_rejected > 0:
                embed_fields.append({
                    "name": "Best rejected score",
                    "value": f"{best_rejected:.2f}",
                    "inline": True,
                })
            embed_fields.append({
                "name": "Failed Tracks",
                "value": failed_field, "inline": False,
            })
            _send_album_notification(
                log_type="album_error",
                title="Download Failed",
                color=0xE74C3C,
                artist_name=artist_name,
                album_title=album_title,
                album_mbid=album_mbid,
                cover_url=cover_url,
                fields=embed_fields,
                extra_md2_lines=extra_md2,
            )
            logger.error(
                f"All {len(failed_tracks)} tracks failed to download."
                " Skipping import."
            )
            models.add_log(
                log_type="album_error",
                album_id=album_id,
                album_title=album_title,
                artist_name=artist_name,
                details=(
                    f"All {attempted_count} track(s)"
                    " failed to download"
                ),
            )
            for ft in failed_tracks:
                try:
                    models.add_log(
                        log_type="track_failure",
                        album_id=album_id,
                        album_title=album_title,
                        artist_name=artist_name,
                        details=ft["reason"],
                        track_title=ft["title"],
                        track_number=ft["track_num"],
                        track_download_id=ft.get(
                            "track_download_id",
                        ),
                    )
                except Exception:
                    logger.warning(
                        "Failed to log track_failure for '%s'",
                        ft["title"], exc_info=True,
                    )
            return {"error": "All tracks failed to download"}

        partial_extra = list(verify_md2_lines)
        if best_rejected > 0:
            partial_extra.append(
                f"*Best rejected score:*"
                f" {md2_escape(f'{best_rejected:.2f}')}"
            )
        partial_extra.append("*Failed tracks:*")
        partial_extra.extend(failed_md2)
        if yt_links_md2:
            partial_extra.append("*Downloaded from YouTube:*")
            partial_extra.extend(yt_links_md2)
        partial_fields = []
        if verify_field:
            partial_fields.append({
                "name": "AcoustID",
                "value": verify_field, "inline": False,
            })
        partial_fields.append({
            "name": "Failed Tracks",
            "value": failed_field, "inline": False,
        })
        if yt_links_field:
            partial_fields.append({
                "name": "YouTube Sources",
                "value": yt_links_field, "inline": False,
            })
        _send_album_notification(
            log_type="partial_success",
            title="Partial Download",
            color=0xE67E22,
            artist_name=artist_name,
            album_title=album_title,
            album_mbid=album_mbid,
            cover_url=cover_url,
            fields=partial_fields,
            extra_md2_lines=partial_extra,
        )
        logger.warning(
            f"Download completed with {len(failed_tracks)} failed"
            " tracks. Proceeding with import."
        )
        models.add_log(
            log_type="partial_success",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details=(
                f"{len(failed_tracks)} track(s) failed to download"
                f" out of {attempted_count}"
            ),
            total_file_size=total_downloaded_size,
        )
        for ft in failed_tracks:
            try:
                models.add_log(
                    log_type="track_failure",
                    album_id=album_id,
                    album_title=album_title,
                    artist_name=artist_name,
                    details=ft["reason"],
                    track_title=ft["title"],
                    track_number=ft["track_num"],
                    track_download_id=ft.get(
                        "track_download_id",
                    ),
                )
            except Exception:
                logger.warning(
                    "Failed to log track_failure for '%s'",
                    ft["title"], exc_info=True,
                )
    else:
        models.add_log(
            log_type="download_success",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details=(
                f"Successfully downloaded"
                f" {attempted_count} track(s)"
            ),
            total_file_size=total_downloaded_size,
        )
        success_fields = [{
            "name": "Tracks",
            "value": f"{attempted_count}/{attempted_count}",
            "inline": True,
        }]
        if verify_field:
            success_fields.append({
                "name": "AcoustID",
                "value": verify_field, "inline": False,
            })
        success_extra = [
            f"*Tracks:* {md2_escape(f'{attempted_count}/{attempted_count}')}",
        ]
        success_extra.extend(verify_md2_lines)
        if yt_links_md2:
            success_extra.append("*Downloaded from YouTube:*")
            success_extra.extend(yt_links_md2)
        if yt_links_field:
            success_fields.append({
                "name": "YouTube Sources",
                "value": yt_links_field, "inline": False,
            })
        _send_album_notification(
            log_type="download_success",
            title="Download Successful",
            color=0x2ECC71,
            artist_name=artist_name,
            album_title=album_title,
            album_mbid=album_mbid,
            cover_url=cover_url,
            fields=success_fields,
            extra_md2_lines=success_extra,
        )
        logger.info("All tracks downloaded successfully")

    for st in succeeded_tracks:
        try:
            models.add_log(
                log_type="track_download",
                album_id=album_id,
                album_title=album_title,
                artist_name=artist_name,
                details="Track downloaded successfully",
                track_title=st["title"],
                track_number=st["track_num"],
                track_download_id=st.get(
                    "track_download_id",
                ),
            )
        except Exception:
            logger.warning(
                "Failed to log track_download for '%s'",
                st["title"], exc_info=True,
            )

    return None


def _ensure_artist_image(artist_dir, artist_name, album):
    artist = (album or {}).get("artist") or {}
    urls = [
        img.get("remoteUrl") or img.get("url") or ""
        for img in artist.get("images") or []
        if isinstance(img, dict) and (img.get("coverType") or "").lower() == "poster"
    ]

    def from_ytmusic():
        import explore
        return explore.artist_image_for_name(artist_name)

    try:
        ensure_artist_image(artist_dir, artist_name, urls, fallbacks=(from_ytmusic,))
    except Exception as exc:
        logger.debug("Artist image step failed for %s: %s", artist_name, exc)


def _write_cover_art(
    cover_data, album_path, lidarr_path, sanitized_artist, album_folder_name,
):
    """Write cover.jpg into the download folder and, if distinct, the Lidarr
    library folder.

    Writing upfront to both targets means the artwork lands in the library
    even when every track fails and _copy_to_lidarr is skipped (issue #68).
    Each target goes through makedirs_safe with its mounted base so an
    unmounted/misconfigured LIDARR_PATH yields one clear error and is
    skipped, instead of a raw Errno 13 from creating a host path (issue #71).
    """
    targets = [(album_path, DOWNLOAD_DIR)]
    if lidarr_path:
        lidarr_target = os.path.join(
            lidarr_path, sanitized_artist, album_folder_name,
        )
        if os.path.abspath(lidarr_target) != os.path.abspath(album_path):
            targets.append((lidarr_target, lidarr_path))
    for target, base in targets:
        try:
            makedirs_safe(target, [base])
            with open(os.path.join(target, "cover.jpg"), "wb") as f:
                f.write(cover_data)
        except BaseNotMountedError as exc:
            logger.error("Skipping cover art for %s: %s", target, exc)
        except OSError as exc:
            logger.warning("Failed to write cover.jpg to %s: %s", target, exc)


def _copy_whole_file(src, dst):
    """Copy so that ``dst`` never holds half a file (disk full, restart)."""
    partial = f"{dst}.part"
    try:
        shutil.copyfile(src, partial)
        os.replace(partial, dst)
    except OSError:
        if os.path.exists(partial):
            os.remove(partial)
        raise


def _copy_to_lidarr(
    lidarr_path, album_path, sanitized_artist, album_folder_name,
):
    """Copy downloaded files to Lidarr music folder if configured.

    Returns:
        Tuple of (import_path, lidarr_album_path).
    """
    lidarr_album_path = ""
    if lidarr_path:
        if os.path.realpath(lidarr_path) == os.path.realpath(DOWNLOAD_DIR):
            # The files already sit in the library. Must return here with
            # copy_succeeded=False: the caller deletes the download folder
            # after a successful copy, which would delete the only copy.
            logger.warning(
                "LIDARR_PATH matches DOWNLOAD_PATH."
                " Skipping move to prevent data loss."
            )
            return album_path, "", False
        logger.info(
            f"   Moving files to Lidarr music folder: {lidarr_path}"
        )
        lidarr_artist_path = os.path.join(
            lidarr_path, sanitized_artist
        )
        lidarr_album_path = os.path.join(
            lidarr_artist_path, album_folder_name
        )

        try:
            try:
                makedirs_safe(lidarr_album_path, [lidarr_path])
            except BaseNotMountedError as exc:
                logger.error(
                    "LIDARR_PATH (%s) is not mounted/writable inside the"
                    " container: %s", lidarr_path, exc,
                )
                send_notifications(
                    f"Copy to Lidarr failed: '{lidarr_path}' is not mounted "
                    "inside the container. Add the volume mount or correct "
                    "the Lidarr Music Path in settings.",
                    log_type="album_error",
                )
                return album_path, lidarr_album_path, False
            except PermissionError as exc:
                puid = os.getenv("PUID", "?")
                logger.error(
                    "Permission denied creating %s: %s. Ensure LIDARR_PATH "
                    "(%s) is owned by uid=%s (align PUID/PGID/UMASK with "
                    "Lidarr).", lidarr_album_path, exc, lidarr_path, puid,
                )
                send_notifications(
                    f"Copy to Lidarr failed (permission denied): {exc}",
                    log_type="album_error",
                )
                return album_path, lidarr_album_path, False
            for item in os.listdir(album_path):
                if item.startswith("temp_") or item.endswith(".part"):
                    continue
                src = os.path.join(album_path, item)
                dst = os.path.join(lidarr_album_path, item)
                if os.path.isfile(src):
                    _copy_whole_file(src, dst)
                    logger.info(f"  Copied: {item}")
            set_permissions(lidarr_artist_path)
            logger.info("Files copied to Lidarr folder successfully")
            return lidarr_album_path, lidarr_album_path, True
        except Exception as e:
            logger.error(
                "Error copying files to Lidarr folder: %s",
                e, exc_info=True,
            )
            send_notifications(
                f"Copy to Lidarr failed: {e}",
                log_type="album_error",
            )
            return album_path, lidarr_album_path, False
    return album_path, lidarr_album_path, False


def _remove_download_folder(album_path):
    # Only this album: the artist folder can hold another album
    # still waiting for Lidarr or one whose copy failed.
    try:
        logger.info(
            f"   Cleaning up download folder: {album_path}"
        )
        shutil.rmtree(album_path)
        logger.info("Download folder cleaned up successfully")
    except Exception as e:
        logger.warning(
            f"Failed to cleanup download folder: {e}"
        )
    try:
        os.rmdir(os.path.dirname(album_path))  # only succeeds when nothing else is left
    except OSError:
        pass


def _log_failed_copy(
    album_id, album_title, artist_name, album_path, lidarr_album_path,
):
    models.add_log(
        log_type="import_failed",
        album_id=album_id,
        album_title=album_title,
        artist_name=artist_name,
        details=(
            f"Downloaded, but the copy to {lidarr_album_path} failed. The files"
            f" stay in {album_path} and are copied again at the next attempt."
        ),
    )


def _import_leftover_files(
    album_id, album_title, artist_name, lidarr_path, album_path, sanitized_artist,
):
    """Copy to the library an album an earlier run downloaded but could not
    copy; returns the library folder, or ``""`` when there is nothing to do.

    A folder that a finished Lidarr grab still owns is left alone: Lidarr
    imports from there.
    """
    if not lidarr_path or not _dir_has_audio(album_path):
        return ""
    if os.path.realpath(lidarr_path) == os.path.realpath(DOWNLOAD_DIR):
        return ""
    if any(
        job["album_id"] == album_id and job["status"] == "completed"
        for job in models.get_all_client_jobs()
    ):
        return ""
    _, library_path, copied = _copy_to_lidarr(
        lidarr_path, album_path, sanitized_artist, os.path.basename(album_path),
    )
    if not copied:
        _log_failed_copy(
            album_id, album_title, artist_name, album_path, library_path,
        )
        return ""
    models.set_lidarr_album_path(album_id, 0, library_path)
    _log_import_result([], album_id, album_title, artist_name, 0)
    _remove_download_folder(album_path)
    return library_path


def _log_import_result(
    failed_tracks, album_id, album_title, artist_name,
    total_downloaded_size, *, album_mbid="", cover_url="",
):
    """Log and notify about the Lidarr import result."""
    if failed_tracks:
        models.add_log(
            log_type="import_partial",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details=(
                f"Album imported with {len(failed_tracks)}"
                " failed tracks"
            ),
            total_file_size=total_downloaded_size,
        )
        _send_album_notification(
            log_type="import_partial",
            title="Import Partial",
            color=0xE67E22,
            artist_name=artist_name,
            album_title=album_title,
            album_mbid=album_mbid,
            cover_url=cover_url,
            fields=[{
                "name": "Missing Tracks",
                "value": str(len(failed_tracks)),
                "inline": True,
            }],
            extra_md2_lines=[
                "_Refreshing in Lidarr_",
                f"*Missing tracks:* {md2_escape(len(failed_tracks))}",
            ],
        )
    else:
        models.add_log(
            log_type="import_success",
            album_id=album_id,
            album_title=album_title,
            artist_name=artist_name,
            details="Album downloaded and refreshing in Lidarr",
            total_file_size=total_downloaded_size,
        )
        _send_album_notification(
            log_type="import_success",
            title="Import Successful",
            color=0x2ECC71,
            artist_name=artist_name,
            album_title=album_title,
            album_mbid=album_mbid,
            cover_url=cover_url,
            extra_md2_lines=[
                "_Refreshing in Lidarr_",
            ],
        )


def _client_concurrency_limit():
    """How many download-client album jobs may run at once (1-5)."""
    try:
        n = int(load_config().get("download_client_concurrent_albums", 1))
    except (TypeError, ValueError):
        n = 1
    return max(1, min(5, n))


def _requeue_after_block(album_id, forced):
    """Put an album whose run stopped on a YouTube block back at the head of
    the queue, so it carries on right after the VPN gets a new IP instead of
    waiting for the next scheduler run.

    Only while a block is still waiting for its rotation (the dispatcher
    holds the queue until it has happened, so the album does not stop on the
    same block again), and at most ``MAX_BLOCK_REQUEUES`` times in a row.
    Returns True if requeued.
    """
    with queue_lock:
        blocked = album_id in _blocked_albums
        _blocked_albums.discard(album_id)
        if not blocked:
            _block_requeues.pop(album_id, None)
            return False
        tries = _block_requeues.get(album_id, 0)
        if tries >= MAX_BLOCK_REQUEUES:
            _block_requeues.pop(album_id, None)  # the scheduler takes over
            return False
    try:
        if not vpn.block_pending():
            return False
    except Exception:
        logger.warning("VPN rotation check failed", exc_info=True)
        return False
    with queue_lock:
        _block_requeues[album_id] = tries + 1
    return models.enqueue_album(album_id, force=forced, front=True)


def _run_queued_album(album_id, state=None, ignore_backoff=False):
    import download_client

    result = None
    try:
        result = process_album_download(
            album_id, state=state, ignore_backoff=ignore_backoff,
        )
    finally:
        busy = isinstance(result, dict) and result.get("error") == "Busy"
        if busy:
            logger.info(
                "Album %s found the download slot busy; re-queued", album_id,
            )
        if busy or download_client.is_client_album(album_id):
            # Back to 'queued' in place: a busy slot keeps its turn, and a
            # Lidarr grab that landed mid-run (its enqueue was a no-op on
            # this row) still has to run.
            models.set_queue_status(album_id, models.QUEUE_STATUS_QUEUED)
        else:
            models.dequeue_album(album_id)
            if _requeue_after_block(album_id, ignore_backoff):
                logger.info(
                    "Album %s stopped on a YouTube block; it goes first in"
                    " the queue once the VPN has a new IP", album_id,
                )
    return result


def _dispatch_next_from_queue():
    """Start the next eligible queued album, honoring concurrency limits.

    The queue is scanned in order so a blocked album doesn't hold back an
    eligible one behind it: a non-client (manual/scheduler) album only runs
    on the free foreground slot (``download_process``), while Lidarr
    download-client albums always run in their own state container, up to
    ``download_client_concurrent_albums`` at once. Blocked albums keep
    their queue position; an album that is already downloading is dropped
    as a duplicate. While the queue is paused nothing new starts.
    """
    import download_client

    if automatic_downloads_held():
        return
    # A rotation drops the tunnel, so it waits for every running download to
    # finish: while one is due nothing new starts (the running ones drain),
    # then the VPN restarts (the dispatcher is blocked meanwhile). Idle is
    # fine too, so the next job, a queued album or a playlist import, starts
    # on the new address. Never let this take the queue down.
    try:
        if vpn.due_reason():
            if not any_download_active():
                vpn.rotate_if_due(busy=any_download_active)
            return
        if vpn.block_pending():
            # The address is refused and its rotation is in cooldown: an album
            # started now would fail on it at once and leave the queue.
            return
    except Exception:
        logger.warning("VPN rotation check failed", exc_info=True)
        vpn.defer()
    if download_process["active"] and not download_client.has_queued_jobs():
        return
    try:
        queued = models.get_queued_entries()
    except Exception:
        logger.warning("Queue lookup failed", exc_info=True)
        return

    for album_id, forced in queued:
        # Already downloading this album (e.g. a re-grab landed in the
        # queue): drop the duplicate so it can't start a colliding download.
        if is_album_active(album_id):
            if download_client.is_client_album(album_id) and not (
                _active_state_is_client(album_id)
            ):
                continue
            models.dequeue_album(album_id)
            continue
        if download_client.is_client_album(album_id):
            if active_client_album_count() >= _client_concurrency_limit():
                continue  # at the concurrency limit; try again next tick
            target = download_client.run_album_job
            job_state = _make_download_state()
        else:
            if download_process["active"]:
                continue  # foreground busy; the album keeps its position
            target = _run_queued_album
            job_state = download_process
        if target is _run_queued_album:
            # Keep the row until the run ends, so a restart re-queues it
            # (reset_downloading_to_queued). Client grabs live in
            # download_client_jobs instead.
            models.set_queue_status(album_id, models.QUEUE_STATUS_DOWNLOADING)
        else:
            models.dequeue_album(album_id)
        kwargs = {"state": job_state}
        if target is _run_queued_album:
            kwargs["ignore_backoff"] = forced
        threading.Thread(
            target=target,
            args=(album_id,),
            kwargs=kwargs,
            daemon=True,
        ).start()
        return


STALL_RESTART_GRACE_SECONDS = 300
_ACTIVE_TRACK_STATUSES = ("pending", "searching", "downloading", "verifying")

_stalls = {}
_stall_stopped_albums = set()

restart_process = None


def _activity_fingerprint(state):
    return (
        state.get("current_track_index"),
        tuple(
            (t.get("status"), t.get("progress_percent"))
            for t in state.get("tracks", [])
        ),
    )


def _stall_limit_seconds():
    return max(0, int(load_config().get("stall_timeout_minutes", 30) or 0)) * 60


def stalled_downloads(now=None):
    now = time.monotonic() if now is None else now
    return [
        {
            "album_id": album_id,
            "idle_seconds": round(now - seen["since"]),
            "stopping": seen["stopped_at"] is not None,
        }
        for album_id, seen in list(_stalls.items())
    ]


def check_stalled_downloads(now=None):
    now = time.monotonic() if now is None else now
    limit = _stall_limit_seconds()
    with queue_lock:
        running = {
            album_id: (state, _activity_fingerprint(state))
            for album_id, state in _active_states.items()
        }
    for album_id in list(_stalls):
        if album_id not in running or not limit:
            del _stalls[album_id]
    if not limit:
        return
    for album_id, (state, fingerprint) in running.items():
        seen = _stalls.get(album_id)
        if seen and seen["stopped_at"] is not None:
            if now - seen["stopped_at"] >= STALL_RESTART_GRACE_SECONDS:
                _restart_after_stall(album_id, state)
                return
            continue
        if not any(
            status in _ACTIVE_TRACK_STATUSES for status, _ in fingerprint[1]
        ):
            _stalls.pop(album_id, None)
            continue
        if seen is None or seen["fingerprint"] != fingerprint:
            _stalls[album_id] = {
                "fingerprint": fingerprint, "since": now, "stopped_at": None,
            }
            continue
        if now - seen["since"] >= limit:
            seen["stopped_at"] = now
            _stop_stalled_album(album_id, state, now - seen["since"])


def _stop_stalled_album(album_id, state, idle_seconds):
    minutes = round(idle_seconds / 60)
    title = state.get("album_title") or f"album {album_id}"
    artist = state.get("artist_name", "")
    logger.warning(
        "Album %s (%s - %s) made no progress for %d min: stopping it."
        " Thread stacks:\n%s",
        album_id, artist, title, minutes, thread_stacks(),
    )
    with queue_lock:
        state["stop"] = True
        _stall_stopped_albums.add(album_id)
        for track in state.get("tracks", []):
            if track.get("status") in _ACTIVE_TRACK_STATUSES:
                track["skip"] = True
    _log_album_error(
        album_id, title, artist,
        f"Stopped: no download progress for {minutes} minutes",
    )
    send_notifications(
        f"{artist} - {title}: no download progress for {minutes} minutes,"
        " the album was stopped.",
        log_type="album_error",
        embed_data={
            "title": "Album stopped: no progress",
            "description": f"{artist} — {title}",
            "color": 0xE74C3C,
        },
    )


def consume_stall_stop(album_id):
    with queue_lock:
        if album_id in _stall_stopped_albums:
            _stall_stopped_albums.discard(album_id)
            return True
        return False


def _restart_after_stall(album_id, state):
    import download_client

    logger.error(
        "Album %s is still stuck %d s after it was stopped: restarting the"
        " app so the queue can go on. Thread stacks:\n%s",
        album_id, STALL_RESTART_GRACE_SECONDS, thread_stacks(),
    )
    if state.get("is_client"):
        download_client.mark_failed(album_id, "No download progress")
    else:
        models.dequeue_album(album_id)
    _stalls.clear()
    if restart_process:
        restart_process()


def process_download_queue():
    """Continuously process the download queue in a loop.

    Dispatches the next eligible album every 2 seconds, allowing concurrent
    download-client jobs per ``download_client_concurrent_albums``.
    """
    while True:
        try:
            check_stalled_downloads()
        except Exception:
            logger.warning("Stall check failed", exc_info=True)
        try:
            _dispatch_next_from_queue()
        except Exception as e:
            logger.warning(f"Queue processor error: {e}")
        time.sleep(2)
