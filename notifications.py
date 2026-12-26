"""Telegram, Discord, Ntfy and Apprise notifications."""

import logging

import requests

from config import load_config

logger = logging.getLogger(__name__)


# Telegram MarkdownV2 reserves these characters; any literal occurrence in
# user-supplied text must be backslash-escaped or Telegram rejects the
# request. See https://core.telegram.org/bots/api#markdownv2-style.
_MD2_SPECIALS = "\\_*[]()~`>#+-=|{}.!"
_TELEGRAM_CAPTION_LIMIT = 1024
_TELEGRAM_TEXT_LIMIT = 4096
_DISCORD_CONTENT_LIMIT = 2000
_NTFY_PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5, "max": 5}


def md2_escape(text):
    """Escape MarkdownV2 special characters in user-supplied text.

    Args:
        text: Arbitrary string. ``None`` is treated as empty.

    Returns:
        String safe to interpolate into a MarkdownV2 message body.
    """
    if not text:
        return ""
    out = []
    for ch in str(text):
        if ch in _MD2_SPECIALS:
            out.append("\\")
        out.append(ch)
    return "".join(out)


def md2_link(label, url):
    """Build a MarkdownV2 inline link with a properly escaped label.

    Args:
        label: Visible link text (will be MD2-escaped).
        url: Target URL. Parentheses and backslashes are escaped per
            the MarkdownV2 link rules.
    """
    safe_label = md2_escape(label)
    safe_url = (url or "").replace("\\", "\\\\").replace(")", "\\)")
    return f"[{safe_label}]({safe_url})"


def build_musicbrainz_link(album_mbid):
    """Return a MarkdownV2 link to the MusicBrainz release group."""
    if not album_mbid:
        return ""
    return md2_link(
        "MusicBrainz",
        f"https://musicbrainz.org/release-group/{album_mbid}",
    )


def _truncate_caption(text, limit, *, md2_safe=False):
    if len(text) <= limit:
        return text
    if md2_safe:
        truncated = text[: limit - 1]
        last_nl = truncated.rfind("\n")
        if last_nl != -1:
            return truncated[:last_nl] + "\n…"
        return truncated.rstrip("\\") + "…"
    return text[: limit - 1] + "…"


def _redact(text, *secrets):
    text = str(text)
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


def _ntfy_priority(value):
    if isinstance(value, str):
        value = value.strip().lower()
        if value in _NTFY_PRIORITIES:
            return _NTFY_PRIORITIES[value]
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 3
    return number if 1 <= number <= 5 else 3


def send_telegram(
    message, log_type=None, *, parse_mode=None,
    photo_url=None, disable_notification=False,
):
    """Send a message via Telegram bot API.

    Args:
        message: Text body. When ``parse_mode`` is ``"MarkdownV2"`` the
            caller is responsible for escaping any literal MD2 specials
            via ``md2_escape`` / ``md2_link``.
        log_type: If set, only send when this type appears in the
            configured ``telegram_log_types`` list.
        parse_mode: ``None`` (plain text) or ``"MarkdownV2"``.
        photo_url: When set, use ``sendPhoto`` so the artwork renders
            inline with ``message`` as the caption. Captions are
            truncated to Telegram's 1024-char limit.
        disable_notification: If true, the message arrives silently
            (no sound / vibration on the recipient device).
    """
    config = load_config()
    if not (
        config.get("telegram_enabled")
        and config.get("telegram_bot_token")
        and config.get("telegram_chat_id")
    ):
        return

    if log_type is not None:
        allowed_types = config.get("telegram_log_types", [])
        if log_type not in allowed_types:
            return

    try:
        token = config["telegram_bot_token"]
        chat_id = config["telegram_chat_id"]
        is_md2 = parse_mode == "MarkdownV2"
        if photo_url:
            url = f"https://api.telegram.org/bot{token}/sendPhoto"
            payload = {
                "chat_id": chat_id,
                "photo": photo_url,
                "caption": _truncate_caption(
                    message, _TELEGRAM_CAPTION_LIMIT, md2_safe=is_md2,
                ),
                "disable_notification": disable_notification,
            }
        else:
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            payload = {
                "chat_id": chat_id,
                "text": _truncate_caption(
                    message, _TELEGRAM_TEXT_LIMIT, md2_safe=is_md2,
                ),
                "disable_notification": disable_notification,
            }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code != 200:
            logger.warning(
                "Telegram API returned %d: %s",
                response.status_code, response.text[:500],
            )
            if photo_url and response.status_code == 400:
                send_telegram(
                    message, log_type, parse_mode=parse_mode,
                    disable_notification=disable_notification,
                )
    except Exception as e:
        logger.warning(
            "Telegram notification failed: %s",
            _redact(e, config.get("telegram_bot_token")),
        )


