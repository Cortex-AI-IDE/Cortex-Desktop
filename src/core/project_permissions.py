""""Allow always", remembered per project and per tool class.

Grants used to last until restart, so every start re-asked (95 project-access
answers in the 2026-10-14..20 logs). The list lives in
~/.cortex/always_allow.json, never inside the project, so a repository cannot
grant itself access. It names exact folders, and a grant is not applied while
the folder runs in Restricted Mode (workspace_trust.py).

A grant is per class: "write" stops the file-edit cards, "execute" stops the
dangerous-command card. One click used to silence both, so a user who trusted
edits had no way to keep being asked before a command ran.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import List, Optional

from src.utils.logger import get_logger

log = get_logger("project_permissions")

STORE_FILE_NAME = "always_allow.json"
CLASSES = ("write", "execute")
_VERSION = 2

_lock = threading.Lock()
_data: Optional[dict] = None


def _store_path() -> Path:
    return Path.home() / ".cortex" / STORE_FILE_NAME


def _key(path: str) -> str:
    try:
        p = str(Path(path).expanduser().resolve())
    except Exception:
        p = os.path.abspath(path)
    return os.path.normcase(p)


def _entry(raw: object) -> Optional[dict]:
    """One project entry as {"path": key, "classes": [...]}.

    Version 1 stored bare path strings and meant "everything". Those stay
    valid and keep silencing both classes, so upgrading never re-asks.
    """
    if isinstance(raw, str):
        return {"path": raw, "classes": list(CLASSES)}
    if isinstance(raw, dict) and isinstance(raw.get("path"), str):
        classes = raw.get("classes")
        if not isinstance(classes, list):
            classes = list(CLASSES)
        return {"path": raw["path"],
                "classes": [c for c in classes if c in CLASSES]}
    return None


def _load() -> dict:
    global _data
    if _data is None:
        try:
            loaded = json.loads(_store_path().read_text(encoding="utf-8"))
            if not isinstance(loaded, dict) or not isinstance(loaded.get("projects", []), list):
                raise ValueError("not an always-allow list")
            _data = loaded
        except FileNotFoundError:
            _data = {}
        except Exception as e:
            # A damaged file grants nothing: every project asks again.
            log.warning(f"[AlwaysAllow] {STORE_FILE_NAME} unreadable ({e}), starting empty")
            _data = {}
        _data.setdefault("version", _VERSION)
        _data.setdefault("projects", [])
    return _data


def _entries() -> List[dict]:
    out: List[dict] = []
    for raw in _load()["projects"]:
        entry = _entry(raw)
        if entry is not None:
            out.append(entry)
    return out


def _find(entries: List[dict], key: str) -> Optional[dict]:
    for entry in entries:
        if entry["path"] == key:
            return entry
    return None


def _save() -> None:
    path = _store_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(_data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as e:
        log.warning(f"[AlwaysAllow] could not save {path}: {e}")


def classes(project: Optional[str]) -> List[str]:
    """Classes granted "Allow always" in `project`, empty when none."""
    if not project:
        return []
    key = _key(project)
    with _lock:
        entry = _find(_entries(), key)
        return list(entry["classes"]) if entry else []


def is_always(project: Optional[str], tool_class: Optional[str] = None) -> bool:
    """True when the user chose "Allow always" in `project`.

    With `tool_class` set only that class counts; without it any class does,
    which is what "has this project been trusted at all" asks.
    """
    granted = classes(project)
    if tool_class is None:
        return bool(granted)
    return tool_class in granted


def remember(project: Optional[str], tool_class: Optional[str] = None) -> bool:
    """Record "Allow always" for `project`, one class or both. False with no project."""
    if not project:
        return False
    key = _key(project)
    wanted = list(CLASSES) if tool_class is None else [tool_class]
    with _lock:
        d = _load()
        entries = _entries()
        entry = _find(entries, key)
        if entry is None:
            entry = {"path": key, "classes": []}
            entries.append(entry)
        for name in wanted:
            if name in CLASSES and name not in entry["classes"]:
                entry["classes"].append(name)
        d["version"] = _VERSION
        d["projects"] = entries
        _save()
    log.info(f"[AlwaysAllow] remembered for {key}: {', '.join(entry['classes'])}")
    return True


def forget(project: Optional[str], tool_class: Optional[str] = None) -> None:
    """Turn "Allow always" off for `project`: it asks again from now on.

    With `tool_class` only that class is dropped; the rest stay granted.
    """
    if not project:
        return
    key = _key(project)
    with _lock:
        d = _load()
        entries = _entries()
        entry = _find(entries, key)
        if entry is None:
            return
        if tool_class is None:
            entries = [e for e in entries if e["path"] != key]
        else:
            entry["classes"] = [c for c in entry["classes"] if c != tool_class]
            if not entry["classes"]:
                entries = [e for e in entries if e["path"] != key]
        d["version"] = _VERSION
        d["projects"] = entries
        _save()
    log.info(f"[AlwaysAllow] turned off for {key}: {tool_class or 'everything'}")


def projects() -> List[str]:
    with _lock:
        return [entry["path"] for entry in _entries()]
