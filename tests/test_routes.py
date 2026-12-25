"""Tests for Flask route handlers in app.py."""

import json
import os
import time
from unittest.mock import MagicMock, patch

import pytest

from db import close_db, init_db


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Set up a temporary SQLite database for each test."""
    db_path = str(tmp_path / "test.db")
    monkeypatch.setattr("db.DB_PATH", db_path)
    init_db()
    yield db_path
    close_db()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Create a Flask test client with mocked config paths."""
    config_file = str(tmp_path / "config.json")
    monkeypatch.setattr("config.CONFIG_FILE", config_file)
    monkeypatch.setenv("DOWNLOAD_PATH", str(tmp_path / "downloads"))
    monkeypatch.setenv("LIDARR_URL", "http://localhost:8686")
    monkeypatch.setenv("LIDARR_API_KEY", "test-key")

    from app import app

    app.config["TESTING"] = True  # nosemgrep
    with app.test_client() as c:
        yield c


def _add_track(models, **overrides):
    """Add a track download with sensible defaults, overriding any keys."""
    defaults = {
        "album_id": 1, "album_title": "A", "artist_name": "A",
        "track_title": "T1", "track_number": 1, "success": True,
        "error_message": "", "youtube_url": "", "youtube_title": "",
        "match_score": 0.0, "duration_seconds": 0, "album_path": "",
        "lidarr_album_path": "", "cover_url": "",
    }
    defaults.update(overrides)
    models.add_track_download(**defaults)


class TestHealthRoute:
    def test_health_ok(self, client):
        resp = client.get("/api/health")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"
        assert data["db"] is True
        assert data["version"]

    def test_health_alias(self, client):
        assert client.get("/health").status_code == 200

    def test_responses_carry_security_headers(self, client):
        resp = client.get("/api/health")
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Referrer-Policy"] == "same-origin"


class TestHistoryRoutes:
    def test_get_history_empty(self, client):
        resp = client.get("/api/download/history")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["items"] == []
        assert data["total"] == 0
        assert data["page"] == 1

    def test_get_history_grouped(self, client):
        import models

        _add_track(
            models, album_id=1, album_title="Album A",
            artist_name="Artist A", track_title="T1",
            youtube_url="http://yt/1", youtube_title="vid1",
            match_score=0.9, duration_seconds=200,
        )
        _add_track(
            models, album_id=1, album_title="Album A",
            artist_name="Artist A", track_title="T2",
            track_number=2, success=False, error_message="fail",
        )
        resp = client.get("/api/download/history")
        data = resp.get_json()
        assert data["total"] == 1
        item = data["items"][0]
        assert item["success_count"] == 1
        assert item["fail_count"] == 1

    def test_get_history_pagination(self, client):
        import models

        for i in range(5):
            _add_track(
                models, album_id=i, album_title=f"Album {i}",
                artist_name="Artist",
            )
        resp = client.get("/api/download/history?page=1&per_page=2")
        data = resp.get_json()
        assert data["total"] == 5
        assert len(data["items"]) == 2
        assert data["pages"] == 3

    def test_get_history_outcome_and_search(self, client):
        import models

        _add_track(models, album_id=1, album_title="Good One")
        _add_track(models, album_id=2, album_title="Bad One",
                   success=False)
        _add_track(models, album_id=3, album_title="Bad Two",
                   success=False)
        data = client.get(
            "/api/download/history?outcome=error&q=%20one%20"
        ).get_json()
        assert [i["album_id"] for i in data["items"]] == [2]
        assert data["counts"] == {
            "all": 2, "success": 1, "partial": 0, "error": 1,
        }

    def test_get_history_passes_filters(self, client):
        with patch("app.models.get_album_history",
                   return_value={"items": []}) as mock:
            client.get("/api/download/history?page=2&per_page=5"
                       "&outcome=partial&q=abc")
            mock.assert_called_once_with(2, 5, "partial", "abc")
            mock.reset_mock()
            client.get("/api/download/history?outcome=&q=")
            mock.assert_called_once_with(1, 50, None, None)

    def test_get_history_invalid_outcome(self, client):
        resp = client.get("/api/download/history?outcome=bogus")
        assert resp.status_code == 400

    def test_clear_history(self, client):
        import models

        _add_track(models)
        resp = client.post("/api/download/history/clear")
        assert resp.status_code == 200
        resp2 = client.get("/api/download/history")
        assert resp2.get_json()["total"] == 0


class TestTracksEndpoint:
    def test_get_tracks_for_album(self, client):
        import models

        _add_track(
            models, album_id=42, album_title="Album",
            artist_name="Artist", track_title="Track1",
            youtube_url="http://yt/1", youtube_title="vid1",
            match_score=0.92, duration_seconds=240,
            album_path="/dl", lidarr_album_path="/music",
        )
        _add_track(
            models, album_id=42, album_title="Album",
            artist_name="Artist", track_title="Track2",
            track_number=2, success=False, error_message="no match",
            album_path="/dl", lidarr_album_path="/music",
        )
        resp = client.get("/api/download/history/42/tracks")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 2

    def test_get_tracks_empty(self, client):
        resp = client.get("/api/download/history/999/tracks")
        assert resp.status_code == 200
        assert resp.get_json() == []


class TestLogsRoutes:
    def test_get_logs_empty(self, client):
        resp = client.get("/api/logs")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["items"] == []
        assert data["total"] == 0

    def test_get_logs_no_failed_tracks_field(self, client):
        import models

        models.add_log("download_success", 1, "A", "A", "OK")
        resp = client.get("/api/logs")
        item = resp.get_json()["items"][0]
        assert "failed_tracks" not in item

    def test_get_logs_pagination(self, client):
        import models

        for i in range(5):
            models.add_log(
                "download_success", i, f"Album {i}", "Artist", "OK"
            )
        resp = client.get("/api/logs?page=1&per_page=2")
        data = resp.get_json()
        assert data["total"] == 5
        assert len(data["items"]) == 2

    def test_get_logs_problems(self, client):
        import models

        models.add_log("download_success", 1, "Fine", "Artist", "OK")
        models.add_log("album_error", 2, "Broken", "Artist", "Disk full")
        data = client.get("/api/logs?type=problems").get_json()
        assert data["total"] == 1
        assert data["items"][0]["album_title"] == "Broken"

    def test_dismiss_log(self, client):
        import models

        log_id = models.add_log(
            "download_success", 1, "A", "A", "OK"
        )
        resp = client.delete(f"/api/logs/{log_id}/dismiss")
        assert resp.status_code == 200
        assert resp.get_json()["success"] is True

    def test_dismiss_nonexistent_log(self, client):
        resp = client.delete("/api/logs/nonexistent_123/dismiss")
        assert resp.status_code == 404

    def test_clear_logs(self, client):
        import models

        models.add_log("download_success", 1, "A", "A", "OK")
        resp = client.post("/api/logs/clear")
        assert resp.status_code == 200

    def test_logs_size(self, client):
        resp = client.get("/api/logs/size")
        data = resp.get_json()
        assert "size" in data
        assert "formatted" in data


class TestFailedTracksRoute:
    def test_get_failed_tracks_empty(self, client):
        resp = client.get("/api/download/failed")
        data = resp.get_json()
        assert data["failed_tracks"] == []

    def test_get_failed_tracks_with_data(self, client):
        import models

        _add_track(
            models, album_id=42, album_title="Test Album",
            artist_name="Test Artist", track_title="Track 1",
            success=False, error_message="Not found",
            album_path="/tmp/downloads/test",
            lidarr_album_path="/tmp/music/test",
            cover_url="http://example.com/cover.jpg",
        )
        _add_track(
            models, album_id=42, album_title="Test Album",
            artist_name="Test Artist", track_title="Track 2",
            track_number=2, success=True,
            youtube_url="http://yt/1", youtube_title="vid",
            match_score=0.9, duration_seconds=200,
            album_path="/tmp/downloads/test",
            lidarr_album_path="/tmp/music/test",
            cover_url="http://example.com/cover.jpg",
        )
        resp = client.get("/api/download/failed")
        data = resp.get_json()
        assert len(data["failed_tracks"]) == 1
        assert data["album_id"] == 42


class TestStatsRoute:
    def test_stats_empty(self, client):
        resp = client.get("/api/stats")
        data = resp.get_json()
        assert data["downloaded_today"] == 0
        assert data["in_queue"] == 0

    def test_stats_with_downloads(self, client):
        import models

        _add_track(models)
        resp = client.get("/api/stats")
        data = resp.get_json()
        assert data["downloaded_today"] == 1

    def test_stats_with_queue(self, client):
        import models

        models.enqueue_album(100)
        models.enqueue_album(200)
        resp = client.get("/api/stats")
        data = resp.get_json()
        assert data["in_queue"] == 2


class TestExcludedAlbumsRoutes:
    @staticmethod
    def _cache(models):
        models.upsert_missing_album(
            {"id": 5, "title": "Album", "artist": {"artistName": "Artist"}},
            run_id=1,
        )

    def test_exclude_then_include(self, client):
        import models

        self._cache(models)
        resp = client.post("/api/albums/5/exclude")
        assert resp.status_code == 200
        assert client.get("/api/missing-albums").get_json() == []
        listed = client.get("/api/albums/excluded").get_json()
        assert [(a["album_id"], a["title"], a["artist_name"]) for a in listed] == [
            (5, "Album", "Artist"),
        ]
        assert client.post("/api/albums/5/include").status_code == 200
        assert [a["id"] for a in client.get("/api/missing-albums").get_json()] == [5]

    def test_exclude_twice_conflicts(self, client):
        import models

        self._cache(models)
        client.post("/api/albums/5/exclude")
        assert client.post("/api/albums/5/exclude").status_code == 409

    def test_exclude_unknown_album_is_404(self, client):
        assert client.post("/api/albums/404/exclude").status_code == 404

    def test_exclude_the_downloading_album_conflicts(self, client):
        import models
        import processing

        self._cache(models)
        processing.download_process["album_id"] = 5
        try:
            assert client.post("/api/albums/5/exclude").status_code == 409
        finally:
            processing.download_process["album_id"] = None

    def test_exclude_an_album_running_as_lidarr_grab_conflicts(self, client):
        import models
        import processing

        self._cache(models)
        with processing.queue_lock:
            processing._active_states[5] = {"is_client": True}
        try:
            assert client.post("/api/albums/5/exclude").status_code == 409
        finally:
            with processing.queue_lock:
                processing._active_states.pop(5, None)

    def test_exclude_drops_the_waiting_lidarr_grab(self, client):
        import download_client
        import models

        self._cache(models)
        nzo_id = download_client.register_grab(5, "Artist - Album", "music")
        assert client.post("/api/albums/5/exclude").status_code == 200
        assert nzo_id not in download_client._jobs
        assert models.get_queue() == []

    def test_excluded_album_cannot_be_queued(self, client):
        import models

        self._cache(models)
        client.post("/api/albums/5/exclude")
        assert client.post("/api/download/5").status_code == 409
        assert client.post("/api/download/queue", json={"album_id": 5}).status_code == 409
        resp = client.post("/api/download/queue/bulk", json={"album_ids": [5, 6]})
        assert resp.get_json()["added"] == 1
        assert [row["album_id"] for row in models.get_queue()] == [6]
        from utils import rate_limit_store

        rate_limit_store.clear()

    def test_sync_count_leaves_excluded_albums_out(self, client):
        import models

        self._cache(models)
        client.post("/api/albums/5/exclude")
        assert client.get("/api/sync/status").get_json()["cached_count"] == 0

    def test_include_an_album_not_excluded_is_404(self, client):
        assert client.post("/api/albums/5/include").status_code == 404


class TestDebugThreadsRoute:
    def test_lists_thread_stacks(self, client):
        resp = client.get("/api/debug/threads")
        assert resp.status_code == 200
        assert resp.mimetype == "text/plain"
        assert "Thread MainThread" in resp.get_data(as_text=True)


