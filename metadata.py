"""Metadata functions for ID3 tagging, XML sidecar files, and iTunes API.

Handles MP3 tagging with MusicBrainz IDs, XML metadata generation for
Lidarr import, and iTunes API lookups for track lists and album artwork.
"""

import base64
import json
import logging
import os
import re
import subprocess
import threading
import time
from xml.sax.saxutils import escape as xml_escape

import requests
from mutagen.flac import Picture
from mutagen.id3 import (
    APIC,
    ID3,
    TALB,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    TXXX,
    UFID,
)
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from mutagen.oggopus import OggOpus

from lidarr import get_monitored_release
from utils import sanitize_filename, set_permissions
from version import USER_AGENT

logger = logging.getLogger(__name__)

# Identifying User-Agent for the MusicBrainz family of APIs (musicbrainz.org,
# coverartarchive.org), which reject or throttle the default requests one.
_API_HEADERS = {"User-Agent": USER_AGENT}


def _disc_position(track_info, album_info):
    """(disc, disc count) for a track of a multi-disc album, else None.

    Lidarr's trackNumber restarts on every disc, so without a disc tag
    track 1 of disc 2 reads as track 1 of the album.
    """
    discs = set()
    for t in album_info.get("tracks") or ():
        try:
            discs.add(int(t.get("mediumNumber")))
        except (TypeError, ValueError):
            pass
    try:
        disc = int(track_info.get("mediumNumber"))
    except (TypeError, ValueError):
        return None
    if len(discs) < 2 or disc < 1:
        return None
    return disc, max(discs)


def _positive_int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _track_total(track_info, album_info):
    """The track total for the TRCK / trkn / tracknumber tag.

    Lidarr's album resource has no ``trackCount`` of its own (the count is
    in ``statistics`` and on each release), so reading only that key wrote
    "N/0" on every file taken from a Lidarr album. An explicit
    ``trackCount`` (the other download paths set one) still wins; otherwise
    it is the number of tracks on this track's disc, then the monitored
    release's count, then ``statistics``.
    """
    explicit = _positive_int(album_info.get("trackCount"))
    if explicit:
        return explicit
    tracks = album_info.get("tracks") or ()
    disc = _positive_int(track_info.get("mediumNumber"))
    on_disc = [
        t for t in tracks
        if not disc or _positive_int(t.get("mediumNumber")) in (0, disc)
    ]
    if on_disc:
        return len(on_disc)
    release = get_monitored_release(album_info)
    if isinstance(release, dict) and _positive_int(release.get("trackCount")):
        return _positive_int(release.get("trackCount"))
    stats = album_info.get("statistics")
    return _positive_int(stats.get("trackCount")) if isinstance(stats, dict) else 0


def _track_artist(track_info, album_info):
    return track_info.get("trackArtist") or album_info["artist"]["artistName"]


