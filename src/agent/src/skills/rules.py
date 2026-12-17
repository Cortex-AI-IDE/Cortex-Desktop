"""
rules.py, Rules System for Cortex IDE

Implements the Rules architecture documented in Doc/cortex_skill_rules_agents.md:
- RulesManager: load, list, activate persistent behavior rules
- AGENTS.md parser (global behavioral directives)
- .cortex/agent/ per-project rules
- Priority-based rule sorting for system prompt injection
"""

from __future__ import annotations

import os
import glob
import fnmatch
import logging
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

# Data Models


@dataclass
class Rule:
    """A persistent behavioral directive for the AI agent."""
    name: str
    description: str
    content: str
    scope: str = "global"  # 'global' | 'project'
    priority: int = 0  # Higher = more important
    tags: List[str] = field(default_factory=list)
    enabled: bool = True
    file_path: str = ""
    source: str = "AGENTS.md"
    # Cursor writes `globs:`, Claude Code writes `paths:`; both mean the same.
    globs: List[str] = field(default_factory=list)
    always_apply: bool = False

    def is_active_for(
        self,
        active_files: Optional[Sequence[str]] = None,
        user_message: str = "",
    ) -> bool:
        """Always, by file glob, or by @mention - Cursor and Claude's model.

        A rule with no globs stays always-active, so every rule written before
        this existed keeps working unchanged.
        """
        if not self.enabled:
            return False
        if user_message and f"@{self.name}" in user_message:
            return True
        if self.always_apply:
            return True
        if not self.globs:
            return True
        return any(_matches_any(path, self.globs) for path in (active_files or []))

    def to_prompt_block(self) -> str:
        """Generate the prompt injection block for this rule."""
        return (
            f"<rule name=\"{self.name}\" priority=\"{self.priority}\">\n"
            f"{self.content}\n"
            f"</rule>\n"
        )


def _matches_any(path: str, patterns: Sequence[str]) -> bool:
    """Glob match that understands `**` and Windows separators.

    `*.md` matches at any depth, the way Cursor describes "any single file name
    segment"; `src/**/*.py` matches nested files under src/.
    """
    normalized = str(path).replace("\\", "/")
    candidate = PurePosixPath(normalized)
    for pattern in patterns:
        if not pattern:
            continue
        try:
            if candidate.full_match(pattern):
                return True
        except (AttributeError, ValueError):
            # silent-ok: older Python without full_match falls through below
            pass
        if candidate.name and fnmatch.fnmatch(candidate.name, pattern):
            return True
    return False


# AGENTS.md Parser


def parse_agents_md(file_path: str) -> List[Rule]:
    """
    Parse an AGENTS.md file and extract rules.

    Expected format: standard markdown with sections and optional frontmatter.
    Each top-level section can be a rule.
    ---
    name: section-title
    priority: 10
    ---
    Content here...
    """
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
    except (FileNotFoundError, PermissionError, OSError) as e:
        logger.warning(f"Cannot read rules file {file_path}: {e}")
        return []

    rules: List[Rule] = []
# Split on markers to find frontmatter sections
    parts = content.split('---')
    i = 0
    while i < len(parts) - 1:
        # Check if this part has frontmatter
        raw_frontmatter = parts[i + 0].strip() if i == 0 else parts[i].strip()
        raw_body = parts[i + 1].strip() if i + 1 < len(parts) else ""

        # Try to parse as frontmatter
        rule_data = _parse_frontmatter_block(raw_frontmatter)
        if rule_data:
            name = rule_data.get('name', f'rule-{len(rules)}')
            rules.append(Rule(
                name=name,
                description=rule_data.get('description', rule_data.get('desc', '')),
                content=raw_body or rule_data.get('content', ''),
                scope=rule_data.get('scope', determine_scope(file_path)),
                priority=int(rule_data.get('priority', 0)),
                tags=rule_data.get('tags', []),
                enabled=rule_data.get('enabled', True),
                file_path=file_path,
                globs=_parse_globs(rule_data),
                always_apply=bool(rule_data.get(
                    'alwaysApply', rule_data.get('always_apply', False))),
            ))
        i += 1

    # If no frontmatter sections found, treat whole file as a single rule
    if not rules and content.strip():
        rules.append(Rule(
            name=os.path.splitext(os.path.basename(file_path))[0],
            description=f"Rules from {os.path.basename(file_path)}",
            content=content.strip(),
            scope=determine_scope(file_path),
            file_path=file_path,
        ))

    return rules


def _parse_frontmatter_block(text: str) -> Optional[Dict[str, Any]]:
    """Parse a single frontmatter block (key: value pairs)."""
    if not text.strip():
        return None
    result: Dict[str, Any] = {}
    for line in text.split('\n'):
        line = line.strip()
        if ':' not in line:
            continue
        key, _, val = line.partition(':')
        key = key.strip()
        val = val.strip()

        if val.startswith('[') and val.endswith(']'):
            val = [v.strip().strip("'\"") for v in val[1:-1].split(',') if v.strip()]
        elif val.lower() in ('true', 'yes'):
            val = True
        elif val.lower() in ('false', 'no'):
            val = False

        result[key] = val
    return result if result else None


def _parse_globs(rule_data: Dict[str, Any]) -> List[str]:
    """Read `globs:` (Cursor) or `paths:` (Claude) as a list of patterns."""
    raw = rule_data.get('globs', rule_data.get('paths', []))
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(',') if part.strip()]
    if isinstance(raw, (list, tuple)):
        return [str(part).strip() for part in raw if str(part).strip()]
    return []