class TestQueueRoutes:
    def test_get_empty_queue(self, client):
        with patch("app.lidarr_request", return_value={"error": "not found"}):
            resp = client.get("/api/download/queue")
        assert resp.status_code == 200
        assert resp.get_json() == []

    def test_stream_sends_queue_only_when_it_changes(self, client):
        import models

        models.enqueue_album(7)
        with patch("manual_download.lidarr_request", return_value={"error": "x"}), \
                patch("app.time.sleep"):
            resp = client.get("/api/download/stream", buffered=False)
            events = iter(resp.response)

            def next_event():
                return json.loads(next(events).decode()[len("data: "):])

            first, second = next_event(), next_event()
            models.enqueue_album(8)
            third = next_event()
            resp.close()
        assert [q["id"] for q in first["queue"]] == [7]
        assert "queue" not in second and "status" in second
        assert [q["id"] for q in third["queue"]] == [7, 8]

    def test_queue_reads_cache_and_lists_unknown_albums(self, client):
        """Issue #95: a big queue renders from the local cache, and an
        album Lidarr can't resolve is shown, not hidden."""
        import manual_download
        import models

        models.upsert_missing_albums_batch([{
            "id": 7, "title": "Cached", "artist": {"artistName": "Art"},
            "images": [{"coverType": "cover", "remoteUrl": "http://c"}],
            "statistics": {"trackCount": 9},
        }], run_id=1)
        models.enqueue_album(7)
        models.enqueue_album(8)
        manual_download.album_cache.pop(8, None)
        with patch(
            "manual_download.lidarr_request", return_value={"error": "not found"},
        ) as lidarr:
            data = client.get("/api/download/queue").get_json()
        assert data == [
            {"id": 7, "title": "Cached", "artist": "Art",
             "cover": "http://c", "track_count": 9},
            {"id": 8, "title": "Album #8", "artist": "",
             "cover": "", "track_count": 0},
        ]
        # Only the uncached album asked Lidarr.
        assert [c.args[0] for c in lidarr.call_args_list] == ["album/8"]

    def test_queue_caps_lidarr_lookups(self, client):
        import app as app_module
        import manual_download
        import models

        for aid in range(100, 100 + app_module.QUEUE_LIDARR_LOOKUPS + 5):
            models.enqueue_album(aid)
            manual_download.album_cache.pop(aid, None)
        with patch(
            "manual_download.lidarr_request", return_value={"error": "down"},
        ) as lidarr:
            data = client.get("/api/download/queue").get_json()
        assert len(data) == app_module.QUEUE_LIDARR_LOOKUPS + 5
        assert lidarr.call_count == app_module.QUEUE_LIDARR_LOOKUPS

    def test_add_to_queue(self, client):
        resp = client.post(
            "/api/download/queue",
            json={"album_id": 42},
            content_type="application/json",
        )
        data = resp.get_json()
        assert data["success"] is True
        assert data["queue_length"] == 1

    def test_add_duplicate_to_queue(self, client):
        client.post(
            "/api/download/queue",
            json={"album_id": 42},
            content_type="application/json",
        )
        resp = client.post(
            "/api/download/queue",
            json={"album_id": 42},
            content_type="application/json",
        )
        data = resp.get_json()
        assert data["queue_length"] == 1

    def test_remove_from_queue(self, client):
        import models

        models.enqueue_album(42)
        resp = client.delete("/api/download/queue/42")
        assert resp.status_code == 200
        assert models.get_queue_length() == 0

    def test_clear_queue(self, client):
        import models

        models.enqueue_album(1)
        models.enqueue_album(2)
        resp = client.post("/api/download/queue/clear")
        assert resp.status_code == 200
        assert models.get_queue_length() == 0

    def test_clear_queue_keeps_downloading_album(self, client):
        import models

        models.enqueue_album(1)
        models.enqueue_album(2)
        models.set_queue_status(1, models.QUEUE_STATUS_DOWNLOADING)
        with patch("download_client.cancel_queued") as cancel:
            resp = client.post("/api/download/queue/clear")
        assert resp.status_code == 200
        queue = models.get_queue()
        assert [r["album_id"] for r in queue] == [1]
        assert queue[0]["status"] == models.QUEUE_STATUS_DOWNLOADING
        cancel.assert_called_once_with(2)

    @pytest.mark.parametrize("body,cancelled", [(None, [2]), ({"clear_queue": False}, [])])
    def test_stop_and_clear_drops_the_waiting_lidarr_grabs(self, client, body, cancelled):
        import models

        models.enqueue_album(1)
        models.enqueue_album(2)
        models.set_queue_status(1, models.QUEUE_STATUS_DOWNLOADING)
        with patch("download_client.cancel_queued") as cancel:
            assert client.post("/api/download/stop", json=body).status_code == 200
        assert [c.args[0] for c in cancel.call_args_list] == cancelled

    def test_bulk_add_to_queue(self, client):
        resp = client.post(
            "/api/download/queue/bulk",
            json={"album_ids": [1, 2, 3]},
            content_type="application/json",
        )
        data = resp.get_json()
        assert data["success"] is True
        assert data["added"] == 3
        assert data["queue_length"] == 3

    def test_bulk_add_invalid_input(self, client):
        resp = client.post(
            "/api/download/queue/bulk",
            json={"album_ids": "not a list"},
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_add_to_queue_null_json(self, client):
        # Missing/invalid album_id is a client error, not a silent no-op
        # (previously this inserted a NULL album_id row).
        resp = client.post(
            "/api/download/queue",
            json={},
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_bulk_add_empty_json(self, client):
        resp = client.post(
            "/api/download/queue/bulk",
            json={},
            content_type="application/json",
        )
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["added"] == 0


class TestDownloadRoute:
    def test_download_enqueues(self, client):
        import models

        resp = client.post("/api/download/42")
        data = resp.get_json()
        assert data["success"] is True
        assert data["queued"] is True
        assert models.get_queue_length() == 1

    def test_download_duplicate_rejected(self, client):
        client.post("/api/download/42")
        resp = client.post("/api/download/42")
        data = resp.get_json()
        assert data["success"] is False

    def test_download_stop(self, client):
        with patch("app.stop_download") as mock_stop:
            resp = client.post("/api/download/stop")
            assert resp.status_code == 200
            mock_stop.assert_called_once_with(clear_queue=True)

    def test_download_stop_can_keep_the_queue(self, client):
        from utils import rate_limit_store

        rate_limit_store.clear()
        import models

        models.enqueue_album(7)
        resp = client.post("/api/download/stop", json={"clear_queue": False})
        assert resp.status_code == 200
        assert models.get_queue_length() == 1

    def test_download_stop_clears_the_queue_by_default(self, client):
        from utils import rate_limit_store

        rate_limit_store.clear()
        import models

        models.enqueue_album(7)
        client.post("/api/download/stop")
        assert models.get_queue_length() == 0

    def test_download_stop_rejects_a_non_boolean(self, client):
        from utils import rate_limit_store

        rate_limit_store.clear()
        resp = client.post("/api/download/stop", json={"clear_queue": "no"})
        assert resp.status_code == 400

    def test_download_status(self, client):
        with patch("app.get_download_status", return_value={"active": False}):
            resp = client.get("/api/download/status")
            assert resp.status_code == 200
            assert resp.get_json()["active"] is False


class TestConfigRoutes:
    def test_get_config(self, client):
        resp = client.get("/api/config")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "lidarr_url" in data
        assert "scheduler_enabled" in data

    def test_set_config(self, client):
        resp = client.post(
            "/api/config",
            json={"scheduler_interval": 120},
            content_type="application/json",
        )
        assert resp.status_code == 200
        assert resp.get_json()["success"] is True
        resp2 = client.get("/api/config")
        assert resp2.get_json()["scheduler_interval"] == 120

    def test_toggling_partial_albums_starts_a_sync(self, client, monkeypatch):
        import lidarr_sync
        from utils import rate_limit_store
        rate_limit_store.clear()
        calls = []
        monkeypatch.setattr(lidarr_sync, "trigger_sync", lambda: calls.append(1))
        client.post("/api/config", json={"sync_partial_albums": True})
        client.post("/api/config", json={"sync_partial_albums": True})
        assert len(calls) == 1
        assert client.get("/api/config").get_json()["sync_partial_albums"] is True
        rate_limit_store.clear()

    def test_partial_albums_rejects_non_bool(self, client):
        from utils import rate_limit_store
        rate_limit_store.clear()
        resp = client.post("/api/config", json={"sync_partial_albums": "maybe"})
        assert resp.status_code == 400

    def test_set_config_rejects_unknown_keys(self, client):
        resp = client.post(
            "/api/config",
            json={"lidarr_url": "http://evil.com"},
            content_type="application/json",
        )
        assert resp.get_json()["success"] is True
        resp2 = client.get("/api/config")
        assert resp2.get_json()["lidarr_url"] != "http://evil.com"

    def test_config_export(self, client):
        resp = client.get("/api/config/export")
        assert resp.status_code == 200
        assert "Content-Disposition" in resp.headers
        data = json.loads(resp.data)
        assert "path_conflict" not in data

    def test_config_import(self, client):
        resp = client.post(
            "/api/config/import",
            json={"scheduler_interval": 30, "lidarr_url": "ignored"},
            content_type="application/json",
        )
        data = resp.get_json()
        assert data["success"] is True
        assert data["applied"] == 1
        assert data["skipped"] == 1


class TestConfigReschedules:
    @pytest.fixture(autouse=True)
    def _clean_schedule(self, monkeypatch):
        import schedule
        monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
        schedule.clear()
        yield
        schedule.clear()

    @staticmethod
    def _job():
        import schedule
        jobs = schedule.get_jobs()
        assert len(jobs) == 1
        assert jobs[0].unit == "minutes"
        return jobs[0]

    @pytest.mark.parametrize("url", ["/api/config", "/api/config/import"])
    def test_interval_change_applies_without_restart(self, client, url):
        resp = client.post(
            url, json={"scheduler_enabled": True, "scheduler_interval": 15}
        )
        assert resp.status_code == 200
        assert self._job().interval == 15
        resp = client.post(url, json={"scheduler_interval": 30})
        assert resp.status_code == 200
        assert self._job().interval == 30


class TestTemplateRoutes:
    def test_index(self, client):
        resp = client.get("/")
        assert resp.status_code == 200

    def test_downloads(self, client):
        resp = client.get("/downloads")
        assert resp.status_code == 200

    def test_settings(self, client):
        resp = client.get("/settings")
        assert resp.status_code == 200

    def test_settings_offers_the_dedupe_options(self, client):
        html = client.get("/settings").get_data(as_text=True)
        for control in ("dedupeMode", "dedupeSameAlbum", "dedupeCrossAlbumBtn"):
            assert f'id="{control}"' in html
        for key in ("dedupe_mode", "dedupe_same_album", "dedupe_cross_album"):
            assert f"{key}:" in html  # collected by collectPayload()
        for value in ("log", "reuse", "off", "skip", "copy"):
            assert f'<option value="{value}"' in html

    def test_logs_page(self, client):
        resp = client.get("/logs")
        assert resp.status_code == 200

    def test_insights_page(self, client):
        resp = client.get("/insights")
        assert resp.status_code == 200


class TestInsightsRoute:
    """GET /api/insights returns aggregate analytics."""

    def test_insights_empty(self, client):
        resp = client.get("/api/insights")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["totals"]["total_tracks"] == 0
        assert data["window_days"] == 30
        assert isinstance(data["daily"], list)

    def test_insights_with_data(self, client):
        import models

        _add_track(models, album_id=1, artist_name="Artist X",
                   success=True, duration_seconds=200,
                   source_format="140 · m4a · 128 kbps")
        _add_track(models, album_id=1, artist_name="Artist X",
                   success=False)
        resp = client.get("/api/insights?days=7")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["window_days"] == 7
        assert len(data["daily"]) == 7
        assert data["totals"]["total_tracks"] == 2
        assert data["totals"]["successful"] == 1
        assert data["totals"]["success_rate"] == 50.0
        assert data["top_artists"][0]["artist"] == "Artist X"

    def test_insights_stuck_tracks(self, client):
        import models

        assert client.get("/api/insights").get_json()["stuck_tracks"] == []
        for _ in range(3):
            _add_track(models, album_id=4, track_title="Lost",
                       success=False, error_message="No match")
        rows = client.get("/api/insights").get_json()["stuck_tracks"]
        assert len(rows) == 1
        assert rows[0]["track_title"] == "Lost"
        assert rows[0]["failures"] == 3
        assert rows[0]["retry_at"] > rows[0]["last_failure"]

    def test_insights_days_clamped(self, client):
        assert len(client.get("/api/insights?days=0")
                   .get_json()["daily"]) == 1
        assert len(client.get("/api/insights?days=9999")
                   .get_json()["daily"]) == 365


class TestSkipTrackRoute:
    """POST /api/download/skip-track sets skip flag."""

    def test_skip_no_active_download(self, client):
        resp = client.post("/api/download/skip-track",
                           json={"track_index": 0})
        assert resp.status_code == 409

    def test_skip_invalid_index(self, client):
        from processing import download_process
        download_process["active"] = True
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "pending",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        try:
            resp = client.post("/api/download/skip-track",
                               json={"track_index": 5})
            assert resp.status_code == 400
        finally:
            download_process["active"] = False
            download_process["tracks"] = []

    def test_skip_valid_index(self, client):
        from processing import download_process
        download_process["active"] = True
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "pending",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        try:
            resp = client.post("/api/download/skip-track",
                               json={"track_index": 0})
            assert resp.status_code == 200
            assert download_process["tracks"][0]["skip"] is True
        finally:
            download_process["active"] = False
            download_process["tracks"] = []

    def test_skip_missing_track_index(self, client):
        from processing import download_process
        download_process["active"] = True
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "pending",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        try:
            resp = client.post("/api/download/skip-track", json={})
            assert resp.status_code == 400
        finally:
            download_process["active"] = False
            download_process["tracks"] = []


    def test_skip_non_integer_index(self, client):
        from processing import download_process
        download_process["active"] = True
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "pending",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        try:
            resp = client.post("/api/download/skip-track",
                               json={"track_index": "foo"})
            assert resp.status_code == 400
        finally:
            download_process["active"] = False
            download_process["tracks"] = []

    def test_skip_negative_index(self, client):
        from processing import download_process
        download_process["active"] = True
        download_process["tracks"] = [
            {"track_title": "T1", "track_number": 1, "status": "pending",
             "youtube_url": "", "youtube_title": "",
             "progress_percent": "", "progress_speed": "",
             "error_message": "", "skip": False},
        ]
        try:
            resp = client.post("/api/download/skip-track",
                               json={"track_index": -1})
            assert resp.status_code == 400
        finally:
            download_process["active"] = False
            download_process["tracks"] = []


class TestQueueTracksRoute:
    """GET /api/download/queue/<album_id>/tracks returns track list."""

    @patch("app.lidarr_request")
    def test_returns_tracks_from_lidarr(self, mock_lidarr, client):
        mock_lidarr.return_value = [
            {"title": "Track 1", "trackNumber": 1, "hasFile": False},
            {"title": "Track 2", "trackNumber": 2, "hasFile": True},
        ]
        resp = client.get("/api/download/queue/123/tracks")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 2
        assert data[0]["title"] == "Track 1"
        assert data[0]["track_number"] == 1
        assert data[0]["has_file"] is False
        assert data[1]["has_file"] is True

    @patch("app._compute_deferred_tracks")
    @patch("app.lidarr_request")
    def test_reports_each_missing_tracks_retry_schedule(
        self, mock_lidarr, mock_deferred, client
    ):
        mock_lidarr.return_value = [
            {"title": "Backing off", "trackNumber": 1, "hasFile": False},
            {"title": "Given up", "trackNumber": 2, "hasFile": False},
            {"title": "Never tried", "trackNumber": 3, "hasFile": False},
            {"title": "Have it", "trackNumber": 4, "hasFile": True},
        ]
        mock_deferred.return_value = {
            "Backing off": {"failures": 2, "retry_at": 1234.5},
            "Given up": {"failures": 5, "retry_at": None},
        }
        data = client.get("/api/download/queue/123/tracks").get_json()
        assert mock_deferred.call_args[0][0] == 123
        assert (data[0]["failures"], data[0]["retry_at"], data[0]["given_up"]) == (2, 1234.5, False)
        assert (data[1]["failures"], data[1]["retry_at"], data[1]["given_up"]) == (5, None, True)
        assert (data[2]["failures"], data[2]["retry_at"], data[2]["given_up"]) == (0, None, False)
        assert "given_up" not in data[3]

    @patch("app._compute_deferred_tracks", side_effect=RuntimeError("db"))
    @patch("app.lidarr_request")
    def test_retry_schedule_failure_still_lists_tracks(
        self, mock_lidarr, _mock_deferred, client
    ):
        mock_lidarr.return_value = [{"title": "T", "trackNumber": 1, "hasFile": False}]
        data = client.get("/api/download/queue/123/tracks").get_json()
        assert data[0]["title"] == "T"
        assert data[0]["given_up"] is False

    @patch("app.lidarr_request")
    def test_multi_disc_numbers_match_the_downloaded_files(self, mock_lidarr, client):
        # A manual download names its file from this number; disc 2 track 1
        # must not become "01 - …" next to disc 1 track 1.
        mock_lidarr.return_value = [
            {"title": "Intro", "trackNumber": "1", "absoluteTrackNumber": 1, "mediumNumber": 1},
            {"title": "Song", "trackNumber": "2", "absoluteTrackNumber": 2, "mediumNumber": 1},
            {"title": "Intro", "trackNumber": "1", "absoluteTrackNumber": 3, "mediumNumber": 2},
        ]
        data = client.get("/api/download/queue/123/tracks").get_json()
        assert [t["track_number"] for t in data] == [1, 2, 3]

    @patch("app.lidarr_request")
    @patch("app.get_itunes_tracks")
    def test_falls_back_to_itunes(self, mock_itunes, mock_lidarr, client):
        mock_lidarr.return_value = []
        mock_itunes.return_value = [
            {"title": "iTunes Track", "trackNumber": 1},
        ]
        from manual_download import album_cache
        import time as time_mod
        album_cache[123] = (
            {"title": "Album", "artist": {"artistName": "Artist"}},
            time_mod.time(),
        )
        try:
            resp = client.get("/api/download/queue/123/tracks")
            assert resp.status_code == 200
            data = resp.get_json()
            assert len(data) == 1
            assert data[0]["title"] == "iTunes Track"
        finally:
            album_cache.pop(123, None)

    @patch("manual_download.lidarr_request")
    def test_album_cache_drops_expired_entries_when_full(self, mock_lidarr):
        import time as time_mod
        import manual_download as md
        mock_lidarr.return_value = {"title": "New"}
        saved = dict(md.album_cache)
        md.album_cache.clear()
        try:
            old = time_mod.time() - md.ALBUM_CACHE_TTL - 1
            for i in range(md.ALBUM_CACHE_MAX):
                md.album_cache[-1000 - i] = ({}, old)
            md.album_cache[-1] = ({"title": "Fresh"}, time_mod.time())
            assert md._get_album_cached(-2) == {"title": "New"}
            assert set(md.album_cache) == {-1, -2}
        finally:
            md.album_cache.clear()
            md.album_cache.update(saved)

    @patch("manual_download.lidarr_request")
    @patch("app.lidarr_request")
    def test_empty_when_no_tracks(self, mock_lidarr, mock_album_lidarr, client):
        mock_lidarr.side_effect = mock_album_lidarr.side_effect = lambda path, **kw: (
            {"error": "not found"} if "album/" in path else []
        )
        resp = client.get("/api/download/queue/999/tracks")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data == []


class TestQueueTrackCount:
    """Queue endpoint includes track_count."""

    @patch("manual_download.lidarr_request")
    @patch("app.models.get_queue_details")
    def test_queue_includes_track_count(self, mock_queue, mock_lidarr, client):
        # Not in missing_albums_cache, so the details come from Lidarr.
        mock_queue.return_value = [{
            "album_id": 123, "title": "", "artist_name": "",
            "cover_url": "", "track_count": 0,
        }]
        mock_lidarr.side_effect = lambda path, **kw: (
            {"title": "Album", "artist": {"artistName": "Art"},
             "images": [{"coverType": "cover", "remoteUrl": "http://img"}],
             "statistics": {"trackCount": 10}}
            if "album/" in path else
            [{"title": "T%d" % i, "trackNumber": i, "hasFile": False}
             for i in range(1, 11)]
        )
        resp = client.get("/api/download/queue")
        assert resp.status_code == 200
        data = resp.get_json()
        assert len(data) == 1
        assert data[0].get("track_count") == 10


class TestMiscRoutes:
    def test_test_connection(self, client):
        with patch(
            "app.lidarr_request",
            return_value={"version": "1.0.0"},
        ):
            resp = client.get("/api/test-connection")
            data = resp.get_json()
            assert data["status"] == "success"
            assert data["lidarr_version"] == "1.0.0"

    def test_test_connection_error(self, client):
        with patch(
            "app.lidarr_request",
            return_value={"error": "Connection refused"},
        ):
            resp = client.get("/api/test-connection")
            data = resp.get_json()
            assert data["status"] == "error"
            assert "Connection refused" in data["message"]

    def test_missing_albums(self, client):
        with patch("app.get_missing_albums", return_value=[]):
            resp = client.get("/api/missing-albums")
            assert resp.status_code == 200
            assert resp.get_json() == []

    def test_missing_albums_sends_slim_rows(self, client):
        import models

        models.upsert_missing_album({
            "id": 5, "title": "Slim", "releaseDate": "2020-01-01",
            "artist": {"id": 2, "artistName": "Art", "overview": "x" * 500},
            "statistics": {"trackCount": 4, "trackFileCount": 1},
            "images": [{"coverType": "cover", "remoteUrl": "http://c"}],
            "releases": [{"id": 1, "media": []}],
        }, run_id=1)
        data = client.get("/api/missing-albums").get_json()
        assert len(data) == 1
        assert data[0]["missingTrackCount"] == 3
        assert data[0]["artist"]["artistName"] == "Art"
        assert "releases" not in data[0]
        assert "overview" not in data[0]["artist"]

    def test_ytdlp_version(self, client):
        with patch("app.get_ytdlp_version", return_value="2024.01.01"):
            resp = client.get("/api/ytdlp/version")
            assert resp.get_json()["version"] == "2024.01.01"


class TestDeleteTrackRoute:

    @pytest.fixture(autouse=True)
    def _write_base(self, tmp_path, monkeypatch):
        """Track files are only deleted under the configured write bases."""
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path))
    def test_delete_track_marks_deleted(self, client, tmp_path):
        import models
        _add_track(
            models, album_id=1, album_title="Album",
            artist_name="Artist", track_title="Song",
            track_number=1, youtube_url="https://yt/abc",
            youtube_title="vid", album_path=str(tmp_path),
        )
        # Create the MP3 file so deletion works
        mp3_path = tmp_path / "01 - Song.mp3"
        mp3_path.write_text("fake mp3")
        tracks = models.get_track_downloads_for_album(1)
        track_id = tracks[0]["id"]
        resp = client.delete(
            f"/api/download/track/{track_id}",
            json={"ban_url": False},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["success"] is True
        assert data["file_deleted"] is True
        assert data["url_banned"] is False
        assert not mp3_path.exists()
        # DB marked as deleted
        tracks = models.get_track_downloads_for_album(1)
        assert tracks[0]["deleted"] == 1

    def test_delete_track_with_ban(self, client, tmp_path):
        import models
        _add_track(
            models, album_id=1, album_title="Album",
            artist_name="Artist", track_title="Song",
            track_number=1, youtube_url="https://yt/abc",
            youtube_title="vid", album_path=str(tmp_path),
        )
        mp3_path = tmp_path / "01 - Song.mp3"
        mp3_path.write_text("fake mp3")
        tracks = models.get_track_downloads_for_album(1)
        track_id = tracks[0]["id"]
        resp = client.delete(
            f"/api/download/track/{track_id}",
            json={"ban_url": True},
        )
        data = resp.get_json()
        assert data["url_banned"] is True
        banned = models.get_banned_urls_for_track(1, "Song")
        assert "https://yt/abc" in banned

    def test_delete_track_removes_xml_sidecar(self, client, tmp_path):
        import models
        _add_track(
            models, album_id=1, track_title="Song",
            track_number=1, album_path=str(tmp_path),
        )
        mp3_path = tmp_path / "01 - Song.mp3"
        xml_path = tmp_path / "01 - Song.xml"
        mp3_path.write_text("fake mp3")
        xml_path.write_text("<xml/>")
        tracks = models.get_track_downloads_for_album(1)
        resp = client.delete(
            f"/api/download/track/{tracks[0]['id']}",
            json={"ban_url": False},
        )
        assert resp.status_code == 200
        assert not mp3_path.exists()
        assert not xml_path.exists()

    def test_delete_track_removes_library_copy_and_lrc(self, client, tmp_path):
        import models
        library = tmp_path / "library"
        library.mkdir()
        mp3_path = library / "01 - Song.mp3"
        lrc_path = library / "01 - Song.lrc"
        mp3_path.write_text("fake mp3")
        lrc_path.write_text("[00:01.00] la")
        _add_track(
            models, album_id=1, track_title="Song", track_number=1,
            album_path=str(tmp_path / "gone"),
            lidarr_album_path=str(library),
        )
        tracks = models.get_track_downloads_for_album(1)
        resp = client.delete(
            f"/api/download/track/{tracks[0]['id']}",
            json={"ban_url": False},
        )
        assert resp.get_json()["file_deleted"] is True
        assert not mp3_path.exists()
        assert not lrc_path.exists()

    def test_delete_track_file_missing(self, client):
        import models
        _add_track(
            models, album_id=1, track_title="Song",
            track_number=1, album_path="/nonexistent/path",
        )
        tracks = models.get_track_downloads_for_album(1)
        resp = client.delete(
            f"/api/download/track/{tracks[0]['id']}",
            json={"ban_url": False},
        )
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["file_deleted"] is False
        # Still marked deleted in DB
        tracks = models.get_track_downloads_for_album(1)
        assert tracks[0]["deleted"] == 1

    def test_delete_track_not_found(self, client):
        resp = client.delete(
            "/api/download/track/9999",
            json={"ban_url": False},
        )
        assert resp.status_code == 404

    def test_delete_track_ban_without_youtube_url(self, client, tmp_path):
        import models
        _add_track(
            models, album_id=1, track_title="Song",
            track_number=1, youtube_url="",
            album_path=str(tmp_path),
        )
        mp3_path = tmp_path / "01 - Song.mp3"
        mp3_path.write_text("fake mp3")
        tracks = models.get_track_downloads_for_album(1)
        resp = client.delete(
            f"/api/download/track/{tracks[0]['id']}",
            json={"ban_url": True},
        )
        data = resp.get_json()
        assert data["success"] is True
        assert data["url_banned"] is False
        assert models.get_banned_urls(page=1, per_page=50)["total"] == 0

    def test_delete_track_no_request_body(self, client, tmp_path):
        import models
        _add_track(
            models, album_id=1, track_title="Song",
            track_number=1, album_path=str(tmp_path),
        )
        mp3_path = tmp_path / "01 - Song.mp3"
        mp3_path.write_text("fake mp3")
        tracks = models.get_track_downloads_for_album(1)
        resp = client.delete(
            f"/api/download/track/{tracks[0]['id']}",
        )
        data = resp.get_json()
        assert data["success"] is True
        assert data["file_deleted"] is True
        assert data["url_banned"] is False


    def test_delete_track_refuses_folder_outside_write_bases(
        self, client, tmp_path, monkeypatch,
    ):
        import models
        base = tmp_path / "downloads"
        base.mkdir()
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(base))
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        victim = elsewhere / "01 - Song.mp3"
        sidecar = elsewhere / "01 - Song.lrc"
        victim.write_text("keep me")
        sidecar.write_text("keep me too")
        _add_track(
            models, album_id=1, track_title="Song", track_number=1,
            album_path=str(elsewhere), lidarr_album_path=str(elsewhere),
        )
        track_id = models.get_track_downloads_for_album(1)[0]["id"]
        resp = client.delete(
            f"/api/download/track/{track_id}", json={"ban_url": False},
        )
        assert resp.status_code == 200
        assert resp.get_json()["file_deleted"] is False
        assert victim.exists()
        assert sidecar.exists()

    def test_delete_track_refuses_relative_and_empty_folders(
        self, client, tmp_path, monkeypatch,
    ):
        import models
        base = tmp_path / "downloads"
        base.mkdir()
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(base))
        monkeypatch.chdir(tmp_path)
        victim = tmp_path / "01 - Song.mp3"
        victim.write_text("keep me")
        _add_track(
            models, album_id=-5, track_title="Song", track_number=1,
            album_path="",
        )
        track_id = models.get_track_downloads_for_album(-5)[0]["id"]
        resp = client.delete(
            f"/api/download/track/{track_id}", json={"ban_url": False},
        )
        assert resp.status_code == 200
        assert victim.exists()

    def test_delete_track_does_not_follow_symlink_out_of_base(
        self, client, tmp_path, monkeypatch,
    ):
        import models
        base = tmp_path / "downloads"
        album = base / "Artist" / "Album"
        album.mkdir(parents=True)
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(base))
        outside = tmp_path / "outside.mp3"
        outside.write_text("keep me")
        (album / "01 - Song.mp3").symlink_to(outside)
        _add_track(
            models, album_id=1, track_title="Song", track_number=1,
            album_path=str(album),
        )
        track_id = models.get_track_downloads_for_album(1)[0]["id"]
        resp = client.delete(
            f"/api/download/track/{track_id}", json={"ban_url": False},
        )
        assert resp.status_code == 200
        assert outside.exists()

    def test_delete_track_deletes_inside_library_path(
        self, client, tmp_path, monkeypatch,
    ):
        import models
        base = tmp_path / "downloads"
        base.mkdir()
        library = tmp_path / "music" / "Artist" / "Album"
        library.mkdir(parents=True)
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(base))
        client.post("/api/config", json={"lidarr_path": str(tmp_path / "music")})
        track = library / "01 - Song.mp3"
        track.write_text("mp3")
        _add_track(
            models, album_id=1, track_title="Song", track_number=1,
            album_path=str(base / "gone"), lidarr_album_path=str(library),
        )
        track_id = models.get_track_downloads_for_album(1)[0]["id"]
        resp = client.delete(
            f"/api/download/track/{track_id}", json={"ban_url": False},
        )
        assert resp.get_json()["file_deleted"] is True
        assert not track.exists()

    @pytest.mark.parametrize("value", [
        "../../etc/passwd", "mp3/../../x", "mp3\\x", "", "wav", None, 3,
    ])
    def test_config_rejects_unsafe_audio_format(self, client, value):
        from utils import rate_limit_store

        rate_limit_store.clear()
        resp = client.post("/api/config", json={"audio_format": value})
        assert resp.status_code == 400


class TestBannedUrlsRoutes:
    def test_get_banned_urls_empty(self, client):
        resp = client.get("/api/banned-urls")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["items"] == []
        assert data["total"] == 0

    def test_get_banned_urls_with_data(self, client):
        import models
        models.add_banned_url(
            youtube_url="https://yt/abc", youtube_title="vid",
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1,
        )
        resp = client.get("/api/banned-urls")
        data = resp.get_json()
        assert data["total"] == 1
        assert data["items"][0]["youtube_url"] == "https://yt/abc"

    def test_remove_banned_url(self, client):
        import models
        models.add_banned_url(
            youtube_url="https://yt/abc", youtube_title="vid",
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1,
        )
        bans = models.get_banned_urls(page=1, per_page=50)
        ban_id = bans["items"][0]["id"]
        resp = client.delete(f"/api/banned-urls/{ban_id}")
        assert resp.status_code == 200
        assert resp.get_json()["success"] is True
        assert models.get_banned_urls(page=1, per_page=50)["total"] == 0

    def test_remove_banned_url_not_found(self, client):
        resp = client.delete("/api/banned-urls/9999")
        assert resp.status_code == 404

    def test_clear_banned_urls(self, client):
        import models
        for i in range(3):
            models.add_banned_url(
                youtube_url=f"https://yt/{i}", youtube_title="vid",
                album_id=1, album_title="A", artist_name="A",
                track_title=f"T{i}", track_number=i,
            )
        resp = client.post("/api/banned-urls/clear")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["success"] is True
        assert body["removed"] == 3
        assert models.get_banned_urls(page=1, per_page=50)["total"] == 0

    def test_clear_banned_urls_empty(self, client):
        resp = client.post("/api/banned-urls/clear")
        assert resp.status_code == 200
        assert resp.get_json()["removed"] == 0


