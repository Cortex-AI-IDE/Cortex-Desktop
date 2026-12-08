"""MCP env and header secrets kept in Windows Credential Manager.

The config file holds ``${keystore:<name>}`` in place of a secret; the value
lives under ``cortex_<name>_api_key``. Cortex CLI uses the same format and
names (src/mcp/secret-refs.ts), so a value secured by either app resolves in
both. win_cred is used directly: KeyManager.store_key strips spaces, which
would break a "Bearer <token>" header.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Dict, Optional

log = logging.getLogger("secret_refs")

_KEYSTORE_REF = re.compile(r"^\$\{keystore:([A-Za-z0-9_.@-]+)\}$")
_SECRET_FIELD = re.compile(r"(api[_-]?key|_key$|^key$|token|secret|password|passwd|auth|credential|cookie)", re.I)
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")


def store_available() -> bool:
    return sys.platform == "win32" and os.environ.get("CORTEX_DISABLE_KEYRING", "") != "1"


def _target(name: str) -> str:
    return f"cortex_{name}_api_key"


def secret_name(server: str, field: str) -> str:
    return f"mcp_{_UNSAFE.sub('_', server)}_{_UNSAFE.sub('_', field)}"


def _read(name: str) -> Optional[str]:
    from src.core import win_cred

    try:
        value = win_cred.decode_blob(win_cred.cred_read(_target(name)))
    except OSError as exc:
        log.debug("[MCP] keystore read failed for %s: %s", name, exc)
        return None
    return value or None


def _store_verified(name: str, value: str) -> bool:
    from src.core import win_cred

    try:
        if _read(name) != value:
            win_cred.cred_write(_target(name), value, comment=f"Cortex MCP secret {name}")
        return _read(name) == value
    except OSError as exc:
        log.warning("[MCP] could not store %s in Credential Manager: %s", name, exc)
        return False


def _movable(field: str, value: object) -> bool:
    return (isinstance(value, str) and value.strip() != "" and "${" not in value
            and bool(_SECRET_FIELD.search(field)))


def secure_values(server: str, values: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """Secret-looking values replaced by references; the input when unchanged.
    A value is replaced only after it reads back from the store."""
    if not values or not store_available():
        return values
    out = None
    for field, value in values.items():
        if not _movable(str(field), value):
            continue
        name = secret_name(server, str(field))
        if not _store_verified(name, value.strip()):
            continue
        out = out if out is not None else dict(values)
        out[field] = "${keystore:" + name + "}"
    return out if out is not None else values


def resolve_values(values: Optional[Dict[str, str]]) -> Dict[str, str]:
    """References filled in for a launch; a missing entry stays visible to the server."""
    out = dict(values or {})
    if not store_available():
        return out
    for field, value in out.items():
        match = _KEYSTORE_REF.match(value) if isinstance(value, str) else None
        if match:
            secret = _read(match.group(1))
            if secret is not None:
                out[field] = secret
    return out


def secure_mcp_file(path: Path) -> bool:
    """Move env/header secrets in an mcp.json into the store. True if rewritten."""
    if not store_available() or not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return False
    changed = False
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            continue
        for key in ("env", "headers"):
            current = entry.get(key)
            if isinstance(current, dict):
                secured = secure_values(str(name), current)
                if secured is not current:
                    entry[key] = secured
                    changed = True
    if not changed:
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    log.info("[MCP] moved secrets in %s into Credential Manager", path.name)
    return True
