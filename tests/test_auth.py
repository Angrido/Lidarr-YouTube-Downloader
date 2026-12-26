import json

import pytest

from db import close_db, init_db


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", str(tmp_path / "test.db"))
    init_db()
    yield
    close_db()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("config.CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setenv("DOWNLOAD_PATH", str(tmp_path / "downloads"))
    monkeypatch.setenv("LIDARR_URL", "http://localhost:8686")
    monkeypatch.setenv("LIDARR_API_KEY", "test-key")
    monkeypatch.delenv("AUTH_USERNAME", raising=False)
    monkeypatch.delenv("AUTH_PASSWORD", raising=False)
    from app import app
    from utils import rate_limit_store

    rate_limit_store.clear()
    app.config["TESTING"] = True  # nosemgrep
    with app.test_client() as c:
        yield c
    rate_limit_store.clear()


def _enable(client, username="lucio", password="secret-pass", current=""):
    resp = client.post("/api/auth/setup", json={
        "username": username, "password": password, "current_password": current,
    })
    assert resp.status_code == 200, resp.get_json()
    return resp


def _fresh(client):
    from app import app

    return app.test_client()


class TestLoginOff:
    def test_pages_open_without_login(self, client):
        assert client.get("/api/stats").status_code == 200
        assert client.get("/settings").status_code == 200

    def test_login_page_redirects_home(self, client):
        resp = client.get("/login")
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/")

    def test_status_reports_off(self, client):
        data = client.get("/api/auth/status").get_json()
        assert data["enabled"] is False
        assert data["from_env"] is False


class TestEnableLogin:
    def test_short_password_rejected(self, client):
        resp = client.post("/api/auth/setup", json={"username": "a", "password": "short"})
        assert resp.status_code == 400

    def test_setup_keeps_session_and_stores_hash(self, client, tmp_path):
        _enable(client)
        assert client.get("/api/stats").status_code == 200
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["auth_enabled"] is True
        assert saved["auth_username"] == "lucio"
        assert saved["auth_password_hash"] and "secret-pass" not in saved["auth_password_hash"]
        assert len(saved["auth_api_key"]) == 32

    def test_config_api_hides_auth_keys(self, client):
        _enable(client)
        conf = client.get("/api/config").get_json()
        for key in ("auth_enabled", "auth_username", "auth_password_hash", "auth_api_key"):
            assert key not in conf

    def test_config_api_cannot_disable_login(self, client):
        _enable(client)
        client.post("/api/config", json={"auth_enabled": False})
        other = _fresh(client)
        assert other.get("/api/stats").status_code == 401


class TestProtection:
    def test_api_requires_login(self, client):
        _enable(client)
        other = _fresh(client)
        resp = other.get("/api/stats")
        assert resp.status_code == 401
        assert resp.headers["X-Login-Required"] == "1"

    def test_page_redirects_to_login_with_next(self, client):
        _enable(client)
        resp = _fresh(client).get("/downloads?x=1")
        assert resp.status_code == 302
        assert "/login?next=%2Fdownloads%3Fx%3D1" in resp.headers["Location"]

    def test_public_paths_stay_open(self, client):
        _enable(client)
        other = _fresh(client)
        assert other.get("/api/health").status_code == 200
        assert other.get("/login").status_code == 200
        assert other.get("/static/app.js").status_code == 200
        assert other.get("/api/sabnzbd/api?mode=version").status_code != 401

    def test_api_key_header_and_param(self, client):
        _enable(client)
        key = client.get("/api/auth/status").get_json()["api_key"]
        other = _fresh(client)
        assert other.get("/api/stats", headers={"X-Api-Key": key}).status_code == 200
        assert other.get(f"/api/stats?apikey={key}").status_code == 200
        assert other.get("/api/stats", headers={"X-Api-Key": "wrong"}).status_code == 401

    def test_regenerated_key_replaces_old(self, client):
        _enable(client)
        old = client.get("/api/auth/status").get_json()["api_key"]
        new = client.post("/api/auth/api-key").get_json()["api_key"]
        assert new != old
        other = _fresh(client)
        assert other.get("/api/stats", headers={"X-Api-Key": old}).status_code == 401
        assert other.get("/api/stats", headers={"X-Api-Key": new}).status_code == 200


class TestLoginFlow:
    def test_wrong_password(self, client):
        _enable(client)
        other = _fresh(client)
        resp = other.post("/api/auth/login", json={"username": "lucio", "password": "nope"})
        assert resp.status_code == 401
        assert other.get("/api/stats").status_code == 401

    def test_right_password_and_safe_next(self, client):
        _enable(client)
        other = _fresh(client)
        resp = other.post(
            "/api/auth/login",
            json={"username": "lucio", "password": "secret-pass", "next": "//evil.example/x"},
        )
        assert resp.status_code == 200
        assert resp.get_json()["next"] == "/"
        assert other.get("/api/stats").status_code == 200

    def test_backslash_next_refused(self, client):
        _enable(client)
        resp = _fresh(client).post(
            "/api/auth/login",
            json={"username": "lucio", "password": "secret-pass", "next": "/\\evil.example"},
        )
        assert resp.get_json()["next"] == "/"

    def test_non_ascii_username_can_log_in(self, client):
        _enable(client, username="lucà")
        other = _fresh(client)
        wrong = other.post("/api/auth/login", json={"username": "lucè", "password": "secret-pass"})
        assert wrong.status_code == 401
        resp = other.post("/api/auth/login", json={"username": "lucà", "password": "secret-pass"})
        assert resp.status_code == 200
        assert other.get("/api/stats").status_code == 200

    def test_non_ascii_api_key_is_refused(self, client):
        _enable(client)
        resp = _fresh(client).get("/api/stats?apikey=%C3%A9")
        assert resp.status_code == 401

    def test_next_kept_when_local(self, client):
        _enable(client)
        resp = _fresh(client).post(
            "/api/auth/login",
            json={"username": "lucio", "password": "secret-pass", "next": "/explore?q=a"},
        )
        assert resp.get_json()["next"] == "/explore?q=a"

    def test_logout(self, client):
        _enable(client)
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/stats").status_code == 401

    def test_update_username_without_password_keeps_hash(self, client, tmp_path):
        _enable(client)
        before = json.loads((tmp_path / "config.json").read_text())["auth_password_hash"]
        resp = client.post("/api/auth/setup", json={
            "username": "other", "password": "", "current_password": "secret-pass",
        })
        assert resp.status_code == 200
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["auth_username"] == "other"
        assert saved["auth_password_hash"] == before
        assert client.get("/api/stats").status_code == 200

    def test_rename_without_password_still_limits_the_username(self, client, tmp_path):
        _enable(client)
        resp = client.post("/api/auth/setup", json={"username": "x" * 65, "password": ""})
        assert resp.status_code == 400
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["auth_username"] == "lucio"

    def test_password_change_signs_out_other_sessions(self, client):
        _enable(client)
        other = _fresh(client)
        other.post("/api/auth/login", json={"username": "lucio", "password": "secret-pass"})
        assert other.get("/api/stats").status_code == 200
        _enable(client, password="a-new-password", current="secret-pass")
        assert client.get("/api/stats").status_code == 200
        assert other.get("/api/stats").status_code == 401

    def test_disable(self, client):
        _enable(client)
        for body, status in (
            (None, 400), ({}, 400), ({"current_password": "wrong-pass"}, 403),
        ):
            assert client.post("/api/auth/disable", json=body).status_code == status
            assert _fresh(client).get("/api/stats").status_code == 401
        resp = client.post(
            "/api/auth/disable", json={"current_password": "secret-pass"},
        )
        assert resp.status_code == 200
        assert _fresh(client).get("/api/stats").status_code == 200

    @pytest.mark.parametrize("current,status", [("", 400), ("wrong-pass", 403)])
    @pytest.mark.parametrize("new", [
        {"username": "lucio", "password": "a-new-password"},
        {"username": "other", "password": ""},
    ])
    def test_changing_the_login_needs_the_current_password(
        self, client, tmp_path, new, current, status,
    ):
        _enable(client)
        before = (tmp_path / "config.json").read_text()
        resp = client.post(
            "/api/auth/setup", json={**new, "current_password": current},
        )
        assert resp.status_code == status
        assert resp.get_json()["field"] == "current_password"
        assert "X-Login-Required" not in resp.headers
        assert (tmp_path / "config.json").read_text() == before
        assert client.get("/api/stats").status_code == 200

    def test_the_api_key_alone_cannot_change_the_password(self, client):
        _enable(client)
        key = client.get("/api/auth/status").get_json()["api_key"]
        resp = _fresh(client).post(
            "/api/auth/setup", headers={"X-Api-Key": key},
            json={"username": "lucio", "password": "a-new-password"},
        )
        assert resp.status_code == 400

    def test_a_first_run_that_lost_the_race_cannot_replace_the_login(
        self, client, monkeypatch,
    ):
        import auth

        _enable(client)
        real = auth.auth_settings
        monkeypatch.setattr(
            auth, "auth_settings",
            lambda cfg=None: real(cfg) if cfg else {**real(), "enabled": False},
        )
        with client.application.test_request_context(
            "/api/auth/setup", method="POST",
            json={"username": "intruder", "password": "a-new-password"},
        ):
            _, status = auth.api_auth_setup()
        assert status == 400
        assert real()["username"] == "lucio"

    def test_current_password_guesses_are_rate_limited(self, client, monkeypatch):
        import auth

        _enable(client)
        limits = []
        monkeypatch.setattr(
            auth, "check_rate_limit",
            lambda key, store, window, max_requests:
                limits.append((key.split(":")[0], window, max_requests)) or True,
        )
        client.post("/api/auth/setup", json={
            "username": "lucio", "password": "a-new-password",
            "current_password": "wrong-pass",
        })
        assert ("login", 60, 8) in limits

    def test_login_rate_limited(self, client):
        _enable(client)
        other = _fresh(client)
        codes = [
            other.post("/api/auth/login", json={"username": "x", "password": "y"}).status_code
            for _ in range(10)
        ]
        assert 429 in codes


class TestUserMenu:
    def test_signed_in_pages_show_the_user_and_sign_out(self, client):
        _enable(client, username="<b>lucio</b>")
        page = client.get("/").get_data(as_text=True)
        assert 'Signed in as &lt;b&gt;lucio&lt;/b&gt;' in page
        assert "<b>lucio</b>" not in page
        assert page.count("data-sign-out") == 2

    def test_no_menu_without_login(self, client):
        assert "data-sign-out" not in client.get("/").get_data(as_text=True)

    def test_no_menu_for_api_key_requests(self, client):
        _enable(client)
        key = client.get("/api/auth/status").get_json()["api_key"]
        page = _fresh(client).get("/", headers={"X-Api-Key": key})
        assert page.status_code == 200
        assert "data-sign-out" not in page.get_data(as_text=True)


class TestEnvCredentials:
    def test_env_credentials_enforced(self, client, monkeypatch):
        monkeypatch.setenv("AUTH_USERNAME", "admin")
        monkeypatch.setenv("AUTH_PASSWORD", "from-env-pass")
        other = _fresh(client)
        assert other.get("/api/stats").status_code == 401
        resp = other.post("/api/auth/login", json={"username": "admin", "password": "from-env-pass"})
        assert resp.status_code == 200
        assert other.get("/api/stats").status_code == 200
        assert other.post("/api/auth/disable").status_code == 409
        assert other.get("/api/auth/status").get_json()["from_env"] is True

    def test_session_cookie_does_not_carry_a_plain_password_hash(
        self, client, monkeypatch,
    ):
        import hashlib

        monkeypatch.setenv("AUTH_USERNAME", "admin")
        monkeypatch.setenv("AUTH_PASSWORD", "from-env-pass")
        other = _fresh(client)
        other.post("/api/auth/login", json={"username": "admin", "password": "from-env-pass"})
        with other.session_transaction() as sess:
            tag = sess["creds"]
        assert tag != hashlib.sha256(b"from-env-pass").hexdigest()[:16]
        assert other.get("/api/stats").status_code == 200


class TestLoginRequired:
    @pytest.fixture(autouse=True)
    def _required(self, monkeypatch):
        monkeypatch.delenv("AUTH_REQUIRED", raising=False)

    def test_api_refused_until_login_is_created(self, client):
        resp = client.get("/api/config")
        assert resp.status_code == 401
        assert resp.headers["X-Login-Required"] == "1"
        assert client.get("/api/backup/export").status_code == 401
        assert client.post("/api/config", json={"log_level": "DEBUG"}).status_code == 401

    def test_pages_redirect_to_first_run_login(self, client):
        resp = client.get("/settings")
        assert resp.status_code == 302
        assert "/login?next=" in resp.headers["Location"]
        page = client.get("/login")
        assert page.status_code == 200
        assert b"Create your login" in page.data

    def test_public_endpoints_stay_open(self, client):
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/sabnzbd/api?mode=version").status_code == 200

    def test_first_run_setup_unlocks_the_app(self, client):
        _enable(client)
        assert client.get("/api/config").status_code == 200
        assert _fresh(client).get("/api/config").status_code == 401

    def test_cannot_turn_login_off(self, client):
        _enable(client)
        resp = client.post("/api/auth/disable")
        assert resp.status_code == 409
        assert "AUTH_REQUIRED" in resp.get_json()["message"]
        assert client.get("/api/auth/status").get_json()["enabled"] is True

    def test_status_reports_required(self, client):
        _enable(client)
        assert client.get("/api/auth/status").get_json()["required"] is True

    def test_opt_out_keeps_the_app_open(self, client, monkeypatch):
        monkeypatch.setenv("AUTH_REQUIRED", "false")
        assert client.get("/api/config").status_code == 200
        assert client.get("/login").status_code == 302


class TestLoginTiming:
    def test_wrong_username_still_checks_the_password_hash(self, client, monkeypatch):
        import auth

        _enable(client)
        calls = []
        real = auth.check_password_hash
        monkeypatch.setattr(
            auth, "check_password_hash",
            lambda h, p: calls.append(p) or real(h, p),
        )
        resp = _fresh(client).post(
            "/api/auth/login", json={"username": "nobody", "password": "secret-pass"},
        )
        assert resp.status_code == 401
        assert calls == ["secret-pass"]


class TestUnreadableConfig:
    @pytest.fixture(autouse=True)
    def _required(self, monkeypatch):
        monkeypatch.delenv("AUTH_REQUIRED", raising=False)

    def _corrupt(self, client, tmp_path):
        _enable(client)
        path = tmp_path / "config.json"
        path.write_text(path.read_text()[:-5])
        return path

    def test_nobody_can_create_a_new_login(self, client, tmp_path):
        path = self._corrupt(client, tmp_path)
        before = path.read_bytes()
        resp = _fresh(client).post(
            "/api/auth/setup", json={"username": "intruder", "password": "intruder-pass"},
        )
        assert resp.status_code == 503
        assert path.read_bytes() == before
        assert _fresh(client).get("/api/config").status_code == 401

    def test_login_explains_what_to_fix(self, client, tmp_path):
        self._corrupt(client, tmp_path)
        page = _fresh(client).get("/login").get_data(as_text=True)
        assert "config.json cannot be read" in page
        assert "loginForm" not in page
        resp = _fresh(client).post(
            "/api/auth/login", json={"username": "lucio", "password": "secret-pass"},
        )
        assert resp.status_code == 503

    def test_the_login_is_back_once_the_file_is_fixed(self, client, tmp_path):
        _enable(client)
        saved = (tmp_path / "config.json").read_text()
        path = tmp_path / "config.json"
        path.write_text(saved[:-5])
        assert _fresh(client).get("/api/config").status_code == 401
        path.write_text(saved)
        resp = _fresh(client).post(
            "/api/auth/login", json={"username": "lucio", "password": "secret-pass"},
        )
        assert resp.status_code == 200

    def test_env_credentials_keep_working(self, client, tmp_path, monkeypatch):
        self._corrupt(client, tmp_path)
        monkeypatch.setenv("AUTH_USERNAME", "boss")
        monkeypatch.setenv("AUTH_PASSWORD", "env-secret")
        resp = _fresh(client).post(
            "/api/auth/login", json={"username": "boss", "password": "env-secret"},
        )
        assert resp.status_code == 200


def test_lone_surrogates_are_a_bad_request(client):
    _enable(client)
    for path in ("/api/auth/login", "/api/auth/setup"):
        resp = client.post(
            path, data='{"username": "\\ud800", "password": "\\udfff-password"}',
            content_type="application/json",
        )
        assert resp.status_code == 400, path
