"""Tests for metadata module — ID3 tagging, XML metadata, and iTunes API."""

import os
import shutil
from unittest.mock import MagicMock, patch

import pytest

import metadata


class TestCreateXmlMetadata:
    def test_creates_xml_file(self, tmp_path):
        result = metadata.create_xml_metadata(
            str(tmp_path),
            "Artist",
            "Album",
            1,
            "Track Title",
            album_id="mb-album-123",
            artist_id="mb-artist-456",
        )
        assert result is True
        xml_file = tmp_path / "01 - Track Title.xml"
        assert xml_file.exists()
        content = xml_file.read_text()
        assert "<title>Track Title</title>" in content
        assert "<artist>Artist</artist>" in content
        assert "<musicbrainzalbumid>mb-album-123</musicbrainzalbumid>" in content
        assert "<musicbrainzartistid>mb-artist-456</musicbrainzartistid>" in content

    def test_escapes_special_chars(self, tmp_path):
        result = metadata.create_xml_metadata(
            str(tmp_path), "Art & Craft", "Album <1>", 1, "Track & Roll"
        )
        assert result is True
        xml_file = tmp_path / "01 - Track & Roll.xml"
        content = xml_file.read_text()
        assert "&amp;" in content
        assert "&lt;1&gt;" in content

    def test_omits_musicbrainz_when_none(self, tmp_path):
        result = metadata.create_xml_metadata(
            str(tmp_path), "Artist", "Album", 3, "Song"
        )
        assert result is True
        xml_file = tmp_path / "03 - Song.xml"
        content = xml_file.read_text()
        assert "musicbrainzalbumid" not in content
        assert "musicbrainzartistid" not in content

    def test_returns_false_on_invalid_dir(self):
        result = metadata.create_xml_metadata(
            "/nonexistent/path/xyz", "A", "B", 1, "C"
        )
        assert result is False

    def test_track_number_zero_padded(self, tmp_path):
        metadata.create_xml_metadata(
            str(tmp_path), "Artist", "Album", 9, "Nine"
        )
        assert (tmp_path / "09 - Nine.xml").exists()


class TestGetItunesTracks:
    @patch("metadata.requests.get")
    def test_returns_tracks(self, mock_get):
        mock_get.side_effect = [
            MagicMock(
                json=lambda: {
                    "resultCount": 1,
                    "results": [{"collectionId": 123}],
                }
            ),
            MagicMock(
                json=lambda: {
                    "results": [
                        {"wrapperType": "collection"},
                        {
                            "trackNumber": 1,
                            "trackName": "Song1",
                            "previewUrl": "http://preview",
                        },
                        {
                            "trackNumber": 2,
                            "trackName": "Song2",
                            "previewUrl": "http://preview2",
                        },
                    ]
                }
            ),
        ]
        tracks = metadata.get_itunes_tracks("Artist", "Album")
        assert len(tracks) == 2
        assert tracks[0]["title"] == "Song1"
        assert tracks[0]["trackNumber"] == 1
        assert tracks[1]["title"] == "Song2"

    @patch("metadata.requests.get")
    def test_returns_empty_on_no_results(self, mock_get):
        mock_get.return_value = MagicMock(
            json=lambda: {"resultCount": 0, "results": []}
        )
        assert metadata.get_itunes_tracks("Unknown", "Album") == []

    @patch("metadata.requests.get")
    def test_returns_empty_on_exception(self, mock_get):
        mock_get.side_effect = Exception("network error")
        assert metadata.get_itunes_tracks("Artist", "Album") == []


def _image_response(content, status=200, ctype="image/jpeg"):
    headers = {"Content-Type": ctype} if ctype else {}
    return MagicMock(status_code=status, content=content, headers=headers)


class TestArtworkResponseValidation:
    @patch("metadata.requests.get")
    def test_rejects_a_404_page(self, mock_get):
        mock_get.return_value = _image_response(
            b"<html>Not Found</html>", status=404, ctype="text/html",
        )
        assert metadata.get_artwork_from_url("https://x/600x600bb.jpg") is None

    @patch("metadata.requests.get")
    def test_rejects_a_200_html_page(self, mock_get):
        mock_get.return_value = _image_response(
            b"<html>oops</html>", ctype="text/html; charset=utf-8",
        )
        assert metadata.get_artwork_from_url("https://x/a.jpg") is None

    @patch("metadata.requests.get")
    def test_accepts_image_bytes_without_content_type(self, mock_get):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 10
        mock_get.return_value = _image_response(png, ctype=None)
        assert metadata.get_artwork_from_url("https://x/a.png") == png

    @patch("metadata.requests.get")
    def test_rejects_unknown_bytes_without_content_type(self, mock_get):
        mock_get.return_value = _image_response(b"garbage", ctype=None)
        assert metadata.get_artwork_from_url("https://x/a.png") is None

    @patch("metadata.requests.get")
    def test_deezer_skips_a_failed_cover_download(self, mock_get):
        mock_get.side_effect = [
            MagicMock(json=lambda: {
                "data": [
                    {"artist": {"name": "Zaho"}, "cover_xl": "https://a"},
                    {"artist": {"name": "Zaho"}, "cover_xl": "https://b"},
                ],
            }),
            _image_response(b"<html>404</html>", status=404, ctype="text/html"),
            _image_response(b"\xff\xd8\xffgood"),
        ]
        assert metadata.get_deezer_artwork("Zaho", "X") == b"\xff\xd8\xffgood"


