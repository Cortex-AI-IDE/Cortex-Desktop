"""Shared state between Cortex Desktop and Cortex CLI (v1).

The contract lives in SHARED_STATE.md at the workspace root. Desktop already
owned `settings.json`; this module adds the cross-client files:

  ~/.cortex/remote.json          Telegram/Slack settings, pairing, recipients
  ~/.cortex/secrets.json         remote-channel tokens, mode 0600
  ~/.cortex/locks/<channel>.lock which process runs the bridge

Tokens stay in KeyManager as the primary copy and are mirrored to the 0600
file so a CLI without keyring access can read them.

Nothing here touches the GUI and nothing raises into callers: a damaged shared
file must never stop Desktop from starting.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("shared_state")

SCHEMA_VERSION = 1
LOCK_STALE_S = 12 * 60 * 60

# Shared field name -> settings.json field name.
_SHARED_TO_SETTINGS = {"primaryChatId": "chat_id"}
_SETTINGS_TO_SHARED = {v: k for k, v in _SHARED_TO_SETTINGS.items()}

_SECRET_PROVIDER = {
    ("telegram", "botToken"): "telegram",
    ("slack", "botToken"): "slack_bot",
    ("slack", "appToken"): "slack_app",
}


def cortex_home() -> Path:
    override = os.environ.get("CORTEX_HOME", "").strip()
    return Path(override) if override else Path.home() / ".cortex"


def _paths() -> dict[str, Path]:
    home = cortex_home()
    return {
        "home": home,
        "remote": home / "remote.json",
        "secrets": home / "secrets.json",
        "preferences": home / "preferences.json",
        "locks": home / "locks",
    }


def _read_json(path: Path, fallback: Any) -> Any:
    try:
        if not path.exists():
            return fallback
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, (dict, list)) else fallback
    except Exception:
        return fallback


def _write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{int(time.time() * 1000)}.tmp")
    payload = json.dumps(value, indent=2) + "\n"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _backup(path: Path) -> Optional[Path]:
    if not path.exists():
        return None
    stamp = time.strftime("%Y-%m-%dT%H-%M-%S", time.localtime())
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    try:
        backup.write_bytes(path.read_bytes())
        return backup
    except OSError:
        return None


# ---------------------------------------------------------------------------
# remote.json
# ---------------------------------------------------------------------------


def read_remote() -> dict:
    data = _read_json(_paths()["remote"], {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", SCHEMA_VERSION)
    for channel in ("telegram", "slack"):
        if not isinstance(data.get(channel), dict):
            data[channel] = {}
    return data


def update_remote(channel: str, patch: dict) -> dict:
    """Merge one channel section; `None` removes a key (closing a code)."""
    data = read_remote()
    section = dict(data.get(channel) or {})
    for key, value in patch.items():
        if value is None:
            section.pop(key, None)
        else:
            section[key] = value
    data[channel] = section
    _write_json_atomic(_paths()["remote"], data)
    return data


def _shared_section(section: dict) -> dict:
    """settings.json channel section -> remote.json channel section."""
    out = {}
    for key, value in section.items():
        if key in ("botToken", "appToken"):
            continue
        out[_SETTINGS_TO_SHARED.get(key, key)] = value
    return out


def push_remote_from_settings(data: dict) -> None:
    """Called after settings.json is saved: mirror the channel sections."""
    for channel in ("telegram", "slack"):
        section = data.get(channel)
        if not isinstance(section, dict) or not section:
            continue
        update_remote(channel, _shared_section(section))


def pull_remote_into_settings(settings) -> None:
    """Overlay the shared channel sections onto a Settings instance.

    `settings` is duck-typed: Desktop's Settings has `apply_shared(updates)`.
    Called at startup and before each channel read, so an edit made in the CLI
    is visible without restarting Desktop.
    """
    remote = read_remote()
    for channel in ("telegram", "slack"):
        shared = remote.get(channel)
        if not isinstance(shared, dict) or not shared:
            continue
        updates = {_SHARED_TO_SETTINGS.get(k, k): v for k, v in shared.items()}
        # Do not overwrite Desktop-only keys that the CLI does not know.
        apply = getattr(settings, "apply_shared", None)
        if callable(apply):
            apply({channel: updates})


def migrate_from_settings(data: dict) -> None:
    """First v1 run: seed remote.json from settings.json if it is absent."""
    if _paths()["remote"].exists():
        return
    for channel in ("telegram", "slack"):
        section = data.get(channel)
        if isinstance(section, dict) and section:
            update_remote(channel, _shared_section(section))
    log.info("[SharedState] seeded remote.json from settings.json")


# ---------------------------------------------------------------------------
# preferences.json (provider and default model)
# ---------------------------------------------------------------------------


_pref_mtime: Optional[float] = None


def read_preferences() -> dict:
    value = _read_json(_paths()["preferences"], {})
    if not isinstance(value, dict):
        value = {}
    value.setdefault("version", SCHEMA_VERSION)
    return value


def update_preferences(patch: dict) -> dict:
    current = read_preferences()
    current.update(patch)
    current["version"] = SCHEMA_VERSION
    _write_json_atomic(_paths()["preferences"], current)
    return current


def push_preferences_from_settings(data: dict) -> None:
    """Mirror the Desktop model choice into preferences.json."""
    ai = data.get("ai")
    if not isinstance(ai, dict):
        return
    patch = {}
    provider = ai.get("provider")
    model = ai.get("model") or ai.get("model_id")
    if isinstance(provider, str) and provider.strip():
        patch["provider"] = provider.strip()
    if isinstance(model, str) and model.strip():
        patch["model"] = model.strip()
    if patch:
        update_preferences(patch)


def pull_preferences_into_settings(settings, force: bool = False) -> None:
    """Overlay the shared provider/model. Cached on the file mtime."""
    global _pref_mtime
    path = _paths()["preferences"]
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return
    if not force and mtime == _pref_mtime:
        return
    _pref_mtime = mtime
    prefs = read_preferences()
    updates = {}
    if isinstance(prefs.get("provider"), str) and prefs["provider"].strip():
        updates["provider"] = prefs["provider"].strip()
    if isinstance(prefs.get("model"), str) and prefs["model"].strip():
        updates["model"] = prefs["model"].strip()
        updates["model_id"] = prefs["model"].strip()
    if updates:
        apply = getattr(settings, "apply_shared", None)
        if callable(apply):
            apply({"ai": updates})


# ---------------------------------------------------------------------------
# secrets.json and KeyManager
# ---------------------------------------------------------------------------


def _key_manager():
    from src.core.key_manager import get_key_manager

    return get_key_manager()


def _provider(channel: str, kind: str) -> Optional[str]:
    return _SECRET_PROVIDER.get((channel, kind))


def _keyring_enabled() -> bool:
    return os.environ.get("CORTEX_DISABLE_KEYRING", "") != "1"


def read_secret(channel: str, kind: str) -> Optional[str]:
    """KeyManager first, then the 0600 shared file (CLI may have written it)."""
    provider = _provider(channel, kind)
    if provider and _keyring_enabled():
        try:
            value = _key_manager().get_key(provider)
            if value:
                return value.strip()
        except Exception as exc:
            log.debug("[SharedState] keyring read failed: %s", exc)
    file = _read_json(_paths()["secrets"], {})
    section = (file or {}).get(channel) or {}
    value = section.get(kind)
    return value.strip() if isinstance(value, str) and value.strip() else None


def write_secret(channel: str, kind: str, value: str) -> None:
    clean = (value or "").strip()
    if not clean:
        return
    file = _read_json(_paths()["secrets"], {})
    if not isinstance(file, dict):
        file = {}
    section = dict(file.get(channel) or {})
    section[kind] = clean
    file[channel] = section
    file["version"] = SCHEMA_VERSION
    _write_json_atomic(_paths()["secrets"], file)
    provider = _provider(channel, kind)
    if provider and _keyring_enabled():
        try:
            _key_manager().store_key(provider, clean)
        except Exception as exc:
            log.warning("[SharedState] keyring write failed for %s: %s", provider, exc)


def clear_secret(channel: str, kind: str) -> None:
    file = _read_json(_paths()["secrets"], {})
    if isinstance(file, dict):
        section = dict(file.get(channel) or {})
        section.pop(kind, None)
        file[channel] = section
        _write_json_atomic(_paths()["secrets"], file)
    provider = _provider(channel, kind)
    if provider and _keyring_enabled():
        try:
            _key_manager().delete_key(provider)
        except Exception as exc:
            log.debug("[SharedState] keyring delete failed: %s", exc)


def migrate_secrets() -> None:
    """First v1 run: copy KeyManager tokens into secrets.json."""
    if _paths()["secrets"].exists():
        return
    if not _keyring_enabled():
        return
    for (channel, kind), provider in _SECRET_PROVIDER.items():
        try:
            value = _key_manager().get_key(provider)
        except Exception:
            value = None
        if value:
            write_secret(channel, kind, value)
    log.info("[SharedState] migrated remote tokens to secrets.json")


# ---------------------------------------------------------------------------
# provider API keys (BYOK)
# ---------------------------------------------------------------------------

# Desktop provider names that are model vendors. Internal keys (telegram,
# slack_*, serpapi, brave, master_secret) are never mirrored.
PROVIDER_KEY_NAMES = frozenset({
    "mimo", "deepseek", "openai", "openrouter",
    "alibaba", "siliconflow", "google", "anthropic",
})

_PROVIDER_ALIASES = {"qwen": "alibaba"}


def _canonical_provider(provider: str) -> str:
    return _PROVIDER_ALIASES.get(provider, provider)


def _provider_secrets() -> dict:
    file = _read_json(_paths()["secrets"], {})
    value = (file or {}).get("providers") if isinstance(file, dict) else None
    return dict(value) if isinstance(value, dict) else {}


def read_provider_key_file(provider: str) -> Optional[str]:
    """The 0600-file copy of a model-provider key (CLI may have written it)."""
    name = _canonical_provider(provider)
    if name not in PROVIDER_KEY_NAMES:
        return None
    value = _provider_secrets().get(name)
    return value.strip() if isinstance(value, str) and value.strip() else None


MIN_PROVIDER_KEY_LENGTH = 8


def write_provider_key_file(provider: str, api_key: str) -> None:
    """Mirror a provider key into secrets.json for a keyring-less CLI."""
    name = _canonical_provider(provider)
    clean = (api_key or "").strip()
    if name not in PROVIDER_KEY_NAMES or len(clean) < MIN_PROVIDER_KEY_LENGTH:
        return
    file = _read_json(_paths()["secrets"], {})
    if not isinstance(file, dict):
        file = {}
    providers = dict(file.get("providers") or {})
    providers[name] = clean
    file["providers"] = providers
    file["version"] = SCHEMA_VERSION
    _write_json_atomic(_paths()["secrets"], file)


def clear_provider_key_file(provider: str) -> None:
    name = _canonical_provider(provider)
    file = _read_json(_paths()["secrets"], {})
    if not isinstance(file, dict):
        return
    providers = dict(file.get("providers") or {})
    providers.pop(name, None)
    file["providers"] = providers
    _write_json_atomic(_paths()["secrets"], file)


def migrate_provider_keys() -> None:
    """Copy existing KeyManager provider keys into secrets.json once per run.

    The CLI has no OS keyring helper on every platform (this machine has no
    `secret-tool`), so the 0600 file is its only view. Keys saved before 3.0.86
    were never mirrored; this fills that gap without asking the user to re-enter
    them.
    """
    if not _keyring_enabled():
        return
    km = _key_manager()
    for name in sorted(PROVIDER_KEY_NAMES):
        try:
            value = km.get_key(name)
        except Exception as exc:
            log.debug("[SharedState] provider-key migration skipped for %s: %s", name, exc)
            continue
        if value:
            write_provider_key_file(name, value)


# ---------------------------------------------------------------------------
# Ownership lock
# ---------------------------------------------------------------------------


def _boot_id() -> str:
    try:
        if os.name != "nt":
            return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return "unknown"


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def read_remote_lock(channel: str) -> Optional[dict]:
    value = _read_json(_paths()["locks"] / f"{channel}.lock", None)
    return value if isinstance(value, dict) else None


def _lock_live(lock: dict, now: float) -> bool:
    if lock.get("host") != socket.gethostname():
        try:
            acquired = float(lock.get("acquired_ts") or 0)
        except (TypeError, ValueError):
            return False
        return now - acquired < LOCK_STALE_S
    if lock.get("boot") not in (None, "", "unknown") and lock.get("boot") != _boot_id():
        return False
    return _pid_alive(int(lock.get("pid") or 0))


def acquire_remote_lock(channel: str, app: str = "desktop", force: bool = False) -> dict:
    """Return {'ok': True, 'lock': ...} or {'ok': False, 'holder': ...}."""
    now = time.time()
    existing = read_remote_lock(channel)
    ours = bool(
        existing
        and existing.get("channel") == channel
        and existing.get("app") == app
        and existing.get("host") == socket.gethostname()
        and existing.get("pid") == os.getpid()
    )
    if existing and ours:
        # Re-entrant: this process restarted its bridge; refresh and keep it.
        existing["acquired_ts"] = now
        existing["acquired_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        _write_json_atomic(_paths()["locks"] / f"{channel}.lock", existing)
        return {"ok": True, "lock": existing}
    if existing and not force and _lock_live(existing, now):
        return {"ok": False, "holder": existing}

    lock = {
        "version": SCHEMA_VERSION,
        "channel": channel,
        "app": app,
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "boot": _boot_id(),
        "acquired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "acquired_ts": now,
    }
    _write_json_atomic(_paths()["locks"] / f"{channel}.lock", lock)
    return {"ok": True, "lock": lock}


def release_remote_lock(channel: str, app: str = "desktop") -> None:
    existing = read_remote_lock(channel)
    if not existing:
        return
    if (
        existing.get("pid") != os.getpid()
        or existing.get("host") != socket.gethostname()
        or existing.get("app") != app
    ):
        return
    try:
        (_paths()["locks"] / f"{channel}.lock").unlink()
    except OSError:
        pass


def owns_remote_lock(channel: str, app: str = "desktop") -> bool:
    existing = read_remote_lock(channel)
    return bool(
        existing
        and existing.get("channel") == channel
        and existing.get("app") == app
        and existing.get("host") == socket.gethostname()
        and existing.get("pid") == os.getpid()
    )


def describe_lock(channel: str) -> str:
    lock = read_remote_lock(channel)
    if not lock:
        return ""
    app = "Cortex Desktop" if lock.get("app") == "desktop" else "Cortex CLI"
    host = lock.get("host") or "another machine"
    return f"{app} on {host} (pid {lock.get('pid')})"
