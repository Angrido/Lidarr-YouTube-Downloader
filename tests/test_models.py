import time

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


# --- Track Downloads ---


def test_add_track_download():
    models.add_track_download(
        album_id=1, album_title="Album1", artist_name="Artist1",
        track_title="Track1", track_number=1, success=True,
        error_message="", youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="Artist1 - Track1", match_score=0.92,
        duration_seconds=240, album_path="/downloads/a",
        lidarr_album_path="/music/a", cover_url="http://cover.jpg",
    )
    tracks = models.get_track_downloads_for_album(1)
    assert len(tracks) == 1
    assert tracks[0]["track_title"] == "Track1"
    assert tracks[0]["youtube_url"] == "https://youtube.com/watch?v=abc"
    assert tracks[0]["success"] == 1


def test_add_track_download_with_acoustid():
    models.add_track_download(
        album_id=1, album_title="Album1", artist_name="Artist1",
        track_title="Track1", track_number=1, success=True,
        error_message="", youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="Artist1 - Track1", match_score=0.92,
        duration_seconds=240, album_path="/downloads/a",
        lidarr_album_path="/music/a", cover_url="http://cover.jpg",
        acoustid_fingerprint_id="fp-123",
        acoustid_score=0.95,
        acoustid_recording_id="rec-456",
        acoustid_recording_title="Track One",
    )
    tracks = models.get_track_downloads_for_album(1)
    assert len(tracks) == 1
    assert tracks[0]["acoustid_fingerprint_id"] == "fp-123"
    assert tracks[0]["acoustid_score"] == 0.95
    assert tracks[0]["acoustid_recording_id"] == "rec-456"
    assert tracks[0]["acoustid_recording_title"] == "Track One"