class TestGetItunesArtwork:
    @patch("metadata.requests.get")
    def test_returns_artwork_data(self, mock_get):
        mock_get.side_effect = [
            MagicMock(
                json=lambda: {
                    "resultCount": 1,
                    "results": [
                        {"artworkUrl100": "http://img/100x100bb.jpg"}
                    ],
                }
            ),
            _image_response(b"image_data"),
        ]
        result = metadata.get_itunes_artwork("Artist", "Album")
        assert result == b"image_data"

    @patch("metadata.requests.get")
    def test_replaces_resolution_in_url(self, mock_get):
        mock_get.side_effect = [
            MagicMock(
                json=lambda: {
                    "resultCount": 1,
                    "results": [
                        {"artworkUrl100": "http://img/100x100bb.jpg"}
                    ],
                }
            ),
            _image_response(b"hires"),
        ]
        metadata.get_itunes_artwork("Artist", "Album")
        second_call_url = mock_get.call_args_list[1][0][0]
        assert "3000x3000" in second_call_url
        assert "100x100" not in second_call_url

    @patch("metadata.requests.get")
    def test_returns_none_on_no_results(self, mock_get):
        mock_get.return_value = MagicMock(
            json=lambda: {"resultCount": 0, "results": []}
        )
        assert metadata.get_itunes_artwork("Artist", "Album") is None

    @patch("metadata.requests.get")
    def test_returns_none_on_exception(self, mock_get):
        mock_get.side_effect = Exception("timeout")
        assert metadata.get_itunes_artwork("Artist", "Album") is None

    @patch("metadata.requests.get")
    def test_fetches_known_artwork_url(self, mock_get):
        mock_get.return_value = _image_response(b"cover")
        result = metadata.get_artwork_from_url(
            "https://is1-ssl.mzstatic.com/image/600x600bb.jpg"
        )
        assert result == b"cover"
        assert "3000x3000" in mock_get.call_args[0][0]

    @patch("metadata.requests.get")
    def test_known_artwork_url_rejects_non_http(self, mock_get):
        assert metadata.get_artwork_from_url("file:///tmp/cover.jpg") is None
        mock_get.assert_not_called()


class TestGetDeezerArtwork:
    @patch("metadata.requests.get")
    def test_returns_artwork_from_cover_xl(self, mock_get):
        mock_get.side_effect = [
            MagicMock(json=lambda: {
                "data": [
                    {
                        "title": "VERSATILE",
                        "artist": {"name": "Zaho"},
                        "cover_xl": "https://deezer.cdn/cover_xl.jpg",
                    },
                ],
            }),
            _image_response(b"deezer_cover"),
        ]
        result = metadata.get_deezer_artwork("Zaho", "VERSATILE")
        assert result == b"deezer_cover"
        second_url = mock_get.call_args_list[1][0][0]
        assert second_url == "https://deezer.cdn/cover_xl.jpg"

    @patch("metadata.requests.get")
    def test_skips_entries_with_wrong_artist(self, mock_get):
        mock_get.side_effect = [
            MagicMock(json=lambda: {
                "data": [
                    {
                        "title": "VERSATILE",
                        "artist": {"name": "Different Person"},
                        "cover_xl": "https://wrong",
                    },
                    {
                        "title": "VERSATILE",
                        "artist": {"name": "Zaho"},
                        "cover_xl": "https://right",
                    },
                ],
            }),
            _image_response(b"correct_cover"),
        ]
        result = metadata.get_deezer_artwork("Zaho", "VERSATILE")
        assert result == b"correct_cover"
        assert mock_get.call_args_list[1][0][0] == "https://right"

    @patch("metadata.requests.get")
    def test_returns_none_when_no_results(self, mock_get):
        mock_get.return_value = MagicMock(json=lambda: {"data": []})
        assert metadata.get_deezer_artwork("X", "Y") is None

    @patch("metadata.requests.get")
    def test_returns_none_on_exception(self, mock_get):
        mock_get.side_effect = Exception("network")
        assert metadata.get_deezer_artwork("X", "Y") is None


@patch("metadata.time.sleep", lambda *_: None)
class TestGetMusicbrainzRecordingArtist:
    def _ok(self, credits):
        return MagicMock(
            status_code=200, json=lambda: {"artist-credit": credits}
        )

    def test_returns_none_without_recording_id(self):
        assert metadata.get_musicbrainz_recording_artist(None) is None
        assert metadata.get_musicbrainz_recording_artist("") is None

    @patch("metadata.requests.get")
    def test_joins_artist_credit_phrase(self, mock_get):
        mock_get.return_value = self._ok([
            {"name": "Artist A", "joinphrase": " feat. "},
            {"name": "Artist B", "joinphrase": ""},
        ])
        result = metadata.get_musicbrainz_recording_artist("rec-1")
        assert result == "Artist A feat. Artist B"

    @patch("metadata.requests.get")
    def test_retries_on_503_and_succeeds(self, mock_get):
        mock_get.side_effect = [
            MagicMock(status_code=503, text="busy", headers={}),
            MagicMock(status_code=503, text="busy", headers={}),
            self._ok([{"name": "Zaho", "joinphrase": ""}]),
        ]
        result = metadata.get_musicbrainz_recording_artist("rec-1")
        assert result == "Zaho"
        assert mock_get.call_count == 3

    @patch("metadata.requests.get")
    def test_gives_up_after_configured_attempts(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=503, text="busy", headers={}
        )
        assert metadata.get_musicbrainz_recording_artist("rec-1") is None
        assert mock_get.call_count == metadata._MB_RETRY_ATTEMPTS

    @patch("metadata.requests.get")
    def test_retries_on_network_error(self, mock_get):
        mock_get.side_effect = [
            Exception("timeout"),
            self._ok([{"name": "Zaho", "joinphrase": ""}]),
        ]
        assert metadata.get_musicbrainz_recording_artist("rec-1") == "Zaho"
        assert mock_get.call_count == 2

    @patch("metadata.requests.get")
    def test_does_not_retry_on_404(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=404, text="not found", headers={}
        )
        assert metadata.get_musicbrainz_recording_artist("rec-1") is None
        assert mock_get.call_count == 1

    @patch("metadata.requests.get")
    def test_honours_retry_after_header(self, mock_get):
        mock_get.side_effect = [
            MagicMock(status_code=503, text="busy", headers={
                "Retry-After": "5",
            }),
            self._ok([{"name": "Zaho", "joinphrase": ""}]),
        ]
        with patch("metadata.time.sleep") as mock_sleep:
            assert metadata.get_musicbrainz_recording_artist("rec-1") == "Zaho"
        assert 5.0 in [c[0][0] for c in mock_sleep.call_args_list]

    @patch("metadata.requests.get")
    def test_caps_a_huge_retry_after(self, mock_get):
        mock_get.side_effect = [
            MagicMock(status_code=503, text="busy", headers={
                "Retry-After": "3600",
            }),
            self._ok([{"name": "Zaho", "joinphrase": ""}]),
        ]
        with patch("metadata.time.sleep") as mock_sleep:
            assert metadata.get_musicbrainz_recording_artist("rec-1") == "Zaho"
        assert max(c[0][0] for c in mock_sleep.call_args_list) <= 10

    @patch("metadata.requests.get")
    def test_returns_none_on_empty_credit(self, mock_get):
        mock_get.return_value = self._ok([])
        assert metadata.get_musicbrainz_recording_artist("rec-1") is None


