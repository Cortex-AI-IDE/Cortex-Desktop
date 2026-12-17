"""Context accounting for the agent bridge.

Pure functions only: token estimates, the compaction trigger, and the two
shrinking layers that run without a model call. No Qt, no provider, no I/O, so
every rule here is testable on its own.

Ported from cortex-ide-cortex-cli/src/agent/compaction.ts, adapted to the
bridge's ChatMessage shape (dicts and dataclasses both work).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Headroom kept below the window before compaction runs. A flat 5% was the old
# margin and at 1M it was smaller than the tool schemas cost, so the estimate
# said "fits" while the provider refused the request.
CONTEXT_SAFETY_RATIO = 0.05
CONTEXT_SAFETY_MIN_TOKENS = 80_000
CONTEXT_SAFETY_MAX_RATIO = 0.15

DEFAULT_RESERVE_TOKENS = 16_384
DEFAULT_KEEP_RECENT_TOKENS = 20_000
IMAGE_TOKEN_ESTIMATE = 1_600
TOOL_RESULT_MAX_CHARS = 2_000

CLEAR_KEEP_TOKENS = 40_000
CLEAR_MIN_TOKENS = 20_000
CLEARED_TOOL_RESULT = "[Old tool result content cleared. Run the tool again if you need it.]"

# Tools whose output can be fetched again, so an old copy is safe to clear.
CLEARABLE_TOOLS = frozenset({
    "read_file",
    "bash",
    "grep",
    "glob",
    "web_fetch",
    "search_web",
    "search_x",
    "process_logs",
    "mcp_tool_search",
    "list_directory",
    "find_files",
})

CHARS_PER_TOKEN = 4


def _get(msg: Any, key: str, default: Any = None) -> Any:
    """Read a field from a dict message or a ChatMessage-like object."""
    if isinstance(msg, dict):
        return msg.get(key, default)
    return getattr(msg, key, default)


def _set(msg: Any, key: str, value: Any) -> Any:
    """Copy a message with one field replaced, keeping its type."""
    if isinstance(msg, dict):
        out = dict(msg)
        out[key] = value
        return out
    clone = copy_message(msg)
    setattr(clone, key, value)
    return clone


def copy_message(msg: Any) -> Any:
    """Shallow copy that keeps dict/dataclass identity."""
    if isinstance(msg, dict):
        return dict(msg)
    try:
        from dataclasses import replace

        return replace(msg)
    except Exception:
        return msg


def message_role(msg: Any) -> Optional[str]:
    return _get(msg, "role")


def message_text(msg: Any) -> str:
    """Text content of a message, flattened to a string."""
    content = _get(msg, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def _attachment_count(msg: Any) -> int:
    images = _get(msg, "images") or []
    videos = _get(msg, "videos") or []
    try:
        return len(images) + len(videos)
    except TypeError:
        return 0


def _tool_call_chars(msg: Any) -> int:
    calls = _get(msg, "tool_calls")
    if not calls:
        return 0
    try:
        total = 0
        for call in calls:
            if isinstance(call, dict):
                fn = call.get("function") if isinstance(call.get("function"), dict) else call
                total += len(str(fn.get("name", ""))) + len(str(fn.get("arguments", "")))
            else:
                total += len(str(call))
        return total
    except Exception:
        return 0


def estimate_message_tokens(msg: Any) -> int:
    """Tokens one message costs, at 4 characters a token plus attachments."""
    chars = len(message_text(msg)) + _tool_call_chars(msg)
    return (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN + _attachment_count(msg) * IMAGE_TOKEN_ESTIMATE


def estimate_messages_tokens(messages: Iterable[Any]) -> int:
    return sum(estimate_message_tokens(m) for m in messages)


def estimate_tool_schema_tokens(tools: Any) -> int:
    """Tokens the tool definitions cost on every request.

    Accepts a name -> spec mapping or a list of specs; reads ``description`` and
    ``parameters``/``inputSchema`` so MCP schemas are counted instead of being
    left out of the estimate entirely.
    """
    if not tools:
        return 0
    items: Iterable[Tuple[str, Any]]
    if isinstance(tools, dict):
        items = tools.items()
    else:
        items = ((str(getattr(t, "name", "") or ""), t) for t in tools)

    chars = 0
    for name, spec in items:
        chars += len(str(name or ""))
        if isinstance(spec, dict):
            desc = spec.get("description")
            schema = spec.get("parameters", spec.get("inputSchema"))
        else:
            desc = getattr(spec, "description", None)
            schema = getattr(spec, "parameters", getattr(spec, "inputSchema", None))
        if isinstance(desc, str):
            chars += len(desc)
        if schema is not None:
            try:
                import json

                chars += len(json.dumps(schema, default=str))
            except Exception:
                chars += len(str(schema))
    return (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def calibration_ratio(measured_prompt_tokens: int, estimated_tokens: int) -> float:
    """How far the local estimate was from the provider's own count.

    Clamped to 1..2: the provider counting more than we estimated is the error
    worth correcting, a count below our estimate is not proof the estimate is
    high, and a runaway ratio would compact on every turn.
    """
    if measured_prompt_tokens <= 0 or estimated_tokens <= 0:
        return 1.0
    ratio = measured_prompt_tokens / estimated_tokens
    if ratio != ratio or ratio in (float("inf"), float("-inf")):
        return 1.0
    return min(2.0, max(1.0, ratio))


def _reserve_for(window: int, reserve_tokens: int) -> int:
    """Reserve the ported default, but never more than an eighth of the window.

    A flat 16,384 is over half a 32K window, which made the 32k dropdown compact
    at a third full. Big windows keep the ported value untouched.
    """
    return max(1_024, min(int(reserve_tokens), window // 8))


def compaction_trigger_tokens(
    context_window: int,
    reserve_tokens: int = DEFAULT_RESERVE_TOKENS,
) -> int:
    """Estimated size above which the conversation no longer safely fits."""
    window = max(1, int(context_window))
    ratio_margin = int(window * CONTEXT_SAFETY_RATIO)
    absolute_margin = min(CONTEXT_SAFETY_MIN_TOKENS, int(window * CONTEXT_SAFETY_MAX_RATIO))
    margin = max(ratio_margin, absolute_margin)
    return max(1_000, window - _reserve_for(window, reserve_tokens) - margin)


# Share of the compaction trigger the conversation history may occupy. The rest
# is headroom for the new user message and the tool output it produces.
HISTORY_BUDGET_RATIO = 0.75


def history_budget_tokens(context_window: int) -> int:
    """How many tokens of history a window may carry into one request."""
    return max(1_000, int(compaction_trigger_tokens(context_window) * HISTORY_BUDGET_RATIO))


# Share of the compaction trigger the kept tail may use after a compaction.
COMPACT_TAIL_RATIO = 0.25


def compaction_tail_start(messages: Sequence[Any], max_messages: int, budget_tokens: int) -> int:
    """Index where the tail kept by compaction starts.

    The tail is the newest messages within both *max_messages* and
    *budget_tokens*. Counting messages alone kept 30 large file reads, so every
    compaction ended over the window and the next tool call compacted again.
    The newest message is always kept.
    """
    start = len(messages)
    total = 0
    while start > 0 and len(messages) - start < max_messages:
        cost = estimate_message_tokens(messages[start - 1])
        if start < len(messages) and total + cost > budget_tokens:
            break
        total += cost
        start -= 1
    return start


def select_restore_window(
    messages: List[Any],
    budget_tokens: int,
    max_messages: int = 2_000,
) -> Tuple[List[Any], int]:
    """The newest messages that fit *budget_tokens*, and how many were left out.

    Restore used to take a flat 25 messages, so a 550K-token conversation came
    back as 7K and looked like the context had been wiped. The newest message is
    always kept, even alone and oversized: it is what the user just said.
    """
    items = list(messages)
    if not items:
        return [], 0
    kept: List[Any] = []
    total = 0
    for msg in reversed(items):
        if len(kept) >= max_messages:
            break
        cost = estimate_message_tokens(msg)
        if kept and total + cost > budget_tokens:
            break
        kept.append(msg)
        total += cost
    kept.reverse()
    return kept, len(items) - len(kept)


def should_compact(
    used_tokens: int,
    context_window: int,
    reserve_tokens: int = DEFAULT_RESERVE_TOKENS,
) -> bool:
    return int(used_tokens) > compaction_trigger_tokens(context_window, reserve_tokens)


SUMMARY_INTRO = "This session is being continued from a previous conversation"
SUMMARY_TRAILER = "Continue the conversation from where it left off"
RECOVERY_NOTE_PREFIX = "[Context Recovery:"

SUMMARY_SYSTEM_PROMPT = (
    "You are a context summarization assistant.\n\n"
    "Do not continue the conversation. Do not answer any questions from the "
    "conversation. Only output a structured checkpoint summary that another "
    "coding agent can use to continue the work."
)

SUMMARY_PROMPT = (
    "The messages above are a conversation to summarize. Create a structured "
    "context checkpoint summary that another LLM will use to continue the work.\n\n"
    "Use this exact format:\n"
    "## Goal\n[What the user is trying to accomplish]\n\n"
    "## Constraints & Preferences\n- [Requirements, preferences, or constraints]\n"
    "- [(none) if none were mentioned]\n\n"
    "## Progress\n### Done\n- [x] [Completed work]\n\n"
    "### In Progress\n- [ ] [Current work]\n\n"
    "### Blocked\n- [Any active blockers]\n\n"
    "## Key Decisions\n- **[Decision]**: [Rationale]\n\n"
    "## Next Steps\n1. [The next action to take]\n\n"
    "## Critical Context\n- [Important details needed to continue]\n"
    "- [(none) if not applicable]\n\n"
    "Keep it concise, but preserve exact file paths, function names, and error messages."
)

SUMMARY_UPDATE_PROMPT = (
    "The messages above are new conversation messages to incorporate into the "
    "existing summary provided below.\n\n"
    "Update the existing structured summary with new information. Rules:\n"
    "- Preserve still-relevant information from the previous summary\n"
    "- Add new progress, decisions, and critical context\n"
    "- Move completed items from \"In Progress\" to \"Done\" when appropriate\n"
    "- Update \"Next Steps\" based on the current state\n"
    "- Preserve exact file paths, function names, and error messages\n\n"
    "Use the exact same section structure as the existing summary format."
)

SUMMARY_SPLIT_NOTE = (
    "The retained messages after this summary continue the last request, so the "
    "summary must explain what that request was and what state it reached."
)


def is_summary_message(msg: Any) -> bool:
    """True when this message is a compaction summary, not real conversation."""
    return message_text(msg).lstrip().startswith(SUMMARY_INTRO)


def get_summary_text(msg: Any) -> Optional[str]:
    """The summary body of a compaction message, or None if it is not one."""
    text = message_text(msg)
    if not text.lstrip().startswith(SUMMARY_INTRO):
        return None
    body = text.split("\n\n", 1)[1] if "\n\n" in text else ""
    if SUMMARY_TRAILER in body:
        body = body.split(SUMMARY_TRAILER, 1)[0]
    body = body.strip()
    # The "[Context Recovery: N messages...]" note is addressed to whoever reads
    # this message, not part of the summary. Carrying it forward made every later
    # summary open with a stale message count.
    if body.startswith(RECOVERY_NOTE_PREFIX):
        end = body.find("]")
        if end != -1:
            body = body[end + 1:].strip()
    return body or None


# The Memory & Context dropdown. 32K was too small to work in and 200K sat too
# close to 128K to be worth a choice, so both are gone.
CONTEXT_WINDOW_OPTIONS = (128_000, 400_000, 1_000_000)

# Used until the user picks something, and when the saved value is unreadable.
DEFAULT_CONTEXT_WINDOW = 400_000


def snap_context_window(tokens: Optional[int]) -> Optional[int]:
    """Map any stored window onto the dropdown's options.

    Rounds DOWN to the nearest option, so a stale setting can never raise the
    cap and the cost per request with it. Anything below the smallest option
    becomes that option.
    """
    if not tokens:
        return None
    chosen = CONTEXT_WINDOW_OPTIONS[0]
    for option in CONTEXT_WINDOW_OPTIONS:
        if tokens >= option:
            chosen = option
    return chosen


def head_tail(text: str, limit: int) -> str:
    """Keep the start and the end of a long text, dropping the middle.

    A summary prompt needs where the session began and where it got to. Cutting
    from the end alone kept only the oldest turns and lost the state the
    "Next Steps" section has to describe.
    """
    body = text or ""
    cap = max(0, int(limit))
    if len(body) <= cap:
        return body
    if cap < 200:
        return body[:cap]
    head = cap * 2 // 3
    tail = cap - head
    dropped = len(body) - cap
    return (
        f"{body[:head]}\n\n[... {dropped:,} characters omitted from the middle ...]\n\n"
        f"{body[-tail:]}"
    )


def parse_context_window_setting(value: Any) -> Optional[int]:
    """The Memory & Context dropdown as a token count.

    Accepts the stored strings ("128k", "400k", "1m", plus the retired "32k" and
    "200k" an older build may still hold), plain numbers, and a real int.
    Returns None for anything unrecognised, so the caller falls back to the
    model's own window instead of guessing.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        return int(value) if value > 0 else None

    text = str(value).strip().lower().replace("_", "").replace(",", "")
    # "1M tokens" only parses if the unit word goes first.
    if text.endswith("tokens"):
        text = text[: -len("tokens")].strip()
    if not text:
        return None
    multiplier = 1
    if text.endswith("k"):
        multiplier, text = 1_000, text[:-1]
    elif text.endswith("m"):
        multiplier, text = 1_000_000, text[:-1]
    try:
        number = float(text)
    except ValueError:
        return None
    if number <= 0:
        return None
    return int(number * multiplier)