def tag_mp3(file_path, track_info, album_info, cover_data):
    """Apply ID3 tags to an MP3 file including MusicBrainz metadata.

    Args:
        file_path: Path to the MP3 file.
        track_info: Dict with title, trackNumber, foreignRecordingId
            (recording MBID) and foreignTrackId (release-track MBID).
        album_info: Dict with title, artist, releaseDate, trackCount,
            foreignAlbumId, and releases list.
        cover_data: Raw bytes of cover art image, or None.

    Returns:
        True on success, False on failure.
    """
    try:
        try:
            audio = MP3(file_path, ID3=ID3)
        except Exception as e:
            logger.debug("MP3 load with ID3 failed for %s: %s, retrying", file_path, e)
            audio = MP3(file_path)
            audio.add_tags()
        if audio.tags is None:
            audio.add_tags()

        audio.tags.add(TIT2(encoding=3, text=track_info["title"]))
        audio.tags.add(
            TPE1(encoding=3, text=_track_artist(track_info, album_info))
        )
        audio.tags.add(
            TPE2(encoding=3, text=album_info["artist"]["artistName"])
        )
        audio.tags.add(TALB(encoding=3, text=album_info["title"]))
        audio.tags.add(
            TDRC(
                encoding=3,
                text=str(album_info.get("releaseDate") or "")[:4],
            )
        )

        try:
            t_num = int(track_info["trackNumber"])
            audio.tags.add(
                TRCK(
                    encoding=3,
                    text=f"{t_num}/{_track_total(track_info, album_info)}",
                )
            )
        except (ValueError, KeyError):
            pass
        disc = _disc_position(track_info, album_info)
        if disc:
            audio.tags.add(TPOS(encoding=3, text=f"{disc[0]}/{disc[1]}"))

        release = get_monitored_release(album_info)
        if release:
            _add_musicbrainz_tags(audio, track_info, album_info, release)

        if track_info.get("foreignRecordingId"):
            audio.tags.add(
                UFID(
                    owner="http://musicbrainz.org",
                    data=track_info["foreignRecordingId"].encode(),
                )
            )
        if cover_data:
            audio.tags.add(
                APIC(
                    encoding=3,
                    mime=_cover_mime(cover_data),
                    type=3,
                    desc="Cover",
                    data=cover_data,
                )
            )

        audio.save(v2_version=3)
        return True
    except Exception as e:
        logger.warning(f"Failed to tag MP3 {file_path}: {e}")
        return False


def tag_opus(file_path, track_info, album_info, cover_data):
    try:
        audio = OggOpus(file_path)

        audio["title"] = [track_info["title"]]
        audio["artist"] = [_track_artist(track_info, album_info)]
        audio["albumartist"] = [album_info["artist"]["artistName"]]
        audio["album"] = [album_info["title"]]
        audio["date"] = [str(album_info.get("releaseDate") or "")[:4]]

        try:
            t_num = int(track_info["trackNumber"])
            total = _track_total(track_info, album_info)
            audio["tracknumber"] = [f"{t_num}/{total}"]
        except (ValueError, KeyError):
            pass
        disc = _disc_position(track_info, album_info)
        if disc:
            audio["discnumber"] = [str(disc[0])]
            audio["disctotal"] = [str(disc[1])]

        release = get_monitored_release(album_info)
        if release:
            audio.pop("musicbrainz_releasetrackid", None)
            if track_info.get("foreignTrackId"):
                audio["musicbrainz_releasetrackid"] = [
                    track_info["foreignTrackId"]
                ]
            if release.get("foreignReleaseId"):
                audio["musicbrainz_albumid"] = [release["foreignReleaseId"]]
            artist_id = album_info["artist"].get("foreignArtistId")
            if artist_id:
                audio["musicbrainz_artistid"] = [artist_id]
                audio["musicbrainz_albumartistid"] = [artist_id]
            if album_info.get("foreignAlbumId"):
                audio["musicbrainz_releasegroupid"] = [album_info["foreignAlbumId"]]
            country = release.get("country")
            if isinstance(country, list):
                country = country[0] if country else None
            if country:
                audio["releasecountry"] = [str(country)]

        if track_info.get("foreignRecordingId"):
            audio["musicbrainz_trackid"] = [track_info["foreignRecordingId"]]

        if cover_data:
            pic = Picture()
            pic.type = 3
            pic.mime = _cover_mime(cover_data)
            pic.data = cover_data
            audio["metadata_block_picture"] = [
                base64.b64encode(pic.write()).decode("ascii")
            ]

        audio.save()
        return True
    except Exception as e:
        logger.warning(f"Failed to tag Opus {file_path}: {e}")
        return False


