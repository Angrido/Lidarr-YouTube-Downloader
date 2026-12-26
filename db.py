"""SQLite database connection, schema, and migration framework."""

import logging
import os
import sqlite3
import sys
import threading
import time
import traceback

logger = logging.getLogger(__name__)

DB_PATH = "/config/lidarr-downloader.db"
SCHEMA_VERSION = 14

# Tables a database must already hold at a given schema version (table →
# version that introduced it). Migrations ALTER them and startup reads them,
# so a restored backup missing one would crash-loop the app.
CORE_TABLES_SINCE = {
    "download_logs": 1, "download_queue": 1, "track_downloads": 2,
    "banned_urls": 4, "candidate_attempts": 5,
}

_local = threading.local()

# Shared by fresh-install creation and the v6->v7 migration so the
# download_client_jobs schema can't drift between them.
_DOWNLOAD_CLIENT_JOBS_DDL = """
        CREATE TABLE IF NOT EXISTS download_client_jobs (
            nzo_id TEXT PRIMARY KEY,
            album_id INTEGER NOT NULL,
            name TEXT DEFAULT '',
            category TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            storage TEXT DEFAULT '',
            size INTEGER DEFAULT 0,
            error TEXT DEFAULT '',
            added_ts REAL DEFAULT 0,
            completed_ts REAL
        )
"""

_EXCLUDED_ALBUMS_DDL = """
        CREATE TABLE IF NOT EXISTS excluded_albums (
            album_id INTEGER PRIMARY KEY,
            title TEXT DEFAULT '',
            artist_name TEXT DEFAULT '',
            excluded_at REAL NOT NULL DEFAULT 0
        )
"""

_ALBUM_SOURCE_HINTS_DDL = """
        CREATE TABLE IF NOT EXISTS album_source_hints (
            album_id INTEGER PRIMARY KEY,
            playlist_id TEXT NOT NULL,
            browse_id TEXT DEFAULT '',
            source TEXT NOT NULL DEFAULT 'explore',
            created_at REAL NOT NULL DEFAULT 0
        )
"""


class _Txn:
    """One open write transaction, as seen by ``lock_holders``."""

    __slots__ = ("ident", "name", "started", "sql", "running")

    def __init__(self, sql):
        thread = threading.current_thread()
        self.ident = thread.ident
        self.name = thread.name
        self.started = time.monotonic()
        self.sql = (sql or "")[:120]
        self.running = True


# Write transactions open right now, by connection. A lock timeout asks this
# who holds the lock instead of leaving the cause a guess.
_open_writes = {}
_open_writes_lock = threading.Lock()
_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE", "REPLACE")
_REPORT_EVERY = 10.0  # seconds between two "who holds the lock" reports
_HOLDER_MIN_AGE = 1.0  # younger transactions are ordinary, not a holder
_last_report = 0.0


def _is_write(sql):
    return isinstance(sql, str) and sql.lstrip()[:7].upper().startswith(_WRITE_VERBS)


def lock_holders(skip_ident=None, min_age=1.0, depth=6):
    """Open write transactions of other threads older than ``min_age`` seconds.

    Each entry says how long it has been open, whether the thread is running a
    statement or sitting idle inside the transaction (the usual leak: a write
    that was never committed), the last statement, and where in the code the
    thread is now.
    """
    now = time.monotonic()
    with _open_writes_lock:
        entries = list(_open_writes.values())
    frames = sys._current_frames()
    holders = []
    for txn in entries:
        age = now - txn.started
        if txn.ident == skip_ident or age < min_age:
            continue
        frame = frames.get(txn.ident)
        where = ""
        if frame is not None:
            where = " <- ".join(
                f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
                for f in reversed(traceback.extract_stack(frame)[-depth:])
            )
        holders.append({
            "thread": txn.name,
            "age": round(age, 1),
            "state": "running a statement" if txn.running else "idle in a transaction",
            "last_sql": txn.sql,
            "where": where,
        })
    return sorted(holders, key=lambda h: -h["age"])


def _report_lock_holders(skip_ident):
    """Log who holds the write lock after a lock timeout (at most every 10 s)."""
    global _last_report
    now = time.monotonic()
    if now - _last_report < _REPORT_EVERY:
        return
    _last_report = now
    holders = lock_holders(skip_ident=skip_ident, min_age=_HOLDER_MIN_AGE)
    if holders:
        logger.warning(
            "database is locked; write transactions open on other threads: %s",
            "; ".join(
                f"{h['thread']} {h['state']} for {h['age']}s "
                f"[{h['where']}] last: {h['last_sql']}"
                for h in holders
            ),
        )
    else:
        logger.warning(
            "database is locked and no other thread of this process has a "
            "write transaction open: the lock is held by another process, or a "
            "statement is stalled on the disk"
        )