def find_cut_point(
    messages: Sequence[Any],
    start_index: int = 0,
    keep_recent_tokens: int = DEFAULT_KEEP_RECENT_TOKENS,
) -> Tuple[int, int, bool]:
    """Where to cut so the newest ``keep_recent_tokens`` stay verbatim.

    Returns (first_kept_index, turn_start_index, is_split_turn). The cut never
    lands on a tool message, so no tool-result block is orphaned; when it lands
    mid-turn, ``turn_start_index`` is the user message that turn began with.
    """
    n = len(messages)
    start = max(0, min(int(start_index), n))
    cut_points = [i for i in range(start, n) if message_role(messages[i]) != "tool"]
    if not cut_points:
        return start, -1, False

    accumulated = 0
    cut_index = cut_points[0]
    for i in range(n - 1, start - 1, -1):
        accumulated += estimate_message_tokens(messages[i])
        if accumulated >= keep_recent_tokens:
            cut_index = next((c for c in cut_points if c >= i), cut_points[-1])
            break

    is_user = message_role(messages[cut_index]) == "user"
    turn_start = -1 if is_user else _find_turn_start(messages, cut_index, start)
    return cut_index, turn_start, (not is_user and turn_start != -1)


def _find_turn_start(messages: Sequence[Any], entry_index: int, start_index: int) -> int:
    for i in range(entry_index, start_index - 1, -1):
        if message_role(messages[i]) == "user":
            return i
    return -1