class TestGetCoverArtArchiveArtwork:
    @patch("metadata.requests.get")
    def test_returns_artwork_via_musicbrainz_release(self, mock_get):
        # MusicBrainz returns a release id, then CAA returns image bytes.
        mock_get.side_effect = [
            MagicMock(status_code=200, json=lambda: {
                "releases": [
                    {
                        "id": "abc-uuid",
                        "artist-credit": [{"name": "Zaho"}],
                        "title": "VERSATILE",
                    },
                ],
            }),
            MagicMock(status_code=200, content=b"caa_image"),
        ]
        result = metadata.get_cover_art_archive_artwork("Zaho", "VERSATILE")
        assert result == b"caa_image"
        caa_url = mock_get.call_args_list[1][0][0]
        assert "coverartarchive.org/release/abc-uuid/front" in caa_url

    @patch("metadata.requests.get")
    def test_returns_none_when_musicbrainz_has_no_release(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200, json=lambda: {"releases": []}
        )
        result = metadata.get_cover_art_archive_artwork("X", "Y")
        assert result is None
        assert mock_get.call_count == 1

    @patch("metadata.requests.get")
    def test_returns_none_on_caa_404(self, mock_get):
        mock_get.side_effect = [
            MagicMock(status_code=200, json=lambda: {
                "releases": [
                    {
                        "id": "abc",
                        "artist-credit": [{"name": "X"}],
                    },
                ],
            }),
            MagicMock(status_code=404, content=b""),
        ]
        assert metadata.get_cover_art_archive_artwork("X", "Y") is None

    @patch("metadata.requests.get")
    def test_an_html_answer_is_not_a_cover(self, mock_get):
        mock_get.side_effect = [
            MagicMock(status_code=200, json=lambda: {
                "releases": [{"id": "abc", "artist-credit": [{"name": "X"}]}],
            }),
            MagicMock(
                status_code=200, content=b"<html>maintenance</html>",
                headers={"Content-Type": "text/html"},
            ),
        ]
        assert metadata.get_cover_art_archive_artwork("X", "Y") is None

    @patch("metadata.requests.get")
    def test_quotes_in_a_name_do_not_break_the_searches(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200, json=lambda: {"releases": [], "data": []},
        )
        artist, album = '"Weird Al" Yankovic', 'Say \\ "Hi"'
        metadata.get_cover_art_archive_artwork(artist, album)
        metadata.get_deezer_artwork(artist, album)
        sent = [c.kwargs["params"] for c in mock_get.call_args_list[:2]]
        assert sent[0]["query"] == 'artist:"Weird Al  Yankovic" AND release:"Say    Hi"'
        assert sent[1]["q"] == 'artist:"Weird Al  Yankovic" album:"Say    Hi"'

    @patch("metadata.requests.get")
    def test_sends_user_agent_to_musicbrainz(self, mock_get):
        # MusicBrainz mandates a User-Agent header.
        mock_get.return_value = MagicMock(json=lambda: {"releases": []})
        metadata.get_cover_art_archive_artwork("X", "Y")
        first_call = mock_get.call_args_list[0]
        assert "User-Agent" in (first_call.kwargs.get("headers") or {})


class TestTagMp3:
    @patch("metadata.get_monitored_release")
    def test_tags_mp3_file(self, mock_release, tmp_path):
        """Test tagging a real MP3 file with metadata."""
        from mutagen.mp3 import MP3

        mp3_path = _create_minimal_mp3(tmp_path / "test.mp3")
        mock_release.return_value = {
            "foreignReleaseId": "rel-123",
            "country": "US",
        }

        track_info = {
            "title": "Test Song",
            "trackNumber": "3",
            "foreignRecordingId": "rec-456",
        }
        album_info = {
            "title": "Test Album",
            "artist": {
                "artistName": "Test Artist",
                "foreignArtistId": "art-789",
            },
            "releaseDate": "2024-01-15",
            "trackCount": 10,
            "foreignAlbumId": "alb-012",
            "releases": [{"monitored": True}],
        }

        result = metadata.tag_mp3(str(mp3_path), track_info, album_info, None)
        assert result is True

        audio = MP3(str(mp3_path))
        assert str(audio.tags["TIT2"]) == "Test Song"
        assert str(audio.tags["TPE1"]) == "Test Artist"
        assert str(audio.tags["TALB"]) == "Test Album"
        assert str(audio.tags["TDRC"]) == "2024"
        assert str(audio.tags["TRCK"]) == "3/10"

    @patch("metadata.get_monitored_release")
    def test_tags_with_cover_data(self, mock_release, tmp_path):
        mp3_path = _create_minimal_mp3(tmp_path / "cover.mp3")
        mock_release.return_value = None

        track_info = {"title": "Song", "trackNumber": "1"}
        album_info = {
            "title": "Album",
            "artist": {"artistName": "Artist"},
            "releaseDate": "2023-06-01",
            "trackCount": 5,
        }

        result = metadata.tag_mp3(
            str(mp3_path), track_info, album_info, b"fake_cover"
        )
        assert result is True

        from mutagen.mp3 import MP3

        audio = MP3(str(mp3_path))
        apic_frames = audio.tags.getall("APIC")
        assert len(apic_frames) == 1
        assert apic_frames[0].data == b"fake_cover"
        assert apic_frames[0].mime == "image/jpeg"

        metadata.tag_mp3(str(mp3_path), track_info, album_info, metadata._PNG_MAGIC + b"x")
        assert MP3(str(mp3_path)).tags.getall("APIC")[0].mime == "image/png"

    def test_returns_false_on_invalid_file(self, tmp_path):
        bad_file = tmp_path / "not_mp3.txt"
        bad_file.write_text("not an mp3")
        result = metadata.tag_mp3(
            str(bad_file),
            {"title": "X", "trackNumber": "1"},
            {
                "title": "A",
                "artist": {"artistName": "B"},
                "releaseDate": "2024",
                "trackCount": 1,
            },
            None,
        )
        assert result is False


