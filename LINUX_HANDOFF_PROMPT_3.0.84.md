# Linux Handoff Prompt: Cortex AI IDE 3.0.84

Copy everything between the `=== PROMPT START ===` and `=== PROMPT END ===`
markers and paste it into the agent running on the Linux machine.

Read the two sections above the markers first. They explain what changed, and
why "pull latest" will not work until the change is pushed.

---

## What changed on the Windows machine

Two dependency cleanups, both verified rather than assumed. Full method and
evidence: `DEPENDENCIES.md` in the repository root.

### 1. Node: six dead packages removed

`package.json` now declares two dependencies and nothing else:

```json
{
  "dependencies":    { "monaco-editor": "^0.44.0" },
  "devDependencies": { "@vscode/ripgrep": "^1.18.0" }
}
```

Removed: `pyright`, `typescript-language-server`, `bash-language-server`,
`vscode-langservers-extracted`, `typescript`, `marked`. The language servers
were already dead: `src/assets/editor.html` carries five `// LSP removed`
markers, and `get_lsp_server_manager()` imports a module that does not exist.
`marked` was dead because chat Markdown is rendered by mistune in Python.

Measured: `node_modules` went from 223.8 MB to 89.4 MB, 134.4 MB freed.
`package-lock.json` was regenerated and `npm ci --dry-run` passes, so the
macOS CI job stays green.

**Do not re-add any of these on Linux.** `monaco-editor` and `@vscode/ripgrep`
must stay: the editor pane loads Monaco from `node_modules/monaco-editor`, and
`grep_tool.py:769` resolves the ripgrep binary through `@vscode/ripgrep` first.

### 2. Python: five requirements files collapsed into one

`requirements.txt` is now the only requirements file. It replaced
`requirements-dev.txt`, `requirements-linux.txt`, `requirements-linux-dev.txt`
and `requirements-lock.txt`, all four deleted.

- 46 direct dependencies, pinned exactly, with platform markers.
- Windows-only: `pywinpty`, `pefile`, `pywin32-ctypes`.
- Linux-only: `secretstorage`.
- `keyring` is now unmarked, so it installs on every platform. This fixes a
  real bug: it used to live only in `requirements-linux.txt`, so a Mac or a
  plain install skipped it and fell back to the encrypted vault instead of the
  OS keystore.
- `audioop-lts` is marked `python_version >= "3.13"`.

Removed after verification, not assumption: `aiohttp`, `PyMuPDF`, `PyPDF2`,
`uvicorn`, `starlette`, `sse-starlette`, `python-multipart`,
`websocket-client`, `tqdm`, `jsonschema`, `pydantic-settings`, `distro`,
`docstring-parser`, `more-itertools`, `typing-inspection`, `jeepney`,
`PyJWT`, `bcrypt`, `defusedxml`, `types-tabulate`, `types-tqdm`.

Kept despite having no direct `import`, because they are used another way:
`lxml` (the parser named in `BeautifulSoup(html, 'lxml')`), `keyring`,
`pydantic` and `regex` (imported lazily inside functions), and
`secretstorage` (loaded by keyring at runtime on Linux).

---

## Prerequisite: these changes are NOT committed yet

On the Windows machine the work sits in the working tree, unstaged:

```
 M .github/workflows/macos-build.yml
 M .github/workflows/quality-ratchet.yml
 M MACOS-PORT.md
 M package.json
 M package-lock.json
 M requirements.txt
 M Docs/quality-baseline.md
 D requirements-dev.txt
 D requirements-linux.txt
 D requirements-linux-dev.txt
 D requirements-lock.txt
?? DEPENDENCIES.md
?? LINUX_HANDOFF_PROMPT_3.0.84.md
```

So `git pull` on the Linux machine returns the old tree. One of these must
happen before the prompt below can succeed:

