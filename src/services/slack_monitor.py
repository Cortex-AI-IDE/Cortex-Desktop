"""
slack_monitor.py - the Telegram remote channel, over Slack.

SlackMonitor is TelegramMonitor with a different client: every check on an
inbound message (paired chat only, direct message only, no bots, length,
stale, rate, queue while busy) and every outbound report is the shared code.
SlackClient keeps TelegramClient's methods and turns Slack events into
Telegram-shaped updates, so the monitor cannot tell the two apart.

No server and no new package: Socket Mode is an outgoing WebSocket, written
here on the standard library, and the Web API is plain HTTPS. No PyQt here.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import queue
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from typing import Callable, Optional

from . import slack_config
from .slack_format import MAX_SLACK_TEXT, escape, from_slack_text, to_mrkdwn
from .telegram_monitor import (
    ACK_EMOJI,
    CONFIRM_EMOJI,
    MAX_ATTEMPTS,
    MAX_RETRY_AFTER_S,
    PAIR_LEN,
    TelegramMonitor,
    TransportError,
    _ssl_context,
    _subscription_verdict,
    chunk_text,
    clip,
)

log = logging.getLogger("slack_monitor")

API = "https://slack.com/api/"
FILE_HOST = "files.slack.com"
EVENT_QUEUE_MAX = 200

# Emoji the shared monitor reacts with -> Slack's names for them.
EMOJI_NAMES = {ACK_EMOJI: "eyes", CONFIRM_EMOJI: "white_check_mark"}

# Picture types the vision pipeline takes. Anything else is "not readable".
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})

# Slack takes a leading "/" as its own slash command, so the DM uses bare
# words. They become the monitor's /commands only as a whole message.
_BARE_COMMAND_RE = re.compile(r"^(help|status|screenshot|start)[.!?]*$", re.IGNORECASE)
_BARE_PAIR_RE = re.compile(r"^pair\s+(\S+)$", re.IGNORECASE)

# Slack names recorded voice messages audio_message*.mp4, and sends them with
# a video/mp4 mimetype even though there is no video track.
_VOICE_FILE_NAME_RE = re.compile(r"(audio|voice)[_\- ]?message", re.IGNORECASE)

# Slack sends a few of these; others (edits, deletes, joins) are not prompts.
_ACCEPTED_SUBTYPES = (None, "file_share")


# Web API


class SlackWebTransport:
    """HTTPS calls to the Web API, form-encoded (every method accepts it).

    Returns Slack's JSON for any status. A 429 carries its wait in the
    Retry-After header, which is folded into the JSON as ``retry_after``.
    The token is never logged or put in an exception message.
    """

    def __init__(self, token: str, timeout: float = 10.0) -> None:
        if not token:
            raise ValueError("token required")
        self._token = token
        self._timeout = timeout

    def call(self, method: str, params: Optional[dict] = None) -> dict:
        fields = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v)
                  for k, v in (params or {}).items() if v is not None}
        request = urllib.request.Request(
            API + method, data=urllib.parse.urlencode(fields).encode("utf-8"),
            headers={"Authorization": f"Bearer {self._token}",
                     "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout,
                                        context=_ssl_context()) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    wait = float(e.headers.get("Retry-After") or 1)
                except (TypeError, ValueError):
                    wait = 1.0
                return {"ok": False, "error": "ratelimited", "retry_after": wait}
            try:
                return json.loads(e.read().decode("utf-8"))
            except Exception:
                raise TransportError(f"HTTP {e.code} on {method}") from e
        except Exception as e:
            raise TransportError(f"{type(e).__name__} on {method}") from e

    @staticmethod
    def _slack_file_url(url: str) -> bool:
        parts = urllib.parse.urlsplit(str(url or ""))
        return parts.scheme == "https" and parts.hostname == FILE_HOST

    def download(self, url: str, max_bytes: int) -> bytes:
        """One private file, capped. The token only ever goes to Slack's file
        host, and a redirect elsewhere is refused (urllib would carry the
        Authorization header along)."""
        if not self._slack_file_url(url):
            raise TransportError("file URL is not on Slack's file host")
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=_ssl_context()), _SlackOnlyRedirect())
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}"})
        try:
            with opener.open(request, timeout=self._timeout) as response:
                data = response.read(int(max_bytes) + 1)
        except urllib.error.HTTPError as e:
            raise TransportError(f"HTTP {e.code} on file download") from e
        except Exception as e:
            raise TransportError(f"{type(e).__name__} on file download") from e
        if len(data) > int(max_bytes):
            raise TransportError("file above the size cap")
        return data

    def upload(self, url: str, data: bytes) -> bool:
        """Step 2 of the upload: raw bytes to the URL Slack handed out."""
        if not self._slack_file_url(url):
            raise TransportError("upload URL is not on Slack's file host")
        request = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/octet-stream"})
        try:
            with urllib.request.urlopen(request, timeout=max(self._timeout, 30.0),
                                        context=_ssl_context()) as response:
                return 200 <= response.status < 300
        except Exception as e:
            raise TransportError(f"{type(e).__name__} on upload") from e


class _SlackOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not SlackWebTransport._slack_file_url(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirect off Slack refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Socket Mode: a minimal WebSocket client on the standard library

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_WS_MAX_FRAME = 4 * 1024 * 1024
_OP_CONT, _OP_TEXT, _OP_BIN, _OP_CLOSE, _OP_PING, _OP_PONG = 0, 1, 2, 8, 9, 10


def ws_accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()


def ws_frame(opcode: int, payload: bytes, mask_key: Optional[bytes] = None) -> bytes:
    """One final client frame. Client frames must be masked (RFC 6455)."""
    mask_key = mask_key or os.urandom(4)
    head = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head.append(0x80 | n)
    elif n < 65536:
        head.append(0x80 | 126)
        head += n.to_bytes(2, "big")
    else:
        head.append(0x80 | 127)
        head += n.to_bytes(8, "big")
    head += mask_key
    return bytes(head) + bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))


class FrameReader:
    """Reads frames from a socket with a short timeout, so the owner can
    check its stop flag between frames. ``frame()`` is None when idle."""

    MID_FRAME_DEADLINE_S = 30.0

    def __init__(self, sock, initial: bytes = b"") -> None:
        self._sock = sock
        self._buf = bytearray(initial)

    def _fill(self, n: int, idle_ok: bool) -> bool:
        deadline = None
        while len(self._buf) < n:
            try:
                chunk = self._sock.recv(65536)
            except (socket.timeout, TimeoutError):
                if idle_ok and not self._buf:
                    return False
                deadline = deadline or time.monotonic() + self.MID_FRAME_DEADLINE_S
                if time.monotonic() > deadline:
                    raise ConnectionError("frame stalled") from None
                continue
            if not chunk:
                raise ConnectionError("closed by peer")
            self._buf += chunk
        return True

    def frame(self):
        if not self._fill(2, True):
            return None
        b0, b1 = self._buf[0], self._buf[1]
        n, head = b1 & 0x7F, 2
        if n == 126:
            self._fill(4, False)
            n, head = int.from_bytes(self._buf[2:4], "big"), 4
        elif n == 127:
            self._fill(10, False)
            n, head = int.from_bytes(self._buf[2:10], "big"), 10
        if n > _WS_MAX_FRAME:
            raise ConnectionError("frame too large")
        mask = 4 if b1 & 0x80 else 0
        self._fill(head + mask + n, False)
        key = bytes(self._buf[head:head + mask])
        data = bytes(self._buf[head + mask:head + mask + n])
        del self._buf[:head + mask + n]
        if mask:
            data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
        return bool(b0 & 0x80), b0 & 0x0F, data


def _ws_open(url: str, timeout: float = 10.0):
    """TLS socket after a checked WebSocket handshake, plus leftover bytes."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "wss" or not (host == "slack.com" or host.endswith(".slack.com")):
        raise ConnectionError("Socket Mode URL is not a Slack wss:// address")
    raw = socket.create_connection((host, parts.port or 443), timeout=timeout)
    sock = _ssl_context().wrap_socket(raw, server_hostname=host)
    key = base64.b64encode(os.urandom(16)).decode()
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n").encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk or len(data) > 16384:
            sock.close()
            raise ConnectionError("handshake failed")
        data += chunk
    head, rest = data.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    if " 101 " not in lines[0] + " " or headers.get("sec-websocket-accept") != ws_accept_key(key):
        sock.close()
        raise ConnectionError("handshake refused")
    sock.settimeout(1.0)
    return sock, rest