def tag_m4a(file_path, track_info, album_info, cover_data):
    try:
        audio = MP4(file_path)

        audio["\xa9nam"] = [track_info["title"]]
        audio["\xa9ART"] = [_track_artist(track_info, album_info)]
        audio["aART"] = [album_info["artist"]["artistName"]]
        audio["\xa9alb"] = [album_info["title"]]
        audio["\xa9day"] = [str(album_info.get("releaseDate") or "")[:4]]

        try:
            t_num = int(track_info["trackNumber"])
            total = _track_total(track_info, album_info)
            audio["trkn"] = [(t_num, total)]
        except (ValueError, KeyError):
            pass
        disc = _disc_position(track_info, album_info)
        if disc:
            audio["disk"] = [disc]

        release = get_monitored_release(album_info)
        if release:
            for desc in _STALE_MP4_MB_DESCS:
                audio.pop(f"----:com.apple.iTunes:{desc}", None)
        fields = _musicbrainz_fields(
            track_info, album_info, release, mp4=True,
        )
        for value, desc in fields:
            if value:
                key = f"----:com.apple.iTunes:{desc}"
                audio[key] = [MP4FreeForm(str(value).encode())]

        if cover_data:
            audio["covr"] = [
                MP4Cover(
                    cover_data,
                    imageformat=(
                        MP4Cover.FORMAT_PNG if _cover_mime(cover_data) == "image/png"
                        else MP4Cover.FORMAT_JPEG
                    ),
                )
            ]

        audio.save()
        return True
    except Exception as e:
        logger.warning(f"Failed to tag M4A {file_path}: {e}")
        return False


def tag_audio_file(file_path, track_info, album_info, cover_data):
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".opus":
        return tag_opus(file_path, track_info, album_info, cover_data)
    if ext == ".m4a":
        return tag_m4a(file_path, track_info, album_info, cover_data)
    return tag_mp3(file_path, track_info, album_info, cover_data)


_LRCLIB_URL = "https://lrclib.net/api/get"


def write_lyrics_sidecar(audio_file, artist, title, album="", duration=0):
    """Fetch synced lyrics from LRCLIB and write a ``.lrc`` sidecar.

    LRCLIB (https://lrclib.net) is a free, no-auth community lyrics
    database. The .lrc file is written next to the audio file (same base
    name) so Jellyfin/Navidrome/etc. pick it up. Prefers time-synced
    lyrics, falling back to plain. Returns the .lrc path, or None.
    """
    if not artist or not title:
        return None
    params = {"artist_name": artist, "track_name": title}
    if album:
        params["album_name"] = album
    if duration:
        try:
            params["duration"] = int(duration)
        except (TypeError, ValueError):
            pass
    try:
        r = requests.get(
            _LRCLIB_URL, params=params, headers=_API_HEADERS, timeout=10
        )
        if r.status_code != 200:
            return None
        data = r.json() or {}
        lyrics = data.get("syncedLyrics") or data.get("plainLyrics")
        if not lyrics or not lyrics.strip():
            return None
        lrc_path = os.path.splitext(audio_file)[0] + ".lrc"
        with open(lrc_path, "w", encoding="utf-8") as f:
            f.write(lyrics)
        logger.info("   Lyrics saved: %s", os.path.basename(lrc_path))
        return lrc_path
    except Exception as e:
        logger.debug("Lyrics fetch failed for %s - %s: %s", artist, title, e)
        return None


# ReplayGain 2.0 reference level (EBU R128 −18 LUFS).
_REPLAYGAIN_REFERENCE_LUFS = -18.0


def _measure_loudness(audio_file):
    """Return ``(integrated_lufs, true_peak_dbtp)`` via ffmpeg, or None.

    Runs a single ffmpeg ``loudnorm`` analysis pass, which prints an
    ``input_i`` (integrated loudness) and ``input_tp`` (true peak) JSON
    block to stderr — cheaper and more portable than a separate scanner.
    """
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-nostats", "-i", audio_file,
                "-af", "loudnorm=print_format=json", "-f", "null", "-",
            ],
            capture_output=True, text=True, timeout=180,
        )
    except Exception as e:
        logger.debug("ffmpeg loudness measurement failed: %s", e)
        return None
    out = proc.stderr or ""
    start = out.rfind("{")
    end = out.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        data = json.loads(out[start:end + 1])
        return float(data["input_i"]), float(data["input_tp"])
    except (ValueError, KeyError, TypeError):
        return None


