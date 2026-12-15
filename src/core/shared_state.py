"""Shared state between Cortex Desktop and Cortex CLI (v1).

The contract lives in SHARED_STATE.md at the workspace root. Desktop already
owned `settings.json`; this module adds the cross-client files:

  ~/.cortex/remote.json          Telegram/Slack settings, pairing, recipients
  ~/.cortex/locks/<channel>.lock which process runs the bridge

Tokens and provider keys live only in the OS credential store (KeyManager);
the CLI reads the same Windows Credential Manager entries. A secrets.json left
by an older build is moved there and deleted on start.

Nothing here touches the GUI and nothing raises into callers: a damaged shared
file must never stop Desktop from starting.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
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
# secrets: OS credential store via KeyManager
# ---------------------------------------------------------------------------


def _key_manager():
    from src.core.key_manager import get_key_manager

    return get_key_manager()


def _provider(channel: str, kind: str) -> Optional[str]:
    return _SECRET_PROVIDER.get((channel, kind))


def _keyring_enabled() -> bool:
    return os.environ.get("CORTEX_DISABLE_KEYRING", "") != "1"


def _file_section(channel: str) -> dict:
    file = _read_json(_paths()["secrets"], {})
    section = (file or {}).get(channel) if isinstance(file, dict) else None
    return dict(section) if isinstance(section, dict) else {}


def read_secret(channel: str, kind: str) -> Optional[str]:
    """Read from the credential store, bypassing KeyManager's cache: the CLI
    writes the same entries. CORTEX_DISABLE_KEYRING=1 (tests) keeps the file."""
    if not _keyring_enabled():
        value = _file_section(channel).get(kind)
        return value.strip() if isinstance(value, str) and value.strip() else None
    provider = _provider(channel, kind)
    if not provider:
        return None
    try:
        value = _key_manager().get_key(provider, force_refresh=True)
    except Exception as exc:
        log.debug("[SharedState] keyring read failed: %s", exc)
        return None
    return value.strip() if value else None


def write_secret(channel: str, kind: str, value: str) -> None:
    clean = (value or "").strip()
    if not clean:
        return
    if not _keyring_enabled():
        file = _read_json(_paths()["secrets"], {})
        file = file if isinstance(file, dict) else {}
        file[channel] = {**_file_section(channel), kind: clean}
        file["version"] = SCHEMA_VERSION
        _write_json_atomic(_paths()["secrets"], file)
        return
    provider = _provider(channel, kind)
    if provider:
        try:
            _key_manager().store_key(provider, clean)
        except Exception as exc:
            log.warning("[SharedState] keyring write failed for %s: %s", provider, exc)


def clear_secret(channel: str, kind: str) -> None:
    file = _read_json(_paths()["secrets"], {})
    if isinstance(file, dict) and kind in _file_section(channel):
        section = _file_section(channel)
        section.pop(kind, None)
        file[channel] = section
        _write_or_remove_secrets(file)
    provider = _provider(channel, kind)
    if provider and _keyring_enabled():
        try:
            _key_manager().delete_key(provider)
        except Exception as exc:
            log.debug("[SharedState] keyring delete failed: %s", exc)


# Model-vendor provider names. secrets.json may hold these from the CLI.
PROVIDER_KEY_NAMES = frozenset({
    "mimo", "deepseek", "openai", "openrouter",
    "alibaba", "siliconflow", "google", "anthropic",
})

_PROVIDER_ALIASES = {"qwen": "alibaba"}


def _canonical_provider(provider: str) -> str:
    return _PROVIDER_ALIASES.get(provider, provider)


def _write_or_remove_secrets(file: dict) -> None:
    """Rewrite secrets.json, or delete it once nothing secret is left."""
    left = {k: v for k, v in file.items() if k != "version" and v not in (None, "", {}, [])}
    path = _paths()["secrets"]
    if left:
        _write_json_atomic(path, {**file, "version": SCHEMA_VERSION})
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _move_to_store(km, name: str, value: Any) -> bool:
    """Store `value` and confirm it reads back from the OS store itself (the
    CLI cannot read the encrypted vault). True means the plain copy may go."""
    clean = value.strip() if isinstance(value, str) else ""
    if not clean:
        return True
    try:
        if km.get_os_store_key(name) != clean:
            km.store_key(name, clean)
        return km.get_os_store_key(name) == clean
    except Exception as exc:
        log.warning("[SharedState] could not move %s into the credential store: %s", name, exc)
        return False


_cli_store_access: Optional[bool] = None


def cli_reads_credential_store() -> bool:
    """Whether the CLI on this machine can read keys from the OS store.

    The CLI reaches the Secret Service through secret-tool or, without it,
    libsecret in the system Python. With neither, secrets.json is the only
    place it can find a key, so that copy must stay.
    """
    global _cli_store_access
    if _cli_store_access is not None:
        return _cli_store_access
    ok = True
    if sys.platform.startswith("linux"):
        ok = bool(shutil.which("secret-tool"))
        if not ok:
            python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else shutil.which("python3")
            if python:
                probe = "import gi; gi.require_version('Secret', '1'); from gi.repository import Secret"
                try:
                    ok = subprocess.run([python, "-I", "-c", probe], capture_output=True,
                                        timeout=5).returncode == 0
                except Exception:
                    ok = False
    _cli_store_access = ok
    return ok


def sync_provider_file_copy(provider: str, value: Optional[str]) -> None:
    """Keep a provider key already in secrets.json in step with Desktop.

    Called after Desktop stores or deletes a key. Only an existing entry is
    touched, so no new plain-text copy is ever created here.
    """
    name = _canonical_provider(provider)
    file = _read_json(_paths()["secrets"], None)
    if not isinstance(file, dict):
        return
    providers = file.get("providers")
    if not isinstance(providers, dict):
        return
    present = [k for k in providers if _canonical_provider(str(k)) == name]
    if not present:
        return
    clean = (value or "").strip()
    for key in present:
        if clean:
            providers[key] = clean
        else:
            providers.pop(key, None)
    file["providers"] = providers
    _write_or_remove_secrets(file)


def migrate_plaintext_secrets() -> None:
    """Move secrets.json into the OS credential store and delete it.

    Desktop mirrored the store into this file and older CLIs wrote pasted keys
    to it, so a value that differs from the store is the newer one. A value
    leaves the file only after it reads back from the store.
    """
    path = _paths()["secrets"]
    if not _keyring_enabled() or not path.exists():
        return
    file = _read_json(path, None)
    if not isinstance(file, dict):
        return
    km = _key_manager()
    if not cli_reads_credential_store():
        # Store the keys for Desktop, but keep the file: it is the CLI's only copy.
        for (channel, kind), provider in _SECRET_PROVIDER.items():
            section = file.get(channel)
            if isinstance(section, dict) and kind in section:
                _move_to_store(km, provider, section[kind])
        providers = file.get("providers")
        if isinstance(providers, dict):
            for name, value in providers.items():
                canon = _canonical_provider(str(name))
                if canon in PROVIDER_KEY_NAMES:
                    _move_to_store(km, canon, value)
        log.info("[SharedState] the CLI cannot read the credential store here, so secrets.json is kept")
        return
    remaining = dict(file)
    for (channel, kind), provider in _SECRET_PROVIDER.items():
        section = remaining.get(channel)
        if isinstance(section, dict) and kind in section and _move_to_store(km, provider, section[kind]):
            remaining[channel] = {k: v for k, v in section.items() if k != kind}
    providers = file.get("providers")
    if isinstance(providers, dict):
        left = {}
        for name, value in providers.items():
            canon = _canonical_provider(str(name))
            if canon not in PROVIDER_KEY_NAMES or not _move_to_store(km, canon, value):
                left[name] = value
        remaining["providers"] = left
    _write_or_remove_secrets(remaining)
    if path.exists():
        log.warning("[SharedState] secrets.json still holds values the credential store did not take")
    else:
        log.info("[SharedState] moved secrets.json into the credential store")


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