class _Connection(sqlite3.Connection):
    """A connection that does not stay stuck after "database is locked".

    Threads keep one connection for their whole life. Python opens an implicit
    transaction before a write, and when that write fails on a lock timeout the
    transaction stays open. The next read on the connection (the queue lookup)
    then takes a WAL snapshot that the open transaction never releases, so as
    soon as any other connection commits, every write on this one fails at once
    with the same error, even with the database idle. The thread that starts
    the queued albums has a single connection: one lock timeout stopped the
    queue until the app was restarted.

    A statement that fails on a lock therefore rolls the transaction back (the
    caller sees the error and never reaches its commit anyway, so nothing that
    was meant to persist is lost). Other errors leave it alone. The same
    failure also logs which other threads hold a write transaction open
    (``lock_holders``), because the lock timeout alone does not say who the
    holder is.
    """

    def _begin(self, sql):
        txn = _open_writes.get(id(self))
        if txn is not None:
            txn.running = True
            txn.sql = (sql or "")[:120]
        elif _is_write(sql):
            with _open_writes_lock:
                _open_writes[id(self)] = _Txn(sql)

    def _end(self):
        if self.in_transaction:
            txn = _open_writes.get(id(self))
            if txn is None:
                with _open_writes_lock:
                    _open_writes[id(self)] = _Txn("")
                txn = _open_writes[id(self)]
            txn.running = False
        elif id(self) in _open_writes:
            with _open_writes_lock:
                _open_writes.pop(id(self), None)

    def _after_lock_error(self, error):
        if "locked" not in str(error):
            return
        _report_lock_holders(threading.get_ident())
        if self.in_transaction:
            self.rollback()

    def execute(self, sql, *args, **kwargs):
        self._begin(sql)
        try:
            return super().execute(sql, *args, **kwargs)
        except sqlite3.OperationalError as e:
            self._after_lock_error(e)
            raise
        finally:
            self._end()

    def executemany(self, sql, *args, **kwargs):
        self._begin(sql)
        try:
            return super().executemany(sql, *args, **kwargs)
        except sqlite3.OperationalError as e:
            self._after_lock_error(e)
            raise
        finally:
            self._end()

    def commit(self):
        try:
            super().commit()
        finally:
            self._end()

    def rollback(self):
        try:
            super().rollback()
        finally:
            self._end()

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self._end()

    def close(self):
        with _open_writes_lock:
            _open_writes.pop(id(self), None)
        super().close()


def get_db():
    """Return a thread-local SQLite connection, creating one if needed."""
    if not hasattr(_local, "connection") or _local.connection is None:
        _local.connection = sqlite3.connect(
            DB_PATH, timeout=30.0, factory=_Connection,
        )
        _local.connection.row_factory = sqlite3.Row
        _local.connection.execute("PRAGMA journal_mode=WAL")
        _local.connection.execute("PRAGMA busy_timeout=30000")
        _local.connection.execute("PRAGMA foreign_keys=ON")
        # Cut the WAL file back after a checkpoint. Without a limit it only
        # ever grows (it reached 9 GB when a checkpoint was blocked), which
        # also makes a restart's recovery slow.
        _local.connection.execute("PRAGMA journal_size_limit=67108864")
    return _local.connection


def close_db():
    """Close the thread-local connection if open."""
    conn = getattr(_local, "connection", None)
    if conn is not None:
        conn.close()
        _local.connection = None


_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL,
    applied_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS download_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    album_id INTEGER NOT NULL,
    album_title TEXT NOT NULL,
    artist_name TEXT NOT NULL,
    success INTEGER NOT NULL DEFAULT 1,
    partial INTEGER NOT NULL DEFAULT 0,
    manual INTEGER NOT NULL DEFAULT 0,
    track_title TEXT,
    timestamp REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS download_logs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    album_id INTEGER NOT NULL,
    album_title TEXT NOT NULL,
    artist_name TEXT NOT NULL,
    timestamp REAL NOT NULL,
    details TEXT DEFAULT '',
    failed_tracks TEXT DEFAULT '[]',
    total_file_size INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS failed_tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    album_id INTEGER,
    album_title TEXT DEFAULT '',
    artist_name TEXT DEFAULT '',
    cover_url TEXT DEFAULT '',
    album_path TEXT DEFAULT '',
    lidarr_album_path TEXT DEFAULT '',
    track_title TEXT NOT NULL,
    track_num INTEGER DEFAULT 0,
    reason TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS download_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    album_id INTEGER NOT NULL UNIQUE,
    position INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'downloading'))
);