def tool_names_by_call_id(messages: Iterable[Any]) -> Dict[str, str]:
    """Map tool_call_id -> tool name, read from the assistant messages."""
    names: Dict[str, str] = {}
    for msg in messages:
        calls = _get(msg, "tool_calls")
        if not calls:
            continue
        for call in calls:
            if not isinstance(call, dict):
                continue
            call_id = call.get("id")
            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
            if call_id and isinstance(fn, dict):
                names[str(call_id)] = str(fn.get("name") or "")
    return names


def _is_clearable(name: Optional[str]) -> bool:
    if not name:
        return False
    return name in CLEARABLE_TOOLS or name.startswith("mcp_")


def _is_cleared(msg: Any) -> bool:
    return message_text(msg).strip() == CLEARED_TOOL_RESULT


def clear_old_tool_results(
    messages: Sequence[Any],
    keep_tokens: int = CLEAR_KEEP_TOKENS,
    min_clear_tokens: int = CLEAR_MIN_TOKENS,
) -> Optional[List[Any]]:
    """Replace old, re-fetchable tool results with a short note.

    Walks back from the newest result keeping ``keep_tokens`` of it whole. Older
    ones are cleared. Returns None unless clearing frees at least
    ``min_clear_tokens``, because every clear changes the start of the history
    and costs one prompt-cache miss.
    """
    names = tool_names_by_call_id(messages)
    order = list(range(len(messages)))
    kept = 0
    freed = 0
    clear: set = set()

    for i in reversed(order):
        msg = messages[i]
        if message_role(msg) != "tool":
            continue
        call_id = str(_get(msg, "tool_call_id") or "")
        if not _is_clearable(names.get(call_id)) or _is_cleared(msg):
            continue
        tokens = estimate_message_tokens(msg)
        if kept == 0 or kept + tokens <= keep_tokens:
            kept += tokens
        else:
            clear.add(i)
            freed += tokens

    # Nothing clearable, or too little to be worth a prompt-cache miss.
    if not clear or freed < min_clear_tokens:
        return None

    out: List[Any] = []
    for i, msg in enumerate(messages):
        out.append(_set(msg, "content", CLEARED_TOOL_RESULT) if i in clear else msg)
    return out