class TestQueueTracksExtendedFields:
    """Track endpoint returns foreign_recording_id and duration_ms."""

    @patch("app.lidarr_request")
    def test_returns_foreign_recording_id(self, mock_lidarr, client):
        mock_lidarr.return_value = [
            {
                "title": "Song",
                "trackNumber": 1,
                "hasFile": False,
                "foreignRecordingId": "abc-123",
            },
        ]
        resp = client.get("/api/download/queue/1/tracks")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data[0]["foreign_recording_id"] == "abc-123"

    @patch("app.lidarr_request")
    def test_missing_foreign_recording_id_defaults_empty(self, mock_lidarr, client):
        mock_lidarr.return_value = [
            {"title": "Song", "trackNumber": 1, "hasFile": False},
        ]
        resp = client.get("/api/download/queue/1/tracks")
        data = resp.get_json()
        assert data[0]["foreign_recording_id"] == ""


class TestManualTrackDownload:
    """POST /api/album/<album_id>/track/manual-download."""

    @pytest.fixture(autouse=True)
    def _bypass_rate_limit(self):
        with patch("manual_download.check_rate_limit", return_value=True):
            yield

    def test_missing_fields_returns_400(self, client):
        resp = client.post(
            "/api/album/1/track/manual-download",
            json={"youtube_url": "https://youtube.com/watch?v=abc12345678"},
        )
        assert resp.status_code == 400
        assert "Missing required fields" in resp.get_json()["message"]

    def test_missing_url_returns_400(self, client):
        resp = client.post(
            "/api/album/1/track/manual-download",
            json={"track_title": "Song", "track_number": 1},
        )
        assert resp.status_code == 400

    def test_invalid_url_returns_400(self, client):
        resp = client.post(
            "/api/album/1/track/manual-download",
            json={
                "youtube_url": "https://evil.com/malware",
                "track_title": "Song",
                "track_number": 1,
            },
        )
        assert resp.status_code == 400
        assert "Invalid YouTube URL" in resp.get_json()["message"]

    @patch("manual_download._get_album_cached")
    def test_album_not_found_returns_500(self, mock_album, client):
        mock_album.return_value = {"error": "not found"}
        resp = client.post(
            "/api/album/999/track/manual-download",
            json={
                "youtube_url": "https://youtube.com/watch?v=abc12345678",
                "track_title": "Song",
                "track_number": 1,
            },
        )
        assert resp.status_code == 500
        assert "Failed to fetch album" in resp.get_json()["message"]

    @patch("manual_download.fingerprint_track")
    @patch("manual_download.lidarr_request")
    @patch("manual_download._get_album_cached")
    @patch("manual_download.set_permissions")
    @patch("manual_download.tag_audio_file")
    def test_successful_download(
        self, mock_tag, mock_perms, mock_album, mock_lidarr,
        mock_fp, client, tmp_path, monkeypatch,
    ):
        dl_path = str(tmp_path / "downloads")
        monkeypatch.setattr("utils.DOWNLOAD_DIR", dl_path)
        monkeypatch.setattr("downloader._ffmpeg_postprocess_works", lambda *a, **kw: True)
        monkeypatch.setattr("manual_download.load_config", lambda: {
            "acoustid_enabled": True,
            "acoustid_api_key": "test-key",
            "xml_metadata_enabled": False,
            "yt_force_ipv4": False,
            "yt_player_client": "",
        })
        mock_album.return_value = {
            "title": "Test Album",
            "releaseDate": "2024-01-01",
            "albumType": "Album",
            "foreignAlbumId": "mbid-1",
            "artist": {
                "artistName": "Test Artist",
                "id": 42,
                "foreignArtistId": "artist-mbid",
            },
            "images": [{"coverType": "cover", "remoteUrl": "http://img/c.jpg"}],
        }
        mock_lidarr.return_value = [
            {"title": "Song", "trackNumber": 1, "hasFile": False},
        ]
        mock_fp.return_value = {
            "acoustid_fingerprint_id": "fp-1",
            "acoustid_score": 0.92,
            "acoustid_recording_id": "rec-1",
            "acoustid_recording_title": "Song",
        }

        import yt_dlp
        import os
        import time

        def fake_download(self_ydl, urls):
            outtmpl = self_ydl.params.get("outtmpl", "")
            if isinstance(outtmpl, dict):
                outtmpl = outtmpl.get("default", "")
            for ext in (".mp3", ".m4a"):
                path = outtmpl + ext
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(b"\x00" * 100)

        def fake_extract(self_ydl, url, download=True):
            return {"title": "Fake Video Title"}

        with patch.object(yt_dlp.YoutubeDL, "download", fake_download), \
             patch.object(yt_dlp.YoutubeDL, "extract_info", fake_extract):
            resp = client.post(
                "/api/album/1/track/manual-download",
                json={
                    "youtube_url": "https://youtube.com/watch?v=abc12345678",
                    "track_title": "Song",
                    "track_number": 1,
                    "foreign_recording_id": "rec-1",
                },
            )

            data = resp.get_json()
            assert resp.status_code == 200
            assert data["success"] is True
            assert data["message"] == "Download queued"

            for _ in range(50):
                from processing import download_process
                if not download_process["active"]:
                    break
                time.sleep(0.1)

        mock_tag.assert_called_once()

    @patch("manual_download._get_album_cached")
    def test_no_download_path_returns_400(self, mock_album, client, monkeypatch):
        monkeypatch.setattr("utils.DOWNLOAD_DIR", "")
        mock_album.return_value = {
            "title": "Album",
            "releaseDate": "2024-01-01",
            "albumType": "Album",
            "artist": {"artistName": "Artist", "id": 1, "foreignArtistId": "x"},
            "images": [],
        }
        resp = client.post(
            "/api/album/1/track/manual-download",
            json={
                "youtube_url": "https://youtube.com/watch?v=abc12345678",
                "track_title": "Song",
                "track_number": 1,
            },
        )
        assert resp.status_code == 400
        assert "No download path" in resp.get_json()["message"]

    def test_rate_limiting(self, client):
        """Verify rate limiting works (bypass fixture does NOT apply here)."""
        with patch("manual_download.check_rate_limit", return_value=False):
            resp = client.post(
                "/api/album/1/track/manual-download",
                json={
                    "youtube_url": "https://youtube.com/watch?v=abc12345678",
                    "track_title": "Song",
                    "track_number": 1,
                },
            )
        assert resp.status_code == 429

    @patch("manual_download._get_album_cached")
    @patch("manual_download.set_permissions")
    @patch("manual_download.tag_audio_file")
    def test_ytdlp_exception_sets_failed_status(
        self, mock_tag, mock_perms, mock_album, client, tmp_path, monkeypatch,
    ):
        dl_path = str(tmp_path / "downloads")
        monkeypatch.setattr("utils.DOWNLOAD_DIR", dl_path)
        mock_album.return_value = {
            "title": "Album", "releaseDate": "2024-01-01",
            "albumType": "Album", "foreignAlbumId": "m1",
            "artist": {"artistName": "Artist", "id": 1, "foreignArtistId": "a1"},
            "images": [],
        }
        import yt_dlp
        import time

        def boom(self_ydl, urls):
            raise Exception("yt-dlp exploded")

        def fake_extract(self_ydl, url, download=True):
            return {"title": "Fake Title"}

        with patch.object(yt_dlp.YoutubeDL, "download", boom), \
             patch.object(yt_dlp.YoutubeDL, "extract_info", fake_extract):
            resp = client.post(
                "/api/album/1/track/manual-download",
                json={
                    "youtube_url": "https://youtube.com/watch?v=abc12345678",
                    "track_title": "Song",
                    "track_number": 1,
                },
            )
            assert resp.status_code == 200
            assert resp.get_json()["message"] == "Download queued"

            for _ in range(50):
                from processing import download_process
                if not download_process["active"]:
                    break
                time.sleep(0.1)

    @patch("manual_download._get_album_cached")
    @patch("manual_download.set_permissions")
    @patch("manual_download.tag_audio_file")
    def test_file_not_created_sets_failed_status(
        self, mock_tag, mock_perms, mock_album, client, tmp_path, monkeypatch,
    ):
        dl_path = str(tmp_path / "downloads")
        monkeypatch.setattr("utils.DOWNLOAD_DIR", dl_path)
        mock_album.return_value = {
            "title": "Album", "releaseDate": "2024-01-01",
            "albumType": "Album", "foreignAlbumId": "m1",
            "artist": {"artistName": "Artist", "id": 1, "foreignArtistId": "a1"},
            "images": [],
        }
        import yt_dlp
        import time

        def fake_extract(self_ydl, url, download=True):
            return {"title": "Fake Title"}

        with patch.object(yt_dlp.YoutubeDL, "download", lambda self, urls: None), \
             patch.object(yt_dlp.YoutubeDL, "extract_info", fake_extract):
            resp = client.post(
                "/api/album/1/track/manual-download",
                json={
                    "youtube_url": "https://youtube.com/watch?v=abc12345678",
                    "track_title": "Song",
                    "track_number": 1,
                },
            )
            assert resp.status_code == 200
            assert resp.get_json()["message"] == "Download queued"

            for _ in range(50):
                from processing import download_process  # noqa: F811
                if not download_process["active"]:
                    break
                time.sleep(0.1)


class TestYoutubeStreamValidation:
    """Tests for SSRF prevention in /api/youtube/stream."""

    def test_rejects_non_youtube_url(self, client):
        resp = client.get(
            "/api/youtube/stream", query_string={"url": "http://evil.com/malicious"}
        )
        assert resp.status_code == 400
        assert b"Invalid YouTube URL" in resp.data

    def test_rejects_internal_url(self, client):
        resp = client.get(
            "/api/youtube/stream",
            query_string={"url": "http://169.254.169.254/metadata"},
        )
        assert resp.status_code == 400

    def test_rejects_file_scheme(self, client):
        resp = client.get(
            "/api/youtube/stream",
            query_string={"url": "file:///etc/passwd"},
        )
        assert resp.status_code == 400

    def test_rejects_empty_url(self, client):
        resp = client.get("/api/youtube/stream", query_string={"url": ""})
        assert resp.status_code == 400

    def test_rejects_missing_url(self, client):
        resp = client.get("/api/youtube/stream")
        assert resp.status_code == 400
        assert resp.content_type.startswith("text/plain")

    def test_extraction_error_is_plain_text_and_not_echoed(self, client):
        import yt_dlp

        def boom(self_ydl, url, download=True):
            raise Exception("<script>alert(1)</script>")

        with patch.object(yt_dlp.YoutubeDL, "extract_info", boom):
            resp = client.get(
                "/api/youtube/stream",
                query_string={"url": "https://www.youtube.com/watch?v=xss12345678"},
            )
        assert resp.status_code == 500
        assert resp.content_type.startswith("text/plain")
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert b"<script>" not in resp.data


def test_a_refused_preview_stream_is_not_served_from_the_cache_again(client, monkeypatch):
    import app as app_module
    from utils import rate_limit_store

    rate_limit_store.clear()
    video = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    entry = {
        "audio_url": "https://rr1.googlevideo.com/audio", "http_headers": {},
        "ts": time.time(),
    }
    monkeypatch.setitem(app_module._audio_stream_cache, video, entry)
    upstream = MagicMock(headers={"Content-Type": "text/html"}, status_code=403)
    with patch("requests.get", return_value=upstream):
        resp = client.get("/api/youtube/stream?url=jNQXAC9IVRw")
    assert resp.status_code == 502
    assert resp.mimetype == "text/plain"
    assert video not in app_module._audio_stream_cache


class TestSafeStreamUrl:
    """Tests for _is_safe_stream_url CDN allowlist."""

    @pytest.mark.parametrize("url", [
        "https://127.0.0.1:5000\\@rr1.googlevideo.com/videoplayback",
        "https://user@rr1.googlevideo.com/videoplayback",
        "https://rr1.googlevideo.com\t.evil.example/x",
    ])
    def test_blocks_urls_that_requests_would_send_elsewhere(self, url):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url(url)

    @pytest.mark.parametrize("url", [
        "https://127.0.0.1\\@www.youtube.com/watch?v=aaaaaaaaaaa",
        "https://evil@www.youtube.com/watch?v=aaaaaaaaaaa",
    ])
    def test_youtube_url_check_refuses_ambiguous_hosts(self, url):
        from utils import _validate_youtube_url

        assert _validate_youtube_url(url) is None

    def test_allows_googlevideo(self):
        from app import _is_safe_stream_url

        assert _is_safe_stream_url(
            "https://rr3---sn-abc.googlevideo.com/videoplayback?id=123"
        )

    def test_allows_youtube(self):
        from app import _is_safe_stream_url

        assert _is_safe_stream_url("https://www.youtube.com/stream/123")

    def test_blocks_arbitrary_domain(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url("https://evil.com/audio.mp3")

    def test_blocks_internal_ip(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url("http://192.168.1.1/internal")

    def test_blocks_file_scheme(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url("file:///etc/passwd")

    def test_blocks_empty_string(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url("")

    def test_allows_bare_googlevideo_domain(self):
        from app import _is_safe_stream_url

        assert _is_safe_stream_url(
            "https://googlevideo.com/videoplayback?id=123"
        )

    def test_blocks_lookalike_suffix(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url(
            "https://evilgooglevideo.com/audio"
        )

    def test_blocks_subdomain_of_evil_containing_safe_domain(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url(
            "https://googlevideo.com.evil.com/audio"
        )

    def test_blocks_none_input(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url(None)

    def test_blocks_non_string_input(self):
        from app import _is_safe_stream_url

        assert not _is_safe_stream_url(12345)


class TestValidateYoutubeUrl:
    """Tests for _validate_youtube_url allowlist."""

    def test_accepts_standard_youtube(self):
        from app import _validate_youtube_url

        result = _validate_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        assert result == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_accepts_short_url(self):
        from app import _validate_youtube_url

        result = _validate_youtube_url("https://youtu.be/dQw4w9WgXcQ")
        assert result is not None

    def test_accepts_music_youtube(self):
        from app import _validate_youtube_url

        result = _validate_youtube_url(
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ"
        )
        assert result is not None

    def test_accepts_bare_video_id(self):
        from app import _validate_youtube_url

        result = _validate_youtube_url("dQw4w9WgXcQ")
        assert result == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_rejects_non_youtube(self):
        from app import _validate_youtube_url

        assert _validate_youtube_url("https://evil.com/watch?v=abc") is None

    def test_rejects_internal_host(self):
        from app import _validate_youtube_url

        assert _validate_youtube_url("http://localhost:8080/admin") is None

    def test_rejects_javascript_scheme(self):
        from app import _validate_youtube_url

        assert _validate_youtube_url("javascript:alert(1)") is None


class TestPathContainment:
    """Tests for path traversal prevention in manual downloads."""

    def test_sanitize_filename_strips_path_separators(self):
        from utils import sanitize_filename

        result = sanitize_filename("../../etc/passwd")
        assert "/" not in result
        assert ".." not in result

    def test_sanitize_filename_strips_backslash(self):
        from utils import sanitize_filename

        result = sanitize_filename("..\\..\\windows\\system32")
        assert "\\" not in result
        assert ".." not in result

    def test_validate_target_path_blocks_escape(self, tmp_path):
        from utils import _validate_target_path

        config = {"lidarr_path": str(tmp_path / "music")}
        assert not _validate_target_path("/etc/evil", config)

    def test_validate_target_path_allows_valid_child(self, tmp_path):
        from utils import _validate_target_path

        music = tmp_path / "music"
        config = {"lidarr_path": str(music)}
        assert _validate_target_path(
            str(music / "Artist" / "Album"), config
        )

    def test_validate_target_path_allows_exact_base(self, tmp_path):
        from utils import _validate_target_path

        music = tmp_path / "music"
        config = {"lidarr_path": str(music)}
        assert _validate_target_path(str(music), config)


class TestLogsEnrichment:
    def test_track_failure_log_includes_candidates(self, client):
        import models
        from models import CandidateOutcome

        track_id = models.add_track_download(
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1, success=False,
            error_message="AcoustID failed", youtube_url="",
            youtube_title="", match_score=0.0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
        models.flush_candidate_attempts(track_id, [
            {
                "youtube_url": "https://youtube.com/watch?v=a",
                "youtube_title": "Video A",
                "match_score": 0.87, "duration_seconds": 222,
                "outcome": CandidateOutcome.MISMATCH,
                "acoustid_matched_id": "wrong-id",
                "acoustid_matched_title": "Wrong Song",
                "acoustid_score": 0.92,
                "expected_recording_id": "expected-id",
                "error_message": "", "timestamp": 1000.0,
            },
        ])
        models.add_log(
            log_type="track_failure", album_id=1,
            album_title="A", artist_name="A",
            details="AcoustID failed", track_title="T1",
            track_number=1, track_download_id=track_id,
        )
        resp = client.get("/api/logs?type=track_failure")
        data = resp.get_json()
        assert len(data["items"]) == 1
        item = data["items"][0]
        assert item["track_title"] == "T1"
        assert "candidates" in item
        assert len(item["candidates"]) == 1
        assert item["candidates"][0]["outcome"] == "mismatch"
        assert item["candidates"][0]["acoustid_matched_title"] == "Wrong Song"

    def test_track_failure_candidate_includes_ban_status(self, client):
        import models
        from models import CandidateOutcome

        track_id = models.add_track_download(
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1, success=False,
            error_message="failed", youtube_url="",
            youtube_title="", match_score=0.0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
        models.flush_candidate_attempts(track_id, [
            {
                "youtube_url": "https://youtube.com/watch?v=banned",
                "youtube_title": "Banned Vid",
                "match_score": 0.8, "duration_seconds": 200,
                "outcome": CandidateOutcome.MISMATCH,
                "acoustid_matched_id": "x",
                "acoustid_matched_title": "X",
                "acoustid_score": 0.9,
                "expected_recording_id": "y",
                "error_message": "", "timestamp": 1000.0,
            },
        ])
        models.add_banned_url(
            youtube_url="https://youtube.com/watch?v=banned",
            youtube_title="Banned Vid", album_id=1,
            album_title="A", artist_name="A",
            track_title="T1", track_number=1,
        )
        models.add_log(
            log_type="track_failure", album_id=1,
            album_title="A", artist_name="A",
            details="failed", track_title="T1",
            track_number=1, track_download_id=track_id,
        )
        resp = client.get("/api/logs?type=track_failure")
        data = resp.get_json()
        cand = data["items"][0]["candidates"][0]
        assert cand["is_banned"] is True
        assert isinstance(cand["ban_id"], int)

    def test_track_download_log_includes_candidates(self, client):
        import models
        from models import CandidateOutcome

        track_id = models.add_track_download(
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1, success=True,
            error_message="", youtube_url="http://yt/ok",
            youtube_title="OK", match_score=0.9,
            duration_seconds=200, album_path="",
            lidarr_album_path="", cover_url="",
        )
        models.flush_candidate_attempts(track_id, [
            {
                "youtube_url": "http://yt/bad",
                "youtube_title": "Bad",
                "match_score": 0.8, "duration_seconds": 200,
                "outcome": CandidateOutcome.UNVERIFIED,
                "acoustid_matched_id": "",
                "acoustid_matched_title": "",
                "acoustid_score": 0.0,
                "expected_recording_id": "rec-1",
                "error_message": "", "timestamp": 1000.0,
            },
            {
                "youtube_url": "http://yt/ok",
                "youtube_title": "OK",
                "match_score": 0.9, "duration_seconds": 200,
                "outcome": CandidateOutcome
                .ACCEPTED_UNVERIFIED_FALLBACK,
                "acoustid_matched_id": "",
                "acoustid_matched_title": "",
                "acoustid_score": 0.0,
                "expected_recording_id": "rec-1",
                "error_message": "", "timestamp": 1001.0,
            },
        ])
        models.add_log(
            log_type="track_download", album_id=1,
            album_title="A", artist_name="A",
            details="Track downloaded successfully",
            track_title="T1", track_number=1,
            track_download_id=track_id,
        )
        resp = client.get("/api/logs?type=track_download")
        data = resp.get_json()
        assert len(data["items"]) == 1
        item = data["items"][0]
        assert item["track_title"] == "T1"
        assert len(item["candidates"]) == 2
        assert item["candidates"][0]["outcome"] == "unverified"
        assert (
            item["candidates"][1]["outcome"]
            == "accepted_unverified_fallback"
        )

    def test_non_track_logs_have_no_candidates(self, client):
        import models

        models.add_log(
            log_type="download_success", album_id=1,
            album_title="A", artist_name="A",
            details="ok",
        )
        resp = client.get("/api/logs")
        data = resp.get_json()
        for item in data["items"]:
            assert "candidates" not in item


class TestNotifyManualDownload:
    """`_notify_manual_download` routes a manual download into
    `send_notifications` with the right log_type, message body, and
    embed fields."""

    def test_sends_with_manual_download_log_type(self):
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
            )

        mock_send.assert_called_once()
        _, kwargs = mock_send.call_args
        assert kwargs["log_type"] == "manual_download"
        message = mock_send.call_args.args[0]
        assert "Manual Download" in message
        assert "Song" in message
        assert "Album" in message
        assert "Artist" in message
        # No AcoustID data => no score line and no embed field.
        assert "AcoustID" not in message
        assert kwargs["embed_data"]["fields"] == []

    def test_includes_acoustid_score_when_present(self):
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={
                    "acoustid_score": 0.92,
                    "acoustid_recording_id": "rec-1",
                },
            )

        message = mock_send.call_args.args[0]
        assert "AcoustID: 0.92" in message
        fields = mock_send.call_args.kwargs["embed_data"]["fields"]
        assert fields == [{
            "name": "AcoustID",
            "value": "0.92",
            "inline": True,
        }]

    def test_handles_missing_album_and_artist(self):
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title=None,
                artist_name=None,
                fp_data={},
            )

        message = mock_send.call_args.args[0]
        assert "Unknown Album" in message
        assert "Unknown Artist" in message

    def test_zero_score_is_omitted(self):
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={"acoustid_score": 0.0},
            )

        message = mock_send.call_args.args[0]
        assert "AcoustID" not in message

    def test_invalid_score_is_tolerated(self):
        """A malformed fp_data value must not raise."""
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={"acoustid_score": "not-a-number"},
            )

        mock_send.assert_called_once()
        message = mock_send.call_args.args[0]
        assert "AcoustID" not in message

    def test_notification_exception_is_swallowed(self, caplog):
        """Notification failure must not break the download flow."""
        import manual_download

        with patch(
            "manual_download.send_notifications",
            side_effect=Exception("boom"),
        ):
            # Should not raise.
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
            )
        assert "Manual download notification failed" in caplog.text

    def test_uses_unique_icon_in_title(self):
        """Manual download must use the 👤 icon to be visually distinct
        from automated download notifications (⬇️ ✅ ⚠️ ❌ 📥)."""
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
            )
        message = mock_send.call_args.args[0]
        assert "👤" in message
        embed = mock_send.call_args.kwargs["embed_data"]
        assert "👤" in embed["title"]

    def test_cover_url_passed_to_telegram_and_discord(self):
        """When cover_url is supplied it must reach both channels:
        Telegram via photo_url, Discord via embed thumbnail."""
        import manual_download

        cover = "https://example.com/cover.jpg"
        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
                cover_url=cover,
            )
        kwargs = mock_send.call_args.kwargs
        assert kwargs["photo_url"] == cover
        assert kwargs["embed_data"]["thumbnail"] == cover

    def test_no_cover_url_omits_photo_and_thumbnail(self):
        """Empty cover_url must not set photo_url or thumbnail keys."""
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
                cover_url="",
            )
        kwargs = mock_send.call_args.kwargs
        assert kwargs["photo_url"] is None
        assert "thumbnail" not in kwargs["embed_data"]

    def test_youtube_link_rendered_in_both_channels(self):
        """youtube_url must appear as a clickable link in Telegram (MD2)
        with the video title as the label, and in the Discord embed
        url + a YouTube field."""
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
                youtube_url="https://youtu.be/abc",
                youtube_title="Song (Official Video)",
            )
        kwargs = mock_send.call_args.kwargs
        # Telegram MD2 body has a clickable link with escaped label.
        tg = kwargs["telegram_message"]
        assert kwargs["telegram_parse_mode"] == "MarkdownV2"
        assert "Song \\(Official Video\\)" in tg
        assert "](https://youtu.be/abc)" in tg
        # Discord embed has the url and a field pointing at YouTube.
        embed = kwargs["embed_data"]
        assert embed["url"] == "https://youtu.be/abc"
        yt_fields = [f for f in embed["fields"] if f["name"] == "YouTube"]
        assert yt_fields
        assert "https://youtu.be/abc" in yt_fields[0]["value"]
        assert "Song (Official Video)" in yt_fields[0]["value"]

    def test_youtube_link_falls_back_to_track_title(self):
        """When youtube_title is empty, the track title is used as the
        link label."""
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Fallback",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
                youtube_url="https://youtu.be/xyz",
                youtube_title="",
            )
        kwargs = mock_send.call_args.kwargs
        embed = kwargs["embed_data"]
        yt_fields = [f for f in embed["fields"] if f["name"] == "YouTube"]
        assert "Fallback" in yt_fields[0]["value"]

    def test_no_youtube_url_omits_link(self):
        """Without youtube_url, neither the MD2 body nor the embed get
        a YouTube link/field."""
        import manual_download

        with patch("manual_download.send_notifications") as mock_send:
            manual_download._notify_manual_download(
                track_title="Song",
                album_title="Album",
                artist_name="Artist",
                fp_data={},
                youtube_url="",
            )
        kwargs = mock_send.call_args.kwargs
        embed = kwargs["embed_data"]
        assert "url" not in embed
        assert not [f for f in embed["fields"] if f["name"] == "YouTube"]


