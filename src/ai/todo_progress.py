"""Decide whether an agent run that ran out of turns is stuck or still working.

A run is cut into cycles of max_turns (50); a cycle ending with todos still
open is auto-continued, or after _MAX_STALE_CYCLES stale cycles its todos are
cancelled. Field report 2026-10-23 12:38:15: that fired on a run doing fine,
because the cycle had 44 edits and 3 finished files but the model had not
called TodoWrite since, so 9 unchanged todos counted as "no progress". Progress
is now what the run actually did: a cycle with a successful mutation is never
stale, and a run that keeps editing is bounded by _MAX_AUTO_CONTINUE_CYCLES and
ends with the user's Continue button. No Qt, no bridge, so it is testable.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Mapping

# Shell commands that only read. Anything not recognised counts as a change, so
# a real edit made through the shell never looks like a stall.
_READ_HEAD = re.compile(
    r"^(?:ls|dir|cat|type|head|tail|wc|find|grep|rg|findstr|sls|echo|pwd|whoami|which|where"
    r"|test-path|resolve-path|out-string|write-output|write-host|where-object|sort-object"
    r"|get-[a-z]+|select-[a-z]+|measure-[a-z]+|format-[a-z]+)(?:\s|$)")
_GIT_READ = re.compile(r"^git\s+(?:status|log|diff|show|branch|remote|rev-parse|ls-files"
                       r"|blame|grep|stash\s+list|tag)(?:\s|$)")
_GIT_CHANGE_WORDS = {"-d", "-D", "-m", "-M", "-f", "add", "remove", "rm", "rename",
                     "set-url", "prune", "delete", "drop", "pop", "apply"}
_SETUP = re.compile(r"^(?:cd|set-location|sl|push-location|pushd|popd|pop-location)(?:\s|$)")
_PY_INLINE = re.compile(r"^(?:python3?|py)(?:\.exe)?\s+-c\s")
_PY_WRITES = (".write(", "write_text", "write_bytes", ".save(", "to_csv", "to_excel",
              "to_json", "to_parquet", "dump(", "remove(", "unlink", "rmtree", "rename(",
              "replace(", "mkdir", "makedirs", "shutil", "subprocess", "os.system",
              "truncate", "'w'", '"w"', "'a'", '"a"', "'wb'", '"wb"', "mode=")
_NULL_REDIRECTS = re.compile(r"\d?>\s*(?:&\d|\$null|/dev/null|nul)\b", re.IGNORECASE)


def _split_outside_quotes(command: str) -> List[str]:
    """Split on ; | & and newlines that are not inside quotes."""
    parts: List[str] = []
    buf: List[str] = []
    quote = ""
    for ch in command:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch in ";|&\n":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _segment_reads_only(seg: str) -> bool:
    low = seg.lower()
    if _SETUP.match(low):
        return True
    if _PY_INLINE.match(low):
        return not any(w in low for w in _PY_WRITES)
    unquoted = re.sub(r"\"[^\"]*\"|'[^']*'", "", seg)
    if ">" in unquoted:
        return False
    if _GIT_READ.match(low):
        return not (_GIT_CHANGE_WORDS & set(unquoted.split()[2:]))
    if _READ_HEAD.match(low):
        return " -delete" not in low and "-exec" not in low
    return False


def shell_changes_nothing(command: str) -> bool:
    """True when every part of a shell command only reads (ls, Get-Content,
    git status, python -c that writes nothing...). A read-only command is not
    progress: log 2026-12-08 06:04 shows `python -c "...load_workbook..."`
    resetting the stale counter, so a stuck run got three more cycles."""
    # Drop 2>&1 and > $null first: the & in 2>&1 would otherwise split the command.
    parts = _split_outside_quotes(_NULL_REDIRECTS.sub("", command or ""))
    return bool(parts) and all(_segment_reads_only(p) for p in parts)


def next_stale_count(prev: int, *, content_same: bool, count_same: bool,
                     mutations: int) -> int:
    """The stale-cycle counter after a cycle ends with todos still open.

    Args:
        prev: the counter after the previous cycle (0 on the first).
        content_same: the open todos read the same as last cycle.
        count_same: no fewer todos are open than last cycle.
        mutations: successful Write/Edit/MCP actions and shell commands
            that can change something, this cycle.
    """
    if mutations > 0:
        return 0
    if content_same or (count_same and prev > 0):
        return prev + 1
    return 1


def should_auto_continue(
    *,
    mutations: int,
    any_tool_calls: bool,
    completed_cycles: int,
    max_cycles: int,
) -> bool:
    """Whether a cycle that ended with todos still open should restart itself.

    A cycle that edited something continues up to max_cycles; a read-only cycle
    continues while fewer than two have finished. The nudge used to require
    completed_cycles == 0, which is the 2026-10-28 15:19:23 incident: 14s after
    "Auto-continue cycle 1/5", with 4 cycles unused, a read-only continuation
    emitted turn_limit_hit and the chat showed Resume while the model had only
    stopped to hand the plan to the user. Two read-only cycles with no edit do
    stop and ask, so a read-only investigation cannot loop on the same lookups.
    """
    if completed_cycles >= max_cycles:
        return False
    if mutations > 0:
        return True
    return any_tool_calls and completed_cycles < 2


def continuation_message(pending: Iterable[Mapping], disabled_tools: Iterable[str] = (),
                         compacted: bool = False) -> str:
    """The user turn that resumes a run in its next cycle.

    It asks for the todo list to be brought up to date first: a model that
    finished work without ticking it off would otherwise be shown its done
    items as "remaining" and either redo them or look stuck.
    """
    lines = ["Continue the task. These todos are still open in your list:"]
    for t in pending:
        lines.append(f"- {t.get('content', t.get('description', ''))}")
    lines.append(
        "\nFirst call TodoWrite to mark the ones you already finished as completed "
        "(check the files if you are not sure), then carry on with the next open one."
    )
    disabled = sorted(disabled_tools)
    if disabled:
        lines.append(
            f"\nNote: Some tools have been used extensively: {', '.join(disabled)}. "
            f"You may still use them if needed for specific information."
        )
    if compacted:
        lines.append(
            "\n[Conversation was auto-compacted and saved to a checkpoint. "
            "Continue from your checkpoint above. Re-read files if needed to verify context.]"
        )
    return "\n".join(lines)
