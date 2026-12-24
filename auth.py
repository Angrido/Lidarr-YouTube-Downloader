import hashlib
import hmac
import logging
import os
import secrets
import urllib.parse

from flask import (
    Blueprint,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash, generate_password_hash

from config import CONFIG_ERROR_MESSAGE, CONFIG_FILE, load_config, update_config
from utils import _json_object, _str_field, check_rate_limit, rate_limit_store

logger = logging.getLogger(__name__)

bp = Blueprint("auth", __name__)

SESSION_DAYS = 30
MIN_PASSWORD_LENGTH = 8
USERNAME_MAX_LENGTH = 64

PUBLIC_PATHS = frozenset({
    "/login", "/api/auth/login", "/manifest.webmanifest", "/sw.js",
    "/favicon.ico", "/health", "/api/health",
})
PUBLIC_PREFIXES = ("/static/", "/api/newznab/", "/api/sabnzbd/")
FIRST_RUN_PATHS = frozenset({"/api/auth/setup"})


def _secret_key_path():
    return os.path.join(os.path.dirname(CONFIG_FILE), "secret_key")


def _load_secret_key():
    path = _secret_key_path()
    try:
        with open(path, "rb") as f:
            key = f.read().strip()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    key = secrets.token_hex(32).encode()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
    except OSError as e:
        logger.warning(
            "Cannot save the session key (%s); logins end on restart", e,
        )
    return key


def _env_credentials():
    username = (os.getenv("AUTH_USERNAME") or "").strip()
    password = os.getenv("AUTH_PASSWORD") or ""
    if username and password:
        return username, password
    return None


def login_required():
    value = (os.getenv("AUTH_REQUIRED") or "").strip().lower()
    return value not in ("false", "0", "no", "off")


def auth_settings(cfg=None):
    env = _env_credentials()
    if env:
        return {
            "enabled": True, "username": env[0], "from_env": True,
            "required": True,
        }
    cfg = cfg or load_config()
    enabled = (
        cfg.get("auth_enabled") is True
        and bool(cfg.get("auth_username"))
        and bool(cfg.get("auth_password_hash"))
    )
    return {
        "enabled": enabled,
        "username": cfg.get("auth_username") or "",
        "from_env": False,
        "required": login_required(),
        "config_error": bool(cfg.get("config_error")),
    }


def _password_ok(username, password, cfg=None):
    env = _env_credentials()
    if env:
        return hmac.compare_digest(
            username.encode(), env[0].encode(),
        ) and hmac.compare_digest(password.encode(), env[1].encode())
    cfg = cfg or load_config()
    stored_hash = cfg.get("auth_password_hash") or ""
    if not stored_hash:
        return False
    username_ok = hmac.compare_digest(
        username.encode(), (cfg.get("auth_username") or "").encode(),
    )
    try:
        password_ok = check_password_hash(stored_hash, password)
    except (ValueError, TypeError):
        return False
    return username_ok and password_ok


def _api_key_ok(cfg):
    supplied = (
        request.headers.get("X-Api-Key")
        or request.args.get("apikey")
        or ""
    ).strip()
    expected = (cfg.get("auth_api_key") or "").strip()
    return bool(supplied and expected) and hmac.compare_digest(
        supplied.encode(), expected.encode(),
    )


def _credentials_tag(cfg=None):
    env = _env_credentials()
    secret = env[1] if env else (cfg or load_config()).get("auth_password_hash") or ""
    if not current_app.secret_key:
        current_app.secret_key = _load_secret_key()
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode()
    return hmac.new(key, secret.encode(), hashlib.sha256).hexdigest()[:16]


def _start_session(username, cfg=None):
    session.clear()
    session["user"] = username
    session["creds"] = _credentials_tag(cfg)


def _session_ok(settings, cfg=None):
    return (
        bool(session.get("user"))
        and session.get("user") == settings["username"]
        and session.get("creds") == _credentials_tag(cfg)
    )


def signed_in_user(cfg=None):
    settings = auth_settings(cfg)
    if settings["enabled"] and _session_ok(settings, cfg):
        return settings["username"]
    return ""


def _is_public(path):
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _wants_html():
    if request.path.startswith("/api/"):
        return False
    return request.method == "GET"


def _safe_next(target):
    if (
        not target or not target.startswith("/") or target.startswith("//")
        or "\\" in target
    ):
        return "/"
    parsed = urllib.parse.urlparse(target)
    if parsed.scheme or parsed.netloc or target.startswith("/login"):
        return "/"
    return target


def require_login():
    if _is_public(request.path):
        return None
    cfg = load_config()
    settings = auth_settings(cfg)
    if not settings["enabled"]:
        if not settings["required"] or request.path in FIRST_RUN_PATHS:
            return None
    elif _session_ok(settings, cfg) or _api_key_ok(cfg):
        return None
    if _wants_html():
        nxt = request.full_path if request.query_string else request.path
        return redirect("/login?next=" + urllib.parse.quote(nxt, safe=""))
    response = jsonify({"success": False, "message": "Login required"})
    response.headers["X-Login-Required"] = "1"
    return response, 401


class _LazyKeySessionInterface(SecureCookieSessionInterface):
    def get_signing_serializer(self, app):
        if not app.secret_key:
            app.secret_key = _load_secret_key()
        return super().get_signing_serializer(app)


def init_app(app):
    app.session_interface = _LazyKeySessionInterface()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=SESSION_DAYS * 86400,
    )
    app.before_request(require_login)
    app.register_blueprint(bp)