def test_add_track_download_acoustid_defaults():
    models.add_track_download(
        album_id=2, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    tracks = models.get_track_downloads_for_album(2)
    assert tracks[0]["acoustid_fingerprint_id"] == ""
    assert tracks[0]["acoustid_score"] == 0.0
    assert tracks[0]["acoustid_recording_id"] == ""
    assert tracks[0]["acoustid_recording_title"] == ""


def test_get_track_downloads_for_album_ordered_newest_first():
    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    time.sleep(0.01)
    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T2", track_number=2, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    tracks = models.get_track_downloads_for_album(1)
    assert tracks[0]["track_title"] == "T2"


def test_get_album_history_grouped():
    models.add_track_download(
        album_id=1, album_title="Album1", artist_name="Artist1",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="",
        cover_url="http://cover1.jpg",
    )
    models.add_track_download(
        album_id=1, album_title="Album1", artist_name="Artist1",
        track_title="T2", track_number=2, success=False,
        error_message="no match", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="",
        cover_url="http://cover1.jpg",
    )
    result = models.get_album_history(page=1, per_page=50)
    assert result["total"] == 1
    item = result["items"][0]
    assert item["album_id"] == 1
    assert item["success_count"] == 1
    assert item["fail_count"] == 1
    assert item["total_count"] == 2


def test_get_album_history_pagination():
    for i in range(3):
        models.add_track_download(
            album_id=i, album_title=f"Album{i}", artist_name="A",
            track_title="T1", track_number=1, success=True,
            error_message="", youtube_url="", youtube_title="",
            match_score=0.0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
    result = models.get_album_history(page=1, per_page=2)
    assert result["total"] == 3
    assert result["pages"] == 2
    assert len(result["items"]) == 2


def test_get_failed_tracks_for_retry():
    models.add_track_download(
        album_id=1, album_title="A", artist_name="Ar",
        track_title="T1", track_number=1, success=False,
        error_message="no match", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="/dl/a", lidarr_album_path="/music/a",
        cover_url="http://cover.jpg",
    )
    models.add_track_download(
        album_id=1, album_title="A", artist_name="Ar",
        track_title="T2", track_number=2, success=True,
        error_message="", youtube_url="http://yt/1", youtube_title="vid",
        match_score=0.9, duration_seconds=200,
        album_path="/dl/a", lidarr_album_path="/music/a",
        cover_url="http://cover.jpg",
    )
    result = models.get_failed_tracks_for_retry(1)
    assert result["album_id"] == 1
    assert result["album_path"] == "/dl/a"
    assert len(result["failed_tracks"]) == 1
    assert result["failed_tracks"][0]["title"] == "T1"


def test_get_failed_tracks_for_retry_latest_success_hides_old_failure():
    models.add_track_download(
        album_id=1, album_title="A", artist_name="Ar",
        track_title="T1", track_number=1, success=False,
        error_message="no match", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="/dl/a", lidarr_album_path="/music/a",
        cover_url="",
    )
    time.sleep(0.01)
    models.add_track_download(
        album_id=1, album_title="A", artist_name="Ar",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="http://yt/1", youtube_title="vid",
        match_score=0.9, duration_seconds=200,
        album_path="/dl/a", lidarr_album_path="/music/a",
        cover_url="",
    )
    result = models.get_failed_tracks_for_retry(1)
    assert len(result["failed_tracks"]) == 0


def test_get_history_count_today():
    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T2", track_number=2, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    models.add_track_download(
        album_id=2, album_title="B", artist_name="A",
        track_title="T1", track_number=1, success=False,
        error_message="fail", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    assert models.get_history_count_today() == 1


def test_get_history_count_today_uses_the_timestamp_index():
    """/api/stats runs this on every poll: it must not scan the whole table.

    Without statistics SQLite picks the (album_id, success) index and walks all
    of it; the query is pinned to the timestamp index instead.
    """
    import db

    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    conn = db.get_db()
    seen = []
    conn.set_trace_callback(seen.append)
    try:
        assert models.get_history_count_today() == 1
    finally:
        conn.set_trace_callback(None)
    select = next(q for q in seen if "COUNT(DISTINCT album_id)" in q)
    plan = " ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + select))
    assert "idx_track_dl_timestamp" in plan
    assert "idx_track_dl_album_id_success" not in plan


def test_recent_window_album_id_queries_use_the_timestamp_index():
    """The scheduler and every Newznab search run these over a short window."""
    import db

    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="/music/A", cover_url="",
    )
    conn = db.get_db()
    seen = []
    conn.set_trace_callback(seen.append)
    try:
        since = time.time() - 60
        assert models.get_history_album_ids_since(since) == {1}
        assert models.get_recent_library_copy_album_ids(since) == {1}
    finally:
        conn.set_trace_callback(None)
    selects = [q for q in seen if q.startswith("SELECT DISTINCT album_id")]
    assert len(selects) == 2
    for select in selects:
        plan = " ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + select))
        assert "idx_track_dl_timestamp" in plan, select


def test_get_history_album_ids_since():
    now = time.time()
    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    models.add_track_download(
        album_id=2, album_title="B", artist_name="A",
        track_title="T1", track_number=1, success=False,
        error_message="fail", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    result = models.get_history_album_ids_since(now - 10)
    assert result == {1}


def test_clear_history():
    track_download_id = models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    models.flush_candidate_attempts(track_download_id, [{
        "youtube_url": "u", "youtube_title": "t",
        "match_score": 0.0, "duration_seconds": 0,
        "outcome": "accepted",
        "acoustid_matched_id": None, "acoustid_matched_title": None,
        "acoustid_score": None, "expected_recording_id": None,
        "error_message": None, "timestamp": 0,
    }])
    models.clear_history()
    assert models.get_candidate_attempts(track_download_id) == []
    result = models.get_album_history(page=1, per_page=50)
    assert result["total"] == 0


# --- Logs (updated -- no failed_tracks) ---


def test_add_log_no_failed_tracks():
    log_id = models.add_log(
        "download_success", 1, "Album", "Artist", details="ok"
    )
    assert log_id is not None
    result = models.get_logs(page=1, per_page=50)
    assert result["total"] == 1
    item = result["items"][0]
    assert item["type"] == "download_success"
    assert "failed_tracks" not in item


def test_add_log_track_level_id():
    log_id = models.add_log(
        "track_success", 1, "Album", "Artist",
        details="ok", track_number=3,
    )
    assert "_1_3" in log_id


def test_get_logs_filter_by_type():
    models.add_log("download_success", 1, "A", "A", details="ok")
    models.add_log("album_error", 2, "B", "B", details="fail")
    result = models.get_logs(page=1, per_page=50, log_type="album_error")
    assert result["total"] == 1
    assert result["items"][0]["type"] == "album_error"


def test_delete_log():
    models.add_log("download_success", 1, "A", "A")
    log_id = models.get_logs()["items"][0]["id"]
    assert models.delete_log(log_id) is True
    assert models.get_logs()["total"] == 0


def test_delete_log_not_found():
    assert models.delete_log("nonexistent") is False


def test_clear_logs():
    models.add_log("download_success", 1, "A", "A")
    models.clear_logs()
    assert models.get_logs()["total"] == 0


def test_clearing_logs_keeps_the_retry_cooldown():
    # An album that just failed must not be retried by the next scheduler
    # cycle only because the user cleared (or dismissed) its log rows.
    import time
    models.add_log("album_error", 5, "A", "X")
    _add_dl(album_id=5, success=False, error_message="no match")
    models.clear_logs()
    assert 5 in models.get_attempted_album_ids_since(time.time() - 60)
    assert models.get_attempted_album_ids_since(time.time() + 60) == set()


def test_prune_old_records_keeps_what_still_matters():
    import db
    import time
    now = time.time()
    old, new = now - 100 * 86400, now - 86400
    conn = db.get_db()

    def at(table, row_id, ts):
        conn.execute(f"UPDATE {table} SET timestamp = ? WHERE id = ?", (ts, row_id))

    def attempt(dl_id, ts):
        conn.execute(
            "INSERT INTO candidate_attempts (track_download_id, outcome, timestamp)"
            " VALUES (?, 'download_failed', ?)", (dl_id, ts),
        )

    models.add_log("album_error", 1, "A", "X")
    models.add_log("album_error", 1, "A", "X")
    old_log, new_log = [i["id"] for i in models.get_logs()["items"]][:2]
    conn.execute("UPDATE download_logs SET timestamp = ? WHERE id = ?", (old, old_log))
    conn.execute("UPDATE download_logs SET timestamp = ? WHERE id = ?", (new, new_log))
    # Superseded: failed long ago, succeeded since. Prunable.
    superseded = _add_dl(track_title="Fixed", success=False)
    fixed_ok = _add_dl(track_title="Fixed", success=True)
    # Still failing: its failures drive the backoff / max_track_retries.
    still_failing = _add_dl(track_title="Broken", success=False)
    # An old success: playlist watch and artist import skip what it imported.
    old_success = _add_dl(track_title="Kept", success=True)
    at("track_downloads", superseded, old)
    at("track_downloads", fixed_ok, new)
    at("track_downloads", still_failing, old)
    at("track_downloads", old_success, old)
    attempt(superseded, old)
    attempt(still_failing, old)
    attempt(fixed_ok, new)
    conn.commit()

    models.prune_old_records(now - 90 * 86400)

    assert {i["id"] for i in models.get_logs()["items"]} == {new_log}
    ids = {r[0] for r in conn.execute("SELECT id FROM track_downloads")}
    assert ids == {fixed_ok, still_failing, old_success}
    attempts = conn.execute(
        "SELECT track_download_id FROM candidate_attempts"
    ).fetchall()
    assert [r[0] for r in attempts] == [fixed_ok]


def test_get_logs_db_size():
    models.add_log("download_success", 1, "A", "A", details="some text")
    size = models.get_logs_db_size()
    assert size > 0


def test_get_logs_pagination():
    for i in range(3):
        models.add_log("album_error", i, f"A{i}", "Artist")
    page1 = models.get_logs(page=1, per_page=2)
    assert len(page1["items"]) == 2
    assert page1["total"] == 3
    assert page1["pages"] == 2
    page2 = models.get_logs(page=2, per_page=2)
    assert len(page2["items"]) == 1


def test_get_logs_filtered_pagination():
    for i in range(3):
        models.add_log("album_error", i, f"A{i}", "Artist")
    models.add_log("download_success", 99, "B", "Artist")
    page1 = models.get_logs(page=1, per_page=2, log_type="album_error")
    assert len(page1["items"]) == 2
    assert page1["total"] == 3
    page2 = models.get_logs(page=2, per_page=2, log_type="album_error")
    assert len(page2["items"]) == 1


def test_get_banned_urls_pagination():
    for i in range(3):
        models.add_banned_url(
            youtube_url=f"https://youtube.com/watch?v={i:011d}",
            youtube_title=f"V{i}", album_id=i, album_title=f"A{i}",
            artist_name="A", track_title="T", track_number=1,
        )
    page1 = models.get_banned_urls(page=1, per_page=2)
    assert len(page1["items"]) == 2
    assert page1["total"] == 3
    assert page1["pages"] == 2
    page2 = models.get_banned_urls(page=2, per_page=2)
    assert len(page2["items"]) == 1


# --- Queue (unchanged) ---


def test_enqueue_and_get_queue():
    models.enqueue_album(10)
    models.enqueue_album(20)
    queue = models.get_queue()
    assert len(queue) == 2
    assert queue[0]["album_id"] == 10
    assert queue[1]["album_id"] == 20


def test_get_queued_entries_skips_downloading_rows():
    models.enqueue_album(10)
    models.enqueue_album(20, force=True)
    models.enqueue_album(30)
    models.set_queue_status(10, models.QUEUE_STATUS_DOWNLOADING)
    assert models.get_queued_entries() == [(20, True), (30, False)]


def test_enqueue_front_goes_to_the_head():
    models.enqueue_album(10)
    models.enqueue_album(20)
    models.enqueue_album(30, front=True)
    assert [r["album_id"] for r in models.get_queue()] == [30, 10, 20]
    # A dequeue renumbers, and the head placement survives it.
    models.dequeue_album(20)
    models.enqueue_album(40, front=True)
    assert [r["album_id"] for r in models.get_queue()] == [40, 30, 10]


def test_enqueue_duplicate_ignored():
    models.enqueue_album(10)
    models.enqueue_album(10)
    assert len(models.get_queue()) == 1


def test_queue_fingerprint_sees_a_reorder_and_a_status_change():
    for album_id in (1, 2, 3):
        models.enqueue_album(album_id)
    before = models.queue_fingerprint()
    models.reorder_queue([3, 1, 2])
    reordered = models.queue_fingerprint()
    assert reordered != before
    models.set_queue_status(3, models.QUEUE_STATUS_DOWNLOADING)
    assert models.queue_fingerprint() != reordered


def test_dequeue_album():
    models.enqueue_album(10)
    models.enqueue_album(20)
    models.dequeue_album(10)
    queue = models.get_queue()
    assert len(queue) == 1
    assert queue[0]["album_id"] == 20


def test_set_queue_status():
    models.enqueue_album(10)
    models.set_queue_status(10, models.QUEUE_STATUS_DOWNLOADING)
    queue = models.get_queue()
    assert queue[0]["status"] == "downloading"


def test_set_queue_status_invalid():
    models.enqueue_album(10)
    with pytest.raises(ValueError):
        models.set_queue_status(10, "invalid_status")


def test_reset_downloading_to_queued():
    models.enqueue_album(10)
    models.set_queue_status(10, models.QUEUE_STATUS_DOWNLOADING)
    models.reset_downloading_to_queued()
    queue = models.get_queue()
    assert queue[0]["status"] == "queued"


def test_clear_queue():
    models.enqueue_album(10)
    models.clear_queue()
    assert len(models.get_queue()) == 0


def test_clear_queue_keeps_active_album():
    for album_id in (10, 11, 12):
        models.enqueue_album(album_id)
    models.set_queue_status(11, models.QUEUE_STATUS_DOWNLOADING)
    models.clear_queue(include_active=False)
    queue = models.get_queue()
    assert [(r["album_id"], r["status"]) for r in queue] == [
        (11, models.QUEUE_STATUS_DOWNLOADING)
    ]
    assert queue[0]["position"] == 1
    models.clear_queue()
    assert models.get_queue() == []


def test_get_latest_download_album_id_empty():
    assert models.get_latest_download_album_id() is None


def test_get_latest_download_album_id_returns_most_recent():
    models.add_track_download(
        album_id=10, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    time.sleep(0.01)
    models.add_track_download(
        album_id=20, album_title="B", artist_name="B",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    assert models.get_latest_download_album_id() == 20


def test_get_history_album_ids_since_empty():
    result = models.get_history_album_ids_since(time.time() - 10)
    assert result == set()


def test_get_history_album_ids_since_future_timestamp():
    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    result = models.get_history_album_ids_since(time.time() + 3600)
    assert result == set()


# --- Banned URLs ---


def test_add_banned_url():
    models.add_banned_url(
        youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="Wrong Video",
        album_id=1,
        album_title="Album1",
        artist_name="Artist1",
        track_title="Track1",
        track_number=1,
    )
    result = models.get_banned_urls(page=1, per_page=50)
    assert result["total"] == 1
    item = result["items"][0]
    assert item["youtube_url"] == "https://youtube.com/watch?v=abc"
    assert item["track_title"] == "Track1"
    assert item["album_id"] == 1


def test_add_banned_url_duplicate_ignored():
    models.add_banned_url(
        youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="Wrong Video",
        album_id=1, album_title="A", artist_name="A",
        track_title="Track1", track_number=1,
    )
    models.add_banned_url(
        youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="Wrong Video",
        album_id=1, album_title="A", artist_name="A",
        track_title="Track1", track_number=1,
    )
    result = models.get_banned_urls(page=1, per_page=50)
    assert result["total"] == 1


def test_get_banned_urls_for_track():
    models.add_banned_url(
        youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="V1", album_id=1, album_title="A",
        artist_name="A", track_title="Track1", track_number=1,
    )
    models.add_banned_url(
        youtube_url="https://youtube.com/watch?v=def",
        youtube_title="V2", album_id=1, album_title="A",
        artist_name="A", track_title="Track1", track_number=1,
    )
    # Different track - should not appear
    models.add_banned_url(
        youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="V1", album_id=1, album_title="A",
        artist_name="A", track_title="Track2", track_number=2,
    )
    banned = models.get_banned_urls_for_track(1, "Track1")
    assert banned == {
        "https://youtube.com/watch?v=abc",
        "https://youtube.com/watch?v=def",
    }


def test_remove_banned_url():
    models.add_banned_url(
        youtube_url="https://youtube.com/watch?v=abc",
        youtube_title="V1", album_id=1, album_title="A",
        artist_name="A", track_title="Track1", track_number=1,
    )
    result = models.get_banned_urls(page=1, per_page=50)
    ban_id = result["items"][0]["id"]
    assert models.remove_banned_url(ban_id) is True
    assert models.get_banned_urls(page=1, per_page=50)["total"] == 0


def test_remove_banned_url_nonexistent():
    assert models.remove_banned_url(9999) is False


def test_mark_track_deleted():
    models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="https://yt/abc",
        youtube_title="vid", match_score=0.9,
        duration_seconds=200, album_path="/dl/a",
        lidarr_album_path="/music/a", cover_url="",
    )
    tracks = models.get_track_downloads_for_album(1)
    track_id = tracks[0]["id"]
    track_data = models.mark_track_deleted(track_id)
    assert track_data is not None
    assert track_data["album_path"] == "/dl/a"
    assert track_data["track_title"] == "T1"
    # Verify it's now marked deleted
    tracks = models.get_track_downloads_for_album(1)
    assert tracks[0]["deleted"] == 1


def test_mark_track_deleted_nonexistent():
    assert models.mark_track_deleted(9999) is None


# --- CandidateOutcome Enum ---


class TestCandidateOutcome:

    def test_enum_values(self):
        assert CandidateOutcome.VERIFIED == "verified"
        assert CandidateOutcome.MISMATCH == "mismatch"
        assert CandidateOutcome.UNVERIFIED == "unverified"
        assert CandidateOutcome.DOWNLOAD_FAILED == "download_failed"
        assert CandidateOutcome.ACCEPTED_NO_VERIFY == "accepted_no_verify"
        assert CandidateOutcome.ACCEPTED_UNVERIFIED_FALLBACK == (
            "accepted_unverified_fallback"
        )

    def test_is_str_subclass(self):
        outcome = CandidateOutcome.VERIFIED
        assert isinstance(outcome, str)


# --- add_track_download returns ID ---


def test_add_track_download_returns_id():
    row_id = models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    assert isinstance(row_id, int)
    assert row_id > 0


# --- add_log with track fields ---


def test_add_log_with_track_fields():
    td_id = models.add_track_download(
        album_id=1, album_title="A", artist_name="A",
        track_title="T1", track_number=1, success=False,
        error_message="fail", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    log_id = models.add_log(
        "track_failure", 1, "A", "A",
        details="no match", track_number=1,
        track_title="T1", track_download_id=td_id,
    )
    result = models.get_logs(page=1, per_page=50)
    item = result["items"][0]
    assert item["id"] == log_id
    assert item["track_title"] == "T1"
    assert item["track_number"] == 1
    assert item["track_download_id"] == td_id


# --- Candidate Attempts ---


class TestCandidateAttempts:

    def test_flush_candidate_attempts_inserts_rows(self):
        td_id = models.add_track_download(
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1, success=True,
            error_message="", youtube_url="https://yt/final",
            youtube_title="Final", match_score=0.95,
            duration_seconds=240, album_path="/dl",
            lidarr_album_path="/music", cover_url="",
        )
        attempts = [
            {
                "youtube_url": "https://yt/1",
                "youtube_title": "Candidate 1",
                "match_score": 0.8,
                "duration_seconds": 230,
                "outcome": CandidateOutcome.MISMATCH,
                "acoustid_matched_id": "rec-wrong",
                "acoustid_matched_title": "Wrong Song",
                "acoustid_score": 0.4,
                "expected_recording_id": "rec-expected",
                "error_message": "AcoustID mismatch",
                "timestamp": 1000.0,
            },
            {
                "youtube_url": "https://yt/2",
                "youtube_title": "Candidate 2",
                "match_score": 0.95,
                "duration_seconds": 240,
                "outcome": CandidateOutcome.VERIFIED,
                "acoustid_matched_id": "rec-expected",
                "acoustid_matched_title": "Correct Song",
                "acoustid_score": 0.92,
                "expected_recording_id": "rec-expected",
                "error_message": "",
                "timestamp": 2000.0,
            },
        ]
        models.flush_candidate_attempts(td_id, attempts)
        rows = models.get_candidate_attempts(td_id)
        assert len(rows) == 2
        assert rows[0]["youtube_url"] == "https://yt/1"
        assert rows[0]["outcome"] == "mismatch"
        assert rows[1]["youtube_url"] == "https://yt/2"
        assert rows[1]["outcome"] == "verified"
        assert rows[1]["acoustid_score"] == 0.92

    def test_flush_empty_list_is_noop(self):
        td_id = models.add_track_download(
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1, success=True,
            error_message="", youtube_url="", youtube_title="",
            match_score=0.0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
        models.flush_candidate_attempts(td_id, [])
        rows = models.get_candidate_attempts(td_id)
        assert len(rows) == 0

    def test_get_candidate_attempts_ordered_by_timestamp(self):
        td_id = models.add_track_download(
            album_id=1, album_title="A", artist_name="A",
            track_title="T1", track_number=1, success=True,
            error_message="", youtube_url="", youtube_title="",
            match_score=0.0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
        attempts = [
            {
                "youtube_url": "https://yt/later",
                "youtube_title": "Later",
                "match_score": 0.9,
                "duration_seconds": 200,
                "outcome": CandidateOutcome.VERIFIED,
                "acoustid_matched_id": "",
                "acoustid_matched_title": "",
                "acoustid_score": 0.0,
                "expected_recording_id": "",
                "error_message": "",
                "timestamp": 3000.0,
            },
            {
                "youtube_url": "https://yt/earlier",
                "youtube_title": "Earlier",
                "match_score": 0.7,
                "duration_seconds": 180,
                "outcome": CandidateOutcome.MISMATCH,
                "acoustid_matched_id": "",
                "acoustid_matched_title": "",
                "acoustid_score": 0.0,
                "expected_recording_id": "",
                "error_message": "",
                "timestamp": 1000.0,
            },
        ]
        models.flush_candidate_attempts(td_id, attempts)
        rows = models.get_candidate_attempts(td_id)
        assert rows[0]["youtube_title"] == "Earlier"
        assert rows[1]["youtube_title"] == "Later"

    def test_get_candidate_attempts_for_groups_by_track_download(self):
        def td(title):
            return models.add_track_download(
                album_id=1, album_title="A", artist_name="A",
                track_title=title, track_number=1, success=True,
                error_message="", youtube_url="", youtube_title="",
                match_score=0.0, duration_seconds=0,
                album_path="", lidarr_album_path="", cover_url="",
            )

        def attempt(title, ts):
            return {
                "youtube_url": f"https://yt/{title}", "youtube_title": title,
                "match_score": 0.5, "duration_seconds": 100,
                "outcome": CandidateOutcome.MISMATCH,
                "acoustid_matched_id": "", "acoustid_matched_title": "",
                "acoustid_score": 0.0, "expected_recording_id": "",
                "error_message": "", "timestamp": ts,
            }

        td1, td2 = td("T1"), td("T2")
        models.flush_candidate_attempts(
            td1, [attempt("b", 2000.0), attempt("a", 1000.0)])
        models.flush_candidate_attempts(td2, [attempt("c", 500.0)])
        got = models.get_candidate_attempts_for([td1, td2, 9999])
        assert set(got) == {td1, td2}
        assert [r["youtube_title"] for r in got[td1]] == ["a", "b"]
        assert [r["youtube_title"] for r in got[td2]] == ["c"]
        assert models.get_candidate_attempts_for([]) == {}


def test_add_track_download_stores_source_format():
    models.add_track_download(
        album_id=77, album_title="A", artist_name="Ar",
        track_title="T", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0, album_path="/d",
        lidarr_album_path="", cover_url="",
        source_format="140 · m4a · 128 kbps",
    )
    rows = models.get_track_downloads_for_album(77)
    assert rows[0]["source_format"] == "140 · m4a · 128 kbps"


def test_add_track_download_source_format_defaults_empty():
    models.add_track_download(
        album_id=78, album_title="A", artist_name="Ar",
        track_title="T", track_number=1, success=True,
        error_message="", youtube_url="", youtube_title="",
        match_score=0.0, duration_seconds=0, album_path="/d",
        lidarr_album_path="", cover_url="",
    )
    assert models.get_track_downloads_for_album(78)[0]["source_format"] == ""




def _add_dl(**kw):
    base = dict(
        album_id=1, album_title="A", artist_name="X", track_title="T",
        track_number=1, success=True, error_message="", youtube_url="",
        youtube_title="", match_score=0.0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="",
    )
    base.update(kw)
    return models.add_track_download(**base)


def test_get_insights_empty():
    data = models.get_insights(days=7)
    assert data["totals"]["total_tracks"] == 0
    assert data["totals"]["success_rate"] == 0.0
    assert data["top_artists"] == []
    assert data["quality"] == []
    assert len(data["daily"]) == 7
    assert all(d["success"] == 0 and d["failed"] == 0 for d in data["daily"])


def test_get_insights_totals_and_rate():
    _add_dl(album_id=1, artist_name="Artist X", success=True,
            duration_seconds=200, source_format="140 · m4a · 128 kbps")
    _add_dl(album_id=1, artist_name="Artist X", success=False,
            error_message="no match")
    _add_dl(album_id=2, album_title="B", artist_name="Artist Y",
            success=True, duration_seconds=180,
            source_format="251 · opus · 160 kbps")
    data = models.get_insights(days=30)
    t = data["totals"]
    assert t["total_tracks"] == 3
    assert t["successful"] == 2
    assert t["failed"] == 1
    assert t["success_rate"] == 66.7
    assert t["distinct_albums"] == 2
    assert t["distinct_artists"] == 2
    assert t["total_duration_seconds"] == 380


def test_get_insights_top_artists_and_quality():
    _add_dl(artist_name="Artist X", success=True,
            source_format="140 · m4a · 128 kbps")
    _add_dl(artist_name="Artist X", success=True,
            source_format="140 · m4a · 128 kbps")
    _add_dl(artist_name="Artist Y", success=True,
            source_format="251 · opus · 160 kbps")
    _add_dl(artist_name="Artist Z", success=True, source_format="")
    data = models.get_insights(days=30)
    assert data["top_artists"][0] == {"artist": "Artist X", "count": 2}
    quality = {q["label"]: q["count"] for q in data["quality"]}
    assert quality["m4a"] == 2
    assert quality["opus"] == 1
    assert quality["Unknown"] == 1


def test_get_insights_daily_counts_today():
    _add_dl(success=True)
    _add_dl(success=False)
    data = models.get_insights(days=7)
    today = data["daily"][-1]
    assert today["success"] == 1
    assert today["failed"] == 1


def test_quality_bucket_handles_missing_format_id():
    assert models._quality_bucket("m4a · 128 kbps") == "m4a"
    assert models._quality_bucket("140 · opus · 160 kbps") == "opus"
    assert models._quality_bucket("140") == "Unknown"
    assert models._quality_bucket("") == "Unknown"


def test_get_insights_window_excludes_old_rows():
    conn = db.get_db()
    old_ts = time.time() - 40 * 86400
    rid = _add_dl(artist_name="Old Artist", success=True,
                  source_format="140 · m4a · 128 kbps")
    conn.execute("UPDATE track_downloads SET timestamp=? WHERE id=?",
                 (old_ts, rid))
    conn.commit()
    _add_dl(artist_name="Recent Artist", success=True,
            source_format="251 · opus · 160 kbps")
    data = models.get_insights(days=7)
    assert data["totals"]["total_tracks"] == 1
    assert data["totals"]["successful"] == 1
    assert [a["artist"] for a in data["top_artists"]] == ["Recent Artist"]
    assert {q["label"] for q in data["quality"]} == {"opus"}


def test_get_insights_distinct_artists_ignores_empty():
    _add_dl(artist_name="Real Artist", success=True)
    _add_dl(artist_name="", success=False)
    data = models.get_insights(days=30)
    assert data["totals"]["distinct_artists"] == 1




def test_enqueue_album_defaults_to_not_forced():
    models.enqueue_album(11)
    row = [r for r in models.get_queue() if r["album_id"] == 11][0]
    assert row["force"] == 0


def test_enqueue_album_force_marks_the_entry():
    models.enqueue_album(12, force=True)
    row = [r for r in models.get_queue() if r["album_id"] == 12][0]
    assert row["force"] == 1


def test_force_upgrades_an_already_queued_album():
    assert models.enqueue_album(13) is True
    assert models.enqueue_album(13, force=True) is False
    row = [r for r in models.get_queue() if r["album_id"] == 13][0]
    assert row["force"] == 1


class _Clock:
    def __init__(self, start=1_000_000.0):
        self.now = start

    def __call__(self):
        self.now += 1.0
        return self.now


def test_add_log_same_millisecond_same_track_does_not_collide(monkeypatch):
    monkeypatch.setattr(models.time, "time", lambda: 1_700_000_000.123)
    first = models.add_log(
        "track_success", 7, "Album", "Artist", track_number=3,
        track_title="Disc 1 Track 3",
    )
    second = models.add_log(
        "track_success", 7, "Album", "Artist", track_number=3,
        track_title="Disc 2 Track 3",
    )
    third = models.add_log("download_success", 7, "Album", "Artist")
    fourth = models.add_log("download_success", 7, "Album", "Artist")
    assert len({first, second, third, fourth}) == 4
    assert models.get_logs(per_page=50)["total"] == 4


@pytest.mark.parametrize("getter", [
    models.get_logs, models.get_banned_urls, models.get_album_history,
])
def test_paginate_zero_per_page_is_clamped(getter):
    models.add_log("download_success", 1, "A", "A")
    _add_dl()
    models.add_banned_url("u", "t", 1, "A", "X", "T", 1)
    result = getter(page=1, per_page=0)
    assert result["per_page"] == 1
    assert len(result["items"]) == 1


def test_paginate_negative_per_page_does_not_return_everything():
    for i in range(3):
        models.add_log("download_success", i, "A", "A")
    result = models.get_logs(page=1, per_page=-1)
    assert result["per_page"] == 1
    assert len(result["items"]) == 1
    assert result["pages"] == 3


def test_paginate_huge_per_page_is_capped():
    for i in range(3):
        models.add_log("download_success", i, "A", "A")
    result = models.get_logs(page=1, per_page=10_000_000)
    assert result["per_page"] == 500
    assert len(result["items"]) == 3


def test_paginate_page_below_one_is_clamped():
    models.add_log("download_success", 1, "A", "A")
    result = models.get_logs(page=-5, per_page=10)
    assert result["page"] == 1
    assert len(result["items"]) == 1


def test_get_album_history_renamed_album_is_one_entry(monkeypatch):
    monkeypatch.setattr(models.time, "time", _Clock())
    _add_dl(album_id=5, album_title="Old Title", artist_name="Old Artist",
            track_title="T1", success=True, cover_url="old.jpg")
    _add_dl(album_id=5, album_title="New Title", artist_name="New Artist",
            track_title="T2", success=False, cover_url="new.jpg")
    _add_dl(album_id=6, album_title="Other", artist_name="Z",
            track_title="T1", success=True)
    result = models.get_album_history(page=1, per_page=50)
    assert result["total"] == 2
    assert len(result["items"]) == 2
    item = [i for i in result["items"] if i["album_id"] == 5][0]
    assert item["album_title"] == "New Title"
    assert item["artist_name"] == "New Artist"
    assert item["cover_url"] == "new.jpg"
    assert item["success_count"] == 1
    assert item["fail_count"] == 1
    assert item["total_count"] == 2


def test_get_album_history_fields_and_order(monkeypatch):
    monkeypatch.setattr(models.time, "time", _Clock())
    _add_dl(album_id=1, album_title="First", track_title="T1")
    _add_dl(album_id=2, album_title="Second", track_title="T1")
    _add_dl(album_id=1, album_title="First", track_title="T1",
            success=False)
    items = models.get_album_history(page=1, per_page=50)["items"]
    assert [i["album_id"] for i in items] == [1, 2]
    assert set(items[0]) == {
        "album_id", "album_title", "artist_name", "cover_url",
        "latest_timestamp", "success_count", "fail_count", "total_count",
    }
    assert items[0]["success_count"] == 0
    assert items[0]["fail_count"] == 1
    assert items[0]["total_count"] == 1
    page2 = models.get_album_history(page=2, per_page=1)
    assert [i["album_id"] for i in page2["items"]] == [2]
    assert page2["pages"] == 2


def _history_fixture(monkeypatch):
    monkeypatch.setattr(models.time, "time", _Clock())
    # 1: complete, 2: partial, 3: failed, 4: failed then fixed -> complete
    _add_dl(album_id=1, album_title="Blue Sky", artist_name="Ann")
    _add_dl(album_id=2, album_title="100% Pure", artist_name="Bob")
    _add_dl(album_id=2, album_title="100% Pure", artist_name="Bob",
            track_title="T2", success=False)
    _add_dl(album_id=3, album_title="Night_Drive", artist_name="Cat",
            success=False)
    _add_dl(album_id=4, album_title="Retry", artist_name="Dan",
            success=False)
    _add_dl(album_id=4, album_title="Retry", artist_name="Dan")


@pytest.mark.parametrize("outcome,ids", [
    (None, [4, 3, 2, 1]),
    ("success", [4, 1]),
    ("partial", [2]),
    ("error", [3]),
])
def test_get_album_history_outcome_filter(monkeypatch, outcome, ids):
    _history_fixture(monkeypatch)
    result = models.get_album_history(1, 50, outcome=outcome)
    assert [i["album_id"] for i in result["items"]] == ids
    assert result["total"] == len(ids)
    assert result["counts"] == {
        "all": 4, "success": 2, "partial": 1, "error": 1,
    }


def test_get_album_history_outcome_paginates_filtered(monkeypatch):
    _history_fixture(monkeypatch)
    result = models.get_album_history(2, 1, outcome="success")
    assert result["pages"] == 2
    assert [i["album_id"] for i in result["items"]] == [1]


@pytest.mark.parametrize("q,ids", [
    ("blue", [1]),          # album title, case-insensitive
    ("CAT", [3]),           # artist name
    ("%", [2]),             # literal %, not a wildcard
    ("0% p", [2]),
    ("t_d", [3]),           # _ matches only a literal _
    ("u_", []),             # not a wildcard: "Blue" must not match
    ("zzz", []),
])
def test_get_album_history_search(monkeypatch, q, ids):
    _history_fixture(monkeypatch)
    result = models.get_album_history(1, 50, q=q)
    assert [i["album_id"] for i in result["items"]] == ids
    assert result["total"] == len(ids)
    assert result["counts"]["all"] == len(ids)


def test_get_album_history_search_uses_latest_title(monkeypatch):
    monkeypatch.setattr(models.time, "time", _Clock())
    _add_dl(album_id=5, album_title="Old Name", track_title="T1")
    _add_dl(album_id=5, album_title="New Name", track_title="T2")
    assert models.get_album_history(1, 50, q="old")["total"] == 0
    assert models.get_album_history(1, 50, q="new")["total"] == 1


def test_get_album_history_search_and_outcome(monkeypatch):
    _history_fixture(monkeypatch)
    result = models.get_album_history(1, 50, outcome="error", q="u")
    assert [i["album_id"] for i in result["items"]] == []
    assert result["counts"] == {
        "all": 2, "success": 1, "partial": 1, "error": 0,
    }


def test_track_failure_counts_ignore_host_postprocess_failures(monkeypatch):
    monkeypatch.setattr(models.time, "time", _Clock())
    _add_dl(track_title="Song", success=False, error_message="No match")
    _add_dl(
        track_title="Song", success=False,
        error_message=(
            "Audio postprocessing failed — ffmpeg could not write the"
            " converted file (Function not implemented)."
        ),
    )
    _add_dl(
        track_title="Song", success=False,
        error_message="Audio postprocessing failed (local ffmpeg error)",
    )
    _add_dl(
        track_title="Only Host", success=False,
        error_message="Audio postprocessing failed (local ffmpeg error)",
    )
    counts = models.get_track_failure_counts(1)
    assert counts["Song"]["failures"] == 1
    assert counts["Song"]["last_failure"] == 1_000_001.0
    assert "Only Host" not in counts


def test_track_failure_counts_host_failure_does_not_reset(monkeypatch):
    monkeypatch.setattr(models.time, "time", _Clock())
    _add_dl(track_title="Song", success=False, error_message="No match")
    _add_dl(track_title="Song", success=False, error_message="No match")
    _add_dl(
        track_title="Song", success=False,
        error_message="Audio postprocessing failed (local ffmpeg error)",
    )
    _add_dl(track_title="Song", success=False, error_message=None)
    assert models.get_track_failure_counts(1)["Song"]["failures"] == 3


def test_get_stuck_tracks_groups_and_filters(monkeypatch):
    monkeypatch.setattr(models.time, "time", _Clock())
    for _ in range(4):
        _add_dl(album_id=1, track_title="Gone", success=False,
                error_message="No match")
    # Same title on another album is a different track.
    for _ in range(3):
        _add_dl(album_id=2, album_title="B", track_title="Gone",
                success=False, error_message="No match")
    # Below the threshold.
    for _ in range(2):
        _add_dl(album_id=1, track_title="Rare", success=False,
                error_message="No match")
    # Host and disk-full failures do not count.
    _add_dl(album_id=1, track_title="Host", success=False,
            error_message="No match")
    _add_dl(album_id=1, track_title="Host", success=False,
            error_message=models.HOST_FAILURE_PREFIX + " (ffmpeg)")
    _add_dl(album_id=1, track_title="Host", success=False,
            error_message=models.DISK_FULL_PREFIX + ": no space")
    # A later success resets the count.
    for _ in range(3):
        _add_dl(album_id=1, track_title="Fixed", success=False,
                error_message="No match")
    _add_dl(album_id=1, track_title="Fixed", success=True)
    _add_dl(album_id=1, track_title="Fixed", success=False,
            error_message="No match")
    # Playlist imports are never listed.
    for _ in range(3):
        _add_dl(album_id=-5, track_title="Pl", success=False,
                error_message="No match")

    rows = models.get_stuck_tracks()
    assert [(r["album_id"], r["track_title"], r["failures"]) for r in rows] == [
        (1, "Gone", 4), (2, "Gone", 3),
    ]
    assert rows[1]["album_title"] == "B"
    assert rows[0]["artist_name"] == "X"
    assert rows[0]["last_failure"] == 1_000_004.0
    assert len(models.get_stuck_tracks(min_failures=2)) == 3
    assert len(models.get_stuck_tracks(limit=1)) == 1


def test_blocked_ip_failures_do_not_count_toward_the_backoff():
    _add_dl(album_id=1, track_title="Song", success=False,
            error_message="No match")
    for _ in range(3):
        _add_dl(album_id=1, track_title="Song", success=False,
                error_message=models.BLOCKED_PREFIX + ": All candidate"
                " downloads failed (tried 3 candidates)")
    assert models.get_track_failure_counts(1)["Song"]["failures"] == 1
    assert models.get_stuck_tracks(min_failures=2) == []
    # Only blocked attempts: nothing to back off from at all.
    _add_dl(album_id=2, track_title="Other", success=False,
            error_message=models.BLOCKED_PREFIX + ": No suitable match")
    assert models.get_track_failure_counts(2) == {}


def test_album_source_hint_roundtrip_and_upsert():
    assert models.get_album_source_hint(7) is None
    assert models.set_album_source_hint(7, "OLAK5uy_first", "MPREb_one")
    hint = models.get_album_source_hint(7)
    assert hint["playlist_id"] == "OLAK5uy_first"
    assert hint["browse_id"] == "MPREb_one"
    assert hint["source"] == "explore"
    models.set_album_source_hint(7, "OLAK5uy_second")
    hint = models.get_album_source_hint(7)
    assert hint["playlist_id"] == "OLAK5uy_second"
    assert hint["browse_id"] == ""
    models.delete_album_source_hint(7)
    assert models.get_album_source_hint(7) is None


def test_album_source_hint_rejects_playlist_import_ids():
    assert models.set_album_source_hint(-3, "OLAK5uy_x") is False
    assert models.set_album_source_hint(0, "OLAK5uy_x") is False
    assert models.set_album_source_hint(5, "") is False
    assert models.get_album_source_hint(-3) is None


def test_imported_youtube_album_titles():
    def add(album_id, artist, album, success):
        models.add_track_download(
            album_id=album_id, album_title=album, artist_name=artist,
            track_title="t", track_number=1, success=success,
            error_message="", youtube_url="", youtube_title="", match_score=0.0,
            duration_seconds=0, album_path="", lidarr_album_path="", cover_url="",
        )

    add(-1, "Zo killeuh", "KOUMAY FENN", True)
    add(-1, "Zo killeuh", "KOUMAY FENN", False)
    add(-2, "ZO KILLEUH", "Notification", True)
    add(-3, "Zo killeuh", "Failed One", False)
    add(5, "Zo killeuh", "Lidarr Album", True)
    add(-4, "Someone Else", "Other", True)
    assert sorted(models.get_imported_youtube_album_titles("Zo killeuh")) == [
        "KOUMAY FENN", "Notification",
    ]


def test_set_lidarr_album_path_scopes_album_and_run(monkeypatch):
    clock = iter([100.0, 200.0, 201.0, 202.0])
    monkeypatch.setattr(models.time, "time", lambda: next(clock))

    def add(album_id, title, lidarr_album_path=""):
        models.add_track_download(
            album_id=album_id, album_title="A", artist_name="Ar",
            track_title=title, track_number=1, success=True,
            error_message="", youtube_url="", youtube_title="",
            match_score=0.0, duration_seconds=0, album_path="/dl",
            lidarr_album_path=lidarr_album_path, cover_url="",
        )

    add(1, "old run")
    add(1, "this run")
    add(2, "other album")
    add(-1, "import", "https://youtube.com/playlist?list=x")

    models.set_lidarr_album_path(1, 150.0, "/music/A")
    models.set_lidarr_album_path(-1, 0, "/music/A")

    paths = {
        r["track_title"]: r["lidarr_album_path"]
        for aid in (1, 2, -1)
        for r in models.get_track_downloads_for_album(aid)
    }
    assert paths == {
        "old run": "", "this run": "/music/A", "other album": "",
        "import": "https://youtube.com/playlist?list=x",
    }


# --- Missing-albums summary ---


def test_cached_missing_albums_summary_has_library_fields():
    models.upsert_missing_album({
        "id": 9, "foreignAlbumId": "mb-9", "title": "Album",
        "releaseDate": "2001-02-03T00:00:00Z",
        "artist": {"id": 3, "artistName": "Artist", "overview": "long"},
        "statistics": {"trackCount": 10, "trackFileCount": 4},
        "images": [{"coverType": "cover", "remoteUrl": "http://cover"}],
        "releases": [{"id": 1}],
    }, run_id=1)
    models.upsert_missing_album({"id": 10, "title": "Bare"}, run_id=1)
    assert models.get_cached_missing_albums_summary() == [
        {
            "id": 9, "foreignAlbumId": "mb-9", "title": "Album",
            "releaseDate": "2001-02-03T00:00:00Z", "missingTrackCount": 6,
            "statistics": {"trackCount": 10},
            "artist": {"id": 3, "artistName": "Artist"},
            "images": [{"coverType": "cover", "remoteUrl": "http://cover"}],
        },
        {
            "id": 10, "foreignAlbumId": "", "title": "Bare",
            "releaseDate": "", "missingTrackCount": 0,
            "statistics": {"trackCount": 0},
            "artist": {"id": 0, "artistName": ""},
            "images": [],
        },
    ]


# --- Recording identity (schema 13) ---

_REC = "11111111-1111-1111-1111-111111111111"
_OTHER_REC = "22222222-2222-2222-2222-222222222222"


def _store(album_id, rec, *, verified=True):
    return models.add_track_download(
        album_id=album_id, album_title="A", artist_name="B", track_title="C",
        track_number=1, success=True, error_message="", youtube_url="",
        youtube_title="", match_score=1, duration_seconds=1, album_path="",
        lidarr_album_path="", cover_url="", recording_id=rec,
        acoustid_recording_id=rec if verified else "",
    )


def test_add_track_download_stores_identity_columns():
    rid = models.add_track_download(
        album_id=1, album_title="A", artist_name="B", track_title="C",
        track_number=1, success=True, error_message="",
        youtube_url="https://music.youtube.com/watch?v=abcdefghijk&x=1",
        youtube_title="", match_score=1, duration_seconds=1,
        album_path="", lidarr_album_path="", cover_url="",
        recording_id=f" {_REC.upper()} ", file_path="/d/01 - C.mp3",
        file_size=1234, reused_from=9)
    row = db.get_db().execute(
        "SELECT recording_id, video_id, file_path, file_size, reused_from"
        " FROM track_downloads WHERE id = ?", (rid,)).fetchone()
    assert tuple(row) == (_REC, "abcdefghijk", "/d/01 - C.mp3", 1234, 9)


def test_identity_columns_default_to_empty_for_old_callers():
    models.add_track_download(
        album_id=1, album_title="A", artist_name="B", track_title="C",
        track_number=1, success=False, error_message="x", youtube_url="",
        youtube_title="", match_score=0, duration_seconds=0,
        album_path="", lidarr_album_path="", cover_url="")
    row = db.get_db().execute(
        "SELECT recording_id, video_id, file_path, file_size, reused_from"
        " FROM track_downloads").fetchone()
    assert tuple(row) == ("", "", "", 0, 0)


def test_verified_sources_need_the_fingerprint_to_match():
    ok = _store(1, _REC)
    _store(2, _REC, verified=False)
    _store(3, _OTHER_REC)
    assert [s["id"] for s in models.get_verified_sources(_REC)] == [ok]


def test_verified_sources_ignore_failures():
    rid = _store(1, _REC)
    db.get_db().execute(
        "UPDATE track_downloads SET success = 0 WHERE id = ?", (rid,))
    db.get_db().commit()
    assert models.get_verified_sources(_REC) == []


def test_newest_source_first_and_empty_id_finds_nothing():
    a = _store(1, _REC)
    b = _store(2, _REC)
    db.get_db().execute(
        "UPDATE track_downloads SET timestamp = timestamp + 100"
        " WHERE id = ?", (b,))
    db.get_db().commit()
    assert [s["id"] for s in models.get_verified_sources(_REC)] == [b, a]
    assert models.get_verified_sources("") == []


def test_recent_library_copies_are_successful_copies_since_the_cutoff():
    import time as _t
    now = _t.time()

    def add(album_id, library, success=True, age=0):
        rid = models.add_track_download(
            album_id=album_id, album_title="A", artist_name="B",
            track_title="C", track_number=1, success=success,
            error_message="", youtube_url="", youtube_title="",
            match_score=1, duration_seconds=1, album_path="",
            lidarr_album_path=library, cover_url="")
        db.get_db().execute(
            "UPDATE track_downloads SET timestamp = ? WHERE id = ?",
            (now - age, rid))
        db.get_db().commit()

    add(1, "/m/a")
    add(2, "/m/b", age=7200)
    add(3, "")
    add(4, "/m/d", success=False)
    add(-5, "/m/e")  # playlist import
    assert models.get_recent_library_copy_album_ids(now - 3600) == {1}


def test_library_folders_newest_first_without_blanks():
    import time as _t
    for album_id, path, age in ((1, "/m/old", 500), (1, "/m/new", 10),
                                (1, "", 1), (2, "/m/other", 1)):
        rid = models.add_track_download(
            album_id=album_id, album_title="A", artist_name="B",
            track_title="C", track_number=1, success=True,
            error_message="", youtube_url="", youtube_title="",
            match_score=1, duration_seconds=1, album_path="",
            lidarr_album_path=path, cover_url="")
        db.get_db().execute(
            "UPDATE track_downloads SET timestamp = ? WHERE id = ?",
            (_t.time() - age, rid))
    db.get_db().commit()
    assert models.get_library_folders(1) == ["/m/new", "/m/old"]


def test_enqueue_albums_appends_in_order_and_skips_duplicates():
    models.enqueue_album(10)
    assert models.enqueue_albums([20, 10, 30]) == 2
    assert [r["album_id"] for r in models.get_queue()] == [10, 20, 30]
    assert [r["position"] for r in models.get_queue()] == [1, 2, 3]


def test_dequeue_renumbers_positions_from_one():
    for aid in (10, 20, 30):
        models.enqueue_album(aid)
    models.dequeue_album(10)
    rows = models.get_queue()
    assert [(r["album_id"], r["position"]) for r in rows] == [(20, 1), (30, 2)]


def test_history_total_matches_filtered_and_unfiltered_lists():
    for album, ok in ((1, True), (1, False), (2, True)):
        models.add_track_download(
            album_id=album, album_title=f"A{album}", artist_name="X",
            track_title=f"T{album}{ok}", track_number=1, success=ok,
            error_message="", youtube_url="", youtube_title="",
            match_score=0.0, duration_seconds=0,
            album_path="", lidarr_album_path="", cover_url="",
        )
    everything = models.get_album_history()
    assert everything["total"] == len(everything["items"]) == 2
    partial = models.get_album_history(outcome="partial")
    assert partial["total"] == len(partial["items"]) == 1
    assert partial["counts"]["partial"] == 1


# --- Excluded albums ---


def _cache_two_albums():
    models.upsert_missing_album(
        {"id": 1, "title": "Keep", "artist": {"artistName": "A"}}, run_id=1,
    )
    models.upsert_missing_album(
        {"id": 2, "title": "Skip", "artist": {"artistName": "B"}}, run_id=1,
    )


def test_excluded_album_leaves_library_index_and_queue():
    _cache_two_albums()
    models.enqueue_album(2)
    assert {a["album_id"] for a in models.get_cached_album_index()} == {1, 2}
    models.exclude_album(2, "Skip", "B")
    assert [a["id"] for a in models.get_cached_missing_albums_summary()] == [1]
    assert [a["album_id"] for a in models.get_cached_album_index()] == [1]
    assert models.get_cached_album(2) is None
    assert models.get_queue() == []
    assert models.is_album_excluded(2)
    assert [a["title"] for a in models.get_excluded_albums()] == ["Skip"]


def test_include_album_brings_it_back():
    _cache_two_albums()
    models.exclude_album(2)
    assert models.include_album(2) is True
    assert models.include_album(2) is False
    assert {a["id"] for a in models.get_cached_missing_albums_summary()} == {1, 2}


def test_count_track_attempts_since():
    import time

    for n, success in enumerate((True, True, False)):
        models.add_track_download(
            album_id=1, album_title="A", artist_name="B",
            track_title=f"T{n}", track_number=n + 1, success=success,
            error_message="", youtube_url="", youtube_title="",
            match_score=0, duration_seconds=0, album_path="",
            lidarr_album_path="", cover_url="",
        )
    assert models.count_track_attempts_since(time.time() - 60) == (2, 1)
    assert models.count_track_attempts_since(time.time() + 60) == (0, 0)


def test_get_logs_problems_groups_everything_that_failed():
    for log_type in (*models.PROBLEM_LOG_TYPES, "download_success", "track_download"):
        models.add_log(log_type, 1, "A", "A", details="x")
    result = models.get_logs(log_type="problems")
    assert result["total"] == len(models.PROBLEM_LOG_TYPES)
    assert {i["type"] for i in result["items"]} == set(models.PROBLEM_LOG_TYPES)
