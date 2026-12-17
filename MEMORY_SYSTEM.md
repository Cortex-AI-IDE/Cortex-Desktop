# Cortex memory system

How Cortex remembers things between sessions, what it loads on every request,
and what changed on 2026-12-17.

This document describes the system as it is now. The numbers in it were measured
on this machine, not estimated.

---

## 1. Two systems, deliberately separate

Cortex follows the Claude Code model: two different kinds of memory, written by
two different authors.

| | Instructions | Auto memory |
|---|---|---|
| Who writes it | You (or the agent, on request) | The agent |
| What it holds | Rules, conventions, "always do X" | Learnings, decisions, corrections |
| Where it lives | `CLAUDE.md` / `AGENTS.md` / skills | `.cortex/memory/` |
| Loaded | Every session | Index every request, bodies on demand |

The point of the split: instructions are stable and hand-curated. Memories
accumulate on their own and must not be allowed to bloat every request.

---

## 2. Where everything lives

```
<project>/.cortex/memory/
├── MEMORY.md                    index: one line per memory        (loaded)
├── session_summary.md           what the last session did        (loaded)
├── use-edit-tool-not-bash.md    one memory                        (on demand)
├── theme-switch-freeze-*.md     one memory                        (on demand)
├── ...                          41 memories in total
├── checkpoint_1797521738.md     compaction artifact               (not loaded)
├── checkpoint_1797521355.md     compaction artifact               (not loaded)
├── checkpoint_1797520247.md     compaction artifact               (not loaded)
├── chat_2026-12-17_1907_*.md    per-session chat log              (not loaded)
└── ...                          4 chat logs
```

Current counts on this machine:

| Kind | Count |
|---|---|
| Memories | 41 |
| Compaction checkpoints | 3 |
| Chat logs | 4 |
| Index | 1 |
| Session summary | 1 |

---

## 3. The five file kinds

### 3.1 `MEMORY.md` — the index

A table of contents, nothing else. One line per memory:

```markdown
- [Use Edit, not Bash, for file changes](use-edit-tool-not-bash.md) — owner's standing instruction: Edit/Write for edits, never heredocs or sed
- [Edit tool rewrites CRLF](edit-tool-rewrites-crlf.md) — Edit/Write flip files to CRLF; check `git diff --stat` after every edit
```

Rules:

- Loaded on **every request**, capped at the first **200 lines or 25 KB**,
  whichever comes first.
- When the cap truncates it, a warning is logged and the agent is expected to
  move detail into topic files.
- The agent maintains it. No automatic writer touches it.

### 3.2 `session_summary.md` — what the last session did

Written by the app when a session ends or compacts, replaced in place (never
appended). Structure:

```markdown
---
name: Session Summary 2026-12-17 19:36
description: Latest session summary, replaced on every save
type: project
---

_Last updated: 2026-12-17 19:36_

## Conversation Summary
### Goal
### Constraints & Preferences
### Progress
#### Done / #### In Progress / #### Blocked
### Key Decisions
### Next Steps
```

- Loaded on **every request**, capped at **8 KB**.
- This is the continuity note. It is not a memory, but it is the thing that stops
  the agent asking "what were we doing?" after a restart.

### 3.3 A memory file — one fact per file

```markdown
---
name: use-edit-tool-not-bash
description: "Owner wants file changes made with Edit/Write, never Bash heredocs or sed"
metadata:
  node_type: memory
  type: feedback
  originSessionId: 2b7e3532-3858-472d-8823-17e63c17c754
  modified: 2026-08-26T11:20:53.089Z
---

Owner's standing instruction: use Edit/Write for file changes, never heredocs or
sed, even when the mode prefers Bash. Heredocs corrupted sidebar.py on 2026-08-26.
```

The `type` field is one of four values, and it decides how the memory is used:

| type | What belongs there |
|---|---|
| `user` | Your role, expertise, working preferences |
| `feedback` | Corrections you gave, approaches you confirmed |
| `project` | Ongoing work, decisions, deadlines not derivable from code |
| `reference` | Where to find things outside the project |

- Only the **3 newest** memories are loaded per request.
- The other 38 are reachable through the index plus the `Read` tool.
- `metadata.modified` records when the fact was written, so its age is knowable.

### 3.4 `checkpoint_<ts>.md` — the compaction artifact

Written by `_create_context_checkpoint` when the conversation is compacted.
Captures the state needed to continue:

```markdown
---
name: Context Checkpoint 2026-12-17 19:36
description: Auto-saved conversation state before context compaction
type: project
---

**Current Task:** <newest user message, 500 chars>
**Todo Progress:** [x] done / [~] in progress / [ ] pending
**Files Read:** <last 10, de-duplicated>
**Files Modified (DO NOT re-read or re-write these):** <last 10 + byte size>
**📸 File Content Snapshots:** <first 600 chars of up to 6 files, 6 KB total>
**Key Decisions:** <last 5 assistant messages, 300 chars each>
**Conversation Digest:** <last 15 user/assistant exchanges, 300 chars each>
```

- The last **3** are kept.
- **Not loaded** into the prompt. The summary message in the conversation already
  carries this state.

### 3.5 `chat_<date>_<id>.md` — the session log

A per-session transcript written on close. **Not loaded.** Kept for the user.