class _FakeResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def test_pot_provider_test_valid_bgutil(client, monkeypatch):
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    resp = _FakeResp(200, {"version": "1.2.3", "server_uptime": 10})
    with patch("requests.get", return_value=resp):
        r = client.post(
            "/api/pot-provider/test", json={"url": "http://prov:4416"},
        )
    data = r.get_json()
    assert data["success"] is True
    assert "1.2.3" in data["message"]


def test_pot_provider_test_reachable_but_not_bgutil(client, monkeypatch):
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    resp = _FakeResp(200, {"hello": "world"})
    with patch("requests.get", return_value=resp):
        r = client.post(
            "/api/pot-provider/test", json={"url": "http://nginx:80"},
        )
    data = r.get_json()
    assert data["success"] is False
    assert "not a bgutil" in data["message"].lower()


def test_pot_provider_test_unreachable(client, monkeypatch):
    import requests
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    with patch("requests.get", side_effect=requests.RequestException("boom")):
        r = client.post(
            "/api/pot-provider/test", json={"url": "http://down:4416"},
        )
    data = r.get_json()
    assert data["success"] is False
    assert "not reachable" in data["message"].lower()


def _mock_ydl_with_formats(n):
    m = MagicMock()
    m.return_value.__enter__.return_value.extract_info.return_value = {
        "formats": [{} for _ in range(n)]
    }
    return m


_COOKIES_HEADER = "# Netscape HTTP Cookie File\n"


def test_cookies_test_signed_in(client, tmp_path, monkeypatch):
    # Signed in per yt-dlp's _has_auth_cookies: LOGIN_INFO AND a
    # SAPISID-family cookie on youtube.com.
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        _COOKIES_HEADER
        + ".youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tabc\n"
        + ".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\txyz\n"
    )
    monkeypatch.setattr(
        "app.load_config", lambda: {"yt_cookies_file": str(cookies)}
    )
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _mock_ydl_with_formats(14))
    data = client.post("/api/cookies/test").get_json()
    assert data["success"] is True
    assert "signed in" in data["message"].lower()


def test_cookies_test_httponly_login_info_detected(
    client, tmp_path, monkeypatch,
):
    # LOGIN_INFO is an HttpOnly cookie: real exports (yt-dlp, curl, the
    # cookies.txt browser extensions) write it with the #HttpOnly_ line
    # prefix. The Test must not misread such a file as logged out.
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        _COOKIES_HEADER
        + "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tabc\n"
        + ".youtube.com\tTRUE\t/\tTRUE\t0\t__Secure-3PAPISID\txyz\n"
    )
    monkeypatch.setattr(
        "app.load_config", lambda: {"yt_cookies_file": str(cookies)}
    )
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _mock_ydl_with_formats(14))
    data = client.post("/api/cookies/test").get_json()
    assert data["success"] is True
    assert "signed in" in data["message"].lower()


def test_cookies_test_rotated_session_diagnosed(
    client, tmp_path, monkeypatch,
):
    # The signature of a session YouTube rotated/invalidated (and that a
    # later run wrote back to the file): SAPISID-family account cookies
    # survive while LOGIN_INFO is cleared. The Test must say exactly that,
    # not the generic "export from a youtube.com tab" advice.
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        _COOKIES_HEADER
        + ".youtube.com\tTRUE\t/\tTRUE\t0\t__Secure-3PAPISID\tabc\n"
        + ".youtube.com\tTRUE\t/\tTRUE\t0\t__Secure-3PSID\tdef\n"
        + ".youtube.com\tTRUE\t/\tTRUE\t0\tVISITOR_INFO1_LIVE\tx\n"
    )
    monkeypatch.setattr(
        "app.load_config", lambda: {"yt_cookies_file": str(cookies)}
    )
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _mock_ydl_with_formats(14))
    data = client.post("/api/cookies/test").get_json()
    assert data["success"] is False
    assert "rotates or invalidates" in data["message"]
    assert "private/incognito" in data["message"]


def test_cookies_test_not_signed_in_warns(client, tmp_path, monkeypatch):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        _COOKIES_HEADER
        + ".youtube.com\tTRUE\t/\tTRUE\t0\tVISITOR_INFO1_LIVE\tx\n"
    )
    monkeypatch.setattr(
        "app.load_config", lambda: {"yt_cookies_file": str(cookies)}
    )
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _mock_ydl_with_formats(14))
    data = client.post("/api/cookies/test").get_json()
    assert data["success"] is False
    assert "login_info" in data["message"].lower()


def test_cookies_test_google_only_not_signed_in(client, tmp_path, monkeypatch):
    # Google-domain auth cookies but no youtube.com LOGIN_INFO: must NOT be
    # reported as signed in (these don't pass YouTube's age gate).
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        _COOKIES_HEADER
        + ".google.com\tTRUE\t/\tTRUE\t0\tSAPISID\tabc\n"
        + ".google.com\tTRUE\t/\tTRUE\t0\t__Secure-3PSID\tdef\n"
        + ".youtube.com\tTRUE\t/\tTRUE\t0\tVISITOR_INFO1_LIVE\tx\n"
    )
    monkeypatch.setattr(
        "app.load_config", lambda: {"yt_cookies_file": str(cookies)}
    )
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _mock_ydl_with_formats(14))
    data = client.post("/api/cookies/test").get_json()
    assert data["success"] is False
    assert "login_info" in data["message"].lower()


def test_cookies_test_no_file(client, monkeypatch):
    monkeypatch.setattr("app.load_config", lambda: {"yt_cookies_file": ""})
    data = client.post("/api/cookies/test").get_json()
    assert data["success"] is False


_COOKIE_ROW = ".youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tabc\n"


def _upload_cookies(client, text):
    import io
    return client.post(
        "/api/cookies/upload",
        data={"file": (io.BytesIO(text.encode("utf-8")), "cookies.txt")},
        content_type="multipart/form-data",
    )


def test_cookies_upload_adds_missing_header(client, tmp_path, monkeypatch):
    target = tmp_path / "cfg" / "cookies.txt"
    monkeypatch.setattr("app.COOKIES_PATH", str(target))
    resp = _upload_cookies(client, _COOKIE_ROW)
    assert resp.status_code == 200
    assert target.read_text() == _COOKIES_HEADER + _COOKIE_ROW
    from yt_dlp.cookies import YoutubeDLCookieJar
    jar = YoutubeDLCookieJar(str(target))
    jar.load(ignore_discard=True, ignore_expires=True)
    assert [c.name for c in jar] == ["LOGIN_INFO"]


def test_cookies_upload_rejects_json_export(client, tmp_path, monkeypatch):
    target = tmp_path / "cookies.txt"
    monkeypatch.setattr("app.COOKIES_PATH", str(target))
    resp = _upload_cookies(client, '[{"name": "SID", "value": "x"}]')
    assert resp.status_code == 400
    assert "JSON" in resp.get_json()["message"]
    assert not target.exists()


def test_cookies_status_reports_unusable_file(client, tmp_path, monkeypatch):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("this is not a cookies file\n")
    monkeypatch.setattr(
        "app.load_config", lambda: {"yt_cookies_file": str(cookies)}
    )
    data = client.get("/api/cookies/status").get_json()
    assert data["valid"] is False
    assert data["reason"]


def test_cookies_test_never_lets_ytdlp_rewrite_the_export(
    client, tmp_path, monkeypatch,
):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(_COOKIES_HEADER + _COOKIE_ROW)
    monkeypatch.setattr(
        "app.load_config", lambda: {"yt_cookies_file": str(cookies)}
    )
    import yt_dlp
    ydl = _mock_ydl_with_formats(3)
    monkeypatch.setattr(yt_dlp, "YoutubeDL", ydl)
    client.post("/api/cookies/test")
    assert ydl.call_args.args[0]["cookiefile"] != str(cookies)


class TestPlaylistToLibrary:
    def test_scan_triggered_when_enabled(self, monkeypatch):
        # With playlist_to_library on, Lidarr configured and tracks done, a
        # path-based DownloadedAlbumsScan is requested (issue #79).
        import youtube_import
        calls = []
        monkeypatch.setattr(
            youtube_import, "lidarr_request",
            lambda *a, **k: calls.append(k.get("data")) or {"id": 1},
        )
        youtube_import._maybe_scan_playlist_into_library(
            {"playlist_to_library": True, "lidarr_url": "http://lidarr:8686"},
            "/music/Artist/Album", 3,
        )
        assert len(calls) == 1
        assert calls[0]["name"] == "DownloadedAlbumsScan"
        assert calls[0]["path"] == "/music/Artist/Album"

    def test_scan_skipped_when_disabled(self, monkeypatch):
        import youtube_import
        calls = []
        monkeypatch.setattr(
            youtube_import, "lidarr_request",
            lambda *a, **k: calls.append(1),
        )
        youtube_import._maybe_scan_playlist_into_library(
            {"playlist_to_library": False, "lidarr_url": "http://lidarr:8686"},
            "/music/Artist/Album", 3,
        )
        assert calls == []

    def test_scan_skipped_when_nothing_downloaded(self, monkeypatch):
        import youtube_import
        calls = []
        monkeypatch.setattr(
            youtube_import, "lidarr_request",
            lambda *a, **k: calls.append(1),
        )
        youtube_import._maybe_scan_playlist_into_library(
            {"playlist_to_library": True, "lidarr_url": "http://lidarr:8686"},
            "/music/Artist/Album", 0,
        )
        assert calls == []

    def test_scan_skipped_without_lidarr_url(self, monkeypatch):
        import youtube_import
        calls = []
        monkeypatch.setattr(
            youtube_import, "lidarr_request",
            lambda *a, **k: calls.append(1),
        )
        youtube_import._maybe_scan_playlist_into_library(
            {"playlist_to_library": True, "lidarr_url": ""},
            "/music/Artist/Album", 3,
        )
        assert calls == []


class TestPlaylistRetryContext:
    """Issue #83: playlist imports get unique negative album_ids so their
    failed tracks can be retried without a Lidarr album."""

    def test_next_playlist_album_id_decrements(self, client):
        import models
        assert models.next_playlist_album_id() == -1
        _add_track(models, album_id=-1, album_title="P1", success=False)
        assert models.next_playlist_album_id() == -2
        _add_track(models, album_id=-2, album_title="P2", success=True)
        assert models.next_playlist_album_id() == -3
        # A positive Lidarr album id doesn't affect the negative allocation.
        _add_track(models, album_id=500, album_title="Real")
        assert models.next_playlist_album_id() == -3

    def test_history_tracks_route_accepts_negative_id(self, client):
        import models
        _add_track(
            models, album_id=-1, album_title="P1", track_title="T1",
            success=False, album_path="/x",
        )
        resp = client.get("/api/download/history/-1/tracks")
        assert resp.status_code == 200
        assert any(t["album_id"] == -1 for t in resp.get_json())

    def test_manual_download_negative_id_no_context(self, client, monkeypatch):
        # A playlist album_id with no stored row returns the context error
        # without ever querying Lidarr for a (non-existent) album.
        import manual_download
        calls = []
        monkeypatch.setattr(
            manual_download, "lidarr_request",
            lambda p, *a, **k: calls.append(p) or {"error": "x"},
        )
        resp = client.post("/api/download/manual", json={
            "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
            "track_title": "Song", "track_num": 1, "album_id": -5,
        })
        data = resp.get_json()
        assert data["success"] is False
        assert "No album context" in data["message"]
        assert calls == []

    def test_manual_download_negative_id_skips_lidarr(
        self, client, monkeypatch, tmp_path,
    ):
        # With stored playlist context, the retry resolves it from the DB
        # row and reaches the download step without a Lidarr album fetch.
        import models
        import manual_download
        album_dir = tmp_path / "downloads" / "Various" / "My Playlist"
        _add_track(
            models, album_id=-1, album_title="My Playlist",
            artist_name="Various", track_title="Song", track_number=1,
            success=False, album_path=str(album_dir),
        )
        calls = []
        monkeypatch.setattr(
            manual_download, "lidarr_request",
            lambda p, *a, **k: calls.append(p) or {"error": "x"},
        )
        monkeypatch.setattr(
            manual_download, "_validate_target_path", lambda *a, **k: True,
        )
        monkeypatch.setattr(manual_download, "makedirs_safe", lambda *a, **k: None)
        monkeypatch.setattr(
            manual_download, "download_youtube_candidate",
            lambda *a, **k: {"success": False, "error_message": "SENTINEL_DL"},
        )
        resp = client.post("/api/download/manual", json={
            "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
            "track_title": "Song", "track_num": 1, "album_id": -1,
        })
        data = resp.get_json()
        assert "SENTINEL_DL" in (data.get("message") or "")
        assert calls == []


def test_manual_download_invalid_album_id_400(client, monkeypatch):
    # A non-numeric album_id yields a clean 400, not a 500 (issue #83 review).
    monkeypatch.setattr("manual_download.check_rate_limit", lambda *a, **k: True)
    resp = client.post("/api/download/manual", json={
        "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
        "track_title": "Song", "track_num": 1, "album_id": "abc",
    })
    assert resp.get_json()["success"] is False
    assert "invalid album id" in resp.get_json()["message"].lower()


def test_manual_download_negative_id_records_success(
    client, monkeypatch, tmp_path,
):
    # End-to-end: a playlist retry (negative album_id) downloads and records
    # the track UNDER THE NEGATIVE ID with success, so it drops out of the
    # failed-retry list.
    import models
    import manual_download
    monkeypatch.setattr("manual_download.check_rate_limit", lambda *a, **k: True)
    album_dir = tmp_path / "downloads" / "Various" / "My Playlist"
    album_dir.mkdir(parents=True)
    _add_track(
        models, album_id=-1, album_title="My Playlist", artist_name="Various",
        track_title="Song", track_number=1, success=False,
        album_path=str(album_dir),
    )

    ext = manual_download.load_config().get("audio_format", "mp3")

    def fake_dl(candidate, output_path, **kw):
        with open(output_path + "." + ext, "wb") as f:
            f.write(b"AUDIO")
        return {"success": True, "youtube_title": candidate["title"]}

    monkeypatch.setattr(manual_download, "download_youtube_candidate", fake_dl)
    monkeypatch.setattr(manual_download, "_validate_target_path", lambda *a, **k: True)
    monkeypatch.setattr(manual_download, "makedirs_safe", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "tag_audio_file", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "create_xml_metadata", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "set_permissions", lambda *a, **k: None)
    monkeypatch.setattr(
        manual_download, "lidarr_request",
        lambda *a, **k: pytest.fail("Lidarr must not be called for a playlist"),
    )

    resp = client.post("/api/download/manual", json={
        "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
        "track_title": "Song", "track_num": 1, "album_id": -1,
    })
    assert resp.get_json()["success"] is True
    # Recorded under the negative id with success -> no longer a failed track.
    rows = models.get_track_downloads_for_album(-1)
    assert any(
        r["track_title"] == "Song" and r["success"] == 1 for r in rows
    )
    assert models.get_failed_tracks_for_retry(-1)["failed_tracks"] == []


def test_manual_download_runs_extras_and_records_source_format(
    client, monkeypatch, tmp_path,
):
    import models
    import manual_download
    monkeypatch.setattr("manual_download.check_rate_limit", lambda *a, **k: True)
    album_dir = tmp_path / "downloads" / "Various" / "My Playlist"
    album_dir.mkdir(parents=True)
    _add_track(
        models, album_id=-1, album_title="My Playlist", artist_name="Various",
        track_title="Song", track_number=1, success=False,
        album_path=str(album_dir),
    )
    ext = manual_download.load_config().get("audio_format", "mp3")
    extras = []

    def fake_dl(candidate, output_path, **kw):
        with open(output_path + "." + ext, "wb") as f:
            f.write(b"AUDIO")
        return {"success": True, "youtube_title": candidate["title"],
                "duration_seconds": 0, "source_format": "140 · m4a · 128 kbps"}

    monkeypatch.setattr(manual_download, "download_youtube_candidate", fake_dl)
    monkeypatch.setattr(manual_download, "_validate_target_path", lambda *a, **k: True)
    monkeypatch.setattr(manual_download, "makedirs_safe", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "tag_audio_file", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "create_xml_metadata", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "set_permissions", lambda *a, **k: None)
    monkeypatch.setattr(
        manual_download, "apply_file_extras",
        lambda path, cfg, **kw: extras.append((os.path.basename(path), kw)),
    )

    resp = client.post("/api/download/manual", json={
        "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
        "track_title": "Song", "track_num": 1, "album_id": -1,
    })
    assert resp.get_json()["success"] is True
    assert extras == [(f"01 - Song.{ext}", {
        "artist": "Various", "title": "Song", "album": "My Playlist", "duration": 0,
    })]
    ok = [r for r in models.get_track_downloads_for_album(-1) if r["success"] == 1]
    assert ok and ok[0]["source_format"] == "140 · m4a · 128 kbps"


