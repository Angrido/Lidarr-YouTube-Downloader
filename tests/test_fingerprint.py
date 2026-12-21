import threading
import time

from fingerprint import (
    _extract_best_match,
    _run_fpcalc,
    fingerprint_track,
    is_fpcalc_available,
    verify_fingerprint,
)


def test_is_fpcalc_available():
    result = is_fpcalc_available()
    assert isinstance(result, bool)


def test_extract_best_match_empty():
    assert _extract_best_match([]) is None
    assert _extract_best_match(None) is None


def test_extract_best_match_single_result():
    results = [{
        "id": "fp-id-123",
        "score": 0.95,
        "recordings": [{
            "id": "rec-id-456",
            "title": "Test Song",
        }],
    }]
    match = _extract_best_match(results)
    assert match is not None
    assert match["acoustid_fingerprint_id"] == "fp-id-123"
    assert match["acoustid_score"] == 0.95
    assert match["acoustid_recording_id"] == "rec-id-456"
    assert match["acoustid_recording_title"] == "Test Song"


def test_extract_best_match_picks_highest_score():
    results = [
        {
            "id": "fp-low",
            "score": 0.5,
            "recordings": [{"id": "rec-low", "title": "Low"}],
        },
        {
            "id": "fp-high",
            "score": 0.99,
            "recordings": [{"id": "rec-high", "title": "High"}],
        },
    ]
    match = _extract_best_match(results)
    assert match["acoustid_recording_id"] == "rec-high"
    assert match["acoustid_score"] == 0.99


def test_extract_best_match_no_recordings():
    results = [{"id": "fp-1", "score": 0.9, "recordings": []}]
    assert _extract_best_match(results) is None


def test_extract_best_match_missing_title():
    results = [{
        "id": "fp-1",
        "score": 0.8,
        "recordings": [{"id": "rec-1"}],
    }]
    match = _extract_best_match(results)
    assert match["acoustid_recording_title"] == ""


def test_run_fpcalc_nonexistent_file():
    result = _run_fpcalc("/nonexistent/file.mp3")
    assert result is None


def test_fingerprint_track_no_api_key():
    result = fingerprint_track("/some/file.mp3", "")
    assert result is None


def test_fingerprint_track_no_fpcalc(monkeypatch):
    monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: False)
    monkeypatch.setattr("fingerprint._fpcalc_warned", False)
    result = fingerprint_track("/some/file.mp3", "test-key")
    assert result is None


def test_fingerprint_track_fpcalc_fails(monkeypatch):
    monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
    monkeypatch.setattr("fingerprint._run_fpcalc", lambda f: None)
    result = fingerprint_track("/some/file.mp3", "test-key")
    assert result is None


def test_fingerprint_track_lookup_fails(monkeypatch):
    monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
    monkeypatch.setattr(
        "fingerprint._run_fpcalc", lambda f: (180, "AQAA...")
    )
    monkeypatch.setattr(
        "fingerprint._lookup_acoustid", lambda k, d, fp: None
    )
    result = fingerprint_track("/some/file.mp3", "test-key")
    assert result is None


def test_fingerprint_track_success(monkeypatch):
    monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
    monkeypatch.setattr(
        "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
    )
    monkeypatch.setattr(
        "fingerprint._lookup_acoustid",
        lambda k, d, fp: [{
            "id": "fp-abc",
            "score": 0.92,
            "recordings": [{
                "id": "rec-xyz",
                "title": "My Song",
            }],
        }],
    )
    result = fingerprint_track("/some/file.mp3", "test-key")
    assert result is not None
    assert result["acoustid_fingerprint_id"] == "fp-abc"
    assert result["acoustid_score"] == 0.92
    assert result["acoustid_recording_id"] == "rec-xyz"
    assert result["acoustid_recording_title"] == "My Song"


def _verify_setup(monkeypatch, results):
    monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
    monkeypatch.setattr("fingerprint._run_fpcalc", lambda f: (200, "AQAA..."))
    monkeypatch.setattr(
        "fingerprint._lookup_acoustid", lambda k, d, fp: results
    )


def test_verify_fingerprint_release_group_accept(monkeypatch):
    # Exact recording id not present, but a high-score recording belongs
    # to the expected release group -> accepted.
    _verify_setup(monkeypatch, [{
        "id": "fp-1", "score": 0.97,
        "recordings": [{
            "id": "other-rec", "title": "My Song",
            "releasegroups": [{"id": "rg-expected"}],
        }],
    }])
    res = verify_fingerprint(
        "/f.mp3", "expected-rec", "key",
        expected_release_group_id="rg-expected",
    )
    assert res["status"] == "verified"
    assert res["matched_id"] == "other-rec"