def determine_scope(file_path: str) -> str:
    """Determine rule scope based on file path location."""
    norm = os.path.normpath(file_path).lower()
    cortex_rules_dir = os.path.join('.cortex', 'rules').lower()
    if norm.endswith('agents.md'):
        return 'global'
    if cortex_rules_dir in norm:
        return 'project'
    return 'global'


# RulesManager


class RulesManager:
    """
    Manages persistent behavioral rules for AI agents.

    Responsibilities:
    - Load from global ~/.cortex/AGENTS.md
    - Load from project .cortex/agent/*.md
    - Sort by priority for prompt injection
    - Enable/disable individual rules
    """

    def __init__(self, project_root: Optional[str] = None):
        self.project_root: Optional[str] = project_root
        self._rules: Dict[str, Rule] = {}
        self._load_rules()

    # Public API

    def list_rules(self) -> List[Rule]:
        """Return all loaded rules, sorted by priority descending."""
        return sorted(self._rules.values(), key=lambda r: r.priority, reverse=True)

    def toggle_rule(self, name: str) -> bool:
        """Toggle a rule on/off. Returns new state (True=enabled)."""
        rule = self._rules.get(name)
        if not rule:
            return False
        rule.enabled = not rule.enabled
        return rule.enabled

    def enabled_rules(self) -> List[Rule]:
        """Return enabled rules sorted by priority."""
        return sorted(
            [r for r in self._rules.values() if r.enabled],
            key=lambda r: r.priority,
            reverse=True,
        )

    def get_system_prompt_injection(
        self,
        active_files: Optional[Sequence[str]] = None,
        user_message: str = "",
    ) -> str:
        """
        Generate system prompt block from the rules that apply right now.

        Passing active_files filters by glob (and by @mention); passing nothing
        keeps the old behaviour of injecting every enabled rule, so callers that
        have no context are unaffected.
        """
        enabled = self.enabled_rules()
        if active_files is not None:
            enabled = [r for r in enabled if r.is_active_for(active_files, user_message)]
        if not enabled:
            return ""

        parts = [
            "## Behavioral Rules\n",
            "The following rules define persistent behavior that MUST be followed:\n",
        ]
        for rule in enabled:
            parts.append(rule.to_prompt_block())
            parts.append("\n")
        return "".join(parts)

    def reload(self) -> int:
        """Reload all rules from disk. Returns count loaded."""
        self._rules.clear()
        self._load_rules()
        return len(self._rules)

    def load_agents_file(self, file_path: str) -> int:
        """Load rules from an AGENTS.md file. Returns count loaded."""
        rules = parse_agents_md(file_path)
        for rule in rules:
            self._rules[rule.name] = rule
        return len(rules)

    def load_rules_directory(self, directory: str) -> int:
        """Load all .md rule files from a directory. Returns count loaded."""
        count = 0
        pattern = os.path.join(directory, '**', '*.md')
        for f_path in glob.glob(pattern, recursive=True):
            count += self.load_agents_file(f_path)
        return count

    def rule_count(self) -> int:
        return len(self._rules)

    # Internal

    def _load_rules(self) -> None:
        """Load rules from standard locations."""
        # 1. Global AGENTS.md (~/.cortex/AGENTS.md)
        global_agents = os.path.join(os.path.expanduser('~'), '.cortex', 'AGENTS.md')
        if os.path.isfile(global_agents):
            self.load_agents_file(global_agents)
            logger.info(f"Loaded global rules from {global_agents}")

        # 2. Project-level .cortex/rules/ directory
        if self.project_root:
            cortex_rules_dir = os.path.join(self.project_root, '.cortex', 'rules')
            if os.path.isdir(cortex_rules_dir):
                self.load_rules_directory(cortex_rules_dir)
                logger.info(f"Loaded project rules from {cortex_rules_dir}")

            # 3. Project .cortex/AGENTS.md
            project_agents = os.path.join(self.project_root, '.cortex', 'AGENTS.md')
            if os.path.isfile(project_agents):
                self.load_agents_file(project_agents)

            # 4. Project AGENTS.md in root
            root_agents = os.path.join(self.project_root, 'AGENTS.md')
            if os.path.isfile(root_agents):
                self.load_agents_file(root_agents)

        logger.info(f"Loaded {len(self._rules)} rules")


# Module-level singleton

_rules_manager: Optional[RulesManager] = None
# The open project, set by the agent bridge when a project is opened. Same
# bug as the skills singleton: the manager took the project only on first
# construction, which happened before any project was known, so a project's
# AGENTS.md and .cortex/rules/ were never read.
_rules_project_root: Optional[str] = None


def set_rules_project_root(project_root: Optional[str]) -> None:
    """Tell the rules system which project is open (reloads on a change)."""
    global _rules_project_root
    _rules_project_root = project_root
    rm = _rules_manager
    if rm is not None and rm.project_root != project_root:
        rm.project_root = project_root
        rm.reload()


def get_rules_manager(project_root: Optional[str] = None) -> RulesManager:
    """Get or create the global RulesManager singleton."""
    global _rules_manager
    if _rules_manager is None:
        _rules_manager = RulesManager(project_root=_rules_project_root or project_root)
    return _rules_manager


def reset_rules_manager() -> None:
    """Reset the singleton (for testing)."""
    global _rules_manager
    _rules_manager = None