CREATE INDEX IF NOT EXISTS idx_history_timestamp
    ON download_history(timestamp);
CREATE INDEX IF NOT EXISTS idx_history_album_id
    ON download_history(album_id);
CREATE INDEX IF NOT EXISTS idx_logs_timestamp
    ON download_logs(timestamp);
CREATE INDEX IF NOT EXISTS idx_queue_position
    ON download_queue(position);
"""


_LEGACY_TABLES = (
    "download_attempts", "download_logs", "failed_tracks",
    "download_queue", "download_history", "excluded_tracks", "banned_urls",
)


def _drop_legacy_tables(conn):
    """Drop tables from pre-versioned database so V1 schema can be applied.

    The old db.py (feature/track-history) created tables with incompatible
    columns (e.g. download_logs.log_type vs .type). Since there is no
    schema_version table, we know JSON files are the source of truth and
    these tables can be safely replaced.
    """
    existing = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    dropped = [t for t in _LEGACY_TABLES if t in existing]
    if dropped:
        logger.warning(
            "Dropping legacy tables from pre-versioned database: %s",
            ", ".join(dropped),
        )
        for table in dropped:
            if table not in _LEGACY_TABLES:
                continue
            # Table name from hardcoded allowlist; safe to interpolate.
            conn.execute("DROP TABLE IF EXISTS " + table)  # nosemgrep
        conn.commit()


def init_db():
    """Initialize the database schema, running migrations if needed."""
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = get_db()
    has_version_table = conn.execute(
        "SELECT name FROM sqlite_master"
        " WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if has_version_table is None:
        _drop_legacy_tables(conn)
        conn.executescript(_SCHEMA_V1)
        conn.execute(
            "INSERT INTO schema_version (version, applied_at)"
            " VALUES (?, ?)",
            (1, time.time()),
        )
        conn.commit()
        logger.info("Database initialized at schema version 1")
        _run_migrations(conn, 1)
    else:
        current = conn.execute(
            "SELECT version FROM schema_version"
            " ORDER BY version DESC LIMIT 1"
        ).fetchone()
        current_version = current[0] if current else 0
        _run_migrations(conn, current_version)
    _ensure_current_tables(conn)


def _ensure_current_tables(conn):
    """Idempotently ensure tables for the current schema exist.

    Safety net for databases that were marked as migrated to the current
    version but are missing tables (e.g. after a partial migration on a
    different Python/SQLite stack).
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS missing_albums_cache (
            album_id INTEGER PRIMARY KEY,
            foreign_album_id TEXT DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            artist_id INTEGER DEFAULT 0,
            artist_name TEXT DEFAULT '',
            release_date TEXT DEFAULT '',
            track_count INTEGER DEFAULT 0,
            missing_track_count INTEGER DEFAULT 0,
            cover_url TEXT DEFAULT '',
            raw_json TEXT NOT NULL DEFAULT '{}',
            synced_at REAL NOT NULL DEFAULT 0,
            sync_run_id INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_missing_release_date
            ON missing_albums_cache(release_date DESC);
        CREATE INDEX IF NOT EXISTS idx_missing_sync_run
            ON missing_albums_cache(sync_run_id);
        CREATE TABLE IF NOT EXISTS sync_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            status TEXT NOT NULL DEFAULT 'idle',
            last_full_sync_at REAL DEFAULT 0,
            last_attempt_at REAL DEFAULT 0,
            last_error TEXT DEFAULT '',
            current_page INTEGER DEFAULT 0,
            total_pages INTEGER DEFAULT 0,
            total_records INTEGER DEFAULT 0,
            synced_records INTEGER DEFAULT 0,
            current_run_id INTEGER DEFAULT 0
        );
        INSERT OR IGNORE INTO sync_state (id, status) VALUES (1, 'idle');
        -- History groups by (album_id, track_title) and the backoff counts
        -- failures per title; here rather than in a migration so existing
        -- databases get it without a schema bump.
        CREATE INDEX IF NOT EXISTS idx_track_dl_album_title_ts
            ON track_downloads(album_id, track_title, timestamp);
    """)
    conn.execute(_DOWNLOAD_CLIENT_JOBS_DDL)
    conn.execute(_ALBUM_SOURCE_HINTS_DDL)
    conn.execute(_EXCLUDED_ALBUMS_DDL)
    conn.commit()


def _migrate_v1_to_v2(conn):
    """Replace download_history + failed_tracks with track_downloads.

    Drops all old data (no track-level info to preserve) and recreates
    download_logs without the failed_tracks column.
    """
    conn.execute("DROP TABLE IF EXISTS download_history")
    conn.execute("DROP TABLE IF EXISTS failed_tracks")
    conn.execute("DROP TABLE IF EXISTS download_logs")

    conn.execute("""
        CREATE TABLE track_downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            album_id INTEGER NOT NULL,
            album_title TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            track_title TEXT NOT NULL,
            track_number INTEGER NOT NULL DEFAULT 0,
            success INTEGER NOT NULL DEFAULT 0,
            error_message TEXT DEFAULT '',
            youtube_url TEXT DEFAULT '',
            youtube_title TEXT DEFAULT '',
            match_score REAL DEFAULT 0.0,
            duration_seconds INTEGER DEFAULT 0,
            album_path TEXT DEFAULT '',
            lidarr_album_path TEXT DEFAULT '',
            cover_url TEXT DEFAULT '',
            timestamp REAL NOT NULL
        )
    """)

    conn.execute(
        "CREATE INDEX idx_track_dl_album_id"
        " ON track_downloads(album_id)"
    )
    conn.execute(
        "CREATE INDEX idx_track_dl_album_id_success"
        " ON track_downloads(album_id, success)"
    )
    conn.execute(
        "CREATE INDEX idx_track_dl_timestamp"
        " ON track_downloads(timestamp)"
    )
    conn.execute(
        "CREATE INDEX idx_track_dl_youtube_url"
        " ON track_downloads(youtube_url)"
    )

    conn.execute("""
        CREATE TABLE download_logs (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            album_id INTEGER NOT NULL,
            album_title TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            timestamp REAL NOT NULL,
            details TEXT DEFAULT '',
            total_file_size INTEGER DEFAULT 0
        )
    """)

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_logs_timestamp"
        " ON download_logs(timestamp)"
    )


def _migrate_v2_to_v3(conn):
    """Add AcoustID fingerprint columns to track_downloads."""
    conn.execute(
        "ALTER TABLE track_downloads"
        " ADD COLUMN acoustid_fingerprint_id TEXT DEFAULT ''"
    )
    conn.execute(
        "ALTER TABLE track_downloads"
        " ADD COLUMN acoustid_score REAL DEFAULT 0.0"
    )
    conn.execute(
        "ALTER TABLE track_downloads"
        " ADD COLUMN acoustid_recording_id TEXT DEFAULT ''"
    )
    conn.execute(
        "ALTER TABLE track_downloads"
        " ADD COLUMN acoustid_recording_title TEXT DEFAULT ''"
    )


def _migrate_v3_to_v4(conn):
    """Add banned_urls table and deleted column to track_downloads."""
    conn.execute("""
        CREATE TABLE banned_urls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            youtube_url TEXT NOT NULL,
            youtube_title TEXT,
            album_id INTEGER NOT NULL,
            album_title TEXT,
            artist_name TEXT,
            track_title TEXT NOT NULL,
            track_number INTEGER,
            banned_at REAL NOT NULL,
            UNIQUE(youtube_url, album_id, track_title)
        )
    """)
    conn.execute(
        "CREATE INDEX idx_banned_urls_lookup"
        " ON banned_urls(album_id, track_title)"
    )
    conn.execute(
        "CREATE INDEX idx_banned_urls_timestamp"
        " ON banned_urls(banned_at)"
    )
    conn.execute(
        "ALTER TABLE track_downloads"
        " ADD COLUMN deleted INTEGER DEFAULT 0"
    )


def _migrate_v4_to_v5(conn):
    """Add candidate_attempts table and track context to download_logs."""
    conn.execute("""
        CREATE TABLE candidate_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            track_download_id INTEGER NOT NULL
                REFERENCES track_downloads(id),
            youtube_url TEXT DEFAULT '',
            youtube_title TEXT DEFAULT '',
            match_score REAL DEFAULT 0.0,
            duration_seconds INTEGER DEFAULT 0,
            outcome TEXT NOT NULL,
            acoustid_matched_id TEXT DEFAULT '',
            acoustid_matched_title TEXT DEFAULT '',
            acoustid_score REAL DEFAULT 0.0,
            expected_recording_id TEXT DEFAULT '',
            error_message TEXT DEFAULT '',
            timestamp REAL NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX idx_ca_track_dl_id"
        " ON candidate_attempts(track_download_id)"
    )
    conn.execute(
        "ALTER TABLE download_logs"
        " ADD COLUMN track_title TEXT DEFAULT ''"
    )
    conn.execute(
        "ALTER TABLE download_logs"
        " ADD COLUMN track_number INTEGER DEFAULT NULL"
    )
    conn.execute(
        "ALTER TABLE download_logs"
        " ADD COLUMN track_download_id INTEGER DEFAULT NULL"
    )


