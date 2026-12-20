"""Flask application with thin route handlers.

All business logic lives in extracted modules. This file defines
routes, request parsing, and response formatting.
"""

import json
import logging
import os
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
)

import ytdlp_update

ytdlp_update.activate()

import auth
import db
import download_client
import models
from config import (
    ALLOWED_CONFIG_KEYS,
    AUTH_CONFIG_KEYS,
    SECRET_CONFIG_KEYS,
    SECRET_MASK,
    coerce_config_value,
    load_config,
    update_config,
)
from downloader import (
    cookiefile_for_ytdlp,
    ffmpeg_status,
    inspect_cookies_file,
    inspect_cookies_text,
    get_ytdlp_version,
    list_video_formats,
    preload_ytdlp_plugins_quietly,
)
from lidarr import get_missing_albums, lidarr_request
from metadata import get_itunes_tracks
from processing import (
    _compute_deferred_tracks,
    _track_number,
    _track_retry_at,
    any_download_active,
    download_process,
    get_download_status,
    process_download_queue,
    queue_lock,
    restart_pending,
    skip_track,
    stop_download,
)
import processing
import scheduler
from scheduler import run_scheduler, setup_scheduler
import explore_routes
import library
import lidarr_sync
import manual_download
import queue_eta
from utils import (
    DOWNLOAD_DIR,
    InvalidRequestBody,
    _is_safe_stream_url,
    _json_object,
    _str_field,
    _validate_target_path,
    _validate_youtube_url,
    _YtdlpSilentLogger,
    check_rate_limit,
    format_bytes,
    host_is_allowed,
    parse_allowed_hosts,
    rate_limit_store,
    sanitize_filename,
    thread_stacks,
)
import vpn
import youtube_import
from youtube_import import _watch_wakeup
import logutil
from version import USER_AGENT, VERSION

logutil.setup_logging(logging.INFO)
logger = logging.getLogger(__name__)

log = logging.getLogger("werkzeug")
log.setLevel(logging.ERROR)
try:
    import flask.cli
    flask.cli.show_server_banner = lambda *a, **k: None
except Exception:
    pass

app = Flask(__name__)
app.register_blueprint(download_client.bp)
app.register_blueprint(youtube_import.bp)
app.register_blueprint(explore_routes.bp)
app.register_blueprint(manual_download.bp)
app.register_blueprint(vpn.bp)


@app.errorhandler(InvalidRequestBody)
def _invalid_request_body(exc):
    message = str(exc)
    return jsonify({"success": False, "message": message, "error": message}), 400


# Optional Host allow-list (comma-separated), a defence against DNS rebinding:
# empty keeps the historical behaviour of answering to any Host.
ALLOWED_HOSTS = parse_allowed_hosts(os.getenv("ALLOWED_HOSTS", ""))


@app.before_request
def _reject_unknown_host():
    if host_is_allowed(request.host, ALLOWED_HOSTS):
        return None
    logger.warning(
        "Refused a request for host %r; add it to ALLOWED_HOSTS to allow it",
        request.host[:100],
    )
    return _text_error("Host not allowed", 400)