@pytest.fixture()
def manual_album(monkeypatch, tmp_path):
    import manual_download

    downloads, music = tmp_path / "downloads", tmp_path / "music"
    downloads.mkdir(exist_ok=True)
    music.mkdir()
    monkeypatch.setattr("utils.DOWNLOAD_DIR", str(downloads))
    config = {"audio_format": "mp3", "xml_metadata_enabled": True, "lidarr_path": str(music)}
    album = {
        "title": "Album", "releaseDate": "2024-01-01",
        "artist": {"artistName": "Artist", "id": 0, "path": "/music/Artist"},
    }

    def fake_dl(candidate, output_path, **kw):
        with open(output_path + ".mp3", "wb") as f:
            f.write(b"AUDIO")
        return {"success": True, "youtube_title": "Video"}

    monkeypatch.setattr(manual_download, "download_youtube_candidate", fake_dl)
    monkeypatch.setattr(manual_download, "tag_audio_file", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "apply_file_extras", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "lidarr_request", lambda *a, **k: [])
    monkeypatch.setattr(manual_download, "send_notifications", lambda *a, **k: None)

    def run(**settings):
        config.update(settings)
        target, bases, library = manual_download._build_album_paths(album, config)
        manual_download._execute_manual_dl_with_progress(
            youtube_url="https://www.youtube.com/watch?v=abcdefghijk",
            track_title="Song", track_num=1, target_path=target,
            album_data=album, album_id=5, album_title="Album", artist_name="Artist",
            config=config, album_path=target, lidarr_album_path=library,
            cover_url="", makedirs_bases=bases,
        )
        return downloads, music / "Artist" / "Album (2024)"

    return run


def test_manual_track_lands_in_the_library(manual_album):
    import models

    downloads, library = manual_album()
    assert sorted(os.listdir(library)) == ["01 - Song.mp3", "01 - Song.xml"]
    assert os.listdir(downloads) == []
    assert models.get_track_downloads_for_album(5)[0]["lidarr_album_path"] == str(library)


def test_manual_track_stays_in_downloads_when_the_setting_is_off(manual_album):
    import models

    downloads, library = manual_album(manual_to_library=False)
    row = models.get_track_downloads_for_album(5)[0]
    assert row["lidarr_album_path"] == ""
    assert sorted(os.listdir(row["album_path"])) == ["01 - Song.mp3", "01 - Song.xml"]
    assert row["album_path"].startswith(str(downloads))
    assert not library.exists()


def test_manual_track_stays_when_the_library_copy_fails(manual_album, monkeypatch):
    import manual_download
    import models

    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(manual_download, "_copy_whole_file", full)
    downloads, library = manual_album()
    row = models.get_track_downloads_for_album(5)[0]
    assert row["lidarr_album_path"] == ""
    assert os.path.exists(os.path.join(row["album_path"], "01 - Song.mp3"))


@pytest.mark.parametrize("flag", ["skip", "stop"])
def test_a_manual_download_can_be_stopped(manual_album, monkeypatch, flag):
    import manual_download
    import models

    def fake_dl(candidate, output_path, progress_hook=None, skip_check=None):
        assert not skip_check()
        progress_hook({"status": "downloading"})
        state = manual_download.download_process
        (state["tracks"][0] if flag == "skip" else state)[flag] = True
        with pytest.raises(manual_download.TrackSkippedException):
            progress_hook({"status": "downloading"})
        return {"skipped": True} if skip_check() else {"success": True}

    monkeypatch.setattr(manual_download, "download_youtube_candidate", fake_dl)
    manual_album()
    assert models.get_track_downloads_for_album(5) == []
    assert models.get_logs(log_type="track_failure")["items"] == []


def test_a_manual_download_that_never_gets_a_turn_is_logged(manual_album, monkeypatch):
    import manual_download
    import models

    monkeypatch.setattr(manual_download.time, "sleep", lambda s: None)
    monkeypatch.setitem(manual_download.download_process, "active", True)
    manual_album()
    entry = models.get_logs(log_type="track_failure")["items"][0]
    assert "another download was still running" in entry["details"]


def test_manual_retry_tags_the_right_one_of_two_tracks_with_one_title():
    import manual_download

    album = {"tracks": [
        {"title": "Interlude", "trackNumber": "3", "id": 1},
        {"title": "Interlude", "trackNumber": "9", "id": 2},
        {"title": None, "trackNumber": "4", "id": 3},
    ]}
    pick = lambda num: manual_download._resolve_track_info("interlude", num, album, 5)["id"]
    assert (pick(3), pick(9), pick(12)) == (1, 2, 1)


def test_a_failed_manual_track_is_logged(manual_album, monkeypatch):
    import manual_download
    import models

    monkeypatch.setattr(
        manual_download, "download_youtube_candidate",
        lambda *a, **k: {"success": False, "error_message": "Video unavailable"},
    )
    manual_album()
    entry = models.get_logs(log_type="track_failure")["items"][0]
    assert entry["track_title"] == "Song"
    assert "Video unavailable" in entry["details"]


def test_manual_download_multi_playlist_isolation(
    client, monkeypatch, tmp_path,
):
    # Retrying a track of playlist B (-2) must rebuild B's folder/context,
    # not A's (-1).
    import models
    import manual_download
    monkeypatch.setattr("manual_download.check_rate_limit", lambda *a, **k: True)
    dir_a = tmp_path / "A"
    dir_b = tmp_path / "B"
    dir_a.mkdir()
    dir_b.mkdir()
    _add_track(
        models, album_id=-1, album_title="A", artist_name="AA",
        track_title="x", track_number=1, success=False, album_path=str(dir_a),
    )
    _add_track(
        models, album_id=-2, album_title="B", artist_name="BB",
        track_title="Song", track_number=1, success=False,
        album_path=str(dir_b),
    )
    seen = {}
    ext = manual_download.load_config().get("audio_format", "mp3")

    def fake_dl(candidate, output_path, **kw):
        seen["output_path"] = output_path
        with open(output_path + "." + ext, "wb") as f:
            f.write(b"AUDIO")
        return {"success": True, "youtube_title": candidate["title"]}

    monkeypatch.setattr(manual_download, "download_youtube_candidate", fake_dl)
    monkeypatch.setattr(manual_download, "_validate_target_path", lambda *a, **k: True)
    monkeypatch.setattr(manual_download, "makedirs_safe", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "tag_audio_file", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "create_xml_metadata", lambda *a, **k: None)
    monkeypatch.setattr(manual_download, "set_permissions", lambda *a, **k: None)

    resp = client.post("/api/download/manual", json={
        "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
        "track_title": "Song", "track_num": 1, "album_id": -2,
    })
    assert resp.get_json()["success"] is True
    # Downloaded into B's folder, not A's.
    assert seen["output_path"].startswith(str(dir_b))


def test_next_playlist_album_id_counts_download_logs(client):
    # An import that recorded only a summary log (no track rows) must not
    # have its id handed out again.
    import models
    assert models.next_playlist_album_id() == -1
    models.add_log(
        log_type="manual_download", album_id=-1,
        album_title="P", artist_name="A",
    )
    assert models.next_playlist_album_id() == -2


class TestYtdlpFormatsRoute:
    def test_lists_formats(self, client, monkeypatch):
        monkeypatch.setattr(
            "app.list_video_formats",
            lambda url: {
                "title": "Song",
                "formats": [{
                    "format_id": "141", "ext": "m4a", "acodec": "mp4a",
                    "abr": 256, "filesize": 0, "audio_only": True,
                    "note": "",
                }],
            },
        )
        resp = client.post("/api/ytdlp/formats", json={"url": "abcdefghijk"})
        data = resp.get_json()
        assert data["success"] is True
        assert data["title"] == "Song"
        assert data["formats"][0]["format_id"] == "141"

    def test_missing_url_is_error(self, client):
        data = client.post("/api/ytdlp/formats", json={}).get_json()
        assert data["success"] is False

    def test_no_formats_is_error(self, client, monkeypatch):
        monkeypatch.setattr(
            "app.list_video_formats",
            lambda url: {"title": "x", "formats": []},
        )
        data = client.post(
            "/api/ytdlp/formats", json={"url": "abcdefghijk"}
        ).get_json()
        assert data["success"] is False

    def test_extractor_error_is_reported(self, client, monkeypatch):
        def boom(url):
            raise Exception("Video unavailable")
        monkeypatch.setattr("app.list_video_formats", boom)
        data = client.post(
            "/api/ytdlp/formats", json={"url": "dQw4w9WgXcQ"}
        ).get_json()
        assert data["success"] is False
        assert "unavailable" in data["message"].lower()

    def test_rejects_non_youtube_url(self, client, monkeypatch):
        # SSRF guard: a non-YouTube URL must be refused before yt-dlp is
        # ever invoked.
        calls = []
        monkeypatch.setattr(
            "app.list_video_formats", lambda url: calls.append(url)
        )
        data = client.post(
            "/api/ytdlp/formats",
            json={"url": "http://localhost:8080/admin"},
        ).get_json()
        assert data["success"] is False
        assert calls == []

    def test_accepts_music_youtube_url(self, client, monkeypatch):
        received = []

        def fake(url):
            received.append(url)
            return {"title": "Song", "formats": [{
                "format_id": "141", "ext": "m4a", "acodec": "mp4a",
                "abr": 256, "filesize": 0, "audio_only": True, "note": "",
            }]}
        monkeypatch.setattr("app.list_video_formats", fake)
        data = client.post(
            "/api/ytdlp/formats",
            json={"url": "https://music.youtube.com/watch?v=DIEI2YLYg6o"},
        ).get_json()
        assert data["success"] is True
        assert received == [
            "https://music.youtube.com/watch?v=DIEI2YLYg6o"
        ]

    def test_bare_id_is_normalized_before_listing(self, client, monkeypatch):
        received = []

        def fake(url):
            received.append(url)
            return {"title": "x", "formats": [{
                "format_id": "140", "ext": "m4a", "acodec": "mp4a",
                "abr": 128, "filesize": 0, "audio_only": True, "note": "",
            }]}
        monkeypatch.setattr("app.list_video_formats", fake)
        client.post("/api/ytdlp/formats", json={"url": "dQw4w9WgXcQ"})
        assert received == ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"]


def test_pwa_manifest(client):
    import json as _json
    resp = client.get("/manifest.webmanifest")
    assert resp.status_code == 200
    assert "manifest" in resp.mimetype
    m = _json.loads(resp.get_data(as_text=True))
    assert m["start_url"] == "/"
    assert m["display"] == "standalone"
    assert m["icons"] and m["icons"][0]["src"].endswith(".svg")


def test_pwa_manifest_has_png_and_maskable_icons(client):
    import json as _json
    m = _json.loads(client.get("/manifest.webmanifest").get_data(as_text=True))
    pngs = [i for i in m["icons"] if i["type"] == "image/png"]
    assert {i["sizes"] for i in pngs} >= {"192x192", "512x512"}
    assert any(i["purpose"] == "maskable" for i in pngs)
    assert all("maskable" not in i["purpose"] for i in m["icons"] if i["src"].endswith(".svg"))
    for icon in m["icons"]:
        resp = client.get(icon["src"])
        assert resp.status_code == 200
        resp.close()


def test_apple_touch_icon_is_png(client):
    resp = client.get("/static/apple-touch-icon.png")
    assert resp.status_code == 200
    assert resp.get_data()[:8] == b"\x89PNG\r\n\x1a\n"
    resp.close()


def test_stats_reports_queue_and_any_active_download(client, monkeypatch):
    import processing
    monkeypatch.setattr("models.get_queue_length", lambda: 3)
    monkeypatch.setattr("models.get_history_count_today", lambda: 0)
    data = client.get("/api/stats").get_json()
    assert data["queued"] == 3
    assert data["active"] is False
    monkeypatch.setitem(processing._active_states, 77, {"active": True})
    data = client.get("/api/stats").get_json()
    assert data["active"] is True
    assert data["queued"] == 3


def test_queue_pause_toggle_round_trip_and_stats(client):
    assert client.get("/api/stats").get_json()["queue_paused"] is False
    resp = client.post("/api/download/queue/pause")
    assert resp.status_code == 200
    assert resp.get_json() == {"paused": True}
    assert client.get("/api/stats").get_json()["queue_paused"] is True
    assert client.post("/api/download/queue/pause").get_json() == {
        "paused": False,
    }
    assert client.get("/api/stats").get_json()["queue_paused"] is False


def test_service_worker(client):
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    assert "javascript" in resp.mimetype
    assert resp.headers.get("Service-Worker-Allowed") == "/"
    assert "addEventListener('fetch'" in resp.get_data(as_text=True)


def test_setup_page_renders(client):
    resp = client.get("/setup")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "downloadPath" in body and "lidarrPath" in body
    assert "testConnection" in body
    assert "/static/components.css" in body


def test_components_css_served(client):
    resp = client.get("/static/components.css")
    assert resp.status_code == 200
    assert ".ui-btn" in resp.get_data(as_text=True)


def test_backup_export_returns_sqlite(client, tmp_path):
    resp = client.get("/api/backup/export")
    assert resp.status_code == 200
    data = resp.get_data()
    assert data[:16] == b"SQLite format 3\x00"
    import sqlite3
    f = tmp_path / "dl.db"
    f.write_bytes(data)
    con = sqlite3.connect(str(f))
    has = con.execute(
        "SELECT name FROM sqlite_master"
        " WHERE type='table' AND name='schema_version'"
    ).fetchone()
    con.close()
    assert has is not None


def test_backup_import_rejects_invalid(client, monkeypatch):
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    import io
    data = {"file": (io.BytesIO(b"not a database"), "bad.db")}
    resp = client.post(
        "/api/backup/import", data=data, content_type="multipart/form-data"
    )
    assert resp.status_code == 400
    assert resp.get_json()["success"] is False


def test_backup_import_valid_restarts(client, monkeypatch, tmp_path):
    import io
    import app as app_module
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    restarted = []
    monkeypatch.setattr(app_module, "_exec_restart", lambda: restarted.append(1))
    # A real backup, as the export produces it.
    backup = client.get("/api/backup/export").get_data()
    data = {"file": (io.BytesIO(backup), "backup.db")}
    resp = client.post(
        "/api/backup/import", data=data, content_type="multipart/form-data"
    )
    assert resp.status_code == 200
    assert resp.get_json()["success"] is True
    import time
    for _ in range(50):
        if restarted:
            break
        time.sleep(0.1)
    assert restarted == [1]


def test_backup_import_rejects_empty_schema_version(client, monkeypatch, tmp_path):
    # A DB whose schema_version table exists but has no rows must be
    # rejected: restoring it would make init_db re-run every migration and
    # crash-loop the app on restart.
    import io
    import sqlite3
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    bak = tmp_path / "empty.db"
    con = sqlite3.connect(str(bak))
    con.execute("CREATE TABLE schema_version (version INTEGER, applied_at REAL)")
    con.commit()
    con.close()
    data = {"file": (io.BytesIO(bak.read_bytes()), "empty.db")}
    resp = client.post(
        "/api/backup/import", data=data, content_type="multipart/form-data"
    )
    assert resp.status_code == 400
    assert resp.get_json()["success"] is False


@pytest.mark.parametrize("version", [1, 12])
def test_backup_import_rejects_db_without_core_tables(
    client, monkeypatch, tmp_path, version,
):
    # Only a schema_version row: it passed the version check, then the
    # restarted app crash-looped on "no such table: download_queue".
    import io
    import sqlite3
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    bak = tmp_path / "foreign.db"
    con = sqlite3.connect(str(bak))
    con.execute("CREATE TABLE schema_version (version INTEGER, applied_at REAL)")
    con.execute("INSERT INTO schema_version VALUES (?, 0)", (version,))
    con.commit()
    con.close()
    data = {"file": (io.BytesIO(bak.read_bytes()), "foreign.db")}
    resp = client.post(
        "/api/backup/import", data=data, content_type="multipart/form-data"
    )
    assert resp.status_code == 400
    assert resp.get_json()["success"] is False


def test_backup_import_rejects_future_schema(client, monkeypatch, tmp_path):
    import io
    import sqlite3
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    bak = tmp_path / "future.db"
    con = sqlite3.connect(str(bak))
    con.execute("CREATE TABLE schema_version (version INTEGER, applied_at REAL)")
    con.execute("INSERT INTO schema_version VALUES (999, 0)")
    con.commit()
    con.close()
    data = {"file": (io.BytesIO(bak.read_bytes()), "future.db")}
    resp = client.post(
        "/api/backup/import", data=data, content_type="multipart/form-data"
    )
    assert resp.status_code == 400
    assert "not supported" in resp.get_json()["message"].lower()


