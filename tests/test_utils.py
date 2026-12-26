import os
import time

import pytest

import utils


class TestSanitizeFilename:
    def test_removes_special_chars(self):
        assert utils.sanitize_filename('test<>:"/\\|?*file') == "testfile"

    def test_empty_string(self):
        assert utils.sanitize_filename("") == "untitled"

    def test_only_dots(self):
        assert utils.sanitize_filename("..") == "untitled"

    def test_tilde_removed(self):
        assert utils.sanitize_filename("~file~") == "file"

    def test_strips_leading_trailing_dots_and_spaces(self):
        assert utils.sanitize_filename("  .hello. ") == "hello"

    def test_normal_name_unchanged(self):
        assert utils.sanitize_filename("My Album (2024)") == "My Album (2024)"

    def test_only_special_chars(self):
        assert utils.sanitize_filename('<>:"/\\|?*') == "untitled"

    def test_double_dots_in_middle(self):
        assert utils.sanitize_filename("foo..bar") == "foobar"

    def test_long_cjk_name_fits_filesystem_limit(self):
        result = utils.sanitize_filename("\u65e5\u672c\u8a9e" * 100)
        encoded = result.encode("utf-8")
        assert 0 < len(encoded) <= 200
        assert encoded.decode("utf-8") == result
        assert set(result) == {"\u65e5", "\u672c", "\u8a9e"}

    def test_truncation_restrips_trailing_dots_and_spaces(self):
        result = utils.sanitize_filename("a" * 198 + " .b" + "c" * 50)
        assert result == "a" * 198

    def test_short_name_not_truncated(self):
        name = "\u00e9" * 100
        assert utils.sanitize_filename(name) == name

    def test_control_chars_removed(self):
        assert utils.sanitize_filename("a\x00b\x1fc\nd\te") == "abcde"

    def test_only_control_chars(self):
        assert utils.sanitize_filename("\x00\x01\n") == "untitled"

    def test_trailing_dots_and_spaces_stripped(self):
        assert utils.sanitize_filename("Album. . ") == "Album"


class TestFormatBytes:
    def test_zero(self):
        assert utils.format_bytes(0) == ""

    def test_negative(self):
        assert utils.format_bytes(-1) == ""

    def test_bytes(self):
        result = utils.format_bytes(500)
        assert "500.0 B" == result

    def test_kilobytes(self):
        result = utils.format_bytes(2048)
        assert "KB" in result

    def test_megabytes(self):
        result = utils.format_bytes(1048576)
        assert "MB" in result
        assert "1.0 MB" == result

    def test_gigabytes(self):
        result = utils.format_bytes(1073741824)
        assert "GB" in result
        assert "1.0 GB" == result

    def test_terabytes(self):
        result = utils.format_bytes(1099511627776)
        assert "TB" in result
        assert "1.0 TB" == result