def send_discord(message, log_type=None, embed_data=None):
    """Send a message or embed via Discord webhook.

    Args:
        message: Fallback text content.
        log_type: If set, only send when this type is in the
            configured discord_log_types list.
        embed_data: Optional dict with title, description, color,
            thumbnail, and fields for a Discord embed.
    """
    config = load_config()
    if not config.get("discord_enabled"):
        return
    webhook_url = config.get("discord_webhook_url", "")
    if not webhook_url:
        return
    if log_type is not None:
        allowed_types = config.get("discord_log_types", [])
        if log_type not in allowed_types:
            return
    try:
        payload = {"allowed_mentions": {"parse": []}}
        if embed_data:
            embed = {
                "title": embed_data.get("title", ""),
                "description": embed_data.get("description", ""),
                "color": embed_data.get("color", 0x10B981),
            }
            if embed_data.get("thumbnail"):
                embed["thumbnail"] = {"url": embed_data["thumbnail"]}
            if embed_data.get("fields"):
                embed["fields"] = embed_data["fields"]
            if embed_data.get("url"):
                embed["url"] = embed_data["url"]
            payload["embeds"] = [embed]
        else:
            payload["content"] = _truncate_caption(
                message, _DISCORD_CONTENT_LIMIT,
            )
        response = requests.post(webhook_url, json=payload, timeout=10)
        if response.status_code >= 300:
            logger.warning(
                "Discord webhook returned %d: %s",
                response.status_code, response.text[:500],
            )
    except Exception as e:
        logger.warning(
            "Discord notification failed: %s",
            _redact(
                e, webhook_url, webhook_url.rstrip("/").rsplit("/", 1)[-1],
            ),
        )



def send_ntfy(
    message, log_type=None, *, title=None, priority=None,
    tags=None, click_url=None, attach_url=None,
):
    """Send a notification via Ntfy.

    Args:
        message: Plain-text / Markdown message body.
        log_type: If set, only send when this type is in the
            configured ntfy_log_types list.
        title: Optional notification title.
        priority: Optional priority override (1-5 or min/low/default/high/urgent).
        tags: Optional list of tag strings or comma-separated string.
        click_url: Optional URL to open when clicking the notification.
        attach_url: Optional URL of an attachment/image to display.
    """
    config = load_config()
    if not config.get("ntfy_enabled"):
        return
    topic = (config.get("ntfy_topic") or "").strip()
    if not topic:
        return
    if log_type is not None:
        allowed_types = config.get("ntfy_log_types", [])
        if log_type not in allowed_types:
            return

    server_url = (config.get("ntfy_url") or "https://ntfy.sh").strip().rstrip("/")
    token = (config.get("ntfy_token") or "").strip()
    cfg_priority = config.get("ntfy_priority", "default")

    effective_priority = priority or cfg_priority
    effective_tags = []
    if tags:
        if isinstance(tags, str):
            effective_tags = [t.strip() for t in tags.split(",") if t.strip()]
        elif isinstance(tags, (list, tuple)):
            effective_tags = list(tags)
    elif log_type == "album_error":
        effective_tags = ["warning", "x"]
        if not priority:
            effective_priority = "high"
    elif log_type in ("partial_success", "import_partial"):
        effective_tags = ["warning", "cd"]
    elif log_type in ("download_success", "import_success"):
        effective_tags = ["sparkles", "cd"]
    elif log_type == "manual_download":
        effective_tags = ["musical_note"]
    else:
        effective_tags = ["musical_note"]

    payload = {
        "topic": topic,
        "message": message,
        "title": title or "Lidarr YouTube Downloader",
    }
    payload["priority"] = _ntfy_priority(effective_priority)
    if effective_tags:
        payload["tags"] = effective_tags
    if click_url:
        payload["click"] = click_url
    if attach_url:
        payload["attach"] = attach_url

    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        res = requests.post(
            server_url + "/", json=payload, headers=headers, timeout=10,
        )
        if res.status_code >= 300:
            logger.warning(
                "Ntfy returned %d: %s",
                res.status_code, (res.text or "")[:500],
            )
    except Exception as e:
        logger.warning("Ntfy notification failed: %s", _redact(e, token))


