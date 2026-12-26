"""Tests for notifications module — Telegram and Discord webhooks."""

from unittest.mock import patch, MagicMock

import pytest
import requests

import notifications


@pytest.fixture
def mock_config():
    return {
        "telegram_enabled": True,
        "telegram_bot_token": "token123",
        "telegram_chat_id": "chat456",
        "telegram_log_types": ["album_error", "partial_success"],
        "discord_enabled": True,
        "discord_webhook_url": "https://discord.com/api/webhooks/test",
        "discord_log_types": ["album_error", "partial_success"],
    }


# --- send_telegram ---


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_sends_message(mock_cfg, mock_post, mock_config):
    mock_cfg.return_value = mock_config
    notifications.send_telegram("test msg", log_type="album_error")
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args
    payload = call_kwargs.kwargs.get("json") or call_kwargs[1].get("json")
    assert payload["text"] == "test msg"
    assert payload["chat_id"] == "chat456"


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_filters_log_type(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_telegram("test msg", log_type="download_started")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_no_log_type_sends(
    mock_cfg, mock_post, mock_config
):
    """When log_type is None, no filtering occurs."""
    mock_cfg.return_value = mock_config
    notifications.send_telegram("test msg")
    mock_post.assert_called_once()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_disabled(mock_cfg, mock_post, mock_config):
    mock_config["telegram_enabled"] = False
    mock_cfg.return_value = mock_config
    notifications.send_telegram("test msg", log_type="album_error")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_missing_token(mock_cfg, mock_post, mock_config):
    mock_config["telegram_bot_token"] = ""
    mock_cfg.return_value = mock_config
    notifications.send_telegram("test msg", log_type="album_error")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_missing_chat_id(mock_cfg, mock_post, mock_config):
    mock_config["telegram_chat_id"] = ""
    mock_cfg.return_value = mock_config
    notifications.send_telegram("test msg", log_type="album_error")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_exception_logged(
    mock_cfg, mock_post, mock_config, caplog
):
    mock_cfg.return_value = mock_config
    mock_post.side_effect = Exception("network error")
    notifications.send_telegram("test msg", log_type="album_error")
    assert "Telegram notification failed" in caplog.text


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_non_200_logged(
    mock_cfg, mock_post, mock_config, caplog
):
    mock_cfg.return_value = mock_config
    resp = MagicMock()
    resp.status_code = 400
    resp.text = '{"ok":false,"description":"bad photo url"}'
    mock_post.return_value = resp
    notifications.send_telegram(
        "msg", log_type="album_error",
        photo_url="https://bad.example/img.jpg",
    )
    assert "Telegram API returned 400" in caplog.text
    assert "bad photo url" in caplog.text


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_non_2xx_logged(
    mock_cfg, mock_post, mock_config, caplog
):
    mock_cfg.return_value = mock_config
    resp = MagicMock()
    resp.status_code = 404
    resp.text = "webhook gone"
    mock_post.return_value = resp
    notifications.send_discord("msg", log_type="album_error")
    assert "Discord webhook returned 404" in caplog.text


# --- send_discord ---


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_sends_plain_message(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_discord("plain msg", log_type="album_error")
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args
    payload = call_kwargs.kwargs.get("json") or call_kwargs[1].get("json")
    assert payload["content"] == "plain msg"


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_discord_text_never_pings_and_fits_the_limit(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_discord("@everyone " + "x" * 3000, log_type="album_error")
    payload = mock_post.call_args.kwargs["json"]
    assert payload["allowed_mentions"] == {"parse": []}
    assert len(payload["content"]) == 2000


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_sends_embed(mock_cfg, mock_post, mock_config):
    mock_cfg.return_value = mock_config
    embed = {
        "title": "Test",
        "description": "desc",
        "color": 0xFF0000,
    }
    notifications.send_discord(
        "msg", log_type="album_error", embed_data=embed
    )
    mock_post.assert_called_once()
    call_kwargs = mock_post.call_args
    payload = call_kwargs.kwargs.get("json") or call_kwargs[1].get("json")
    assert "embeds" in payload
    assert payload["embeds"][0]["title"] == "Test"
    assert payload["embeds"][0]["color"] == 0xFF0000


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_embed_with_thumbnail(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    embed = {
        "title": "T",
        "description": "d",
        "thumbnail": "https://img.example.com/art.jpg",
    }
    notifications.send_discord(
        "msg", log_type="album_error", embed_data=embed
    )
    call_kwargs = mock_post.call_args
    payload = call_kwargs.kwargs.get("json") or call_kwargs[1].get("json")
    assert payload["embeds"][0]["thumbnail"]["url"] == embed["thumbnail"]


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_embed_with_fields(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    fields = [{"name": "Artist", "value": "Test", "inline": True}]
    embed = {"title": "T", "description": "d", "fields": fields}
    notifications.send_discord(
        "msg", log_type="album_error", embed_data=embed
    )
    call_kwargs = mock_post.call_args
    payload = call_kwargs.kwargs.get("json") or call_kwargs[1].get("json")
    assert payload["embeds"][0]["fields"] == fields


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_filters_log_type(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_discord("msg", log_type="download_started")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_disabled(mock_cfg, mock_post, mock_config):
    mock_config["discord_enabled"] = False
    mock_cfg.return_value = mock_config
    notifications.send_discord("msg", log_type="album_error")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_no_webhook_url(mock_cfg, mock_post, mock_config):
    mock_config["discord_webhook_url"] = ""
    mock_cfg.return_value = mock_config
    notifications.send_discord("msg", log_type="album_error")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_no_log_type_sends(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_discord("msg")
    mock_post.assert_called_once()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_exception_logged(
    mock_cfg, mock_post, mock_config, caplog
):
    mock_cfg.return_value = mock_config
    mock_post.side_effect = Exception("webhook error")
    notifications.send_discord("msg", log_type="album_error")
    assert "Discord notification failed" in caplog.text


# --- send_notifications ---


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_notifications_calls_both(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_notifications("msg", log_type="album_error")
    assert mock_post.call_count == 2


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_notifications_passes_embed(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    embed = {"title": "T", "description": "d", "color": 0x00FF00}
    notifications.send_notifications(
        "msg", log_type="album_error", embed_data=embed
    )
    assert mock_post.call_count == 2
    # Discord call should have embed
    discord_call = mock_post.call_args_list[1]
    payload = (
        discord_call.kwargs.get("json")
        or discord_call[1].get("json")
    )
    assert "embeds" in payload


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_notifications_filtered_sends_none(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_notifications(
        "msg", log_type="download_started"
    )
    mock_post.assert_not_called()


# --- MarkdownV2 helpers ---


def test_md2_escape_handles_specials():
    raw = "Hello (world)! v1.0_beta-2"
    escaped = notifications.md2_escape(raw)
    # Each MD2 special must be backslash-escaped exactly once.
    for ch in "()!._-":
        assert f"\\{ch}" in escaped
    # Non-special chars are untouched.
    assert "Hello" in escaped


def test_md2_escape_none_and_empty():
    assert notifications.md2_escape(None) == ""
    assert notifications.md2_escape("") == ""


def test_md2_escape_coerces_non_string():
    assert notifications.md2_escape(42) == "42"


def test_md2_link_escapes_label_and_url():
    link = notifications.md2_link("Open (here)", "https://x/y(z)")
    # Label parens are escaped.
    assert "Open \\(here\\)" in link
    # URL closing paren is escaped so MD2 link parsing terminates correctly.
    assert "\\)" in link.split("](", 1)[1]


def test_build_musicbrainz_link_uses_release_group():
    link = notifications.build_musicbrainz_link("mbid-xyz")
    assert "musicbrainz.org/release-group/mbid-xyz" in link


def test_build_musicbrainz_link_empty():
    assert notifications.build_musicbrainz_link("") == ""


# --- Telegram sendPhoto path ---


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_uses_sendphoto_when_photo_url(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_telegram(
        "caption body",
        log_type="album_error",
        photo_url="https://img.example.com/cover.jpg",
        parse_mode="MarkdownV2",
    )
    call = mock_post.call_args
    url = call.args[0] if call.args else call.kwargs.get("url")
    payload = call.kwargs["json"]
    assert url.endswith("/sendPhoto")
    assert payload["photo"] == "https://img.example.com/cover.jpg"
    assert payload["caption"] == "caption body"
    assert payload["parse_mode"] == "MarkdownV2"


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_falls_back_to_text_when_the_photo_is_refused(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    mock_post.side_effect = [
        MagicMock(status_code=400, text="wrong file identifier/HTTP URL specified"),
        MagicMock(status_code=200),
    ]
    notifications.send_telegram(
        "body", log_type="album_error", parse_mode="MarkdownV2",
        photo_url="https://img.example.com/gone.jpg",
    )
    photo, text = mock_post.call_args_list
    assert photo.args[0].endswith("/sendPhoto")
    assert text.args[0].endswith("/sendMessage")
    assert text.kwargs["json"]["text"] == "body"


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_uses_sendmessage_without_photo(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_telegram(
        "body", log_type="album_error", parse_mode="MarkdownV2",
    )
    call = mock_post.call_args
    url = call.args[0] if call.args else call.kwargs.get("url")
    payload = call.kwargs["json"]
    assert url.endswith("/sendMessage")
    assert payload["text"] == "body"
    assert payload["parse_mode"] == "MarkdownV2"


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_truncates_long_caption(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    long_body = "x" * 2000
    notifications.send_telegram(
        long_body, log_type="album_error",
        photo_url="https://i/c.jpg",
    )
    payload = mock_post.call_args.kwargs["json"]
    assert len(payload["caption"]) <= 1024


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_disable_notification_passthrough(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_telegram(
        "msg", log_type="album_error", disable_notification=True,
    )
    payload = mock_post.call_args.kwargs["json"]
    assert payload["disable_notification"] is True


# --- send_notifications routes telegram-specific body ---


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_notifications_uses_telegram_message_when_provided(
    mock_cfg, mock_post, mock_config
):
    mock_cfg.return_value = mock_config
    notifications.send_notifications(
        "plain fallback",
        log_type="album_error",
        telegram_message="*MD2* body",
        telegram_parse_mode="MarkdownV2",
        photo_url="https://i/c.jpg",
    )
    # Two calls: telegram (sendPhoto) + discord
    assert mock_post.call_count == 2
    tg_payload = mock_post.call_args_list[0].kwargs["json"]
    assert tg_payload["caption"] == "*MD2* body"
    assert tg_payload["parse_mode"] == "MarkdownV2"
    assert tg_payload["photo"] == "https://i/c.jpg"


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_embed_with_url(mock_cfg, mock_post, mock_config):
    mock_cfg.return_value = mock_config
    embed = {"title": "T", "description": "d", "url": "http://l/album/x"}
    notifications.send_discord(
        "msg", log_type="album_error", embed_data=embed,
    )
    payload = mock_post.call_args.kwargs["json"]
    assert payload["embeds"][0]["url"] == "http://l/album/x"


@patch("notifications.requests.post")
def test_send_telegram_test_success(mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="ok")
    result = notifications.send_telegram_test("tok", "123")
    assert result["success"] is True
    assert result["error"] == ""
    payload = mock_post.call_args.kwargs["json"]
    assert payload["chat_id"] == "123"
    assert "test notification" in payload["text"]


@patch("notifications.requests.post")
def test_send_telegram_test_missing_credentials(mock_post):
    result = notifications.send_telegram_test("", "123")
    assert result["success"] is False
    assert "Missing" in result["error"]
    mock_post.assert_not_called()


@patch("notifications.requests.post")
def test_send_telegram_test_http_error_returns_status(mock_post):
    mock_post.return_value = MagicMock(status_code=401, text="Unauthorized")
    result = notifications.send_telegram_test("bad_token", "123")
    assert result["success"] is False
    assert "401" in result["error"]


@patch("notifications.requests.post")
def test_send_telegram_test_exception_returns_error(mock_post):
    mock_post.side_effect = Exception("boom")
    result = notifications.send_telegram_test("tok", "123")
    assert result["success"] is False
    assert "boom" in result["error"]


@patch("notifications.requests.post")
def test_send_telegram_test_error_does_not_echo_the_token(mock_post):
    # requests puts the full URL, token included, in a connection error.
    mock_post.side_effect = requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries"
        " exceeded with url: /bot123:SECRET/sendMessage",
    )
    result = notifications.send_telegram_test("123:SECRET", "1")
    assert result["success"] is False
    assert "SECRET" not in result["error"]
    assert "Max retries" in result["error"]


@patch("notifications.requests.post")
def test_send_discord_test_error_does_not_echo_the_webhook(mock_post):
    url = "https://discord.com/api/webhooks/1/SECRET"
    # Like the Telegram case, requests quotes only the path.
    mock_post.side_effect = requests.exceptions.ConnectionError(
        "Max retries exceeded with url: /api/webhooks/1/SECRET",
    )
    result = notifications.send_discord_test(url)
    assert result["success"] is False
    assert "SECRET" not in result["error"]


@patch("notifications.requests.post")
def test_send_discord_test_success(mock_post):
    mock_post.return_value = MagicMock(status_code=204, text="")
    result = notifications.send_discord_test(
        "https://discord.com/api/webhooks/1/abc",
    )
    assert result["success"] is True
    payload = mock_post.call_args.kwargs["json"]
    assert "test notification" in payload["content"]


@patch("notifications.requests.post")
def test_send_discord_test_missing_url(mock_post):
    result = notifications.send_discord_test("")
    assert result["success"] is False
    assert "Missing" in result["error"]
    mock_post.assert_not_called()


@patch("notifications.requests.post")
def test_send_discord_test_http_error_returns_status(mock_post):
    mock_post.return_value = MagicMock(status_code=404, text="Not Found")
    result = notifications.send_discord_test("https://x/y")
    assert result["success"] is False
    assert "404" in result["error"]


# --- send_ntfy & send_ntfy_test ---


@pytest.fixture
def mock_ntfy_config():
    return {
        "ntfy_enabled": True,
        "ntfy_url": "https://ntfy.sh",
        "ntfy_topic": "test-topic",
        "ntfy_token": "tk_123",
        "ntfy_priority": "default",
        "ntfy_log_types": ["album_error", "partial_success", "download_success"],
    }


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_sends_message(mock_cfg, mock_post, mock_ntfy_config):
    mock_cfg.return_value = mock_ntfy_config
    notifications.send_ntfy("Download completed", log_type="download_success")
    mock_post.assert_called_once()
    url = mock_post.call_args[0][0]
    assert url == "https://ntfy.sh/"
    payload = mock_post.call_args.kwargs.get("json") or mock_post.call_args[1].get("json")
    headers = mock_post.call_args.kwargs.get("headers") or mock_post.call_args[1].get("headers")
    assert payload["message"] == "Download completed"
    assert payload["topic"] == "test-topic"
    assert "cd" in payload["tags"]
    assert headers["Authorization"] == "Bearer tk_123"


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_filters_log_type(mock_cfg, mock_post, mock_ntfy_config):
    mock_cfg.return_value = mock_ntfy_config
    notifications.send_ntfy("Starting download", log_type="download_started")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_disabled_does_not_send(mock_cfg, mock_post, mock_ntfy_config):
    mock_ntfy_config["ntfy_enabled"] = False
    mock_cfg.return_value = mock_ntfy_config
    notifications.send_ntfy("msg", log_type="album_error")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_missing_topic_does_not_send(mock_cfg, mock_post, mock_ntfy_config):
    mock_ntfy_config["ntfy_topic"] = ""
    mock_cfg.return_value = mock_ntfy_config
    notifications.send_ntfy("msg", log_type="album_error")
    mock_post.assert_not_called()


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_handles_attachment_and_click(mock_cfg, mock_post, mock_ntfy_config):
    mock_cfg.return_value = mock_ntfy_config
    notifications.send_ntfy(
        "msg",
        log_type="album_error",
        title="Custom Title",
        click_url="https://youtube.com/watch?v=123",
        attach_url="https://cover.art/img.jpg",
    )
    mock_post.assert_called_once()
    payload = mock_post.call_args.kwargs.get("json") or mock_post.call_args[1].get("json")
    assert payload["title"] == "Custom Title"
    assert payload["click"] == "https://youtube.com/watch?v=123"
    assert payload["attach"] == "https://cover.art/img.jpg"
    assert payload["priority"] == 4


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_handles_http_error(mock_cfg, mock_post, mock_ntfy_config, caplog):
    mock_cfg.return_value = mock_ntfy_config
    mock_post.return_value = MagicMock(status_code=500, text="Internal Server Error")
    notifications.send_ntfy("msg", log_type="album_error")
    assert "Ntfy returned 500" in caplog.text


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_handles_exception(mock_cfg, mock_post, mock_ntfy_config, caplog):
    mock_cfg.return_value = mock_ntfy_config
    mock_post.side_effect = Exception("connection refused")
    notifications.send_ntfy("msg", log_type="album_error")
    assert "Ntfy notification failed: connection refused" in caplog.text


@patch("notifications.requests.post")
def test_send_ntfy_test_success(mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="")
    result = notifications.send_ntfy_test(
        "https://ntfy.sh", "my-topic", token="tk_abc", priority="high",
    )
    assert result["success"] is True
    assert result["error"] == ""
    url = mock_post.call_args[0][0]
    assert url == "https://ntfy.sh/"
    headers = mock_post.call_args.kwargs.get("headers") or mock_post.call_args[1].get("headers")
    assert headers["Authorization"] == "Bearer tk_abc"


def test_send_ntfy_test_missing_topic():
    result = notifications.send_ntfy_test("https://ntfy.sh", "")
    assert result["success"] is False
    assert "Missing Ntfy topic" in result["error"]


def test_send_ntfy_test_invalid_url():
    result = notifications.send_ntfy_test("ftp://bad-url", "topic")
    assert result["success"] is False
    assert "Server URL must start with http://" in result["error"]


@patch("notifications.requests.post")
def test_send_ntfy_test_http_error(mock_post):
    mock_post.return_value = MagicMock(status_code=403, text="Forbidden")
    result = notifications.send_ntfy_test("https://ntfy.sh", "topic")
    assert result["success"] is False
    assert "HTTP 403: Forbidden" in result["error"]


@patch("notifications.requests.post")
def test_send_ntfy_test_timeout(mock_post):
    import requests
    mock_post.side_effect = requests.exceptions.Timeout()
    result = notifications.send_ntfy_test("https://ntfy.sh", "topic")
    assert result["success"] is False
    assert "timed out after 10s" in result["error"]


@patch("notifications.send_ntfy")
@patch("notifications.send_discord")
@patch("notifications.send_telegram")
def test_send_notifications_dispatches_to_ntfy(mock_tg, mock_dc, mock_ntfy):
    embed = {
        "title": "Album Downloaded",
        "url": "https://music.youtube.com",
        "thumbnail": "https://img/cover.jpg",
    }
    notifications.send_notifications(
        "Album is ready",
        log_type="album_success",
        embed_data=embed,
        photo_url="https://img/photo.jpg",
    )
    mock_tg.assert_called_once()
    mock_dc.assert_called_once()
    mock_ntfy.assert_called_once_with(
        "Album is ready",
        log_type="album_success",
        title="Album Downloaded",
        click_url="https://music.youtube.com",
        attach_url="https://img/photo.jpg",
    )



@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_posts_json_to_server_root(mock_cfg, mock_post, mock_ntfy_config):
    mock_ntfy_config["ntfy_url"] = "https://push.example.com/ntfy/"
    mock_cfg.return_value = mock_ntfy_config
    notifications.send_ntfy("msg", log_type="download_success")
    assert mock_post.call_args[0][0] == "https://push.example.com/ntfy/"
    payload = mock_post.call_args.kwargs["json"]
    assert payload["topic"] == "test-topic"
    assert payload["priority"] == 3


@pytest.mark.parametrize("value,expected", [
    ("min", 1), ("low", 2), ("default", 3), ("high", 4), ("urgent", 5),
    ("max", 5), ("HIGH", 4), ("1", 1), ("5", 5), (2, 2), ("bogus", 3),
    (None, 3), ("", 3), ("9", 3), (0, 3),
])
@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_priority_is_an_int(
    mock_cfg, mock_post, mock_ntfy_config, value, expected,
):
    mock_ntfy_config["ntfy_priority"] = value
    mock_cfg.return_value = mock_ntfy_config
    notifications.send_ntfy("msg", log_type="download_success")
    assert mock_post.call_args.kwargs["json"]["priority"] == expected


@patch("notifications.requests.post")
def test_send_ntfy_test_posts_json_to_server_root(mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="")
    notifications.send_ntfy_test("https://ntfy.sh/", "my-topic", priority="high")
    assert mock_post.call_args[0][0] == "https://ntfy.sh/"
    payload = mock_post.call_args.kwargs["json"]
    assert payload["topic"] == "my-topic"
    assert payload["priority"] == 4


@patch("notifications.requests.post")
def test_send_ntfy_test_default_priority_is_an_int(mock_post):
    mock_post.return_value = MagicMock(status_code=200, text="")
    notifications.send_ntfy_test("https://ntfy.sh", "my-topic")
    assert mock_post.call_args.kwargs["json"]["priority"] == 3


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_telegram_exception_does_not_log_the_bot_token(
    mock_cfg, mock_post, mock_config, caplog,
):
    mock_config["telegram_bot_token"] = "123456:SECRET-abc"
    mock_cfg.return_value = mock_config
    mock_post.side_effect = Exception(
        "HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries"
        " exceeded with url: /bot123456:SECRET-abc/sendMessage"
    )
    notifications.send_telegram("msg", log_type="album_error")
    assert "Telegram notification failed" in caplog.text
    assert "SECRET-abc" not in caplog.text


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_discord_exception_does_not_log_the_webhook_token(
    mock_cfg, mock_post, mock_config, caplog,
):
    mock_config["discord_webhook_url"] = (
        "https://discord.com/api/webhooks/111/TOKENxyz"
    )
    mock_cfg.return_value = mock_config
    mock_post.side_effect = Exception(
        "HTTPSConnectionPool(host='discord.com', port=443): Max retries"
        " exceeded with url: /api/webhooks/111/TOKENxyz; also"
        " https://discord.com/api/webhooks/111/TOKENxyz"
    )
    notifications.send_discord("msg", log_type="album_error")
    assert "Discord notification failed" in caplog.text
    assert "TOKENxyz" not in caplog.text


@patch("notifications.requests.post")
@patch("notifications.load_config")
def test_send_ntfy_exception_does_not_log_the_token(
    mock_cfg, mock_post, mock_ntfy_config, caplog,
):
    mock_cfg.return_value = mock_ntfy_config
    mock_post.side_effect = Exception("bad header Bearer tk_123")
    notifications.send_ntfy("msg", log_type="album_error")
    assert "Ntfy notification failed" in caplog.text
    assert "tk_123" not in caplog.text


def test_md2_escape_escapes_backslash():
    assert notifications.md2_escape("a\\b") == "a\\\\b"


def test_truncate_md2_cuts_at_a_line_boundary():
    lines = ["*Bold line*", "_Error: " + "x" * 200 + "_"]
    text = "\n".join(lines)
    out = notifications._truncate_caption(text, 100, md2_safe=True)
    assert len(out) <= 100
    assert out == lines[0] + "\n…"


def test_truncate_md2_never_ends_in_a_dangling_backslash():
    text = "a" * 98 + "\\." + "b" * 10
    out = notifications._truncate_caption(text, 100, md2_safe=True)
    assert len(out) <= 100
    assert not out[:-1].endswith("\\")


class TestApprise:
    def _cfg(self, **kw):
        base = {"apprise_enabled": True, "apprise_urls": "json://a.example\njson://b.example",
                "apprise_log_types": ["album_error"]}
        base.update(kw)
        return base

    def test_url_list(self):
        assert notifications.apprise_url_list(" a://x \n\n b://y, c://z ") == ["a://x", "b://y", "c://z"]
        assert notifications.apprise_url_list(["a://x", " "]) == ["a://x"]

    @patch("notifications._notify_apprise")
    @patch("notifications.load_config")
    def test_send_filters_by_type(self, mock_cfg, mock_notify):
        mock_cfg.return_value = self._cfg()
        mock_notify.return_value = {"success": True, "error": ""}
        notifications.send_apprise("hello", log_type="download_success")
        mock_notify.assert_not_called()
        notifications.send_apprise("hello", log_type="album_error", title="T")
        mock_notify.assert_called_once_with(["json://a.example", "json://b.example"], "T", "hello")

    @patch("notifications._notify_apprise")
    @patch("notifications.load_config")
    def test_disabled(self, mock_cfg, mock_notify):
        mock_cfg.return_value = self._cfg(apprise_enabled=False)
        notifications.send_apprise("hello", log_type="album_error")
        mock_notify.assert_not_called()

    def test_notify_reports_bad_urls(self):
        result = notifications._notify_apprise(["not a url"], "t", "b")
        assert result["success"] is False

    @patch("apprise.Apprise.notify", return_value=True)
    def test_notify_ok(self, _notify):
        result = notifications._notify_apprise(["json://localhost", "nonsense"], "t", "b")
        assert result["success"] is True
        assert "1 URL" in result["error"]

    def test_test_needs_url(self):
        assert notifications.send_apprise_test("")["success"] is False

    @patch("notifications.send_apprise")
    @patch("notifications.send_ntfy")
    @patch("notifications.send_discord")
    @patch("notifications.send_telegram")
    def test_send_notifications_includes_apprise(self, _t, _d, _n, mock_apprise):
        notifications.send_notifications("msg", log_type="album_error", embed_data={"title": "Title"})
        mock_apprise.assert_called_once_with("msg", log_type="album_error", title="Title")