def _migrate_v5_to_v6(conn):
    """Add missing_albums_cache and sync_state tables.

    Uses IF NOT EXISTS / OR IGNORE so the migration is idempotent and
    cannot fail on a v5 DB that already has these tables (e.g. a partial
    prior run or a restored copy), which would otherwise block startup.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS missing_albums_cache (
            album_id INTEGER PRIMARY KEY,
            foreign_album_id TEXT DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            artist_id INTEGER DEFAULT 0,
            artist_name TEXT DEFAULT '',
            release_date TEXT DEFAULT '',
            track_count INTEGER DEFAULT 0,
            missing_track_count INTEGER DEFAULT 0,
            cover_url TEXT DEFAULT '',
            raw_json TEXT NOT NULL DEFAULT '{}',
            synced_at REAL NOT NULL,
            sync_run_id INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_missing_release_date"
        " ON missing_albums_cache(release_date DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_missing_sync_run"
        " ON missing_albums_cache(sync_run_id)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sync_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            status TEXT NOT NULL DEFAULT 'idle',
            last_full_sync_at REAL DEFAULT 0,
            last_attempt_at REAL DEFAULT 0,
            last_error TEXT DEFAULT '',
            current_page INTEGER DEFAULT 0,
            total_pages INTEGER DEFAULT 0,
            total_records INTEGER DEFAULT 0,
            synced_records INTEGER DEFAULT 0,
            current_run_id INTEGER DEFAULT 0
        )
    """)
    conn.execute(
        "INSERT OR IGNORE INTO sync_state (id, status) VALUES (1, 'idle')"
    )