class SocketModeConnection:
    """Keeps one Socket Mode connection up and hands each envelope over.

    Every envelope is acknowledged before it is handed on: Slack expects the
    ack within seconds and resends otherwise. A ``disconnect`` from Slack, a
    dropped socket or 3 minutes of silence reconnect with a growing wait.
    """

    IDLE_RECONNECT_S = 180.0

    def __init__(self, open_url: Callable[[], Optional[str]],
                 on_envelope: Callable[[dict], None]) -> None:
        self._open_url = open_url
        self._on_envelope = on_envelope
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sock = None
        self._lock = threading.Lock()
        self.connected = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="slack-socket", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.sendall(ws_frame(_OP_CLOSE, b""))
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def _send(self, opcode: int, payload: bytes) -> None:
        with self._lock:
            if self._sock is not None:
                self._sock.sendall(ws_frame(opcode, payload))

    def _run(self) -> None:
        wait = 2.0
        while not self._stop.is_set():
            try:
                url = self._open_url()
                if not url:
                    raise ConnectionError("no Socket Mode URL")
                sock, rest = _ws_open(url)
                with self._lock:
                    self._sock = sock
                if self._stop.is_set():
                    break
                wait = 2.0
                self._serve(FrameReader(sock, rest))
            except Exception as e:
                log.warning("[Slack] Connection lost (%s), retrying in %.0fs", type(e).__name__, wait)
            finally:
                self.connected = False
                with self._lock:
                    sock, self._sock = self._sock, None
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
            if self._stop.wait(wait):
                break
            wait = min(wait * 2, 60.0)

    def _serve(self, reader: FrameReader) -> None:
        parts: list = []
        last_seen = time.monotonic()
        while not self._stop.is_set():
            frame = reader.frame()
            if frame is None:
                if time.monotonic() - last_seen > self.IDLE_RECONNECT_S:
                    raise ConnectionError("silent connection")
                continue
            last_seen = time.monotonic()
            fin, op, data = frame
            if op == _OP_PING:
                self._send(_OP_PONG, data)
                continue
            if op == _OP_PONG:
                continue
            if op == _OP_CLOSE:
                return
            if op in (_OP_TEXT, _OP_BIN):
                parts = [data]
            elif op == _OP_CONT and parts:
                parts.append(data)
            if not fin or not parts:
                continue
            message, parts = b"".join(parts), []
            if self._handle(message) == "disconnect":
                return

    def _handle(self, message: bytes) -> str:
        try:
            envelope = json.loads(message.decode("utf-8"))
        except Exception:
            return ""
        if not isinstance(envelope, dict):
            return ""
        kind = envelope.get("type")
        if kind == "hello":
            self.connected = True
            log.info("[Slack] Connected")
            return ""
        if kind == "disconnect":
            log.info("[Slack] Slack asked to reconnect (%s)", clip(envelope.get("reason"), 40))
            return "disconnect"
        envelope_id = envelope.get("envelope_id")
        if envelope_id:
            self._send(_OP_TEXT, json.dumps({"envelope_id": envelope_id}).encode())
        try:
            self._on_envelope(envelope)
        except Exception as e:
            log.error("[Slack] Event handler failed: %s", type(e).__name__)
        return ""