def apprise_url_list(value):
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = str(value or "").replace(",", "\n").splitlines()
    return [u.strip() for u in items if u and u.strip()]


def _notify_apprise(urls, title, body):
    try:
        import apprise
    except ImportError:
        return {"success": False, "error": "Apprise is not installed"}
    client = apprise.Apprise()
    rejected = [u for u in urls if not client.add(u)]
    if not len(client):
        return {"success": False, "error": "No valid Apprise URL"}
    try:
        ok = client.notify(body=body, title=title)
    except Exception as e:
        return {"success": False, "error": _redact(e, *urls)}
    if not ok:
        return {
            "success": False,
            "error": "At least one Apprise service refused the message",
        }
    if rejected:
        return {
            "success": True,
            "error": f"{len(rejected)} URL(s) not recognised by Apprise",
        }
    return {"success": True, "error": ""}


def send_apprise(message, log_type=None, *, title=None):
    config = load_config()
    if not config.get("apprise_enabled"):
        return
    urls = apprise_url_list(config.get("apprise_urls"))
    if not urls:
        return
    if log_type is not None and log_type not in config.get("apprise_log_types", []):
        return
    result = _notify_apprise(
        urls, title or "Lidarr YouTube Downloader", str(message or ""),
    )
    if not result["success"] or result["error"]:
        logger.warning("Apprise notification: %s", result["error"])


def send_apprise_test(urls, message=None):
    urls = apprise_url_list(urls)
    if not urls:
        return {"success": False, "error": "Missing Apprise URL"}
    body = message or (
        "If you can see this, Apprise is configured correctly."
    )
    return _notify_apprise(
        urls, "✅ Lidarr YouTube Downloader — test notification", body,
    )


def send_notifications(
    message, log_type=None, embed_data=None, *,
    telegram_message=None, telegram_parse_mode=None,
    photo_url=None, disable_notification=False,
):
    """Send a notification to all configured channels.

    Args:
        message: Plain-text fallback used by configured channels when no
            channel-specific override is provided.
        log_type: Filter key for per-channel log type filtering.
        embed_data: Optional Discord embed payload (see ``send_discord``).
            May include a ``thumbnail`` URL and a ``url`` deep link.
        telegram_message: Optional Telegram-only body. Use this when
            the Telegram message uses ``MarkdownV2`` formatting that
            would render badly on Discord.
        telegram_parse_mode: Optional Telegram parse mode (e.g.
            ``"MarkdownV2"``). Required if ``telegram_message`` contains
            MD2 markup.
        photo_url: Optional cover-art URL. Telegram will render it via
            ``sendPhoto`` with the message as the caption. Discord
            already receives the same URL via ``embed_data['thumbnail']``
            when set by the caller. Ntfy receives it via attachment URL.
        disable_notification: Telegram-only silent delivery flag.
    """
    send_telegram(
        telegram_message if telegram_message is not None else message,
        log_type=log_type,
        parse_mode=telegram_parse_mode,
        photo_url=photo_url,
        disable_notification=disable_notification,
    )
    send_discord(message, log_type=log_type, embed_data=embed_data)

    ntfy_title = embed_data.get("title") if embed_data else None
    ntfy_click = embed_data.get("url") if embed_data else None
    ntfy_attach = photo_url or (embed_data.get("thumbnail") if embed_data else None)
    send_ntfy(
        message,
        log_type=log_type,
        title=ntfy_title,
        click_url=ntfy_click,
        attach_url=ntfy_attach,
    )
    send_apprise(message, log_type=log_type, title=ntfy_title)



