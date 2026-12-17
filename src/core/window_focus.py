"""Which window a second launch should raise.

Kept out of main.py's bootstrap block so the rule can be tested without a GUI.
Two real failures shaped it:

* closeEvent hides the window before its 2-8s shutdown, so a click during that
  window found no VISIBLE window and exited silently.
* a running instance owned one VISIBLE window with an EMPTY title, and the old
  rule required a title, so that case also exited silently.

So: rank, do not filter. Visible beats hidden, a title beats no title, and any
window of the right process is better than none.
"""

from __future__ import annotations

from typing import Iterable, Optional, Tuple


def score_window(visible: bool, has_title: bool) -> int:
    """3 = visible and titled, 2 = visible, 1 = titled, 0 = neither."""
    return (2 if visible else 0) + (1 if has_title else 0)


def best_window(candidates: Iterable[Tuple[object, bool, bool]]) -> Optional[object]:
    """Pick the handle to raise from (handle, visible, has_title) triples.

    Ties keep the first seen, which is the order Windows enumerated them.
    """
    best_handle: Optional[object] = None
    best_score = -1
    for handle, visible, has_title in candidates:
        score = score_window(visible, has_title)
        if score > best_score:
            best_score = score
            best_handle = handle
    return best_handle
