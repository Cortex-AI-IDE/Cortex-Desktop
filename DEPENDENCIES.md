# Dependencies

What this app needs, why each one is here, and how to prove a package is dead
before removing it. Written after the npm cleanup of 3.0.84, which removed
134 MB of unused packages from `node_modules`.

Two dependency systems live here and they are independent:

| System | File | Scope |
|---|---|---|
| Node | `package.json` | the Monaco editor and the ripgrep binary |
| Python | `requirements.txt` | the desktop app, the agent, and the build |

---

## Node: two packages, both essential

`package.json` declares exactly two dependencies. Neither is optional.

```json
{
  "dependencies":    { "monaco-editor": "^0.44.0" },
  "devDependencies": { "@vscode/ripgrep": "^1.18.0" }
}
```

### monaco-editor

The code editor pane. `src/ui/components/webview_panel.py:377` loads
`node_modules/monaco-editor/min/vs/loader.js` directly, and `cortex.spec:199`
bundles `node_modules/monaco-editor` into the frozen build. The macOS CI job
asserts the file exists (`macos-build.yml:142`), so a missing Monaco fails the
build instead of shipping a blank editor.

### @vscode/ripgrep

Grepping the codebase is the single most-used agent capability. `Grep` ran
3046 times across three months of local logs, against 680 for `Glob` and 38
for `SementicSearch`.
`src/agent/src/tools/grep_tool/grep_tool.py:769` resolves the binary in this
order:

1. the npm `@vscode/ripgrep` binary (dev builds)
2. a cached copy in the platform cache dir (frozen builds)
3. the bundled `bin/rg.exe`
4. the system `PATH`

It looks like a build-time package because it is a devDependency, but it is a
runtime dependency. Removing it degrades Grep.

Verify with:

```
python -c "import sys; sys.path.insert(0,'src/agent');
from src.tools.grep_tool.grep_tool import _find_ripgrep; print(_find_ripgrep())"
```

---

## Node: what was removed and why

Six packages were removed in 3.0.84. Every one was proven unused before
removal, not assumed.

| Package | Size | Why it was dead |
|---|---|---|
| vscode-langservers-extracted | 65.4 MB | provides CSS/HTML/JSON language servers; no LSP system runs |
| typescript | 23.2 MB | only consumer was typescript-language-server; the repo has zero `.ts` files |
| pyright | 18.2 MB | Python language server; `services.lsp.manager` does not exist |
| typescript-language-server | 2.2 MB | same, no LSP system |
| bash-language-server | 2.0 MB | same, no LSP system |
| marked | 0.4 MB | markdown is rendered by mistune in Python, not by marked in JS |

Measured with a file-size walk of every file under `node_modules`:

```
before   223.8 MB
after     89.4 MB
freed    134.4 MB
```

The gap between the 111.4 MB of the six packages and the 134.4 MB freed is
transitive baggage that only the language servers pulled in: `core-js`,
`fast-glob`, `css-select`, `dom-serializer`, `commander`, `brace-expansion` and
the rest.

This does not shrink the installer. `cortex.spec` only ever bundled
`monaco-editor`, so none of these reached a user.

---

## Why there is no LSP, and why that is deliberate

The language-server system was removed from the app for performance, not left
unfinished.

- `src/assets/editor.html` carries five `// LSP removed` markers (lines 1935,
  1948, 2443, 2884, 4169).
- `src/agent/src/tools/file_edit_tool/file_edit_tool.py:274`
  `get_lsp_server_manager()` imports `services.lsp.manager`, which does not
  exist, so it returns `None` every time.
- No Python code spawns a language-server process.

A language server such as pyright is a Node process that indexes and
type-checks the whole workspace on start. On this tree that is 2660 files under
`src/`, competing with the PyQt6 GUI, the Qt WebEngine panels, the file watcher,
the ripgrep pre-warm and the semantic indexer.

**Consequence to keep in mind:** with no language server there is no
symbol-level tool, so "where is X used" is answered by `Grep`. That is why
`Grep` dominates tool usage. Do not treat the ratio as a tuning problem.

`cortex.spec:196` and `build.ps1:208` both record this and say not to re-add
the servers without measuring startup cost. Note both files are gitignored
(`.gitignore:138`, `.gitignore:149`); the authoritative copies live in the
private build pipeline.

---

## How to prove a package is dead

Never remove a package because it looks unused. Check all four:

1. **No import anywhere.** For Node, grep `src/` for `require('<pkg>')`,
   `from '<pkg>'`, and the global the package exposes (for `marked`, that was
   `marked.parse` and `marked(`). For Python, see below.
2. **No string reference.** Build scripts, `.spec` files and shell scripts
   reference packages by path, not by import: `node_modules/monaco-editor`,
   `collect_data_files('spellchecker')`. Grep those too.
3. **No dynamic load.** Look for `importlib`, `__import__`, and packaging
   strings before concluding a Python package is unused.
4. **The build still passes.** `npm ci --dry-run` for Node; import the app for
   Python.

---

## Node checklist after editing package.json

`package-lock.json` is committed and macOS CI runs `npm ci`, which hard-fails
when the lockfile and `package.json` disagree. So a removal is three steps, not
one:

```
npm install --package-lock-only     # rewrite the lock to match
npm ci --dry-run                    # prove they agree; must not error
npm prune                           # actually reclaim the disk
```

Then confirm the two keepers survived:

```
test -f node_modules/monaco-editor/min/vs/loader.js
```