# Client: TelegramClient's methods, on Slack


def normalize_command(text: str) -> str:
    """Bare DM words -> the monitor's /commands; anything else unchanged."""
    body = (text or "").strip()
    if _BARE_COMMAND_RE.match(body):
        return "/" + body.rstrip(".!?").lower()
    match = _BARE_PAIR_RE.match(body)
    if match and len(match.group(1)) == PAIR_LEN:
        return "/pair " + match.group(1)
    return text


class SlackClient:
    """Same methods as TelegramClient, so TelegramMonitor drives it unchanged.

    Message ids are Slack ``ts`` strings. ``get_updates`` drains events the
    Socket Mode thread queued, already shaped like Telegram updates.
    """

    def __init__(self, transport, app_transport=None, sleep: Callable[[float], None] = time.sleep,
                 max_attempts: int = MAX_ATTEMPTS, wait_s: float = 2.0) -> None:
        self._transport = transport
        self._app_transport = app_transport
        self._sleep = sleep
        self._max_attempts = max(1, int(max_attempts))
        self._wait_s = float(wait_s)
        self._events: queue.Queue = queue.Queue(maxsize=EVENT_QUEUE_MAX)
        self._update_id = 0
        self._seen: deque = deque(maxlen=300)
        self._callbacks: dict = {}
        self._conn: Optional[SocketModeConnection] = None

    # calls

    def _call(self, method: str, params: Optional[dict] = None) -> Optional[dict]:
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = self._transport.call(method, params or {})
            except TransportError as e:
                log.warning("[Slack] %s failed (%s), attempt %s/%s", method, e, attempt,
                            self._max_attempts)
                if attempt < self._max_attempts:
                    self._sleep(min(2.0 ** (attempt - 1), 4.0))
                continue
            except Exception as e:
                log.error("[Slack] %s raised %s", method, type(e).__name__)
                return None
            if isinstance(response, dict) and response.get("ok"):
                return response
            error = (response or {}).get("error")
            if error == "ratelimited":
                wait = float((response or {}).get("retry_after") or 1.0)
                if wait > MAX_RETRY_AFTER_S or attempt >= self._max_attempts:
                    log.warning("[Slack] %s throttled, retry_after=%ss, dropping", method, wait)
                    return response
                self._sleep(wait)
                continue
            log.warning("[Slack] %s refused: %s", method, clip(error, 80))
            return response
        return None

    @staticmethod
    def _ok(response) -> bool:
        return bool(response and response.get("ok"))

    # outbound

    @staticmethod
    def _buttons(markup: Optional[dict]) -> list:
        rows = (markup or {}).get("inline_keyboard") or []
        elements = []
        for i, row in enumerate(rows):
            for button in row or []:
                label = clip(button.get("text") or "", 75)
                data = str(button.get("callback_data") or "")
                if label and data:
                    elements.append({"type": "button", "action_id": f"cortex_{i}",
                                     "text": {"type": "plain_text", "text": label},
                                     "value": data[:2000]})
        return [{"type": "actions", "elements": elements[:25]}] if elements else []

    def _post(self, chat_id: str, text: str, blocks: Optional[list] = None) -> Optional[str]:
        params = {"channel": chat_id, "text": text, "unfurl_links": False,
                  "unfurl_media": False}
        if blocks:
            params["blocks"] = blocks
        response = self._call("chat.postMessage", params)
        return (response or {}).get("ts") if self._ok(response) else None

    def send_text(self, chat_id: str, text: str, reply_to=None,
                  reply_markup: Optional[dict] = None) -> Optional[str]:
        """Plain text, chunked; buttons ride on the first chunk."""
        first = None
        for index, chunk in enumerate(chunk_text(text, limit=3500)):
            body = escape(chunk)
            blocks = None
            buttons = self._buttons(reply_markup) if index == 0 else []
            if buttons:
                blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": body[:3000]}}]
                blocks += buttons
            ts = self._post(chat_id, body, blocks)
            if ts is None:
                return first
            first = first or ts
        return first

    def send_html(self, chat_id: str, chunks: list, reply_to=None) -> Optional[str]:
        first = None
        for chunk in chunks:
            ts = self._post(chat_id, to_mrkdwn(chunk)[:MAX_SLACK_TEXT])
            if ts is None:
                return first
            first = first or ts
        return first

    def edit_text(self, chat_id: str, message_id, text: str,
                  parse_mode: Optional[str] = None) -> bool:
        """Rewrite a message. Sending text without blocks also drops any
        buttons, which is exactly what a closed question needs."""
        body = to_mrkdwn(text) if parse_mode else escape(text)
        response = self._call("chat.update", {"channel": chat_id, "ts": str(message_id),
                                              "text": body[:MAX_SLACK_TEXT]})
        return self._ok(response)

    def react(self, chat_id: str, message_id, emoji: str = ACK_EMOJI) -> bool:
        name = EMOJI_NAMES.get(emoji)
        if not name or not message_id:
            return False
        response = self._call("reactions.add", {"channel": chat_id, "timestamp": str(message_id),
                                                "name": name})
        return self._ok(response) or (response or {}).get("error") == "already_reacted"

    def answer_callback(self, callback_id, text: str = "") -> bool:
        """Slack has no button toast; a message only the presser sees is the
        nearest thing."""
        target = self._callbacks.pop(str(callback_id or ""), None)
        if not target or not text:
            return bool(target)
        channel, user = target
        return self._ok(self._call("chat.postEphemeral",
                                   {"channel": channel, "user": user, "text": escape(clip(text, 180))}))

    def send_photo(self, chat_id: str, data: bytes, filename: str, mime: str,
                   caption: str = "") -> Optional[str]:
        """files.getUploadURLExternal, upload, files.completeUploadExternal.
        Returns the file id. No retries: a person is waiting on this one."""
        name = re.sub(r"[^A-Za-z0-9._-]", "_", str(filename)) or "image.png"
        try:
            slot = self._transport.call("files.getUploadURLExternal",
                                        {"filename": name, "length": len(data)})
            if not self._ok(slot) or not self._transport.upload(slot.get("upload_url"), data):
                log.warning("[Slack] Upload refused: %s", clip((slot or {}).get("error"), 60))
                return None
            params = {"files": [{"id": slot["file_id"], "title": name}], "channel_id": chat_id}
            if caption:
                params["initial_comment"] = to_mrkdwn(caption)[:3000]
            done = self._transport.call("files.completeUploadExternal", params)
        except TransportError as e:
            log.warning("[Slack] Upload failed (%s)", e)
            return None
        except Exception as e:
            log.error("[Slack] Upload raised %s", type(e).__name__)
            return None
        return slot["file_id"] if self._ok(done) else None

    def download_photo(self, file_id, max_bytes: int) -> Optional[bytes]:
        """``file_id`` is the file's url_private_download (see _photo)."""
        try:
            return self._transport.download(str(file_id or ""), int(max_bytes)) or None
        except TransportError as e:
            log.warning("[Slack] File download failed (%s)", e)
        except Exception as e:
            log.error("[Slack] File download raised %s", type(e).__name__)
        return None

    # inbound

    def _open_url(self) -> Optional[str]:
        if self._app_transport is None:
            return None
        try:
            response = self._app_transport.call("apps.connections.open", {})
        except TransportError as e:
            log.warning("[Slack] apps.connections.open failed (%s)", e)
            return None
        if not self._ok(response):
            log.warning("[Slack] apps.connections.open refused: %s",
                        clip((response or {}).get("error"), 60))
            return None
        return response.get("url")

    def ensure_connected(self) -> None:
        if self._conn is None:
            self._conn = SocketModeConnection(self._open_url, self.take_envelope)
        self._conn.start()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def get_updates(self, offset=None, timeout: int = 0) -> list:
        """Events received since the last call, waiting briefly for the first."""
        self.ensure_connected()
        out = []
        try:
            out.append(self._events.get(timeout=self._wait_s))
            while True:
                out.append(self._events.get_nowait())
        except queue.Empty:
            pass
        return out

    def _queue(self, update: dict) -> None:
        self._update_id += 1
        update["update_id"] = self._update_id
        try:
            self._events.put_nowait(update)
        except queue.Full:
            log.warning("[Slack] Event queue full, dropping an event")

    def take_envelope(self, envelope: dict) -> None:
        """Socket thread: one acknowledged envelope -> a Telegram-shaped update."""
        payload = envelope.get("payload") or {}
        if envelope.get("type") == "events_api":
            update = self._message_update(payload.get("event") or {})
        elif envelope.get("type") == "interactive" and payload.get("type") == "block_actions":
            update = self._button_update(payload)
        else:
            update = None
        if update is not None:
            self._queue(update)

    @staticmethod
    def _photo(files) -> tuple:
        """(photo list, unreadable) from a message's files."""
        for f in files or []:
            if isinstance(f, dict) and f.get("mimetype") in IMAGE_TYPES \
                    and f.get("url_private_download") and f.get("mode") != "external":
                return [{"file_id": f["url_private_download"], "file_size": f.get("size") or 0,
                         "mime_type": f.get("mimetype")}], False
        return None, bool(files)

    @staticmethod
    def _audio(files) -> Optional[dict]:
        """The first readable audio clip in a message's files, if any.

        Slack has no separate "voice" event. Worse, it records voice messages
        as MP4 files with ``video/mp4`` even though there is no video track, so
        a mimetype check for ``audio/*`` silently misses every voice clip (the
        same bug other Slack clients report). The signals used here are the
        audio mimetype, ``media_display_type == "audio"``, the
        ``audio_wave_samples`` waveform Slack attaches, an audio filetype, and
        the ``audio_message*.mp4`` name Slack gives recorded clips.

        The returned shape is the one ``TelegramMonitor._accept_voice`` already
        consumes, with ``file_id`` holding the private download URL (the same
        convention ``_photo`` and ``download_photo`` use).
        """
        for f in files or []:
            if not isinstance(f, dict):
                continue
            mime = str(f.get("mimetype") or "").lower()
            url = f.get("url_private_download")
            if not url or f.get("mode") == "external":
                continue
            filetype = str(f.get("filetype") or "").lower()
            name = str(f.get("name") or f.get("title") or "")
            is_audio = (
                mime.startswith("audio/")
                or str(f.get("media_display_type") or "").lower() == "audio"
                or isinstance(f.get("audio_wave_samples"), list)
                or filetype in {"m4a", "mp3", "ogg", "wav"}
                or (filetype in {"mp4", "webm"} and bool(_VOICE_FILE_NAME_RE.search(name)))
            )
            if not is_audio:
                continue
            # The bytes are audio-only; the server derives the upload format
            # from the mimetype, so do not hand it a video/* type.
            if mime.startswith("video/"):
                mime = "audio/" + mime.split("/", 1)[1]
            try:
                duration = int(f.get("duration_ms") or 0) // 1000 or int(f.get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0
            return {
                "file_id": url,
                "file_size": f.get("size") or 0,
                "mime_type": mime or "audio/mp4",
                "file_name": f.get("name") or "audio",
                "duration": duration,
            }
        return None

    def _message_update(self, event: dict) -> Optional[dict]:
        if event.get("type") != "message" or event.get("subtype") not in _ACCEPTED_SUBTYPES:
            return None
        ts, channel = str(event.get("ts") or ""), str(event.get("channel") or "")
        if not ts or not channel or (channel, ts) in self._seen:
            return None
        self._seen.append((channel, ts))
        try:
            sent_at = float(ts)
        except ValueError:
            sent_at = time.time()
        message = {
            "message_id": ts,
            "date": sent_at,
            "chat": {"id": channel, "type": "private" if event.get("channel_type") == "im"
                     else "group"},
            "from": {"id": event.get("user") or "", "is_bot": bool(event.get("bot_id"))},
        }
        text = normalize_command(from_slack_text(event.get("text") or "")).strip()
        photo, unreadable = self._photo(event.get("files"))
        audio = self._audio(event.get("files"))
        if photo:
            message["photo"] = photo
            message["caption"] = text
        elif audio:
            # The clip wins over a caption: Slack sometimes fills `text` for
            # an audio message, and a voice note with no useful caption is the
            # normal case. This matches Telegram's voice path.
            message["voice"] = audio
        elif unreadable and not audio:
            message["document"] = {}
        elif text:
            message["text"] = text
        else:
            return None
        return {"message": message}

    def _button_update(self, payload: dict) -> Optional[dict]:
        actions = payload.get("actions") or []
        channel = (payload.get("channel") or {}).get("id") or \
            (payload.get("container") or {}).get("channel_id") or ""
        user = (payload.get("user") or {}).get("id") or ""
        if not actions or not channel:
            return None
        callback_id = f"{channel}:{(payload.get('container') or {}).get('message_ts', '')}:" \
                      f"{actions[0].get('action_ts', '')}"
        self._callbacks[callback_id] = (channel, user)
        if len(self._callbacks) > 100:
            self._callbacks.pop(next(iter(self._callbacks)))
        return {"callback_query": {
            "id": callback_id,
            "data": str(actions[0].get("value") or ""),
            "from": {"id": user, "is_bot": False},
            "message": {"chat": {"id": channel,
                                 "type": "private" if channel.startswith("D") else "group"}},
        }}