def _migrate_v6_to_v7(conn):
    """Add download_client_jobs so SABnzbd-bridge jobs survive restarts."""
    conn.execute(_DOWNLOAD_CLIENT_JOBS_DDL)


def _migrate_v7_to_v8(conn):
    """Give each pre-existing YouTube playlist import a unique negative id.

    Playlist imports used to record every track under the shared sentinel
    ``album_id = 0``, which made their failed tracks un-retryable (the retry
    couldn't resolve a context) and collapsed distinct playlists together in
    the history. Reassign each existing ``album_id = 0`` group — keyed by
    (album_title, artist_name) — to its own negative id, matching the scheme
    new imports now use, in both track_downloads and download_logs so the two
    views stay consistent. Real Lidarr albums use positive ids and are
    untouched.
    """
    groups = conn.execute(
        "SELECT DISTINCT album_title, artist_name FROM track_downloads"
        " WHERE album_id = 0"
    ).fetchall()
    next_id = -1
    for row in groups:
        album_title, artist_name = row[0], row[1]
        conn.execute(
            "UPDATE track_downloads SET album_id = ?"
            " WHERE album_id = 0 AND album_title = ? AND artist_name = ?",
            (next_id, album_title, artist_name),
        )
        conn.execute(
            "UPDATE download_logs SET album_id = ?"
            " WHERE album_id = 0 AND album_title = ? AND artist_name = ?",
            (next_id, album_title, artist_name),
        )
        next_id -= 1


def _migrate_v8_to_v9(conn):
    """Add track_artist to track_downloads.

    Stores the per-track artist resolved for the search query (MusicBrainz
    recording artist-credit and/or iTunes), distinct from the Lidarr
    album-level artist_name column, so compilation ("Various Artists")
    tracks can be searched and retried with their real artist.
    """
    conn.execute(
        "ALTER TABLE track_downloads"
        " ADD COLUMN track_artist TEXT DEFAULT ''"
    )


def _migrate_v9_to_v10(conn):
    """Add source_format to track_downloads.

    Stores a human-readable summary of the YouTube source stream that was
    actually downloaded (format id, container, bitrate — e.g. "140 · m4a ·
    128 kbps"), so the download history / logs can show a per-track audio
    quality report.
    """
    conn.execute(
        "ALTER TABLE track_downloads"
        " ADD COLUMN source_format TEXT DEFAULT ''"
    )


