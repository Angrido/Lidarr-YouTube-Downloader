import logging
import sqlite3

import pytest

import scheduler


class _StopLoop(BaseException):
    pass


def test_run_scheduler_survives_job_exception(monkeypatch, caplog):
    calls = []

    def fake_run_pending():
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        raise _StopLoop()

    monkeypatch.setattr(scheduler.schedule, "run_pending", fake_run_pending)
    monkeypatch.setattr(scheduler, "auto_backup", lambda: None)
    monkeypatch.setattr(scheduler, "daily_summary", lambda: None)
    monkeypatch.setattr(scheduler.time, "sleep", lambda s: None)
    with caplog.at_level(logging.ERROR, logger="scheduler"):
        with pytest.raises(_StopLoop):
            scheduler.run_scheduler()
    assert len(calls) == 2
    assert any(
        "database is locked" in (r.exc_text or "") or r.exc_info
        for r in caplog.records
    )


def test_scheduled_check_failure_keeps_job_scheduled(monkeypatch):
    import datetime

    import processing

    def broken():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setitem(processing.download_process, "active", False)
    monkeypatch.setattr(scheduler, "load_config", lambda: {})
    monkeypatch.setattr(scheduler, "get_missing_albums", broken)
    runner = scheduler.schedule.Scheduler()
    job = runner.every(60).minutes.do(scheduler.scheduled_check)
    job.next_run = datetime.datetime.now() - datetime.timedelta(seconds=1)
    runner.run_pending()
    assert job.next_run > datetime.datetime.now()


def test_auto_download_off_notifies_only_new_albums(monkeypatch):
    import processing

    albums = [
        {"id": 1, "missingTrackCount": 3},
        {"id": 2, "missingTrackCount": 1},
    ]
    sent = []
    monkeypatch.setitem(processing.download_process, "active", False)
    monkeypatch.setattr(scheduler, "_last_reported_ids", set())
    monkeypatch.setattr(
        scheduler,
        "load_config",
        lambda: {
            "scheduler_auto_download": False,
            "scheduler_retry_after_hours": 0,
        },
    )
    monkeypatch.setattr(scheduler, "get_missing_albums", lambda: list(albums))
    monkeypatch.setattr(
        scheduler.models, "get_history_album_ids_since", lambda ts: set()
    )
    monkeypatch.setattr(
        scheduler.models, "get_attempted_album_ids_since", lambda ts: set()
    )
    monkeypatch.setattr(scheduler.models, "get_queue", lambda: [])
    monkeypatch.setattr(
        scheduler, "send_notifications", lambda msg, **kw: sent.append(msg)
    )

    scheduler._scheduled_check()
    scheduler._scheduled_check()
    assert sent == ["Scheduler: Found 2 missing albums (Auto-DL Disabled)"]

    albums.append({"id": 3, "missingTrackCount": 2})
    scheduler._scheduled_check()
    assert sent[1:] == [
        "Scheduler: Found 1 missing albums (Auto-DL Disabled)"
    ]


@pytest.mark.parametrize("interval", [0, -5])
def test_interval_below_one_minute_runs_every_minute(monkeypatch, interval):
    # schedule.every(0).minutes is due on every 10 s loop tick: a full
    # Lidarr scan six times a minute.
    import schedule
    monkeypatch.setattr(
        scheduler, "load_config",
        lambda: {"scheduler_enabled": True, "scheduler_interval": interval},
    )
    try:
        scheduler.setup_scheduler()
        assert [job.interval for job in schedule.get_jobs()] == [1]
    finally:
        schedule.clear()


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    import db

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "app.db"))
    db.init_db()
    yield tmp_path
    db.close_db()


class TestAutoBackup:
    def test_off_by_default(self, config_dir, monkeypatch):
        monkeypatch.setattr(scheduler, "load_config", lambda: {})
        assert scheduler.auto_backup() is None
        assert not (config_dir / "backups").exists()

    def test_once_a_day_and_keeps_the_newest(self, config_dir, monkeypatch):
        import os

        monkeypatch.setattr(
            scheduler, "load_config", lambda: {"auto_backup_keep": 2},
        )
        day = 24 * 3600
        written = []
        for n in range(3):
            now = 1_800_000_000 + n * day
            path = scheduler.auto_backup(now=now)
            os.utime(path, (now, now))
            written.append(path)
            assert scheduler.auto_backup(now=now + 60) is None
        left = sorted(os.listdir(config_dir / "backups"))
        assert left == sorted(os.path.basename(p) for p in written[1:])
        conn = sqlite3.connect(written[-1])
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        conn.close()


    def test_failed_backup_leaves_no_temp_and_waits_an_hour(
        self, config_dir, monkeypatch,
    ):
        import os

        import db

        monkeypatch.setattr(scheduler, "_last_backup_failure", 0.0)
        monkeypatch.setattr(
            scheduler, "load_config", lambda: {"auto_backup_keep": 2},
        )
        calls = []

        def full_disk(path):
            calls.append(path)
            with open(path, "w") as f:
                f.write("partial")
            raise OSError("No space left on device")

        monkeypatch.setattr(db, "write_backup", full_disk)
        now = 1_800_000_000
        with pytest.raises(OSError):
            scheduler.auto_backup(now=now)
        assert os.listdir(config_dir / "backups") == []
        assert scheduler.auto_backup(now=now + 10) is None
        assert len(calls) == 1
        with pytest.raises(OSError):
            scheduler.auto_backup(now=now + scheduler.AUTO_BACKUP_RETRY)
        assert len(calls) == 2


class TestDailySummary:
    def test_sent_once_after_the_hour(self, config_dir, monkeypatch):
        from datetime import datetime

        monkeypatch.setattr(
            scheduler, "load_config", lambda: {"daily_summary_hour": 9},
        )
        sent = []
        monkeypatch.setattr(
            scheduler, "send_notifications",
            lambda message, **kw: sent.append((message, kw["log_type"])),
        )
        assert scheduler.daily_summary(datetime(2026, 1, 2, 8, 59)) is False
        assert scheduler.daily_summary(datetime(2026, 1, 2, 9, 0)) is True
        assert scheduler.daily_summary(datetime(2026, 1, 2, 18, 0)) is False
        assert scheduler.daily_summary(datetime(2026, 1, 3, 9, 30)) is True
        assert [log_type for _, log_type in sent] == ["daily_summary"] * 2
        assert sent[0][0].startswith("Last 24 hours: 0 tracks downloaded, 0 failed.")