class TestTagM4a:
    @patch("metadata.get_monitored_release")
    @patch("metadata.MP4")
    def test_tags_m4a_file(self, mock_mp4_cls, mock_release):
        store = {}
        mock_audio = MagicMock()
        mock_audio.__setitem__ = lambda self, k, v: store.update({k: v})
        mock_audio.__getitem__ = lambda self, k: store[k]
        mock_mp4_cls.return_value = mock_audio
        mock_release.return_value = {
            "foreignReleaseId": "rel-123",
            "country": "US",
        }

        track_info = {
            "title": "Test Song",
            "trackNumber": "3",
            "foreignRecordingId": "rec-456",
        }
        album_info = {
            "title": "Test Album",
            "artist": {
                "artistName": "Test Artist",
                "foreignArtistId": "art-789",
            },
            "releaseDate": "2024-01-15",
            "trackCount": 10,
            "foreignAlbumId": "alb-012",
            "releases": [{"monitored": True}],
        }

        result = metadata.tag_m4a("/fake/path.m4a", track_info, album_info, None)
        assert result is True
        mock_audio.save.assert_called_once()
        assert store["\xa9nam"] == ["Test Song"]
        assert store["\xa9ART"] == ["Test Artist"]
        assert store["aART"] == ["Test Artist"]
        assert store["\xa9alb"] == ["Test Album"]
        assert store["\xa9day"] == ["2024"]
        assert store["trkn"] == [(3, 10)]

    @patch("metadata.get_monitored_release")
    @patch("metadata.MP4")
    def test_tags_m4a_with_cover(self, mock_mp4_cls, mock_release):
        store = {}
        mock_audio = MagicMock()
        mock_audio.__setitem__ = lambda self, k, v: store.update({k: v})
        mock_mp4_cls.return_value = mock_audio
        mock_release.return_value = None

        track_info = {"title": "Song", "trackNumber": "1"}
        album_info = {
            "title": "Album",
            "artist": {"artistName": "Artist"},
            "releaseDate": "2023-01-01",
            "trackCount": 5,
        }

        result = metadata.tag_m4a("/fake/path.m4a", track_info, album_info, b"cover")
        assert result is True
        assert len(store["covr"]) == 1

    @patch("metadata.MP4")
    def test_returns_false_on_exception(self, mock_mp4_cls):
        mock_mp4_cls.side_effect = Exception("bad file")
        result = metadata.tag_m4a(
            "/fake/bad.m4a",
            {"title": "X", "trackNumber": "1"},
            {"title": "A", "artist": {"artistName": "B"}, "releaseDate": "2024", "trackCount": 1},
            None,
        )
        assert result is False


class TestTagAudioFileDispatch:
    @patch("metadata.tag_opus")
    def test_dispatches_opus(self, mock_opus):
        mock_opus.return_value = True
        metadata.tag_audio_file("/path/file.opus", {}, {}, None)
        mock_opus.assert_called_once()

    @patch("metadata.tag_m4a")
    def test_dispatches_m4a(self, mock_m4a):
        mock_m4a.return_value = True
        metadata.tag_audio_file("/path/file.m4a", {}, {}, None)
        mock_m4a.assert_called_once()

    @patch("metadata.tag_mp3")
    def test_dispatches_mp3(self, mock_mp3):
        mock_mp3.return_value = True
        metadata.tag_audio_file("/path/file.mp3", {}, {}, None)
        mock_mp3.assert_called_once()


def _create_minimal_mp3(path):
    """Create a minimal valid MP3 file for testing."""
    # Minimal MP3 frame: MPEG1 Layer3, 128kbps, 44100Hz, stereo
    # Frame header + enough padding for mutagen to accept it
    frame_header = bytes(
        [0xFF, 0xFB, 0x90, 0x00]
    )  # sync, MPEG1/Layer3/128k/44.1k
    frame_data = b"\x00" * 413  # pad to full frame size (417 bytes total)
    # Write multiple frames so mutagen recognizes it
    with open(str(path), "wb") as f:
        for _ in range(10):
            f.write(frame_header + frame_data)
    return path


class TestWriteLyricsSidecar:
    @patch("metadata.requests.get")
    def test_writes_synced_lrc(self, mock_get, tmp_path):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"syncedLyrics": "[00:01.00] Hello", "plainLyrics": "Hello"},
        )
        audio = tmp_path / "01 - Song.m4a"
        audio.write_bytes(b"x")
        result = metadata.write_lyrics_sidecar(str(audio), "Artist", "Song")
        assert result == str(tmp_path / "01 - Song.lrc")
        assert (tmp_path / "01 - Song.lrc").read_text() == "[00:01.00] Hello"

    @patch("metadata.requests.get")
    def test_falls_back_to_plain_lyrics(self, mock_get, tmp_path):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"syncedLyrics": None, "plainLyrics": "Just text"},
        )
        audio = tmp_path / "a.mp3"
        audio.write_bytes(b"x")
        assert metadata.write_lyrics_sidecar(str(audio), "A", "B") is not None
        assert (tmp_path / "a.lrc").read_text() == "Just text"

    @patch("metadata.requests.get")
    def test_none_on_404(self, mock_get, tmp_path):
        mock_get.return_value = MagicMock(status_code=404)
        assert metadata.write_lyrics_sidecar(
            str(tmp_path / "a.mp3"), "A", "B"
        ) is None
        assert not (tmp_path / "a.lrc").exists()

    @patch("metadata.requests.get")
    def test_none_when_lyrics_empty(self, mock_get, tmp_path):
        mock_get.return_value = MagicMock(
            status_code=200, json=lambda: {"syncedLyrics": "", "plainLyrics": ""}
        )
        assert metadata.write_lyrics_sidecar(
            str(tmp_path / "a.mp3"), "A", "B"
        ) is None

    def test_none_without_artist_or_title(self):
        assert metadata.write_lyrics_sidecar("/x.mp3", "", "Song") is None
        assert metadata.write_lyrics_sidecar("/x.mp3", "Artist", "") is None