def _migrate_v10_to_v11(conn):
    """Add force to download_queue.

    Marks a queue entry as explicitly requested by the user (manual "Add to
    Queue") rather than produced by the scheduler. Such an entry bypasses
    the per-track retry backoff, so asking for an album by hand always
    attempts every missing track right away.
    """
    conn.execute(
        "ALTER TABLE download_queue"
        " ADD COLUMN force INTEGER NOT NULL DEFAULT 0"
    )


def _migrate_v11_to_v12(conn):
    conn.execute(_ALBUM_SOURCE_HINTS_DDL)


_V13_COLUMNS = (
    ("recording_id", "TEXT DEFAULT ''"),
    ("video_id", "TEXT DEFAULT ''"),
    ("file_path", "TEXT DEFAULT ''"),
    ("file_size", "INTEGER DEFAULT 0"),
    ("reused_from", "INTEGER DEFAULT 0"),
)


def write_backup(dst_path):
    dst = sqlite3.connect(dst_path)
    try:
        get_db().backup(dst)
    finally:
        dst.close()


def _migrate_v13_to_v14(conn):
    conn.execute(_EXCLUDED_ALBUMS_DDL)


def _migrate_v12_to_v13(conn):
    """Identify each stored track so the same one is never fetched twice.

    ``recording_id`` is the MusicBrainz recording the row stands for,
    ``video_id`` the YouTube video it came from, ``file_path`` /
    ``file_size`` the file that was written and ``reused_from`` the
    ``track_downloads.id`` it was copied from instead of downloaded
    (0 = downloaded). Existing successes are backfilled from what they
    already carry: the AcoustID recording id and the video id inside the
    URL. Safe to run twice (columns are added only when missing and the
    backfill only fills empty values).
    """
    from utils import video_id_from_url

    have = {row[1] for row in conn.execute("PRAGMA table_info(track_downloads)")}
    for name, ddl in _V13_COLUMNS:
        if name not in have:
            conn.execute(f"ALTER TABLE track_downloads ADD COLUMN {name} {ddl}")
    conn.execute(
        "UPDATE track_downloads SET recording_id = acoustid_recording_id"
        " WHERE success = 1 AND COALESCE(recording_id, '') = ''"
        " AND COALESCE(acoustid_recording_id, '') != ''"
    )
    rows = conn.execute(
        "SELECT id, youtube_url FROM track_downloads"
        " WHERE success = 1 AND COALESCE(video_id, '') = ''"
        " AND COALESCE(youtube_url, '') != ''"
    ).fetchall()
    updates = [
        (vid, row[0]) for row in rows
        if (vid := video_id_from_url(row[1]))
    ]
    conn.executemany(
        "UPDATE track_downloads SET video_id = ? WHERE id = ?", updates,
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_track_dl_recording_id"
        " ON track_downloads(recording_id) WHERE recording_id != ''"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_track_dl_video_id"
        " ON track_downloads(video_id) WHERE video_id != ''"
    )


def _run_migrations(conn, current_version):
    """Run any pending schema migrations sequentially."""
    migrations = {
        2: _migrate_v1_to_v2,
        3: _migrate_v2_to_v3,
        4: _migrate_v3_to_v4,
        5: _migrate_v4_to_v5,
        6: _migrate_v5_to_v6,
        7: _migrate_v6_to_v7,
        8: _migrate_v7_to_v8,
        9: _migrate_v8_to_v9,
        10: _migrate_v9_to_v10,
        11: _migrate_v10_to_v11,
        12: _migrate_v11_to_v12,
        13: _migrate_v12_to_v13,
        14: _migrate_v13_to_v14,
    }
    pending = [v for v in sorted(migrations) if current_version < v]
    if pending:
        logger.info(
            "Upgrading database schema v%d \u2192 v%d\u2026",
            current_version, pending[-1],
        )
    for version in sorted(migrations):
        if current_version < version:
            logger.debug(
                "Running migration to schema version %d...", version
            )
            try:
                conn.execute("BEGIN")
                migrations[version](conn)
                conn.execute(
                    "INSERT INTO schema_version (version, applied_at)"
                    " VALUES (?, ?)",
                    (version, time.time()),
                )
                conn.commit()
                logger.debug("Migration to version %d complete", version)
            except Exception:
                conn.rollback()
                logger.error(
                    "Migration to version %d failed, rolled back",
                    version, exc_info=True,
                )
                raise
