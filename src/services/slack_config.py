"""
slack_config.py - where Slack settings live.

Same split as telegram_config: the two tokens are secrets in KeyManager
(providers "slack_bot" and "slack_app"), everything else is plain settings
under the "slack" section of ~/.cortex/settings.json. The settings shape is
Telegram's on purpose, so the shared monitor reads both the same way.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from typing import Iterable, Optional

from src.config.settings import get_settings
from src.core.key_manager import get_key_manager
from src.services.telegram_config import (
    EVENTS,
    PAIR_EXPIRY_OPTIONS,
    _normalize_expiry,
    _normalize_max_chars,
    _normalize_time,
    _read_events,
)
from src.services.telegram_config import (
    TelegramConfig as SlackConfig,
)

log = logging.getLogger("slack_config")

__all__ = ["SlackConfig", "EVENTS", "PAIR_EXPIRY_OPTIONS", "load", "get_token",
           "get_app_token", "has_token", "set_tokens", "clear_token", "manifest",
           "create_app_url"]

SECTION = "slack"
BOT_PROVIDER = "slack_bot"     # xoxb-: posts, edits, reacts, uploads
APP_PROVIDER = "slack_app"     # xapp-: opens the Socket Mode connection only

_BOT_RE = re.compile(r"^xoxb-[0-9A-Za-z-]{20,250}$")
_APP_RE = re.compile(r"^xapp-[0-9A-Za-z-]{20,250}$")

_DEFAULT_QUIET_START = "22:00"
_DEFAULT_QUIET_END = "07:00"

APP_NAME = "Cortex"

# What the app may do. Every scope is used by the client; nothing reads
# channels: the app lives in its own direct message.
BOT_SCOPES = ("chat:write", "im:history", "im:read", "im:write", "reactions:write",
              "files:read", "files:write")
BOT_EVENTS = ("message.im",)


def load() -> SlackConfig:
    """Read Slack settings, validating as it goes."""
    s = get_settings()
    # Shared state v1: pick up a change made in Cortex CLI without a restart.
    try:
        from src.core import shared_state
        shared_state.pull_remote_into_settings(s)
    except Exception as e:
        log.debug("[Slack] shared-state read skipped: %s", e)
    return SlackConfig(
        enabled=s.get(SECTION, "enabled", default=False) is True,
        chat_id=str(s.get(SECTION, "chat_id", default="") or "").strip(),
        events=_read_events(s.get(SECTION, "events", default=None)),
        quiet_enabled=s.get(SECTION, "quiet_hours", "enabled", default=False) is True,
        quiet_start=_normalize_time(s.get(SECTION, "quiet_hours", "start", default=None),
                                    _DEFAULT_QUIET_START),
        quiet_end=_normalize_time(s.get(SECTION, "quiet_hours", "end", default=None),
                                  _DEFAULT_QUIET_END),
        pair_expiry=_normalize_expiry(s.get(SECTION, "pairing", "expiry", default=None)),
        pair_reusable=s.get(SECTION, "pairing", "reusable", default=False) is True,
        inbound_enabled=s.get(SECTION, "inbound", "enabled", default=False) is True,
        summary_enabled=s.get(SECTION, "summary", "enabled", default=True) is True,
        summary_max_chars=_normalize_max_chars(
            s.get(SECTION, "summary", "max_chars", default=None)),
    )


def _get(provider: str) -> Optional[str]:
    """KeyManager first, then the shared 0600 file written by Cortex CLI."""
    try:
        value = get_key_manager().get_key(provider)
    except Exception as e:
        log.error("[Slack] Could not read a token: %s", type(e).__name__)
        value = None
    if value:
        return value
    try:
        from src.core import shared_state
        kind = "appToken" if provider == APP_PROVIDER else "botToken"
        return shared_state.read_secret("slack", kind)
    except Exception as e:
        log.debug("[Slack] shared token read skipped: %s", e)
        return None


def get_token() -> Optional[str]:
    """The bot token, but only when the app token is saved too: the client
    needs both, and half a setup must read as "no token" everywhere."""
    bot = _get(BOT_PROVIDER)
    return bot if bot and _get(APP_PROVIDER) else None


def get_app_token() -> Optional[str]:
    return _get(APP_PROVIDER)


def has_token() -> bool:
    return bool(get_token())


def token_state() -> dict:
    """Which of the two tokens is saved, for the settings page."""
    return {"bot": bool(_get(BOT_PROVIDER)), "app": bool(_get(APP_PROVIDER))}


def _clean(raw: str) -> str:
    return (raw or "").strip().strip("'\"")


def set_tokens(bot: str = "", app: str = "") -> str:
    """Validate and store whichever tokens were given.

    Returns "ok", "bad-bot" or "bad-app". Nothing is stored unless every
    supplied token has the right shape, so one typo never leaves a mix.
    """
    bot, app = _clean(bot), _clean(app)
    if bot and not _BOT_RE.match(bot):
        log.warning("[Slack] Rejected bot token: not an xoxb- token")
        return "bad-bot"
    if app and not _APP_RE.match(app):
        log.warning("[Slack] Rejected app token: not an xapp- token")
        return "bad-app"
    km = get_key_manager()
    for provider, value in ((BOT_PROVIDER, bot), (APP_PROVIDER, app)):
        if value and not km.store_key(provider, value):
            log.error("[Slack] KeyManager refused to store a token")
            return "error"
        if value:
            try:
                from src.core import shared_state
                shared_state.write_secret("slack", "appToken" if provider == APP_PROVIDER else "botToken", value)
            except Exception as e:
                log.warning("[Slack] shared token mirror failed: %s", e)
    return "ok"


def clear_token() -> bool:
    """Forget both tokens. The paired chat is left alone."""
    ok = True
    for provider in (BOT_PROVIDER, APP_PROVIDER):
        try:
            get_key_manager().delete_key(provider)
        except Exception as e:
            log.error("[Slack] Could not delete a token: %s", type(e).__name__)
            ok = False
    try:
        from src.core import shared_state
        shared_state.clear_secret("slack", "botToken")
        shared_state.clear_secret("slack", "appToken")
    except Exception as e:
        log.debug("[Slack] shared token clear skipped: %s", e)
    return ok


def set_enabled(value: bool) -> None:
    get_settings().set(SECTION, "enabled", bool(value))


def set_chat_id(value: str) -> None:
    get_settings().set(SECTION, "chat_id", str(value or "").strip())


def set_events(events: Iterable[str]) -> None:
    s = get_settings()
    chosen = {name for name in events if name in EVENTS}
    for name in EVENTS:
        s.set(SECTION, "events", name, name in chosen)


def set_quiet_hours(enabled: bool, start: str, end: str) -> None:
    s = get_settings()
    s.set(SECTION, "quiet_hours", "enabled", bool(enabled))
    s.set(SECTION, "quiet_hours", "start", _normalize_time(start, _DEFAULT_QUIET_START))
    s.set(SECTION, "quiet_hours", "end", _normalize_time(end, _DEFAULT_QUIET_END))


def set_summary(enabled: bool, max_chars: Optional[int] = None) -> None:
    s = get_settings()
    s.set(SECTION, "summary", "enabled", bool(enabled))
    if max_chars is not None:
        s.set(SECTION, "summary", "max_chars", _normalize_max_chars(max_chars))


def set_pairing(expiry: str, reusable: bool) -> None:
    s = get_settings()
    s.set(SECTION, "pairing", "expiry", _normalize_expiry(expiry))
    s.set(SECTION, "pairing", "reusable", bool(reusable))


def set_inbound(enabled: bool) -> None:
    get_settings().set(SECTION, "inbound", "enabled", bool(enabled))


def manifest() -> dict:
    """The Slack app this feature needs: a bot in its own DM, Socket Mode on,
    so no public URL or server is involved."""
    return {
        "_metadata": {"major_version": 1},
        "display_information": {
            "name": APP_NAME,
            "description": "Run reports and prompts for Cortex AI IDE on your computer.",
            "background_color": "#1f1f24",
        },
        "features": {
            "app_home": {"home_tab_enabled": False, "messages_tab_enabled": True,
                         "messages_tab_read_only_enabled": False},
            "bot_user": {"display_name": APP_NAME, "always_online": True},
        },
        "oauth_config": {"scopes": {"bot": list(BOT_SCOPES)}},
        "settings": {
            "event_subscriptions": {"bot_events": list(BOT_EVENTS)},
            "interactivity": {"is_enabled": True},
            "org_deploy_enabled": False,
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }


def create_app_url() -> str:
    """Slack's documented "create app from manifest" link, pre-filled."""
    blob = json.dumps(manifest(), separators=(",", ":"))
    return "https://api.slack.com/apps?new_app=1&manifest_json=" + urllib.parse.quote(blob)
