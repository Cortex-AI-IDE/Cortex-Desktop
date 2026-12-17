"""Auto-compact kill switch.

The rest of the ported Claude Code compactor is gone: thresholds and the
trigger now live in ``src/ai/context_budget.py`` and ``src/ai/agent_bridge.py``.
Only the DISABLE_COMPACT escape hatch is still read, by the after-reply
pressure check.
"""

import os


def _env_truthy(value) -> bool:
    if value is None:
        return False
    return str(value).lower() in ('true', '1', 'yes')


def isAutoCompactEnabled() -> bool:
    if _env_truthy(os.environ.get('DISABLE_COMPACT')):
        return False
    # Keeps manual compaction available while auto-compact is off.
    if _env_truthy(os.environ.get('DISABLE_AUTO_COMPACT')):
        return False
    return True