and that `_find_ripgrep()` still returns a path that exists.

---

# Python: one file, three platforms

`requirements.txt` is the only requirements file. It replaced five.

## What was there before

| File | Entries | What it was |
|---|---|---|
| `requirements.txt` | 33 | runtime, open version ranges, Windows-shaped |
| `requirements-dev.txt` | 23 | `-r requirements.txt` + PyInstaller, formats, pytest |
| `requirements-linux.txt` | 82 | a full Linux freeze, transitive packages included |
| `requirements-linux-dev.txt` | 17 | `-r requirements-linux.txt` + build tools |
| `requirements-lock.txt` | 270 | a freeze from a much fatter environment (see below) |

The five files disagreed with each other in ways that produced real bugs:

- **macOS got the weaker key store.** `keyring` was in `requirements-linux.txt`
  and not in `requirements.txt`, so `pip install -r requirements.txt` on a Mac
  skipped it and every API key fell back to the encrypted vault instead of the
  Keychain. `MACOS-PORT.md:222` documented the symptom.
- **The Linux file required more than the app imports.** It carried `aiohttp`,
  `uvicorn`, `starlette`, `sse-starlette`, `python-multipart`, `websocket-client`
  and `PyMuPDF`, none of which the code imports anywhere.
- **`requirements-lock.txt` was from another project.** It listed 270 packages
  including `azure-*`, `agent-framework-*`, `a2a-sdk` and `ag-ui-protocol`, which
  have nothing to do with this codebase. It could not have been installed
  successfully against this tree.

A local backup of all five, byte-identical, is in
`.cortex/backup/requirements-2026-12-05/`.

## What the single file contains

46 direct dependencies, pinned exactly to the versions the 3.0.84 build was
tested against, with platform differences expressed as markers:

```
pywinpty==3.1.0        ; sys_platform == "win32"
secretstorage==3.5.0   ; sys_platform == "linux"
pefile==2024.8.26      ; sys_platform == "win32"
pywin32-ctypes==0.2.3  ; sys_platform == "win32"
audioop-lts==0.2.2     ; python_version >= "3.13"
```

One `pip install -r requirements.txt` therefore installs the right set
everywhere:

```
win32 + py3.14    45 packages
linux + py3.14    43 packages
macOS + py3.14    42 packages
win32 + py3.12    44 packages   (audioop-lts correctly excluded)
```

`keyring` is now unmarked, so it installs on all three platforms: Credential
Manager on Windows, Keychain on macOS, Secret Service on Linux (whose backend,
`secretstorage`, is marked to Linux).

Only direct dependencies are pinned. Transitive packages (`idna`, `anyio`,
`h11`, `altgraph`, `pluggy`, `more-itertools`, ...) are left to pip, which is
why the file is 46 lines of packages instead of 270.

## Python packages removed, and why

Every one was checked for an import, for string-based use, and for dynamic
loading before removal. Verdicts:

| Package | Verdict |
|---|---|
| `aiohttp` | zero imports; `httpx` handles every stream |
| `PyMuPDF` (`fitz`) | zero imports; `src/main_window.py:3743` states the PDF engine is pypdfium2, not PyMuPDF |
| `PyPDF2` | zero imports; `pypdf` is the one in use |
| `uvicorn`, `starlette`, `sse-starlette` | zero imports; the only match was `"uvicorn"` inside a blocked-shell-command list in `agent_bridge.py:1606` |
| `python-multipart` | zero imports; `telegram_monitor.py` sets a `multipart/form-data` header by hand |
| `websocket-client` | zero imports; matches were `use_websocket` variables in `ide.py` |
| `tqdm` | zero imports |
| `jsonschema`, `pydantic-settings`, `distro`, `docstring-parser`, `more-itertools`, `typing-inspection` | transitive only, pulled by `mcp` and `keyring` |
| `jeepney` | transitive backend of `secretstorage`, not a direct dependency |
| `PyJWT`, `bcrypt` | matches were a regex pattern in `security_toolkit/defense.py:363` and an example string in `plan_build_tool/prompt.py:42` |
| `defusedxml` | zero imports and zero string references, despite a comment claiming the Office tools use it |
| `types-tabulate`, `types-tqdm` | stubs for `tabulate` and `tqdm`, neither of which is imported |

Packages that survived a "zero direct import" result and were kept, because they
are used another way:

- **`lxml`** is imported nowhere, but it is the parser named in
  `BeautifulSoup(html, 'lxml')` at `src/ai/agent_bridge.py:13135` and in the
  WebFetch tool. Removing it silently downgrades HTML parsing.
- **`keyring`** is imported lazily inside a function in
  `src/core/key_manager.py:158`.
- **`pydantic`** is imported inside a function in
  `src/services/mcp_manager.py:823`, not at module level.
- **`regex`** is imported inside a function in `src/ui/stream_text.py:415`.
- **`secretstorage`** has no import of its own: `keyring` loads it at runtime on
  Linux.

## Python checklist after editing requirements.txt

```
pip install -r requirements.txt --dry-run     # resolution, no writes
python -c "import PyQt6.QtWidgets, cryptography, numpy"   # smoke
```

Then confirm the markers still evaluate as intended, which catches a typo that
would install a Windows package on CI:

```python
from packaging.markers import default_environment
from packaging.requirements import Requirement
```

The rule for adding a dependency: if `src/` imports it, it goes in the file with
a pin. If it is only a transitive need, it does not.