def apply_replaygain_tags(audio_file):
    """Measure loudness and write ReplayGain *track* tags (non-destructive).

    Writes ``REPLAYGAIN_TRACK_GAIN`` / ``REPLAYGAIN_TRACK_PEAK`` so players
    can normalize volume without re-encoding the audio. Supports MP3 (TXXX),
    M4A (iTunes freeform) and Opus (Vorbis comments). Returns the gain
    string (e.g. ``"-2.34 dB"``) on success, or None.
    """
    measured = _measure_loudness(audio_file)
    if measured is None:
        return None
    integrated, true_peak = measured
    if integrated in (float("-inf"), float("inf")):
        return None
    gain_db = _REPLAYGAIN_REFERENCE_LUFS - integrated
    peak_linear = 10 ** (true_peak / 20.0)
    gain_str = f"{gain_db:.2f} dB"
    peak_str = f"{peak_linear:.6f}"
    ext = os.path.splitext(audio_file)[1].lower()
    try:
        if ext == ".m4a":
            audio = MP4(audio_file)
            audio["----:com.apple.iTunes:replaygain_track_gain"] = [
                MP4FreeForm(gain_str.encode())
            ]
            audio["----:com.apple.iTunes:replaygain_track_peak"] = [
                MP4FreeForm(peak_str.encode())
            ]
            audio.save()
        elif ext == ".opus":
            audio = OggOpus(audio_file)
            audio["REPLAYGAIN_TRACK_GAIN"] = gain_str
            audio["REPLAYGAIN_TRACK_PEAK"] = peak_str
            audio.save()
        else:
            audio = MP3(audio_file, ID3=ID3)
            if audio.tags is None:
                audio.add_tags()
            audio.tags.add(
                TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=gain_str)
            )
            audio.tags.add(
                TXXX(encoding=3, desc="REPLAYGAIN_TRACK_PEAK", text=peak_str)
            )
            audio.save(v2_version=3)
        logger.info(
            "   ReplayGain written: %s (%s)",
            os.path.basename(audio_file), gain_str,
        )
        return gain_str
    except Exception as e:
        logger.warning(
            "Failed to write ReplayGain tags to %s: %s", audio_file, e
        )
        return None


def apply_file_extras(audio_file, config, *, artist, title, album="", duration=0):
    """Run the optional per-file extras on a finished track.

    Every download path (Lidarr album, manual / retry, YouTube import) calls
    this on the file at its final location, so ``save_lyrics`` and
    ``apply_replaygain`` behave the same whichever way a track arrived.
    Failures are logged and never fail the track.
    """
    if config.get("save_lyrics"):
        try:
            write_lyrics_sidecar(audio_file, artist, title, album, duration)
        except Exception as exc:
            logger.debug("Lyrics sidecar failed for %s: %s", audio_file, exc)
    if config.get("apply_replaygain"):
        try:
            apply_replaygain_tags(audio_file)
        except Exception as exc:
            logger.debug("ReplayGain failed for %s: %s", audio_file, exc)


_STALE_MB_DESCS = (
    "MusicBrainz Album Release Group Id",
    "MusicBrainz Release Country",
    "MusicBrainz Release Track Id",
)
_STALE_MP4_MB_DESCS = _STALE_MB_DESCS + ("MusicBrainz Recording Id",)


def _musicbrainz_fields(track_info, album_info, release, *, mp4=False):
    """Return ``(value, frame description)`` pairs for the MusicBrainz tags.

    ``foreignTrackId`` is the release-specific track MBID and is what
    "MusicBrainz Release Track Id" means; ``foreignRecordingId`` is the
    recording MBID, which Picard carries in UFID. Writing the recording id
    into the release-track frame makes taggers that validate it against the
    release tracklist reject the file (#93). Frame names follow Picard's
    ID3 mapping, which is what other taggers read.

    ``_STALE_MB_DESCS`` names the frames an earlier version wrote under a
    non-Picard description, plus the release-track frame that held a
    recording id; callers clear those first so a re-tag of an existing file
    cannot leave a stale or mislabeled value behind.
    """
    recording = (
        track_info.get("foreignRecordingId"),
        "MusicBrainz Track Id" if mp4 else "MusicBrainz Recording Id",
    )
    if not release:
        return [recording]
    country = release.get("country")
    if isinstance(country, list):
        country = country[0] if country else None
    album_artist_id = album_info["artist"].get("foreignArtistId")
    return [
        (track_info.get("foreignTrackId"), "MusicBrainz Release Track Id"),
        recording,
        (release.get("foreignReleaseId"), "MusicBrainz Album Id"),
        (album_artist_id, "MusicBrainz Artist Id"),
        (album_artist_id, "MusicBrainz Album Artist Id"),
        (album_info.get("foreignAlbumId"), "MusicBrainz Release Group Id"),
        (country, "MusicBrainz Album Release Country"),
    ]


