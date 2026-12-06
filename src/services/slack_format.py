"""
slack_format.py - turn the monitor's Telegram HTML into Slack mrkdwn.

The monitor renders answers once, with telegram_format (balanced <b>, <i>,
<s>, <code>, <pre>, <a> and &amp;/&lt;/&gt; entities). Slack escapes text
with the same three entities, so only the tags change here. Plain text gets
the same escaping, because Slack reads a bare < as the start of a link or a
mention.
"""

from __future__ import annotations

import html
import re

_PRE_RE = re.compile(r"<pre>(.*?)</pre>", re.DOTALL)
_CODE_RE = re.compile(r"<code>(.*?)</code>", re.DOTALL)
_LINK_RE = re.compile(r'<a href="([^"]*)">(.*?)</a>', re.DOTALL)
_TAG_RE = re.compile(r"</?(?:b|strong|i|em|s|strike|del|u|ins|blockquote|span|tg-spoiler)\b[^>]*>")
_WRAP = {"b": "*", "strong": "*", "i": "_", "em": "_", "s": "~", "strike": "~", "del": "~"}

# Slack's own limit is 4,000 characters for text; a little under it.
MAX_SLACK_TEXT = 3900


def escape(text: str) -> str:
    """Plain text made safe for Slack: only &, < and > are special."""
    return (str(text or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def to_mrkdwn(telegram_html: str) -> str:
    """Telegram HTML -> Slack mrkdwn. Unknown tags are dropped, text kept.

    Code keeps its entities, so Slack shows a < inside it literally.
    """
    s = str(telegram_html or "")
    held: list[str] = []

    def hold(value: str) -> str:
        held.append(value)
        return f"\x00{len(held) - 1}\x00"

    s = _PRE_RE.sub(lambda m: hold("```" + m.group(1).strip("\n") + "```"), s)
    s = _CODE_RE.sub(lambda m: hold("`" + m.group(1) + "`"), s)

    def link(m: "re.Match[str]") -> str:
        url = html.unescape(m.group(1)).replace("|", "%7C").replace(">", "%3E")
        label = re.sub(r"<[^>]+>", "", m.group(2)).replace("|", "/")
        return hold(f"<{url}|{label}>" if label and label != url else f"<{url}>")

    s = _LINK_RE.sub(link, s)

    def tag(m: "re.Match[str]") -> str:
        name = re.match(r"</?([a-z-]+)", m.group(0)).group(1)  # type: ignore[union-attr]
        return _WRAP.get(name, "")

    s = _TAG_RE.sub(tag, s)
    s = re.sub(r"<[^>]+>", "", s)          # anything else telegram_format never makes
    s = re.sub(r"\x00(\d+)\x00", lambda m: held[int(m.group(1))], s)
    return s


def from_slack_text(text: str) -> str:
    """A message as the user typed it: links and entities undone.

    Slack sends "<https://x|x>" for a pasted link and escapes &, <, >. A
    prompt must reach the agent as typed, so both are reversed. Mentions
    (<@U123>) become a plain @id.
    """
    s = str(text or "")
    s = re.sub(r"<(https?://[^|>]+)\|[^>]*>", r"\1", s)
    s = re.sub(r"<(https?://[^>]+)>", r"\1", s)
    s = re.sub(r"<mailto:([^|>]+)(?:\|[^>]*)?>", r"\1", s)
    s = re.sub(r"<@([A-Z0-9]+)(?:\|[^>]*)?>", r"@\1", s)
    s = re.sub(r"<#([A-Z0-9]+)\|([^>]*)>", r"#\2", s)
    s = re.sub(r"<!([a-z]+)(?:\|[^>]*)?>", r"@\1", s)
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