class TestReplayGain:
    @patch("metadata.subprocess.run")
    def test_measure_loudness_parses_json(self, mock_run):
        mock_run.return_value = MagicMock(
            stderr='junk\n{\n  "input_i" : "-20.00",\n'
                   '  "input_tp" : "-1.00"\n}\n'
        )
        assert metadata._measure_loudness("x.mp3") == (-20.0, -1.0)

    @patch("metadata.subprocess.run")
    def test_measure_loudness_bad_output(self, mock_run):
        mock_run.return_value = MagicMock(stderr="no json here")
        assert metadata._measure_loudness("x.mp3") is None

    @patch("metadata._measure_loudness", return_value=(-20.0, -1.0))
    @patch("metadata.MP3")
    def test_writes_replaygain_mp3_tags(self, mock_mp3, _measure, tmp_path):
        audio = MagicMock()
        audio.tags = MagicMock()
        mock_mp3.return_value = audio
        f = tmp_path / "track.mp3"
        f.write_bytes(b"x")
        assert metadata.apply_replaygain_tags(str(f)) == "2.00 dB"
        assert audio.tags.add.call_count == 2
        audio.save.assert_called_once()

    @patch("metadata._measure_loudness", return_value=(-20.0, -1.0))
    def test_replaygain_keeps_mp3_at_id3v23(self, _measure, tmp_path):
        from mutagen.id3 import ID3

        mp3_path = _create_minimal_mp3(tmp_path / "rg.mp3")
        assert metadata.tag_mp3(
            str(mp3_path),
            {"title": "T", "trackNumber": "1"},
            {"title": "A", "artist": {"artistName": "Ar"}, "trackCount": 1},
            None,
        ) is True
        assert ID3(str(mp3_path)).version[:2] == (2, 3)
        assert metadata.apply_replaygain_tags(str(mp3_path)) == "2.00 dB"
        assert ID3(str(mp3_path)).version[:2] == (2, 3)

    @patch("metadata._measure_loudness", return_value=None)
    def test_replaygain_none_when_measure_fails(self, _measure, tmp_path):
        f = tmp_path / "track.mp3"
        f.write_bytes(b"x")
        assert metadata.apply_replaygain_tags(str(f)) is None


