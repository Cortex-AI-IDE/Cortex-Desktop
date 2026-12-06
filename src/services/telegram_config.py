"""
telegram_config.py - where Telegram settings actually live.

Two kinds of state, different homes: the bot token is a secret and lives in
KeyManager (keys.enc, provider "telegram"), while enabled, chat_id, event flags
and quiet hours are plain and live in ~/.cortex/settings.json. The split is
required, not preference: config/settings.py blanks any field ending in _key,
_token or _secret, so telegram_bot_token would be written as ***.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from src.config.settings import get_settings
from src.core.key_manager import get_key_manager

log = logging.getLogger("telegram_config")

# KeyManager provider slug. It also becomes the OS credential target
# ``cortex_telegram_api_key``, so it must stay lowercase and stable: renaming
# it orphans every stored token.
TOKEN_PROVIDER = "telegram"

# BotFather issues "<bot id>:<secret>", e.g. 8123456789:AAH8xQ-... The anchor
# matters: without it a pasted webhook URL or a bare chat id is accepted and
# the user only learns it is wrong at the first send.
_TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,40}$")

# The four events the notifier may send. Order is the order the UI lists them.
EVENTS: tuple[str, ...] = ("started", "blocked", "finished", "failed")

_DEFAULT_QUIET_START = "22:00"
_DEFAULT_QUIET_END = "07:00"

# Pairing code lifetime presets, as keys rather than seconds. A settings.json
# holding "30d" stays readable, and the UI sends the same string straight back,
# so there is exactly one vocabulary to keep in sync.
PAIR_EXPIRY_OPTIONS: tuple[str, ...] = ("60m", "24h", "7d", "30d", "90d", "unlimited")

# ``None`` means "no deadline": the code stays valid until it is used, replaced
# or cancelled. That is a deliberate choice, not a missing value.
PAIR_EXPIRY_SECONDS: dict[str, Optional[float]] = {
    "60m": 3600.0,
    "24h": 86400.0,
    "7d": 604800.0,
    "30d": 2592000.0,
    "90d": 7776000.0,
    "unlimited": None,
}

_DEFAULT_PAIR_EXPIRY = "60m"

# The finished message can carry the answer itself. Capped so one turn stays
# one message: Telegram refuses anything over 4096 characters, and an answer
# that arrives as five separate messages is worse than a summary.
SUMMARY_DEFAULT_CHARS = 2500
SUMMARY_MIN_CHARS = 200
SUMMARY_MAX_CHARS = 3500

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class TelegramConfig:
    """Plain, already-validated Telegram settings.

    Frozen so a caller cannot mutate what the next ``load()`` will return.
    Interpreted nowhere in here: quiet-hours windows and event routing are the
    monitor's job, this only reports what the user chose.
    """

    enabled: bool = False
    chat_id: str = ""
    events: frozenset[str] = field(default_factory=lambda: frozenset(EVENTS))
    quiet_enabled: bool = False
    quiet_start: str = _DEFAULT_QUIET_START
    quiet_end: str = _DEFAULT_QUIET_END
    pair_expiry: str = _DEFAULT_PAIR_EXPIRY
    pair_reusable: bool = False
    # True only when the user turned on "Allow prompts from Telegram". Kept
    # separate from ``enabled``: that flag means "report runs", this one means
    # "may start a run", and they carry very different risk.
    inbound_enabled: bool = False
    # True when the final answer rides along with the "finished" message. On
    # by default, because a phone that only says "Finished in 2m" is a pager.
    # Off is a real choice: the answer can contain file paths and code.
    summary_enabled: bool = True
    summary_max_chars: int = SUMMARY_DEFAULT_CHARS

    def wants(self, event: str) -> bool:
        """True when this event should be sent at all (ignores quiet hours)."""
        return self.enabled and event in self.events

    @property
    def pair_ttl_s(self) -> Optional[float]:
        """Seconds a pairing code stays valid, or None when it never expires.

        An unknown key cannot reach here, ``_normalize_expiry`` already mapped
        it, but the fallback keeps this total: a config built by hand in a test
        must not raise.
        """
        if self.pair_expiry in PAIR_EXPIRY_SECONDS:
            return PAIR_EXPIRY_SECONDS[self.pair_expiry]
        return PAIR_EXPIRY_SECONDS[_DEFAULT_PAIR_EXPIRY]


def _normalize_expiry(value: object) -> str:
    """Return a key from ``PAIR_EXPIRY_OPTIONS``, or the default.

    Same rule as the clock times: a hand-edited settings.json must not raise on
    a GUI thread, and a typo must not silently become "unlimited".
    """
    if isinstance(value, str):
        key = value.strip().lower()
        if key in PAIR_EXPIRY_SECONDS:
            return key
    if value not in (None, ""):
        log.warning(
            "[Telegram] Ignoring invalid pairing expiry %r, using %s",
            value,
            _DEFAULT_PAIR_EXPIRY,
        )
    return _DEFAULT_PAIR_EXPIRY


def _normalize_max_chars(value: object) -> int:
    """Return a summary length inside the safe band, or the default.

    Clamped rather than trusted: a hand-edited settings.json must not be able to
    ask for a 40 000 character edit, which Telegram would refuse outright, or
    for a five character summary nobody can read. ``bool`` is rejected first
    because ``int(True)`` is 1 and would silently become the minimum.
    """
    if value in (None, "") or isinstance(value, bool):
        return SUMMARY_DEFAULT_CHARS
    try:
        number = int(value)
    except (TypeError, ValueError):
        log.warning("[Telegram] Ignoring invalid summary length %r", value)
        return SUMMARY_DEFAULT_CHARS
    if number < SUMMARY_MIN_CHARS:
        return SUMMARY_MIN_CHARS
    return min(number, SUMMARY_MAX_CHARS)


def _normalize_time(value: object, fallback: str) -> str:
    """Return a "HH:MM" string, or ``fallback`` when the value is not a clock time.

    A hand-edited settings.json must not be able to raise inside the GUI
    thread, so bad input degrades to the default and logs once.
    """
    if isinstance(value, str) and _TIME_RE.match(value.strip()):
        return value.strip()
    if value not in (None, ""):
        log.warning("[Telegram] Ignoring invalid time %r, using %s", value, fallback)
    return fallback


def _read_events(raw: object) -> frozenset[str]:
    """Turn the stored event dict into a set of enabled event names.

    Only a *missing* or malformed section falls back to "all on". An explicit
    dict of four ``False`` values means the user turned everything off, and
    re-enabling it here would silently overrule them.
    """
    if not isinstance(raw, dict):
        return frozenset(EVENTS)
    return frozenset(name for name in EVENTS if raw.get(name) is True)


def load() -> TelegramConfig:
    """Read Telegram settings from ``Settings``, validating as it goes."""
    settings = get_settings()
    # Shared state v1: the CLI may have changed a field while this process is
    # running. Overlay it in memory; settings.json is written on the next save.
    try:
        from src.core import shared_state
        shared_state.pull_remote_into_settings(settings)
    except Exception as e:
        log.debug("[Telegram] shared-state read skipped: %s", e)
    return TelegramConfig(
        enabled=settings.get("telegram", "enabled", default=False) is True,
        chat_id=str(settings.get("telegram", "chat_id", default="") or "").strip(),
        events=_read_events(settings.get("telegram", "events", default=None)),
        quiet_enabled=settings.get("telegram", "quiet_hours", "enabled", default=False) is True,
        quiet_start=_normalize_time(
            settings.get("telegram", "quiet_hours", "start", default=None),
            _DEFAULT_QUIET_START,
        ),
        quiet_end=_normalize_time(
            settings.get("telegram", "quiet_hours", "end", default=None),
            _DEFAULT_QUIET_END,
        ),
        pair_expiry=_normalize_expiry(
            settings.get("telegram", "pairing", "expiry", default=None)
        ),
        pair_reusable=(
            settings.get("telegram", "pairing", "reusable", default=False) is True
        ),
        inbound_enabled=(
            settings.get("telegram", "inbound", "enabled", default=False) is True
        ),
        summary_enabled=(
            settings.get("telegram", "summary", "enabled", default=True) is True
        ),
        summary_max_chars=_normalize_max_chars(
            settings.get("telegram", "summary", "max_chars", default=None)
        ),
    )


def get_token() -> Optional[str]:
    """Return the stored bot token, or None when Telegram has not been set up.

    KeyManager is the primary copy. The shared 0600 file is the fallback, so a
    token saved by Cortex CLI is usable here without re-pasting it.
    """
    token = None
    try:
        token = get_key_manager().get_key(TOKEN_PROVIDER)
    except Exception as e:
        log.error("[Telegram] Could not read token: %s", e)
    if token:
        return token
    try:
        from src.core import shared_state
        return shared_state.read_secret("telegram", "botToken")
    except Exception as e:
        log.debug("[Telegram] shared token read skipped: %s", e)
        return None


def has_token() -> bool:
    return bool(get_token())


def set_token(raw: str) -> bool:
    """Validate and store a bot token. Returns False when the shape is wrong."""
    token = (raw or "").strip().strip("'\"")
    if not _TOKEN_RE.match(token):
        log.warning("[Telegram] Rejected token: not a BotFather token shape")
        return False
    ok = get_key_manager().store_key(TOKEN_PROVIDER, token)
    if not ok:
        log.error("[Telegram] KeyManager refused to store the token")
    if ok:
        try:
            from src.core import shared_state
            shared_state.write_secret("telegram", "botToken", token)
        except Exception as e:
            log.warning("[Telegram] shared token mirror failed: %s", e)
    return ok


def clear_token() -> bool:
    """Forget the token. The chat_id is left alone so re-adding the same bot
    does not force a second pairing."""
    try:
        ok = get_key_manager().delete_key(TOKEN_PROVIDER)
    except Exception as e:
        log.error("[Telegram] Could not delete token: %s", e)
        ok = False
    try:
        from src.core import shared_state
        shared_state.clear_secret("telegram", "botToken")
    except Exception as e:
        log.debug("[Telegram] shared token clear skipped: %s", e)
    return ok


def set_enabled(value: bool) -> None:
    get_settings().set("telegram", "enabled", bool(value))


def set_chat_id(value: str) -> None:
    get_settings().set("telegram", "chat_id", str(value or "").strip())


def set_events(events: Iterable[str]) -> None:
    """Persist the event selection. Every known event is written, off ones
    included, so "all four False" stays distinguishable from "absent"."""
    settings = get_settings()
    chosen = {name for name in events if name in EVENTS}
    for name in EVENTS:
        settings.set("telegram", "events", name, name in chosen)


def set_quiet_hours(enabled: bool, start: str, end: str) -> None:
    settings = get_settings()
    settings.set("telegram", "quiet_hours", "enabled", bool(enabled))
    settings.set(
        "telegram", "quiet_hours", "start",
        _normalize_time(start, _DEFAULT_QUIET_START),
    )
    settings.set(
        "telegram", "quiet_hours", "end",
        _normalize_time(end, _DEFAULT_QUIET_END),
    )


def set_summary(enabled: bool, max_chars: Optional[int] = None) -> None:
    """Persist whether the answer rides along with the finished message.

    The length is left alone unless the caller supplies one, so the switch in
    the UI can be flipped without it having to know the current cap.
    """
    settings = get_settings()
    settings.set("telegram", "summary", "enabled", bool(enabled))
    if max_chars is not None:
        settings.set(
            "telegram", "summary", "max_chars", _normalize_max_chars(max_chars)
        )


def set_pairing(expiry: str, reusable: bool) -> None:
    """Persist the pairing policy. Both values are validated before writing."""
    settings = get_settings()
    settings.set("telegram", "pairing", "expiry", _normalize_expiry(expiry))
    settings.set("telegram", "pairing", "reusable", bool(reusable))


def set_inbound(enabled: bool) -> None:
    """Allow (or stop) prompts arriving from the paired chat.

    Deliberately its own writer: the Settings page saves the notification flags
    on every change, and a shared payload would let an unticked box switch this
    off, or an old page switch it on, without the user asking.
    """
    get_settings().set("telegram", "inbound", "enabled", bool(enabled))

