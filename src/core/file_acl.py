"""Owner-only ACLs for the files in ~/.cortex that still hold secrets.

chmod 0600 does nothing on Windows: these files inherited the profile
folder's ACL, which can include leftover accounts, share groups and sandbox
users. Cortex CLI applies the same rule (src/utils/file-acl.ts).
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

log = logging.getLogger("file_acl")

SECRET_FILES = ("auth.json", "keys.enc", "keys.hmac", "keys.salt", "instance.key", "secrets.json")
_SYSTEM_SID = "*S-1-5-18"
_user_sid: Optional[str] = None


def _system32(exe: str) -> str:
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", exe)


def _run(args: list) -> Optional[str]:
    args = [_system32(args[0] + ".exe"), *args[1:]]
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=15,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _current_user_sid() -> Optional[str]:
    global _user_sid
    if _user_sid is None:
        out = _run(["whoami", "/user", "/fo", "csv", "/nh"]) or ""
        match = re.search(r'"(S-1-[\d-]+)"', out)
        _user_sid = match.group(1) if match else ""
    return _user_sid or None


def restrict_to_owner(path: Path) -> bool:
    """True when `path` ends up accessible to the user and SYSTEM only."""
    if sys.platform != "win32" or not path.exists():
        return False
    current = _run(["icacls", str(path)])
    if current is not None and "(I)" not in current:
        return True
    sid = _current_user_sid()
    if not sid:
        return False
    # Grant first: dropping inheritance before the grant lands would lock the user out.
    if _run(["icacls", str(path), "/grant:r", f"*{sid}:F", f"{_SYSTEM_SID}:F"]) is None:
        return False
    return _run(["icacls", str(path), "/inheritance:r"]) is not None


def restrict_secret_files(home: Optional[Path] = None) -> None:
    base = home or Path(os.environ.get("CORTEX_HOME") or Path.home() / ".cortex")
    for name in SECRET_FILES:
        try:
            if restrict_to_owner(base / name):
                log.debug("[ACL] %s is owner-only", name)
        except Exception as exc:
            log.debug("[ACL] could not restrict %s: %s", name, exc)


def restrict_in_background(path: Optional[Path] = None) -> None:
    """Never blocks startup or a sign-in; icacls takes tens of milliseconds."""
    if sys.platform != "win32":
        return
    target = (lambda: restrict_to_owner(path)) if path else restrict_secret_files
    threading.Thread(target=target, name="cortex-acl", daemon=True).start()