1. **Commit and push on Windows first** (needs the owner's approval), or
2. Apply the same edits by hand on Linux.

If you are the agent on Linux and `requirements.txt` still has 33 entries and
`requirements-dev.txt` still exists, you are on the old tree. Stop and say so
instead of building.

### Files that will NOT arrive through git

These are gitignored and live only on the machine that builds a release:

```
.gitignore:64    /build/          the whole build tree, build/linux/ included
.gitignore:138   *.spec           every PyInstaller spec, cortex.spec included
.gitignore:149   /build.ps1       the Windows installer script
```

Consequence for Linux: the Windows-side edits to `cortex.spec` and `build.ps1`
do not travel. On Linux you must make the equivalent change in your own local
spec and build script, replacing any reference to `requirements-linux.txt` or
`requirements-linux-dev.txt` with `requirements.txt`.

---

## Ground truth

| Item | Value |
|---|---|
| Remote | `https://github.com/Cortex-AI-IDE/Cortex-Desktop.git` (`origin`) |
| Branch | `main` |
| HEAD on Windows | `57e7560` (before the dependency commit) |
| Version source of truth | `src/version.py` -> `VERSION = "3.0.84"` |
| Tracked files | 2688 |
| Python in the Windows venv | 3.14.0 |
| Python floor in `pyproject.toml` | 3.12 |

`src/version.py` is the only place the version lives. Do not hardcode `3.0.84`
anywhere else.

---

=== PROMPT START ===

# Task: pull the dependency cleanup to Linux, install it, build, and verify

You are working on the **Linux** machine, in the Cortex AI IDE repository.

The Windows machine has cleaned up the project's dependencies: six dead npm
packages removed, and five Python requirements files collapsed into one
cross-platform `requirements.txt`. Your job is to get that change onto Linux,
install from the new file, rebuild, and prove nothing regressed.

Work in order. Do not skip a verification gate. Do not commit or push anything
without asking first.

---

## 1. Confirm you actually have the change

Do not build until all four of these are true:

```bash
git log --oneline -3
grep -c -vE '^\s*#|^\s*$' requirements.txt     # expect 46
ls requirements*.txt                            # expect exactly one file
python -c "import json;print(json.load(open('package.json')))"
```

Expected:

- `requirements.txt` has 46 dependency lines.
- `requirements-dev.txt`, `requirements-linux.txt`, `requirements-linux-dev.txt`
  and `requirements-lock.txt` are gone.
- `package.json` lists exactly `monaco-editor` and `@vscode/ripgrep`.

If any of that is false, you are on the old tree. Report it and stop. The
change may still be uncommitted on Windows; see the prerequisite section above.

## 2. Install from the single file

```bash
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Expect `secretstorage` and `keyring` to install on Linux. `pywinpty`,
`pefile` and `pywin32-ctypes` must NOT install: they are marked
`sys_platform == "win32"`.

Verify the markers did the right thing:

```bash
python -c "import secretstorage, keyring; print('linux keystore deps present')"
python -c "import winpty" 2>&1 | tail -1     # expect ModuleNotFoundError
```

## 3. Update your local build scripts

`build/` and `*.spec` are gitignored, so your Linux packaging scripts are
yours alone and still point at the deleted files. Find and fix every reference:

```bash
grep -rn "requirements-linux\|requirements-dev\|requirements-lock" build/ *.spec 2>/dev/null
```

Replace each with `requirements.txt`. Do not re-add a second requirements file
to work around it.

## 4. Build

```bash
# your existing Linux packaging entry point, unchanged except for the
# requirements path you fixed in step 3
```

The build must find `node_modules/monaco-editor/min/vs/loader.js`. If it is
missing, run `npm ci` first: the editor pane is blank without Monaco.

## 5. Verify before you call it done

```bash
# the app imports with the trimmed dependency set
python -c "import PyQt6.QtWidgets, cryptography, numpy, mistune, lxml, bs4"

# the keystore path is the OS one, not the fallback vault
python -c "import keyring; print(keyring.get_keyring())"
```

Then launch the app and confirm three things by hand:

1. The window opens and the editor pane renders code, which proves Monaco is
   still on disk.
2. The log shows `[Security] OS keystore backend:` and not
   `falling back to the encrypted vault`.
3. `Grep` works from the agent: ask it to find a symbol and confirm it returns
   hits. That proves the ripgrep path still resolves.

## 6. Report

State plainly:

- the commit you built from,
- the output of the four checks in step 1,
- whether `keyring` reported a real backend,
- anything in the build that still referenced the old requirements files,
- and anything you changed locally that will not travel back through git.

Do not commit or push without asking.

=== PROMPT END ===

---

## Suggested skills for the receiving agent

- `debugging-and-error-recovery` if the build fails on a missing or conflicting
  package. The likely causes are a stale `.venv`, or a local script still
  pointing at a deleted requirements file.
- `code-review-and-quality` before you commit anything back.
- `handoff` if you need to pass this on again.