class TestMusicBrainzFrames:
    """The recording MBID and the release-track MBID are different ids (#93).

    ``foreignRecordingId`` identifies the recording; ``foreignTrackId``
    identifies its slot in a specific release's tracklist. Writing the
    former into "MusicBrainz Release Track Id" makes taggers that validate
    it against the release tracklist refuse the file.
    """

    TRACK = {
        "title": "Find My Name",
        "trackNumber": "1",
        "foreignRecordingId": "4a106fab-8841-4d7e-a028-bc2a61228dbd",
        "foreignTrackId": "49f1df87-7cde-4186-9178-bcbd8c3cb7d5",
    }
    ALBUM = {
        "title": "Test Album",
        "artist": {"artistName": "Test Artist", "foreignArtistId": "art-789"},
        "releaseDate": "2024-01-15",
        "trackCount": 10,
        "foreignAlbumId": "rg-012",
        "releases": [{"monitored": True}],
    }
    RELEASE = {
        "foreignReleaseId": "d638506c-0087-4754-9ed5-b9373ce0320d",
        "country": "US",
    }

    @staticmethod
    def _txxx(mp3_path):
        from mutagen.mp3 import MP3

        audio = MP3(str(mp3_path))
        return {
            f.desc: str(f.text[0])
            for f in audio.tags.getall("TXXX")
            if f.text
        }

    def _tag(self, tmp_path, track=None, name="t.mp3"):
        mp3_path = _create_minimal_mp3(tmp_path / name)
        assert metadata.tag_mp3(
            str(mp3_path), track or self.TRACK, self.ALBUM, None
        ) is True
        return mp3_path

    @patch("metadata.get_monitored_release")
    def test_mp3_release_track_frame_holds_the_release_track_id(
        self, mock_release, tmp_path
    ):
        mock_release.return_value = self.RELEASE
        frames = self._txxx(self._tag(tmp_path))
        assert (
            frames["MusicBrainz Release Track Id"]
            == self.TRACK["foreignTrackId"]
        )
        assert (
            frames["MusicBrainz Recording Id"]
            == self.TRACK["foreignRecordingId"]
        )
        assert (
            frames["MusicBrainz Release Track Id"]
            != frames["MusicBrainz Recording Id"]
        )

    @patch("metadata.get_monitored_release")
    def test_mp3_recording_id_also_goes_to_ufid(self, mock_release, tmp_path):
        from mutagen.mp3 import MP3

        mock_release.return_value = self.RELEASE
        audio = MP3(str(self._tag(tmp_path)))
        ufid = audio.tags.getall("UFID:http://musicbrainz.org")
        assert len(ufid) == 1
        assert (
            ufid[0].data.decode() == self.TRACK["foreignRecordingId"]
        )

    @patch("metadata.get_monitored_release")
    def test_mp3_uses_picard_frame_names(self, mock_release, tmp_path):
        """Picard reads these exact descriptions; the old ones were ignored."""
        mock_release.return_value = self.RELEASE
        frames = self._txxx(self._tag(tmp_path))
        assert frames["MusicBrainz Release Group Id"] == "rg-012"
        assert frames["MusicBrainz Album Release Country"] == "US"
        assert "MusicBrainz Album Release Group Id" not in frames
        assert "MusicBrainz Release Country" not in frames

    @patch("metadata.get_monitored_release")
    def test_mp3_writes_album_artist_id(self, mock_release, tmp_path):
        mock_release.return_value = self.RELEASE
        frames = self._txxx(self._tag(tmp_path))
        assert frames["MusicBrainz Album Artist Id"] == "art-789"
        assert frames["MusicBrainz Artist Id"] == "art-789"

    @patch("metadata.get_monitored_release")
    def test_mp3_omits_release_track_frame_when_lidarr_has_no_track_id(
        self, mock_release, tmp_path
    ):
        """A missing foreignTrackId must not fall back to the recording id."""
        mock_release.return_value = self.RELEASE
        track = {k: v for k, v in self.TRACK.items() if k != "foreignTrackId"}
        frames = self._txxx(self._tag(tmp_path, track=track))
        assert "MusicBrainz Release Track Id" not in frames
        assert (
            frames["MusicBrainz Recording Id"]
            == self.TRACK["foreignRecordingId"]
        )

    @patch("metadata.get_monitored_release")
    def test_mp3_retag_replaces_frames_written_by_older_versions(
        self, mock_release, tmp_path
    ):
        from mutagen.id3 import TXXX
        from mutagen.mp3 import MP3

        mock_release.return_value = self.RELEASE
        mp3_path = _create_minimal_mp3(tmp_path / "legacy.mp3")
        audio = MP3(str(mp3_path))
        audio.add_tags()
        for desc, text in (
            ("MusicBrainz Release Track Id", "4a106fab-8841-4d7e-a028-bc2a61228dbd"),
            ("MusicBrainz Release Country", "GB"),
            ("MusicBrainz Album Release Group Id", "rg-old"),
        ):
            audio.tags.add(TXXX(encoding=3, desc=desc, text=text))
        audio.save(v2_version=3)

        assert metadata.tag_mp3(
            str(mp3_path), self.TRACK, self.ALBUM, None
        ) is True

        frames = self._txxx(mp3_path)
        assert (
            frames["MusicBrainz Release Track Id"]
            == self.TRACK["foreignTrackId"]
        )
        assert "MusicBrainz Release Country" not in frames
        assert "MusicBrainz Album Release Group Id" not in frames
        assert frames["MusicBrainz Album Release Country"] == "US"
        assert frames["MusicBrainz Release Group Id"] == "rg-012"

    @patch("metadata.get_monitored_release")
    def test_mp3_retag_drops_a_stale_release_track_frame(
        self, mock_release, tmp_path
    ):
        """Without a release-track id the wrong old value must not survive."""
        from mutagen.id3 import TXXX
        from mutagen.mp3 import MP3

        mock_release.return_value = self.RELEASE
        mp3_path = _create_minimal_mp3(tmp_path / "stale.mp3")
        audio = MP3(str(mp3_path))
        audio.add_tags()
        audio.tags.add(
            TXXX(
                encoding=3,
                desc="MusicBrainz Release Track Id",
                text="4a106fab-8841-4d7e-a028-bc2a61228dbd",
            )
        )
        audio.save(v2_version=3)

        track = {k: v for k, v in self.TRACK.items() if k != "foreignTrackId"}
        assert metadata.tag_mp3(str(mp3_path), track, self.ALBUM, None) is True
        assert "MusicBrainz Release Track Id" not in self._txxx(mp3_path)

    @patch("metadata.get_monitored_release")
    @patch("metadata.MP4")
    def test_m4a_separates_the_two_ids(self, mock_mp4_cls, mock_release):
        store = {}
        mock_audio = MagicMock()
        mock_audio.__setitem__ = lambda self, k, v: store.update({k: v})
        mock_audio.__contains__ = lambda self, k: k in store
        mock_mp4_cls.return_value = mock_audio
        mock_release.return_value = self.RELEASE

        assert metadata.tag_m4a(
            "/fake/path.m4a", self.TRACK, self.ALBUM, None
        ) is True

        def freeform(desc):
            return bytes(store[f"----:com.apple.iTunes:{desc}"][0]).decode()

        assert (
            freeform("MusicBrainz Release Track Id")
            == self.TRACK["foreignTrackId"]
        )
        assert (
            freeform("MusicBrainz Track Id")
            == self.TRACK["foreignRecordingId"]
        )
        assert "----:com.apple.iTunes:MusicBrainz Recording Id" not in store
        assert freeform("MusicBrainz Release Group Id") == "rg-012"
        assert freeform("MusicBrainz Album Release Country") == "US"
        assert freeform("MusicBrainz Album Artist Id") == "art-789"
        assert (
            "----:com.apple.iTunes:MusicBrainz Release Country" not in store
        )
        assert (
            "----:com.apple.iTunes:MusicBrainz Album Release Group Id"
            not in store
        )

    @patch("metadata.get_monitored_release")
    def test_m4a_retag_uses_picard_recording_key(self, mock_release, tmp_path):
        from mutagen.mp4 import MP4, MP4FreeForm

        m4a = tmp_path / "t.m4a"
        shutil.copyfile(
            os.path.join(os.path.dirname(__file__), "fixtures", "audio", "silence.m4a"),
            m4a,
        )
        old = "----:com.apple.iTunes:MusicBrainz Recording Id"
        audio = MP4(str(m4a))
        audio[old] = [MP4FreeForm(b"stale-recording")]
        audio.save()

        mock_release.return_value = self.RELEASE
        assert metadata.tag_m4a(str(m4a), self.TRACK, self.ALBUM, None) is True

        tags = MP4(str(m4a)).tags
        assert old not in tags
        assert bytes(
            tags["----:com.apple.iTunes:MusicBrainz Track Id"][0]
        ).decode() == self.TRACK["foreignRecordingId"]
        assert bytes(
            tags["----:com.apple.iTunes:MusicBrainz Release Track Id"][0]
        ).decode() == self.TRACK["foreignTrackId"]

    @patch("metadata.get_monitored_release")
    @patch("metadata.MP4")
    def test_m4a_without_release_still_writes_recording_id(
        self, mock_mp4_cls, mock_release,
    ):
        store = {}
        mock_audio = MagicMock()
        mock_audio.__setitem__ = lambda self, k, v: store.update({k: v})
        mock_mp4_cls.return_value = mock_audio
        mock_release.return_value = None

        assert metadata.tag_m4a(
            "/fake/path.m4a", self.TRACK, self.ALBUM, None
        ) is True
        assert list(store) == [
            "\xa9nam", "\xa9ART", "aART", "\xa9alb", "\xa9day", "trkn",
            "----:com.apple.iTunes:MusicBrainz Track Id",
        ]

    @patch("metadata.get_monitored_release")
    @patch("metadata.OggOpus")
    def test_opus_keeps_vorbis_naming(self, mock_opus_cls, mock_release):
        """On disk a Vorbis ``musicbrainz_trackid`` is the recording MBID.

        Picard maps the file's ``musicbrainz_trackid`` to its internal
        ``musicbrainz_recordingid`` and uses ``musicbrainz_releasetrackid``
        for the release-track id, the opposite of the ID3 naming.
        """
        store = {}
        mock_audio = MagicMock()
        mock_audio.__setitem__ = lambda self, k, v: store.update({k: v})
        mock_opus_cls.return_value = mock_audio
        mock_release.return_value = self.RELEASE

        assert metadata.tag_opus(
            "/fake/path.opus", self.TRACK, self.ALBUM, None
        ) is True

        assert store["musicbrainz_trackid"] == [
            self.TRACK["foreignRecordingId"]
        ]
        assert store["musicbrainz_releasetrackid"] == [
            self.TRACK["foreignTrackId"]
        ]
        assert store["musicbrainz_albumartistid"] == ["art-789"]
        assert store["musicbrainz_artistid"] == ["art-789"]
        assert store["releasecountry"] == ["US"]