def _add_musicbrainz_tags(audio, track_info, album_info, release):
    """Add MusicBrainz-specific TXXX frames to the audio tags."""
    for desc in _STALE_MB_DESCS:
        audio.tags.delall(f"TXXX:{desc}")
    for value, desc in _musicbrainz_fields(track_info, album_info, release):
        if value:
            audio.tags.add(TXXX(encoding=3, desc=desc, text=value))


def create_xml_metadata(
    output_dir, artist, album, track_num, title,
    album_id=None, artist_id=None,
):
    """Create an XML sidecar file with track metadata for Lidarr import.

    Args:
        output_dir: Directory to write the XML file.
        artist: Artist name.
        album: Album name.
        track_num: Track number (int).
        title: Track title.
        album_id: Optional MusicBrainz album ID.
        artist_id: Optional MusicBrainz artist ID.

    Returns:
        True on success, False on failure.
    """
    try:
        sanitized_title = sanitize_filename(title)
        filename = f"{track_num:02d} - {sanitized_title}.xml"
        file_path = os.path.join(output_dir, filename)
        safe_title = xml_escape(title)
        safe_artist = xml_escape(artist)
        safe_album = xml_escape(album)
        mb_album = (
            f"  <musicbrainzalbumid>"
            f"{xml_escape(str(album_id))}"
            f"</musicbrainzalbumid>\n"
            if album_id
            else ""
        )
        mb_artist = (
            f"  <musicbrainzartistid>"
            f"{xml_escape(str(artist_id))}"
            f"</musicbrainzartistid>\n"
            if artist_id
            else ""
        )
        content = (
            f"<song>\n"
            f"  <title>{safe_title}</title>\n"
            f"  <artist>{safe_artist}</artist>\n"
            f"  <performingartist>{safe_artist}</performingartist>\n"
            f"  <albumartist>{safe_artist}</albumartist>\n"
            f"  <album>{safe_album}</album>\n"
            f"{mb_album}{mb_artist}</song>"
        )
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content)
        return True
    except Exception as e:
        logger.warning(f"Failed to create XML metadata: {e}")
        return False


def get_itunes_tracks(artist, album_name):
    """Look up album tracks from the iTunes Search API.

    Args:
        artist: Artist name to search for.
        album_name: Album name to search for.

    Returns:
        List of track dicts with trackNumber, title, previewUrl, hasFile.
        Returns an empty list on error or no results.
    """
    try:
        url = "https://itunes.apple.com/search"
        params = {
            "term": f"{artist} {album_name}",
            "entity": "album",
            "limit": 1,
        }
        r = requests.get(url, params=params, timeout=10)
        data = r.json()
        if data.get("resultCount", 0) > 0:
            collection_id = data["results"][0]["collectionId"]
            lookup_url = "https://itunes.apple.com/lookup"
            lookup_params = {"id": collection_id, "entity": "song"}
            lookup_r = requests.get(
                lookup_url, params=lookup_params, timeout=10
            )
            lookup_data = lookup_r.json()
            tracks = []
            for item in lookup_data.get("results", [])[1:]:
                tracks.append(
                    {
                        "trackNumber": item.get("trackNumber"),
                        "title": item.get("trackName"),
                        "artist": item.get("artistName"),
                        "previewUrl": item.get("previewUrl"),
                        "hasFile": False,
                    }
                )
            return tracks
    except Exception as e:
        logger.debug(f"iTunes tracks lookup failed: {e}")
    return []