# Monitor


SLACK_TEXTS = {
    "SUB_REQUIRED_REASON": "Slack needs a Cortex subscription",
    "PAIR_GROUP_REFUSED": ("Pair Cortex in a direct message with the Cortex app, not in a "
                           "channel. Everyone in a channel could run prompts."),
    "PAIR_WRONG_CODE": ("That code does not match. Check the code shown in Cortex and send it "
                        "again as pair CODE."),
    "PAIR_NEEDS_PREFIX": "Send the code as pair CODE, for example pair AB3D7K9Q.",
    "PAIR_EXPIRED_REPLY": ("That pairing code is not valid any more. Press Show code in Cortex "
                           "for a new one."),
    "INBOUND_HELP": (
        "Send a message and Cortex runs it as a prompt. A picture works too: its text "
        "becomes the prompt. A voice clip is transcribed first.\n"
        "status   what Cortex is doing now\n"
        "screenshot   a picture of Cortex right now, even during a run\n"
        "help   this message\n"
        "When Cortex asks you a question, press an option or type your own answer.\n"
        "Approvals are still given in Cortex, on the computer."),
    "INBOUND_QUEUED_REPLY": ("Cortex is busy, so this prompt is queued. It runs as soon as the "
                             "current one finishes ({waiting} waiting). Send status to see "
                             "what it is doing."),
    "INBOUND_QUEUE_FULL_REPLY": ("{limit} prompts are already waiting. This one was not kept - "
                                 "send it again once one of them has run."),
    "INBOUND_MEDIA_REPLY": ("Only text, pictures and voice clips reach Cortex. Other files and "
                            "video are not read. Send the request as text."),
    "QUESTION_FOOTER_LOCAL_ONLY": ("Answer in Cortex. To answer from here, turn on Allow prompts "
                                   "in Settings, Slack."),
    "UNKNOWN_COMMAND_REPLY": "Unknown command. Send plain text to run it as a prompt, or help.",
    "APPROVAL_FOOTER": "Approve or reject in Cortex. Approvals cannot be given from Slack.",
    "ANSWERED_REMOTE": "from Slack",
    "PHOTO_REFUSED_REASON": "Slack refused the image",
}