def send_telegram_test(bot_token, chat_id, message=None):
    """Send a one-off Telegram test message and return a status dict.

    Unlike :func:`send_telegram` this bypasses ``load_config()`` so the
    UI can validate credentials entered in the form *before* persisting
    them. Returns ``{"success": bool, "error": str}``.
    """
    if not bot_token or not chat_id:
        return {"success": False, "error": "Missing bot token or chat ID"}
    body = message or (
        "✅ Lidarr YouTube Downloader — test notification\n"
        "If you can see this, your Telegram bot is configured correctly."
    )
    try:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        res = requests.post(
            url,
            json={"chat_id": chat_id, "text": body},
            timeout=10,
        )
        if res.status_code == 200:
            return {"success": True, "error": ""}
        snippet = (res.text or "")[:300]
        return {
            "success": False,
            "error": f"HTTP {res.status_code}: {snippet}",
        }
    except requests.exceptions.Timeout:
        return {"success": False, "error": "Request timed out after 10s"}
    except Exception as exc:
        # A connection error quotes the request URL, which carries the token.
        return {"success": False, "error": _redact(exc, bot_token)}


def send_discord_test(webhook_url, message=None):
    """Send a one-off Discord test message and return a status dict.

    Bypasses ``load_config()`` so the UI can validate the webhook URL
    entered in the form *before* persisting it.
    """
    if not webhook_url:
        return {"success": False, "error": "Missing webhook URL"}
    body = message or (
        "✅ **Lidarr YouTube Downloader — test notification**\n"
        "If you can see this, your Discord webhook is configured correctly."
    )
    try:
        res = requests.post(
            webhook_url,
            json={"content": body},
            timeout=10,
        )
        if 200 <= res.status_code < 300:
            return {"success": True, "error": ""}
        snippet = (res.text or "")[:300]
        return {
            "success": False,
            "error": f"HTTP {res.status_code}: {snippet}",
        }
    except requests.exceptions.Timeout:
        return {"success": False, "error": "Request timed out after 10s"}
    except Exception as exc:
        # The error quotes the URL path; its last segment is the webhook token.
        token = webhook_url.rstrip("/").rsplit("/", 1)[-1]
        return {"success": False, "error": _redact(exc, webhook_url, token)}


def send_ntfy_test(
    server_url, topic, token=None, priority=None, message=None,
):
    """Send a one-off Ntfy test message and return a status dict.

    Bypasses ``load_config()`` so the UI can validate credentials entered
    in the form *before* persisting them. Returns ``{"success": bool, "error": str}``.
    """
    topic = (topic or "").strip()
    if not topic:
        return {"success": False, "error": "Missing Ntfy topic"}
    server = (server_url or "https://ntfy.sh").strip().rstrip("/")
    if not server.startswith(("http://", "https://")):
        return {
            "success": False,
            "error": "Server URL must start with http:// or https://",
        }

    body = message or (
        "✅ **Lidarr YouTube Downloader — test notification**\n"
        "If you can see this, your Ntfy server is configured correctly."
    )
    payload = {
        "topic": topic,
        "message": body,
        "title": "Lidarr YouTube Downloader — Test",
        "tags": ["white_check_mark", "musical_note"],
        "priority": _ntfy_priority(priority),
    }
    headers = {}
    if token and str(token).strip():
        headers["Authorization"] = f"Bearer {str(token).strip()}"

    try:
        res = requests.post(
            server + "/", json=payload, headers=headers, timeout=10,
        )
        if 200 <= res.status_code < 300:
            return {"success": True, "error": ""}
        snippet = (res.text or "")[:300]
        return {
            "success": False,
            "error": f"HTTP {res.status_code}: {snippet}",
        }
    except requests.exceptions.Timeout:
        return {"success": False, "error": "Request timed out after 10s"}
    except Exception as exc:
        return {"success": False, "error": str(exc)}