---

## 4. What is loaded, and when

```
Every request (system prompt)
├── MEMORY.md index              capped 200 lines / 25 KB
├── session_summary.md           capped 8 KB
└── 3 newest real memories       checkpoints and chat logs excluded

On demand (agent reads them)
└── the other 38 memories        via Read, guided by the index

Never loaded
├── checkpoint_*.md
└── chat_*.md
```

Measured on this machine, before and after the change:

| | Before | After |
|---|---|---|
| `MEMORY.md` | 14,074 bytes | 11,428 bytes (index only) |
| `session_summary.md` | — (was inside MEMORY.md) | 2,644 bytes |
| Memory files loaded | 10 newest, any kind | 3 newest real memories |
| — of which checkpoints/logs | 7 of 10 slots | 0 |
| **Total per request** | **46,157 bytes ≈ 11,539 tokens** | **24,575 bytes ≈ 6,143 tokens** |

Saving: **21,582 bytes ≈ 5,395 tokens on every single request.**

The three memories now injected:

```
5,208 bytes  image-viewer-close-button-placement.md
1,500 bytes  owner-family-and-rapport.md
3,795 bytes  cortex-cleanroom-dead-files-open.md
```

Before the change those slots held 3 checkpoints and 4 chat logs.

---

## 5. What changed on 2026-12-17

1. **`MEMORY.md` became a pure index.** The `## Conversation Summary` block that
   lived inside it moved to `session_summary.md`. A backup of the old file was
   kept as `MEMORY.md.bak-<ts>`.
2. **The index is capped** at 200 lines / 25 KB, matching Claude Code's
   documented limit, with a warning when it truncates.
3. **Topic files are no longer injected eagerly.** 10 files of any kind became 3
   real memories.
4. **Checkpoints and chat logs are excluded** from anything that treats the
   directory as a memory store.
5. **`session_summary.md` is injected explicitly** so the summary stays visible
   even though it is not a memory.
6. **The summary writer no longer piles up checkpoints.** It used to drop a new
   `checkpoint_<ts>.md` per save; it now replaces `session_summary.md` in place.

---

## 6. How to inspect and edit

```
Read the index            .cortex/memory/MEMORY.md
Read the last session     .cortex/memory/session_summary.md
Read one memory           .cortex/memory/<name>.md
Find a memory             Grep for a word in .cortex/memory/*.md
```

Everything is plain Markdown. Deleting a memory file is safe: the index line
pointing at it becomes stale, and the agent can drop that line.

---

## 7. Code map

| Concern | Location |
|---|---|
| What counts as a memory, the caps, the 3-newest rule | `src/ai/memory_index.py` |
| Building the injected section | `agent_bridge.py:4997` `_load_memory_section` |
| Moving the legacy summary out of the index | `agent_bridge.py:15926` `_migrate_legacy_summary` |
| Writing `session_summary.md` | `agent_bridge.py:15967` `_write_memory_summary` |
| Writing compaction checkpoints | `agent_bridge.py:5235` `_create_context_checkpoint` |
| Rule parsing and activation | `src/agent/src/skills/rules.py` (`Rule.is_active_for`, `parse_agents_md`) |
| Which files feed the rule globs | `agent_bridge.py:4997` `_rules_context_files` |
| Tests | `tests/test_memory_index.py`, `tests/test_memory_writer.py`, `tests/test_rule_activation.py` |

---

## 8. Rule activation

Memories are one half; rules are the other. Rules live in `.cortex/rules/`
(project) and `~/.cortex/` (global), and they are scoped the way Cursor and
Claude Code scope theirs.

Frontmatter:

```yaml
---
name: ui-style
globs: [src/ui/**/*.py]     # Cursor spelling; `paths:` (Claude) also accepted
alwaysApply: false          # true = every request, whatever the globs say
---
- Keep footer widgets height-capped
```

How a rule is decided, in order:

```
1  enabled: false                       -> never
2  @rule-name in the user message       -> always (manual mode)
3  alwaysApply: true                    -> always
4  no globs at all                      -> always (every rule that existed before)
5  globs set                            -> only when a file in this turn matches
```

The files a glob is matched against are the open file plus the files read or
edited in this turn, made project-relative (`src/ui/chat_panel.py`, not
`C:\proj\src\ui\chat_panel.py`).

Measured on this project:

```
.cortex/rules/AGENTS.md (no globs)     injected always            (unchanged)
a rule scoped src/ui/**/*.py
   active file src/ui/chat_panel.py    INJECTED
   active file src/ai/agent_bridge.py  skipped
   no file open                        skipped
   user typed @ui-style                INJECTED
```

Not implemented: Cursor's "apply intelligently" mode, where the agent reads a
rule's `description` and pulls the rule in when it decides it is relevant. That
needs the model to request the rule mid-turn.

---

## 9. Sources

- Claude Code memory documentation — CLAUDE.md vs auto memory, the index +
  topic-file layout, the 200-line / 25 KB cap, the four memory types, the
  `modified` timestamp: <https://code.claude.com/docs/en/memory>
- Claude Code `.claude` directory reference — where
  `projects/<project>/memory/` sits and what the retention sweep keeps:
  <https://code.claude.com/docs/en/claude-directory>