class SlackMonitor(TelegramMonitor):
    """TelegramMonitor over Slack. Only the client, texts and config differ."""

    CHANNEL = "Slack"
    CONFIG = slack_config
    TEXTS = SLACK_TEXTS

    def _build_client(self, token: str):
        app_token = self.CONFIG.get_app_token()
        if not app_token:
            raise ValueError("app token missing")
        return SlackClient(SlackWebTransport(token), SlackWebTransport(app_token))

    def _drop_client(self) -> None:
        client, self._client = self._client, None
        if client is not None and hasattr(client, "close"):
            client.close()

    def invalidate_client(self) -> None:
        self._drop_client()
        super().invalidate_client()

    def revoke_pairing(self, forget_token: bool = False) -> bool:
        self._drop_client()
        return super().revoke_pairing(forget_token)

    def stop(self, timeout: float = 2.0) -> None:
        super().stop(timeout)
        self._drop_client()

    def _poll_loop(self, stop_event: Optional[threading.Event] = None) -> None:
        """The shared loop; the socket closes when nothing needs it."""
        try:
            super()._poll_loop(stop_event)
        finally:
            client = self._client
            if client is not None and hasattr(client, "close"):
                client.close()


_shared: Optional[SlackMonitor] = None
_shared_lock = threading.Lock()


def get_slack_monitor() -> SlackMonitor:
    global _shared
    if _shared is None:
        with _shared_lock:
            if _shared is None:
                _shared = SlackMonitor(is_subscribed=_subscription_verdict)
    return _shared