def _hires_artwork_url(artwork_url):
    if not artwork_url:
        return ""
    return (
        artwork_url
        .replace("100x100", "3000x3000")
        .replace("600x600", "3000x3000")
    )


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_IMAGE_MAGIC = (b"\xff\xd8\xff", _PNG_MAGIC)


def _cover_mime(data):
    return "image/png" if data.startswith(_PNG_MAGIC) else "image/jpeg"


def _search_phrase(text):
    return '"' + re.sub(r'["\\]', " ", text or "").strip() + '"'


def _image_bytes(response):
    if response.status_code != 200:
        return None
    data = response.content
    if not data:
        return None
    ctype = (response.headers.get("Content-Type") or "").lower()
    if ctype.startswith("image/"):
        return data
    if data.startswith(_IMAGE_MAGIC):
        return data
    return None


def get_artwork_from_url(artwork_url):
    """Fetch artwork bytes from a known artwork URL."""
    try:
        artwork_url = _hires_artwork_url(artwork_url)
        if not artwork_url.startswith(("http://", "https://")):
            return None
        return _image_bytes(requests.get(artwork_url, timeout=15))
    except Exception as e:
        logger.debug(f"Artwork URL fetch failed: {e}")
    return None


def get_itunes_artwork(artist, album):
    """Fetch high-resolution album artwork from the iTunes Search API.

    The iTunes Search API serves Apple Music's catalogue: ``artworkUrl100``
    points to the same artwork that Apple Music displays, just resizable
    to 3000x3000.

    Args:
        artist: Artist name to search for.
        album: Album name to search for.

    Returns:
        Raw bytes of the artwork image, or None if not found.
    """
    try:
        url = "https://itunes.apple.com/search"
        params = {
            "term": f"{artist} {album}",
            "entity": "album",
            "limit": 1,
        }
        r = requests.get(url, params=params, timeout=10)
        data = r.json()
        if data.get("resultCount", 0) > 0:
            artwork_url = data["results"][0].get("artworkUrl100", "")
            return get_artwork_from_url(artwork_url)
    except Exception as e:
        logger.debug(f"iTunes artwork lookup failed: {e}")
    return None


def get_deezer_artwork(artist, album):
    """Fetch album artwork from the Deezer public search API.

    Deezer exposes ``cover_xl`` (1000x1000) without authentication and
    covers a slightly different long-tail catalogue than iTunes/Apple
    Music (notably better for European indie / non-US releases).
    """
    try:
        url = "https://api.deezer.com/search/album"
        params = {"q": f"artist:{_search_phrase(artist)} album:{_search_phrase(album)}", "limit": 5}
        r = requests.get(url, params=params, timeout=10)
        data = r.json() or {}
        results = data.get("data", []) or []
        if not results:
            params = {"q": f"{artist} {album}", "limit": 5}
            r = requests.get(url, params=params, timeout=10)
            data = r.json() or {}
            results = data.get("data", []) or []
        artist_lower = (artist or "").lower()
        for entry in results:
            entry_artist = (
                (entry.get("artist", {}) or {}).get("name", "")
            )
            if artist_lower and artist_lower not in entry_artist.lower():
                continue
            cover_url = (
                entry.get("cover_xl")
                or entry.get("cover_big")
                or entry.get("cover_medium")
                or ""
            )
            if cover_url:
                data_bytes = _image_bytes(requests.get(cover_url, timeout=15))
                if data_bytes:
                    return data_bytes
    except Exception as e:
        logger.debug(f"Deezer artwork lookup failed: {e}")
    return None


ARTIST_IMAGE_NAMES = (
    "artist.jpg", "artist.jpeg", "artist.png",
    "folder.jpg", "folder.jpeg", "folder.png",
)


def has_artist_image(artist_dir):
    try:
        names = {n.lower() for n in os.listdir(artist_dir)}
    except OSError:
        return False
    return any(n in names for n in ARTIST_IMAGE_NAMES)