@bp.route("/login")
def login_page():
    settings = auth_settings()
    if not settings["enabled"] and not settings["required"]:
        return redirect("/")
    return render_template(
        "login.html",
        next_url=_safe_next(request.args.get("next", "")),
        first_run=not settings["enabled"],
        config_error=(
            CONFIG_ERROR_MESSAGE if settings.get("config_error") else ""
        ),
    )


@bp.route("/api/auth/login", methods=["POST"])
def api_login():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"login:{client_ip}", rate_limit_store, window=60, max_requests=8,
    ):
        return jsonify({
            "success": False, "message": "Too many attempts, wait a minute",
        }), 429
    data = _json_object()
    username = (_str_field(data, "username") or "").strip()
    password = _str_field(data, "password") or ""
    settings = auth_settings()
    if not settings["enabled"]:
        if settings["required"] and settings["config_error"]:
            return jsonify({"success": False, "message": CONFIG_ERROR_MESSAGE}), 503
        return jsonify({"success": True, "next": "/"})
    if not _password_ok(username, password):
        logger.warning("Failed login for %r from %s", username[:64], client_ip)
        return jsonify({
            "success": False, "message": "Wrong username or password",
        }), 401
    _start_session(settings["username"])
    session.permanent = data.get("remember", True) is not False
    return jsonify({
        "success": True, "next": _safe_next(_str_field(data, "next") or ""),
    })


@bp.route("/logout", methods=["POST"])
@bp.route("/api/auth/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"success": True})


@bp.route("/api/auth/status")
def api_auth_status():
    cfg = load_config()
    settings = auth_settings(cfg)
    return jsonify({
        **settings,
        "logged_in": _session_ok(settings, cfg),
        "api_key": cfg.get("auth_api_key") or "",
    })


def _username_error(username):
    if not username or len(username) > USERNAME_MAX_LENGTH:
        return "Enter a username (up to 64 characters)."
    return None


class _CurrentPasswordError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _require_current_password(cfg, current):
    if not auth_settings(cfg)["enabled"]:
        return
    if not current:
        raise _CurrentPasswordError("Enter the current password.", 400)
    if not _password_ok(cfg["auth_username"], current, cfg):
        raise _CurrentPasswordError("The current password is wrong.", 403)


def _save_login(mutate, current):
    client_ip = request.remote_addr or "unknown"
    if auth_settings()["enabled"] and not check_rate_limit(
        f"login:{client_ip}", rate_limit_store, window=60, max_requests=8,
    ):
        return jsonify({
            "success": False, "message": "Too many attempts, wait a minute",
        }), 429

    def guarded(cfg):
        _require_current_password(cfg, current)
        mutate(cfg)

    try:
        update_config(guarded)
    except _CurrentPasswordError as e:
        if e.status == 403:
            logger.warning("Wrong current password from %s", client_ip)
        return jsonify({
            "success": False, "message": str(e), "field": "current_password",
        }), e.status
    return None


def _validate_credentials(username, password):
    error = _username_error(username)
    if error:
        return error
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"The password needs at least {MIN_PASSWORD_LENGTH} characters."
    return None


@bp.route("/api/auth/setup", methods=["POST"])
def api_auth_setup():
    client_ip = request.remote_addr or "unknown"
    if not check_rate_limit(
        f"auth_setup:{client_ip}", rate_limit_store, window=10, max_requests=3,
    ):
        return jsonify({"success": False, "message": "Too many requests"}), 429
    if _env_credentials():
        return jsonify({
            "success": False,
            "message": "Login is set by AUTH_USERNAME / AUTH_PASSWORD",
        }), 409
    data = _json_object()
    username = (_str_field(data, "username") or "").strip()
    password = _str_field(data, "password") or ""
    keep_password = auth_settings()["enabled"] and not password and username
    error = (
        _username_error(username) if keep_password
        else _validate_credentials(username, password)
    )
    if error:
        return jsonify({"success": False, "message": error}), 400
    if keep_password:
        password = None

    def mutate(cfg):
        cfg["auth_enabled"] = True
        cfg["auth_username"] = username
        if password is not None:
            cfg["auth_password_hash"] = generate_password_hash(password)
        if not cfg.get("auth_api_key"):
            cfg["auth_api_key"] = secrets.token_hex(16)

    refused = _save_login(mutate, _str_field(data, "current_password") or "")
    if refused:
        return refused
    _start_session(username)
    session.permanent = True
    logger.info("Login enabled for '%s'", username)
    return jsonify({"success": True})


@bp.route("/api/auth/disable", methods=["POST"])
def api_auth_disable():
    if _env_credentials():
        return jsonify({
            "success": False,
            "message": "Login is set by AUTH_USERNAME / AUTH_PASSWORD",
        }), 409
    if login_required():
        return jsonify({
            "success": False,
            "message": "Login is required. Set AUTH_REQUIRED=false to run without it.",
        }), 409

    def mutate(cfg):
        cfg["auth_enabled"] = False

    refused = _save_login(
        mutate, _str_field(_json_object(), "current_password") or "",
    )
    if refused:
        return refused
    logger.info("Login disabled")
    return jsonify({"success": True})


@bp.route("/api/auth/api-key", methods=["POST"])
def api_auth_regenerate_key():
    key = secrets.token_hex(16)

    def mutate(cfg):
        cfg["auth_api_key"] = key

    update_config(mutate)
    return jsonify({"success": True, "api_key": key})