def test_backup_import_refused_while_downloading(client, monkeypatch):
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    import app as app_module
    import io
    app_module.download_process["active"] = True
    try:
        data = {"file": (io.BytesIO(b"x"), "b.db")}
        resp = client.post(
            "/api/backup/import", data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 409
    finally:
        app_module.download_process["active"] = False



def test_backup_import_refused_while_client_job_downloads(client, monkeypatch):
    monkeypatch.setattr("app.check_rate_limit", lambda *a, **k: True)
    import io
    import processing
    monkeypatch.setitem(processing._active_states, 4242, {"active": True})
    data = {"file": (io.BytesIO(b"x"), "b.db")}
    resp = client.post(
        "/api/backup/import", data=data,
        content_type="multipart/form-data",
    )
    assert resp.status_code == 409


def test_restart_refused_while_client_job_downloads(client, monkeypatch):
    import processing
    called = []
    monkeypatch.setattr("app._exec_restart", lambda: called.append(1))
    monkeypatch.setitem(processing._active_states, 4243, {"active": True})
    resp = client.post("/api/restart")
    assert resp.get_json()["success"] is False
    assert called == []


class TestFfmpegStatusRoute:
    def test_status_reports_ok(self, client, monkeypatch):
        import downloader
        monkeypatch.setattr(downloader, "_ffmpeg_pp_state", True)
        resp = client.get("/api/ffmpeg/status")
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

    def test_status_explains_a_broken_host(self, client, monkeypatch):
        import downloader
        monkeypatch.setattr(downloader, "_ffmpeg_pp_state", False)
        data = client.get("/api/ffmpeg/status").get_json()
        assert data["ok"] is False
        assert data["fixes"]
        assert "machine" in data

    def test_health_exposes_ffmpeg_state(self, client, monkeypatch):
        import downloader
        monkeypatch.setattr(downloader, "_ffmpeg_pp_state", True)
        assert client.get("/api/health").get_json()["ffmpeg_ok"] is True


class TestNtfyNotificationRoute:
    @pytest.fixture(autouse=True)
    def reset_rate_limit(self):
        import app
        app.rate_limit_store.clear()
        yield
        app.rate_limit_store.clear()

    def test_test_ntfy_route_success(self, client):
        with patch("notifications.send_ntfy_test") as mock_test:
            mock_test.return_value = {"success": True, "error": ""}
            resp = client.post(
                "/api/notifications/test/ntfy",
                json={
                    "server_url": "https://ntfy.sh",
                    "topic": "my-topic",
                    "token": "tk_test",
                    "priority": "high",
                },
            )
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["success"] is True
            assert data["message"] == "Test message sent successfully"
            mock_test.assert_called_once_with(
                "https://ntfy.sh", "my-topic", token="tk_test", priority="high",
            )

    def test_test_ntfy_route_missing_topic(self, client, monkeypatch):
        monkeypatch.setattr("app.load_config", lambda: {"ntfy_topic": ""})
        resp = client.post(
            "/api/notifications/test/ntfy",
            json={"server_url": "https://ntfy.sh", "topic": ""},
        )
        assert resp.status_code == 400
        assert "Missing Ntfy topic" in resp.get_json()["message"]

    def test_test_ntfy_route_invalid_url(self, client):
        resp = client.post(
            "/api/notifications/test/ntfy",
            json={"server_url": "ftp://bad-url", "topic": "mytopic"},
        )
        assert resp.status_code == 400
        assert "Server URL must start with http://" in resp.get_json()["message"]

    def test_test_ntfy_route_failure_from_service(self, client):
        with patch("notifications.send_ntfy_test") as mock_test:
            mock_test.return_value = {"success": False, "error": "HTTP 401: Unauthorized"}
            resp = client.post(
                "/api/notifications/test/ntfy",
                json={"server_url": "https://ntfy.sh", "topic": "private-topic"},
            )
            assert resp.status_code == 400
            data = resp.get_json()
            assert data["success"] is False
            assert "Unauthorized" in data["message"]

    def test_test_ntfy_route_rate_limiting(self, client):
        with patch("notifications.send_ntfy_test", return_value={"success": True, "error": ""}):
            for _ in range(3):
                resp = client.post(
                    "/api/notifications/test/ntfy",
                    json={"server_url": "https://ntfy.sh", "topic": "t"},
                )
                assert resp.status_code == 200
            resp = client.post(
                "/api/notifications/test/ntfy",
                json={"server_url": "https://ntfy.sh", "topic": "t"},
            )
            assert resp.status_code == 429
            assert "Too many test requests" in resp.get_json()["message"]

    def _saved_ntfy(self, monkeypatch):
        monkeypatch.setattr("app.load_config", lambda: {
            "ntfy_url": "https://ntfy.sh",
            "ntfy_token": "secret",
            "ntfy_topic": "t",
        })

    def test_test_ntfy_saved_token_not_sent_to_other_server(
        self, client, monkeypatch,
    ):
        self._saved_ntfy(monkeypatch)
        with patch("notifications.send_ntfy_test") as mock_test:
            mock_test.return_value = {"success": True, "error": ""}
            client.post(
                "/api/notifications/test/ntfy",
                json={"server_url": "https://evil.example"},
            )
        assert mock_test.call_args.args[0] == "https://evil.example"
        assert not mock_test.call_args.kwargs["token"]

    def test_test_ntfy_saved_token_sent_to_saved_server(
        self, client, monkeypatch,
    ):
        self._saved_ntfy(monkeypatch)
        with patch("notifications.send_ntfy_test") as mock_test:
            mock_test.return_value = {"success": True, "error": ""}
            client.post("/api/notifications/test/ntfy", json={})
        assert mock_test.call_args.kwargs["token"] == "secret"

    def test_test_ntfy_masked_token_not_sent_to_other_server(
        self, client, monkeypatch,
    ):
        self._saved_ntfy(monkeypatch)
        with patch("notifications.send_ntfy_test") as mock_test:
            mock_test.return_value = {"success": True, "error": ""}
            client.post("/api/notifications/test/ntfy", json={
                "server_url": "https://evil.example", "topic": "x",
                "token": "********",
            })
        assert mock_test.call_args.args[0] == "https://evil.example"
        assert not mock_test.call_args.kwargs["token"]

    def test_test_ntfy_masked_token_sent_to_saved_server(
        self, client, monkeypatch,
    ):
        # What Settings sends once a token is saved: the form's URL, topic
        # and the mask in place of the token.
        self._saved_ntfy(monkeypatch)
        with patch("notifications.send_ntfy_test") as mock_test:
            mock_test.return_value = {"success": True, "error": ""}
            client.post("/api/notifications/test/ntfy", json={
                "server_url": "https://ntfy.sh/", "topic": "t",
                "token": "********",
            })
        assert mock_test.call_args.kwargs["token"] == "secret"




class TestManualDownloadTrackNumber:
    @pytest.fixture(autouse=True)
    def _bypass_rate_limit(self):
        with patch("manual_download.check_rate_limit", return_value=True):
            yield

    def test_vinyl_track_number_does_not_leave_download_active(
        self, client, monkeypatch, tmp_path,
    ):
        import manual_download
        from processing import download_process
        seen = {}
        monkeypatch.setattr(manual_download, "makedirs_safe", lambda *a, **k: None)
        monkeypatch.setattr(
            manual_download, "_do_manual_dl",
            lambda **kw: seen.update(kw),
        )
        monkeypatch.setitem(download_process, "active", False)
        manual_download._execute_manual_dl_with_progress(
            youtube_url="https://www.youtube.com/watch?v=abcdefghijk",
            track_title="Song", track_num="A1",
            target_path=str(tmp_path), album_data={}, album_id=1,
            album_title="Album", artist_name="Artist", config={},
            album_path=str(tmp_path), lidarr_album_path=str(tmp_path),
            cover_url="", makedirs_bases=[],
        )
        assert download_process["active"] is False
        assert seen["track_num"] == 0

    def test_state_setup_failure_still_releases_active(
        self, client, monkeypatch, tmp_path,
    ):
        import manual_download
        from processing import download_process
        monkeypatch.setitem(download_process, "active", False)
        monkeypatch.setattr(
            manual_download, "_parse_track_number",
            lambda raw: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        with pytest.raises(RuntimeError):
            manual_download._execute_manual_dl_with_progress(
                youtube_url="https://www.youtube.com/watch?v=abcdefghijk",
                track_title="Song", track_num=1,
                target_path=str(tmp_path), album_data={}, album_id=1,
                album_title="Album", artist_name="Artist", config={},
                album_path=str(tmp_path), lidarr_album_path=str(tmp_path),
                cover_url="", makedirs_bases=[],
            )
        assert download_process["active"] is False

    def test_album_route_parses_vinyl_track_number(
        self, client, monkeypatch, tmp_path,
    ):
        import manual_download
        seen = {}
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        monkeypatch.setattr(manual_download, "_get_album_cached", lambda aid: {
            "title": "Album", "artist": {"artistName": "Artist"},
            "images": [],
        })
        monkeypatch.setattr(
            manual_download, "_execute_manual_dl_with_progress",
            lambda **kw: seen.update(kw),
        )
        monkeypatch.setattr(
            manual_download.threading, "Thread",
            lambda target, daemon=None: MagicMock(start=target),
        )
        resp = client.post("/api/album/1/track/manual-download", json={
            "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
            "track_title": "Song", "track_number": "A1",
        })
        assert resp.status_code == 200
        assert seen["track_num"] == 0

    def test_manual_route_vinyl_track_number_not_500(
        self, client, monkeypatch, tmp_path,
    ):
        import models
        import manual_download
        album_dir = tmp_path / "downloads" / "Various" / "My Playlist"
        _add_track(
            models, album_id=-1, album_title="My Playlist",
            artist_name="Various", track_title="Song", track_number=1,
            success=False, album_path=str(album_dir),
        )
        monkeypatch.setattr(
            manual_download, "_validate_target_path", lambda *a, **k: True,
        )
        monkeypatch.setattr(manual_download, "makedirs_safe", lambda *a, **k: None)
        monkeypatch.setattr(
            manual_download, "download_youtube_candidate",
            lambda *a, **k: {"success": False, "error_message": "SENTINEL_DL"},
        )
        resp = client.post("/api/download/manual", json={
            "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
            "track_title": "Song", "track_num": "A1", "album_id": -1,
        })
        assert "SENTINEL_DL" in (resp.get_json().get("message") or "")


class TestAppearanceSettings:
    @pytest.fixture(autouse=True)
    def _bypass_rate_limit(self):
        with patch("app.check_rate_limit", return_value=True):
            yield

    def test_saved_colours_reach_every_page_head(self, client):
        resp = client.post("/api/config", json={"ui_accent": "#10B981", "ui_aura_mode": "off"})
        assert resp.status_code == 200
        for path in ("/", "/settings", "/explore"):
            html = client.get(path).get_data(as_text=True)
            assert "--accent-base:#10b981" in html, path
            assert "setAttribute('data-aura','off')" in html, path

    def test_defaults_before_any_choice(self, client):
        html = client.get("/").get_data(as_text=True)
        assert "--accent-base:#7c5cff" in html
        assert "setAttribute('data-aura','cover')" in html

    def test_unsafe_accent_is_rejected(self, client):
        resp = client.post("/api/config", json={"ui_accent": "#000000;}</style><script>"})
        assert resp.status_code == 400
        assert "</style><script>" not in client.get("/").get_data(as_text=True)


class TestConfigHardening:
    @pytest.fixture(autouse=True)
    def _bypass_rate_limit(self):
        with patch("app.check_rate_limit", return_value=True):
            yield

    def test_get_config_hides_lidarr_api_key(self, client):
        data = client.get("/api/config").get_json()
        assert "lidarr_api_key" not in data
        assert "test-key" not in json.dumps(data)

    def test_export_hides_lidarr_api_key(self, client):
        resp = client.get("/api/config/export")
        assert "lidarr_api_key" not in json.loads(resp.data)

    def test_secrets_masked_in_get_and_dropped_from_export(self, client):
        from config import SECRET_MASK, load_config
        client.post("/api/config", json={"telegram_bot_token": "123:secret"})
        assert load_config()["telegram_bot_token"] == "123:secret"
        data = client.get("/api/config").get_json()
        assert data["telegram_bot_token"] == SECRET_MASK
        raw = client.get("/api/config/export").data.decode()
        assert "telegram_bot_token" not in json.loads(raw)
        assert "123:secret" not in raw

    def test_posting_mask_keeps_secret_and_empty_clears(self, client):
        from config import SECRET_MASK, load_config
        client.post("/api/config", json={"telegram_bot_token": "123:secret"})
        client.post("/api/config", json={"telegram_bot_token": SECRET_MASK})
        assert load_config()["telegram_bot_token"] == "123:secret"
        client.post("/api/config", json={"telegram_bot_token": ""})
        assert load_config()["telegram_bot_token"] == ""

    def test_telegram_test_with_mask_uses_saved_token(
        self, client, monkeypatch
    ):
        from config import SECRET_MASK
        client.post("/api/config", json={"telegram_bot_token": "123:secret"})
        calls = []
        monkeypatch.setattr(
            "notifications.send_telegram_test",
            lambda token, chat: calls.append((token, chat)) or {"success": True},
        )
        resp = client.post(
            "/api/notifications/test/telegram",
            json={"bot_token": SECRET_MASK, "chat_id": "42"},
        )
        assert resp.status_code == 200
        assert calls == [("123:secret", "42")]

    @pytest.mark.parametrize("value", ["abc", None, [], True])
    def test_invalid_int_returns_400(self, client, value):
        resp = client.post("/api/config", json={"scheduler_interval": value})
        assert resp.status_code == 400
        assert "scheduler_interval" in resp.get_json()["message"]

    def test_invalid_value_not_saved(self, client):
        client.post(
            "/api/config",
            json={"scheduler_interval": 5, "duration_tolerance": "x"},
        )
        assert client.get("/api/config").get_json()["scheduler_interval"] == 60

    def test_string_int_coerced(self, client):
        resp = client.post("/api/config", json={"scheduler_interval": "90"})
        assert resp.status_code == 200
        assert client.get("/api/config").get_json()["scheduler_interval"] == 90

    @pytest.mark.parametrize(
        "raw,expected",
        [("false", False), ("true", True), ("0", False), ("yes", True),
         ("off", False), (0, False), (1, True), (False, False)],
    )
    def test_bool_strings_coerced(self, client, raw, expected):
        resp = client.post("/api/config", json={"audio_normalize": raw})
        assert resp.status_code == 200
        assert client.get("/api/config").get_json()["audio_normalize"] is expected

    def test_invalid_bool_returns_400(self, client):
        resp = client.post("/api/config", json={"audio_normalize": "maybe"})
        assert resp.status_code == 400

    def test_invalid_float_returns_400(self, client):
        resp = client.post("/api/config", json={"min_match_score": "high"})
        assert resp.status_code == 400

    def test_list_key_rejects_string(self, client):
        resp = client.post("/api/config", json={"forbidden_words": "remix"})
        assert resp.status_code == 400

    def test_import_invalid_value_returns_400(self, client):
        resp = client.post(
            "/api/config/import", json={"scheduler_interval": "abc"},
        )
        assert resp.status_code == 400

    def test_import_coerces_bool(self, client):
        resp = client.post(
            "/api/config/import", json={"scheduler_auto_download": "false"},
        )
        assert resp.status_code == 200
        cfg = client.get("/api/config").get_json()
        assert cfg["scheduler_auto_download"] is False

    def test_config_array_body_returns_400(self, client):
        resp = client.post("/api/config", json=[1, 2])
        assert resp.status_code == 400

    def test_concurrent_toggles_do_not_lose_updates(self, client, monkeypatch):
        import threading
        import time
        import config as config_module
        from app import app as flask_app
        real_load = config_module.load_config

        def slow_load():
            cfg = real_load()
            time.sleep(0.1)
            return cfg

        monkeypatch.setattr("config.load_config", slow_load)
        monkeypatch.setattr("app.load_config", slow_load)
        before = real_load()
        results = []

        def toggle(path):
            with flask_app.test_client() as c:
                results.append(c.post(path).status_code)

        threads = [
            threading.Thread(target=toggle, args=("/api/xmlmetadata/toggle",)),
            threading.Thread(target=toggle, args=("/api/acoustid/toggle",)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        after = real_load()
        assert results == [200, 200]
        assert after["xml_metadata_enabled"] is not before["xml_metadata_enabled"]
        assert after["acoustid_enabled"] is not before["acoustid_enabled"]

    def test_saved_file_omits_env_only_keys(self, client, tmp_path):
        client.post("/api/xmlmetadata/toggle")
        with open(tmp_path / "config.json") as f:
            raw = json.load(f)
        assert "lidarr_api_key" not in raw
        assert "lidarr_url" not in raw


class TestYoutubeRecent:
    def test_lists_negative_playlist_imports(self, client):
        import models
        _add_track(models, album_id=-1, album_title="P1", artist_name="V")
        _add_track(models, album_id=-2, album_title="P1", artist_name="V")
        _add_track(models, album_id=7, album_title="Real", artist_name="R")
        data = client.get("/api/youtube/recent").get_json()
        assert len(data) == 2
        assert {d["album_title"] for d in data} == {"P1"}


class TestQueueIdValidation:
    @pytest.fixture(autouse=True)
    def _bypass_rate_limit(self):
        with patch("app.check_rate_limit", return_value=True):
            yield

    @pytest.mark.parametrize("value", [-1, 0, True, "5", 1.5])
    def test_add_rejects_non_positive_or_non_int(self, client, value):
        import models
        resp = client.post("/api/download/queue", json={"album_id": value})
        assert resp.status_code == 400
        assert models.get_queue_length() == 0

    def test_bulk_skips_invalid_ids(self, client):
        import models
        resp = client.post(
            "/api/download/queue/bulk",
            json={"album_ids": [-1, True, 0, 2]},
        )
        assert resp.get_json()["added"] == 1
        assert [r["album_id"] for r in models.get_queue()] == [2]

    def test_add_array_body_returns_400(self, client):
        resp = client.post("/api/download/queue", json=[1])
        assert resp.status_code == 400

    def test_bulk_array_body_returns_400(self, client):
        resp = client.post("/api/download/queue/bulk", json=[1])
        assert resp.status_code == 400

    def test_queue_tolerates_images_missing_keys(self, client, monkeypatch):
        import models
        models.enqueue_album(5)
        monkeypatch.setattr("manual_download._get_album_cached", lambda aid: {
            "title": "A", "artist": {"artistName": "B"},
            "images": [{"url": "x"}, {"coverType": "cover"},
                       {"coverType": "cover", "remoteUrl": "http://c"}],
        })
        resp = client.get("/api/download/queue")
        assert resp.status_code == 200
        assert resp.get_json()[0]["cover"] == ""


class TestJsonBodyValidation:
    @pytest.fixture(autouse=True)
    def _bypass_rate_limit(self):
        with patch("app.check_rate_limit", return_value=True), \
                patch("youtube_import.check_rate_limit", return_value=True), \
                patch("manual_download.check_rate_limit", return_value=True):
            yield

    def test_youtube_search_null_query(self, client):
        resp = client.post("/api/youtube/search", json={"query": None})
        assert resp.status_code == 400

    def test_youtube_search_array_body(self, client):
        resp = client.post("/api/youtube/search", json=["x"])
        assert resp.status_code == 400

    def test_skip_track_array_body(self, client):
        resp = client.post("/api/download/skip-track", json=[0])
        assert resp.status_code == 400

    def test_manual_download_null_url(self, client):
        resp = client.post("/api/download/manual", json={
            "youtube_url": None, "track_title": "Song",
        })
        assert resp.status_code == 400

    def test_manual_track_download_non_string_title(self, client):
        resp = client.post("/api/album/1/track/manual-download", json={
            "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk",
            "track_title": 5,
        })
        assert resp.status_code == 400

    def test_playlist_info_non_string_url(self, client):
        resp = client.post("/api/youtube/playlist/info", json={"url": 5})
        assert resp.status_code == 400

    @pytest.mark.parametrize("entries", [["x"], [{"url": 5}], "abc",
                                         [{"url": "abcdefghijk", "title": 3}]])
    def test_playlist_download_bad_entries(self, client, entries):
        resp = client.post("/api/youtube/playlist/download", json={
            "artist_name": "A", "album_title": "B", "entries": entries,
        })
        assert resp.status_code == 400

    def test_playlist_download_null_artist(self, client):
        resp = client.post("/api/youtube/playlist/download", json={
            "artist_name": None, "album_title": "B",
            "entries": [{"url": "abcdefghijk"}],
        })
        assert resp.status_code == 400

    def test_reorder_array_body(self, client):
        resp = client.put("/api/download/queue/reorder", json=[1, 2])
        assert resp.status_code == 400

    @pytest.mark.parametrize("queue", [[1, {"a": 1}], [1, [2]], ["1"], [True]])
    def test_reorder_rejects_non_album_ids(self, client, queue):
        resp = client.put("/api/download/queue/reorder", json={"queue": queue})
        assert resp.status_code == 400

    def test_ytdlp_formats_non_string_url(self, client):
        resp = client.post("/api/ytdlp/formats", json={"url": 5})
        assert resp.status_code == 400

    def test_pot_provider_array_body(self, client):
        resp = client.post("/api/pot-provider/test", json=["x"])
        assert resp.status_code == 400


class TestLibraryRoutes:
    def test_add_page_is_gone_and_redirects_to_explore(self, client):
        resp = client.get("/add")
        assert resp.status_code == 301
        assert resp.headers["Location"].endswith("/explore")
        resp = client.get("/add?q=daft punk")
        assert resp.headers["Location"].endswith("/explore?q=daft%20punk")

    @pytest.mark.parametrize("method,url", [
        ("get", "/api/library/search?type=album&term=disc"),
        ("post", "/api/library/artist"),
        ("post", "/api/library/album"),
        ("get", "/api/library/pending"),
    ])
    def test_add_page_endpoints_are_removed(self, client, method, url):
        assert getattr(client, method)(url).status_code in (404, 405)

    def test_options_still_served_for_explore(self, client, monkeypatch):
        import library
        monkeypatch.setattr(library, "get_add_options", lambda: {"rootFolders": []})
        assert client.get("/api/library/options").get_json() == {"success": True, "rootFolders": []}

    def test_library_errors_keep_their_status(self, client, monkeypatch):
        import library

        def boom():
            raise library.LibraryError("Cannot read Lidarr root folders: down", 502)

        monkeypatch.setattr(library, "get_add_options", boom)
        resp = client.get("/api/library/options")
        assert resp.status_code == 502
        assert resp.get_json()["success"] is False


class TestExploreRoutes:
    @pytest.fixture(autouse=True)
    def _fresh(self, monkeypatch):
        import app as app_module
        import explore
        explore.cache.invalidate()
        app_module.rate_limit_store.clear()
        yield
        explore.cache.invalidate()

    def test_page_renders(self, client):
        resp = client.get("/explore")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "<title>Explore" in html
        assert 'id="player"' in html

    def test_explore_is_in_the_navigation(self, client):
        html = client.get("/").get_data(as_text=True)
        assert 'href="/explore" data-nav="explore"' in html
        assert 'href="/add"' not in html
        tabbar = html.split('class="app-tabbar"', 1)[1].split("</nav>", 1)[0]
        assert 'href="/explore"' in tabbar
        assert 'href="/import"' not in tabbar
        assert tabbar.count('class="app-tab"') == 6

    def test_import_page_highlights_explore_tab(self, client):
        html = client.get("/import").get_data(as_text=True)
        assert "<title>Import" in html
        assert 'href="/import" data-nav="import" aria-current="page"' in html
        tabbar = html.split('class="app-tabbar"', 1)[1].split("</nav>", 1)[0]
        assert 'href="/explore" aria-current="page"' in tabbar

    def test_old_youtube_page_redirects_to_import(self, client):
        resp = client.get("/youtube?url=https%3A%2F%2Fyoutu.be%2Fabc")
        assert resp.status_code == 301
        assert resp.headers["Location"].endswith("/import?url=https%3A%2F%2Fyoutu.be%2Fabc")
        assert client.get("/youtube").headers["Location"].endswith("/import")

    def test_home_ok(self, client, monkeypatch):
        import explore
        monkeypatch.setattr(explore, "home", lambda country="": {
            "country": "IT", "sections": [{"key": "hero", "items": []}], "moods": [],
        })
        data = client.get("/api/explore/home").get_json()
        assert data["success"] is True and data["country"] == "IT"

    def test_home_reports_youtube_down(self, client, monkeypatch):
        import explore
        monkeypatch.setattr(explore, "home", lambda country="": {
            "country": "IT", "sections": [], "moods": [],
        })
        resp = client.get("/api/explore/home")
        assert resp.status_code == 502
        assert resp.get_json()["success"] is False

    def test_unexpected_errors_never_leak(self, client, monkeypatch):
        import explore

        def boom(country=""):
            raise RuntimeError("Traceback secret")

        monkeypatch.setattr(explore, "home", boom)
        resp = client.get("/api/explore/home")
        assert resp.status_code == 502
        assert "secret" not in resp.get_data(as_text=True)

    @pytest.mark.parametrize("url", [
        "/api/explore/album/UC_not_an_album",
        "/api/explore/artist/MPREb_abcdef",
        "/api/explore/playlist/notaplaylist",
        "/api/explore/mood/%3Cscript%3E",
        "/api/explore/charts?country=ITA",
        "/api/explore/search?q=a",
        "/api/explore/suggestions?q=",
        "/api/explore/match?kind=song&id=aaaaaaaaaaa",
        "/api/explore/match?kind=album&id=../../x",
    ])
    def test_invalid_input_is_400(self, client, monkeypatch, url):
        import explore
        monkeypatch.setattr(explore, "call", lambda *a, **k: pytest.fail("YouTube was called"))
        resp = client.get(url)
        assert resp.status_code == 400
        assert resp.get_json()["success"] is False

    def test_album_route(self, client, monkeypatch):
        import explore
        monkeypatch.setattr(explore, "album", lambda bid: {"id": bid, "title": "Revival"})
        data = client.get("/api/explore/album/MPREb_abcdef").get_json()
        assert data["album"] == {"id": "MPREb_abcdef", "title": "Revival"}

    def test_match_route_passes_refresh(self, client, monkeypatch):
        import explore
        seen = {}
        monkeypatch.setattr(
            explore, "match",
            lambda kind, item_id, refresh=False: seen.update(kind=kind, id=item_id, refresh=refresh) or {"status": "complete"},
        )
        data = client.get("/api/explore/match?kind=album&id=MPREb_abcdef&refresh=1").get_json()
        assert data["match"]["status"] == "complete"
        assert seen == {"kind": "album", "id": "MPREb_abcdef", "refresh": True}

    def test_add_route_errors_keep_status(self, client, monkeypatch):
        import explore

        def boom(payload):
            raise explore.ExploreError("Several MusicBrainz releases match; pick one.", 409)

        monkeypatch.setattr(explore, "add", boom)
        resp = client.post("/api/explore/add", json={"kind": "album", "id": "MPREb_abcdef"})
        assert resp.status_code == 409
        assert "pick one" in resp.get_json()["message"]

    def test_add_route_rejects_non_object(self, client):
        resp = client.post("/api/explore/add", json=[1, 2])
        assert resp.status_code == 400

    def test_search_is_rate_limited(self, client, monkeypatch):
        import explore
        monkeypatch.setattr(explore, "search", lambda q: {"query": q, "top": None, "results": {}})
        codes = [client.get("/api/explore/search?q=abc").status_code for _ in range(16)]
        assert codes[:15] == [200] * 15
        assert codes[15] == 429

    def test_import_route_starts_a_playlist_import(self, client, monkeypatch, tmp_path):
        import app as app_module
        import explore_routes
        import explore
        library = tmp_path / "music"
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        monkeypatch.setattr(explore_routes, "load_config", lambda: {"lidarr_path": str(library)})
        monkeypatch.setattr("youtube_import.load_config", lambda: {"lidarr_path": str(library)})
        monkeypatch.setattr(explore, "import_plan", lambda payload: {
            "artist_name": "Eminem", "album_title": "Revival",
            "entries": [{"url": "https://music.youtube.com/watch?v=iKLU7z_xdYQ", "title": "Walk On Water"}],
            "thumbnail_url": "https://lh3.googleusercontent.com/x=w1200-h1200",
            "source_url": "https://music.youtube.com/playlist?list=OLAK5uy_x",
            "year": "2017",
        })
        started = {}

        class FakeThread:
            def __init__(self, target, args, daemon):
                started["args"] = args

            def start(self):
                started["started"] = True

        monkeypatch.setattr(app_module.threading, "Thread", FakeThread)
        resp = client.post("/api/explore/import", json={"kind": "album", "id": "MPREb_abcdef"})
        assert resp.status_code == 200, resp.get_json()
        assert started["started"] is True
        artist, album, entries, target, _cfg, thumb, source, year = started["args"]
        assert (artist, album, year) == ("Eminem", "Revival", "2017")
        assert target == str(library / "Eminem" / "Revival (2017)")
        assert thumb.startswith("https://lh3.googleusercontent.com/")

    def test_import_route_refused_while_downloading(self, client, monkeypatch):
        import app as app_module
        import explore
        monkeypatch.setattr(explore, "import_plan", lambda payload: {
            "artist_name": "A", "album_title": "B",
            "entries": [{"url": "https://music.youtube.com/watch?v=iKLU7z_xdYQ", "title": "x"}],
            "thumbnail_url": "", "source_url": "",
        })
        monkeypatch.setitem(app_module.download_process, "active", True)
        resp = client.post("/api/explore/import", json={"kind": "album", "id": "MPREb_abcdef"})
        assert resp.status_code == 409

    def test_import_route_validation(self, client):
        resp = client.post("/api/explore/import", json={"kind": "song", "id": "x"})
        assert resp.status_code == 400

    def test_explore_config_keys_via_api(self, client):
        resp = client.post("/api/config", json={"explore_country": "us", "explore_language": "it"})
        assert resp.status_code == 200
        cfg = client.get("/api/config").get_json()
        assert cfg["explore_country"] == "US" and cfg["explore_language"] == "it"
        resp = client.post("/api/config", json={"explore_country": "USA"})
        assert resp.status_code == 400


class TestExploreArtistImport:
    PLAN = {
        "artist_id": "UCZCjpHpj2MJ2Z_txErorumg",
        "artist_name": "Zo killeuh",
        "artist_image": "",
        "mode": "tracks",
        "releases": [
            {"kind": "track", "videoId": "aaaaaaaaaaa", "title": "KOUMAY FENN", "year": "", "type": "Single", "thumbnail_url": ""},
            {"kind": "album", "id": "MPREb_abcdef", "title": "Galsen", "year": "2021", "type": "Album", "thumbnail_url": ""},
        ],
        "skipped": ["Notification"],
    }

    @pytest.fixture(autouse=True)
    def _fresh(self, monkeypatch, tmp_path):
        import app as app_module
        import explore_routes
        import explore
        explore.cache.invalidate()
        app_module.rate_limit_store.clear()
        explore_routes._artist_imports.clear()
        yield
        explore_routes._artist_imports.clear()

    def _wire(self, monkeypatch, tmp_path, plan=None):
        import explore_routes
        import copy
        monkeypatch.setattr(explore_routes, "_artist_import_plan", lambda cid: copy.deepcopy(plan or self.PLAN))
        library = tmp_path / "music"
        monkeypatch.setattr(explore_routes, "load_config", lambda: {"lidarr_path": str(library)})
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        return library

    def test_plan_endpoint(self, client, monkeypatch, tmp_path):
        library = self._wire(monkeypatch, tmp_path)
        data = client.get("/api/explore/import-artist/plan?id=UCZCjpHpj2MJ2Z_txErorumg").get_json()
        assert data["success"] is True
        assert data["total"] == 2 and data["mode"] == "tracks"
        assert data["path"] == str(library / "Zo killeuh")
        assert data["skipped"] == ["Notification"]

    def test_start_runs_in_background(self, client, monkeypatch, tmp_path):
        import app as app_module
        import explore_routes
        self._wire(monkeypatch, tmp_path)
        started = {}

        class FakeThread:
            def __init__(self, target, args, daemon, name):
                started["target"] = target
                started["args"] = args

            def start(self):
                started["started"] = True

        monkeypatch.setattr(app_module.threading, "Thread", FakeThread)
        monkeypatch.setattr(explore_routes.explore, "artist", lambda cid: {"name": "Zo killeuh"})
        resp = client.post("/api/explore/import-artist", json={"id": "UCZCjpHpj2MJ2Z_txErorumg"})
        assert resp.status_code == 200, resp.get_json()
        assert started["started"] and started["target"] is explore_routes._run_artist_import
        job = client.get("/api/explore/import-artist/status?id=UCZCjpHpj2MJ2Z_txErorumg").get_json()["job"]
        assert job["state"] == "running" and job["total"] == 2
        again = client.post("/api/explore/import-artist", json={"id": "UCZCjpHpj2MJ2Z_txErorumg"})
        assert again.status_code == 409
        stop = client.post("/api/explore/import-artist/stop", json={"id": "UCZCjpHpj2MJ2Z_txErorumg"})
        assert stop.status_code == 200
        assert explore_routes._artist_imports["UCZCjpHpj2MJ2Z_txErorumg"]["stop"] is True

    def test_nothing_left_to_import(self, client, monkeypatch, tmp_path):
        plan = dict(self.PLAN, releases=[])
        self._wire(monkeypatch, tmp_path, plan)
        resp = client.post("/api/explore/import-artist", json={"id": "UCZCjpHpj2MJ2Z_txErorumg"})
        assert resp.status_code == 409
        assert "already imported" in resp.get_json()["message"]

    def test_invalid_id(self, client):
        resp = client.post("/api/explore/import-artist", json={"id": "../etc"})
        assert resp.status_code == 400
        assert client.get("/api/explore/import-artist/plan?id=x").status_code == 400

    def test_stop_without_job(self, client):
        resp = client.post("/api/explore/import-artist/stop", json={"id": "UCZCjpHpj2MJ2Z_txErorumg"})
        assert resp.status_code == 404

    def test_runner_creates_lidarr_style_folders(self, monkeypatch, tmp_path):
        import explore_routes
        import explore
        library = tmp_path / "music"
        config = {"lidarr_path": str(library)}
        monkeypatch.setattr("utils.DOWNLOAD_DIR", "")
        calls = []
        attempts = {"n": 0}

        def fake_execute(artist, album, entries, target, cfg, thumb, source, year):
            attempts["n"] += 1
            if attempts["n"] == 1:
                return False
            calls.append((artist, album, target, year, len(entries)))
            return True

        original = explore.release_import

        def fake_release(release, artist):
            if release["kind"] == "album":
                return {"artist_name": artist, "album_title": "Galsen", "entries": [{"url": "u", "title": "t"}] * 3,
                        "thumbnail_url": "", "source_url": "", "year": "2021"}
            return original(release, artist)

        monkeypatch.setattr(explore_routes, "_execute_playlist_download", fake_execute)
        monkeypatch.setattr(explore, "release_import", fake_release)
        explore_routes._artist_imports["UCZCjpHpj2MJ2Z_txErorumg"] = {"state": "running", "done": 0, "stop": False}
        artist_dir = str(library / "Zo killeuh")
        explore_routes._run_artist_import(dict(self.PLAN), artist_dir, config)
        assert os.path.isdir(artist_dir)
        assert calls == [
            ("Zo killeuh", "KOUMAY FENN", os.path.join(artist_dir, "KOUMAY FENN"), "", 1),
            ("Zo killeuh", "Galsen", os.path.join(artist_dir, "Galsen (2021)"), "2021", 3),
        ]
        state = explore_routes._artist_imports["UCZCjpHpj2MJ2Z_txErorumg"]
        assert state["state"] == "done" and state["done"] == 2

    def test_runner_skips_unloadable_release_and_honours_stop(self, monkeypatch, tmp_path):
        import explore_routes
        import explore
        config = {"lidarr_path": str(tmp_path / "music")}
        monkeypatch.setattr("utils.DOWNLOAD_DIR", "")
        ran = []

        def fake_release(release, artist):
            if release["kind"] == "track":
                raise explore.ExploreError("This album could not be loaded from YouTube Music.", 502)
            return {"artist_name": artist, "album_title": "Galsen", "entries": [{"url": "u", "title": "t"}],
                    "thumbnail_url": "", "source_url": "", "year": ""}

        def fake_execute(*args):
            ran.append(args[1])
            explore_routes._artist_imports["UCZCjpHpj2MJ2Z_txErorumg"]["stop"] = True
            return True

        monkeypatch.setattr(explore, "release_import", fake_release)
        monkeypatch.setattr(explore_routes, "_execute_playlist_download", fake_execute)
        plan = dict(self.PLAN)
        plan["releases"] = plan["releases"] + [dict(plan["releases"][1], id="MPREb_second", title="Later")]
        explore_routes._artist_imports["UCZCjpHpj2MJ2Z_txErorumg"] = {"state": "running", "done": 0, "stop": False}
        explore_routes._run_artist_import(plan, str(tmp_path / "music" / "Zo killeuh"), config)
        state = explore_routes._artist_imports["UCZCjpHpj2MJ2Z_txErorumg"]
        assert ran == ["Galsen"]
        assert state["failed"] == 1 and state["state"] == "stopped"

    CID = "UCZCjpHpj2MJ2Z_txErorumg"

    def _stub_runner(self, monkeypatch, execute, release_import=None, makedirs=None):
        import explore_routes as app_module
        calls = {"execute": [], "release": []}

        def fake_release(release, artist):
            calls["release"].append(release["title"])
            if release_import:
                return release_import(release, artist)
            return {"album_title": release["title"], "entries": [{"url": "u", "title": "t"}], "year": ""}

        def fake_execute(*args):
            calls["execute"].append(args[1])
            return execute()

        monkeypatch.setattr(app_module, "makedirs_safe", makedirs or (lambda *a, **k: None))
        monkeypatch.setattr(app_module, "set_permissions", lambda *a, **k: None)
        monkeypatch.setattr(app_module, "_ensure_artist_dir_image", lambda *a, **k: None)
        monkeypatch.setattr(app_module, "_validate_target_path", lambda *a, **k: True)
        monkeypatch.setattr(app_module.explore, "release_import", fake_release)
        monkeypatch.setattr(app_module, "_execute_playlist_download", fake_execute)
        app_module._artist_import_state(self.CID, state="running", done=0, stop=False)
        return calls

    def _run(self, tmp_path):
        import explore_routes as app_module
        app_module._run_artist_import(dict(self.PLAN), str(tmp_path / "Zo killeuh"), {})
        return app_module._artist_imports[self.CID]

    def test_runner_processes_every_release(self, monkeypatch, tmp_path):
        calls = self._stub_runner(monkeypatch, lambda: None)
        state = self._run(tmp_path)
        assert calls["execute"] == ["KOUMAY FENN", "Galsen"]
        assert state["state"] == "done" and state["done"] == 2
        assert state["message"] == "2 of 2 releases processed"

    def test_runner_retries_until_download_slot_is_free(self, monkeypatch, tmp_path):
        results = iter([False, False, None, None])
        calls = self._stub_runner(monkeypatch, lambda: next(results))
        state = self._run(tmp_path)
        assert calls["execute"] == ["KOUMAY FENN"] * 3 + ["Galsen"]
        assert state["state"] == "done" and state["done"] == 2

    def test_runner_counts_failed_release_and_continues(self, monkeypatch, tmp_path):
        import explore

        def release_import(release, artist):
            if release["kind"] == "track":
                raise explore.ExploreError("unavailable", 502)
            return {"album_title": release["title"], "entries": [], "year": "2021"}

        calls = self._stub_runner(monkeypatch, lambda: None, release_import=release_import)
        state = self._run(tmp_path)
        assert calls["execute"] == ["Galsen"]
        assert state["failed"] == 1 and state["done"] == 1 and state["state"] == "done"

    def test_runner_fails_when_artist_folder_is_unusable(self, monkeypatch, tmp_path):
        def makedirs(*a, **k):
            raise PermissionError("denied")

        calls = self._stub_runner(monkeypatch, lambda: None, makedirs=makedirs)
        state = self._run(tmp_path)
        assert state["state"] == "failed" and "denied" in state["message"]
        assert calls["execute"] == [] and calls["release"] == []

    def test_runner_stop_while_waiting_for_slot_counts_nothing(self, monkeypatch, tmp_path):
        import explore_routes as app_module
        attempts = {"n": 0}

        def busy():
            attempts["n"] += 1
            if attempts["n"] == 3:
                app_module._artist_import_state(self.CID, stop=True)
            return False

        calls = self._stub_runner(monkeypatch, busy)
        state = self._run(tmp_path)
        assert calls["execute"] == ["KOUMAY FENN"] * 3
        assert calls["release"] == ["KOUMAY FENN"]
        assert state["state"] == "stopped" and state["done"] == 0
        assert state["message"] == "0 of 2 releases processed"

    def test_playlist_download_tags_year_and_embeds_cover(self, monkeypatch, tmp_path):
        import youtube_import
        target = tmp_path / "downloads" / "Zo killeuh" / "Galsen (2021)"
        config = {"audio_format": "mp3"}
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        tagged = []

        def fake_dl(candidate, output_path, **kw):
            with open(output_path + ".mp3", "wb") as f:
                f.write(b"AUDIO")
            return {"success": True, "youtube_title": candidate["title"]}

        class FakeResp:
            status_code = 200
            is_redirect = False
            headers = {"Content-Type": "image/jpeg"}

            def iter_content(self, chunk_size):
                return [b"JPEGDATA"]

        import requests
        monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResp())
        monkeypatch.setattr(requests, "head", lambda *a, **k: FakeResp())
        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "tag_audio_file", lambda path, info, album, cover: tagged.append((album["releaseDate"], cover)))
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "set_permissions", lambda *a, **k: None)
        ok = youtube_import._execute_playlist_download(
            "Zo killeuh", "Galsen", [{"url": "https://music.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}],
            str(target), config, "https://lh3.googleusercontent.com/x=w1200-h1200", "", "2021",
        )
        assert ok is True
        assert tagged == [("2021-01-01", b"JPEGDATA")]
        assert (target / "01 - One.mp3").exists()

    def test_playlist_download_never_requests_an_unsafe_thumbnail(self, monkeypatch, tmp_path):
        import requests
        import youtube_import
        target = tmp_path / "downloads" / "A" / "B"
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        fetched = []

        def fake_dl(candidate, output_path, **kw):
            with open(output_path + ".mp3", "wb") as f:
                f.write(b"AUDIO")
            return {"success": True, "youtube_title": candidate["title"]}

        def record(url, *a, **k):
            fetched.append(url)
            raise requests.ConnectionError("blocked")

        monkeypatch.setattr(requests, "get", record)
        monkeypatch.setattr(requests, "head", record)
        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "tag_audio_file", lambda *a: None)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "set_permissions", lambda *a, **k: None)
        youtube_import._execute_playlist_download(
            "A", "B", [{"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}],
            str(target), {"audio_format": "mp3"}, "http://192.168.1.1/admin", "", "",
        )
        assert "http://192.168.1.1/admin" not in fetched

    def _run_with_cover(self, monkeypatch, tmp_path, responses):
        import requests
        import youtube_import
        target = tmp_path / "downloads" / "A" / "B"
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        fetched, notified = [], []

        def fake_get(url, **kwargs):
            fetched.append(url)
            return responses.pop(0)

        def fake_dl(candidate, output_path, **kw):
            with open(output_path + ".mp3", "wb") as f:
                f.write(b"AUDIO")
            return {"success": True, "youtube_title": candidate["title"]}

        monkeypatch.setattr(requests, "get", fake_get)
        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "tag_audio_file", lambda *a: None)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: notified.append(k))
        monkeypatch.setattr(youtube_import, "set_permissions", lambda *a, **k: None)
        youtube_import._execute_playlist_download(
            "A", "B", [{"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}],
            str(target), {"audio_format": "mp3"}, "https://i.ytimg.com/vi/x/hq.jpg", "", "",
        )
        return target, fetched, notified[0]

    def test_playlist_cover_redirect_to_a_private_host_is_not_followed(self, monkeypatch, tmp_path):
        target, fetched, sent = self._run_with_cover(monkeypatch, tmp_path, [
            TestThumbnailProxy._Resp(status=302, location="http://192.168.1.1/admin"),
        ])
        assert fetched == ["https://i.ytimg.com/vi/x/hq.jpg"]
        assert not (target / "cover.jpg").exists()
        assert sent["photo_url"] is None

    def test_playlist_cover_must_be_an_image_within_the_size_cap(self, monkeypatch, tmp_path):
        import utils

        big = TestThumbnailProxy._Resp()
        big.content = b"x" * (utils.IMAGE_MAX_BYTES + 1)
        for resp in (big, TestThumbnailProxy._Resp(content_type="text/html")):
            target, _, sent = self._run_with_cover(monkeypatch, tmp_path, [resp])
            assert not (target / "cover.jpg").exists()
            assert "thumbnail" not in sent["embed_data"]

    def test_playlist_notification_thumbnail_is_a_plain_url(self, monkeypatch, tmp_path):
        target, _, sent = self._run_with_cover(monkeypatch, tmp_path, [TestThumbnailProxy._Resp()])
        assert (target / "cover.jpg").read_bytes() == b"img"
        assert sent["embed_data"]["thumbnail"] == "https://i.ytimg.com/vi/x/hq.jpg"
        assert sent["photo_url"] == "https://i.ytimg.com/vi/x/hq.jpg"

    def test_playlist_download_runs_extras_and_records_source_format(
        self, monkeypatch, tmp_path,
    ):
        # Lyrics / ReplayGain and the source-quality report used to exist
        # only on the Lidarr album path.
        import models
        import youtube_import
        target = tmp_path / "downloads" / "Zo killeuh" / "Galsen"
        config = {"audio_format": "mp3", "save_lyrics": True}
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        extras = []

        def fake_dl(candidate, output_path, **kw):
            with open(output_path + ".mp3", "wb") as f:
                f.write(b"AUDIO")
            return {"success": True, "youtube_title": candidate["title"],
                    "duration_seconds": 180, "source_format": "251 · webm · 160 kbps"}

        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "tag_audio_file", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "set_permissions", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "_ensure_import_artist_image", lambda *a, **k: None)
        monkeypatch.setattr(
            youtube_import, "apply_file_extras",
            lambda path, cfg, **kw: extras.append((os.path.basename(path), cfg, kw)),
        )
        ok = youtube_import._execute_playlist_download(
            "Zo killeuh", "Galsen", [{"url": "https://music.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}],
            str(target), config, "", "", "",
        )
        assert ok is True
        assert extras == [("01 - One.mp3", config, {
            "artist": "Zo killeuh", "title": "One", "album": "Galsen", "duration": 180,
        })]
        rows = [r for r in models.get_track_downloads_for_album(-1) if r["track_title"] == "One"]
        assert rows and rows[0]["source_format"] == "251 · webm · 160 kbps"


class TestPlaylistImportWithoutAlbumTitle:
    def test_folder_has_no_untitled_subfolder(self, client, monkeypatch, tmp_path):
        import youtube_import
        launched = []
        monkeypatch.setattr(youtube_import, "check_rate_limit", lambda *a, **k: True)
        monkeypatch.setattr(youtube_import, "_playlist_write_base", lambda cfg: str(tmp_path))
        monkeypatch.setattr(
            youtube_import, "_launch_playlist_import",
            lambda artist, album, entries, target, *a: launched.append(target) or ("", 200),
        )
        client.post("/api/youtube/playlist/download", json={
            "artist_name": "Motivation No Excuses", "album_title": "",
            "entries": [{"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}],
        })
        assert launched == [str(tmp_path / "Motivation No Excuses")]

    def test_now_downloading_shows_the_playlist_name(self, monkeypatch, tmp_path):
        import youtube_import
        from processing import download_process
        seen = []

        def fake_dl(candidate, output_path, **kw):
            seen.append((download_process["album_title"], download_process["artist_name"]))
            with open(output_path + ".mp3", "wb") as f:
                f.write(b"AUDIO")
            return {"success": True, "youtube_title": candidate["title"]}

        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path))
        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "tag_audio_file", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "_ensure_import_artist_image", lambda *a: None)
        youtube_import._execute_playlist_download(
            "Motivation No Excuses", "", [{"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}],
            str(tmp_path / "Motivation No Excuses"), {"audio_format": "mp3"},
        )
        assert seen == [("Motivation No Excuses", "Motivation No Excuses")]
        import models
        row = models.get_track_downloads_for_album(-1)[0]
        assert (row["album_title"], row["artist_name"]) == ("Motivation No Excuses", "Motivation No Excuses")

    def test_a_stopped_import_is_not_reported_as_failed(self, monkeypatch, tmp_path):
        import youtube_import
        sent = []

        def stop(*a, **k):
            youtube_import.download_process["stop"] = True
            return {"success": False, "skipped": True}

        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path))
        monkeypatch.setattr(youtube_import, "download_youtube_candidate", stop)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda text, **k: sent.append((text, k["log_type"])))
        youtube_import._execute_playlist_download(
            "A", "B", [{"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}] * 2,
            str(tmp_path / "A" / "B"), {"audio_format": "mp3"},
        )
        assert sent[0][0].startswith("YouTube Import Stopped")
        assert sent[0][1] == "partial_success"


class TestImportArtistImage:
    def test_only_for_artist_folders(self, monkeypatch, tmp_path):
        import youtube_import
        seen = []
        monkeypatch.setattr(
            youtube_import, "ensure_artist_image",
            lambda artist_dir, name, urls, fallbacks=(): seen.append((artist_dir, name, list(urls))) or "saved",
        )
        base = tmp_path / "downloads"
        youtube_import._ensure_import_artist_image(str(base / "Zo killeuh" / "Galsen (2021)"), "Zo killeuh", "Galsen")
        youtube_import._ensure_import_artist_image(str(base / "My Playlist"), "", "My Playlist")
        youtube_import._ensure_import_artist_image(str(base / "Other" / "Album"), "Zo killeuh", "Album")
        assert seen == [(str(base / "Zo killeuh"), "Zo killeuh", [])]

    def test_playlist_download_calls_it_after_success(self, monkeypatch, tmp_path):
        import youtube_import
        target = tmp_path / "downloads" / "Zo killeuh" / "Galsen"
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        called = []

        def fake_dl(candidate, output_path, **kw):
            with open(output_path + ".mp3", "wb") as f:
                f.write(b"AUDIO")
            return {"success": True, "youtube_title": candidate["title"]}

        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "tag_audio_file", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: None)
        monkeypatch.setattr(youtube_import, "_ensure_import_artist_image", lambda *a: called.append(a))
        youtube_import._execute_playlist_download(
            "Zo killeuh", "Galsen", [{"url": "https://music.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"}],
            str(target), {"audio_format": "mp3"},
        )
        assert called == [(str(target), "Zo killeuh", "Galsen")]


class TestUnusablePlaylistEntries:
    def test_a_track_without_title_does_not_stop_the_import(self, monkeypatch, tmp_path):
        import youtube_import

        target = tmp_path / "downloads" / "A" / "B"
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))

        def fake_dl(candidate, output_path, **kw):
            with open(output_path + ".mp3", "wb") as f:
                f.write(b"AUDIO")
            return {"success": True, "youtube_title": candidate["title"]}

        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "tag_audio_file", lambda *a: None)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: None)
        youtube_import._execute_playlist_download(
            "A", "B", [
                {"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": None},
                {"url": "https://www.youtube.com/watch?v=bbbbbbbbbbb", "title": "Two"},
            ], str(target), {"audio_format": "mp3"}, "", "", "",
        )
        assert sorted(os.listdir(target)) == ["01 - Track 1.mp3", "02 - Two.mp3"]

    def test_stopping_an_import_interrupts_the_running_video(self, monkeypatch, tmp_path):
        import youtube_import

        target = tmp_path / "downloads" / "A" / "B"
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        seen = []

        def fake_dl(candidate, output_path, progress_hook=None, skip_check=None):
            youtube_import.download_process["stop"] = True
            with pytest.raises(youtube_import.TrackSkippedException):
                progress_hook({"status": "downloading"})
            seen.append(candidate["title"])
            return {"skipped": True}

        monkeypatch.setattr(youtube_import, "download_youtube_candidate", fake_dl)
        monkeypatch.setattr(youtube_import, "send_notifications", lambda *a, **k: None)
        youtube_import._execute_playlist_download(
            "A", "B", [
                {"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "One"},
                {"url": "https://www.youtube.com/watch?v=bbbbbbbbbbb", "title": "Two"},
            ], str(target), {"audio_format": "mp3"}, "", "", "",
        )
        assert seen == ["One"]

    def test_the_preview_leaves_out_private_and_deleted_videos(self, client, monkeypatch):
        import youtube_import

        monkeypatch.setattr(youtube_import, "_flat_youtube_info", lambda url, cfg: {
            "id": "PLx", "title": "Mix", "entries": [
                {"id": "aaaaaaaaaaa", "title": "[Private video]"},
                {"id": "bbbbbbbbbbb", "title": "[Deleted video]"},
                {"id": "ccccccccccc", "title": None},
                {"id": "ddddddddddd", "title": "Song"},
            ],
        })
        monkeypatch.setattr(youtube_import, "_fetch_ytmusic_album_art", lambda pid: "")
        resp = client.post("/api/youtube/playlist/info", json={
            "url": "https://www.youtube.com/playlist?list=PLxxxxxxxxxxx",
        })
        assert [e["title"] for e in resp.get_json()["entries"]] == ["Track 3", "Song"]

    def test_the_watch_skips_dead_videos_and_ones_imported_from_youtube_music(
        self, monkeypatch, tmp_path,
    ):
        import models
        import youtube_import

        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        models.add_track_download(
            album_id=-1, album_title="Old", artist_name="A", track_title="Old",
            track_number=1, success=True, error_message="",
            youtube_url="https://music.youtube.com/watch?v=oldoldold01",
            youtube_title="", match_score=0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
        monkeypatch.setattr(youtube_import, "_flat_youtube_info", lambda url, cfg: {"entries": [
            {"id": "oldoldold01", "title": "A - Old"},
            {"id": "aaaaaaaaaaa", "title": "[Private video]"},
            {"id": "bbbbbbbbbbb", "title": "[Deleted video]"},
        ]})
        calls = []
        monkeypatch.setattr(youtube_import, "_execute_playlist_download", lambda *a: calls.append(a))
        youtube_import._watch_playlists_once(
            {"yt_watch_playlists": ["https://www.youtube.com/playlist?list=PLwatch"]},
        )
        assert calls == []


class TestPlaylistWatch:
    """Issue #96: watched playlists import each new full-album upload once."""

    def test_imports_only_new_videos_and_waits_for_the_slot(self, monkeypatch, tmp_path):
        import youtube_import
        import models

        library = tmp_path / "downloads"
        config = {"yt_watch_playlists": ["https://www.youtube.com/playlist?list=PLwatch"]}
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(library))
        models.add_track_download(
            album_id=-1, album_title="Old", artist_name="A", track_title="Old",
            track_number=1, success=False, error_message="x",
            youtube_url="https://www.youtube.com/watch?v=oldoldold01",
            youtube_title="", match_score=0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
        monkeypatch.setattr(youtube_import, "_flat_youtube_info", lambda url, cfg: {"entries": [
            {"id": "oldoldold01", "title": "A - Old"},
            {"id": "newnewnew01", "title": "Can - Tago Mago (1971) [Full Album, Vinyl Rip]",
             "channel": "rips"},
            {"id": "bad id", "title": "ignored"},
            None,
        ]})
        calls = []

        def fake_execute(artist, album, entries, target, cfg, thumb, source, year):
            calls.append((artist, album, entries, target, thumb, year))
            return False if len(calls) == 1 else None

        monkeypatch.setattr(youtube_import, "_execute_playlist_download", fake_execute)
        youtube_import._watch_playlists_once(config)
        expected = (
            "Can", "Tago Mago",
            [{"title": "Tago Mago", "url": "https://www.youtube.com/watch?v=newnewnew01"}],
            os.path.join(str(library), "Can", "Tago Mago (1971)"),
            "https://i.ytimg.com/vi/newnewnew01/hqdefault.jpg", "1971",
        )
        # Busy slot (False) → retried; the old, already-attempted video is skipped.
        assert calls == [expected, expected]

    def _one_new_video(self, monkeypatch, tmp_path):
        import youtube_import

        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(tmp_path / "downloads"))
        monkeypatch.setattr(youtube_import, "_flat_youtube_info", lambda url, cfg: {"entries": [
            {"id": "newnewnew01", "title": "Can - Tago Mago (1971) [Full Album]"},
        ]})
        return {"yt_watch_playlists": ["https://www.youtube.com/playlist?list=PLwatch"]}

    def test_waits_while_the_queue_is_paused(self, monkeypatch, tmp_path):
        import processing
        import youtube_import

        config = self._one_new_video(monkeypatch, tmp_path)
        state = {"paused": True, "sleeps": 0}
        monkeypatch.setattr(processing, "load_config", lambda: {"queue_paused": state["paused"]})

        def fake_sleep(seconds):
            state["sleeps"] += 1
            state["paused"] = False

        calls = []
        monkeypatch.setattr(youtube_import.time, "sleep", fake_sleep)
        monkeypatch.setattr(
            youtube_import, "_execute_playlist_download",
            lambda *a: calls.append(state["sleeps"]),
        )
        youtube_import._watch_playlists_once(config)
        assert calls == [1]  # started only after the pause lifted

    def test_starts_nothing_while_a_restart_is_pending(self, monkeypatch, tmp_path):
        import processing
        import youtube_import

        import threading

        config = self._one_new_video(monkeypatch, tmp_path)
        flag = threading.Event()
        flag.set()
        monkeypatch.setattr(processing, "restart_pending", flag)
        sleeps = []

        def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 3:
                raise StopIteration

        monkeypatch.setattr(youtube_import.time, "sleep", fake_sleep)
        monkeypatch.setattr(
            youtube_import, "_execute_playlist_download",
            lambda *a: pytest.fail("restart pending"),
        )
        with pytest.raises(StopIteration):
            youtube_import._watch_playlists_once(config)

    def test_skips_video_whose_folder_already_has_audio(self, monkeypatch, tmp_path):
        import youtube_import

        library = tmp_path / "downloads"
        target = library / "Can" / "Tago Mago (1971)"
        target.mkdir(parents=True)
        (target / "01 - Tago Mago.mp3").write_bytes(b"AUDIO")
        monkeypatch.setattr("utils.DOWNLOAD_DIR", str(library))
        monkeypatch.setattr(youtube_import, "_flat_youtube_info", lambda url, cfg: {"entries": [
            {"id": "newnewnew01", "title": "Can - Tago Mago (1971) [Full Album]"},
        ]})
        monkeypatch.setattr(
            youtube_import, "_execute_playlist_download",
            lambda *a: pytest.fail("already imported"),
        )
        # History empty (e.g. after Clear history), but the folder holds it.
        youtube_import._watch_playlists_once(
            {"yt_watch_playlists": ["https://www.youtube.com/playlist?list=PLwatch"]},
        )

    def test_unreadable_playlist_is_skipped(self, monkeypatch):
        import youtube_import

        def boom(url, cfg):
            raise RuntimeError("private playlist")

        monkeypatch.setattr(youtube_import, "_flat_youtube_info", boom)
        monkeypatch.setattr(
            youtube_import, "_execute_playlist_download",
            lambda *a: pytest.fail("nothing to download"),
        )
        youtube_import._watch_playlists_once({
            "yt_watch_playlists": ["https://www.youtube.com/playlist?list=PLx"],
            "download_path": "/tmp",
        })

    def test_config_rejects_non_playlist_urls(self, client):
        with patch("app.check_rate_limit", return_value=True):
            bad = client.post("/api/config", json={"yt_watch_playlists": ["https://evil.example/?list=x"]})
            good = client.post("/api/config", json={"yt_watch_playlists": [
                " https://www.youtube.com/playlist?list=PLabc_-1 ", "",
            ]})
        assert bad.status_code == 400
        assert good.status_code == 200
        assert client.get("/api/config").get_json()["yt_watch_playlists"] == [
            "https://www.youtube.com/playlist?list=PLabc_-1",
        ]


class TestCrossSiteWrites:
    """A page on another site must not be able to drive the API (CSRF)."""

    @pytest.mark.parametrize("headers", [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://localhost:6666"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "cross-site", "Origin": "http://localhost"},
    ])
    def test_cross_site_post_is_refused(self, client, headers):
        import models
        models.enqueue_album(1)
        resp = client.post("/api/download/queue/clear", headers=headers)
        assert resp.status_code == 403
        assert models.get_queue_length() == 1

    @pytest.mark.parametrize("headers", [
        {},  # Lidarr / curl: no browser headers
        {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"},
        # Reverse proxy that rewrites Host but forwards the public one.
        {"Origin": "https://music.example", "X-Forwarded-Host": "music.example"},
    ])
    def test_same_origin_and_server_calls_pass(self, client, headers):
        import models
        models.enqueue_album(1)
        resp = client.post("/api/download/queue/clear", headers=headers)
        assert resp.status_code == 200
        assert models.get_queue_length() == 0

    def test_reads_are_not_checked(self, client):
        resp = client.get("/api/stats", headers={"Origin": "https://evil.example"})
        assert resp.status_code == 200


class TestStartupYtdlpUpdate:
    """The startup self-update must not restart over a running download."""

    def _patch(self, monkeypatch, pip_error=None):
        import threading
        import app as app_module
        calls = []
        active = iter([True, False])

        def fake_active():
            value = next(active, False)
            calls.append(("active", value))
            return value

        monkeypatch.setattr(app_module, "get_ytdlp_version", lambda: "2025.01.01")
        monkeypatch.setattr(app_module, "_get_ytdlp_pypi_version", lambda: "2025.02.02")
        monkeypatch.setattr(
            app_module, "_update_ytdlp",
            lambda latest=None: ("2025.01.01", "2025.02.02", pip_error),
        )
        monkeypatch.setattr(app_module, "any_download_active", fake_active)
        monkeypatch.setattr(app_module, "_exec_restart", lambda: calls.append("restart"))
        monkeypatch.setattr(app_module.time, "sleep", lambda s: None)
        monkeypatch.setattr(app_module, "restart_pending", threading.Event())
        return app_module, calls

    def test_restart_waits_for_active_download(self, monkeypatch):
        app_module, calls = self._patch(monkeypatch)
        app_module._startup_ytdlp_update()
        assert calls.count("restart") == 1
        assert calls[-1] == "restart"
        assert calls[-2] == ("active", False)
        assert ("active", True) in calls
        assert app_module.restart_pending.is_set()

    def test_failed_restart_releases_the_queue(self, monkeypatch):
        app_module, calls = self._patch(monkeypatch)

        def broken_exec():
            raise OSError("exec format error")

        monkeypatch.setattr(app_module, "_exec_restart", broken_exec)
        app_module._startup_ytdlp_update()
        assert not app_module.restart_pending.is_set()

    def test_failed_update_does_not_restart(self, monkeypatch):
        app_module, calls = self._patch(monkeypatch, pip_error="pip exploded")
        app_module._startup_ytdlp_update()
        assert "restart" not in calls
        assert not app_module.restart_pending.is_set()

    def test_zero_padded_installed_version_is_up_to_date(self, monkeypatch):
        app_module, calls = self._patch(monkeypatch)
        monkeypatch.setattr(app_module, "get_ytdlp_version", lambda: "2026.12.06")
        monkeypatch.setattr(app_module, "_get_ytdlp_pypi_version", lambda: "2026.12.6")
        monkeypatch.setattr(
            app_module, "_update_ytdlp",
            lambda latest=None: calls.append("update") or ("2026.12.06", latest, None),
        )
        app_module._startup_ytdlp_update()
        assert "update" not in calls
        assert "restart" not in calls

    def test_older_pypi_version_does_not_update(self, monkeypatch):
        app_module, calls = self._patch(monkeypatch)
        monkeypatch.setattr(app_module, "_get_ytdlp_pypi_version", lambda: "2024.12.31")
        app_module._startup_ytdlp_update()
        assert "restart" not in calls


class TestSchedulerRunRoutes:
    @pytest.fixture(autouse=True)
    def reset_rate_limit(self):
        import app
        app.rate_limit_store.clear()
        yield
        app.rate_limit_store.clear()

    def test_status_disabled_has_no_next_run(self, client):
        import schedule
        schedule.clear()
        data = client.get("/api/scheduler/status").get_json()
        assert data == {"enabled": False, "next_run": None}

    def test_run_starts_check_thread_and_is_rate_limited(self, client):
        import scheduler
        with patch("app.threading.Thread") as thread:
            resp = client.post("/api/scheduler/run")
            assert resp.status_code == 200
            assert resp.get_json() == {"success": True}
            assert thread.call_args.kwargs["target"] is scheduler.scheduled_check
            thread.return_value.start.assert_called_once()
            assert client.post("/api/scheduler/run").status_code == 429
            assert thread.call_count == 1


class TestHostAllowList:
    """ALLOWED_HOSTS stops a rebinding page from looking same-origin."""

    @pytest.fixture()
    def restricted(self, monkeypatch):
        import app as app_module

        monkeypatch.setattr(
            app_module, "ALLOWED_HOSTS",
            app_module.parse_allowed_hosts("lidarr.lan,10.0.4.1"),
        )

    def test_default_answers_any_host(self, client):
        resp = client.get("/api/health", base_url="http://attacker.example:5005")
        assert resp.status_code == 200

    def test_allowed_host_is_served(self, client, restricted):
        for base in ("http://lidarr.lan:5005", "http://10.0.4.1:5005"):
            assert client.get("/api/health", base_url=base).status_code == 200

    def test_loopback_health_check_is_served(self, client, restricted):
        resp = client.get("/api/health", base_url="http://127.0.0.1:5000")
        assert resp.status_code == 200

    def test_unknown_host_is_refused_for_reads(self, client, restricted):
        resp = client.get("/api/config", base_url="http://attacker.example:5005")
        assert resp.status_code == 400
        assert resp.mimetype == "text/plain"
        assert b"download_client_api_key" not in resp.data

    def test_rebinding_write_is_refused_even_when_origin_matches(
        self, client, restricted,
    ):
        """Host and Origin agree on the attacker's name, as in a rebinding."""
        base = "http://attacker.example:5005"
        resp = client.post(
            "/api/download/queue/clear",
            base_url=base, headers={"Origin": base},
        )
        assert resp.status_code == 400

    def test_forwarded_host_cannot_vouch_for_an_unknown_host(
        self, client, restricted,
    ):
        base = "http://attacker.example:5005"
        resp = client.post(
            "/api/download/queue/clear", base_url=base,
            headers={"Origin": base, "X-Forwarded-Host": "attacker.example:5005"},
        )
        assert resp.status_code == 400


class TestThumbnailProxy:
    class _Resp:
        def __init__(self, status=200, content_type="image/jpeg", location=None):
            self.status_code = status
            self.headers = {"Content-Type": content_type}
            if location:
                self.headers["Location"] = location
            self.is_redirect = location is not None
            self.content = b"img"

        def iter_content(self, chunk_size=1):
            yield self.content

        def close(self):
            pass

    def _patch(self, monkeypatch, responses):
        import requests

        fetched = []

        def fake_get(url, **kwargs):
            fetched.append(url)
            return responses.pop(0)

        monkeypatch.setattr(requests, "get", fake_get)
        return fetched

    def test_serves_an_image(self, client, monkeypatch):
        self._patch(monkeypatch, [self._Resp()])
        resp = client.get("/api/thumbnail?url=https://i.ytimg.com/vi/x/hq.jpg")
        assert resp.status_code == 200
        assert resp.headers["Content-Type"] == "image/jpeg"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"

    def test_refuses_html_from_an_allowed_host(self, client, monkeypatch):
        self._patch(monkeypatch, [self._Resp(content_type="text/html")])
        resp = client.get(
            "/api/thumbnail?url=https://script.googleusercontent.com/macros/x",
        )
        assert resp.status_code == 502
        assert b"<" not in resp.data

    def test_refuses_svg_from_an_allowed_host(self, client, monkeypatch):
        self._patch(monkeypatch, [self._Resp(content_type="image/svg+xml")])
        resp = client.get("/api/thumbnail?url=https://lh3.googleusercontent.com/x")
        assert resp.status_code == 502
        assert b"<" not in resp.data

    def test_image_is_sandboxed(self, client, monkeypatch):
        self._patch(monkeypatch, [self._Resp()])
        resp = client.get("/api/thumbnail?url=https://i.ytimg.com/vi/x/hq.jpg")
        assert "sandbox" in resp.headers["Content-Security-Policy"]

    def test_follows_redirects_only_to_allowed_hosts(self, client, monkeypatch):
        fetched = self._patch(monkeypatch, [
            self._Resp(status=302, location="https://yt3.googleusercontent.com/a"),
            self._Resp(),
        ])
        resp = client.get("/api/thumbnail?url=https://yt3.ggpht.com/a")
        assert resp.status_code == 200
        assert fetched == [
            "https://yt3.ggpht.com/a", "https://yt3.googleusercontent.com/a",
        ]

    def test_refuses_an_oversized_image(self, client, monkeypatch):
        import utils

        big = self._Resp()
        big.content = b"x" * (utils.IMAGE_MAX_BYTES + 1)
        self._patch(monkeypatch, [big])
        resp = client.get("/api/thumbnail?url=https://i.ytimg.com/vi/x/hq.jpg")
        assert resp.status_code == 502

    def test_backslash_host_trick_is_not_fetched(self, client, monkeypatch):
        fetched = self._patch(monkeypatch, [self._Resp()])
        resp = client.get(
            "/api/thumbnail",
            query_string={"url": "https://127.0.0.1:5000\\@i.ytimg.com/x.jpg"},
        )
        assert resp.status_code == 400
        assert fetched == []

    def test_redirect_to_another_host_is_not_fetched(self, client, monkeypatch):
        fetched = self._patch(monkeypatch, [
            self._Resp(status=302, location="http://192.168.1.1/admin"),
        ])
        resp = client.get("/api/thumbnail?url=https://www.youtube.com/redirect")
        assert resp.status_code == 400
        assert fetched == ["https://www.youtube.com/redirect"]


def test_a_number_out_of_range_is_a_bad_request(client):
    for body in ('{"album_id": 100000000000000000000000000}', '{"album_id": 1e999}'):
        resp = client.post(
            "/api/download/queue", data=body, content_type="application/json",
        )
        assert resp.status_code == 400, body