def get_deezer_artist_image(artist):
    name = (artist or "").strip()
    if not name:
        return None
    try:
        r = requests.get(
            "https://api.deezer.com/search/artist",
            params={"q": name, "limit": 5}, timeout=10,
        )
        for entry in (r.json() or {}).get("data", []) or []:
            if (entry.get("name") or "").strip().casefold() != name.casefold():
                continue
            url = entry.get("picture_xl") or entry.get("picture_big") or ""
            if not url or "/artist//" in url:
                continue
            data = _image_bytes(requests.get(url, timeout=15))
            if data:
                return data
    except Exception as e:
        logger.debug("Deezer artist image lookup failed: %s", e)
    return None


def _image_from_urls(urls):
    for url in urls or ():
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        try:
            data = _image_bytes(requests.get(
                url, timeout=15, headers={"User-Agent": USER_AGENT},
            ))
        except Exception as e:
            logger.debug("Artist image fetch failed for %s: %s", url[:120], e)
            continue
        if data:
            return data
    return None


def ensure_artist_image(artist_dir, artist_name, image_urls=(), fallbacks=()):
    if not artist_dir or not os.path.isdir(artist_dir):
        return "missing"
    if has_artist_image(artist_dir):
        return "exists"
    data = _image_from_urls(image_urls)
    if not data:
        data = get_deezer_artist_image(artist_name)
    for fallback in fallbacks or ():
        if data:
            break
        try:
            data = _image_from_urls([fallback()])
        except Exception as e:
            logger.debug("Artist image fallback failed: %s", e)
    if not data:
        return "missing"
    written = False
    for name in ("artist.jpg", "folder.jpg"):
        path = os.path.join(artist_dir, name)
        try:
            with open(path, "wb") as f:
                f.write(data)
            set_permissions(path)
            written = True
        except OSError as e:
            logger.warning("Could not write %s: %s", path, e)
    if written:
        logger.info("   Artist image saved for %s", artist_name)
    return "saved" if written else "missing"


_mb_rate_lock = threading.Lock()
_mb_last_request_time = 0.0
_MB_MIN_INTERVAL = 1.0


def _musicbrainz_throttle():
    """Space out MusicBrainz requests to at most 1 per second.

    MusicBrainz throttles by source IP address: once a client's request
    rate is measured too high, *all* of its requests get declined with
    HTTP 503 until the rate drops again, and that measured rate is
    currently ~1 request/second on average.
    source: https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting
    """
    global _mb_last_request_time
    with _mb_rate_lock:
        wait = _mb_last_request_time + _MB_MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _mb_last_request_time = time.monotonic()


_MB_RETRY_ATTEMPTS = 5
_MB_RETRY_BACKOFF = 2.0
_MB_RETRY_STATUS = (429, 500, 502, 503, 504)
_MB_RETRY_MAX_DELAY = 10.0


def _musicbrainz_get(url, params, label="lookup"):
    """GET a MusicBrainz endpoint, throttled and retried on 503/timeouts.

    MusicBrainz answers with HTTP 503 ("currently busy") whenever the
    server is loaded or our source IP has been rate-limited, so a single
    attempt fails spuriously. Retries up to ``_MB_RETRY_ATTEMPTS`` times
    with exponential backoff (honouring ``Retry-After`` when present) and
    the usual 1 req/s throttle between attempts.

    Returns the successful ``Response``, or None if every attempt failed.
    """
    for attempt in range(1, _MB_RETRY_ATTEMPTS + 1):
        try:
            _musicbrainz_throttle()
            r = requests.get(
                url, params=params, headers=_API_HEADERS, timeout=10
            )
            if r.status_code == 200:
                return r
            if r.status_code in _MB_RETRY_STATUS \
                    and attempt < _MB_RETRY_ATTEMPTS:
                delay = _MB_RETRY_BACKOFF ** (attempt - 1)
                try:
                    delay = max(delay, float(r.headers.get("Retry-After", 0)))
                except (TypeError, ValueError):
                    pass
                delay = min(delay, _MB_RETRY_MAX_DELAY)
                logger.info(
                    "      MB %s: HTTP %s, retrying in %.1fs (attempt %d/%d)",
                    label, r.status_code, delay, attempt, _MB_RETRY_ATTEMPTS,
                )
                time.sleep(delay)
                continue
            logger.info(
                "      MB %s failed: HTTP %s after %d attempt(s), body: %.300s",
                label, r.status_code, attempt, r.text,
            )
            return None
        except Exception as e:
            if attempt < _MB_RETRY_ATTEMPTS:
                delay = _MB_RETRY_BACKOFF ** (attempt - 1)
                logger.info(
                    "      MB %s: %s: %s, retrying in %.1fs"
                    " (attempt %d/%d)",
                    label, type(e).__name__, e, delay,
                    attempt, _MB_RETRY_ATTEMPTS,
                )
                time.sleep(delay)
                continue
            logger.info(
                "      MB %s failed after %d attempt(s): %s: %s",
                label, attempt, type(e).__name__, e,
            )
    return None