def test_verify_fingerprint_release_group_mismatch(monkeypatch):
    # Different release group -> still a mismatch.
    _verify_setup(monkeypatch, [{
        "id": "fp-1", "score": 0.97,
        "recordings": [{
            "id": "other-rec", "title": "My Song",
            "releasegroups": [{"id": "rg-different"}],
        }],
    }])
    res = verify_fingerprint(
        "/f.mp3", "expected-rec", "key",
        expected_release_group_id="rg-expected",
    )
    assert res["status"] == "mismatch"


def test_throttle_is_thread_safe():
    """Concurrent _throttle() calls don't overlap within RATE_LIMIT_INTERVAL."""
    from fingerprint import _throttle, RATE_LIMIT_INTERVAL

    timestamps = []
    lock = threading.Lock()

    def record_time():
        _throttle()
        with lock:
            timestamps.append(time.monotonic())

    threads = [threading.Thread(target=record_time) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    timestamps.sort()
    for i in range(1, len(timestamps)):
        gap = timestamps[i] - timestamps[i - 1]
        assert gap >= RATE_LIMIT_INTERVAL * 0.9, (
            f"Gap {gap:.3f}s < {RATE_LIMIT_INTERVAL * 0.9:.3f}s"
        )


def test_fingerprint_track_no_match(monkeypatch):
    monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
    monkeypatch.setattr(
        "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
    )
    monkeypatch.setattr(
        "fingerprint._lookup_acoustid",
        lambda k, d, fp: [{"id": "fp-1", "score": 0.1, "recordings": []}],
    )
    result = fingerprint_track("/some/file.mp3", "test-key")
    assert result is None


class TestVerifyFingerprint:
    """verify_fingerprint compares AcoustID result to expected recording."""

    def test_verified_when_expected_id_matches(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr(
            "fingerprint._lookup_acoustid",
            lambda k, d, fp: [{
                "id": "fp-1",
                "score": 0.95,
                "recordings": [{"id": "expected-rec", "title": "Song"}],
            }],
        )
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result["status"] == "verified"
        assert result["fp_data"]["acoustid_recording_id"] == "expected-rec"
        assert result["fp_data"]["acoustid_score"] == 0.95
        assert result["matched_id"] == "expected-rec"

    def test_mismatch_when_different_id_returned(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr(
            "fingerprint._lookup_acoustid",
            lambda k, d, fp: [{
                "id": "fp-1",
                "score": 0.95,
                "recordings": [{"id": "other-rec", "title": "Other"}],
            }],
        )
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result["status"] == "mismatch"
        assert result["matched_id"] == "other-rec"

    def test_mismatch_when_score_below_threshold(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr(
            "fingerprint._lookup_acoustid",
            lambda k, d, fp: [{
                "id": "fp-1",
                "score": 0.50,
                "recordings": [{"id": "expected-rec", "title": "Song"}],
            }],
        )
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key", threshold=0.85,
        )
        assert result["status"] == "mismatch"

    def test_unverified_when_results_have_no_recordings(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr(
            "fingerprint._lookup_acoustid",
            lambda k, d, fp: [{"id": "fp-1", "score": 0.91}],
        )
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result["status"] == "unverified"
        assert result["matched_id"] is None

    def test_unverified_when_empty_results(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr(
            "fingerprint._lookup_acoustid",
            lambda k, d, fp: [],
        )
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result["status"] == "unverified"
        assert result["matched_id"] is None

    def test_lookup_failure_is_not_unverified(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr(
            "fingerprint._lookup_acoustid",
            lambda k, d, fp: None,
        )
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result is None

    def test_returns_none_when_no_api_key(self):
        result = verify_fingerprint("/file.mp3", "expected-rec", "")
        assert result is None

    def test_returns_none_when_no_fpcalc(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: False)
        monkeypatch.setattr("fingerprint._fpcalc_warned", False)
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result is None

    def test_returns_none_when_fpcalc_fails(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr("fingerprint._run_fpcalc", lambda f: None)
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result is None

    def test_verified_checks_all_recordings(self, monkeypatch):
        """Expected ID in second recording of a high-score result."""
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr(
            "fingerprint._lookup_acoustid",
            lambda k, d, fp: [{
                "id": "fp-1",
                "score": 0.92,
                "recordings": [
                    {"id": "other-rec", "title": "Other"},
                    {"id": "expected-rec", "title": "Song"},
                ],
            }],
        )
        result = verify_fingerprint(
            "/file.mp3", "expected-rec", "test-key",
        )
        assert result["status"] == "verified"


def test_verify_fingerprint_accepts_high_acoustic_score(monkeypatch):
    # Different recording id, no matching release group, but a near-perfect
    # acoustic score -> accepted (same track, different release). Issue #58.
    _verify_setup(monkeypatch, [{
        "id": "fp-1", "score": 0.99,
        "recordings": [{
            "id": "other-rec", "title": "My Song",
            "releasegroups": [{"id": "rg-different"}],
        }],
    }])
    res = verify_fingerprint(
        "/f.mp3", "expected-rec", "key",
        expected_release_group_id="rg-expected",
    )
    assert res["status"] == "verified"
    assert res["matched_id"] == "other-rec"


def test_verify_fingerprint_high_score_below_accept_threshold(monkeypatch):
    # A different recording just under the strict accept threshold stays a
    # mismatch, so genuinely wrong tracks aren't waved through.
    _verify_setup(monkeypatch, [{
        "id": "fp-1", "score": 0.90,
        "recordings": [{"id": "other-rec", "title": "My Song"}],
    }])
    res = verify_fingerprint("/f.mp3", "expected-rec", "key")
    assert res["status"] == "mismatch"


def test_verify_fingerprint_accept_threshold_is_configurable(monkeypatch):
    _verify_setup(monkeypatch, [{
        "id": "fp-1", "score": 0.94,
        "recordings": [{"id": "other-rec", "title": "My Song"}],
    }])
    res = verify_fingerprint(
        "/f.mp3", "expected-rec", "key", accept_score_threshold=0.93,
    )
    assert res["status"] == "verified"


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.ok = status < 400
        self.text = str(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        import requests
        if not self.ok:
            raise requests.exceptions.HTTPError(str(self.status_code))


class TestAcoustidOutage:
    def _setup(self, monkeypatch):
        monkeypatch.setattr("fingerprint.is_fpcalc_available", lambda: True)
        monkeypatch.setattr(
            "fingerprint._run_fpcalc", lambda f: (200, "AQAA...")
        )
        monkeypatch.setattr("fingerprint._throttle", lambda: None)

    def test_http_error_returns_none(self, monkeypatch):
        self._setup(monkeypatch)
        monkeypatch.setattr(
            "fingerprint.requests.post",
            lambda *a, **kw: _Resp({"error": "boom"}, status=503),
        )
        assert verify_fingerprint("/f.mp3", "rec", "key-a") is None

    def test_network_error_returns_none(self, monkeypatch):
        import requests
        self._setup(monkeypatch)

        def _boom(*a, **kw):
            raise requests.exceptions.ConnectionError("down")

        monkeypatch.setattr("fingerprint.requests.post", _boom)
        assert verify_fingerprint("/f.mp3", "rec", "key-a") is None

    def test_no_results_is_still_unverified(self, monkeypatch):
        self._setup(monkeypatch)
        monkeypatch.setattr(
            "fingerprint.requests.post",
            lambda *a, **kw: _Resp({"status": "ok", "results": []}),
        )
        result = verify_fingerprint("/f.mp3", "rec", "key-a")
        assert result["status"] == "unverified"


class TestInvalidKeyIsPerKey:
    def test_new_key_is_tried_after_an_invalid_one(self, monkeypatch):
        import fingerprint
        monkeypatch.setattr("fingerprint._throttle", lambda: None)
        monkeypatch.setattr("fingerprint._api_key_invalid", None)
        calls = []

        def _post(url, data=None, **kw):
            calls.append(data["client"])
            if data["client"] == "bad-key":
                return _Resp({
                    "status": "error",
                    "error": {"code": 4, "message": "invalid API key"},
                }, status=400)
            return _Resp({"status": "ok", "results": []})

        monkeypatch.setattr("fingerprint.requests.post", _post)
        assert fingerprint._lookup_acoustid("bad-key", 200, "fp") is None
        assert fingerprint._lookup_acoustid("bad-key", 200, "fp") is None
        assert calls == ["bad-key"]
        assert fingerprint._lookup_acoustid("good-key", 200, "fp") == []
        assert calls == ["bad-key", "good-key"]
