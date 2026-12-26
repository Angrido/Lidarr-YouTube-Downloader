"""Tests for processing module."""

import os
from unittest.mock import patch

import pytest

import db
import models
from models import CandidateOutcome


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "test.db")
    monkeypatch.setattr("db.DB_PATH", db_path)
    db.init_db()
    yield db_path
    db.close_db()


def _make_album_ctx(**overrides):
    """Build a default album_ctx dict, overriding any keys."""
    ctx = {
        "artist_name": "Artist",
        "album_title": "Album",
        "album_id": 42,
        "album_mbid": "mbid",
        "artist_mbid": "artist_mbid",
        "cover_data": None,
        "cover_url": "",
        "lidarr_album_path": "",
    }
    ctx.update(overrides)
    return ctx


class TestDownloadTracks:
    """_download_tracks calls add_track_download per track."""

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
    })
    def test_success_records_track_download(
        self, mock_config, mock_tag, mock_dl_candidate, mock_search,
        tmp_path,
    ):
        from processing import _download_tracks, download_process

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Test Track",
            "trackNumber": 1,
            "duration": 240000,
        }
        album = {"tracks": [track]}

        mock_search.return_value = [
            {"url": "https://youtube.com/watch?v=abc",
             "title": "Artist - Test Track", "duration": 240,
             "score": 0.92, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        download_process["stop"] = False
        download_process["tracks"] = [
            {"track_title": track["title"],
             "track_number": int(track["trackNumber"]),
             "status": "pending", "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        download_process["current_track_index"] = -1

        album_ctx = _make_album_ctx(
            cover_url="http://cover.jpg",
            lidarr_album_path="/music/a",
        )
        failed, _, size, _stats = _download_tracks(
            [track], album_path, album, album_ctx,
        )

        assert len(failed) == 0
        tracks = models.get_track_downloads_for_album(42)
        assert len(tracks) == 1
        assert tracks[0]["success"] == 1
        assert tracks[0]["youtube_url"] == (
            "https://youtube.com/watch?v=abc"
        )
        download_process["tracks"] = []
        download_process["current_track_index"] = -1

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
    })
    def test_failure_records_track_download(
        self, mock_config, mock_dl_candidate, mock_search, tmp_path,
    ):
        from processing import _download_tracks, download_process

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Failed Track",
            "trackNumber": 1,
            "duration": 240000,
        }

        mock_search.return_value = [
            {"url": "url_1", "title": "Failed Track",
             "duration": 240, "score": 0.7, "channel": "Ch"},
        ]
        mock_dl_candidate.return_value = {
            "success": False,
            "error_message": "No suitable match",
        }

        download_process["stop"] = False
        download_process["tracks"] = [
            {"track_title": track["title"],
             "track_number": int(track["trackNumber"]),
             "status": "pending", "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        download_process["current_track_index"] = -1

        failed, _, size, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 1
        tracks = models.get_track_downloads_for_album(42)
        assert len(tracks) == 1
        assert tracks[0]["success"] == 0
        download_process["tracks"] = []
        download_process["current_track_index"] = -1


class TestTrackStateModel:
    """download_process tracks list and TrackSkippedException."""

    def test_download_process_has_tracks_list(self):
        from processing import download_process
        assert "tracks" in download_process
        assert isinstance(download_process["tracks"], list)
        assert download_process["current_track_index"] == -1

    def test_download_process_no_legacy_fields(self):
        from processing import download_process
        assert "progress" not in download_process
        assert "current_track_title" not in download_process

    def test_track_skipped_exception_exists(self):
        from processing import TrackSkippedException
        assert issubclass(TrackSkippedException, Exception)

    def test_progress_hook_sets_track_fields(self):
        from processing import _make_progress_hook, download_process
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "downloading",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        download_process["current_track_index"] = 0
        hook = _make_progress_hook(0)
        hook({
            "status": "downloading",
            "_percent_str": " 45.2% ",
            "_speed_str": " 2.4MiB/s ",
        })
        track = download_process["tracks"][0]
        assert track["progress_percent"] == "45.2%"
        assert track["progress_speed"] == "2.4MiB/s"
        # cleanup
        download_process["tracks"] = []
        download_process["current_track_index"] = -1

    def test_progress_hook_sets_downloading_status(self):
        from processing import _make_progress_hook, download_process
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "searching",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        download_process["current_track_index"] = 0
        hook = _make_progress_hook(0)
        hook({
            "status": "downloading",
            "_percent_str": "10%",
            "_speed_str": "1MiB/s",
        })
        assert download_process["tracks"][0]["status"] == "downloading"
        download_process["tracks"] = []
        download_process["current_track_index"] = -1

    def test_progress_hook_raises_on_skip_flag(self):
        from processing import (
            TrackSkippedException, _make_progress_hook, download_process,
        )
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "downloading",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": True},
        ]
        download_process["current_track_index"] = 0
        hook = _make_progress_hook(0)
        with pytest.raises(TrackSkippedException):
            hook({"status": "downloading",
                  "_percent_str": "10%", "_speed_str": "1MiB/s"})
        # cleanup
        download_process["tracks"] = []
        download_process["current_track_index"] = -1


class TestTrackStateTransitions:
    """_download_tracks populates tracks list and handles skip."""

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
    })
    def test_tracks_state_transitions(
        self, mock_config, mock_tag, mock_dl_candidate, mock_search,
        tmp_path,
    ):
        from processing import _download_tracks, download_process

        mock_search.return_value = [
            {"url": "https://youtube.com/watch?v=abc",
             "title": "Title", "duration": 200,
             "score": 0.9, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        tracks = [
            {"title": "Track 1", "trackNumber": 1, "duration": 200000},
            {"title": "Track 2", "trackNumber": 2, "duration": 180000},
        ]
        download_process["tracks"] = [
            {"track_title": t["title"], "track_number": int(t["trackNumber"]),
             "status": "pending", "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False}
            for t in tracks
        ]
        download_process["current_track_index"] = -1
        download_process["stop"] = False
        failed, _, size, _stats = _download_tracks(
            tracks, album_path, {}, _make_album_ctx(),
        )
        assert len(failed) == 0
        assert download_process["tracks"][0]["status"] == "done"
        assert download_process["tracks"][1]["status"] == "done"
        assert download_process["tracks"][0]["youtube_url"] == (
            "https://youtube.com/watch?v=abc"
        )
        download_process["tracks"] = []
        download_process["current_track_index"] = -1

    @patch("processing.search_youtube_candidates")
    def test_pre_skipped_track_never_downloads(self, mock_search, tmp_path):
        from processing import _download_tracks, download_process
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        tracks = [
            {"title": "Track 1", "trackNumber": 1, "duration": 200000},
        ]
        # skip=True is set before search runs, so search returns []
        mock_search.return_value = []
        download_process["tracks"] = [
            {"track_title": "Track 1", "track_number": 1,
             "status": "pending", "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": True},
        ]
        download_process["current_track_index"] = -1
        download_process["stop"] = False
        failed, _, size, _stats = _download_tracks(
            tracks, album_path, {}, _make_album_ctx(),
        )
        assert download_process["tracks"][0]["status"] == "skipped"
        download_process["tracks"] = []
        download_process["current_track_index"] = -1

    @patch("processing.search_youtube_candidates")
    def test_stop_all_still_stops(self, mock_search, tmp_path):
        from processing import _download_tracks, download_process
        download_process["stop"] = True
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        tracks = [
            {"title": "Track 1", "trackNumber": 1, "duration": 200000},
        ]
        mock_search.return_value = []
        download_process["tracks"] = [
            {"track_title": "Track 1", "track_number": 1,
             "status": "pending", "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        download_process["current_track_index"] = -1
        failed, _, size, _stats = _download_tracks(
            tracks, album_path, {}, _make_album_ctx(),
        )
        assert download_process["tracks"][0]["status"] == "skipped"
        download_process["tracks"] = []
        download_process["current_track_index"] = -1
        download_process["stop"] = False

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    def test_skip_during_download_sets_skipped(
        self, mock_dl_candidate, mock_search, tmp_path,
    ):
        from processing import (
            TrackSkippedException, _download_tracks, download_process,
        )
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        tracks = [
            {"title": "Track 1", "trackNumber": 1, "duration": 200000},
        ]
        mock_search.return_value = [
            {"url": "url_1", "title": "Track 1", "duration": 200,
             "score": 0.9, "channel": "Ch"},
        ]
        mock_dl_candidate.side_effect = TrackSkippedException()
        download_process["tracks"] = [
            {"track_title": "Track 1", "track_number": 1,
             "status": "pending", "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        download_process["current_track_index"] = -1
        download_process["stop"] = False
        failed, _, size, _stats = _download_tracks(
            tracks, album_path, {}, _make_album_ctx(),
        )
        assert len(failed) == 0
        assert download_process["tracks"][0]["status"] == "skipped"
        download_process["tracks"] = []
        download_process["current_track_index"] = -1

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    def test_skipped_result_sets_skipped(
        self, mock_dl_candidate, mock_search, tmp_path,
    ):
        from processing import _download_tracks, download_process
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        tracks = [
            {"title": "Track 1", "trackNumber": 1, "duration": 200000},
        ]
        mock_search.return_value = [
            {"url": "url_1", "title": "Track 1", "duration": 200,
             "score": 0.9, "channel": "Ch"},
        ]
        mock_dl_candidate.return_value = {"skipped": True}
        download_process["tracks"] = [
            {"track_title": "Track 1", "track_number": 1,
             "status": "pending", "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        download_process["current_track_index"] = -1
        download_process["stop"] = False
        failed, _, size, _stats = _download_tracks(
            tracks, album_path, {}, _make_album_ctx(),
        )
        assert len(failed) == 0
        assert download_process["tracks"][0]["status"] == "skipped"
        download_process["tracks"] = []
        download_process["current_track_index"] = -1


class TestVerifyRetryLoop:
    """_download_tracks with AcoustID verification retry loop."""

    def _setup_download_process(self, track):
        from processing import download_process
        download_process["stop"] = False
        download_process["album_id"] = 42
        download_process["tracks"] = [
            {
                "track_title": track["title"],
                "track_number": int(track.get("trackNumber", 1)),
                "status": "pending",
                "youtube_url": "",
                "youtube_title": "",
                "progress_percent": "",
                "progress_speed": "",
                "error_message": "",
                "skip": False,
            },
        ]
        download_process["current_track_index"] = -1

    def _teardown_download_process(self):
        from processing import download_process
        download_process["tracks"] = []
        download_process["current_track_index"] = -1
        download_process["album_id"] = None

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_mismatch_then_verified_accepts_second(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """First candidate mismatches, second verifies."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_a", "title": "Wrong", "duration": 200,
             "score": 0.9, "channel": "Ch"},
            {"url": "url_b", "title": "Right", "duration": 200,
             "score": 0.8, "channel": "Ch"},
        ]

        call_count = [0]

        def fake_download(candidate, output_path, **kwargs):
            call_count[0] += 1
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.side_effect = [
            {
                "status": "mismatch",
                "fp_data": {"acoustid_recording_id": "wrong-rec",
                            "acoustid_score": 0.9},
                "matched_id": "wrong-rec",
            },
            {
                "status": "verified",
                "fp_data": {
                    "acoustid_fingerprint_id": "fp-1",
                    "acoustid_score": 0.92,
                    "acoustid_recording_id": "expected-rec",
                    "acoustid_recording_title": "Song",
                },
                "matched_id": "expected-rec",
            },
        ]

        album = {"tracks": [track]}
        failed, _, size, _stats = _download_tracks(
            [track], album_path, album, _make_album_ctx(),
        )

        assert len(failed) == 0
        assert call_count[0] == 2
        # First URL should be banned
        banned = models.get_banned_urls_for_track(42, "Song")
        assert "url_a" in banned
        # Track download recorded with second URL
        tracks = models.get_track_downloads_for_album(42)
        assert len(tracks) == 1
        assert tracks[0]["youtube_url"] == "url_b"

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_all_mismatch_fails(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """All candidates mismatch -> track fails, all banned."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": f"url_{i}", "title": f"Wrong {i}",
             "duration": 200, "score": 0.9 - i * 0.1, "channel": "Ch"}
            for i in range(3)
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.return_value = {
            "status": "mismatch",
            "fp_data": {},
            "matched_id": "other-rec",
        }

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 1
        banned = models.get_banned_urls_for_track(42, "Song")
        assert len(banned) == 3

        self._teardown_download_process()

    @patch("processing.match_album_track")
    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_official_album_mismatch_accepted(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, mock_match_album, tmp_path,
    ):
        """Official album-playlist track is kept despite recording-id
        mismatch and is not banned. (Issue #58.)"""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_match_album.return_value = {
            "url": "url_official", "title": "Song", "duration": 200,
            "score": 0.95, "channel": "Artist",
        }

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.return_value = {
            "status": "mismatch",
            "fp_data": {"acoustid_score": 0.99},
            "matched_id": "other-rec",
        }

        ctx = _make_album_ctx(
            ytmusic_album={
                "entries": [{"title": "Song"}],
                "playlist_url": "http://pl",
            },
        )
        failed, succeeded, size, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]}, ctx,
        )

        assert len(failed) == 0
        assert len(succeeded) == 1
        # not banned despite the recording-id mismatch
        assert models.get_banned_urls_for_track(42, "Song") == set() \
            or len(models.get_banned_urls_for_track(42, "Song")) == 0
        mock_search.assert_not_called()

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_all_unverified_accepts_best(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """All candidates unverified -> fallback accepts best-scored."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Obscure Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_best", "title": "Best",
             "duration": 200, "score": 0.95, "channel": "Ch"},
            {"url": "url_other", "title": "Other",
             "duration": 200, "score": 0.8, "channel": "Ch"},
        ]

        dl_count = [0]

        def fake_download(candidate, output_path, **kwargs):
            dl_count[0] += 1
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.return_value = {
            "status": "unverified",
            "fp_data": {},
            "matched_id": None,
        }

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        assert dl_count[0] == 2
        # No URLs should be banned (unverified != mismatch)
        banned = models.get_banned_urls_for_track(42, "Obscure Song")
        assert len(banned) == 0
        tracks = models.get_track_downloads_for_album(42)
        assert len(tracks) == 1
        assert tracks[0]["youtube_url"] == "url_best"

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_no_foreign_recording_id_skips_verification(
        self, mock_config, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """Track without foreignRecordingId skips verification."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "No ID Track",
            "trackNumber": 1,
            "duration": 200000,
            # No foreignRecordingId
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_1", "title": "Track",
             "duration": 200, "score": 0.9, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        tracks = models.get_track_downloads_for_album(42)
        assert len(tracks) == 1
        assert tracks[0]["success"] == 1

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
    })
    def test_acoustid_disabled_skips_verification(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """AcoustID disabled -> no verification."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "rec-123",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_1", "title": "Song",
             "duration": 200, "score": 0.9, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        mock_verify.assert_not_called()

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_verify_returns_none_accepts_without_verification(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """verify_fingerprint returns None (fpcalc unavailable) -> accept."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_1", "title": "Song",
             "duration": 200, "score": 0.9, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.return_value = None

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        tracks = models.get_track_downloads_for_album(42)
        assert len(tracks) == 1
        assert tracks[0]["success"] == 1
        assert tracks[0]["youtube_url"] == "url_1"

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_mix_mismatch_and_unverified_falls_back(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """Mix of mismatch + unverified -> still falls back to unverified.

        Regression: previously a single mismatch flipped all_unverified to
        False and prevented the unverified fallback. Now a mismatch only
        bans that specific URL; unverified candidates remain eligible.
        """
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_a", "title": "A",
             "duration": 200, "score": 0.9, "channel": "Ch"},
            {"url": "url_b", "title": "B",
             "duration": 200, "score": 0.8, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.side_effect = [
            {"status": "mismatch", "fp_data": {},
             "matched_id": "wrong"},
            {"status": "unverified", "fp_data": {},
             "matched_id": None},
        ]

        failed, succeeded, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        assert len(succeeded) == 1

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
        "min_match_score": 0.8,
    })
    def test_no_verify_rejects_low_score_then_accepts(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """No verification + low-score candidate -> skip, try next."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {"title": "Song", "trackNumber": 1, "duration": 200000}
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_low", "title": "Low",
             "duration": 200, "score": 0.5, "channel": "Ch"},
            {"url": "url_high", "title": "High",
             "duration": 200, "score": 0.9, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        failed, succeeded, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        assert len(succeeded) == 1
        tracks = models.get_track_downloads_for_album(42)
        assert tracks[0]["youtube_url"] == "url_high"

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
        "min_match_score": 0.8,
    })
    def test_no_verify_all_below_threshold_fails(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """All candidates below min_match_score -> track fails."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {"title": "Song", "trackNumber": 1, "duration": 200000}
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_a", "title": "A",
             "duration": 200, "score": 0.5, "channel": "Ch"},
            {"url": "url_b", "title": "B",
             "duration": 200, "score": 0.6, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        failed, succeeded, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 1
        assert len(succeeded) == 0
        assert "min_match_score" in failed[0]["reason"]

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
        "min_match_score": 0.8,
    })
    def test_unverified_fallback_skipped_when_below_threshold(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """Unverified fallback is gated by min_match_score."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song", "trackNumber": 1, "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_low", "title": "Low",
             "duration": 200, "score": 0.5, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.return_value = {
            "status": "unverified", "fp_data": {}, "matched_id": None,
        }

        failed, succeeded, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 1
        assert len(succeeded) == 0
        assert "min_match_score" in failed[0]["reason"]

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
        "min_match_score": 0.8,
    })
    def test_score_at_threshold_is_accepted(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """A candidate exactly at min_match_score is accepted (>=, not >)."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {"title": "Song", "trackNumber": 1, "duration": 200000}
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_eq", "title": "Eq",
             "duration": 200, "score": 0.8, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        failed, succeeded, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        assert len(succeeded) == 1

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
        "min_match_score": 0.8,
    })
    def test_verify_enabled_bypasses_score_gate(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """When AcoustID will verify, low-score candidates are still tried.

        AcoustID is the source of truth — a 0.3-scored candidate that
        fingerprint-matches the expected recording must still be accepted.
        """
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song", "trackNumber": 1, "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process(track)

        mock_search.return_value = [
            {"url": "url_lowscore", "title": "Low",
             "duration": 200, "score": 0.3, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download

        mock_verify.return_value = {
            "status": "verified",
            "fp_data": {
                "acoustid_recording_id": "expected-rec",
                "acoustid_score": 0.95,
            },
        }

        failed, succeeded, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        assert len(succeeded) == 1
        tracks = models.get_track_downloads_for_album(42)
        assert tracks[0]["youtube_url"] == "url_lowscore"

        self._teardown_download_process()


class TestVerifyRetryIntegration:
    """End-to-end: search -> download -> reject -> retry -> accept."""

    def _setup_download_process(self, track):
        from processing import download_process
        download_process["stop"] = False
        download_process["album_id"] = 42
        download_process["tracks"] = [
            {
                "track_title": track["title"],
                "track_number": int(track.get("trackNumber", 1)),
                "status": "pending",
                "youtube_url": "",
                "youtube_title": "",
                "progress_percent": "",
                "progress_speed": "",
                "error_message": "",
                "skip": False,
            },
        ]
        download_process["current_track_index"] = -1

    def _teardown_download_process(self):
        from processing import download_process
        download_process["tracks"] = []
        download_process["current_track_index"] = -1
        download_process["album_id"] = None

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_banned_urls_persist_across_downloads(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """URLs banned in first download attempt are filtered in second."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)

        track = {
            "title": "Song",
            "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }

        # First download: url_a mismatches, url_b verifies
        self._setup_download_process(track)
        mock_search.return_value = [
            {"url": "url_a", "title": "Wrong",
             "duration": 200, "score": 0.9, "channel": "Ch"},
            {"url": "url_b", "title": "Right",
             "duration": 200, "score": 0.8, "channel": "Ch"},
        ]

        def fake_download(candidate, output_path, **kwargs):
            open(output_path + ".mp3", "w").close()
            return {
                "success": True,
                "youtube_url": candidate["url"],
                "youtube_title": candidate["title"],
                "match_score": candidate["score"],
                "duration_seconds": candidate["duration"],
            }
        mock_dl_candidate.side_effect = fake_download
        mock_verify.side_effect = [
            {"status": "mismatch", "fp_data": {},
             "matched_id": "wrong"},
            {"status": "verified",
             "fp_data": {
                 "acoustid_fingerprint_id": "fp",
                 "acoustid_score": 0.9,
                 "acoustid_recording_id": "expected-rec",
                 "acoustid_recording_title": "Song",
             },
             "matched_id": "expected-rec"},
        ]

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )
        assert len(failed) == 0

        # url_a should now be in banned_urls
        banned = models.get_banned_urls_for_track(42, "Song")
        assert "url_a" in banned

        self._teardown_download_process()


class TestCandidateAttemptCapture:
    """Verify candidate_attempts are flushed to DB during downloads."""

    def _setup_download_process(self, tracks_list):
        from processing import download_process
        download_process["stop"] = False
        download_process["album_id"] = 42
        download_process["tracks"] = [
            {
                "track_title": t["title"],
                "track_number": int(t.get("trackNumber", 1)),
                "status": "pending",
                "youtube_url": "",
                "youtube_title": "",
                "progress_percent": "",
                "progress_speed": "",
                "error_message": "",
                "skip": False,
            }
            for t in tracks_list
        ]
        download_process["current_track_index"] = -1

    def _teardown_download_process(self):
        from processing import download_process
        download_process["tracks"] = []
        download_process["current_track_index"] = -1
        download_process["album_id"] = None

    def _fake_download(self, candidate, output_path, **kwargs):
        open(output_path + ".mp3", "w").close()
        return {
            "success": True,
            "youtube_url": candidate["url"],
            "youtube_title": candidate["title"],
            "match_score": candidate["score"],
            "duration_seconds": candidate["duration"],
        }

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
    })
    def test_accepted_no_verify_captures_attempt(
        self, mock_config, mock_tag, mock_dl_candidate,
        mock_search, tmp_path,
    ):
        """AcoustID disabled -> ACCEPTED_NO_VERIFY attempt recorded."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path)

        track = {
            "title": "Track", "trackNumber": 1,
            "duration": 200000,
        }
        self._setup_download_process([track])
        mock_search.return_value = [
            {"url": "url_1", "title": "Track", "duration": 200,
             "score": 0.9, "channel": "Ch"},
        ]
        mock_dl_candidate.side_effect = self._fake_download

        _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        rows = models.get_track_downloads_for_album(42)
        assert len(rows) == 1
        td_id = rows[0]["id"]
        attempts = models.get_candidate_attempts(td_id)
        assert len(attempts) == 1
        assert attempts[0]["outcome"] == CandidateOutcome.ACCEPTED_NO_VERIFY
        assert attempts[0]["youtube_url"] == "url_1"

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_mismatch_then_verified_captures_both(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """Mismatch + verified -> 2 attempts with correct outcomes."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path)

        track = {
            "title": "Song", "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process([track])
        mock_search.return_value = [
            {"url": "url_a", "title": "Wrong", "duration": 200,
             "score": 0.9, "channel": "Ch"},
            {"url": "url_b", "title": "Right", "duration": 200,
             "score": 0.8, "channel": "Ch"},
        ]
        mock_dl_candidate.side_effect = self._fake_download
        mock_verify.side_effect = [
            {
                "status": "mismatch",
                "fp_data": {
                    "acoustid_recording_id": "wrong-rec",
                    "acoustid_recording_title": "Other",
                    "acoustid_score": 0.88,
                },
                "matched_id": "wrong-rec",
            },
            {
                "status": "verified",
                "fp_data": {
                    "acoustid_fingerprint_id": "fp",
                    "acoustid_score": 0.92,
                    "acoustid_recording_id": "expected-rec",
                    "acoustid_recording_title": "Song",
                },
                "matched_id": "expected-rec",
            },
        ]

        _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        rows = models.get_track_downloads_for_album(42)
        td_id = rows[0]["id"]
        attempts = models.get_candidate_attempts(td_id)
        assert len(attempts) == 2
        assert attempts[0]["outcome"] == CandidateOutcome.MISMATCH
        assert attempts[0]["youtube_url"] == "url_a"
        assert attempts[0]["acoustid_matched_id"] == "wrong-rec"
        assert attempts[0]["acoustid_score"] == pytest.approx(0.88)
        assert attempts[1]["outcome"] == CandidateOutcome.VERIFIED
        assert attempts[1]["youtube_url"] == "url_b"
        assert attempts[1]["expected_recording_id"] == "expected-rec"

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_all_mismatch_captures_attempts_on_failure(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """All mismatches -> track fails, attempts still flushed."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path)

        track = {
            "title": "Song", "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process([track])
        mock_search.return_value = [
            {"url": f"url_{i}", "title": f"Wrong {i}",
             "duration": 200, "score": 0.9 - i * 0.1, "channel": "Ch"}
            for i in range(3)
        ]
        mock_dl_candidate.side_effect = self._fake_download
        mock_verify.return_value = {
            "status": "mismatch",
            "fp_data": {},
            "matched_id": "other-rec",
        }

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 1
        rows = models.get_track_downloads_for_album(42)
        td_id = rows[0]["id"]
        attempts = models.get_candidate_attempts(td_id)
        assert len(attempts) == 3
        assert all(
            a["outcome"] == CandidateOutcome.MISMATCH
            for a in attempts
        )

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": False,
    })
    def test_download_failure_captures_attempt(
        self, mock_config, mock_dl_candidate,
        mock_search, tmp_path,
    ):
        """Download failure -> DOWNLOAD_FAILED attempt recorded."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path)

        track = {
            "title": "Track", "trackNumber": 1,
            "duration": 200000,
        }
        self._setup_download_process([track])
        mock_search.return_value = [
            {"url": "url_1", "title": "Track", "duration": 200,
             "score": 0.9, "channel": "Ch"},
        ]
        mock_dl_candidate.return_value = {
            "success": False,
            "error_message": "403 Forbidden",
        }

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 1
        rows = models.get_track_downloads_for_album(42)
        td_id = rows[0]["id"]
        attempts = models.get_candidate_attempts(td_id)
        assert len(attempts) == 1
        assert attempts[0]["outcome"] == CandidateOutcome.DOWNLOAD_FAILED
        assert attempts[0]["youtube_url"] == "url_1"

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_unverified_fallback_captures_all_attempts(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """All unverified -> fallback accepted with all attempts."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path)

        track = {
            "title": "Song", "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process([track])
        mock_search.return_value = [
            {"url": "url_best", "title": "Best", "duration": 200,
             "score": 0.95, "channel": "Ch"},
            {"url": "url_other", "title": "Other", "duration": 200,
             "score": 0.8, "channel": "Ch"},
        ]
        mock_dl_candidate.side_effect = self._fake_download
        mock_verify.return_value = {
            "status": "unverified",
            "fp_data": {},
            "matched_id": None,
        }

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 0
        rows = models.get_track_downloads_for_album(42)
        td_id = rows[0]["id"]
        attempts = models.get_candidate_attempts(td_id)
        # 2 unverified + 1 fallback re-download accepted
        assert len(attempts) == 3
        outcomes = [a["outcome"] for a in attempts]
        assert outcomes.count(CandidateOutcome.UNVERIFIED) == 2
        assert outcomes.count(
            CandidateOutcome.ACCEPTED_UNVERIFIED_FALLBACK,
        ) == 1

        self._teardown_download_process()

    @patch("processing.search_youtube_candidates")
    @patch("processing.download_youtube_candidate")
    @patch("processing.tag_audio_file")
    @patch("processing.verify_fingerprint")
    @patch("processing.load_config", return_value={
        "xml_metadata_enabled": False,
        "acoustid_enabled": True,
        "acoustid_api_key": "test-key",
    })
    def test_failed_track_includes_track_download_id(
        self, mock_config, mock_verify, mock_tag,
        mock_dl_candidate, mock_search, tmp_path,
    ):
        """failed_tracks entries include track_download_id."""
        from processing import _download_tracks

        album_path = str(tmp_path / "album")
        os.makedirs(album_path)

        track = {
            "title": "Song", "trackNumber": 1,
            "duration": 200000,
            "foreignRecordingId": "expected-rec",
        }
        self._setup_download_process([track])
        mock_search.return_value = [
            {"url": "url_1", "title": "Wrong", "duration": 200,
             "score": 0.9, "channel": "Ch"},
        ]
        mock_dl_candidate.side_effect = self._fake_download
        mock_verify.return_value = {
            "status": "mismatch",
            "fp_data": {},
            "matched_id": "other-rec",
        }

        failed, _, _, _stats = _download_tracks(
            [track], album_path, {"tracks": [track]},
            _make_album_ctx(),
        )

        assert len(failed) == 1
        assert failed[0]["track_download_id"] is not None
        assert isinstance(failed[0]["track_download_id"], int)

        self._teardown_download_process()


def test_handle_post_download_creates_track_failure_logs(monkeypatch):
    """After a partial download, each failed track gets its own log entry."""
    import processing

    monkeypatch.setattr(processing, "download_process", {
        "tracks": [
            {"status": "done"},
            {"status": "failed"},
            {"status": "failed"},
        ],
        "stop": False,
    })
    monkeypatch.setattr(processing, "send_notifications", lambda *a, **kw: None)

    failed_tracks = [
        {"title": "Track2", "reason": "AcoustID failed", "track_num": 2, "track_download_id": 10},
        {"title": "Track3", "reason": "Download failed", "track_num": 3, "track_download_id": 11},
    ]
    succeeded_tracks = [
        {"title": "Track1", "track_num": 1, "track_download_id": 9},
    ]
    processing._handle_post_download(
        failed_tracks, succeeded_tracks,
        [None, None, None], 1, "Album", "Artist", 5000000,
    )
    logs = models.get_logs(log_type="track_failure")
    assert logs["total"] == 2
    titles = {item["track_title"] for item in logs["items"]}
    assert titles == {"Track2", "Track3"}


def test_handle_post_download_all_failed_creates_track_logs(monkeypatch):
    """When all tracks fail, per-track failure logs are still created."""
    import processing

    monkeypatch.setattr(processing, "download_process", {
        "tracks": [
            {"status": "failed"},
            {"status": "failed"},
        ],
        "stop": False,
        "result_success": True,
    })
    monkeypatch.setattr(processing, "send_notifications", lambda *a, **kw: None)

    failed_tracks = [
        {"title": "T1", "reason": "No match", "track_num": 1, "track_download_id": 20},
        {"title": "T2", "reason": "DL error", "track_num": 2, "track_download_id": 21},
    ]
    result = processing._handle_post_download(
        failed_tracks, [],
        [None, None], 1, "Album", "Artist", 0,
    )
    assert result is not None  # returns error dict
    logs = models.get_logs(log_type="track_failure")
    assert logs["total"] == 2
    titles = {item["track_title"] for item in logs["items"]}
    assert titles == {"T1", "T2"}


def test_handle_post_download_creates_track_download_logs(monkeypatch):
    """Successful tracks get track_download log entries."""
    import processing

    monkeypatch.setattr(processing, "download_process", {
        "tracks": [
            {"status": "done"},
            {"status": "done"},
        ],
        "stop": False,
    })
    monkeypatch.setattr(
        processing, "send_notifications", lambda *a, **kw: None,
    )

    succeeded_tracks = [
        {"title": "T1", "track_num": 1, "track_download_id": 50},
        {"title": "T2", "track_num": 2, "track_download_id": 51},
    ]
    processing._handle_post_download(
        [], succeeded_tracks,
        [None, None], 1, "Album", "Artist", 5000000,
    )
    logs = models.get_logs(log_type="track_download")
    assert logs["total"] == 2
    titles = {item["track_title"] for item in logs["items"]}
    assert titles == {"T1", "T2"}
    for item in logs["items"]:
        assert item["track_download_id"] is not None


def test_handle_post_download_partial_creates_both_log_types(
    monkeypatch,
):
    """Partial download creates both failure and success per-track logs."""
    import processing

    monkeypatch.setattr(processing, "download_process", {
        "tracks": [
            {"status": "done"},
            {"status": "failed"},
        ],
        "stop": False,
    })
    monkeypatch.setattr(
        processing, "send_notifications", lambda *a, **kw: None,
    )

    failed_tracks = [
        {"title": "T2", "reason": "failed", "track_num": 2,
         "track_download_id": 61},
    ]
    succeeded_tracks = [
        {"title": "T1", "track_num": 1, "track_download_id": 60},
    ]
    processing._handle_post_download(
        failed_tracks, succeeded_tracks,
        [None, None], 1, "Album", "Artist", 3000000,
    )
    fail_logs = models.get_logs(log_type="track_failure")
    assert fail_logs["total"] == 1
    success_logs = models.get_logs(log_type="track_download")
    assert success_logs["total"] == 1


# --- Notification helpers (PR1: rich notifications) ---


class TestVerifySummaryLines:
    """`_verify_summary_lines` aggregates AcoustID telemetry."""

    def test_returns_empty_when_no_acoustid_activity(self):
        import processing

        stats = processing._new_verify_stats()
        field, lines = processing._verify_summary_lines(stats, 0)
        assert field is None
        assert lines == []

    def test_returns_empty_when_stats_none(self):
        import processing

        field, lines = processing._verify_summary_lines(None, 0)
        assert field is None
        assert lines == []

    def test_summarizes_verified_with_avg_score(self):
        import processing

        stats = processing._new_verify_stats()
        stats["verified_count"] = 2
        stats["accepted_acoustid_scores"] = [0.9, 0.7]
        field, lines = processing._verify_summary_lines(stats, 2)
        assert "2/2 verified" in field
        assert "avg 0.80" in field
        # MD2-escaped line is non-empty.
        assert lines and "AcoustID" in lines[0]

    def test_summarizes_mismatch_and_best_rejected(self):
        import processing

        stats = processing._new_verify_stats()
        stats["mismatch_count"] = 3
        stats["best_rejected_score"] = 0.62
        field, _lines = processing._verify_summary_lines(stats, 0)
        assert "3 auto-banned" in field
        assert "best rejected 0.62" in field


class TestFormatFailedTracks:
    def test_format_field_includes_reason(self):
        import processing

        failed = [
            {"title": "Track A", "reason": "no match"},
            {"title": "Track B", "reason": ""},
        ]
        field = processing._format_failed_tracks_field(failed)
        assert "Track A — no match" in field
        # Empty reason falls back to a sentinel.
        assert "Track B — unknown error" in field

    def test_format_field_truncates(self):
        import processing

        failed = [
            {"title": f"T{i}", "reason": "x" * 100} for i in range(50)
        ]
        field = processing._format_failed_tracks_field(failed, limit=200)
        assert len(field) <= 200
        assert field.endswith("…")

    def test_format_md2_escapes_specials(self):
        import processing

        failed = [{"title": "Track (1)", "reason": "score 0.5"}]
        lines = processing._format_failed_tracks_md2(failed)
        assert lines and "\\(" in lines[0] and "\\)" in lines[0]
        assert "0\\.5" in lines[0]


class TestFormatYouTubeLinks:
    """`_format_youtube_links_*` helpers render YouTube sources."""

    def test_md2_uses_video_title_as_label(self):
        import processing

        succeeded = [{
            "title": "Song A",
            "youtube_url": "https://youtu.be/abc",
            "youtube_title": "Song A (Official Video)",
        }]
        lines = processing._format_youtube_links_md2(succeeded)
        assert len(lines) == 1
        # Label is the video title (with specials escaped) and the
        # href is the raw youtube URL.
        assert "Song A \\(Official Video\\)" in lines[0]
        assert "](https://youtu.be/abc)" in lines[0]

    def test_md2_falls_back_to_track_title(self):
        import processing

        succeeded = [{
            "title": "Fallback",
            "youtube_url": "https://youtu.be/xyz",
            "youtube_title": "",
        }]
        lines = processing._format_youtube_links_md2(succeeded)
        assert "Fallback" in lines[0]
        assert "](https://youtu.be/xyz)" in lines[0]

    def test_md2_skips_tracks_without_url(self):
        import processing

        succeeded = [
            {"title": "Has URL", "youtube_url": "https://y/1",
             "youtube_title": "t1"},
            {"title": "No URL", "youtube_url": "",
             "youtube_title": ""},
        ]
        lines = processing._format_youtube_links_md2(succeeded)
        assert len(lines) == 1
        assert "Has URL" not in "\n".join(lines) or "https://y/1" in lines[0]

    def test_field_plain_text_has_title_and_url(self):
        import processing

        succeeded = [{
            "title": "Song",
            "youtube_url": "https://youtu.be/abc",
            "youtube_title": "Official",
        }]
        field = processing._format_youtube_links_field(succeeded)
        assert "Official" in field
        assert "https://youtu.be/abc" in field

    def test_field_truncates(self):
        import processing

        succeeded = [
            {"title": f"T{i}", "youtube_url": f"https://y/{i}",
             "youtube_title": "x" * 100}
            for i in range(50)
        ]
        field = processing._format_youtube_links_field(
            succeeded, limit=200,
        )
        assert len(field) <= 200
        assert field.endswith("…")


class TestSendAlbumNotification:
    """`_send_album_notification` routes data into both channels."""

    def test_passes_telegram_md2_and_discord_embed(self, monkeypatch):
        import processing

        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"lidarr_url": "http://lidarr"},
        )
        captured = {}

        def fake_send(message, **kw):
            captured["message"] = message
            captured.update(kw)

        monkeypatch.setattr(processing, "send_notifications", fake_send)

        processing._send_album_notification(
            log_type="download_success",
            title="Download Successful",
            color=0x2ECC71,
            artist_name="A.B.",
            album_title="Album (Deluxe)",
            album_mbid="mbid-1",
            cover_url="https://i/c.jpg",
            fields=[{"name": "Tracks", "value": "5/5", "inline": True}],
            extra_md2_lines=["*Tracks:* 5/5"],
        )

        assert captured["log_type"] == "download_success"
        assert captured["telegram_parse_mode"] == "MarkdownV2"
        assert captured["photo_url"] == "https://i/c.jpg"
        # MD2 body has escaped specials and only the MusicBrainz link.
        tg = captured["telegram_message"]
        assert "A\\.B\\." in tg
        assert "Album \\(Deluxe\\)" in tg
        assert "lidarr" not in tg
        assert "Open in Lidarr" not in tg
        assert "musicbrainz.org/release-group/mbid-1" in tg
        # Discord embed carries thumbnail + MusicBrainz url + the field.
        embed = captured["embed_data"]
        assert embed["thumbnail"] == "https://i/c.jpg"
        assert embed["url"] == (
            "https://musicbrainz.org/release-group/mbid-1"
        )
        assert embed["fields"][0]["value"] == "5/5"

    def test_omits_links_when_no_mbid(self, monkeypatch):
        import processing

        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"lidarr_url": "http://lidarr"},
        )
        captured = {}
        monkeypatch.setattr(
            processing, "send_notifications",
            lambda message, **kw: captured.update(kw),
        )

        processing._send_album_notification(
            log_type="album_error",
            title="Download Failed",
            color=0xE74C3C,
            artist_name="A",
            album_title="B",
            album_mbid="",
            cover_url="",
        )
        assert "url" not in captured["embed_data"]
        assert "thumbnail" not in captured["embed_data"]
        assert captured["photo_url"] is None
        assert "lidarr/album" not in captured["telegram_message"]


class TestVerifyStatsAccumulation:
    """Verify the new 4-tuple return wires stats out of `_download_tracks`."""

    def test_new_verify_stats_has_expected_keys(self):
        import processing

        stats = processing._new_verify_stats()
        assert stats == {
            "verified_count": 0,
            "accepted_acoustid_scores": [],
            "mismatch_count": 0,
            "best_rejected_score": 0.0,
        }


# --- Cover art writing (issues #68 / #71) ---------------------------------


def test_write_cover_art_skips_unmounted_lidarr_path(tmp_path, monkeypatch):
    import processing
    download_dir = tmp_path / "downloads"
    album_path = download_dir / "Artist" / "Album (2024)"
    monkeypatch.setattr(processing, "DOWNLOAD_DIR", str(download_dir))
    # Unmounted LIDARR_PATH (host path not present in the container): must be
    # skipped with a clear error, not crash with a raw Errno 13.
    processing._write_cover_art(
        b"JPEGDATA", str(album_path), "/proc/self/nonexistent-vol",
        "Artist", "Album (2024)",
    )
    # The download-folder cover still lands.
    assert (album_path / "cover.jpg").read_bytes() == b"JPEGDATA"


def test_write_cover_art_writes_to_valid_lidarr_path(tmp_path, monkeypatch):
    import processing
    download_dir = tmp_path / "downloads"
    lidarr_dir = tmp_path / "music"
    album_path = download_dir / "Artist" / "Album (2024)"
    monkeypatch.setattr(processing, "DOWNLOAD_DIR", str(download_dir))
    processing._write_cover_art(
        b"JPEGDATA", str(album_path), str(lidarr_dir),
        "Artist", "Album (2024)",
    )
    assert (album_path / "cover.jpg").read_bytes() == b"JPEGDATA"
    assert (
        lidarr_dir / "Artist" / "Album (2024)" / "cover.jpg"
    ).read_bytes() == b"JPEGDATA"


# --- Download-client concurrency / queue dispatch -------------------------


class _FakeThread:
    """Captures Thread(target=..., kwargs=...) without running it."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}

    def start(self):
        pass


class TestQueueDispatch:
    @pytest.fixture(autouse=True)
    def reset_state(self):
        import processing
        processing.download_process["active"] = False
        processing._active_states.clear()
        yield
        processing.download_process["active"] = False
        processing._active_states.clear()

    @staticmethod
    def _patch_queue(monkeypatch, ids):
        monkeypatch.setattr(
            "models.get_queued_entries",
            lambda: [(album_id, False) for album_id in ids],
        )
        monkeypatch.setattr(
            "models.dequeue_album",
            lambda album_id: ids.remove(album_id) if album_id in ids else None,
        )
        # A foreground start marks the row 'downloading': it leaves the
        # queued list the same way a dequeue does.
        monkeypatch.setattr(
            "models.set_queue_status",
            lambda album_id, status: ids.remove(album_id)
            if status == "downloading" else None,
        )

    @staticmethod
    def _capture_threads(monkeypatch):
        import processing
        started = []
        orig_start = _FakeThread.start

        def record_start(self):
            started.append(self)
            orig_start(self)

        monkeypatch.setattr(_FakeThread, "start", record_start)
        monkeypatch.setattr(processing.threading, "Thread", _FakeThread)
        return started

    def _patch_limit(self, monkeypatch, limit):
        import processing
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"download_client_concurrent_albums": limit},
        )

    def test_non_client_uses_foreground_when_free(self, monkeypatch):
        import processing
        import download_client
        self._patch_queue(monkeypatch, [42])
        monkeypatch.setattr(download_client, "is_client_album", lambda a: False)
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert len(started) == 1
        assert started[0].target is processing._run_queued_album
        assert started[0].kwargs.get("state") is processing.download_process

    def test_paused_queue_starts_nothing_until_resumed(self, monkeypatch):
        import processing
        import download_client
        ids = [42]
        self._patch_queue(monkeypatch, ids)
        monkeypatch.setattr(download_client, "is_client_album", lambda a: False)
        started = self._capture_threads(monkeypatch)
        cfg = {"queue_paused": True}
        monkeypatch.setattr(processing, "load_config", lambda: cfg)
        processing._dispatch_next_from_queue()
        assert started == []
        assert ids == [42]
        cfg["queue_paused"] = False
        processing._dispatch_next_from_queue()
        assert len(started) == 1
        assert ids == []

    def test_pending_restart_starts_nothing(self, monkeypatch):
        import threading
        import processing
        import download_client
        ids = [42]
        self._patch_queue(monkeypatch, ids)
        monkeypatch.setattr(download_client, "is_client_album", lambda a: False)
        started = self._capture_threads(monkeypatch)
        self._patch_limit(monkeypatch, 1)
        flag = threading.Event()
        flag.set()
        monkeypatch.setattr(processing, "restart_pending", flag)
        processing._dispatch_next_from_queue()
        assert started == []
        assert ids == [42]

    def test_client_grab_waits_while_album_downloads_in_foreground(
        self, monkeypatch,
    ):
        import processing
        import download_client
        ids = [42]
        self._patch_queue(monkeypatch, ids)
        monkeypatch.setattr(download_client, "is_client_album", lambda a: True)
        processing._active_states[42] = {"active": True, "is_client": False}
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert ids == [42]
        assert started == []

    def test_duplicate_non_client_entry_is_dropped(self, monkeypatch):
        import processing
        import download_client
        ids = [42]
        self._patch_queue(monkeypatch, ids)
        monkeypatch.setattr(download_client, "is_client_album", lambda a: False)
        processing._active_states[42] = {"active": True}
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert ids == []
        assert started == []

    def test_non_client_waits_when_foreground_busy(self, monkeypatch):
        import processing
        import download_client
        ids = [42]
        self._patch_queue(monkeypatch, ids)
        monkeypatch.setattr(download_client, "is_client_album", lambda a: False)
        processing.download_process["active"] = True
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert started == []
        assert ids == [42]  # not popped — keeps its place in the queue

    def test_client_always_gets_dedicated_state(self, monkeypatch):
        import processing
        import download_client
        self._patch_queue(monkeypatch, [42])
        monkeypatch.setattr(download_client, "is_client_album", lambda a: True)
        self._patch_limit(monkeypatch, 2)
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert len(started) == 1
        assert started[0].target is download_client.run_album_job
        # Client jobs never borrow the foreground state, even when it is
        # free: the dashboard view is derived from the active-state registry
        # instead, so there is exactly one kind of client job state.
        state = started[0].kwargs.get("state")
        assert state is not None
        assert state is not processing.download_process

    def test_busy_foreground_without_client_jobs_skips_the_queue_read(
        self, monkeypatch,
    ):
        import processing
        import download_client

        def boom():
            raise AssertionError("the queue was read with nothing to start")

        monkeypatch.setattr("models.get_queued_entries", boom)
        monkeypatch.setattr(download_client, "has_queued_jobs", lambda: False)
        processing.download_process["active"] = True
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert started == []

    def test_client_runs_in_background_when_foreground_busy(self, monkeypatch):
        import processing
        import download_client
        self._patch_queue(monkeypatch, [42])
        monkeypatch.setattr(download_client, "is_client_album", lambda a: True)
        monkeypatch.setattr(download_client, "has_queued_jobs", lambda: True)
        self._patch_limit(monkeypatch, 2)
        processing.download_process["active"] = True
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert len(started) == 1
        state = started[0].kwargs.get("state")
        assert state is not None
        assert state is not processing.download_process

    def test_client_blocked_at_concurrency_limit(self, monkeypatch):
        import processing
        import download_client
        ids = [42]
        self._patch_queue(monkeypatch, ids)
        monkeypatch.setattr(download_client, "is_client_album", lambda a: True)
        self._patch_limit(monkeypatch, 1)
        # One client job already in flight occupies the only slot.
        processing._active_states[99] = {"is_client": True}
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert started == []
        assert ids == [42]  # left queued until a slot frees up

    def test_duplicate_active_album_is_dropped(self, monkeypatch):
        import processing
        import download_client
        ids = [42]
        self._patch_queue(monkeypatch, ids)
        processing._active_states[42] = {"is_client": True}
        monkeypatch.setattr(download_client, "is_client_album", lambda a: True)
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert started == []
        assert ids == []  # duplicate popped and discarded

    def test_client_behind_blocked_non_client_still_dispatches(
        self, monkeypatch,
    ):
        # Head-of-line: a non-client album waiting for the busy foreground
        # must not block a client album (with free slots) queued behind it.
        import processing
        import download_client
        ids = [7, 42]
        self._patch_queue(monkeypatch, ids)
        monkeypatch.setattr(
            download_client, "is_client_album", lambda a: a == 42,
        )
        monkeypatch.setattr(download_client, "has_queued_jobs", lambda: True)
        self._patch_limit(monkeypatch, 2)
        processing.download_process["active"] = True
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert len(started) == 1
        assert started[0].target is download_client.run_album_job
        assert started[0].args == (42,)
        assert ids == [7]  # the blocked non-client album keeps its position

    @pytest.mark.parametrize("forced", [True, False])
    def test_busy_result_requeues_album(self, monkeypatch, forced):
        import processing
        import download_client
        monkeypatch.setattr(
            "models.get_queued_entries",
            lambda: [(42, forced)],
        )
        dequeued, statuses = [], []
        monkeypatch.setattr("models.dequeue_album", dequeued.append)
        monkeypatch.setattr(
            "models.set_queue_status",
            lambda album_id, status: statuses.append((album_id, status)),
        )
        monkeypatch.setattr(download_client, "is_client_album", lambda a: False)
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert len(started) == 1
        assert started[0].kwargs["ignore_backoff"] is bool(forced)
        monkeypatch.setattr(
            processing, "process_album_download",
            lambda *a, **k: {"error": "Busy"},
        )
        started[0].target(*started[0].args, **started[0].kwargs)
        # The row (with its force flag) goes back to 'queued' where it was,
        # not behind every other album.
        assert statuses == [(42, "downloading"), (42, "queued")]
        assert dequeued == []

    def test_non_busy_result_is_not_requeued(self, monkeypatch):
        import processing
        import download_client
        self._patch_queue(monkeypatch, [42])
        enqueued = []
        monkeypatch.setattr(
            "models.enqueue_album",
            lambda album_id, force=False: enqueued.append(album_id),
        )
        monkeypatch.setattr(download_client, "is_client_album", lambda a: False)
        started = self._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        monkeypatch.setattr(
            processing, "process_album_download",
            lambda *a, **k: {"error": "All tracks failed to download"},
        )
        started[0].target(*started[0].args, **started[0].kwargs)
        assert enqueued == []


class TestQueueRowLivesUntilTheAlbumEnds:
    """The queue row of a foreground album stays (as 'downloading') until the
    run ends, so a restart mid-download puts it back in the queue."""

    @pytest.fixture(autouse=True)
    def reset_state(self, monkeypatch):
        import processing
        import download_client
        processing.download_process["active"] = False
        processing._active_states.clear()
        monkeypatch.setattr(processing, "load_config", lambda: {})
        self.client = set()
        monkeypatch.setattr(
            download_client, "is_client_album", lambda a: a in self.client,
        )
        yield
        processing.download_process["active"] = False
        processing._active_states.clear()

    def _dispatch(self, monkeypatch):
        import processing
        started = TestQueueDispatch._capture_threads(monkeypatch)
        processing._dispatch_next_from_queue()
        assert len(started) == 1
        return started[0]

    def _finish(self, monkeypatch, thread, result):
        import processing
        monkeypatch.setattr(
            processing, "process_album_download", lambda *a, **k: result,
        )
        thread.target(*thread.args, **thread.kwargs)

    def _rows(self):
        import models
        return [(r["album_id"], r["status"]) for r in models.get_queue()]

    def test_started_album_comes_back_after_a_restart(self, monkeypatch):
        import models
        models.enqueue_album(42, force=True)
        self._dispatch(monkeypatch)
        assert self._rows() == [(42, "downloading")]
        assert models.get_queue_length() == 0
        assert models.get_queue_details() == []
        models.reset_downloading_to_queued()  # what startup does
        assert self._rows() == [(42, "queued")]
        assert models.get_queue()[0]["force"] == 1

    def test_finished_album_leaves_the_queue(self, monkeypatch):
        import models
        models.enqueue_album(42)
        self._finish(monkeypatch, self._dispatch(monkeypatch), {"success": True})
        assert models.get_queue() == []

    def test_busy_album_keeps_its_place(self, monkeypatch):
        import models
        models.enqueue_album(42)
        models.enqueue_album(7)
        thread = self._dispatch(monkeypatch)
        self._finish(monkeypatch, thread, {"error": "Busy"})
        assert self._rows() == [(42, "queued"), (7, "queued")]

    def test_lidarr_grab_landing_mid_run_still_runs(self, monkeypatch):
        import models
        models.enqueue_album(42)
        thread = self._dispatch(monkeypatch)
        self.client.add(42)  # Lidarr grabbed it while it was downloading
        self._finish(monkeypatch, thread, {"success": True})
        assert self._rows() == [(42, "queued")]


class TestConcurrencyHelpers:
    @pytest.fixture(autouse=True)
    def reset_state(self):
        import processing
        processing._active_states.clear()
        yield
        processing._active_states.clear()

    def test_client_concurrency_limit_clamped(self, monkeypatch):
        import processing
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"download_client_concurrent_albums": 99},
        )
        assert processing._client_concurrency_limit() == 5
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"download_client_concurrent_albums": 0},
        )
        assert processing._client_concurrency_limit() == 1
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"download_client_concurrent_albums": "bad"},
        )
        assert processing._client_concurrency_limit() == 1

    def test_active_client_album_count_and_is_active(self):
        import processing
        processing._active_states[1] = {"is_client": True}
        processing._active_states[2] = {"is_client": False}
        assert processing.active_client_album_count() == 1
        assert processing.is_album_active(1) is True
        assert processing.is_album_active(3) is False

    def test_status_for_album_snapshot(self):
        import processing
        processing._active_states[7] = {
            "active": True, "album_id": 7,
            "tracks": [{"status": "downloading"}],
        }
        snap = processing.get_download_status_for_album(7)
        assert snap["album_id"] == 7
        # Deep-copied: mutating the snapshot can't corrupt live state.
        snap["tracks"][0]["status"] = "done"
        assert processing._active_states[7]["tracks"][0]["status"] == (
            "downloading"
        )
        assert processing.get_download_status_for_album(123) is None

    def test_album_track_progress_counts_without_copy(self):
        import processing
        processing._active_states[7] = {
            "active": True, "album_id": 7,
            "tracks": [
                {"status": "done"}, {"status": "failed"},
                {"status": "skipped"}, {"status": "downloading"},
            ],
        }
        assert processing.album_track_progress(7) == (3, 4)
        assert processing.album_track_progress(123) is None

    def test_download_status_shows_background_client_job(self):
        # With the foreground idle, the dashboard view falls back to an
        # active background client job so it isn't invisible in the UI.
        import processing
        assert processing.download_process["active"] is False
        processing._active_states[7] = {
            "active": True, "album_id": 7, "is_client": True,
            "tracks": [{"status": "downloading"}],
        }
        snap = processing.get_download_status()
        assert snap["album_id"] == 7
        assert snap["is_client"] is True

    def test_skip_track_targets_displayed_state(self):
        import processing
        processing._active_states[7] = {
            "active": True, "album_id": 7, "is_client": True,
            "tracks": [{"status": "downloading"}],
        }
        assert processing.skip_track(0) is None
        assert processing._active_states[7]["tracks"][0]["skip"] is True
        message, status = processing.skip_track(5)
        assert status == 400
        processing._active_states.clear()
        message, status = processing.skip_track(0)
        assert status == 409


class TestStopReporting:
    @pytest.fixture(autouse=True)
    def reset_state(self):
        import processing
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())
        yield
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())

    def test_error_path_reports_stop(self, monkeypatch):
        # A stop that surfaces as an exception must be reported as
        # {"stopped": True} — never as an error the download-client wrapper
        # would turn into a blocklist-worthy 'Failed' job.
        import processing

        def fake_lidarr_request(*args, **kwargs):
            processing.download_process["stop"] = True
            raise RuntimeError("boom")

        monkeypatch.setattr(processing, "lidarr_request", fake_lidarr_request)
        result = processing.process_album_download(4242, client_grab=True)
        assert result == {"stopped": True}
        # State is fully reset and deregistered afterwards.
        assert processing.download_process["active"] is False
        assert not processing._active_states

    def test_busy_when_album_already_active(self):
        import processing
        own_state = processing._make_download_state()
        own_state["active"] = True
        processing._active_states[4242] = own_state
        result = processing.process_album_download(4242)
        assert result == {"error": "Busy"}

    def test_manual_stop_before_any_track_reports_stopped(
        self, tmp_path, monkeypatch,
    ):
        # A manual download stopped before the first track completes (all
        # tracks skipped, none succeeded) must report "stopped" — NOT fall
        # through to the success path and log a phantom "0 tracks" import
        # that the scheduler would then treat as done for the cooldown.
        import processing
        album = {
            "id": 5, "title": "A", "foreignAlbumId": "mbid",
            "releaseDate": "2020-01-01",
            "artist": {"artistName": "Art", "id": 1, "path": "/m/Art"},
            "tracks": [{"title": "T1", "trackNumber": 1}],
            "images": [],
        }
        logs = []
        monkeypatch.setattr(processing, "DOWNLOAD_DIR", str(tmp_path))
        monkeypatch.setattr(processing, "lidarr_request", lambda *a, **k: album)
        monkeypatch.setattr(processing, "get_itunes_artwork", lambda *a: None)
        monkeypatch.setattr(processing, "get_deezer_artwork", lambda *a: None)
        monkeypatch.setattr(
            processing, "get_cover_art_archive_artwork", lambda *a: None,
        )
        monkeypatch.setattr(
            processing, "find_album_on_ytmusic", lambda *a: None,
        )
        monkeypatch.setattr(processing, "get_valid_release_id", lambda a: 1)
        monkeypatch.setattr(processing, "makedirs_safe", lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "relax_dir_permissions", lambda *a, **k: None,
        )
        monkeypatch.setattr(processing, "set_permissions", lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "_send_album_notification", lambda *a, **k: None,
        )
        monkeypatch.setattr(processing, "_filter_tracks", lambda t, f, p, d=None: t)
        monkeypatch.setattr(
            processing.models, "add_log",
            lambda **k: logs.append(k.get("log_type")),
        )

        def fake_download_tracks(tracks, album_path, album_, ctx, state):
            state["stop"] = True
            for tr in state["tracks"]:
                tr["status"] = "skipped"
            return [], [], 0, {}

        monkeypatch.setattr(processing, "_download_tracks", fake_download_tracks)
        result = processing.process_album_download(5, client_grab=False)
        assert result == {"stopped": True}
        assert "download_success" not in logs




def _add_attempt(album_id, title, success, ts=None):
    """Record one track attempt, optionally backdated."""
    import time as _t
    rid = models.add_track_download(
        album_id=album_id, album_title="Album", artist_name="Artist",
        track_title=title, track_number=1, success=success,
        error_message="" if success else "no match",
        youtube_url="", youtube_title="", match_score=0.0,
        duration_seconds=0, album_path="", lidarr_album_path="",
        cover_url="",
    )
    if ts is not None:
        conn = db.get_db()
        conn.execute(
            "UPDATE track_downloads SET timestamp=? WHERE id=?", (ts, rid)
        )
        conn.commit()
    else:
        ts = _t.time()
    return rid


class TestTrackFailureCounts:
    def test_counts_consecutive_failures(self):
        _add_attempt(1, "Song", False)
        _add_attempt(1, "Song", False)
        _add_attempt(1, "Song", False)
        counts = models.get_track_failure_counts(1)
        assert counts["Song"]["failures"] == 3

    def test_success_resets_the_counter(self):
        import time as _t
        now = _t.time()
        _add_attempt(1, "Song", False, ts=now - 300)
        _add_attempt(1, "Song", False, ts=now - 200)
        _add_attempt(1, "Song", True, ts=now - 100)
        assert models.get_track_failure_counts(1) == {}
        _add_attempt(1, "Song", False, ts=now - 50)
        assert models.get_track_failure_counts(1)["Song"]["failures"] == 1

    def test_scoped_per_album_and_track(self):
        _add_attempt(1, "A", False)
        _add_attempt(1, "B", False)
        _add_attempt(2, "A", False)
        counts = models.get_track_failure_counts(1)
        assert set(counts) == {"A", "B"}
        assert counts["A"]["failures"] == 1


class TestComputeDeferredTracks:
    def _cfg(self, **over):
        cfg = {
            "track_retry_backoff": True,
            "max_track_retries": 0,
            "scheduler_retry_after_hours": 24,
        }
        cfg.update(over)
        return cfg

    def test_doubles_the_wait_per_failure(self):
        import time as _t
        import processing
        now = _t.time()
        for _ in range(3):
            _add_attempt(1, "Song", False, ts=now - 30 * 3600)
        tracks = [{"title": "Song"}]
        deferred = processing._compute_deferred_tracks(1, tracks, self._cfg())
        assert "Song" in deferred
        assert deferred["Song"]["failures"] == 3

    def test_retries_once_the_backoff_elapsed(self):
        import time as _t
        import processing
        now = _t.time()
        _add_attempt(1, "Song", False, ts=now - 30 * 3600)
        tracks = [{"title": "Song"}]
        assert processing._compute_deferred_tracks(
            1, tracks, self._cfg()
        ) == {}

    def test_max_retries_gives_up_permanently(self):
        import time as _t
        import processing
        now = _t.time()
        for _ in range(5):
            _add_attempt(1, "Song", False, ts=now - 400 * 24 * 3600)
        tracks = [{"title": "Song"}]
        deferred = processing._compute_deferred_tracks(
            1, tracks, self._cfg(max_track_retries=3),
        )
        assert deferred["Song"]["retry_at"] is None

    def test_disabled_returns_nothing(self):
        import processing
        for _ in range(9):
            _add_attempt(1, "Song", False)
        tracks = [{"title": "Song"}]
        assert processing._compute_deferred_tracks(
            1, tracks, self._cfg(track_retry_backoff=False),
        ) == {}

    def test_playlist_imports_are_never_deferred(self):
        import processing
        for _ in range(9):
            _add_attempt(-7, "Song", False)
        tracks = [{"title": "Song"}]
        assert processing._compute_deferred_tracks(
            -7, tracks, self._cfg()
        ) == {}

    def test_backoff_is_capped(self):
        import time as _t
        import processing
        now = _t.time()
        for _ in range(40):
            _add_attempt(1, "Song", False, ts=now - 60 * 24 * 3600)
        tracks = [{"title": "Song"}]
        assert processing._compute_deferred_tracks(
            1, tracks, self._cfg()
        ) == {}


class TestFilterTracksHonoursDeferred:
    def test_deferred_tracks_are_skipped(self, tmp_path):
        import processing
        tracks = [{"title": "A", "trackNumber": 1},
                  {"title": "B", "trackNumber": 2}]
        out = processing._filter_tracks(
            tracks, False, str(tmp_path), {"A": {"failures": 3}},
        )
        assert [t["title"] for t in out] == ["B"]

    def test_force_ignores_deferred(self, tmp_path):
        import processing
        tracks = [{"title": "A", "trackNumber": 1}]
        out = processing._filter_tracks(
            tracks, True, str(tmp_path), {"A": {"failures": 3}},
        )
        assert [t["title"] for t in out] == ["A"]


class TestDeferredAlbumSkipsNetworkWork:
    """An album whose tracks are all backing off must cost nothing."""

    def _album(self):
        return {
            "id": 77, "title": "A", "foreignAlbumId": "mbid",
            "releaseDate": "2020-01-01",
            "artist": {"artistName": "Art", "id": 1, "path": "/m/Art"},
            "tracks": [{"title": "Song", "trackNumber": 1}],
            "images": [],
        }

    def _wire(self, monkeypatch, tmp_path, calls, logs):
        import processing
        monkeypatch.setattr(processing, "DOWNLOAD_DIR", str(tmp_path))
        monkeypatch.setattr(
            processing, "lidarr_request", lambda *a, **k: self._album(),
        )
        monkeypatch.setattr(
            processing, "lidarr_request_with_retry", lambda *a, **k: {},
        )
        monkeypatch.setattr(processing, "get_valid_release_id", lambda a: 1)
        monkeypatch.setattr(processing, "makedirs_safe", lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "relax_dir_permissions", lambda *a, **k: None,
        )
        monkeypatch.setattr(
            processing, "_send_album_notification", lambda *a, **k: None,
        )
        monkeypatch.setattr(
            processing.models, "add_log",
            lambda **k: logs.append(k.get("log_type")),
        )
        for name in (
            "get_itunes_artwork", "get_cover_art_archive_artwork",
            "get_deezer_artwork",
        ):
            monkeypatch.setattr(
                processing, name,
                lambda *a, _n=name: calls.append(_n),
            )
        monkeypatch.setattr(
            processing, "find_album_on_ytmusic",
            lambda *a, **k: calls.append("ytmusic"),
        )
        monkeypatch.setattr(
            processing, "_resolve_track_artists",
            lambda *a, **k: calls.append("resolve_artists"),
        )

    def test_all_deferred_skips_without_network(
        self, tmp_path, monkeypatch,
    ):
        import time as _t
        import processing
        for _ in range(4):
            _add_attempt(77, "Song", False, ts=_t.time() - 3600)
        calls, logs = [], []
        self._wire(monkeypatch, tmp_path, calls, logs)
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"track_retry_backoff": True, "max_track_retries": 0,
                     "scheduler_retry_after_hours": 24, "audio_format": "mp3"},
        )
        result = processing.process_album_download(77)
        assert result["message"] == "Skipped"
        assert calls == []
        assert "download_skipped" in logs

    def test_complete_album_leaves_the_missing_list(
        self, tmp_path, monkeypatch,
    ):
        import processing
        calls, logs = [], []
        self._wire(monkeypatch, tmp_path, calls, logs)
        album = self._album()
        album["tracks"] = [
            {"title": "Song", "trackNumber": 1, "hasFile": True},
            {"title": "Other", "trackNumber": 2, "hasFile": True},
        ]
        monkeypatch.setattr(
            processing, "lidarr_request", lambda *a, **k: album,
        )
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"track_retry_backoff": True, "max_track_retries": 0,
                     "scheduler_retry_after_hours": 24, "audio_format": "mp3"},
        )
        models.upsert_missing_album({
            "id": 77, "title": "Album",
            "statistics": {"trackCount": 2, "trackFileCount": 0},
        }, run_id=1)
        models.upsert_missing_album({
            "id": 78, "title": "Other album",
            "statistics": {"trackCount": 2, "trackFileCount": 0},
        }, run_id=1)
        result = processing.process_album_download(77)
        assert result["message"] == "Skipped"
        assert [
            a["id"] for a in models.get_cached_missing_albums_summary()
        ] == [78]

    def test_backing_off_album_stays_in_the_missing_list(
        self, tmp_path, monkeypatch,
    ):
        import time as _t
        import processing
        for _ in range(4):
            _add_attempt(77, "Song", False, ts=_t.time() - 3600)
        calls, logs = [], []
        self._wire(monkeypatch, tmp_path, calls, logs)
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"track_retry_backoff": True, "max_track_retries": 0,
                     "scheduler_retry_after_hours": 24, "audio_format": "mp3"},
        )
        models.upsert_missing_album({
            "id": 77, "title": "Album",
            "statistics": {"trackCount": 1, "trackFileCount": 0},
        }, run_id=1)
        processing.process_album_download(77)
        assert [
            a["id"] for a in models.get_cached_missing_albums_summary()
        ] == [77]

    def test_forced_add_bypasses_the_backoff(self, tmp_path, monkeypatch):
        import time as _t
        import processing
        for _ in range(4):
            _add_attempt(77, "Song", False, ts=_t.time() - 3600)
        calls, logs = [], []
        self._wire(monkeypatch, tmp_path, calls, logs)
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"track_retry_backoff": True, "max_track_retries": 0,
                     "scheduler_retry_after_hours": 24, "audio_format": "mp3"},
        )
        monkeypatch.setattr(
            processing, "_download_tracks",
            lambda *a, **k: ([], [{"title": "Song"}], 0, {}),
        )
        monkeypatch.setattr(
            processing, "_handle_post_download", lambda *a, **k: {"ok": True},
        )
        result = processing.process_album_download(77, ignore_backoff=True)
        assert result == {"ok": True}
        assert "ytmusic" in calls



class TestAlbumSourceHint:
    def _run(self, monkeypatch, tmp_path, hinted):
        import processing
        calls, logs, seen = [], [], {}
        TestDeferredAlbumSkipsNetworkWork()._wire(
            monkeypatch, tmp_path, calls, logs,
        )
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"track_retry_backoff": True, "max_track_retries": 0,
                     "scheduler_retry_after_hours": 24, "audio_format": "mp3"},
        )
        monkeypatch.setattr(
            processing, "album_from_ytmusic_hint",
            lambda pid, bid, artist: (
                seen.setdefault("hint", (pid, bid, artist)) and hinted
            ),
        )

        def fake_download(tracks, path, album, ctx, state):
            seen["ctx"] = ctx
            return [], [{"title": "Song"}], 0, {}

        monkeypatch.setattr(processing, "_download_tracks", fake_download)
        monkeypatch.setattr(
            processing, "_handle_post_download", lambda *a, **k: {"ok": True},
        )
        processing.process_album_download(77)
        return calls, seen

    def test_hint_is_used_and_album_search_skipped(self, tmp_path, monkeypatch):
        models.set_album_source_hint(77, "OLAK5uy_picked", "MPREb_picked")
        album = {
            "playlist_url": "https://music.youtube.com/playlist?list=OLAK5uy_picked",
            "playlist_id": "OLAK5uy_picked",
            "entries": [{"url": "u", "title": "Song", "duration": 1, "channel": "Art"}],
        }
        calls, seen = self._run(monkeypatch, tmp_path, album)
        assert seen["hint"] == ("OLAK5uy_picked", "MPREb_picked", "Art")
        assert seen["ctx"]["ytmusic_album"] is album
        assert "ytmusic" not in calls

    def test_unusable_hint_falls_back_to_search(self, tmp_path, monkeypatch):
        models.set_album_source_hint(77, "OLAK5uy_gone")
        calls, seen = self._run(monkeypatch, tmp_path, None)
        assert seen["hint"][0] == "OLAK5uy_gone"
        assert "ytmusic" in calls

    def test_no_hint_searches_as_before(self, tmp_path, monkeypatch):
        calls, seen = self._run(monkeypatch, tmp_path, None)
        assert "hint" not in seen
        assert "ytmusic" in calls


def _state_track(title, number):
    return {
        "track_title": title, "track_number": number, "status": "pending",
        "youtube_url": "", "youtube_title": "", "progress_percent": "",
        "progress_speed": "", "error_message": "", "skip": False,
    }


def _ok_download(candidate, output_path, **kwargs):
    open(output_path + ".mp3", "w").close()
    return {
        "success": True,
        "youtube_url": candidate["url"],
        "youtube_title": candidate["title"],
        "match_score": candidate.get("score", 0.0),
        "duration_seconds": candidate.get("duration", 0),
    }


_PLAIN_CFG = {
    "xml_metadata_enabled": False, "acoustid_enabled": False,
    "audio_format": "mp3",
}


class TestTrackWorkerException:
    def test_exception_records_failure_and_cleans_temp(
        self, tmp_path, monkeypatch,
    ):
        import processing
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        track = {"title": "Boom", "trackNumber": 3, "duration": 1000}
        monkeypatch.setattr(processing, "load_config", lambda: _PLAIN_CFG)
        monkeypatch.setattr(
            processing, "search_youtube_candidates",
            lambda *a, **k: [{
                "url": "https://www.youtube.com/watch?v=abcdefghijk",
                "title": "Boom", "duration": 1, "score": 0.99,
            }],
        )
        monkeypatch.setattr(
            processing, "download_youtube_candidate", _ok_download,
        )

        def boom(*a, **k):
            raise RuntimeError("tagger exploded")

        monkeypatch.setattr(processing, "tag_audio_file", boom)
        state = processing._make_download_state()
        state["tracks"] = [_state_track("Boom", 3)]
        failed, succeeded, _size, _stats = processing._download_tracks(
            [track], album_path, {"tracks": [track]}, _make_album_ctx(),
            state,
        )
        assert succeeded == []
        assert len(failed) == 1
        assert failed[0]["reason"].startswith("Internal error")
        assert "tagger exploded" in failed[0]["reason"]
        assert state["tracks"][0]["status"] == "failed"
        assert [f for f in os.listdir(album_path) if f.startswith("temp_")] == []
        rows = models.get_track_downloads_for_album(42)
        assert len(rows) == 1
        assert rows[0]["success"] == 0


class TestPostprocessFailureReason:
    @pytest.fixture(autouse=True)
    def isolate_config(self, tmp_path, monkeypatch):
        import processing
        monkeypatch.setattr("config.CONFIG_FILE", str(tmp_path / "config.json"))
        self.notified = []
        monkeypatch.setattr(
            processing, "send_notifications",
            lambda *a, **k: self.notified.append(k),
        )

    @staticmethod
    def _fail_with(tmp_path, monkeypatch, error, n_tracks=1):
        import processing
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        tracks = [
            {"title": f"T{i}", "trackNumber": i, "duration": 1000}
            for i in range(1, n_tracks + 1)
        ]
        monkeypatch.setattr(processing, "load_config", lambda: _PLAIN_CFG)
        monkeypatch.setattr(
            processing, "search_youtube_candidates",
            lambda *a, **k: [{
                "url": "https://www.youtube.com/watch?v=abcdefghijk",
                "title": "T", "duration": 1, "score": 0.99,
            }],
        )
        monkeypatch.setattr(
            processing, "download_youtube_candidate",
            lambda *a, **k: {"success": False, "error_message": error},
        )
        state = processing._make_download_state()
        state["tracks"] = [_state_track(t["title"], t["trackNumber"])
                           for t in tracks]
        return processing._download_tracks(
            tracks, album_path, {"tracks": tracks}, _make_album_ctx(), state,
        )[0]

    def test_full_disk_pauses_the_queue_and_notifies_once(
        self, tmp_path, monkeypatch,
    ):
        import config
        failed = self._fail_with(
            tmp_path, monkeypatch,
            "ERROR: [Errno 28] No space left on device", n_tracks=3,
        )
        assert len(failed) == 3
        config.invalidate_config_cache()
        assert config.load_config()["queue_paused"] is True
        assert len(self.notified) == 1
        assert self.notified[0]["log_type"] == "album_error"

    def test_failures_are_recorded_when_config_is_on_the_full_disk(
        self, tmp_path, monkeypatch,
    ):
        import processing

        def full(mutate):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(processing, "update_config", full)
        failed = self._fail_with(
            tmp_path, monkeypatch,
            "ERROR: [Errno 28] No space left on device", n_tracks=2,
        )
        assert [f["reason"].startswith(models.DISK_FULL_PREFIX) for f in failed] == [True, True]

    def test_ordinary_failure_leaves_the_queue_running(
        self, tmp_path, monkeypatch,
    ):
        import config
        self._fail_with(tmp_path, monkeypatch, "No match")
        config.invalidate_config_cache()
        assert not config.load_config().get("queue_paused")
        assert self.notified == []

    @pytest.mark.parametrize("message", ["", "ffmpeg exploded"])
    def test_reason_is_recognised_as_a_host_failure(
        self, tmp_path, monkeypatch, message,
    ):
        import processing
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        track = {"title": "Boom", "trackNumber": 3, "duration": 1000}
        monkeypatch.setattr(processing, "load_config", lambda: _PLAIN_CFG)
        monkeypatch.setattr(
            processing, "search_youtube_candidates",
            lambda *a, **k: [{
                "url": "https://www.youtube.com/watch?v=abcdefghijk",
                "title": "Boom", "duration": 1, "score": 0.99,
            }],
        )
        monkeypatch.setattr(
            processing, "download_youtube_candidate",
            lambda *a, **k: {
                "success": False, "postprocess_error": True,
                "error_message": message,
            },
        )
        state = processing._make_download_state()
        state["tracks"] = [_state_track("Boom", 3)]
        failed, succeeded, _size, _stats = processing._download_tracks(
            [track], album_path, {"tracks": [track]}, _make_album_ctx(),
            state,
        )
        assert succeeded == []
        assert failed[0]["reason"].startswith(models.HOST_FAILURE_PREFIX)
        assert models.get_track_failure_counts(42) == {}

    def test_full_disk_is_not_charged_to_the_track(self, tmp_path, monkeypatch):
        # With the disk full every track fails; counting that would back them
        # off (or drop them with max_track_retries) once space is freed.
        import processing
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        track = {"title": "Boom", "trackNumber": 3, "duration": 1000}
        monkeypatch.setattr(processing, "load_config", lambda: _PLAIN_CFG)
        monkeypatch.setattr(
            processing, "search_youtube_candidates",
            lambda *a, **k: [{
                "url": "https://www.youtube.com/watch?v=abcdefghijk",
                "title": "Boom", "duration": 1, "score": 0.99,
            }],
        )
        monkeypatch.setattr(
            processing, "download_youtube_candidate",
            lambda *a, **k: {
                "success": False,
                "error_message": "ERROR: unable to write data: [Errno 28]"
                                 " No space left on device",
            },
        )
        state = processing._make_download_state()
        state["tracks"] = [_state_track("Boom", 3)]
        failed, _ok, _size, _stats = processing._download_tracks(
            [track], album_path, {"tracks": [track]}, _make_album_ctx(),
            state,
        )
        assert failed[0]["reason"].startswith(models.DISK_FULL_PREFIX)
        assert "No space left" in failed[0]["reason"]
        assert models.get_track_failure_counts(42) == {}


class TestBlockedIpFailures:
    """With a VPN that answers a block with a new IP, a track that fails
    while YouTube refuses requests failed because of the IP (not charged to
    the track), and the tracks not started yet wait for the new one."""

    CFG = {
        **_PLAIN_CFG, "concurrent_tracks": 1,
        "gluetun_control_url": "http://gluetun:8000",
    }
    BLOCK = "ERROR: [youtube] x: Sign in to confirm you\u2019re not a bot"

    @staticmethod
    def _fail(error_message="Download failed after all attempts: ERROR: [yo", **extra):
        # Truncated like the real message: the label cannot rely on its text.
        return {"success": False, "error_message": error_message, **extra}

    def _run(
        self, monkeypatch, tmp_path, titles, download, *,
        cfg=None, control_url="http://gluetun:8000", search=None,
        is_client=False,
    ):
        import processing
        import vpn
        album_path = str(tmp_path / "album")
        os.makedirs(album_path)
        cfg = cfg or self.CFG
        monkeypatch.setattr(processing, "load_config", lambda: cfg)
        monkeypatch.setattr(vpn, "control_url", lambda cfg=None: control_url)
        calls = {"search": 0, "download": 0}

        def _search(*a, **k):
            calls["search"] += 1
            if search:
                return search()
            return [{"url": "https://www.youtube.com/watch?v=abcdefghijk",
                     "title": "t", "duration": 1, "score": 0.99}]

        def _download(candidate, output_path, **kwargs):
            calls["download"] += 1
            return download(candidate, output_path, **kwargs)

        monkeypatch.setattr(processing, "search_youtube_candidates", _search)
        monkeypatch.setattr(processing, "download_youtube_candidate", _download)
        monkeypatch.setattr(processing, "tag_audio_file", lambda *a, **k: None)
        tracks = [
            {"title": t, "trackNumber": i + 1, "duration": 1000}
            for i, t in enumerate(titles)
        ]
        state = processing._make_download_state()
        state["is_client"] = is_client
        state["tracks"] = [_state_track(t, i + 1) for i, t in enumerate(titles)]
        failed, succeeded, _size, _stats = processing._download_tracks(
            tracks, album_path, {"tracks": tracks}, _make_album_ctx(), state,
        )
        return failed, succeeded, state, calls

    def _blocked_download(self, candidate, output_path, **kwargs):
        import vpn
        vpn.note_block(self.BLOCK)
        return self._fail()

    def test_a_block_is_not_charged_to_the_track(self, tmp_path, monkeypatch):
        failed, _ok, _state, _calls = self._run(
            monkeypatch, tmp_path, ["Boom"], self._blocked_download,
        )
        assert failed[0]["reason"].startswith(models.BLOCKED_PREFIX)
        assert models.get_track_failure_counts(42) == {}

    @staticmethod
    def _three_candidates():
        return [
            {"url": f"https://www.youtube.com/watch?v=abcdefghij{c}",
             "title": "t", "duration": 1, "score": score}
            for c, score in (("a", 0.99), ("b", 0.98), ("c", 0.97))
        ]

    def test_an_ip_youtube_refuses_stops_the_remaining_candidates(
        self, tmp_path, monkeypatch,
    ):
        """Every other candidate would be refused on the same address, and a
        track that keeps trying holds the album, so the VPN cannot rotate."""
        def _refused(candidate, output_path, **kwargs):
            import vpn
            vpn.note_block(self.BLOCK)
            return self._fail(
                "YouTube refused requests from this IP: x", ip_blocked=True,
            )

        failed, _ok, _state, calls = self._run(
            monkeypatch, tmp_path, ["Boom"], _refused,
            search=self._three_candidates,
        )
        assert calls["download"] == 1
        assert failed[0]["reason"].startswith(models.BLOCKED_PREFIX)
        assert models.get_track_failure_counts(42) == {}

    def test_a_failure_not_flagged_as_the_ip_still_tries_every_candidate(
        self, tmp_path, monkeypatch,
    ):
        failed, _ok, _state, calls = self._run(
            monkeypatch, tmp_path, ["Boom"], self._blocked_download,
            search=self._three_candidates,
        )
        assert calls["download"] == 3
        assert failed[0]["reason"].startswith(models.BLOCKED_PREFIX)

    def test_the_same_failure_without_a_block_still_counts(
        self, tmp_path, monkeypatch,
    ):
        failed, _ok, _state, _calls = self._run(
            monkeypatch, tmp_path, ["Boom"], lambda *a, **k: self._fail(),
        )
        assert not failed[0]["reason"].startswith(models.BLOCKED_PREFIX)
        assert models.get_track_failure_counts(42)["Boom"]["failures"] == 1

    @pytest.mark.parametrize("cfg,control_url", [
        ({**CFG, "vpn_rotate_on_block": False}, "http://gluetun:8000"),
        (_PLAIN_CFG, ""),
    ], ids=["rotation-on-block-off", "no-vpn"])
    def test_without_a_rotation_to_come_nothing_changes(
        self, tmp_path, monkeypatch, cfg, control_url,
    ):
        failed, _ok, _state, _calls = self._run(
            monkeypatch, tmp_path, ["Boom", "Next"], self._blocked_download,
            cfg=cfg, control_url=control_url,
        )
        assert len(failed) == 2  # the album carries on, as it always did
        assert not any(
            f["reason"].startswith(models.BLOCKED_PREFIX) for f in failed
        )
        assert models.get_track_failure_counts(42)["Boom"]["failures"] == 1

    def test_the_tracks_not_started_yet_wait_for_the_new_ip(
        self, tmp_path, monkeypatch,
    ):
        failed, succeeded, state, calls = self._run(
            monkeypatch, tmp_path, ["A", "B", "C", "D"], self._blocked_download,
        )
        assert [f["title"] for f in failed] == ["A"]
        assert succeeded == []
        assert [t["status"] for t in state["tracks"]] == [
            "failed", "skipped", "skipped", "skipped",
        ]
        assert calls == {"search": 1, "download": 1}  # no more hammering
        assert models.get_track_failure_counts(42) == {}  # skipped: no row

    def test_a_block_that_a_track_survives_does_not_stop_the_album(
        self, tmp_path, monkeypatch,
    ):
        import vpn

        def survives(candidate, output_path, **kwargs):
            vpn.note_block(self.BLOCK)  # one client refused, another worked
            return _ok_download(candidate, output_path)

        failed, succeeded, state, calls = self._run(
            monkeypatch, tmp_path, ["A", "B"], survives,
        )
        assert failed == [] and len(succeeded) == 2
        assert calls["download"] == 2

    def test_a_blocked_search_is_the_ips_fault_too(self, tmp_path, monkeypatch):
        import vpn

        def blocked_search():
            vpn.note_block("HTTP Error 429: Too Many Requests")
            return []

        failed, _ok, _state, calls = self._run(
            monkeypatch, tmp_path, ["A", "B"], lambda *a, **k: self._fail(),
            search=blocked_search,
        )
        assert [f["title"] for f in failed] == ["A"]
        assert failed[0]["reason"].startswith(models.BLOCKED_PREFIX)
        assert calls["search"] == 1
        assert models.get_track_failure_counts(42) == {}

    def test_a_host_failure_keeps_its_own_label(self, tmp_path, monkeypatch):
        import vpn

        def host_failure(candidate, output_path, **kwargs):
            vpn.note_block(self.BLOCK)
            return self._fail("ffmpeg exploded", postprocess_error=True)

        failed, _ok, state, _calls = self._run(
            monkeypatch, tmp_path, ["A", "B"], host_failure,
        )
        assert failed[0]["reason"].startswith(models.HOST_FAILURE_PREFIX)
        assert [t["status"] for t in state["tracks"]] == ["failed", "failed"]


class TestBlockedAlbumMark:
    """A foreground run that stopped on a block is remembered, so the queue
    runner can put the album back once the VPN has a new IP."""

    @pytest.fixture(autouse=True)
    def _clean(self):
        import processing
        processing._blocked_albums.clear()
        processing._block_requeues.clear()
        yield
        processing._blocked_albums.clear()
        processing._block_requeues.clear()

    def _blocked_run(self, monkeypatch, tmp_path, **kwargs):
        run = TestBlockedIpFailures()
        return run._run(
            monkeypatch, tmp_path, ["A", "B"], run._blocked_download, **kwargs,
        )

    def test_a_blocked_run_marks_the_album(self, tmp_path, monkeypatch):
        import processing
        self._blocked_run(monkeypatch, tmp_path)
        assert processing._blocked_albums == {42}

    def test_a_download_client_job_is_not_marked(self, tmp_path, monkeypatch):
        """Lidarr retries its own grabs."""
        import processing
        self._blocked_run(monkeypatch, tmp_path, is_client=True)
        assert processing._blocked_albums == set()

    def test_a_run_without_a_block_is_not_marked(self, tmp_path, monkeypatch):
        import processing
        run = TestBlockedIpFailures()
        run._run(monkeypatch, tmp_path, ["A"], lambda *a, **k: run._fail())
        assert processing._blocked_albums == set()

    @staticmethod
    def _album_run(monkeypatch, tmp_path, fake_download_tracks):
        import processing
        album = TestEarlyExitsWriteLog._album()
        TestEarlyExitsWriteLog._wire(monkeypatch, tmp_path, album, [])
        for name in (
            "get_itunes_artwork", "get_cover_art_archive_artwork",
            "get_deezer_artwork", "find_album_on_ytmusic",
        ):
            monkeypatch.setattr(processing, name, lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "_resolve_track_artists", lambda *a, **k: None,
        )
        monkeypatch.setattr(processing, "set_permissions", lambda *a, **k: None)
        monkeypatch.setattr(processing, "_download_tracks", fake_download_tracks)
        monkeypatch.setattr(
            processing, "_handle_post_download", lambda *a, **k: {"ok": 1},
        )
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())
        return processing.process_album_download(88)

    def test_a_user_stop_drops_the_mark(self, tmp_path, monkeypatch):
        """The user stopped it: it must not come back on its own."""
        import processing

        def stopped(tracks, album_path, album_, ctx, state):
            processing._blocked_albums.add(88)
            state["stop"] = True
            return [], [{"title": "Song", "track_num": 1}], 0, {}

        self._album_run(monkeypatch, tmp_path, stopped)
        assert processing._blocked_albums == set()

    def test_a_blocked_run_keeps_the_mark_until_the_runner_reads_it(
        self, tmp_path, monkeypatch,
    ):
        import processing

        def blocked(tracks, album_path, album_, ctx, state):
            processing._blocked_albums.add(88)
            return [], [], 0, {}

        self._album_run(monkeypatch, tmp_path, blocked)
        assert processing._blocked_albums == {88}

    def test_a_new_run_forgets_an_old_mark(self, tmp_path, monkeypatch):
        import processing
        processing._blocked_albums.add(88)
        self._album_run(
            monkeypatch, tmp_path, lambda *a, **k: ([], [], 0, {}),
        )
        assert processing._blocked_albums == set()


class TestEarlyExitsWriteLog:
    @pytest.fixture(autouse=True)
    def reset_state(self):
        import processing
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())
        yield
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())

    @staticmethod
    def _album(tracks=None, path="/m/Art"):
        return {
            "id": 88, "title": "A", "foreignAlbumId": "mbid",
            "releaseDate": "2020-01-01",
            "artist": {"artistName": "Art", "id": 1, "path": path},
            "tracks": (
                [{"title": "Song", "trackNumber": 1}]
                if tracks is None else tracks
            ),
            "images": [],
        }

    @staticmethod
    def _wire(monkeypatch, tmp_path, album, logs, refreshes=None):
        import processing
        monkeypatch.setattr(processing, "DOWNLOAD_DIR", str(tmp_path))
        monkeypatch.setattr(processing, "lidarr_request", lambda *a, **k: album)
        monkeypatch.setattr(
            processing, "lidarr_request_with_retry",
            lambda *a, **k: (refreshes if refreshes is not None else []).append(
                k.get("data")
            ),
        )
        monkeypatch.setattr(processing, "get_valid_release_id", lambda a: 1)
        monkeypatch.setattr(processing, "makedirs_safe", lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "relax_dir_permissions", lambda *a, **k: None,
        )
        monkeypatch.setattr(
            processing, "_send_album_notification", lambda *a, **k: None,
        )
        monkeypatch.setattr(processing, "get_itunes_tracks", lambda *a: [])
        monkeypatch.setattr(
            processing, "load_config", lambda: {"audio_format": "mp3"},
        )
        monkeypatch.setattr(
            processing.models, "add_log",
            lambda **k: logs.append(k.get("log_type")),
        )

    def test_lidarr_album_error_logs(self, tmp_path, monkeypatch):
        import processing
        logs = []
        self._wire(monkeypatch, tmp_path, {"error": "boom"}, logs)
        result = processing.process_album_download(88)
        assert "error" in result
        assert logs == ["album_error"]

    def test_download_path_unset_logs(self, tmp_path, monkeypatch):
        import processing
        logs = []
        self._wire(monkeypatch, tmp_path, self._album(), logs)
        monkeypatch.setattr(processing, "DOWNLOAD_DIR", "")
        result = processing.process_album_download(88)
        assert "error" in result
        assert logs == ["album_error"]

    def test_no_valid_release_logs(self, tmp_path, monkeypatch):
        import processing
        logs = []
        self._wire(monkeypatch, tmp_path, self._album(), logs)
        monkeypatch.setattr(processing, "get_valid_release_id", lambda a: 0)
        result = processing.process_album_download(88)
        assert "error" in result
        assert logs == ["album_error"]

    @pytest.mark.parametrize("exc_factory", [
        lambda: __import__("utils").BaseNotMountedError("not mounted"),
        lambda: PermissionError("denied"),
    ])
    def test_makedirs_failure_logs(self, tmp_path, monkeypatch, exc_factory):
        import processing
        logs = []
        self._wire(monkeypatch, tmp_path, self._album(), logs)

        def fail(*a, **k):
            raise exc_factory()

        monkeypatch.setattr(processing, "makedirs_safe", fail)
        result = processing.process_album_download(88)
        assert "error" in result
        assert logs == ["album_error"]

    def test_logged_error_starts_scheduler_cooldown(self, tmp_path, monkeypatch):
        import processing
        logs = []
        real_add_log = models.add_log
        self._wire(monkeypatch, tmp_path, self._album(), logs)
        monkeypatch.setattr(processing.models, "add_log", real_add_log)
        monkeypatch.setattr(processing, "get_valid_release_id", lambda a: 0)
        processing.process_album_download(88)
        assert 88 in models.get_attempted_album_ids_since(0)

    def test_empty_tracklist_is_an_error_not_a_skip(
        self, tmp_path, monkeypatch,
    ):
        import processing
        logs, refreshes = [], []
        self._wire(
            monkeypatch, tmp_path, self._album(tracks=[]), logs, refreshes,
        )
        result = processing.process_album_download(88)
        assert "error" in result
        assert "tracklist" in result["error"].lower()
        assert logs == ["album_error"]
        assert refreshes == []


class TestArtistFolderFromLidarrPath:
    @pytest.fixture(autouse=True)
    def reset_state(self):
        import processing
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())
        yield
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())

    @pytest.mark.parametrize("lidarr_path,expected", [
        ("C:\\Music\\AC-DC", "AC-DC"),
        ("C:\\Music\\AC-DC\\", "AC-DC"),
        ("/music/K+DA/", "K+DA"),
        ("/music/Bad:Name?", "BadName"),
        ("", "Art"),
    ])
    def test_folder_name(self, tmp_path, monkeypatch, lidarr_path, expected):
        import processing
        album = TestEarlyExitsWriteLog._album(path=lidarr_path)
        logs, seen = [], []
        TestEarlyExitsWriteLog._wire(monkeypatch, tmp_path, album, logs)
        monkeypatch.setattr(
            processing, "_filter_tracks",
            lambda t, f, p, d=None: seen.append(p) or [],
        )
        processing.process_album_download(88)
        assert seen == [os.path.join(str(tmp_path), expected, "A (2020)")]


class TestTrackNumberConsistency:
    def test_helper_prefers_number_then_absolute_then_position(self):
        import processing
        a = {"title": "A", "trackNumber": "A1"}
        b = {"title": "B", "trackNumber": None}
        c = {"title": "C", "trackNumber": "2", "absoluteTrackNumber": 14}
        d = {"title": "D", "trackNumber": "B2", "absoluteTrackNumber": 9}
        album = [a, b, c, d]
        assert processing._track_number(a, album) == 1
        assert processing._track_number(b, album) == 2
        assert processing._track_number(c, album) == 2
        assert processing._track_number(d, album) == 9
        assert processing._track_number({"trackNumber": "x"}, album, 5) == 5

    def test_filter_finds_vinyl_tracks_already_on_disk(
        self, tmp_path, monkeypatch,
    ):
        import processing
        monkeypatch.setattr(
            processing, "load_config", lambda: {"audio_format": "mp3"},
        )
        tracks = [
            {"title": "Side A Song", "trackNumber": "A1"},
            {"title": "Side B Song", "trackNumber": "B1"},
        ]
        (tmp_path / "01 - Side A Song.mp3").write_text("x")
        (tmp_path / "02 - Side B Song.mp3").write_text("x")
        assert processing._filter_tracks(tracks, False, str(tmp_path)) == []

    def test_worker_names_file_by_album_position(self, tmp_path, monkeypatch):
        import processing
        album_path = str(tmp_path)
        a1 = {"title": "Side A Song", "trackNumber": "A1", "hasFile": True}
        b1 = {"title": "Side B Song", "trackNumber": "B1"}
        monkeypatch.setattr(processing, "load_config", lambda: _PLAIN_CFG)
        monkeypatch.setattr(
            processing, "search_youtube_candidates",
            lambda *a, **k: [{
                "url": "u", "title": "Side B Song", "duration": 1,
                "score": 0.99,
            }],
        )
        monkeypatch.setattr(
            processing, "download_youtube_candidate", _ok_download,
        )
        monkeypatch.setattr(processing, "tag_audio_file", lambda *a, **k: None)
        state = processing._make_download_state()
        state["tracks"] = [_state_track("Side B Song", 2)]
        _f, succeeded, _s, _v = processing._download_tracks(
            [b1], album_path, {"tracks": [a1, b1]}, _make_album_ctx(), state,
        )
        assert succeeded[0]["track_num"] == 2
        assert os.path.exists(os.path.join(album_path, "02 - Side B Song.mp3"))

    def test_state_track_number_uses_album_position(
        self, tmp_path, monkeypatch,
    ):
        import processing
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())
        album = TestEarlyExitsWriteLog._album(tracks=[
            {"title": "Side A Song", "trackNumber": "A1", "hasFile": True},
            {"title": "Side B Song", "trackNumber": "B1"},
        ])
        logs, seen = [], []
        TestEarlyExitsWriteLog._wire(monkeypatch, tmp_path, album, logs)
        for name in (
            "get_itunes_artwork", "get_cover_art_archive_artwork",
            "get_deezer_artwork", "find_album_on_ytmusic",
        ):
            monkeypatch.setattr(processing, name, lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "_resolve_track_artists", lambda *a, **k: None,
        )
        monkeypatch.setattr(processing, "set_permissions", lambda *a, **k: None)

        def fake_download_tracks(tracks, album_path, album_, ctx, state):
            seen.extend(t["track_number"] for t in state["tracks"])
            return [], [], 0, {}

        monkeypatch.setattr(processing, "_download_tracks", fake_download_tracks)
        monkeypatch.setattr(
            processing, "_handle_post_download", lambda *a, **k: {"ok": 1},
        )
        processing.process_album_download(88)
        assert seen == [2]


class TestSkipDuringConversion:
    def test_skip_waits_for_thread_before_cleanup(self, tmp_path, monkeypatch):
        import threading
        import time as _t
        import processing
        attempt_temp = str(tmp_path / "temp_01_deadbeef")
        finished = threading.Event()

        def slow_download(candidate, tmp, **kwargs):
            _t.sleep(1.0)
            open(tmp + ".m4a", "w").close()
            finished.set()
            return {"success": True}

        monkeypatch.setattr(
            processing, "download_youtube_candidate", slow_download,
        )
        track_state = {"status": "downloading"}
        out = processing._download_candidate_threaded(
            {"title": "x"}, attempt_temp, None, lambda: True, track_state,
        )
        assert out is None
        assert track_state["status"] == "skipped"
        assert finished.wait(5)
        assert not os.path.exists(attempt_temp + ".m4a")

    def test_copy_to_lidarr_skips_temp_and_partial_files(
        self, tmp_path, monkeypatch,
    ):
        import processing
        album = tmp_path / "dl" / "Art" / "A"
        album.mkdir(parents=True)
        for name in (
            "01 - Song.mp3", "cover.jpg", "temp_02_abcd1234.m4a",
            "03 - Other.mp3.part",
        ):
            (album / name).write_text("x")
        lib = tmp_path / "lib"
        lib.mkdir()
        monkeypatch.setattr(processing, "DOWNLOAD_DIR", str(tmp_path / "dl"))
        monkeypatch.setattr(
            processing, "makedirs_safe",
            lambda p, bases: os.makedirs(p, exist_ok=True),
        )
        monkeypatch.setattr(processing, "set_permissions", lambda *a, **k: None)
        _imp, lib_album, ok = processing._copy_to_lidarr(
            str(lib), str(album), "Art", "A",
        )
        assert ok is True
        assert sorted(os.listdir(lib_album)) == ["01 - Song.mp3", "cover.jpg"]

    def test_copy_to_lidarr_same_path_keeps_files(self, tmp_path, monkeypatch):
        """LIDARR_PATH == DOWNLOAD_PATH: no copy and copy_succeeded=False,
        so the caller never deletes the only copy of the album."""
        import processing
        dl = tmp_path / "dl"
        album = dl / "Art" / "A"
        album.mkdir(parents=True)
        (album / "01 - Song.mp3").write_text("x")
        monkeypatch.setattr(processing, "DOWNLOAD_DIR", str(dl))
        monkeypatch.chdir(tmp_path)
        result = processing._copy_to_lidarr(
            str(dl) + os.sep, str(album), "Art", "A",
        )
        assert result == (str(album), "", False)
        assert not (tmp_path / "Art").exists()
        assert (album / "01 - Song.mp3").exists()


class TestBannedUrlMatchesByVideoId:
    def test_album_candidate_banned_under_other_url_form(
        self, tmp_path, monkeypatch,
    ):
        import processing
        searched = []
        monkeypatch.setattr(processing, "load_config", lambda: _PLAIN_CFG)
        monkeypatch.setattr(
            processing.models, "get_banned_urls_for_track",
            lambda *a: {"https://www.youtube.com/watch?v=abcdefghijk"},
        )
        monkeypatch.setattr(
            processing, "match_album_track",
            lambda *a, **k: {
                "url": "https://music.youtube.com/watch?v=abcdefghijk",
                "title": "Song",
            },
        )
        monkeypatch.setattr(
            processing, "search_youtube_candidates",
            lambda *a, **k: searched.append(a) or [],
        )
        track = {"title": "Song", "trackNumber": 1}
        state = processing._make_download_state()
        state["tracks"] = [_state_track("Song", 1)]
        ctx = _make_album_ctx(
            ytmusic_album={"entries": [{}], "playlist_url": "p"},
        )
        processing._download_tracks(
            [track], str(tmp_path), {"tracks": [track]}, ctx, state,
        )
        assert len(searched) == 1


class TestAnyDownloadActive:
    @pytest.fixture(autouse=True)
    def reset_state(self):
        import processing
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())
        yield
        processing._active_states.clear()
        processing.download_process.update(processing._make_download_state())

    def test_idle(self):
        import processing
        assert processing.any_download_active() is False

    def test_foreground_active(self):
        import processing
        processing.download_process["active"] = True
        assert processing.any_download_active() is True

    def test_background_client_job_active(self):
        import processing
        processing._active_states[7] = {"active": True, "is_client": True}
        assert processing.any_download_active() is True

    def test_inactive_registered_state(self):
        import processing
        processing._active_states[7] = {"active": False}
        assert processing.any_download_active() is False


class TestAlbumFirstRecovery:
    _VERIFY_CFG = {
        "xml_metadata_enabled": False, "acoustid_enabled": True,
        "acoustid_api_key": "k", "audio_format": "mp3",
    }

    def _run(self, tmp_path, monkeypatch, cfg, album_candidate, search,
             download, verify=None, track=None):
        import processing
        album_path = str(tmp_path / "album")
        os.makedirs(album_path, exist_ok=True)
        track = track or {
            "title": "Song", "trackNumber": 1, "duration": 200000,
            "foreignRecordingId": "rec",
        }
        searched = []
        monkeypatch.setattr(processing, "load_config", lambda: cfg)
        monkeypatch.setattr(processing, "tag_audio_file", lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "match_album_track",
            lambda *a, **k: dict(album_candidate) if album_candidate else None,
        )

        def fake_search(*a, **k):
            searched.append(a)
            return [dict(c) for c in search]

        monkeypatch.setattr(processing, "search_youtube_candidates", fake_search)
        monkeypatch.setattr(processing, "download_youtube_candidate", download)
        if verify:
            monkeypatch.setattr(processing, "verify_fingerprint", verify)
        state = processing._make_download_state()
        state["tracks"] = [_state_track(track["title"], 1)]
        ctx = _make_album_ctx(
            ytmusic_album={"entries": [{}], "playlist_url": "p"},
        )
        failed, succeeded, _, _ = processing._download_tracks(
            [track], album_path, {"tracks": [track]}, ctx, state,
        )
        return failed, succeeded, searched, album_path

    def test_unavailable_album_track_falls_back_to_search(
        self, tmp_path, monkeypatch,
    ):
        album = {
            "url": "https://music.youtube.com/watch?v=AAAAAAAAAAA",
            "title": "Song", "duration": 200, "score": 1.0,
            "source": "ytmusic",
        }
        other = {
            "url": "https://www.youtube.com/watch?v=BBBBBBBBBBB",
            "title": "Artist - Song", "duration": 200, "score": 0.9,
        }
        same = dict(other, url="https://www.youtube.com/watch?v=AAAAAAAAAAA")

        def download(candidate, output_path, **kwargs):
            if "AAAAAAAAAAA" in candidate["url"]:
                return {
                    "success": False, "unavailable": True,
                    "error_message": "Age-restricted video",
                }
            return _ok_download(candidate, output_path)

        failed, succeeded, searched, _ = self._run(
            tmp_path, monkeypatch, _PLAIN_CFG, album, [same, other], download,
        )
        assert failed == []
        assert len(searched) == 1
        assert succeeded[0]["youtube_url"].endswith("BBBBBBBBBBB")

    def test_failure_reason_says_why_the_download_failed(
        self, tmp_path, monkeypatch,
    ):
        album = {
            "url": "https://music.youtube.com/watch?v=AAAAAAAAAAA",
            "title": "Song", "duration": 200, "score": 1.0,
        }

        def download(candidate, output_path, **kwargs):
            return {
                "success": False, "unavailable": True,
                "error_message": "Age-restricted video: upload a cookies.txt",
            }

        failed, _, searched, _ = self._run(
            tmp_path, monkeypatch, _PLAIN_CFG, album, [], download,
        )
        assert len(searched) == 1
        assert "Age-restricted" in failed[0]["reason"]

    def test_official_album_track_without_acoustid_data_is_kept(
        self, tmp_path, monkeypatch,
    ):
        album = {
            "url": "https://music.youtube.com/watch?v=AAAAAAAAAAA",
            "title": "Song", "duration": 200, "score": 1.0,
        }
        downloads = []

        def download(candidate, output_path, **kwargs):
            downloads.append(candidate["url"])
            return _ok_download(candidate, output_path)

        failed, succeeded, searched, _ = self._run(
            tmp_path, monkeypatch, self._VERIFY_CFG, album, [], download,
            verify=lambda *a, **k: {
                "status": "unverified", "fp_data": {}, "matched_id": None,
            },
        )
        assert failed == []
        assert len(downloads) == 1
        assert searched == []

    def test_positional_match_is_not_trusted_on_mismatch(
        self, tmp_path, monkeypatch,
    ):
        album = {
            "url": "https://music.youtube.com/watch?v=AAAAAAAAAAA",
            "title": "Other Song", "duration": 200, "score": 1.0,
            "matched_by": "position",
        }
        failed, succeeded, searched, _ = self._run(
            tmp_path, monkeypatch, self._VERIFY_CFG, album, [], _ok_download,
            verify=lambda *a, **k: {
                "status": "mismatch",
                "fp_data": {"acoustid_score": 0.9,
                            "acoustid_recording_id": "x"},
                "matched_id": "x",
            },
        )
        assert len(failed) == 1
        assert len(searched) == 1
        assert models.get_banned_urls_for_track(42, "Song")

    def test_unverified_fallback_is_not_downloaded_twice(
        self, tmp_path, monkeypatch,
    ):
        downloads = []

        def download(candidate, output_path, **kwargs):
            downloads.append(candidate["url"])
            return _ok_download(candidate, output_path)

        search = [
            {"url": "https://www.youtube.com/watch?v=CCCCCCCCCCC",
             "title": "Song", "duration": 200, "score": 0.95},
        ]
        failed, succeeded, _, album_path = self._run(
            tmp_path, monkeypatch, self._VERIFY_CFG, None, search, download,
            verify=lambda *a, **k: {
                "status": "unverified", "fp_data": {}, "matched_id": None,
            },
        )
        assert failed == []
        assert len(downloads) == 1
        assert not [n for n in os.listdir(album_path) if n.startswith("temp_")]


class TestAlbumPosition:
    def test_orders_by_medium_then_track(self):
        import processing
        tracks = [
            {"id": 3, "mediumNumber": 2, "absoluteTrackNumber": 1},
            {"id": 1, "mediumNumber": 1, "absoluteTrackNumber": 1},
            {"id": 2, "mediumNumber": 1, "absoluteTrackNumber": 2},
        ]
        assert processing._album_position({"id": 3}, tracks) == (3, 3)
        assert processing._album_position({"id": 9}, tracks) == (None, 3)


class TestTrackLogLabels:
    def test_download_thread_keeps_the_track_label(self, tmp_path, monkeypatch):
        import logging
        import logutil
        import processing
        seen = []

        def download(candidate, output_path, **kwargs):
            record = logging.LogRecord("t", logging.INFO, "", 1, "x", (), None)
            logutil.TrackLabelFilter().filter(record)
            seen.append(record.track_label)
            return _ok_download(candidate, output_path)

        monkeypatch.setattr(processing, "download_youtube_candidate", download)
        state = {"status": "downloading"}
        with logutil.track_label("07"):
            processing._download_candidate_threaded(
                {"url": "u", "title": "t"}, str(tmp_path / "temp_07_x"),
                None, lambda: False, state,
            )
        assert seen == ["07"]


class TestArtistImageAfterDownload:
    def _run(self, monkeypatch, tmp_path, import_path):
        import processing
        calls, logs, seen = [], [], []
        TestDeferredAlbumSkipsNetworkWork()._wire(monkeypatch, tmp_path, calls, logs)
        album = TestDeferredAlbumSkipsNetworkWork()._album()
        album["artist"]["images"] = [
            {"coverType": "fanart", "remoteUrl": "https://img/fanart.jpg"},
            {"coverType": "poster", "url": "/MediaCover/1/poster.jpg", "remoteUrl": "https://img/poster.jpg"},
        ]
        monkeypatch.setattr(processing, "lidarr_request", lambda *a, **k: album)
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"track_retry_backoff": True, "max_track_retries": 0,
                     "scheduler_retry_after_hours": 24, "audio_format": "mp3",
                     "lidarr_path": str(tmp_path / "music")},
        )
        monkeypatch.setattr(processing, "_download_tracks", lambda *a, **k: ([], [{"title": "Song"}], 0, {}))
        monkeypatch.setattr(processing, "_handle_post_download", lambda *a, **k: None)
        monkeypatch.setattr(processing, "_copy_to_lidarr", lambda *a: (import_path, import_path, True))
        monkeypatch.setattr(processing, "_log_import_result", lambda *a, **k: None)
        monkeypatch.setattr(
            processing, "ensure_artist_image",
            lambda artist_dir, name, urls, fallbacks=(): seen.append((artist_dir, name, urls, len(fallbacks))) or "saved",
        )
        processing.process_album_download(77, ignore_backoff=True)
        return seen

    def test_saves_into_the_final_artist_folder(self, tmp_path, monkeypatch):
        album_dir = str(tmp_path / "music" / "Art" / "A (2020)")
        seen = self._run(monkeypatch, tmp_path, album_dir)
        assert seen == [(str(tmp_path / "music" / "Art"), "Art", ["https://img/poster.jpg"], 1)]

    def test_no_import_path_no_image(self, tmp_path, monkeypatch):
        assert self._run(monkeypatch, tmp_path, "") == []


class TestCleanupAfterLibraryCopy:
    """After the copy to the library only the finished album leaves the
    download folder: another album of the same artist (a Lidarr grab still
    waiting to be imported, or an earlier album whose copy failed) stays."""

    def _run(self, monkeypatch, tmp_path):
        import processing
        TestArtistImageAfterDownload()._run(
            monkeypatch, tmp_path, str(tmp_path / "music" / "Art" / "A (2020)"),
        )
        return processing

    def test_keeps_other_albums_of_the_artist(self, tmp_path, monkeypatch):
        finished = tmp_path / "Art" / "A (2020)"
        other = tmp_path / "Art" / "B (2021)"
        finished.mkdir(parents=True)
        (finished / "cover.jpg").write_text("x")
        other.mkdir(parents=True)
        (other / "01 - Song.mp3").write_text("x")
        self._run(monkeypatch, tmp_path)
        assert not finished.exists()
        assert (other / "01 - Song.mp3").exists()

    def test_removes_the_artist_folder_once_empty(self, tmp_path, monkeypatch):
        finished = tmp_path / "Art" / "A (2020)"
        finished.mkdir(parents=True)
        (finished / "cover.jpg").write_text("x")
        self._run(monkeypatch, tmp_path)
        assert not (tmp_path / "Art").exists()


class TestLibraryCopyFailures:
    """A failed copy to the library is reported, and the next run copies the
    files instead of answering "nothing to download" for ever."""

    def _run(self, monkeypatch, tmp_path, *, downloaded=True, album=None, tracks_result=None):
        import processing
        calls, logs = [], []
        wiring = TestDeferredAlbumSkipsNetworkWork()
        wiring._wire(monkeypatch, tmp_path / "dl", calls, logs)
        (tmp_path / "music").mkdir(exist_ok=True)
        folder = tmp_path / "dl" / "Art" / "A (2020)"
        folder.mkdir(parents=True, exist_ok=True)
        if downloaded:
            (folder / "01 - Song.mp3").write_bytes(b"AUDIO")
        monkeypatch.setattr(processing, "makedirs_safe", lambda p, bases: os.makedirs(p, exist_ok=True))
        monkeypatch.setattr(processing, "send_notifications", lambda *a, **k: None)
        monkeypatch.setattr(processing, "ensure_artist_image", lambda *a, **k: None)
        monkeypatch.setattr(processing, "lidarr_request", lambda *a, **k: album or wiring._album())
        monkeypatch.setattr(
            processing, "load_config",
            lambda: {"audio_format": "mp3", "lidarr_path": str(tmp_path / "music")},
        )
        if tracks_result:
            monkeypatch.setattr(processing, "_download_tracks", lambda *a, **k: tracks_result)
            monkeypatch.setattr(processing, "_handle_post_download", lambda *a, **k: None)
        result = processing.process_album_download(77, ignore_backoff=True)
        return result, logs, folder, tmp_path / "music" / "Art" / "A (2020)"

    def _break_copies(self, monkeypatch):
        import processing

        def half(src, dst):
            with open(dst, "wb") as f:
                f.write(b"AU")
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(processing.shutil, "copyfile", half)

    def test_failure_is_logged_and_leaves_no_half_file(self, tmp_path, monkeypatch):
        self._break_copies(monkeypatch)
        album = TestDeferredAlbumSkipsNetworkWork()._album()
        album["tracks"].append({"title": "Two", "trackNumber": 2})
        _, logs, folder, library = self._run(
            monkeypatch, tmp_path, album=album,
            tracks_result=([], [{"title": "Two"}], 5, {}),
        )
        assert "import_failed" in logs and "import_success" not in logs
        assert (folder / "01 - Song.mp3").exists()
        assert os.listdir(library) == []

    def test_next_run_copies_the_files_left_behind(self, tmp_path, monkeypatch):
        models.add_track_download(
            album_id=77, album_title="A", artist_name="Art", track_title="Song",
            track_number=1, success=True, error_message="", youtube_url="",
            youtube_title="", match_score=1, duration_seconds=0,
            album_path=str(tmp_path / "dl" / "Art" / "A (2020)"),
            lidarr_album_path="", cover_url="",
        )
        result, logs, folder, library = self._run(monkeypatch, tmp_path)
        assert (library / "01 - Song.mp3").read_bytes() == b"AUDIO"
        assert not folder.exists()
        assert "import_success" in logs
        assert result["album_path"] == str(library)
        assert models.get_track_downloads_for_album(77)[0]["lidarr_album_path"] == str(library)

    def test_files_of_a_finished_lidarr_grab_are_left_for_lidarr(self, tmp_path, monkeypatch):
        models.upsert_client_job({
            "nzo_id": "n", "album_id": 77, "status": "completed", "added_ts": 1,
        })
        _, logs, folder, library = self._run(monkeypatch, tmp_path)
        assert (folder / "01 - Song.mp3").exists()
        assert not library.exists()
        assert "import_success" not in logs

    def test_every_track_skipped_is_not_a_success(self, tmp_path, monkeypatch):
        import processing
        monkeypatch.setattr(processing, "_download_tracks", lambda *a, **k: ([], [], 0, {}))
        result, logs, _, _ = self._run(monkeypatch, tmp_path, downloaded=False)
        assert result == {"stopped": True}
        assert "download_skipped" in logs
        assert not {"download_success", "import_success"} & set(logs)

    def test_a_cover_without_a_url_does_not_fail_the_album(self, tmp_path, monkeypatch):
        album = TestDeferredAlbumSkipsNetworkWork()._album()
        album["images"] = [{"coverType": "cover"}]
        result, logs, _, _ = self._run(monkeypatch, tmp_path, album=album)
        assert result["success"] is True
        assert "album_error" not in logs


class TestMultiDiscTrackNumbers:
    """Lidarr's trackNumber restarts on every disc. On a multi-disc album the
    file names (and the history row) use the album-wide number, so disc 1
    track 1 and disc 2 track 1 never share a file."""

    ALBUM = [
        {"title": "Intro", "trackNumber": "1", "absoluteTrackNumber": 1, "mediumNumber": 1},
        {"title": "Song", "trackNumber": "2", "absoluteTrackNumber": 2, "mediumNumber": 1},
        {"title": "Intro", "trackNumber": "1", "absoluteTrackNumber": 3, "mediumNumber": 2},
    ]

    def test_multi_disc_uses_the_album_wide_number(self):
        import processing
        assert [processing._track_number(t, self.ALBUM) for t in self.ALBUM] == [1, 2, 3]

    def test_single_disc_keeps_the_track_number(self):
        import processing
        album = [dict(t, mediumNumber=1, absoluteTrackNumber=9) for t in self.ALBUM[:2]]
        assert [processing._track_number(t, album) for t in album] == [1, 2]

    def test_second_disc_intro_is_not_taken_for_the_first(self, tmp_path, monkeypatch):
        import processing
        monkeypatch.setattr(processing, "load_config", lambda: {"audio_format": "mp3"})
        (tmp_path / "01 - Intro.mp3").write_text("x")  # disc 1 already done
        out = processing._filter_tracks(self.ALBUM, False, str(tmp_path))
        assert [(t["title"], t["mediumNumber"]) for t in out] == [
            ("Song", 1), ("Intro", 2),
        ]


class TestStallWatchdog:
    LIMIT = 30 * 60

    @pytest.fixture
    def stalled(self, monkeypatch):
        import processing

        state = processing._make_download_state()
        state.update(
            active=True, album_id=5, album_title="Album", artist_name="Artist",
            tracks=[{"status": "downloading", "progress_percent": "10%"}],
        )
        monkeypatch.setattr(processing, "_active_states", {5: state})
        monkeypatch.setattr(processing, "_stalls", {})
        monkeypatch.setattr(
            processing, "load_config", lambda: {"stall_timeout_minutes": 30},
        )
        calls = {"logs": [], "notes": [], "dequeued": [], "restarts": []}
        monkeypatch.setattr(
            processing, "_log_album_error",
            lambda *a: calls["logs"].append(a),
        )
        monkeypatch.setattr(
            processing, "send_notifications",
            lambda *a, **k: calls["notes"].append(a),
        )
        monkeypatch.setattr(
            processing.models, "dequeue_album", calls["dequeued"].append,
        )
        monkeypatch.setattr(
            processing, "restart_process", lambda: calls["restarts"].append(1),
        )
        return processing, state, calls

    def test_progress_keeps_the_album_running(self, stalled):
        processing, state, calls = stalled
        processing.check_stalled_downloads(now=0)
        state["tracks"][0]["progress_percent"] = "50%"
        processing.check_stalled_downloads(now=self.LIMIT - 1)
        processing.check_stalled_downloads(now=2 * self.LIMIT - 2)
        assert state["stop"] is False
        assert calls["logs"] == []

    def test_no_progress_stops_and_logs_the_album(self, stalled):
        processing, state, calls = stalled
        processing.check_stalled_downloads(now=0)
        processing.check_stalled_downloads(now=self.LIMIT)
        assert state["stop"] is True
        assert state["tracks"][0]["skip"] is True
        assert calls["logs"][0][0] == 5
        assert "30 minutes" in calls["logs"][0][3]
        assert len(calls["notes"]) == 1
        assert calls["restarts"] == []

    def test_still_stuck_after_the_grace_restarts_the_app(self, stalled):
        processing, state, calls = stalled
        processing.check_stalled_downloads(now=0)
        processing.check_stalled_downloads(now=self.LIMIT)
        state["tracks"][0]["status"] = "skipped"
        grace = processing.STALL_RESTART_GRACE_SECONDS
        processing.check_stalled_downloads(now=self.LIMIT + grace - 1)
        assert calls["restarts"] == []
        processing.check_stalled_downloads(now=self.LIMIT + grace)
        assert calls["dequeued"] == [5]
        assert calls["restarts"] == [1]

    def test_a_stopped_album_that_ends_is_forgotten(self, stalled):
        processing, state, calls = stalled
        processing.check_stalled_downloads(now=0)
        processing.check_stalled_downloads(now=self.LIMIT)
        processing._active_states.clear()
        processing.check_stalled_downloads(now=self.LIMIT * 3)
        assert calls["restarts"] == []
        assert processing._stalls == {}

    def test_post_download_stage_is_not_a_stall(self, stalled):
        processing, state, calls = stalled
        state["tracks"][0]["status"] = "done"
        processing.check_stalled_downloads(now=0)
        processing.check_stalled_downloads(now=10 * self.LIMIT)
        assert state["stop"] is False
        assert calls["logs"] == []

    def test_stopped_album_is_remembered_for_the_grab(self, stalled):
        processing, state, calls = stalled
        processing.check_stalled_downloads(now=0)
        processing.check_stalled_downloads(now=self.LIMIT)
        assert processing.consume_stall_stop(5) is True
        assert processing.consume_stall_stop(5) is False

    def test_stop_without_clearing_queue_spares_lidarr_grabs(self, stalled):
        processing, state, calls = stalled
        grab = processing._make_download_state()
        grab.update(active=True, is_client=True, tracks=[])
        processing._active_states[6] = grab
        foreground = processing.download_process
        foreground.update(active=True, tracks=[])
        try:
            processing.stop_download(clear_queue=False)
            assert foreground["stop"] is True
            assert grab["stop"] is False
        finally:
            foreground.update(processing._make_download_state())

    def test_zero_turns_the_watchdog_off(self, stalled, monkeypatch):
        processing, state, calls = stalled
        monkeypatch.setattr(
            processing, "load_config", lambda: {"stall_timeout_minutes": 0},
        )
        processing.check_stalled_downloads(now=0)
        processing.check_stalled_downloads(now=10 * self.LIMIT)
        assert state["stop"] is False


def test_outside_the_download_hours_holds_automatic_downloads(monkeypatch):
    import processing

    monkeypatch.setattr(
        processing, "load_config",
        lambda: {"download_window_start": "01:00",
                 "download_window_end": "07:00"},
    )
    monkeypatch.setattr(processing, "outside_download_window", lambda cfg: True)
    assert processing.automatic_downloads_held() is True
    monkeypatch.setattr(processing, "outside_download_window", lambda cfg: False)
    assert processing.automatic_downloads_held() is False