class TestEnsureArtistImage:
    class Resp:
        def __init__(self, status=200, content=b"\xff\xd8\xff\xe0JPEG", ctype="image/jpeg"):
            self.status_code = status
            self.content = content
            self.headers = {"Content-Type": ctype}

    def test_existing_image_is_left_alone(self, tmp_path, monkeypatch):
        import metadata
        (tmp_path / "Folder.JPG").write_bytes(b"old")
        monkeypatch.setattr(metadata.requests, "get", lambda *a, **k: pytest.fail("no download"))
        assert metadata.ensure_artist_image(str(tmp_path), "A", ["https://x/y.jpg"]) == "exists"
        assert not (tmp_path / "artist.jpg").exists()

    def test_downloads_first_working_url(self, tmp_path, monkeypatch):
        import metadata
        seen = []

        def fake_get(url, **k):
            seen.append(url)
            return self.Resp(404) if "bad" in url else self.Resp()

        monkeypatch.setattr(metadata.requests, "get", fake_get)
        result = metadata.ensure_artist_image(
            str(tmp_path), "A", ["/MediaCover/1/poster.jpg", "https://img/bad.jpg", "https://img/good.jpg"],
        )
        assert result == "saved"
        assert seen == ["https://img/bad.jpg", "https://img/good.jpg"]
        assert (tmp_path / "artist.jpg").read_bytes().startswith(b"\xff\xd8")
        assert (tmp_path / "folder.jpg").exists()

    def test_falls_back_to_deezer_then_callables(self, tmp_path, monkeypatch):
        import metadata
        order = []
        monkeypatch.setattr(metadata, "get_deezer_artist_image", lambda name: order.append("deezer") or None)
        monkeypatch.setattr(metadata.requests, "get", lambda url, **k: order.append(url) or self.Resp())
        result = metadata.ensure_artist_image(
            str(tmp_path), "Zo killeuh", [], fallbacks=(lambda: "https://yt3.googleusercontent.com/a=w1200-h1200",),
        )
        assert result == "saved"
        assert order == ["deezer", "https://yt3.googleusercontent.com/a=w1200-h1200"]

    def test_nothing_found(self, tmp_path, monkeypatch):
        import metadata
        monkeypatch.setattr(metadata.requests, "get", lambda *a, **k: self.Resp(200, b"<html>", "text/html"))
        assert metadata.ensure_artist_image(str(tmp_path), "A", ["https://x/y"]) == "missing"
        assert list(tmp_path.iterdir()) == []

    def test_missing_folder(self, tmp_path):
        import metadata
        assert metadata.ensure_artist_image(str(tmp_path / "nope"), "A") == "missing"

    @pytest.mark.real_artist_image
    def test_deezer_artist_exact_name_only(self, monkeypatch):
        import metadata
        real = metadata.get_deezer_artist_image
        calls = []

        class JsonResp:
            def json(self):
                return {"data": [
                    {"name": "Oasis Tribute", "picture_xl": "https://e/tribute.jpg"},
                    {"name": "OASIS", "picture_xl": "https://e/oasis.jpg"},
                ]}

        def fake_get(url, **k):
            calls.append(url)
            return JsonResp() if "search" in url else self.Resp()

        monkeypatch.setattr(metadata.requests, "get", fake_get)
        assert real("Oasis").startswith(b"\xff\xd8")
        assert calls[-1] == "https://e/oasis.jpg"


class TestDiscNumberTag:
    """A multi-disc album gets a disc tag; on its own, track 1 of disc 2
    would read as track 1 of the album."""

    TRACK = {"title": "Intro", "trackNumber": "1", "mediumNumber": 2}

    @staticmethod
    def _album(media):
        return {
            "title": "A", "artist": {"artistName": "Art"},
            "releaseDate": "2020-01-01", "trackCount": 4,
            "tracks": [{"mediumNumber": m} for m in media],
        }

    @patch("metadata.get_monitored_release", return_value=None)
    def test_mp3_multi_disc_writes_tpos(self, _rel, tmp_path):
        from mutagen.mp3 import MP3
        path = _create_minimal_mp3(tmp_path / "t.mp3")
        assert metadata.tag_mp3(str(path), self.TRACK, self._album([1, 1, 2, 2]), None)
        tags = MP3(str(path)).tags
        assert str(tags["TPOS"]) == "2/2"
        assert str(tags["TRCK"]) == "1/4"

    @patch("metadata.get_monitored_release", return_value=None)
    def test_mp3_single_disc_has_no_tpos(self, _rel, tmp_path):
        from mutagen.mp3 import MP3
        path = _create_minimal_mp3(tmp_path / "t.mp3")
        track = dict(self.TRACK, mediumNumber=1)
        assert metadata.tag_mp3(str(path), track, self._album([1, 1]), None)
        assert "TPOS" not in MP3(str(path)).tags

    @staticmethod
    def _store(mock_cls):
        store = {}
        mock_audio = MagicMock()
        mock_audio.__setitem__ = lambda self, k, v: store.update({k: v})
        mock_audio.__getitem__ = lambda self, k: store[k]
        mock_cls.return_value = mock_audio
        return store

    @patch("metadata.get_monitored_release", return_value=None)
    @patch("metadata.MP4")
    def test_m4a_multi_disc_writes_disk(self, mock_mp4, _rel):
        store = self._store(mock_mp4)
        metadata.tag_m4a("/f.m4a", self.TRACK, self._album([1, 2]), None)
        assert store["disk"] == [(2, 2)]

    @patch("metadata.get_monitored_release", return_value=None)
    @patch("metadata.OggOpus")
    def test_opus_multi_disc_writes_discnumber(self, mock_opus, _rel):
        store = self._store(mock_opus)
        metadata.tag_opus("/f.opus", self.TRACK, self._album([1, 2]), None)
        assert store["discnumber"] == ["2"]
        assert store["disctotal"] == ["2"]