def _musicbrainz_release_id(artist, album):
    """Resolve a MusicBrainz release id (uuid) for artist+album, or None."""
    try:
        url = "https://musicbrainz.org/ws/2/release/"
        params = {
            "query": f"artist:{_search_phrase(artist)} AND release:{_search_phrase(album)}",
            "fmt": "json",
            "limit": 5,
        }
        r = _musicbrainz_get(url, params, label="release lookup")
        if r is None:
            return None
        data = r.json() or {}
        releases = data.get("releases", []) or []
        artist_lower = (artist or "").lower()
        for rel in releases:
            rel_artists = rel.get("artist-credit", []) or []
            rel_artist_name = " ".join(
                (
                    a.get("name", "")
                    if isinstance(a, dict)
                    else (
                        (a.get("artist", {}) or {}).get("name", "")
                        if isinstance(a, dict) else ""
                    )
                )
                for a in rel_artists
            ).lower()
            if artist_lower and artist_lower not in rel_artist_name:
                continue
            rid = rel.get("id") or ""
            if rid:
                return rid
        if releases:
            return releases[0].get("id") or None
    except Exception as e:
        logger.debug(f"MusicBrainz lookup failed: {e}")
    return None


def get_musicbrainz_recording_artist(recording_id):
    """Resolve a MusicBrainz recording's artist-credit name.

    Used to find the real per-track artist for compilation albums, where
    Lidarr's album-level artist is "Various Artists" but each track's
    MusicBrainz recording (``foreignRecordingId``) has its own credited
    artist(s).

    Returns the artist-credit phrase (e.g. "Artist A feat. Artist B"), or
    None if unresolvable.
    """
    if not recording_id:
        return None
    try:
        url = f"https://musicbrainz.org/ws/2/recording/{recording_id}"
        params = {"fmt": "json", "inc": "artist-credits"}
        r = _musicbrainz_get(url, params, label="artist lookup")
        if r is None:
            return None
        data = r.json() or {}
        credits = data.get("artist-credit", []) or []
        name = "".join(
            (c.get("name", "") if isinstance(c, dict) else "")
            + (c.get("joinphrase", "") if isinstance(c, dict) else "")
            for c in credits
        ).strip()
        return name or None
    except Exception as e:
        logger.debug(f"MusicBrainz recording artist lookup failed: {e}")
    return None


def get_cover_art_archive_artwork(artist, album):
    """Fetch album artwork from MusicBrainz Cover Art Archive (CAA).

    The Cover Art Archive is a free, no-auth project run by MusicBrainz
    in partnership with the Internet Archive. We first resolve a release
    id via the MusicBrainz API and then fetch ``/release/<id>/front``
    from coverartarchive.org.
    """
    release_id = _musicbrainz_release_id(artist, album)
    if not release_id:
        return None
    try:
        cover_url = (
            f"https://coverartarchive.org/release/{release_id}/front"
        )
        r = requests.get(
            cover_url, headers=_API_HEADERS, timeout=15, allow_redirects=True
        )
        return _image_bytes(r)
    except Exception as e:
        logger.debug(f"Cover Art Archive fetch failed: {e}")
    return None