def shrink_tool_results_to_fit(
    messages: Sequence[Any],
    target_tokens: int,
    keep_recent_tokens: int = DEFAULT_KEEP_RECENT_TOKENS,
    max_chars: int = TOOL_RESULT_MAX_CHARS,
) -> Optional[List[Any]]:
    """Shorten older tool results, oldest first, until the estimate fits.

    Runs between the tool steps of one turn, where full compaction cannot.
    Returns None when nothing had to change.
    """
    total = estimate_messages_tokens(messages)
    if total <= target_tokens:
        return None

    protected_from = len(messages)
    recent = 0
    while protected_from > 0 and recent < keep_recent_tokens:
        protected_from -= 1
        recent += estimate_message_tokens(messages[protected_from])

    result: List[Any] = list(messages)
    changed = False
    order = list(range(protected_from)) + list(range(protected_from, max(0, len(messages) - 1)))
    for index in order:
        if total <= target_tokens:
            break
        shortened = _shorten_tool_message(result[index], max_chars)
        if shortened is None:
            continue
        new_msg, saved = shortened
        result[index] = new_msg
        total -= saved
        changed = True
    return result if changed else None


def force_fit_messages(
    messages: Sequence[Any],
    target_tokens: int,
    max_chars: int = TOOL_RESULT_MAX_CHARS,
) -> Optional[List[Any]]:
    """Last resort: clear every old result, then shorten every result.

    Used when compaction could not shrink enough on its own; retrying the same
    bytes only produced the provider's error a second time.
    """
    current: List[Any] = list(messages)
    changed = False

    cleared = clear_old_tool_results(current, keep_tokens=0, min_clear_tokens=0)
    if cleared is not None:
        current = cleared
        changed = True

    total = estimate_messages_tokens(current)
    if total <= target_tokens:
        return current if changed else None

    result = list(current)
    # Oldest first, matching shrink_tool_results_to_fit: the freshest output is
    # the one the agent is still working from.
    for index in range(len(result)):
        if total <= target_tokens:
            break
        shortened = _shorten_tool_message(result[index], max_chars)
        if shortened is None:
            continue
        new_msg, saved = shortened
        result[index] = new_msg
        total -= saved
        changed = True
    return result if changed else None


def _shorten_tool_message(msg: Any, max_chars: int) -> Optional[Tuple[Any, int]]:
    """Truncate one tool result to ``max_chars``; None when it already fits."""
    if message_role(msg) != "tool":
        return None
    text = message_text(msg)
    if len(text) <= max_chars:
        return None
    before = estimate_message_tokens(msg)
    cut = len(text) - max_chars
    shortened = f"{text[:max_chars]}\n\n[... {cut} more characters removed to fit the context window. Run the tool again if you need the full output.]"
    new_msg = _set(msg, "content", shortened)
    return new_msg, before - estimate_message_tokens(new_msg)