class TestApplyFileExtras:
    @patch("metadata.apply_replaygain_tags")
    @patch("metadata.write_lyrics_sidecar")
    def test_runs_only_the_enabled_extras(self, lyrics, rg):
        metadata.apply_file_extras("/f.mp3", {}, artist="A", title="T")
        lyrics.assert_not_called()
        rg.assert_not_called()

        metadata.apply_file_extras(
            "/f.mp3", {"save_lyrics": True, "apply_replaygain": True},
            artist="A", title="T", album="Al", duration=200,
        )
        lyrics.assert_called_once_with("/f.mp3", "A", "T", "Al", 200)
        rg.assert_called_once_with("/f.mp3")

    @patch("metadata.apply_replaygain_tags", side_effect=RuntimeError("x"))
    @patch("metadata.write_lyrics_sidecar", side_effect=RuntimeError("x"))
    def test_failures_never_fail_the_track(self, lyrics, rg):
        metadata.apply_file_extras(
            "/f.mp3", {"save_lyrics": True, "apply_replaygain": True},
            artist="A", title="T",
        )
        rg.assert_called_once()


class TestTrackArtist:
    @pytest.mark.parametrize("track_extra, expected", [
        ({}, "Album Artist"),
        ({"trackArtist": "Guest Singer"}, "Guest Singer"),
    ])
    def test_mp3_track_artist(self, tmp_path, track_extra, expected):
        from mutagen.mp3 import MP3

        mp3_path = _create_minimal_mp3(tmp_path / "t.mp3")
        track_info = {"title": "Song", "trackNumber": "1", **track_extra}
        album_info = {"title": "Mix", "artist": {"artistName": "Album Artist"}, "trackCount": 1}
        assert metadata.tag_mp3(str(mp3_path), track_info, album_info, None) is True
        audio = MP3(str(mp3_path))
        assert str(audio.tags["TPE1"]) == expected
        assert str(audio.tags["TPE2"]) == "Album Artist"



class TestTrackTotalFromLidarrAlbum:
    """Lidarr's album resource has no ``trackCount`` (it is in ``statistics``
    and on the releases), so the track total used to be written as 0:
    "1/0" in TRCK, (1, 0) in trkn, "1/0" in tracknumber."""

    @staticmethod
    def _album(media, **extra):
        album = {
            "title": "A", "artist": {"artistName": "Art"},
            "releaseDate": "2020-01-01",
            "statistics": {"trackCount": len(media)},
            "tracks": [{"mediumNumber": m} for m in media],
        }
        album.update(extra)
        return album

    @staticmethod
    def _track(**kw):
        return dict({"title": "T", "trackNumber": "1", "mediumNumber": 1}, **kw)

    @staticmethod
    def _store(mock_cls):
        store = {}
        mock_audio = MagicMock()
        mock_audio.__setitem__ = lambda self, k, v: store.update({k: v})
        mock_audio.__getitem__ = lambda self, k: store[k]
        mock_cls.return_value = mock_audio
        return store

    @patch("metadata.get_monitored_release", return_value=None)
    def test_single_is_one_of_one(self, _rel, tmp_path):
        from mutagen.mp3 import MP3
        path = _create_minimal_mp3(tmp_path / "t.mp3")
        assert metadata.tag_mp3(str(path), self._track(), self._album([1]), None)
        assert str(MP3(str(path)).tags["TRCK"]) == "1/1"

    @patch("metadata.get_monitored_release", return_value=None)
    def test_multi_disc_counts_the_tracks_on_that_disc(self, _rel, tmp_path):
        from mutagen.mp3 import MP3
        path = _create_minimal_mp3(tmp_path / "t.mp3")
        album = self._album([1, 1, 1, 2, 2])
        track = self._track(mediumNumber=2, trackNumber="2")
        assert metadata.tag_mp3(str(path), track, album, None)
        tags = MP3(str(path)).tags
        assert str(tags["TRCK"]) == "2/2"
        assert str(tags["TPOS"]) == "2/2"

    @patch("metadata.get_monitored_release", return_value=None)
    @patch("metadata.MP4")
    def test_m4a_writes_the_real_total(self, mock_mp4, _rel):
        store = self._store(mock_mp4)
        metadata.tag_m4a("/f.m4a", self._track(), self._album([1, 1, 1]), None)
        assert store["trkn"] == [(1, 3)]

    @patch("metadata.get_monitored_release", return_value=None)
    @patch("metadata.OggOpus")
    def test_opus_writes_the_real_total(self, mock_opus, _rel):
        store = self._store(mock_opus)
        metadata.tag_opus("/f.opus", self._track(), self._album([1, 1, 1]), None)
        assert store["tracknumber"] == ["1/3"]

    @patch("metadata.get_monitored_release", return_value=None)
    @patch("metadata.OggOpus")
    def test_opus_multi_disc_total_is_per_disc(self, mock_opus, _rel):
        store = self._store(mock_opus)
        track = self._track(mediumNumber=2, trackNumber="1")
        metadata.tag_opus("/f.opus", track, self._album([1, 1, 1, 2]), None)
        assert store["tracknumber"] == ["1/1"]
        assert store["discnumber"] == ["2"] and store["disctotal"] == ["2"]

    @patch("metadata.get_monitored_release", return_value={"trackCount": 9})
    def test_without_a_tracklist_the_monitored_release_gives_the_total(
        self, _rel, tmp_path,
    ):
        from mutagen.mp3 import MP3
        path = _create_minimal_mp3(tmp_path / "t.mp3")
        album = {"title": "A", "artist": {"artistName": "Art"}}
        assert metadata.tag_mp3(str(path), self._track(), album, None)
        assert str(MP3(str(path)).tags["TRCK"]) == "1/9"

    @patch("metadata.get_monitored_release", return_value=None)
    def test_statistics_are_the_last_resort(self, _rel, tmp_path):
        from mutagen.mp3 import MP3
        path = _create_minimal_mp3(tmp_path / "t.mp3")
        album = {"title": "A", "artist": {"artistName": "Art"},
                 "statistics": {"trackCount": 7}}
        assert metadata.tag_mp3(str(path), self._track(), album, None)
        assert str(MP3(str(path)).tags["TRCK"]) == "1/7"

    @patch("metadata.get_monitored_release", return_value=None)
    def test_an_explicit_track_count_still_wins(self, _rel, tmp_path):
        from mutagen.mp3 import MP3
        path = _create_minimal_mp3(tmp_path / "t.mp3")
        album = self._album([1, 1], trackCount=12)
        assert metadata.tag_mp3(str(path), self._track(), album, None)
        assert str(MP3(str(path)).tags["TRCK"]) == "1/12"
