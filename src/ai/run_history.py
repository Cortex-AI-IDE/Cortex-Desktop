"""What the conversation history keeps of a finished agent run.

A run of many tool turns used to be stored as one assistant message holding
only the text written between the tool calls ("Let me read X." "Found it.").
Later requests saw dozens of these and learned that the assistant narrates
steps and results without calling tools: on 2026-12-08 MiMo answered a new
request with a whole invented run and no tool call at all. The stored message
now starts with a note listing the steps the run really took.
"""
from __future__ import annotations

from typing import Iterable

MAX_STEPS = 15
MAX_STEP_CHARS = 140
_SKIP = ("TodoWrite ", "AskUserQuestion ")


def history_text(response: str, steps: Iterable[str]) -> str:
    """The assistant message to keep in history for a finished run."""
    kept = [" ".join(str(s).split())[:MAX_STEP_CHARS] for s in steps
            if s and not str(s).startswith(_SKIP)]
    if not kept:
        return response
    dropped = len(kept) - MAX_STEPS
    kept = kept[-MAX_STEPS:]
    lines = ["[Cortex note, not part of the reply: this answer came from a run that "
             "called tools. Its steps, oldest first:"]
    if dropped > 0:
        lines.append(f"- ({dropped} earlier steps not listed)")
    lines.extend(f"- {s}" for s in kept)
    lines.append("The reply below is only the text written between those tool calls. "
                 "Every finding in it came from a tool result that is not repeated here. "
                 "To check or change anything now, call the tools again.]")
    return "\n".join(lines) + "\n\n" + (response or "")
