"""Scheduler for automatic missing album detection and queueing.

Periodically checks Lidarr for missing albums and optionally adds
them to the download queue.
"""

import glob
import logging
import os
import time
from datetime import datetime

import schedule

import db
import models
from config import load_config, retry_cooldown_seconds
from lidarr import get_missing_albums
from notifications import send_notifications
from processing import download_process, queue_lock

logger = logging.getLogger(__name__)

# Albums last reported with auto-download off: nothing gets attempted, so
# nothing cools down, and the same list would be re-notified every cycle.
_last_reported_ids = set()


def scheduled_check():
    """Check Lidarr for new missing albums and optionally queue them."""
    try:
        _scheduled_check()
    except Exception:
        logger.exception("Scheduled missing-album check failed")


def _scheduled_check():
    with queue_lock:
        is_active = download_process["active"]
    if is_active:
        return
    config = load_config()
    albums = get_missing_albums()

    if not albums:
        return

    interval_minutes = _interval_minutes(config)
    lookback_seconds = interval_minutes * 60 * 2
    now = time.time()
    recent_history_ids = models.get_history_album_ids_since(
        now - lookback_seconds
    )

    # Skip albums that were already attempted recently (success OR
    # failure) so the scheduler doesn't keep retrying the same failing
    # album every cycle before working through the rest of the library.
    cooldown = retry_cooldown_seconds(config)
    attempted_ids = set()
    if cooldown:
        attempted_ids = models.get_attempted_album_ids_since(now - cooldown)

    with queue_lock:
        current_download_id = download_process.get("album_id")

    queued_ids = {row["album_id"] for row in models.get_queue()}

    new_albums = [
        album
        for album in albums
        if album["id"] not in queued_ids
        and album["id"] not in recent_history_ids
        and album["id"] not in attempted_ids
        and album["id"] != current_download_id
        and album.get("missingTrackCount", 0) > 0
    ]

    if not new_albums:
        return

    max_albums = int(config.get("scheduler_max_albums", 0))
    if max_albums > 0:
        new_albums = new_albums[:max_albums]

    if config.get("scheduler_auto_download", True):
        logger.info(
            f"Scheduler: Found {len(new_albums)} new missing albums,"
            " adding to queue..."
        )
        send_notifications(
            f"Scheduler: Adding {len(new_albums)} new missing"
            " albums to queue...",
            log_type="download_started",
            embed_data={
                "title": "Scheduler",
                "description": (
                    f"Adding {len(new_albums)} new missing"
                    " albums to queue"
                ),
                "color": 0x3498DB,
            },
        )
        models.enqueue_albums([album["id"] for album in new_albums])
    else:
        global _last_reported_ids
        ids = {a["id"] for a in new_albums}
        fresh = len(ids - _last_reported_ids)
        _last_reported_ids = ids
        if not fresh:
            logger.debug(
                f"Scheduler: {len(ids)} missing albums, none new"
                " (Auto-Download disabled)"
            )
            return
        logger.info(
            f"Scheduler: Found {fresh} missing albums"
            " (Auto-Download disabled)"
        )
        send_notifications(
            f"Scheduler: Found {fresh} missing albums"
            " (Auto-DL Disabled)",
            log_type="download_started",
            embed_data={
                "title": "Scheduler",
                "description": (
                    f"Found {fresh} missing albums"
                    " (Auto-DL Disabled)"
                ),
                "color": 0xE67E22,
            },
        )


AUTO_BACKUP_INTERVAL = 24 * 3600
AUTO_BACKUP_RETRY = 3600
_last_backup_failure = 0.0
BACKUP_GLOB = "lidarr-yt-backup-*.db"


def _config_dir():
    return os.path.dirname(db.DB_PATH) or "."


def auto_backup(now=None):
    global _last_backup_failure
    keep = int(load_config().get("auto_backup_keep", 0) or 0)
    if keep <= 0:
        return None
    now = time.time() if now is None else now
    if now - _last_backup_failure < AUTO_BACKUP_RETRY:
        return None
    folder = os.path.join(_config_dir(), "backups")
    os.makedirs(folder, exist_ok=True)
    existing = sorted(glob.glob(os.path.join(folder, BACKUP_GLOB)))
    if existing and now - os.path.getmtime(existing[-1]) < AUTO_BACKUP_INTERVAL:
        return None
    name = time.strftime("lidarr-yt-backup-%Y%m%d-%H%M%S.db", time.localtime(now))
    path = os.path.join(folder, name)
    try:
        db.write_backup(path + ".tmp")
        os.replace(path + ".tmp", path)
    except Exception:
        _last_backup_failure = now
        try:
            os.remove(path + ".tmp")
        except OSError:
            pass
        raise
    for old in sorted(glob.glob(os.path.join(folder, BACKUP_GLOB)))[:-keep]:
        os.remove(old)
    logger.info("Database backup written to %s", path)
    return path


def daily_summary(now=None):
    cfg = load_config()
    now = datetime.now() if now is None else now
    if now.hour < int(cfg.get("daily_summary_hour", 9)):
        return False
    marker = os.path.join(_config_dir(), ".daily_summary")
    today = now.date().isoformat()
    try:
        with open(marker) as f:
            if f.read().strip() == today:
                return False
    except OSError:
        pass
    with open(marker, "w") as f:
        f.write(today)
    downloaded, failed = models.count_track_attempts_since(
        now.timestamp() - 24 * 3600,
    )
    queued = models.get_queue_length()
    message = (
        f"Last 24 hours: {downloaded} tracks downloaded, {failed} failed."
        f" {queued} albums in the queue."
    )
    send_notifications(
        message,
        log_type="daily_summary",
        embed_data={
            "title": "Daily summary",
            "description": message,
            "color": 0x7C5CFF,
        },
    )
    return True


def run_scheduler():
    """Run the schedule loop forever, checking every 10 seconds."""
    while True:
        for job in (schedule.run_pending, auto_backup, daily_summary):
            try:
                job()
            except Exception:
                logger.exception("Scheduler job failed; will retry next cycle")
        time.sleep(10)


def next_run_timestamp():
    """Unix time of the next scheduled check, or None when no job is set."""
    if not schedule.get_jobs():
        return None
    return schedule.next_run().timestamp()


def _interval_minutes(config):
    # schedule.every(0) never returns (its next-run loop can't advance), and
    # a config import or SCHEDULER_INTERVAL=0 can carry any int here.
    return max(1, int(config.get("scheduler_interval", 60)))


def setup_scheduler():
    """Configure the scheduler based on current config settings."""
    config = load_config()
    schedule.clear()
    if config.get("scheduler_enabled"):
        schedule.every(_interval_minutes(config)).minutes.do(scheduled_check)
