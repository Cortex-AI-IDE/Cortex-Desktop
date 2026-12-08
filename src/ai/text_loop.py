"""Detect a model repeating the same block of ANSWER text over and over.

reasoning_loop.py guards the THINKING stream line by line, which never sees an
answer loop: that repeats a whole paragraph or list, so the chat fills with
copies before either line rule fires. The rule here: the end of the streamed
text is the same block repeated 3 times in a row (4 for a block under 200
chars). The block must hold real words and be >= 24 chars, so rulers and
stray braces never count. Checked every 48 new characters.

A model can also repeat a line with a few words changed each time, which
never forms an exact block (MiMo, 2026-12-08: about 20 versions of "Let me
read the current app.tsx paste handler..." got through). find_near_loop
catches that: 6 prose lines in a row that share most of their words.

The same reply showed the cause well before the copies: one turn, no tool
call, and 25 lines announcing a step ("Let me read...") with invented results
in between. A turn that uses tools announces one step and calls it, so with
tools on, NARRATION_STEPS announcements in one reply count as a loop too.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

TAIL = 48                 # characters used to find where the block started before
MIN_BLOCK = 24
MAX_BLOCK = 8000
CHECK_EVERY = 48          # new characters between checks
KEEP = 64 * 1024          # text kept for checking
SHORT_BLOCK = 200
NEAR_RUN = 6              # prose lines in a row that say nearly the same thing
NEAR_MIN_CHARS = 30
NEAR_SIMILARITY = 0.75    # shared words / all words, against the newest line
NEAR_TAIL = 16 * 1024     # only the end of the text is checked for near repeats
NARRATION_STEPS = 6       # announced steps in one reply with no tool call
LOOP_NOTE = ("\n\n*[Stopped here: the model began repeating the same text. "
             "Ask again or rephrase to continue.]*")
RETRY_NOTE = ("\n\n*[The model wrote steps without running a tool, so none of that "
              "was checked. Asking it to run them now.]*")
RETRY_PROMPT = (
    "Your last reply described steps and findings, but you called no tool, so "
    "nothing in it was checked or done and it has been discarded. Do not write it "
    "again. Call the tool for the first step now. If you already have everything "
    "you need, write the answer instead.")

_ANNOUNCE = re.compile(r"\b(?:let me|i'll|i will)\b(?!\s+know\b)", re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9_]+(?:['./-][a-z0-9_]+)*")
_NOT_PROSE = re.compile(r"^\s*(?:[-*+>|#]|\d+[.)]\s)")
_FENCE = re.compile(r"(?m)^\s*(?:```|~~~)")


def _has_words(block: str) -> bool:
    return sum(c.isalnum() for c in block) >= 12


def _words(line: str) -> set:
    return set(_WORD.findall(line.lower()))


def _prose_lines(text: str, in_fence: bool) -> List[Optional[Tuple[int, str]]]:
    """(end offset, line) for each complete prose line; None for anything that
    breaks a run of prose (code, lists, tables, headings, short lines)."""
    out: List[Optional[Tuple[int, str]]] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        pos += len(line)
        if not line.endswith("\n"):
            break  # the last line is still streaming
        s = line.strip()
        if s.startswith(("```", "~~~")):
            in_fence = not in_fence
            out.append(None)
        elif in_fence:
            continue
        elif not s:
            continue  # blank lines only separate paragraphs
        elif len(s) < NEAR_MIN_CHARS or _NOT_PROSE.match(line) or not _has_words(s):
            out.append(None)
        else:
            out.append((pos, s))
    return out


def find_near_loop(text: str) -> Optional[Tuple[int, int]]:
    """(keep, block): text[:keep] holds the first line of a run of NEAR_RUN
    nearly identical prose lines at the end of `text`, else None."""
    start = max(0, len(text) - NEAR_TAIL)
    if start:
        nl = text.find("\n", start)
        if nl == -1:
            return None
        start = nl + 1
    in_fence = len(_FENCE.findall(text, 0, start)) % 2 == 1
    lines = _prose_lines(text[start:], in_fence)
    run: List[Tuple[int, str]] = []
    for item in reversed(lines):
        if item is None:
            break
        run.append(item)
    if len(run) < NEAR_RUN:
        return None
    latest = _words(run[0][1])
    similar = 0
    for _end, line in run:
        w = _words(line)
        if not w or len(latest & w) / len(latest | w) < NEAR_SIMILARITY:
            break
        similar += 1
    if similar < NEAR_RUN:
        return None
    end, first = run[similar - 1]
    return start + end, len(first)


def count_announced_steps(text: str) -> int:
    """Prose lines outside code that announce a step ("Let me check...")."""
    return sum(1 for item in _prose_lines(text, False)
               if item is not None and _ANNOUNCE.search(item[1]))


def find_loop(text: str) -> Optional[tuple]:
    """(block_len, copies) when `text` ends in a repeated block, else None."""
    n = len(text)
    if n < MIN_BLOCK * 3:
        return None
    tail = text[-TAIL:] if n >= TAIL else text
    tried = 0
    pos = text.rfind(tail, 0, n - 1)
    while pos != -1 and tried < 8:
        tried += 1
        block = n - (pos + len(tail))       # distance between two copies of the tail
        if block >= MIN_BLOCK and block <= MAX_BLOCK and block * 3 <= n:
            unit = text[n - block:]
            need = 4 if block < SHORT_BLOCK else 3
            if block * need <= n and _has_words(unit):
                copies = 1
                while copies < need and text[n - block * (copies + 1): n - block * copies] == unit:
                    copies += 1
                if copies >= need:
                    return block, copies
        if pos == 0:
            break
        # The next earlier copy of the tail (it must start before `pos`).
        pos = text.rfind(tail, 0, pos + len(tail) - 1)
    return None


class TextLoopDetector:
    """Feed answer text as it streams; feed() turns True once it loops.

    After it trips, `cut` is how many characters to drop from the end of the
    text so exactly one copy of the repeated block (or line) remains. `kind`
    says which rule fired: "repeat", "near" or "narration" (nothing is cut).
    Pass narration=True only when the model has tools to call.
    """

    def __init__(self, narration: bool = False):
        self._buf = ""
        self._since = 0
        self._narration = narration
        self.tripped = False
        self.cut = 0
        self.block = 0
        self.kind = ""

    def feed(self, chunk: str) -> bool:
        if self.tripped:
            return True
        if not chunk:
            return False
        self._buf += chunk
        if len(self._buf) > KEEP:
            self._buf = self._buf[-KEEP:]
        self._since += len(chunk)
        if self._since < CHECK_EVERY:
            return False
        self._since = 0
        found = find_loop(self._buf)
        if found:
            block, copies = found
            self.tripped = True
            self.block = block
            self.cut = block * (copies - 1)
            self.kind = "repeat"
            return True
        near = find_near_loop(self._buf)
        if near:
            keep, block = near
            self.tripped = True
            self.block = block
            self.cut = len(self._buf) - keep
            self.kind = "near"
            return True
        # The buffer keeps only the last KEEP chars; past that, code fences
        # could be miscounted, and a narrated loop shows long before.
        if (self._narration and len(self._buf) < KEEP
                and count_announced_steps(self._buf) >= NARRATION_STEPS):
            self.tripped = True
            self.kind = "narration"
        return self.tripped
