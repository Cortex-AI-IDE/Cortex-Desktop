"""Which regional server an Alibaba or MiMo key belongs to.

A key works on exactly one server: the region and plan it was created for. On
any other it gets 401 "Invalid API key". The prefix tells the plan but not the
region, so the servers the prefix allows are tried once and the one that
accepts the key is remembered in ~/.cortex/endpoints.json, shared with the
CLI. The file holds a fingerprint of the key, never the key.

Servers, in preference order, from the providers' own documentation:
- Alibaba sk-sp- (Token Plan, then Coding Plan): Singapore, then Beijing.
- Alibaba sk- (pay-as-you-go): Singapore, Beijing, Virginia, Hong Kong.
- MiMo tp-/ttp- (Token Plan): Singapore, China, Europe. MiMo sk-: one server.
"""
from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional

from src.utils.logger import get_logger

log = get_logger("endpoints")

QWEN_PLAN = [
    "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
    "https://coding-intl.dashscope.aliyuncs.com/v1",
    "https://coding.dashscope.aliyuncs.com/v1",
]
QWEN_PAYG = [
    "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://dashscope-us.aliyuncs.com/compatible-mode/v1",
    "https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1",
]
MIMO_PLAN = [
    "https://token-plan-sgp.xiaomimimo.com/v1",
    "https://token-plan-cn.xiaomimimo.com/v1",
    "https://token-plan-ams.xiaomimimo.com/v1",
]
MIMO_PAYG = ["https://api.xiaomimimo.com/v1"]

PROBE_TIMEOUT_S = 8.0
RECHECK_REJECTED_S = 300.0

_lock = threading.Lock()
_remembered: Dict[str, str] = {}
_rejected: Dict[str, float] = {}
_inflight: Dict[str, threading.Event] = {}


def candidates(provider: str, api_key: str) -> List[str]:
    """Servers a key with this prefix can belong to, most likely first."""
    key = (api_key or "").strip()
    if provider == "alibaba":
        return QWEN_PLAN if key.startswith("sk-sp-") else QWEN_PAYG
    if provider == "mimo":
        return MIMO_PLAN if key.startswith(("tp-", "ttp-")) else MIMO_PAYG
    return []


def _entry(provider: str, api_key: str) -> str:
    digest = hashlib.sha256((api_key or "").strip().encode("utf-8")).hexdigest()[:16]
    return f"{provider}:{digest}"


def known(provider: str, api_key: str) -> Optional[str]:
    """The server this key was found to work on, here or in the CLI."""
    options = candidates(provider, api_key)
    if len(options) < 2:
        return None
    entry = _entry(provider, api_key)
    with _lock:
        if entry in _remembered:
            return _remembered[entry]
    try:
        from src.core import shared_state
        data = shared_state._read_json(shared_state.cortex_home() / "endpoints.json", {})
        url = ((data or {}).get("keys") or {}).get(entry, {}).get("baseUrl")
    except Exception:
        url = None
    if isinstance(url, str) and url in options:
        with _lock:
            _remembered[entry] = url
        return url
    return None


def likely(provider: str, api_key: str) -> Optional[str]:
    """The known server, else the most likely one for the prefix."""
    options = candidates(provider, api_key)
    return known(provider, api_key) or (options[0] if options else None)


def _accepts(url: str, api_key: str) -> bool:
    """A request with no messages is never run or billed; the server checks the
    key first: 401/403 for a key from elsewhere, 400/404 for its own."""
    import requests
    try:
        r = requests.post(
            f"{url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key.strip()}", "Content-Type": "application/json"},
            json={"model": "cortex-key-check", "messages": []},
            timeout=(5, PROBE_TIMEOUT_S),
        )
        return r.status_code not in (401, 403) and r.status_code < 500
    except Exception:
        return False


def _first_accepting(options: List[str], api_key: str) -> Optional[str]:
    """Ask every server at once and return the first that accepts the key.

    A key is valid on one server only, so the first yes is the answer; the
    remaining requests finish in the background and are ignored, so a slow or
    unreachable server never holds the answer up.
    """
    pool = ThreadPoolExecutor(max_workers=len(options), thread_name_prefix="endpoint-check")
    try:
        futures = {pool.submit(_accepts, url, api_key): url for url in options}
        for future in as_completed(futures):
            if future.result():
                return futures[future]
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def detect(provider: str, api_key: str) -> Optional[str]:
    """Find and remember the server for this key; None when the provider has
    one server or none accepted the key. Blocks for up to PROBE_TIMEOUT_S once
    per key: call it where network I/O is already expected."""
    options = candidates(provider, api_key)
    if len(options) < 2 or not (api_key or "").strip():
        return None
    found = known(provider, api_key)
    if found:
        return found
    entry = _entry(provider, api_key)
    with _lock:
        failed = _rejected.get(entry)
    if failed and time.time() - failed < RECHECK_REJECTED_S:
        return None
    # One check per key at a time: a second caller waits for the first.
    with _lock:
        running = _inflight.get(entry)
        owner = running is None
        if owner:
            running = _inflight[entry] = threading.Event()
    if not owner:
        running.wait(PROBE_TIMEOUT_S + 7)
        return known(provider, api_key)
    try:
        found = _first_accepting(options, api_key)
    finally:
        with _lock:
            _inflight.pop(entry, None)
        running.set()
    if not found:
        with _lock:
            _rejected[entry] = time.time()
        log.warning("[Endpoints] no %s server accepted the key", provider)
        return None
    with _lock:
        _remembered[entry] = found
    try:
        from src.core import shared_state
        path = shared_state.cortex_home() / "endpoints.json"
        data = shared_state._read_json(path, {})
        data = data if isinstance(data, dict) else {}
        keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
        keys[entry] = {"baseUrl": found, "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        data.update({"version": 1, "keys": keys})
        shared_state._write_json_atomic(path, data)
    except Exception as e:
        log.debug(f"[Endpoints] could not save the result: {e}")
    log.info("[Endpoints] %s key belongs to %s", provider, found)
    return found