@app.before_request
def _reject_cross_site_writes():
    """Refuse state-changing requests sent by another website (CSRF).

    There is no login, so any page the user visits could otherwise POST
    to the app on the LAN — form uploads and empty bodies skip the CORS
    preflight (backup restore, config import, restart, clear queue...).
    Browsers always label those requests with Sec-Fetch-Site and/or
    Origin; Lidarr's server-side SABnzbd/Newznab calls send neither, so
    they pass. X-Forwarded-Host covers proxies that rewrite Host (a page
    can't set that header on a cross-site request without a preflight).
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    cross_site = request.headers.get("Sec-Fetch-Site") == "cross-site"
    origin = request.headers.get("Origin")
    if origin is not None and not cross_site:
        forwarded = request.headers.get("X-Forwarded-Host", "")
        allowed = {request.host, forwarded.split(",")[0].strip()} - {""}
        cross_site = urllib.parse.urlparse(origin).netloc not in allowed
    if cross_site:
        logger.warning(
            "Blocked cross-site %s %s (Origin: %s)",
            request.method, request.path, origin or "-",
        )
        return jsonify({
            "success": False, "message": "Cross-site request refused",
        }), 403
    return None


auth.init_app(app)


@app.after_request
def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


def _is_album_id(value):
    return type(value) is int and value > 0


def _coerce_config_updates(incoming):
    updates = {}
    skipped = []
    for key, value in incoming.items():
        if key not in ALLOWED_CONFIG_KEYS:
            skipped.append(key)
            continue
        if key in SECRET_CONFIG_KEYS and value == SECRET_MASK:
            continue  # the mask round-tripped: keep the stored secret
        try:
            updates[key] = coerce_config_value(key, value)
        except ValueError as exc:
            raise InvalidRequestBody(str(exc)) from None
    return updates, skipped


def _public_config(cfg):
    cfg.pop("lidarr_api_key", None)
    for key in AUTH_CONFIG_KEYS:
        cfg.pop(key, None)
    for key in SECRET_CONFIG_KEYS:
        if cfg.get(key):
            cfg[key] = SECRET_MASK
    return cfg


def _unmasked(value):
    return None if value == SECRET_MASK else value


def _toggle_config(key, default):
    def mutate(cfg):
        cfg[key] = not cfg.get(key, default)

    return update_config(mutate)[key]


@app.context_processor
def inject_version():
    cfg = load_config()
    # Validated as #rrggbb / an enum in config.py: safe to write into <head>.
    return {
        "APP_VERSION": VERSION,
        "UI_ACCENT": cfg.get("ui_accent", "#7c5cff"),
        "UI_AURA_MODE": cfg.get("ui_aura_mode", "cover"),
        "AUTH_USER": auth.signed_in_user(cfg),
    }


@app.teardown_appcontext
def teardown_db(exception):
    db.close_db()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/downloads")
def downloads():
    return render_template("downloads.html")


@app.route("/settings")
def settings():
    return render_template("settings.html")


@app.route("/setup")
def setup():
    return render_template("setup.html")


@app.route("/logs")
def logs():
    return render_template("logs.html")


@app.route("/insights")
def insights():
    return render_template("insights.html")


@app.route("/add")
def add_music():
    query = (request.args.get("q") or "").strip()
    return redirect("/explore" + (f"?q={urllib.parse.quote(query)}" if query else ""), code=301)


def _library_error(e):
    return jsonify({"success": False, "message": e.message}), e.status


@app.route("/api/library/options")
def api_library_options():
    try:
        return jsonify({"success": True, **library.get_add_options()})
    except library.LibraryError as e:
        return _library_error(e)


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(
        os.path.join(app.root_path, "static"),
        "favicon.svg",
        mimetype="image/svg+xml",
    )


_PWA_MANIFEST = {
    "name": "Lidarr YouTube Downloader",
    "short_name": "Lidarr YT",
    "description": (
        "Download missing albums from YouTube into your Lidarr library."
    ),
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#07070c",
    "theme_color": "#07070c",
    "icons": [
        {
            "src": "/static/favicon.svg",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any",
        },
        {
            "src": "/static/icon-192.png",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": "/static/icon-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": "/static/icon-maskable-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "maskable",
        },
    ],
}

# Minimal service worker: a no-op fetch handler is enough for the browser
# to treat the app as installable, without intercepting requests (so SSE
# progress streams and audio range requests keep working untouched).
_SERVICE_WORKER_JS = (
    "self.addEventListener('install', () => self.skipWaiting());\n"
    "self.addEventListener('activate', (e) =>"
    " e.waitUntil(self.clients.claim()));\n"
    "self.addEventListener('fetch', () => {});\n"
)


@app.route("/manifest.webmanifest")
def pwa_manifest():
    return Response(
        json.dumps(_PWA_MANIFEST),
        mimetype="application/manifest+json",
    )


@app.route("/sw.js")
def service_worker():
    resp = Response(_SERVICE_WORKER_JS, mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/api/health")
@app.route("/health")
def api_health():
    """Lightweight liveness/readiness probe (no external calls)."""
    try:
        db.get_db().execute("SELECT 1")
        db_ok = True
    except Exception:
        db_ok = False
    status = "ok" if db_ok else "degraded"
    try:
        audio = ffmpeg_status(DOWNLOAD_DIR or None)
    except Exception:
        audio = {"ok": None}
    return jsonify(
        {
            "status": status,
            "version": VERSION,
            "db": db_ok,
            "ffmpeg_ok": audio.get("ok"),
        }
    ), (200 if db_ok else 503)


@app.route("/api/ffmpeg/status")
def api_ffmpeg_status():
    """Whether audio conversion works here, and what the user can do if not.

    The probe result alone is an errno in a log; this endpoint is what the
    Settings page shows so the problem is actionable instead of cryptic.
    """
    refresh = request.args.get("refresh") == "1"
    if refresh:
        client_ip = request.remote_addr or "unknown"
        if not check_rate_limit(
            f"ffmpeg_probe:{client_ip}", rate_limit_store,
            window=10, max_requests=3,
        ):
            return jsonify(
                {"success": False, "message": "Too many requests"}
            ), 429
    try:
        return jsonify(ffmpeg_status(DOWNLOAD_DIR or None, refresh=refresh))
    except Exception as exc:
        logger.warning("ffmpeg status check failed: %s", exc)
        return jsonify({"ok": None, "summary": "Could not check ffmpeg."}), 500


def _reschedule_if_changed(updates):
    """Re-register the scheduler job so a new interval applies without a restart."""
    if "scheduler_interval" in updates or "scheduler_enabled" in updates:
        setup_scheduler()


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "GET":
        return jsonify(_public_config(load_config()))
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"config:{client_ip}", rate_limit_store, window=5, max_requests=3
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    updates, _ = _coerce_config_updates(_json_object())
    partial_before = bool(load_config().get("sync_partial_albums"))
    update_config(lambda cfg: cfg.update(updates))
    _reschedule_if_changed(updates)
    if bool(load_config().get("sync_partial_albums")) != partial_before:
        lidarr_sync.trigger_sync()
    if updates.get("yt_watch_playlists"):
        _watch_wakeup.set()
    return jsonify({"success": True})


@app.route("/api/config/export")
def api_config_export():
    config = _public_config(load_config())
    config.pop("path_conflict", None)
    for key in SECRET_CONFIG_KEYS:
        config.pop(key, None)
    formatted = json.dumps(config, indent=2, ensure_ascii=False)
    response = Response(formatted, mimetype="application/json")
    response.headers["Content-Disposition"] = "attachment; filename=config.json"
    return response


@app.route("/api/config/import", methods=["POST"])
def api_config_import():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"config_import:{client_ip}", rate_limit_store, window=10, max_requests=2
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    if "file" in request.files:
        file = request.files["file"]
        try:
            content = file.read().decode("utf-8")
            incoming = json.loads(content)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            return jsonify({"success": False, "message": f"Invalid JSON: {e}"}), 400
    elif request.is_json:
        incoming = request.get_json(silent=True)
    else:
        return jsonify({"success": False, "message": "No config data provided"}), 400
    if not isinstance(incoming, dict):
        return jsonify(
            {"success": False, "message": "Config must be a JSON object"}
        ), 400
    updates, skipped_keys = _coerce_config_updates(incoming)
    applied_keys = list(updates)
    update_config(lambda cfg: cfg.update(updates))
    _reschedule_if_changed(updates)
    return jsonify(
        {
            "success": True,
            "applied": len(applied_keys),
            "skipped": len(skipped_keys),
            "message": (
                f"Imported {len(applied_keys)} settings."
                f" {len(skipped_keys)} keys skipped."
            ),
        }
    )


@app.route("/api/backup/export")
def api_backup_export():
    """Download a consistent SQLite backup of the whole app database."""
    db_dir = os.path.dirname(db.DB_PATH) or None
    fd, tmp = tempfile.mkstemp(suffix=".db", dir=db_dir)
    os.close(fd)
    try:
        db.write_backup(tmp)
    except Exception as e:
        logger.error("Backup export failed: %s", e, exc_info=True)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return jsonify({"success": False, "message": "Backup failed"}), 500
    ts = time.strftime("%Y%m%d-%H%M%S")
    resp = send_file(
        tmp,
        as_attachment=True,
        download_name=f"lidarr-yt-backup-{ts}.db",
        mimetype="application/octet-stream",
    )

    @resp.call_on_close
    def _cleanup_backup_tmp():
        try:
            os.remove(tmp)
        except OSError:
            pass

    return resp


@app.route("/api/backup/import", methods=["POST"])
def api_backup_import():
    """Restore the app database from an uploaded backup, then restart.

    Validates the upload is a sound SQLite database with our schema before
    replacing the live DB, refuses while a download is active, and restarts
    so every worker reconnects to the new database.
    """
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"backup_import:{client_ip}", rate_limit_store, window=30, max_requests=2
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    if any_download_active():
        return jsonify({
            "success": False,
            "message": "A download is in progress. Stop it before restoring.",
        }), 409
    if "file" not in request.files:
        return jsonify({"success": False, "message": "No file uploaded"}), 400

    db_dir = os.path.dirname(db.DB_PATH) or "."
    fd, tmp = tempfile.mkstemp(suffix=".db", dir=db_dir)
    os.close(fd)
    valid = False
    reason = "Not a valid Lidarr-YT backup database."
    try:
        request.files["file"].save(tmp)
        con = sqlite3.connect(tmp)
        try:
            integrity = con.execute("PRAGMA integrity_check").fetchone()
            ver_row = con.execute(
                "SELECT version FROM schema_version"
                " ORDER BY version DESC LIMIT 1"
            ).fetchone()
            tables = {
                row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        finally:
            con.close()
        if not (integrity and integrity[0] == "ok"):
            reason = "Backup file is corrupted."
        elif not ver_row or not isinstance(ver_row[0], int):
            reason = "Not a valid Lidarr-YT backup database."
        elif ver_row[0] < 1 or ver_row[0] > db.SCHEMA_VERSION:
            reason = (
                "Backup schema version %s is not supported by this "
                "version of the app." % ver_row[0]
            )
        elif any(
            ver_row[0] >= since and table not in tables
            for table, since in db.CORE_TABLES_SINCE.items()
        ):
            # Would pass the version check, then crash-loop at startup.
            reason = "Not a valid Lidarr-YT backup database."
        else:
            valid = True
    except sqlite3.DatabaseError:
        valid = False
    except Exception as e:
        logger.error("Backup validation failed: %s", e, exc_info=True)
        valid = False
    if not valid:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return jsonify({"success": False, "message": reason}), 400

    try:
        # Swap the live DB. Drop this thread's connection, put the restored
        # file in place, then clear the WAL/SHM sidecars *last* — the
        # restored backup is self-contained (checkpointed by .backup()), so
        # any leftover sidecar belongs to the old database and must not be
        # replayed against the new file. A restart follows immediately, so
        # background threads still holding old connections are torn down.
        db.close_db()
        os.replace(tmp, db.DB_PATH)
        for ext in ("-wal", "-shm"):
            try:
                os.remove(db.DB_PATH + ext)
            except OSError:
                pass
    except Exception as e:
        logger.error("Backup restore failed: %s", e, exc_info=True)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return jsonify({"success": False, "message": "Restore failed"}), 500

    def _do_restart():
        time.sleep(0.8)
        _exec_restart()

    threading.Thread(target=_do_restart, daemon=True).start()
    return jsonify({"success": True, "restart_required": True})


@app.route("/api/download-client/info")
def api_download_client_info():
    """Connection details for configuring this app inside Lidarr."""
    cfg = load_config()
    return jsonify(
        {
            "enabled": bool(cfg.get("download_client_enabled")),
            "api_key": cfg.get("download_client_api_key", ""),
            "category": cfg.get("download_client_category", "music"),
            "newznab_path": "/api/newznab/api",
            "sabnzbd_path": "/api/sabnzbd/api",
            "port": int(os.environ.get("FLASK_PORT", "5000")),
        }
    )


@app.route("/api/download-client/toggle", methods=["POST"])
def api_download_client_toggle():
    def mutate(cfg):
        cfg["download_client_enabled"] = not cfg.get(
            "download_client_enabled", False
        )
        if cfg["download_client_enabled"] and not cfg.get(
            "download_client_api_key"
        ):
            cfg["download_client_api_key"] = uuid.uuid4().hex

    config = update_config(mutate)
    return jsonify(
        {
            "enabled": config["download_client_enabled"],
            "api_key": config.get("download_client_api_key", ""),
        }
    )


@app.route("/api/download-client/generate-key", methods=["POST"])
def api_download_client_generate_key():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"dc_key:{client_ip}", rate_limit_store, window=5, max_requests=3
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    new_key = uuid.uuid4().hex
    update_config(lambda cfg: cfg.update({"download_client_api_key": new_key}))
    return jsonify({"success": True, "api_key": new_key})


@app.route("/api/pot-provider/test", methods=["POST"])
def api_pot_provider_test():
    import requests as http_requests

    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"pot_test:{client_ip}", rate_limit_store, window=5, max_requests=3
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    payload = _json_object()
    url = (
        _str_field(payload, "url", nullable=True)
        or load_config().get("yt_pot_provider_url", "")
    ).strip()
    if not url:
        return jsonify({"success": False, "message": "No provider URL set"})
    if not url.startswith(("http://", "https://")):
        return jsonify(
            {"success": False, "message": "URL must start with http:// or https://"}
        )
    base = url.rstrip("/")
    try:
        resp = http_requests.get(base + "/ping", timeout=5)
    except http_requests.RequestException as exc:
        return jsonify(
            {"success": False, "message": f"Provider not reachable: {exc}"}
        )
    if resp.status_code != 200:
        return jsonify({
            "success": False,
            "message": f"Provider returned HTTP {resp.status_code} on /ping",
        })
    try:
        info = resp.json()
    except ValueError:
        info = None
    # A bgutil POT provider's /ping returns JSON describing the server; any
    # other 200 (a reverse proxy, a different service) is not a usable
    # provider even though it is "reachable".
    bgutil_keys = ("version", "server_uptime", "token_ttl_hours")
    if not isinstance(info, dict) or not any(k in info for k in bgutil_keys):
        return jsonify({
            "success": False,
            "message": (
                "Reachable, but the response is not a bgutil POT provider"
                " (unexpected /ping payload). Check the URL and port."
            ),
        })
    version = info.get("version", "unknown")
    return jsonify({
        "success": True,
        "message": f"bgutil POT provider OK (version {version})",
    })


@app.route("/api/test-connection")
def api_test_connection():
    system = lidarr_request("system/status")
    if "error" in system:
        return jsonify({"status": "error", "message": system["error"]})
    return jsonify(
        {
            "status": "success" if "version" in system else "error",
            "lidarr_version": system.get("version", "Unknown"),
        }
    )


@app.route("/api/notifications/test/telegram", methods=["POST"])
def api_notifications_test_telegram():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"notif_test_tg:{client_ip}",
        rate_limit_store,
        window=10,
        max_requests=3,
    ):
        return jsonify(
            {"success": False, "message": "Too many test requests"}
        ), 429
    payload = _json_object()
    bot_token = _unmasked(_str_field(payload, "bot_token", nullable=True))
    chat_id = _str_field(payload, "chat_id", nullable=True)
    if not bot_token or not chat_id:
        cfg = load_config()
        bot_token = bot_token or cfg.get("telegram_bot_token", "")
        chat_id = chat_id or cfg.get("telegram_chat_id", "")
    from notifications import send_telegram_test
    result = send_telegram_test(bot_token, chat_id)
    status_code = 200 if result.get("success") else 400
    return jsonify({
        "success": result.get("success", False),
        "message": (
            "Test message sent successfully"
            if result.get("success")
            else result.get("error", "Unknown error")
        ),
    }), status_code


@app.route("/api/notifications/test/discord", methods=["POST"])
def api_notifications_test_discord():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"notif_test_dc:{client_ip}",
        rate_limit_store,
        window=10,
        max_requests=3,
    ):
        return jsonify(
            {"success": False, "message": "Too many test requests"}
        ), 429
    payload = _json_object()
    webhook_url = _unmasked(
        _str_field(payload, "webhook_url", nullable=True)
    )
    if not webhook_url:
        webhook_url = load_config().get("discord_webhook_url", "")
    if not webhook_url.startswith(("http://", "https://")):
        return jsonify({
            "success": False,
            "message": "Webhook URL must start with http:// or https://",
        }), 400
    from notifications import send_discord_test
    result = send_discord_test(webhook_url)
    status_code = 200 if result.get("success") else 400
    return jsonify({
        "success": result.get("success", False),
        "message": (
            "Test message sent successfully"
            if result.get("success")
            else result.get("error", "Unknown error")
        ),
    }), status_code


@app.route("/api/notifications/test/ntfy", methods=["POST"])
def api_notifications_test_ntfy():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"notif_test_ntfy:{client_ip}",
        rate_limit_store,
        window=10,
        max_requests=3,
    ):
        return jsonify(
            {"success": False, "message": "Too many test requests"}
        ), 429
    payload = _json_object()
    topic = _str_field(payload, "topic", nullable=True)
    server_url = _str_field(payload, "server_url", nullable=True)
    token = _unmasked(payload.get("token"))
    priority = payload.get("priority")
    cfg = load_config()
    saved_url = cfg.get("ntfy_url", "https://ntfy.sh")
    if not topic or not server_url:
        topic = topic or cfg.get("ntfy_topic", "")
        server_url = server_url or saved_url
        if priority is None:
            priority = cfg.get("ntfy_priority", "default")
    # The saved token only ever goes to the saved server, masked or not.
    if token is None and server_url.rstrip("/") == saved_url.rstrip("/"):
        token = cfg.get("ntfy_token", "")
    if not topic:
        return jsonify({
            "success": False,
            "message": "Missing Ntfy topic",
        }), 400
    if not server_url.startswith(("http://", "https://")):
        return jsonify({
            "success": False,
            "message": "Server URL must start with http:// or https://",
        }), 400
    from notifications import send_ntfy_test
    result = send_ntfy_test(server_url, topic, token=token, priority=priority)
    status_code = 200 if result.get("success") else 400
    return jsonify({
        "success": result.get("success", False),
        "message": (
            "Test message sent successfully"
            if result.get("success")
            else result.get("error", "Unknown error")
        ),
    }), status_code


@app.route("/api/notifications/test/apprise", methods=["POST"])
def api_notifications_test_apprise():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"notif_test_apprise:{client_ip}",
        rate_limit_store,
        window=10,
        max_requests=3,
    ):
        return jsonify(
            {"success": False, "message": "Too many test requests"}
        ), 429
    urls = _unmasked(_str_field(_json_object(), "urls", nullable=True))
    if not urls:
        urls = load_config().get("apprise_urls", "")
    from notifications import send_apprise_test
    result = send_apprise_test(urls)
    status_code = 200 if result.get("success") else 400
    return jsonify({
        "success": result.get("success", False),
        "message": (
            result.get("error") or "Test message sent successfully"
            if result.get("success")
            else result.get("error", "Unknown error")
        ),
    }), status_code


@app.route("/api/missing-albums")
def api_missing_albums():
    return jsonify(get_missing_albums())


@app.route("/api/albums/excluded")
def api_excluded_albums():
    return jsonify(models.get_excluded_albums())


@app.route("/api/albums/<int:album_id>/exclude", methods=["POST"])
def api_exclude_album(album_id):
    if models.is_album_excluded(album_id):
        return jsonify({"success": False, "message": "Already excluded"}), 409
    album = models.get_cached_album(album_id)
    if not album:
        return jsonify({"success": False, "message": "Album not found"}), 404
    with queue_lock:
        downloading = download_process.get("album_id") == album_id
    if downloading or processing.is_album_active(album_id):
        return jsonify(
            {"success": False, "message": "The album is downloading now"}
        ), 409
    models.exclude_album(album_id, album["title"], album["artist_name"])
    download_client.cancel_queued(album_id)
    return jsonify({"success": True})


@app.route("/api/albums/<int:album_id>/include", methods=["POST"])
def api_include_album(album_id):
    if not models.include_album(album_id):
        return jsonify({"success": False, "message": "Not excluded"}), 404
    return jsonify({"success": True})


@app.route("/api/sync/status")
def api_sync_status():
    state = models.get_sync_state()
    state["cached_count"] = models.count_cached_missing_albums()
    return jsonify(state)


@app.route("/api/sync/refresh", methods=["POST"])
def api_sync_refresh():
    started = lidarr_sync.trigger_sync()
    return jsonify({"started": started})


COOKIES_PATH = "/config/cookies.txt"
COOKIES_MAX_BYTES = 2 * 1024 * 1024


@app.route("/api/cookies/upload", methods=["POST"])
def api_cookies_upload():
    if "file" not in request.files:
        return jsonify({"success": False, "message": "No file uploaded"}), 400
    file = request.files["file"]
    raw = file.read()
    if not raw:
        return jsonify({"success": False, "message": "Uploaded file is empty"}), 400
    if len(raw) > COOKIES_MAX_BYTES:
        return jsonify(
            {"success": False, "message": "Cookies file too large (>2MB)"}
        ), 400
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        return jsonify(
            {"success": False, "message": "Cookies file must be UTF-8 text"}
        ), 400
    if content.startswith("\ufeff"):
        content = content[1:]
    info = inspect_cookies_text(content)
    if not info["valid"]:
        return jsonify(
            {
                "success": False,
                "message": (
                    f"Not a usable cookies.txt: {info['reason']}."
                    " Export from your browser with a 'Get cookies.txt' extension."
                ),
            }
        ), 400
    if not info["header"]:
        content = "# Netscape HTTP Cookie File\n" + content
    tmp_path = f"{COOKIES_PATH}.upload"
    try:
        os.makedirs(os.path.dirname(COOKIES_PATH), exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(content)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, COOKIES_PATH)
    except OSError as e:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return jsonify(
            {"success": False, "message": f"Failed to write cookies file: {e}"}
        ), 500
    update_config(lambda cfg: cfg.update({"yt_cookies_file": COOKIES_PATH}))
    return jsonify({"success": True, "path": COOKIES_PATH, "size": len(raw)})


@app.route("/api/cookies/status")
def api_cookies_status():
    cfg = load_config()
    path = (cfg.get("yt_cookies_file") or "").strip()
    if not path:
        return jsonify({"configured": False, "exists": False, "path": ""})
    exists = os.path.exists(path)
    info = {"configured": True, "exists": exists, "path": path}
    if exists:
        try:
            info["size"] = os.path.getsize(path)
            info["mtime"] = int(os.path.getmtime(path))
        except OSError:
            pass
        check = inspect_cookies_file(path)
        info["valid"] = check["valid"]
        info["entries"] = check["entries"]
        info["reason"] = check["reason"]
    return jsonify(info)


@app.route("/api/cookies/test", methods=["POST"])
def api_cookies_test():
    """Probe YouTube with the configured cookies file.

    Resolves a known video so we can tell whether yt-dlp can extract
    media at all, and inspects the cookies for a signed-in YouTube
    session — which is what age-restricted ("Sign in to confirm your
    age") videos require.
    """
    cfg = load_config()
    path = (cfg.get("yt_cookies_file") or "").strip()
    if not path:
        return jsonify({"success": False, "message": "No cookies file configured"})
    if not os.path.exists(path):
        return jsonify(
            {"success": False, "message": f"Cookies file not found: {path}"}
        )
    # Mirror yt-dlp's own ``_has_auth_cookies``: a session counts as logged
    # in only when youtube.com has BOTH the LOGIN_INFO marker and one of the
    # SAPISID-family cookies it signs API requests with (SAPISIDHASH).
    # YouTube clears LOGIN_INFO when it rotates/invalidates a session while
    # the SAPISID cookies survive, so "SAPISID without LOGIN_INFO" is the
    # signature of a rotated session — worth its own diagnosis.
    # Parse with yt-dlp's own cookie jar (the same parser the download path
    # uses for ``cookiefile``): it understands the ``#HttpOnly_`` line
    # prefix browsers use for HttpOnly cookies — LOGIN_INFO is one, so a
    # naive "skip # comments" parser misreads real exports as logged out.
    check = inspect_cookies_file(path)
    if not check["valid"]:
        return jsonify({
            "success": False,
            "message": f"Cookies file is not usable: {check['reason']}.",
        })
    snapshot = cookiefile_for_ytdlp(path)
    if not snapshot:
        return jsonify({
            "success": False,
            "message": "Could not prepare a private copy of the cookies file.",
        })
    try:
        from yt_dlp.cookies import YoutubeDLCookieJar
        jar = YoutubeDLCookieJar(snapshot)
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception as e:
        return jsonify({
            "success": False,
            "message": f"Cannot parse cookies file: {str(e)[:200]}",
        })
    yt_cookie_names = {
        cookie.name for cookie in jar
        if "youtube.com" in (cookie.domain or "")
    }
    has_login_info = "LOGIN_INFO" in yt_cookie_names
    has_sapisid = bool(yt_cookie_names & {
        "SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID",
    })
    signed_in = has_login_info and has_sapisid
    try:
        import yt_dlp
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "cookiefile": snapshot,
            "extract_flat": False,
            **vpn.ytdlp_opts(),
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # "Me at the zoo" - first YouTube video, never region-locked.
            info = ydl.extract_info(
                "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                download=False,
            )
        formats = info.get("formats") or []
        if not formats:
            return jsonify(
                {"success": False, "message": "yt-dlp returned no formats"}
            )
        if signed_in:
            return jsonify({
                "success": True,
                "message": (
                    f"OK — signed in to YouTube ({len(formats)} formats)."
                    " Age-restricted videos should work."
                ),
            })
        if has_sapisid:
            # Account cookies survive rotation, LOGIN_INFO doesn't: this
            # file held a real login that YouTube has since rotated or
            # invalidated.
            return jsonify({
                "success": False,
                "message": (
                    f"Cookies work for public videos ({len(formats)} formats),"
                    " but the session is no longer logged in: the account"
                    " (SAPISID) cookies are present while youtube.com"
                    " LOGIN_INFO is missing — YouTube clears it when it"
                    " rotates or invalidates a session. Re-export fresh cookies"
                    " from a private/incognito window logged in to"
                    " youtube.com, then close that window so the browser"
                    " doesn't rotate them again."
                ),
            })
        return jsonify({
            "success": False,
            "message": (
                f"Cookies work for public videos ({len(formats)} formats)"
                " but have no youtube.com account cookies (LOGIN_INFO +"
                " SAPISID), so age-restricted ('Sign in to confirm your"
                " age') tracks will fail. Export cookies from a youtube.com"
                " tab while logged in to YouTube (a google.com export isn't"
                " enough)."
            ),
        })
    except Exception as e:
        msg = str(e)
        return jsonify({"success": False, "message": msg[:240]})


@app.route("/api/ytdlp/formats", methods=["POST"])
def api_ytdlp_formats():
    """List the audio formats yt-dlp exposes for a user-supplied video.

    Lets the Settings "yt-dlp Format Override" tester show the available
    format IDs (e.g. 141) for a pasted YouTube URL/ID.
    """
    payload = _json_object()
    url = _str_field(payload, "url", nullable=True)
    if not url:
        return jsonify(
            {"success": False, "message": "Enter a YouTube video URL or ID"}
        )
    # Allowlist YouTube hosts / bare ids before handing the URL to yt-dlp's
    # generic extractor, so this settings helper can't be used to probe
    # internal services (SSRF).
    safe_url = _validate_youtube_url(url)
    if not safe_url:
        return jsonify({
            "success": False,
            "message": "Enter a valid YouTube video URL or 11-character ID",
        })
    try:
        result = list_video_formats(safe_url)
    except Exception as e:
        return jsonify({"success": False, "message": str(e)[:240]})
    if not result.get("formats"):
        return jsonify(
            {"success": False, "message": "No audio formats found for this video"}
        )
    return jsonify({
        "success": True,
        "title": result.get("title", ""),
        "formats": result["formats"],
    })


@app.route("/api/album/<int:album_id>")
def api_album_details(album_id):
    album = lidarr_request(f"album/{album_id}")
    if not isinstance(album, dict) or "error" in album:
        return jsonify(album if isinstance(album, dict) else {"error": "Invalid response"}), 502
    if not album.get("tracks"):
        artist = (album.get("artist") or {}).get("artistName", "")
        title = album.get("title", "")
        album["tracks"] = (
            get_itunes_tracks(artist, title) if artist and title else []
        )
    return jsonify(album)


@app.route("/api/ytdlp/version")
def api_ytdlp_version():
    return jsonify({"version": get_ytdlp_version()})


def _update_ytdlp(latest=None):
    old_version = get_ytdlp_version()
    latest = latest or _get_ytdlp_pypi_version()
    if not latest:
        return None, None, "Could not reach PyPI"
    if ytdlp_update.version_key(latest) <= ytdlp_update.version_key(old_version):
        return old_version, old_version, None
    try:
        ytdlp_update.install(latest)
    except Exception as e:
        return None, None, str(e)[:500]
    return old_version, latest, None


@app.route("/api/ytdlp/update", methods=["POST"])
def api_ytdlp_update():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"ytdlp_update:{client_ip}", rate_limit_store, window=60, max_requests=1
    ):
        return jsonify(
            {
                "success": False,
                "message": "Update already in progress or rate limited",
            }
        ), 429
    old_version, new_version, error = _update_ytdlp()
    if error:
        return jsonify({"success": False, "message": error})
    updated = old_version != new_version
    return jsonify(
        {
            "success": True,
            "old_version": old_version,
            "new_version": new_version,
            "updated": updated,
            "restart_required": updated,
        }
    )


def _exec_restart():
    try:
        os.closerange(3, 65536)
    except Exception:
        pass
    os.execv(sys.executable, [sys.executable] + sys.argv)


@app.route("/api/restart", methods=["POST"])
def api_restart():
    if any_download_active():
        return jsonify(
            {
                "success": False,
                "message": "A download is in progress. Stop it before restarting.",
            }
        )

    def _do_restart():
        time.sleep(0.5)
        _exec_restart()

    threading.Thread(target=_do_restart, daemon=True).start()
    return jsonify({"success": True})


@app.route("/api/download/<int:album_id>", methods=["POST"])
def api_download(album_id):
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(f"download:{client_ip}", rate_limit_store):
        return jsonify(
            {
                "success": False,
                "message": "Too many requests, please slow down",
            }
        ), 429
    with queue_lock:
        current_id = download_process.get("album_id")
    if current_id == album_id:
        return jsonify({"success": False, "message": "Already in queue or downloading"})
    if models.is_album_excluded(album_id):
        return jsonify({"success": False, "message": "This album is set to never download"}), 409
    added = models.enqueue_album(album_id, force=True)
    if added:
        return jsonify({"success": True, "queued": True})
    return jsonify({"success": False, "message": "Already in queue or downloading"})


@app.route("/api/download/stop", methods=["POST"])
def api_download_stop():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"stop:{client_ip}", rate_limit_store, window=5, max_requests=3
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    body = request.get_json(silent=True)
    clear_queue = True
    if isinstance(body, dict) and "clear_queue" in body:
        if not isinstance(body["clear_queue"], bool):
            return jsonify(
                {"success": False, "message": "clear_queue must be a boolean"}
            ), 400
        clear_queue = body["clear_queue"]
    stop_download(clear_queue=clear_queue)
    return jsonify({"success": True})


@app.route("/api/download/skip-track", methods=["POST"])
def api_skip_track():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"skip_track:{client_ip}",
        rate_limit_store,
        window=5,
        max_requests=10,
    ):
        return jsonify({"error": "Too many requests"}), 429
    data = _json_object()
    track_index = data.get("track_index")
    if track_index is None:
        return jsonify({"error": "track_index required"}), 400
    if not isinstance(track_index, int):
        return jsonify({"error": "track_index must be an integer"}), 400
    # Delegate to processing so the skip targets the same download the
    # dashboard is showing (which may be a background client job).
    error = skip_track(track_index)
    if error is not None:
        message, status = error
        return jsonify({"error": message}), status
    return jsonify({"success": True})


@app.route("/api/download/status")
def api_download_status():
    return jsonify(get_download_status())


@app.route("/api/download/stream")
def api_download_stream():
    sse_timeout = 3600

    def generate():
        start_time = time.time()
        last_queue_json = None
        queue_data, queue_fp, queue_at = None, None, 0.0
        try:
            while True:
                if time.time() - start_time > sse_timeout:
                    break
                # Queue + Lidarr lookups run WITHOUT queue_lock: they do
                # blocking network I/O and must never stall the download
                # worker, stop or skip-track (which hold queue_lock).
                # Rebuild the queue only when its cheap fingerprint moves, or
                # every 10 s so titles Lidarr resolved later still appear.
                fp = models.queue_fingerprint()
                if fp != queue_fp or time.time() - queue_at > 10:
                    queue_data = _queue_items()
                    queue_fp, queue_at = fp, time.time()
                # Deep-copied snapshot of the live download state.
                status = get_download_status()
                tracks = status.get("tracks", [])
                total = len(tracks)
                done_count = sum(
                    1 for t in tracks
                    if t.get("status") in ("done", "failed", "skipped")
                )
                downloading = [
                    t for t in tracks if t.get("status") == "downloading"
                ]
                active_track = downloading[0] if downloading else None
                if active_track is None:
                    idx = status.get("current_track_index", -1)
                    if 0 <= idx < total:
                        active_track = tracks[idx]
                status["current_track_title"] = (
                    active_track.get("track_title", "") if active_track else ""
                )
                overall_percent = (
                    round(done_count / total * 100) if total > 0 else 0
                )
                status["progress"] = {
                    "current": done_count + (1 if active_track else 0),
                    "total": total,
                    "overall_percent": overall_percent,
                    "percent": (
                        active_track.get("progress_percent", "")
                        if active_track else ""
                    ),
                    "speed": (
                        active_track.get("progress_speed", "")
                        if active_track else ""
                    ),
                }
                data = {"status": status}
                # The queue can hold thousands of albums (issue #95): send it
                # only when it changed; clients keep the last one they got.
                queue_json = json.dumps(queue_data, sort_keys=True)
                if queue_json != last_queue_json:
                    data["queue"] = queue_data
                    last_queue_json = queue_json
                yield f"data: {json.dumps(data)}\n\n"
                time.sleep(1)
        except GeneratorExit:
            return

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/download/queue", methods=["GET"])
def api_get_queue():
    items = _queue_items()
    for item in items:
        item["cover"] = item.pop("cover_url")
    return jsonify(items)


# Lidarr lookups per queue render, only for albums missing_albums_cache
# doesn't know yet (e.g. just added from Explore); the rest show a
# placeholder until they move up (issue #95).
QUEUE_LIDARR_LOOKUPS = 20


def _queue_items():
    """Every queued album as {id, title, artist, cover_url, track_count}.

    Albums Lidarr can't resolve are listed as "Album #id" rather than hidden,
    so the queue the page shows always matches the count in /api/stats.
    """
    items = []
    lookups = 0
    for row in models.get_queue_details():
        item = {
            "id": row["album_id"],
            "title": row["title"],
            "artist": row["artist_name"],
            "cover_url": row["cover_url"],
            "track_count": row["track_count"],
        }
        if not item["title"] and lookups < QUEUE_LIDARR_LOOKUPS:
            lookups += 1
            album = manual_download._get_album_cached(row["album_id"])
            if "error" not in album:
                item.update(
                    title=album.get("title", ""),
                    artist=(album.get("artist") or {}).get("artistName", ""),
                    cover_url=next(
                        (
                            img.get("remoteUrl") or ""
                            for img in album.get("images", [])
                            if img.get("coverType") == "cover"
                        ),
                        "",
                    ),
                    track_count=(album.get("statistics") or {}).get(
                        "trackCount", 0
                    ),
                )
        if not item["title"]:
            item["title"] = f"Album #{row['album_id']}"
        items.append(item)
    return items


@app.route("/api/download/queue/<int:album_id>/tracks")
def api_queue_tracks(album_id):
    tracks = lidarr_request(f"track?albumId={album_id}")
    if isinstance(tracks, dict) and "error" in tracks:
        tracks = []
    if not tracks:
        album = manual_download._get_album_cached(album_id)
        if "error" not in album:
            artist = album.get("artist", {}).get("artistName", "")
            title = album.get("title", "")
            if artist and title:
                logger.debug(
                    "Lidarr tracks unavailable for album %d,"
                    " falling back to iTunes: %s - %s",
                    album_id,
                    artist,
                    title,
                )
                tracks = get_itunes_tracks(artist, title)
    try:
        deferred = _compute_deferred_tracks(album_id, tracks)
    except Exception:
        logger.debug(
            "Could not compute the retry schedule for album %s",
            album_id, exc_info=True,
        )
        deferred = {}
    result = []
    for i, t in enumerate(tracks):
        has_file = t.get("hasFile", False)
        item = {
            "title": t.get("title", ""),
            # The number the album run names this track's file with.
            "track_number": _track_number(t, tracks, i + 1),
            "has_file": has_file,
            "foreign_recording_id": t.get("foreignRecordingId", ""),
        }
        if not has_file:
            info = deferred.get(item["title"]) or {}
            item["failures"] = info.get("failures", 0)
            item["retry_at"] = info.get("retry_at")
            item["given_up"] = bool(info) and info.get("retry_at") is None
        result.append(item)
    return jsonify(result)


@app.route("/api/download/queue", methods=["POST"])
def api_add_to_queue():
    album_id = _json_object().get("album_id")
    if not _is_album_id(album_id):
        return jsonify(
            {"success": False, "message": "album_id must be a positive integer"}
        ), 400
    with queue_lock:
        current_id = download_process.get("album_id")
    if models.is_album_excluded(album_id):
        return jsonify({"success": False, "message": "This album is set to never download"}), 409
    if current_id != album_id:
        models.enqueue_album(album_id, force=True)
    return jsonify({"success": True, "queue_length": models.get_queue_length()})


@app.route("/api/download/queue/bulk", methods=["POST"])
def api_add_to_queue_bulk():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"bulk_queue:{client_ip}", rate_limit_store, window=10, max_requests=3
    ):
        return jsonify(
            {
                "success": False,
                "message": "Too many bulk requests, please slow down",
            }
        ), 429
    album_ids = _json_object().get("album_ids", [])
    if not isinstance(album_ids, list):
        return jsonify({"success": False, "message": "album_ids must be a list"}), 400
    added = 0
    with queue_lock:
        current_id = download_process.get("album_id")
    for album_id in album_ids:
        if (
            _is_album_id(album_id) and album_id != current_id
            and not models.is_album_excluded(album_id)
        ):
            if models.enqueue_album(album_id, force=True):
                added += 1
    return jsonify(
        {
            "success": True,
            "added": added,
            "queue_length": models.get_queue_length(),
        }
    )


@app.route("/api/download/queue/<int:album_id>", methods=["DELETE"])
def api_remove_from_queue(album_id):
    models.dequeue_album(album_id)
    download_client.cancel_queued(album_id)
    return jsonify({"success": True})


@app.route("/api/download/queue/clear", methods=["POST"])
def api_clear_queue():
    queued = [
        row["album_id"] for row in models.get_queue()
        if row["status"] == models.QUEUE_STATUS_QUEUED
    ]
    models.clear_queue(include_active=False)
    for album_id in queued:
        download_client.cancel_queued(album_id)
    return jsonify({"success": True})


@app.route("/api/download/queue/pause", methods=["POST"])
def api_pause_queue():
    return jsonify({"paused": _toggle_config("queue_paused", False)})


@app.route("/api/download/queue/reorder", methods=["PUT"])
def api_reorder_queue():
    new_order = _json_object().get("queue", [])
    if not isinstance(new_order, list) or not all(map(_is_album_id, new_order)):
        return jsonify(
            {"success": False, "message": "queue must be a list of album ids"}
        ), 400
    models.reorder_queue(new_order)
    return jsonify({"success": True})


@app.route("/api/download/history")
def api_download_history():
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 50, type=int)
    outcome = request.args.get("outcome") or None
    if outcome is not None and outcome not in models.HISTORY_OUTCOMES:
        return jsonify({"error": "Invalid outcome"}), 400
    q = request.args.get("q", "").strip()[:200] or None
    return jsonify(models.get_album_history(page, per_page, outcome, q))


@app.route("/api/download/history/clear", methods=["POST"])
def api_clear_history():
    models.clear_history()
    return jsonify({"success": True})


@app.route("/api/download/history/<int(signed=True):album_id>/tracks")
def api_album_tracks(album_id):
    # signed=True so a playlist import's negative album_id resolves here
    # too (issue #83), not just positive Lidarr album ids.
    return jsonify(models.get_track_downloads_for_album(album_id))


@app.route("/api/download/track/<int:track_id>", methods=["DELETE"])
def api_delete_track(track_id):
    track_data = models.mark_track_deleted(track_id)
    if track_data is None:
        return jsonify({"success": False, "error": "Track not found"}), 404

    file_deleted = False
    sanitized_track = sanitize_filename(track_data["track_title"])
    track_num = track_data["track_number"] or 0
    album_path = track_data["album_path"]
    base_name = f"{track_num:02d} - {sanitized_track}"
    folders = [album_path]
    # Negative ids are YouTube imports: their lidarr_album_path holds the source URL.
    if track_data["album_id"] > 0 and track_data.get("lidarr_album_path"):
        folders.insert(0, track_data["lidarr_album_path"])

    cfg = load_config()
    cfg_ext = cfg.get("audio_format", "mp3")
    audio_exts = [cfg_ext] + [e for e in ["mp3", "opus", "flac", "aac", "ogg", "m4a"] if e != cfg_ext]

    # The stored paths come from the database, which a restored backup can
    # rewrite: only ever touch files that really live under the configured
    # download / library folders (symlinks resolved).
    def contained(folder, name):
        path = os.path.join(folder, name)
        return path if folder and _validate_target_path(path, cfg) else None

    for folder in folders:
        if folder and not _validate_target_path(folder, cfg):
            logger.warning(
                "Not deleting track files outside the configured folders: %s",
                folder,
            )
    delete_failed = False
    for folder in folders:
        for ext in audio_exts:
            candidate = contained(folder, f"{base_name}.{ext}")
            if candidate is None:
                continue
            try:
                os.remove(candidate)
                file_deleted = True
                break
            except FileNotFoundError:
                continue
            except OSError:
                logger.error("Failed to delete track file: %s", candidate, exc_info=True)
                delete_failed = True
                break
        if file_deleted or delete_failed:
            break
    if not file_deleted:
        logger.warning("Track file not found for deletion: %s/%s.*", " | ".join(folders), base_name)
    for folder in folders:
        for sidecar in (".xml", ".lrc"):
            candidate = contained(folder, base_name + sidecar)
            if candidate is None:
                continue
            try:
                os.remove(candidate)
            except OSError:
                pass

    url_banned = False
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}
    if body.get("ban_url") and track_data.get("youtube_url"):
        try:
            models.add_banned_url(
                youtube_url=track_data["youtube_url"],
                youtube_title=track_data.get("youtube_title", ""),
                album_id=track_data["album_id"],
                album_title=track_data.get("album_title", ""),
                artist_name=track_data.get("artist_name", ""),
                track_title=track_data["track_title"],
                track_number=track_num,
            )
            url_banned = True
        except Exception:
            logger.error(
                "Failed to ban URL %s for track %s",
                track_data["youtube_url"],
                track_data["track_title"],
                exc_info=True,
            )

    return jsonify(
        {
            "success": True,
            "file_deleted": file_deleted,
            "url_banned": url_banned,
        }
    )


@app.route("/api/banned-urls")
def api_get_banned_urls():
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 50, type=int)
    return jsonify(models.get_banned_urls(page, per_page))


@app.route("/api/banned-urls/clear", methods=["POST"])
def api_clear_banned_urls():
    removed = models.clear_banned_urls()
    return jsonify({"success": True, "removed": removed})


@app.route("/api/banned-urls/<int:ban_id>", methods=["DELETE"])
def api_remove_banned_url(ban_id):
    deleted = models.remove_banned_url(ban_id)
    if deleted:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": "Ban not found"}), 404


@app.route("/api/stats")
def api_stats():
    downloaded_today = models.get_history_count_today()
    queued = models.get_queue_length()
    in_queue = queued + (1 if download_process["active"] else 0)
    return jsonify(
        {
            "in_queue": in_queue,
            "queued": queued,
            "active": any_download_active(),
            "downloaded_today": downloaded_today,
            "queue_paused": bool(load_config().get("queue_paused")),
        }
    )


@app.route("/api/debug/threads")
def api_debug_threads():
    stalls = processing.stalled_downloads()
    header = "".join(
        f"Album {s['album_id']}: no progress for {s['idle_seconds']} s"
        f"{' (stopping)' if s['stopping'] else ''}\n"
        for s in stalls
    )
    return Response(
        header + "\n" + thread_stacks(), mimetype="text/plain",
    )


@app.route("/api/queue/eta")
def api_queue_eta():
    """Time left on the queue: tracks waiting, measured pace, an interval."""
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"queue_eta:{client_ip}", rate_limit_store, window=2, max_requests=10
    ):
        return jsonify({"error": "Too many requests"}), 429
    return jsonify(queue_eta.estimate(restarting=restart_pending.is_set()))


@app.route("/api/insights")
def api_insights():
    days = request.args.get("days", 30, type=int)
    if days < 1:
        days = 1
    if days > 365:
        days = 365
    data = models.get_insights(days=days)
    cfg = load_config()
    data["stuck_tracks"] = [
        dict(row, retry_at=_track_retry_at(
            row["failures"], row["last_failure"], cfg))
        for row in models.get_stuck_tracks()
    ]
    return jsonify(data)


@app.route("/api/logs", methods=["GET"])
def api_get_logs():
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 50, type=int)
    log_type = request.args.get("type", None, type=str)
    result = models.get_logs(page, per_page, log_type=log_type)
    _enrich_track_logs(result["items"])
    return jsonify(result)


_TRACK_LOG_TYPES = {"track_failure", "track_download"}


def _enrich_track_logs(items):
    banned_cache = {}
    td_ids = {
        item["track_download_id"] for item in items
        if item.get("type") in _TRACK_LOG_TYPES
        and item.get("track_download_id")
    }
    try:
        by_td = models.get_candidate_attempts_for(td_ids)
    except Exception:
        logger.warning(
            "Failed to fetch candidates for track_downloads %s",
            sorted(td_ids), exc_info=True,
        )
        by_td = {}
    for item in items:
        if item.get("type") not in _TRACK_LOG_TYPES:
            continue
        candidates = by_td.get(item.get("track_download_id"), [])
        if not candidates:
            item["candidates"] = []
            continue
        album_id = item.get("album_id")
        if album_id is None:
            banned_lookup = {}
        elif album_id not in banned_cache:
            try:
                banned = models.get_banned_urls_for_album(album_id)
                banned_cache[album_id] = {
                    b["youtube_url"]: b["id"] for b in banned
                }
            except Exception:
                logger.warning(
                    "Failed to fetch banned URLs for album %s",
                    album_id, exc_info=True,
                )
                banned_cache[album_id] = {}
        if album_id is not None:
            banned_lookup = banned_cache[album_id]
        for c in candidates:
            url = c.get("youtube_url", "")
            c["is_banned"] = url in banned_lookup
            c["ban_id"] = banned_lookup.get(url)
        item["candidates"] = candidates


@app.route("/api/logs/size", methods=["GET"])
def api_logs_size():
    size = models.get_logs_db_size()
    return jsonify({"size": size, "formatted": format_bytes(size)})


@app.route("/api/logs/clear", methods=["POST"])
def api_clear_logs():
    models.clear_logs()
    return jsonify({"success": True})


@app.route("/api/logs/<log_id>/dismiss", methods=["DELETE"])
def api_dismiss_log(log_id):
    deleted = models.delete_log(log_id)
    if deleted:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": "Log not found"}), 404


@app.route("/api/download/failed")
def api_download_failed():
    album_id = request.args.get("album_id", type=int)
    if album_id is None:
        album_id = models.get_latest_download_album_id()
    if album_id is None:
        return jsonify(
            {
                "failed_tracks": [],
                "album_id": None,
                "album_title": "",
                "artist_name": "",
                "cover_url": "",
                "album_path": "",
                "lidarr_album_path": "",
            }
        )
    return jsonify(models.get_failed_tracks_for_retry(album_id))


@app.route("/api/scheduler/toggle", methods=["POST"])
def api_scheduler_toggle():
    enabled = _toggle_config("scheduler_enabled", False)
    setup_scheduler()
    return jsonify({"enabled": enabled})


@app.route("/api/scheduler/status")
def api_scheduler_status():
    return jsonify({
        "enabled": bool(load_config().get("scheduler_enabled")),
        "next_run": scheduler.next_run_timestamp(),
    })


@app.route("/api/scheduler/run", methods=["POST"])
def api_scheduler_run():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"scheduler_run:{client_ip}", rate_limit_store,
        window=30, max_requests=1,
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    # scheduled_check logs its own errors and skips while a download runs.
    threading.Thread(target=scheduler.scheduled_check, daemon=True).start()
    return jsonify({"success": True})


@app.route("/api/scheduler/autodownload/toggle", methods=["POST"])
def api_autodownload_toggle():
    return jsonify(
        {"enabled": _toggle_config("scheduler_auto_download", True)}
    )


@app.route("/api/xmlmetadata/toggle", methods=["POST"])
def api_xmlmetadata_toggle():
    return jsonify({"enabled": _toggle_config("xml_metadata_enabled", True)})


@app.route("/api/acoustid/toggle", methods=["POST"])
def api_acoustid_toggle():
    return jsonify({"enabled": _toggle_config("acoustid_enabled", True)})


@app.route("/api/lidarr_rename/toggle", methods=["POST"])
def api_lidarr_rename_toggle():
    return jsonify(
        {"enabled": _toggle_config("lidarr_rename_after_import", False)}
    )


@app.route("/api/cover_art/toggle", methods=["POST"])
def api_cover_art_toggle():
    return jsonify({"enabled": _toggle_config("save_cover_art_file", True)})


@app.route("/api/youtube/search", methods=["POST"])
def api_youtube_search():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"yt_search:{client_ip}", rate_limit_store, window=3, max_requests=5
    ):
        return jsonify({"results": [], "error": "Too many requests"}), 429
    query = _str_field(_json_object(), "query")
    if not query:
        return jsonify({"results": []})

    import yt_dlp

    config = load_config()
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "logger": _YtdlpSilentLogger(),
        "extract_flat": True,
        "noplaylist": True,
    }
    cookiefile = cookiefile_for_ytdlp(
        (config.get("yt_cookies_file") or "").strip(),
    )
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile
    if config.get("yt_force_ipv4", True):
        ydl_opts["source_address"] = "0.0.0.0"
    ydl_opts.update(vpn.ytdlp_opts(config))
    pc = config.get("yt_player_client", "android")
    if pc:
        ydl_opts["extractor_args"] = {"youtube": {"player_client": [pc]}}
    try:
        items = []
        seen_urls = set()

        def _entry_watch_url(entry):
            wp = entry.get("webpage_url", "")
            if wp:
                return wp
            vid = entry.get("id", "")
            if vid:
                return f"https://www.youtube.com/watch?v={vid}"
            return entry.get("url", "")

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            yt_results = ydl.extract_info(f"ytsearch10:{query}", download=False)
            for entry in (yt_results or {}).get("entries", []):
                vid = entry.get("id", "")
                if vid and (
                    vid.startswith("RD")
                    or vid.startswith("PL")
                    or vid.startswith("UU")
                    or len(vid) != 11
                ):
                    continue
                url = _entry_watch_url(entry)
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    items.append(
                        {
                            "title": entry.get("title", ""),
                            "url": url,
                            "duration": entry.get("duration", 0),
                            "channel": (
                                entry.get("channel", "")
                                or entry.get("uploader", "")
                                or ""
                            ),
                            "thumbnail": entry.get("thumbnail", ""),
                        }
                    )
        return jsonify({"results": items})
    except Exception as e:
        return jsonify({"results": [], "error": str(e)[:200]}), 500


_audio_stream_cache = {}


def _text_error(message, status):
    """Plain-text error so nothing a proxy route returns can render as HTML."""
    return Response(
        message,
        status=status,
        mimetype="text/plain",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.route("/api/youtube/stream", methods=["GET"])
def api_youtube_stream():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"yt_stream:{client_ip}", rate_limit_store, window=5, max_requests=6
    ):
        return _text_error("Too many requests", 429)
    url = request.args.get("url", "").strip()
    if not url:
        return _text_error("Missing url", 400)

    url = _validate_youtube_url(url)
    if url is None:
        return _text_error("Invalid YouTube URL", 400)

    import yt_dlp

    now = time.time()
    cached = _audio_stream_cache.get(url)
    if cached and now - cached["ts"] < 300:
        audio_url = cached["audio_url"]
        http_headers = cached["http_headers"]
        if not _is_safe_stream_url(audio_url):
            logger.error("Cached stream URL failed safety check: %s", audio_url[:100])
            _audio_stream_cache.pop(url, None)
            return _text_error("Unsafe audio stream URL", 403)
    else:
        config = load_config()
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "logger": _YtdlpSilentLogger(),
            "format": "bestaudio/best",
            "noplaylist": True,
        }
        cookiefile = cookiefile_for_ytdlp(
            (config.get("yt_cookies_file") or "").strip(),
        )
        if cookiefile:
            ydl_opts["cookiefile"] = cookiefile
        if config.get("yt_force_ipv4", True):
            ydl_opts["source_address"] = "0.0.0.0"
        ydl_opts.update(vpn.ytdlp_opts(config))
        pc = config.get("yt_player_client", "android")
        if pc:
            ydl_opts["extractor_args"] = {"youtube": {"player_client": [pc]}}
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if not info:
                return _text_error("Could not extract info", 404)
            audio_url = ""
            http_headers = info.get("http_headers", {})
            requested = info.get("requested_formats") or []
            if requested:
                for fmt in requested:
                    if fmt.get("vcodec") == "none" or fmt.get("acodec") != "none":
                        audio_url = fmt.get("url", "")
                        if fmt.get("http_headers"):
                            http_headers = fmt["http_headers"]
                        break
            if not audio_url:
                audio_url = info.get("url", "")
            if not audio_url:
                return _text_error("No audio stream found", 404)
            if not _is_safe_stream_url(audio_url):
                logger.warning("Blocked unsafe audio URL: %s", audio_url[:100])
                return _text_error("Unsafe audio stream URL", 403)
            audio_url = _sanitize_stream_url(audio_url)
            _audio_stream_cache[url] = {
                "audio_url": audio_url,
                "http_headers": http_headers,
                "ts": now,
            }
            for k, v in list(_audio_stream_cache.items()):
                if now - v["ts"] > 600:
                    _audio_stream_cache.pop(k, None)
            if len(_audio_stream_cache) > 200:
                oldest = min(_audio_stream_cache, key=lambda k: _audio_stream_cache[k]["ts"])
                _audio_stream_cache.pop(oldest, None)
        except Exception as e:
            logger.warning("Stream extraction failed: %s", e)
            return _text_error("Could not load this video for preview", 500)

    range_header = request.headers.get("Range")
    return _proxy_audio_stream(audio_url, http_headers, range_header)


def _proxy_audio_stream(sanitized_url, http_headers, range_header):
    import requests as http_requests

    proxy_headers = {
        "User-Agent": http_headers.get("User-Agent", ""),
        "Referer": http_headers.get("Referer", ""),
        "Accept": "*/*",
    }
    if range_header:
        proxy_headers["Range"] = range_header

    try:
        upstream = http_requests.get(
            sanitized_url,  # nosemgrep
            headers=proxy_headers,
            stream=True,
            timeout=30,
            proxies=vpn.requests_proxies(),
        )
        resp_headers = {
            "Content-Type": upstream.headers.get("Content-Type", "audio/webm"),
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache",
        }
        if "Content-Length" in upstream.headers:
            resp_headers["Content-Length"] = upstream.headers["Content-Length"]
        if "Content-Range" in upstream.headers:
            resp_headers["Content-Range"] = upstream.headers["Content-Range"]
        return Response(
            upstream.iter_content(chunk_size=16384),
            status=upstream.status_code,
            headers=resp_headers,
        )
    except Exception as e:
        logger.warning("Stream proxy failed: %s", e)
        return _text_error("Stream unavailable", 502)


def _sanitize_stream_url(stream_url):
    parts = urllib.parse.urlparse(stream_url)
    return urllib.parse.urlunparse(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            parts.params,
            parts.query,
            parts.fragment,
        )
    )


_THUMBNAIL_MAX_REDIRECTS = 3
_THUMBNAIL_MAX_BYTES = 8 * 1024 * 1024


def _read_capped(resp, limit):
    chunks = []
    size = 0
    for chunk in resp.iter_content(chunk_size=65536):
        size += len(chunk)
        if size > limit:
            resp.close()
            return None
        chunks.append(chunk)
    return b"".join(chunks)
_THUMBNAIL_TYPES = frozenset({
    "image/jpeg", "image/png", "image/webp", "image/gif", "image/avif",
})


@app.route("/api/thumbnail")
def api_thumbnail_proxy():
    """Proxy a thumbnail image through the server to avoid CORS/hotlink issues."""
    import requests as http_requests

    url = request.args.get("url", "").strip()
    if not url:
        return _text_error("Missing url", 400)
    if not _is_safe_stream_url(url):
        return _text_error("Invalid thumbnail URL", 400)
    try:
        for _ in range(_THUMBNAIL_MAX_REDIRECTS + 1):
            resp = http_requests.get(
                url,
                timeout=10,
                stream=True,
                allow_redirects=False,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Safari/537.36"
                    ),
                    "Referer": "https://music.youtube.com/",
                    "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
                },
            )
            if not resp.is_redirect:
                break
            url = urllib.parse.urljoin(url, resp.headers.get("Location", ""))
            resp.close()
            if not _is_safe_stream_url(url):
                return _text_error("Invalid thumbnail URL", 400)
        content_type = resp.headers.get("Content-Type", "image/jpeg")
        mime = content_type.split(";")[0].strip().lower()
        if resp.status_code != 200 or mime not in _THUMBNAIL_TYPES:
            logger.debug(
                "Thumbnail proxy upstream %d (%s) for %s",
                resp.status_code, content_type[:40], url[:120],
            )
            return _text_error("Failed to fetch thumbnail", 502)
        body = _read_capped(resp, _THUMBNAIL_MAX_BYTES)
        if body is None:
            return _text_error("Thumbnail too large", 502)
        return Response(
            body,
            status=200,
            headers={
                "Content-Type": content_type,
                "Cache-Control": "public, max-age=86400",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )
    except Exception as e:
        logger.debug("Thumbnail proxy failed: %s", e)
        return _text_error("Thumbnail unavailable", 502)


def _get_ytdlp_pypi_version():
    import requests as http_requests

    try:
        resp = http_requests.get(
            "https://pypi.org/pypi/yt-dlp/json",
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()["info"]["version"]
    except Exception as e:
        logger.debug("Failed to fetch yt-dlp version from PyPI: %s", e)
        return None


def _startup_ytdlp_update():
    current = get_ytdlp_version()
    logger.info("Checking for yt-dlp updates (installed: %s)...", current)
    latest = _get_ytdlp_pypi_version()
    if not latest:
        logger.warning("Could not reach PyPI to check yt-dlp version")
        return
    if ytdlp_update.version_key(latest) <= ytdlp_update.version_key(current):
        logger.info("yt-dlp %s is up to date", current)
        return
    logger.info("Updating yt-dlp %s -> %s...", current, latest)
    _, new_version, error = _update_ytdlp(latest)
    if error:
        logger.warning("yt-dlp update failed: %s", error)
        return
    logger.info("yt-dlp updated %s -> %s, restarting...", current, new_version)
    # Hold the queue, then let a download that started during the update finish:
    # os.execv would kill it, and its queue entry is already gone.
    restart_pending.set()
    if any_download_active():
        logger.info("Restart deferred until the current download finishes")
        while any_download_active():
            time.sleep(5)
    try:
        _exec_restart()
    except OSError:
        logger.exception("Restart after the yt-dlp update failed")
        restart_pending.clear()


if __name__ == "__main__":
    logutil.section(logger, "Lidarr YouTube Downloader %s", VERSION)
    logger.info(
        "Download directory: %s",
        DOWNLOAD_DIR if DOWNLOAD_DIR else "Not set (check DOWNLOAD_PATH env)",
    )
    db.init_db()
    processing.restart_process = _exec_restart
    models.reset_downloading_to_queued()
    download_client.restore_jobs()
    preload_ytdlp_plugins_quietly()
    setup_scheduler()
    threading.Thread(target=run_scheduler, daemon=True).start()
    threading.Thread(target=process_download_queue, daemon=True).start()
    threading.Thread(target=_startup_ytdlp_update, daemon=True).start()
    threading.Thread(target=lidarr_sync.sync_loop, daemon=True).start()
    threading.Thread(target=youtube_import._playlist_watch_loop, daemon=True).start()
    lidarr_sync.trigger_sync()
    flask_host = os.environ.get("FLASK_HOST", "0.0.0.0")
    flask_port = int(os.environ.get("FLASK_PORT", "5000"))
    login = auth.auth_settings()
    if not login["enabled"] and not login["required"] and flask_host not in (
        "127.0.0.1", "localhost", "::1",
    ):
        logger.warning(
            "Login is off (AUTH_REQUIRED=false) while listening on %s: anyone"
            " who can reach the app can change settings and download the"
            " database",
            flask_host,
        )
    logutil.milestone(
        logger,
        "Ready on http://%s:%d",
        flask_host, flask_port,
        icon=logutil.ICON_APP,
    )
    app.run(host=flask_host, port=flask_port, debug=False, use_reloader=False)