class TestCheckRateLimit:
    def test_allows_within_limit(self):
        store = {}
        assert utils.check_rate_limit("key1", store, window=60, max_requests=3)

    def test_allows_up_to_max(self):
        store = {}
        for _ in range(3):
            assert utils.check_rate_limit("k", store, window=60, max_requests=3)

    def test_blocks_over_max(self):
        store = {}
        for _ in range(5):
            utils.check_rate_limit("k", store, window=60, max_requests=5)
        assert not utils.check_rate_limit("k", store, window=60, max_requests=5)

    def test_separate_keys_independent(self):
        store = {}
        for _ in range(3):
            utils.check_rate_limit("a", store, window=60, max_requests=3)
        assert not utils.check_rate_limit("a", store, window=60, max_requests=3)
        assert utils.check_rate_limit("b", store, window=60, max_requests=3)

    def test_expired_requests_cleared(self):
        store = {"k": [time.time() - 10]}
        assert utils.check_rate_limit("k", store, window=2, max_requests=1)

    def test_expired_clients_are_forgotten(self):
        store = {f"old{i}": [time.time() - 120] for i in range(600)}
        store["fresh"] = [time.time()]
        assert utils.check_rate_limit("k", store, window=60, max_requests=3)
        assert set(store) == {"fresh", "k"}

    def test_parallel_requests_cannot_pass_the_limit(self, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor

        class SlowStore(dict):
            def get(self, *a):
                found = list(super().get(*a))
                time.sleep(0.01)
                return found

        store = SlowStore(k=[])
        with ThreadPoolExecutor(8) as pool:
            allowed = list(pool.map(
                lambda _: utils.check_rate_limit("k", store, window=60, max_requests=2), range(8),
            ))
        assert sum(allowed) == 2


class TestGetUmask:
    def test_default(self, monkeypatch):
        monkeypatch.delenv("UMASK", raising=False)
        assert utils.get_umask() == 0o002

    def test_custom_octal_string(self, monkeypatch):
        monkeypatch.setenv("UMASK", "022")
        assert utils.get_umask() == 0o022

    def test_with_0o_prefix(self, monkeypatch):
        monkeypatch.setenv("UMASK", "0o077")
        assert utils.get_umask() == 0o077

    def test_invalid_falls_back(self, monkeypatch):
        monkeypatch.setenv("UMASK", "notanumber")
        assert utils.get_umask() == 0o002

    def test_whitespace_stripped(self, monkeypatch):
        monkeypatch.setenv("UMASK", "  022  ")
        assert utils.get_umask() == 0o022


class TestMakedirsSafe:
    def test_creates_path_under_existing_base(self, tmp_path):
        base = tmp_path / "downloads"
        base.mkdir()
        target = base / "Artist" / "Album (2024)"
        utils.makedirs_safe(str(target), [str(base)])
        assert target.is_dir()

    def test_falls_back_to_plain_makedirs_when_no_base_matches(self, tmp_path):
        target = tmp_path / "x" / "y" / "z"
        utils.makedirs_safe(str(target), ["/totally/unrelated/base"])
        assert target.is_dir()

    def test_skips_empty_base_entries(self, tmp_path):
        base = tmp_path / "downloads"
        base.mkdir()
        target = base / "Artist"
        utils.makedirs_safe(str(target), ["", None, str(base)])
        assert target.is_dir()

    def test_unmounted_base_raises_typed_error(self, tmp_path, monkeypatch):
        unmounted_base = "/proc/self/nonexistent-vol"
        target = unmounted_base + "/Artist/Album"
        with pytest.raises(utils.BaseNotMountedError) as exc_info:
            utils.makedirs_safe(target, [unmounted_base])
        assert unmounted_base in str(exc_info.value)
        assert exc_info.value.base_dir == unmounted_base

    def test_existing_artist_dir_without_group_write_gets_relaxed(
        self, tmp_path,
    ):
        base = tmp_path / "downloads"
        base.mkdir()
        artist = base / "Artist"
        artist.mkdir(mode=0o755)
        try:
            os.chmod(str(artist), 0o755)
        except OSError:
            pytest.skip("chmod not supported")
        target = artist / "Album (2024)"
        utils.makedirs_safe(str(target), [str(base)])
        assert target.is_dir()
        mode = os.stat(str(artist)).st_mode & 0o777
        assert mode & 0o070 == 0o070

    def test_already_existing_target_is_noop(self, tmp_path):
        base = tmp_path / "downloads"
        base.mkdir()
        target = base / "Artist" / "Album"
        target.mkdir(parents=True)
        utils.makedirs_safe(str(target), [str(base)])
        assert target.is_dir()


class TestSetPermissions:
    def test_sets_file_permissions(self, tmp_path, monkeypatch):
        monkeypatch.setenv("UMASK", "002")
        f = tmp_path / "test.mp3"
        f.write_text("data")
        utils.set_permissions(str(f))
        mode = os.stat(str(f)).st_mode & 0o777
        assert mode == 0o664

    def test_sets_directory_permissions(self, tmp_path, monkeypatch):
        monkeypatch.setenv("UMASK", "002")
        d = tmp_path / "album"
        d.mkdir()
        (d / "track.mp3").write_text("data")
        utils.set_permissions(str(d))
        dir_mode = os.stat(str(d)).st_mode & 0o777
        file_mode = os.stat(str(d / "track.mp3")).st_mode & 0o777
        assert dir_mode == 0o775
        assert file_mode == 0o664

    def test_nonexistent_path_no_error(self):
        utils.set_permissions("/nonexistent/path/that/does/not/exist")


class TestParseAllowedHosts:
    def test_empty_means_no_restriction(self):
        assert utils.parse_allowed_hosts("") == ()
        assert utils.parse_allowed_hosts(None) == ()
        assert utils.parse_allowed_hosts(" , ,") == ()

    def test_normalizes_case_ports_and_whitespace(self):
        assert utils.parse_allowed_hosts(
            " Music.Example.com , 192.168.1.10:5005,*.lan "
        ) == ("music.example.com", "192.168.1.10", "*.lan")

    def test_keeps_ipv6_literals(self):
        assert utils.parse_allowed_hosts("[fd00::1]:5005") == ("fd00::1",)

    def test_accepts_a_pasted_url(self):
        assert utils.parse_allowed_hosts(
            "http://10.0.4.1:5005/, https://Music.example.com"
        ) == ("10.0.4.1", "music.example.com")

    def test_invalid_entries_are_skipped_with_a_warning(self, caplog):
        with caplog.at_level("WARNING"):
            hosts = utils.parse_allowed_hosts("ok.example, bad host,a@b.example")
        assert hosts == ("ok.example",)
        assert "bad host" in caplog.text and "a@b.example" in caplog.text


class TestHostIsAllowed:
    ALLOWED = utils.parse_allowed_hosts("music.example.com,10.0.4.1,*.lan")

    def test_no_allow_list_allows_everything(self):
        assert utils.host_is_allowed("anything.example:5005", ())

    @pytest.mark.parametrize("host", [
        "music.example.com", "MUSIC.example.com:443", "10.0.4.1:5005",
        "nas.lan", "a.b.lan:5005",
    ])
    def test_allows_listed_hosts(self, host):
        assert utils.host_is_allowed(host, self.ALLOWED)

    @pytest.mark.parametrize("host", [
        "attacker.example", "attacker.example:5005", "music.example.com.evil",
        "evilmusic.example.com", "lan", "10.0.4.2", "10.0.4.1.evil.example",
        "", "[", "user@music.example.com",
    ])
    def test_refuses_other_hosts(self, host):
        assert not utils.host_is_allowed(host, self.ALLOWED)

    def test_wildcard_does_not_match_the_apex_or_lookalikes(self):
        assert not utils.host_is_allowed("lan", self.ALLOWED)
        assert not utils.host_is_allowed("evil-lan", self.ALLOWED)

    @pytest.mark.parametrize("host", [
        "localhost:5000", "127.0.0.1:5000", "[::1]:5000", "LOCALHOST",
    ])
    def test_loopback_is_always_allowed(self, host):
        assert utils.host_is_allowed(host, self.ALLOWED)

    def test_missing_host_is_refused_when_a_list_is_set(self):
        assert not utils.host_is_allowed(None, self.ALLOWED)


@pytest.mark.parametrize("url,expected", [
    ("https://music.youtube.com/watch?v=abcdefghijk", "abcdefghijk"),
    ("https://www.youtube.com/watch?list=PL1&v=abcdefghijk&t=3", "abcdefghijk"),
    ("https://youtu.be/abcdefghijk?si=x", "abcdefghijk"),
    ("https://www.youtube.com/shorts/abc-defg_hi", "abc-defg_hi"),
    ("https://www.youtube.com/watch?v=tooshort", ""),
    ("https://www.youtube.com/watch?v=abcdefghijklmn", ""),
    ("", ""), (None, ""), ("not a url", ""),
])
def test_video_id_from_url(url, expected):
    from utils import video_id_from_url
    assert video_id_from_url(url) == expected


class TestDownloadWindow:
    @staticmethod
    def at(hour, minute=0):
        from datetime import datetime
        return datetime(2026, 1, 1, hour, minute)

    @pytest.mark.parametrize("cfg", [
        {},
        {"download_window_start": "01:00"},
        {"download_window_start": "01:00", "download_window_end": "01:00"},
        {"download_window_start": "bad", "download_window_end": "07:00"},
    ])
    def test_no_window_never_holds(self, cfg):
        assert utils.outside_download_window(cfg, self.at(12)) is False

    def test_same_day_window(self):
        cfg = {"download_window_start": "01:00", "download_window_end": "07:00"}
        assert utils.outside_download_window(cfg, self.at(0, 59)) is True
        assert utils.outside_download_window(cfg, self.at(1)) is False
        assert utils.outside_download_window(cfg, self.at(6, 59)) is False
        assert utils.outside_download_window(cfg, self.at(7)) is True

    def test_window_past_midnight(self):
        cfg = {"download_window_start": "23:00", "download_window_end": "06:00"}
        assert utils.outside_download_window(cfg, self.at(23, 30)) is False
        assert utils.outside_download_window(cfg, self.at(3)) is False
        assert utils.outside_download_window(cfg, self.at(6)) is True
        assert utils.outside_download_window(cfg, self.at(12)) is True
