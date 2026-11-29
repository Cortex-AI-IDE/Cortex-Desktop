"""Tool calls a model writes into its reply text instead of the tool_calls field.

Some servers (MiMo on 2026-11-29) fall back to dumping the model's raw
``<tool_call><function=Write><parameter=content>...`` markup into the content
stream when they cannot turn it into a structured call, typically because the
arguments hold a raw control byte (NUL, ESC) that JSON does not allow. Shown as
text, a whole file streamed into the chat as broken prose, and the markup then
went into the history the model reads back.

``TextToolCallFilter`` holds that markup back from the stream, including a tag
split across chunks. ``parse_text_tool_call`` turns a complete captured call into
a name and arguments, for the turn where the server sent no structured call.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

OPEN = "<tool_call>"
CLOSE = "</tool_call>"

_FUNCTION = re.compile(r"<function=([\w.\-]+)>")
_PARAM = re.compile(r"<parameter=([\w.\-]+)>(.*?)</parameter>", re.DOTALL)


def _partial_tag_len(text: str, tag: str) -> int:
    """Length of the longest end of ``text`` that could be the start of ``tag``."""
    for size in range(min(len(text), len(tag) - 1), 0, -1):
        if text.endswith(tag[:size]):
            return size
    return 0


class TextToolCallFilter:
    """Passes reply text through, holding back ``<tool_call>...</tool_call>``."""

    def __init__(self) -> None:
        self._held = ""        # a possible tag cut at the end of the last chunk
        self._inside = False
        self._current = ""
        self.captured: List[str] = []
        self.incomplete: List[str] = []

    def feed(self, chunk: str) -> str:
        """The part of ``chunk`` that is safe to show now."""
        data = self._held + chunk
        self._held = ""
        shown: List[str] = []
        while data:
            if not self._inside:
                start = data.find(OPEN)
                if start < 0:
                    keep = _partial_tag_len(data, OPEN)
                    shown.append(data[:len(data) - keep])
                    self._held = data[len(data) - keep:]
                    break
                shown.append(data[:start])
                data = data[start + len(OPEN):]
                self._inside = True
                self._current = ""
            else:
                end = data.find(CLOSE)
                if end < 0:
                    keep = _partial_tag_len(data, CLOSE)
                    self._current += data[:len(data) - keep]
                    self._held = data[len(data) - keep:]
                    break
                self._current += data[:end]
                self.captured.append(self._current)
                data = data[end + len(CLOSE):]
                self._inside = False
        return "".join(shown)

    def flush(self) -> str:
        """End of the stream: the held text that turned out not to be a tag."""
        if self._inside:
            self.incomplete.append(self._current + self._held)
            self._inside, self._current, self._held = False, "", ""
            return ""
        held, self._held = self._held, ""
        return held


def parse_text_tool_call(markup: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """``(name, arguments)`` from one captured call, or None if it is not whole.

    A call cut off before its last ``</parameter>`` is refused: running it
    would, for a Write, save a truncated file.
    """
    name = _FUNCTION.search(markup)
    if not name or "</function>" not in markup:
        return None
    args: Dict[str, Any] = {}
    for key, value in _PARAM.findall(markup):
        # Some servers wrap each value in newlines, others do not. Unwrap only a
        # pair, so a file's own final newline survives the unwrapped form.
        if len(value) >= 2 and value.startswith("\n") and value.endswith("\n"):
            value = value[1:-1]
        stripped = value.strip()
        if stripped[:1] in "[{" or stripped in ("true", "false", "null") or re.fullmatch(r"-?\d+(\.\d+)?", stripped):
            try:
                args[key] = json.loads(stripped)
                continue
            except ValueError:
                pass
        args[key] = value
    return name.group(1), args
