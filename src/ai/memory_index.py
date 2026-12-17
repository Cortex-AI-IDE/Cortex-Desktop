"""What Cortex loads from the memory directory, and how much of it.

Claude Code's model, from its docs: MEMORY.md is an index capped at the first
200 lines or 25 KB, and the topic files are read on demand rather than injected.

Cortex used to inject MEMORY.md in full plus the 10 newest files on every
request: 46,158 bytes measured, ~11,539 tokens, and 7 of those 10 slots were
checkpoints and chat logs rather than memories. This module holds the rules that
replace that, so they can be tested without a bridge or a Qt app.
"""

from __future__ import annotations

import os
from typing import List, Sequence, Tuple

# Claude Code's documented index limits.
INDEX_MAX_LINES = 200
INDEX_MAX_BYTES = 25_000

# Real memories injected per request. The rest stay reachable through the index
# and the Read tool.
MEMORIES_INJECTED = 3

SESSION_SUMMARY_NAME = "session_summary.md"

# Session state that lives in the same directory but is not a memory: the
# compaction checkpoints and the per-session chat logs.
SESSION_ARTIFACT_PREFIXES = ("checkpoint_", "chat_")


def is_memory_file(name: str) -> bool:
    """True for a real memory file, False for the index and session artifacts."""
    if not name.endswith(".md"):
        return False
    if name in ("MEMORY.md", SESSION_SUMMARY_NAME):
        return False
    return not name.startswith(SESSION_ARTIFACT_PREFIXES)


def cap_index(
    text: str,
    max_lines: int = INDEX_MAX_LINES,
    max_bytes: int = INDEX_MAX_BYTES,
) -> Tuple[str, bool]:
    """First *max_lines* lines or *max_bytes* bytes, whichever comes first.

    Returns the text to inject and whether anything was dropped.
    """
    if not text:
        return "", False
    out = text
    truncated = False
    lines = text.splitlines()
    if len(lines) > max_lines:
        out = "\n".join(lines[:max_lines])
        truncated = True
    encoded = out.encode("utf-8")
    if len(encoded) > max_bytes:
        # Cut on a byte boundary, then drop the partial character.
        out = encoded[:max_bytes].decode("utf-8", errors="ignore")
        truncated = True
    return out, truncated


def select_memories(
    files: Sequence[Tuple[float, str]],
    limit: int = MEMORIES_INJECTED,
) -> List[Tuple[float, str]]:
    """Newest *limit* real memories from (mtime, path) pairs."""
    real = [(mtime, path) for mtime, path in files if is_memory_file(os.path.basename(path))]
    real.sort(key=lambda item: item[0], reverse=True)
    return real[:limit]


# The session summary is injected every request: it is the "what we did last
# time" note that keeps continuity. The 40+ topic files are not.
SESSION_SUMMARY_MAX_BYTES = 8_000


def read_session_summary(memory_dir: str, max_bytes: int = SESSION_SUMMARY_MAX_BYTES) -> str:
    """The last session's summary, or "" when there is none."""
    path = os.path.join(memory_dir, SESSION_SUMMARY_NAME)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read().strip()
    except OSError:
        return ""
    if len(text.encode("utf-8")) > max_bytes:
        text = text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    return text


SUMMARY_HEADING = "## Conversation Summary"


def split_summary_block(text: str) -> Tuple[str, str]:
    """Separate a legacy '## Conversation Summary' block from the index.

    Older builds wrote the compaction summary into MEMORY.md, so the index
    carried a whole Goal / Progress / Next Steps section. Returns the index
    without that block, and the block itself ("" when there is none). The block
    runs from its heading to the next top-level heading.
    """
    if not text:
        return "", ""
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.strip().startswith(SUMMARY_HEADING)),
        None,
    )
    if start is None:
        return text, ""
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("## ") and not lines[i].strip().startswith(SUMMARY_HEADING):
            end = i
            break
    summary = "\n".join(lines[start:end]).strip()
    index = "\n".join(lines[:start] + lines[end:]).strip()
    return index, summary
