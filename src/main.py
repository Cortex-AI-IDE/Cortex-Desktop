"""
Cortex AI IDE, Entry Point
Run with: python src/main.py
"""

# Apply PyInstaller runtime hooks FIRST: they redirect stdout/stderr to
# NullWriter so print(flush=True) can't raise OSError 22 in frozen --noconsole
# builds. Must precede all imports/prints; frozen only, dev keeps console output.
import sys as _sys
import os as _os
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

# Ensure a usable temp dir before anything asks: the installer launched Cortex
# with TEMP/TMP pointing at a folder it deleted on exit, so the first tempfile
# use raised Errno 2. Drop the bad value, let Python use its search list, fall
# back to our folder. Helpers live in src/utils/silent.py (no import-time deps);
# underscore aliases keep call sites and the detector test unchanged.
from src.utils.silent import (  # noqa: E402  (deliberately before Qt)
    bootstrap_warn as _bootstrap_warn,
    warn_once as _warn_once,
)


def _ensure_tempdir() -> None:
    import tempfile as _tf

    def _ok(d) -> bool:
        try:
            with _tf.TemporaryFile(dir=d):
                return True
        except Exception:
            return False

    for _var in ("TMPDIR", "TEMP", "TMP"):
        _v = _os.environ.get(_var)
        if _v and not _ok(_v):
            _os.environ.pop(_var, None)      # stale: let Python look elsewhere
    _tf.tempdir = None                        # drop any cached answer
    try:
        if _ok(_tf.gettempdir()):
            return
    except Exception as exc:
        _bootstrap_warn("tempdir.probe", exc)
    # Nothing Python knows about works. Make our own, next to the user's data.
    _local_appdata = _os.environ.get("LOCALAPPDATA", "")
    for _cand in (_os.path.join(_local_appdata, "Cortex", "tmp") if _local_appdata else "",
                  _os.path.join(_os.path.expanduser("~"), ".cortex", "tmp")):
        try:
            if not _cand.strip():
                continue
            _os.makedirs(_cand, exist_ok=True)
            if _ok(_cand):
                _os.environ["TEMP"] = _os.environ["TMP"] = _cand
                _tf.tempdir = _cand
                return
        except Exception as exc:
            _bootstrap_warn(f"tempdir.candidate:{_cand}", exc)
            continue


_ensure_tempdir()

# Force SelectorEventLoop on Windows BEFORE any asyncio import: Python 3.14's
# ProactorEventLoop (IOCP) crashes with an access violation when destroyed with
# IOCP ops pending. SelectorEventLoop uses select(), which is safe.
if _sys.platform == 'win32':
    import warnings as _warnings
    _warnings.filterwarnings('ignore', category=DeprecationWarning, message='.*asyncio.*')
    import asyncio as _asyncio_init
    _asyncio_init.set_event_loop_policy(_asyncio_init.WindowsSelectorEventLoopPolicy())
if getattr(_sys, 'frozen', False):
    try:
        import src.utils.runtime_hook_noconsole as _hook
    except Exception as exc:
        # Without this hook, print(flush=True) raises OSError [Errno 22] in a
        # --noconsole build, which surfaces as a startup traceback.
        _bootstrap_warn("runtime_hook_noconsole", exc)

# --register/--unregister-file-types adds Cortex to "Open with" and Default apps
# for a build without the installer (src/core/file_associations.py). Handled
# before the single-instance check so it works even while Cortex is running.
if any(_a in ('--register-file-types', '--unregister-file-types') for _a in _sys.argv[1:]):
    from src.core.file_associations import cli as _fa_cli
    _fa_rc, _fa_msg = _fa_cli(_sys.argv[1:])
    if _sys.platform == 'win32' and getattr(_sys, 'frozen', False):
        import ctypes as _fa_ctypes
        _fa_ctypes.windll.user32.MessageBoxW(None, _fa_msg, "Cortex AI IDE", 0x40 if _fa_rc == 0 else 0x10)
    else:
        print(_fa_msg)
    _sys.exit(_fa_rc)

# Single-instance check BEFORE heavy imports (PyQt6, dotenv, ...): if another
# instance is running, bring its window forward and exit immediately, no dialog.
if _sys.platform == 'win32' and not _os.environ.get('CORTEX_ALLOW_MULTI'):
    try:
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\CortexAIAgentIDE_v1")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            # Files or folders on the command line (double-click on an
            # associated file, "Open with Cortex IDE") go to the running
            # instance, which may still be starting.
            _launch_paths = [a for a in _sys.argv[1:] if not a.startswith('--') and _os.path.exists(a)]
            if _launch_paths:
                try:
                    from src.core.instance_ipc import send_paths as _send_paths
                    _send_paths(_launch_paths, wait=20.0)
                except Exception as exc:
                    # The file just double-clicked will not reach the window
                    # that was raised. A trace is the only way to know why.
                    _bootstrap_warn("instance_ipc.send_paths", exc)
            # Find the existing Cortex window and bring it to front
            _EnumWindows = ctypes.windll.user32.EnumWindows
            _GetWindowTextW = ctypes.windll.user32.GetWindowTextW
            _IsWindowVisible = ctypes.windll.user32.IsWindowVisible
            _SetForegroundWindow = ctypes.windll.user32.SetForegroundWindow
            _ShowWindow = ctypes.windll.user32.ShowWindow
            _GetWindowThreadProcessId = ctypes.windll.user32.GetWindowThreadProcessId

            _FOUND_HWND = [None]
            _CORTEX_PID = [None]
            _BEST_SCORE = [-1]

            # Get PID of the already-running Cortex process via toolhelp32
            try:
                import ctypes.wintypes
                TH32CS_SNAPPROCESS = 0x00000002
                class PROCESSENTRY32(ctypes.Structure):
                    _fields_ = [
                        ("dwSize", ctypes.c_ulong),
                        ("cntUsage", ctypes.c_ulong),
                        ("th32ProcessID", ctypes.c_ulong),
                        ("th32DefaultHeapID", ctypes.c_size_t),  # ULONG_PTR (pointer-sized integer)
                        ("th32ModuleID", ctypes.c_ulong),
                        ("cntThreads", ctypes.c_ulong),
                        ("th32ParentProcessID", ctypes.c_ulong),
                        ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", ctypes.c_ulong),
                        ("szExeFile", ctypes.c_wchar * 260),
                    ]
                snapshot = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
                if snapshot:
                    pe = PROCESSENTRY32()
                    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
                    if ctypes.windll.kernel32.Process32FirstW(snapshot, ctypes.byref(pe)):
                        while True:
                            if pe.szExeFile.lower() == "cortex.exe" and pe.th32ProcessID != _os.getpid():
                                _CORTEX_PID[0] = pe.th32ProcessID
                                break
                            if not ctypes.windll.kernel32.Process32NextW(snapshot, ctypes.byref(pe)):
                                break
                    ctypes.windll.kernel32.CloseHandle(snapshot)
            except Exception as exc:
                # Without the PID the window lookup below cannot match, so the
                # second launch exits without raising the first window.
                _bootstrap_warn("instance.focus_pid", exc)

            from ctypes import CFUNCTYPE, c_int, c_void_p
            WNDENUMPROC = CFUNCTYPE(c_int, c_void_p, c_void_p)

            from src.core.window_focus import is_app_window as _is_app_window
            from src.core.window_focus import score_window as _score_window

            def _enum_callback(hwnd, _lparam):
                # Rank, do not filter: the old rules skipped hidden windows (the
                # close path hides before shutdown) and windows with no title
                # (one live instance owned exactly that), so both exited silently.
                pid = ctypes.c_ulong()
                _GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if not (_CORTEX_PID[0] and pid.value == _CORTEX_PID[0]):
                    return 1
                # Helper windows such as "GDI+ Window" must never be shown.
                cls = ctypes.create_unicode_buffer(256)
                ctypes.windll.user32.GetClassNameW(hwnd, cls, 256)
                if not _is_app_window(cls.value):
                    return 1
                buf = ctypes.create_unicode_buffer(256)
                _GetWindowTextW(hwnd, buf, 256)
                score = _score_window(bool(_IsWindowVisible(hwnd)), bool(buf.value))
                if score > _BEST_SCORE[0]:
                    _BEST_SCORE[0] = score
                    _FOUND_HWND[0] = hwnd
                return 0 if score == 3 else 1  # visible + titled: done

            cb = WNDENUMPROC(_enum_callback)
            _EnumWindows(cb, 0)

            if _FOUND_HWND[0]:
                # Restore if minimized or hidden, then bring to front. SW_SHOW
                # first: SW_RESTORE alone leaves a hidden window hidden.
                SW_SHOW, SW_RESTORE = 5, 9
                if not _IsWindowVisible(_FOUND_HWND[0]):
                    _ShowWindow(_FOUND_HWND[0], SW_SHOW)
                _ShowWindow(_FOUND_HWND[0], SW_RESTORE)
                _SetForegroundWindow(_FOUND_HWND[0])
            # Ask the running instance to restore itself as well: Windows refuses
            # SetForegroundWindow from a process that does not own the foreground,
            # and the in-process restore is not subject to that rule.
            try:
                from src.core.instance_ipc import send_activate as _send_activate
                _send_activate(wait=1.0)
            except Exception as exc:
                _bootstrap_warn("instance_ipc.send_activate", exc)
            _sys.exit(0)
    except Exception as exc:
        # The guard itself failed, so nothing stops a second instance from
        # writing to the same SQLite file as the first.
        _bootstrap_warn("single_instance", exc)

# POSIX lock (Linux/macOS): the Windows mutex does nothing there, so a second
# launch would run alongside the first and both write the same SQLite DB. flock
# is kernel-released on death, so a crash can't strand it. CLI paths still reach
# the running instance via instance_ipc.
if _sys.platform != 'win32' and not _os.environ.get('CORTEX_ALLOW_MULTI'):
    try:
        from src.core.instance_ipc import (
            LOCK_HELD as _LOCK_HELD,
            acquire_instance_lock as _acquire_instance_lock,
            activate_running_window as _activate_running_window,
            send_paths as _send_paths,
        )

        _lock_state, _lock_handle = _acquire_instance_lock()
        if _lock_state == _LOCK_HELD:
            # Files or folders on the command line (double-click on an
            # associated file, "Open with Cortex IDE") go to the running
            # instance first; it may still be starting.
            _launch_paths = [a for a in _sys.argv[1:] if not a.startswith('--') and _os.path.exists(a)]
            if _launch_paths:
                try:
                    _send_paths(_launch_paths, wait=20.0)
                except Exception as exc:
                    # The double-clicked file will not reach the window that
                    # was raised. A trace is the only way to know why.
                    _bootstrap_warn("instance_ipc.send_paths", exc)
            _activate_running_window()
            _sys.exit(0)
        # Keep the handle alive for the life of the process: closing it
        # releases the lock.
        globals()['_CORTEX_LOCK_HANDLE'] = _lock_handle
    except Exception as exc:
        # Locking unavailable is not fatal, startup continues.
        _bootstrap_warn("single_instance_posix", exc)

import sys
import os
import time
import signal
import logging
from pathlib import Path
import datetime as _datetime

from src.utils.logger import get_logger
from src.utils.startup_profiler import checkpoint as _profile
log = get_logger("main")
_profile("imports_complete")

# ── Suppress noisy C++ stderr warnings (QTextHtmlParser, JSON message, etc.) ──
# These bypass Python logging and appear in the terminal/error.txt as raw text.
_NOISE_PREFIXES = (
    b"QTextHtmlParser",
    b"JSON message object is missing",
    b"QFont::setPixelSize",
    b"QBackingStore::endPaint",
)
class _StderrFilter:
    """Filter out known Qt/Chromium noise from stderr while passing everything else."""
    def __init__(self, original):
        self._orig = original
        self._buf = b""
    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8", errors="replace")
        self._buf += data
        if b"\n" in self._buf:
            lines = self._buf.split(b"\n")
            self._buf = lines[-1]  # keep incomplete tail
            for line in lines[:-1]:
                if not any(line.lstrip().startswith(p) for p in _NOISE_PREFIXES):
                    self._orig.write(line + b"\n")
    def flush(self):
        if self._buf:
            if not any(self._buf.lstrip().startswith(p) for p in _NOISE_PREFIXES):
                self._orig.write(self._buf)
            self._buf = b""
        self._orig.flush()
    def fileno(self):
        return self._orig.fileno()

if not getattr(sys, "frozen", False) and hasattr(sys.stderr, "fileno"):
    try:
        _real_stderr = os.dup(sys.stderr.fileno())
        import io as _io
        _real_stderr_file = _io.FileIO(_real_stderr, mode="w", closefd=True)
        sys.stderr = _StderrFilter(_real_stderr_file)
    except Exception as exc:
        # Cosmetic: Qt's C++ noise stays visible. Nothing functional is lost,
        # so debug level is right, but it stays on the record.
        log.debug("[stderr] Qt noise filter not installed: %s", exc)

# Align the embedded agent's project memory base with Cortex's config home.
# agent/src/project_memory/paths.py uses CLAUDE_CODE_REMOTE_MEMORY_DIR as the memory base.
if not os.environ.get("CLAUDE_CODE_REMOTE_MEMORY_DIR"):
    os.environ["CLAUDE_CODE_REMOTE_MEMORY_DIR"] = str(Path.home() / ".cortex")

# Ensure global rules directory exists early so users can drop rules without manual setup.
try:
    (Path.home() / ".cortex" / "rules").mkdir(parents=True, exist_ok=True)
except Exception as exc:
    # Users drop rule files here to steer the agent, so a missing directory
    # means every rule they wrote silently stops applying.
    log.debug("[startup] global rules dir not created: %s", exc)

# Load .env FIRST, DEVELOPMENT ONLY. Frozen builds must never read .env: keys
# come from Settings -> Models & Providers (encrypted via KeyManager), and the
# loader checks env vars first, so a stray .env in the install dir silently
# overrides saved keys with no error. The old lookup also included Path.cwd()
# /.env, swallowing any project's own secrets into Cortex's process.
if getattr(sys, 'frozen', False):
    log.info("Frozen build, .env loading disabled; API keys come from "
             "Settings → Models & Providers (Windows Credential Manager)")
else:
    try:
        from dotenv import load_dotenv

        app_root = Path(__file__).parent.parent
        env_paths = [
            app_root / ".env",
            Path.cwd() / ".env",
            # Fallback: user's home directory
            Path.home() / ".cortex" / ".env",
        ]

        for env_path in env_paths:
            if env_path.exists():
                load_dotenv(env_path)
                log.info(f"Loaded .env from: {env_path}")
                break
        else:
            log.debug("No .env file found, using BYOK / KeyManager for API keys")
    except ImportError:
        log.warning("python-dotenv not installed")

def _running_exe_names() -> set:
    """Every running executable name, lowercased, without spawning a process.

    Returns:
        The names from a Toolhelp32 snapshot.

    Raises:
        OSError: the snapshot failed or enumerated implausibly few processes.
            Callers must treat that as "cannot tell", never as "no process".
    """
    import ctypes
    from ctypes import wintypes

    class _Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Without these, ctypes truncates the 64-bit HANDLE to a C int and the
    # INVALID_HANDLE_VALUE check below can never match.
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Entry)]
    k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Entry)]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    invalid = ctypes.c_void_p(-1).value
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, invalid):
        raise OSError(ctypes.get_last_error(), "process snapshot failed")
    names: set = set()
    entry = _Entry()
    entry.dwSize = ctypes.sizeof(_Entry)
    error_no_more_files = 18  # the only clean way for the walk to end
    try:
        if not k32.Process32FirstW(snap, ctypes.byref(entry)):
            raise OSError(ctypes.get_last_error(), "Process32FirstW failed")
        while True:
            names.add(entry.szExeFile.lower())
            if not k32.Process32NextW(snap, ctypes.byref(entry)):
                code = ctypes.get_last_error()
                if code != error_no_more_files:
                    raise OSError(code, "process walk stopped early")
                break
    finally:
        k32.CloseHandle(snap)
    # A live Windows session always has far more than this. A short list means
    # the walk broke partway, and returning it would silently skip the kill.
    if len(names) < 10:
        raise OSError(0, f"implausible process count: {len(names)}")
    return names


# Kill orphaned Chromium processes BEFORE QApplication creation: Qt starts the
# Chromium process manager during init, and leftover orphans conflict with the
# new ones, causing access violations/heap corruption on second launch.
if sys.platform == 'win32':
    try:
        import subprocess as _sp
        # Kill ALL orphaned Chromium/QtWebEngine processes
        for _proc in ("QtWebEngineProcess.exe",):
            # Spawning taskkill costs 150-280 ms even when nothing matches, so
            # read the process table first (5 ms) and spawn only for a real orphan.
            try:
                _is_orphan = _proc.lower() in _running_exe_names()
            except Exception:
                _is_orphan = True  # cannot tell: keep the unconditional kill
            if not _is_orphan:
                log.debug("[startup] no orphaned %s, taskkill skipped", _proc)
                continue
            _result = _sp.run(
                ["taskkill", "/F", "/IM", _proc],
                capture_output=True, text=True, timeout=8,
                creationflags=0x08000000  # CREATE_NO_WINDOW
            )
            if _result.returncode == 0 and "Successfully terminated" in _result.stdout:
                import time as _t
                _t.sleep(3.0)  # CRITICAL: wait for OS to fully release GPU handles/sockets
        # Clean stale Chromium data that causes access violations on relaunch
        try:
            _cortex_dir = Path.home() / ".cortex"
            _cortex_dir.mkdir(parents=True, exist_ok=True)
            # Remove GPU cache (stale shader state causes GPU process crashes)
            for _subdir in ("GPUCache", "ShaderCache", "GrShaderCache"):
                _d = _cortex_dir / _subdir
                if _d.exists():
                    import shutil
                    shutil.rmtree(_d, ignore_errors=True)
            # Remove lock files that prevent new Chromium from starting.
            # A lock that survives is the exact failure this block exists to
            # prevent, so name the file instead of swallowing the error.
            for _f in _cortex_dir.glob("*.lock"):
                try:
                    _f.unlink()
                except OSError as exc:
                    log.warning("[startup] could not remove lock file %s: %s",
                                _f.name, exc)
            # Remove singleton lock files from QtWebEngine profile
            for _f in _cortex_dir.rglob("SingletonLock"):
                try:
                    _f.unlink()
                except OSError as exc:
                    log.warning("[startup] could not remove singleton lock "
                                "%s: %s", _f, exc)
        except Exception as exc:
            log.warning("[startup] stale Chromium data not cleaned: %s", exc)
    except Exception as exc:
        log.warning("[startup] orphaned Chromium sweep failed: %s", exc)

# CRITICAL FIX: Hide console window on Windows (prevents subprocess popups)
# This MUST come before QApplication initialization
if sys.platform == 'win32' and getattr(sys, 'frozen', False):
    try:
        import ctypes
        # SW_HIDE = 0
        ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
    except Exception as exc:
        log.debug("[startup] console window not hidden: %s", exc)

# HiDPI + Windows platform setup (BEFORE QApplication)
os.environ['QT_ENABLE_HIGHDPI_SCALING'] = '1'
os.environ['QT_SCALE_FACTOR_ROUNDING_POLICY'] = 'PassThrough'
if sys.platform == 'win32':
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    
# GPU stability: Qt WebEngine runs Chromium's GPU code in-process on Windows
# (Chrome_InProcGpuThread), so a driver crash ends the app and
# renderProcessTerminated never sees it (2026-11 NVIDIA d3d11/nvwgf2umx).
# gpu_compat.crash_fallback switches the next launch to CPU and asks. Also:
# reduced Monaco features, LSP line-number validation, QWebChannel guards.
# Plain json here: this runs before Qt is imported.

# Suppress Windows error dialogs from child processes: git/PowerShell/node are
# spawned constantly, and a failed spawn shows a MODAL 0xc0000142 box that
# blocks Cortex until clicked (git.exe once froze the app). STATUS_DLL_INIT_FAILED
# is usually out of memory/desktop heap; the error mode is inherited and set
# before spawn. GP-fault reporting stays on so real crashes remain visible.
if sys.platform == 'win32':
    try:
        import ctypes as _ctypes
        _SEM_FAILCRITICALERRORS = 0x0001
        _SEM_NOOPENFILEERRORBOX = 0x8000
        _ctypes.windll.kernel32.SetErrorMode(
            _SEM_FAILCRITICALERRORS | _SEM_NOOPENFILEERRORBOX)
    except Exception as exc:
        log.debug("[startup] error-mode not set: %s", exc)

# Chromium memory governance: WebEngine has no built-in cap and can use 2-4GB on
# complex pages (Monaco + chat + terminal). These flags cap the JS heap and force
# aggressive GC to prevent OOM.
if not os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS'):
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (
        '--js-flags="--max-old-space-size=256" '  # Reduced from 512MB to 256MB per renderer
        '--disable-background-networking '
        '--disable-features=OverlayScrollbar '
        '--disable-features=UseOzonePlatform '
        '--disable-features=PaintHolding '         # Skip deferred paint, faster first paint
        '--disable-features=CalculateNativeWinOcclusion '
        '--noerrdialogs '                           # Suppress Chromium crash dialogs
        '--log-level=3 '                            # FATAL only, hides benign GPU spam (ProduceSkia mailbox / uninitialized SharedImage)
        '--no-sandbox '                             # CRITICAL: sandbox init hangs 5-6min on Python 3.14 + Windows
        '--disable-gpu-sandbox '                    # GPU sandbox can cause access violations on Windows
        # Never add --in-process-gpu: it saved ~80MB idle but on some GPU/driver combos
        # (typical office machines) the in-process GPU thread fails to create a context
        # and every webview paints BLANK while Python logs look fine. Dev machines
        # tolerated it; a fresh Win10 install did not (2.7.4).
        '--renderer-process-limit=1 '               # ONE shared renderer for all internal pages (sidebar/Monaco/
                                                    # terminal/settings): each extra renderer costs 100-150MB and
                                                    # every page we load is local trusted UI
        '--disable-renderer-backgrounding '         # Prevent tab throttling
        '--disable-backgrounding-occluded-windows '
        '--disable-background-timer-throttling '
    )

# Software fallback for blank webviews: old Intel Windows drivers can't create
# a GPU context, so sidebar/editor/terminal paint BLANK while bridges look
# healthy. SwiftShader works anywhere at some speed cost, never forced on
# healthy machines. Decision in gpu_compat.py: CORTEX_SOFTWARE_RENDERING=1;
# settings ui.rendering_mode; legacy software_rendering; auto-detect (Basic
# adapters, pre-2017 AMD/Intel); else gpu. Uncertain hardware stays on GPU and
# render_health.py's WebGL probe offers the fix with evidence. Plain json here.
if not getattr(sys, 'frozen', False):
    if os.path.dirname(os.path.dirname(os.path.abspath(__file__))) not in sys.path:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_ui_settings_dict: dict = {}
try:
    import json as _json
    _cfg = os.path.join(os.path.expanduser('~'), '.cortex', 'settings.json')
    if os.path.isfile(_cfg):
        with open(_cfg, 'r', encoding='utf-8') as _fh:
            _ui_settings_dict = _json.load(_fh)
except Exception:
    _ui_settings_dict = {}

try:
    from src.core.gui_path import extend_gui_path
    extend_gui_path()
except Exception as _path_exc:  # a missing tool is reported where it is used
    log.debug("[startup] PATH not extended: %s", _path_exc)

try:
    from src.core.gpu_compat import (resolve_render_mode, set_current_mode,
                                     gpu_inventory_summary)
    _render_mode, _render_reason = resolve_render_mode(_ui_settings_dict)
    set_current_mode(_render_mode, _render_reason)
except Exception as _gpu_exc:  # detection must never block startup
    _render_mode, _render_reason = 'gpu', f'detection failed: {_gpu_exc}'

_force_sw = (_render_mode == 'software')
if _force_sw:
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (
        os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
        + ' --disable-gpu'                  # do not attempt a GPU context
        + ' --disable-gpu-compositing'      # composite on the CPU too
        + ' --use-angle=swiftshader'        # CPU GL implementation
        + ' --disable-features=Vulkan'
    )
    os.environ['QT_OPENGL'] = 'software'    # Qt's own surfaces, not just Chromium
    os.environ['QMLSCENE_DEVICE'] = 'softwarecontext'

# Always record the rendering mode AND why. A blank-webview report is
# impossible to triage without knowing whether the machine was on GPU or
# SwiftShader, and --log-level=3 above silences Chromium's own GPU errors.
log.info("[RENDER] WebEngine mode: %s (%s)",
         "SOFTWARE (SwiftShader, GPU disabled)" if _force_sw else "GPU (hardware accelerated)",
         _render_reason)
try:
    log.info("[RENDER] GPU inventory: %s", gpu_inventory_summary())
except Exception as exc:
    log.debug("[RENDER] GPU inventory unavailable: %s", exc)
# Limit HTTP disk cache to 50MB (default is unbounded)
os.environ.setdefault('QTWEBENGINE_DISK_CACHE_SIZE', '52428800')

# Add project root to path so 'src' imports work (skip in frozen builds, already set)
if not getattr(sys, 'frozen', False):
    if os.path.dirname(os.path.dirname(os.path.abspath(__file__))) not in sys.path:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Set AppUserModelID for Windows Taskbar Taskbar icon fix
if sys.platform == 'win32':
    import ctypes
    try:
        myappid = 'cortex.ai.agent.ide.v1'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception as exc:
        # Taskbar groups Cortex under python.exe instead of its own icon.
        log.debug("[startup] AppUserModelID not set: %s", exc)

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont, QIcon

from src.main_window import CortexMainWindow


def main():

    # Capture fatal crashes (native/Qt segfault) to a persistent log for "sudden
    # close" cases that raise no Python exception. Bind crash_dir BEFORE the try:
    # the heartbeat and clean-shutdown paths below use it outside any guard, and
    # assigning it inside made an import/Path.home() failure die with NameError
    # instead of reporting the real cause.
    crash_dir = Path.home() / ".cortex"

    try:
        import faulthandler as _faulthandler

        crash_dir.mkdir(parents=True, exist_ok=True)
        crash_path = crash_dir / "crash.log"
        _crash_fp = open(crash_path, "a", encoding="utf-8", buffering=1)
        _crash_fp.write(f"\n===== Cortex crash session { _datetime.datetime.now().isoformat(timespec='seconds') } =====\n")
        # Truncate crash.log if > 5MB to prevent OOM
        try:
            _crash_size = crash_path.stat().st_size
            if _crash_size > 5_000_000:
                _crash_fp.seek(0)
                _old = _crash_fp.read()
                _crash_fp.seek(0)
                _crash_fp.truncate()
                _crash_fp.write(_old[-1_000_000:])
        except Exception as exc:
            log.debug("[CRASH] crash.log not truncated: %s", exc)
        # Don't call faulthandler.enable: the module is imported under an alias, so the
        # bare name was never bound and this raised NameError, swallowed by the except,
        # silently disabling native segfault capture and the old dump_traceback_later
        # timer. crash.log looked healthy because the explicit pre-exec dump below does
        # its own import (339 dumps, all from there, zero fatal-crash signatures).
        _faulthandler.enable(file=_crash_fp, all_threads=True)
        # No dump_traceback_later timer: its watchdog walked every thread's frames
        # without the GIL while they ran, and on 2026-09-13 19:34:56 it crashed Cortex
        # (python314.dll access violation) mid-dump of the AI stream thread. Hangs are
        # covered by ui_stall_detector, which reads the GUI stack via sys._current_frames.
        log.info(f"[CRASH] faulthandler enabled -> {crash_path}")
    except Exception as e:
        log.debug(f"[CRASH] faulthandler not enabled: {e}")

    # STABILITY ENGINE, The Anti-Crash Guardian
    # Monitors CPU/RAM and gracefully degrades instead of crashing.
    try:
        from src.core.stability_engine import init_stability_engine
        _stability = init_stability_engine()
        log.info("[STABILITY] Anti-Crash Guardian active")
    except Exception as e:
        log.warning(f"[STABILITY] Could not start stability engine: {e}")

    # RSS monitor with graceful degradation: trigger emergency compaction above a
    # threshold so the OS OOM-killer doesn't terminate the IDE.
    _max_rss_mb = 2000  # Default: 2GB soft cap (was 500MB, too low for AI streaming + WebEngine)
    try:
        for _i, _arg in enumerate(sys.argv):
            if _arg == '--max-rss-mb' and _i + 1 < len(sys.argv):
                try:
                    _max_rss_mb = int(sys.argv[_i + 1])
                except ValueError as exc:
                    # The flag was typed and then ignored, so say so instead of
                    # running with a cap the user did not choose.
                    log.warning("[RSS-MONITOR] --max-rss-mb value ignored: %s", exc)
    except Exception as exc:
        log.debug("[RSS-MONITOR] argv scan failed, using default: %s", exc)

    def _start_rss_monitor(max_mb: int) -> None:
        """Start a daemon thread that monitors process RSS and triggers
        emergency compaction when the threshold is exceeded."""
        import threading as _thr
        import gc as _gc
        import time as _time

        def _memory_line(_ps, _proc, rss_mb: float, peak_mb: float) -> str:
            """One cortex.log line: Cortex itself, its child processes, the machine."""
            try:
                _private = getattr(_proc.memory_info(), "private", 0) / (1024 * 1024)
            except Exception:
                _private = 0.0
            _web_n, _web_mb, _other_n, _other_mb = 0, 0.0, 0, 0.0
            try:
                for _ch in _proc.children(recursive=True):
                    try:
                        _mb = _ch.memory_info().rss / (1024 * 1024)
                        if "qtwebengine" in _ch.name().lower():
                            _web_n += 1
                            _web_mb += _mb
                        else:
                            _other_n += 1
                            _other_mb += _mb
                    except Exception:  # silent-ok: a child can exit mid-enumeration
                        continue
            except Exception as exc:
                log.debug("[MEM] child process census failed: %s", exc)
            _vm = _ps.virtual_memory()
            # Never get_agent_bridge() here: it CREATES the bridge when none
            # exists yet, and this is a background thread.
            _busy = "idle"
            _mod = sys.modules.get("src.ai.agent_bridge")
            _b = getattr(_mod, "_AGENT_BRIDGE_INSTANCE", None) if _mod else None
            if _b is not None and getattr(_b, "_agentic_turn_active", False):
                _busy = "AI working"
            return (f"[MEM] Cortex {rss_mb:.0f} MB (private {_private:.0f} MB, peak {peak_mb:.0f} MB, "
                    f"{_proc.num_threads()} threads) | web views {_web_n} x {_web_mb:.0f} MB | "
                    f"other child processes {_other_n} x {_other_mb:.0f} MB | "
                    f"system RAM {_vm.percent:.0f}% used, {_vm.available / 1073741824:.1f} GB free | {_busy}")

        def _monitor() -> None:
            _warned = False
            _peak = 0.0
            _last_gc_request = 0.0
            try:
                import psutil as _ps
                _proc = _ps.Process()
            except Exception:
                return  # psutil not available, can't monitor
            while True:
                try:
                    # Log one [MEM] line every 5 min (owner 2026-09-13) so a crash can be matched
                    # against memory growth. Read/log only, no throttling (owner 2026-07-23).
                    _time.sleep(300.0)
                    try:
                        _rss_mb = _proc.memory_info().rss / (1024 * 1024)
                    except Exception:
                        # Retried in 300s, so one miss is not worth a line. A
                        # persistent one is, and _warn_once says so exactly once.
                        _warn_once("rss_monitor.read",
                                   "[RSS-MONITOR] cannot read this process's RSS")
                        continue
                    _peak = max(_peak, _rss_mb)
                    try:
                        log.info(_memory_line(_ps, _proc, _rss_mb, _peak))
                    except Exception:  # silent-ok: never recurse inside the log call
                        pass

                    if _rss_mb > max_mb:
                        if not _warned:
                            _warned = True
                            log.warning(
                                f"[RSS-MONITOR] Process RSS {_rss_mb:.0f}MB exceeds {max_mb}MB threshold, "
                                f"triggering emergency compaction"
                            )
                        # Request GC on the GUI thread: collecting HERE (daemon thread) can finalize
                        # QObjects on the wrong thread and crash. At most hourly, as this loop used to
                        # run hourly.
                        if _time.time() - _last_gc_request >= 3600.0:
                            _last_gc_request = _time.time()
                            try:
                                from src.core.stability_engine import get_stability_engine
                                get_stability_engine().request_gc()
                            except Exception as exc:
                                log.debug("[RSS-MONITOR] gc request not delivered: %s",
                                          exc)
                    else:
                        if _warned:
                            log.info(
                                f"[RSS-MONITOR] RSS dropped to {_rss_mb:.0f}MB, back under {max_mb}MB threshold"
                            )
                        _warned = False
                except Exception:
                    # A tick that dies quietly is how the [MEM] line stops for
                    # the rest of the session with nothing in the log to say so.
                    _warn_once("rss_monitor.tick",
                               "[RSS-MONITOR] monitoring tick failed")

        _t = _thr.Thread(target=_monitor, daemon=True, name="CortexRSSMonitor")
        _t.start()
        log.info(f"[RSS-MONITOR] Started (threshold={max_mb}MB)")

    try:
        _start_rss_monitor(_max_rss_mb)
    except Exception as _rss_e:
        log.debug(f"[RSS-MONITOR] Could not start: {_rss_e}")

    # HiDPI support is automatic in Qt6
    
    app = QApplication(sys.argv)

    # Qt's C++ warnings (QTextHtmlParser, "JSON message object is missing") go to fd 2
    # directly and bypass Python's sys.stderr, so logger.py can't see them. A Qt
    # message handler drops them on all platforms without redirecting a descriptor,
    # keeping print() and child processes working.
    try:
        from src.utils.logger import install_qt_message_filter
        install_qt_message_filter()
    except Exception as _qtf_exc:
        log.debug("[Logger] Qt message filter not installed: %s", _qtf_exc)

    app.setApplicationName("Cortex AI IDE")
    from src.version import VERSION as _APP_VERSION
    app.setApplicationVersion(_APP_VERSION)
    app.setOrganizationName("Cortex")

    # Bundled typefaces (Inter for the interface, JetBrains Mono for code),
    # before any widget or web page exists, so nothing first paints in a
    # fallback font. See src/ui/fonts.py.
    try:
        from src.ui.fonts import (register_qt_fonts, install_web_fonts,
                                  apply_code_font_at_startup)
        register_qt_fonts()
        # Settings -> Editor -> Font family is Cortex's code font everywhere.
        apply_code_font_at_startup()
        install_web_fonts()
    except Exception as _font_exc:
        log.warning(f"[Fonts] bundled fonts not applied: {_font_exc}")

    # Settings -> Appearance -> Color theme. The native palettes are rewritten
    # here, before any widget exists; web pages get the theme's colours from
    # the shared profile. See src/ui/color_themes.py.
    try:
        from src.ui.color_themes import apply_at_startup, install_web_theme
        apply_at_startup()
        install_web_theme()
    except Exception as _ct_exc:
        log.warning(f"[ColorTheme] not applied: {_ct_exc}")

    # Native right-click menus (including Chromium's) are Qt widgets CSS can't
    # reach; they kept the STARTUP theme because app-wide QSS is applied once at
    # startup and never reapplied (re-polishing web views cost 75+s). Install on
    # the application and style each menu as it's polished, with the live theme.
    try:
        from src.ui.native_menu import install_global_menu_theming
        install_global_menu_theming(app)
    except Exception as _menu_err:
        log.warning(f"[THEME] Global menu theming not installed: {_menu_err}")

    # Global QPalette is the base under what QSS doesn't cover (tooltips, native
    # dialogs, combo popups). Must match the SAVED theme: it used to force dark, so
    # light mode leaked dark chrome. "system" resolves via the OS.
    from PyQt6.QtGui import QPalette, QColor
    try:
        from src.config.settings import get_settings as _get_settings
        _saved_theme = _get_settings().theme or "dark"
    except Exception:
        _saved_theme = "dark"
    try:
        from src.core.file_acl import restrict_in_background
        restrict_in_background()
    except Exception as exc:
        _bootstrap_warn("file_acl", exc)
    if _saved_theme == "system":
        try:
            from src.config.theme_manager import _detect_system_theme
            _saved_theme = _detect_system_theme()
        except Exception:
            _saved_theme = "dark"

    palette = QPalette()
    if _saved_theme == "light":
        palette.setColor(QPalette.ColorRole.Window, QColor("#f5f5f5"))
        palette.setColor(QPalette.ColorRole.WindowText, QColor("#1f2328"))
        palette.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
        palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#ececec"))
        palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#ffffff"))
        palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#1f2328"))
        palette.setColor(QPalette.ColorRole.Text, QColor("#1f2328"))
        palette.setColor(QPalette.ColorRole.Button, QColor("#e8e8e8"))
        palette.setColor(QPalette.ColorRole.ButtonText, QColor("#1f2328"))
        palette.setColor(QPalette.ColorRole.BrightText, QColor("#000000"))
        palette.setColor(QPalette.ColorRole.Link, QColor("#0969da"))
        palette.setColor(QPalette.ColorRole.Highlight, QColor("#cce4ff"))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#1f2328"))
    else:
        palette.setColor(QPalette.ColorRole.Window, QColor("#1e1e1e"))
        palette.setColor(QPalette.ColorRole.WindowText, QColor("#d4d4d4"))
        palette.setColor(QPalette.ColorRole.Base, QColor("#1e1e1e"))
        palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#252526"))
        palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#2d2d2d"))
        palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#d4d4d4"))
        palette.setColor(QPalette.ColorRole.Text, QColor("#d4d4d4"))
        palette.setColor(QPalette.ColorRole.Button, QColor("#2d2d2d"))
        palette.setColor(QPalette.ColorRole.ButtonText, QColor("#d4d4d4"))
        palette.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
        palette.setColor(QPalette.ColorRole.Link, QColor("#4da3ff"))
        palette.setColor(QPalette.ColorRole.Highlight, QColor("#228df2"))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    try:
        from src.ui.color_themes import qpalette_colors
        for _role, _hex in qpalette_colors().items():
            palette.setColor(getattr(QPalette.ColorRole, _role), QColor(_hex))
    except Exception as _pal_exc:
        log.debug(f"[ColorTheme] palette not recoloured: {_pal_exc}")
    app.setPalette(palette)
    log.info(f"[THEME] Base QPalette set for '{_saved_theme}' theme")

    # Set Application Icon (Taskbar/Alt+Tab)
    # Uses pre-generated taskbar_rounded.png (run generate_icons.py once to create it)
    if getattr(sys, 'frozen', False):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    logo_dir = os.path.join(base, "src", "assets", "logo")
    if not os.path.isdir(logo_dir):
        # Fallback: try exe directory
        exe_dir = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.getcwd()
        logo_dir = os.path.join(exe_dir, "src", "assets", "logo")
    if not os.path.isdir(logo_dir):
        # Fallback: try _internal directory (PyInstaller onedir)
        exe_dir = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.getcwd()
        logo_dir = os.path.join(exe_dir, "_internal", "src", "assets", "logo")
    if not os.path.isdir(logo_dir):
        logo_dir = os.path.join(os.getcwd(), "src", "assets", "logo")

    # Prefer pre-generated rounded PNG (crisp, no runtime PIL needed)
    icon_candidates = [
        os.path.join(logo_dir, "taskbar_rounded.png"),
        os.path.join(logo_dir, "taskbar.png"),
        os.path.join(logo_dir, "taskbar.ico"),
    ]

    icon = QIcon()
    for candidate in icon_candidates:
        if os.path.exists(candidate):
            from PyQt6.QtGui import QPixmap
            from PyQt6.QtCore import Qt as QtConst
            pm = QPixmap(candidate)
            if not pm.isNull():
                # Add at multiple sizes for crisp rendering at all DPIs
                for sz in [16, 32, 48, 64, 128, 256]:
                    icon.addPixmap(pm.scaled(sz, sz, QtConst.AspectRatioMode.KeepAspectRatio, QtConst.TransformationMode.SmoothTransformation))
                break

    if not icon.isNull():
        app.setWindowIcon(icon)
        log.info(f"[ICON] Loaded window icon from: {logo_dir}")
    else:
        log.warning(f"[ICON] No icon loaded! Searched: {icon_candidates}")

    # Global font: the interface token (bundled Inter, then system fallbacks).
    # setFamilies keeps the first family Qt has, so the stack works whether
    # or not the bundled file loaded.
    try:
        from src.ui.tokens import TOKENS as _T, family_list as _family_list
        font = QFont()
        font.setFamilies(_family_list(_T['font_ui']))
        font.setPointSize(10)
        app.setFont(font)
    except Exception as e:
        log.warning(f"Could not set the interface font: {e}, using system default")
        font = QFont()
        font.setPointSize(10)
        app.setFont(font)

    # CRITICAL: Install global exception handler to prevent crashes
    def handle_exception(exc_type, exc_value, exc_traceback):
        """Global exception handler to keep IDE running."""
        import traceback
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        error_msg = f"Uncaught exception: {str(exc_value)}\n{''.join(traceback.format_exception(exc_type, exc_value, exc_traceback))}"
        log.critical(error_msg)
        # Don't exit - just log and continue running
    
    sys.excepthook = handle_exception
    
    # CRITICAL: Install threading exception handler to catch errors in background threads
    def handle_threading_exception(args):
        """Handle exceptions in background threads to prevent crashes."""
        import traceback
        if args.exc_type and issubclass(args.exc_type, KeyboardInterrupt):
            return
        error_msg = f"Threading exception in {args.thread}: {str(args.exc_value)}\n{''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))}"
        log.critical(error_msg)
        # Don't exit - just log and continue running
    
    import threading
    threading.excepthook = handle_threading_exception

    log.info("Starting Cortex AI IDE...")
    _profile("pre_window_init")

    # Clean stale Chromium GPU cache on startup: after a crash Chromium leaves
    # corrupted shader cache files whose reload causes heap corruption and access
    # violations next launch. Deleting forces regeneration.
    if sys.platform == 'win32':
        try:
            import shutil as _shutil
            _gpu_cache = Path.home() / ".QtWebEngine" / "GPUCache"
            if _gpu_cache.exists():
                _shutil.rmtree(_gpu_cache, ignore_errors=True)
                log.info("[STARTUP] Cleaned stale Chromium GPU cache")
        except Exception as exc:
            log.debug("[STARTUP] .QtWebEngine GPU cache not cleaned: %s", exc)

    # Pre-warm rg.exe: in frozen builds it lives in _MEIPASS, and running it there
    # triggers Defender scans (5-20s per Grep). Copy to LOCALAPPDATA/Cortex/bin and
    # spawn rg --version once to cache trust, so later calls finish <100ms. Works in
    # dev and frozen builds; the daemon thread never blocks the UI.
    try:
        from src.agent.src.tools.grep_tool.grep_tool import prewarm_ripgrep
        prewarm_ripgrep()
        log.info("[PRE-WARM] ripgrep pre-warm dispatched (daemon thread)")
    except Exception as e:
        log.debug(f"[PRE-WARM] Skipped: {e}")

    # Pre-warm the crash store off the GUI thread: session restore needs it, and the
    # first PRAGMA journal_mode=WAL on cortex.db held the GUI 1.9s (UI-STALL
    # 2026-10-30 14:18:06). Open here so restore finds it ready.
    try:
        import threading as _crash_thr
        from src.core.crash_persistence import get_crash_store
        _crash_thr.Thread(target=get_crash_store, daemon=True,
                          name="crash-store-open").start()
    except Exception as e:
        log.debug(f"[PRE-WARM] Crash store not opened early: {e}")

# Pre-warm pypdfium2: its native PDFium import takes 10-40s on OneDrive-dehydrated
# files and frozen builds. Pre-import in a daemon thread so opening a PDF is just
# a sys.modules lookup.
    try:
        import threading
        def _prewarm_pdfium():
            try:
                import pypdfium2  # noqa: F401
                log.info("[PRE-WARM] pypdfium2 (PDFium) import cached")
            except ImportError:
                log.debug("[PRE-WARM] pypdfium2 not installed, skipping")
        threading.Thread(target=_prewarm_pdfium, daemon=True, name="prewarm-pdfium").start()
    except Exception as e:
        log.debug(f"[PRE-WARM] pypdfium2 pre-warm skipped: {e}")

    # Login gate decided from the SAVED session only (src/core/login_gate.py): no
    # network call, or a slow/unreachable/mid-deploy cortex-ide.app would lock
    # everyone out of an editor that works offline. An expired token still opens the
    # app and refreshes behind the window; the server re-checks every API call, the
    # right place for a revoked session to fail.
    try:
        from src.core.login_gate import evaluate as _gate_eval, refresh_in_background
        _gate = _gate_eval()
        log.info(f"[LoginGate] {_gate.reason}")
        from src.core.login_gate import was_skipped as _gate_skipped
        if _gate.blocked and _gate_skipped():
            # "Skip for now" was chosen earlier: open without an account and
            # do not ask again. Subscription features ask for a sign-in
            # themselves when used.
            log.info("[LoginGate] sign-in skipped earlier, opening without an account")
        elif _gate.blocked:
            from src.ui.dialogs.login_dialog import require_login
            if not require_login():
                log.info("[LoginGate] sign-in cancelled, exiting")
                # Don't sys.exit(): full teardown destroyed the still-running sign-in worker and
                # Qt aborted ("Fatal Python error: Aborted", Linux crash.log 2026-10-30).
                # Use _exit_without_teardown instead.
                _exit_without_teardown(0)
            _gate = _gate_eval()          # re-read what the login just wrote
        if _gate.should_refresh:
            refresh_in_background()
    except SystemExit:
        raise
    except Exception as _gate_err:
        # A broken gate must never be what stops Cortex opening. Log it and
        # continue: the API calls themselves still require a valid token.
        log.error(f"[LoginGate] check failed, continuing unguarded: {_gate_err}",
                  exc_info=True)
    _profile("login_gate")

    window = CortexMainWindow()
    _profile("window_created")
    # window.show() is now called in __init__

    # SHUTDOWN HARDENING, Emergency save on force-kill / crash
    
    _shutdown_saved = False  # Prevent double-save
    _auto_save_seq = [0]     # Mutable counter for debounce (skip if unchanged)
    _last_turn_count = [-1]  # Track turn count to skip redundant saves

    def _emergency_save(reason: str = "unknown") -> None:
        """Save agent state + settings immediately. Idempotent, skips if already saved."""
        nonlocal _shutdown_saved
        if _shutdown_saved:
            return
        _shutdown_saved = True

        # ── 1. Save agent state snapshot ──
        try:
            from src.core.agent_session_manager import save_snapshot
            from src.ai.agent_bridge import get_agent_bridge
            bridge = get_agent_bridge()
            if bridge is not None:
                save_snapshot(bridge)
                log.info(f"[SHUTDOWN] Agent state saved (reason: {reason})")
        except Exception as e:
            log.warning(f"[SHUTDOWN] Failed to save agent state: {e}")

        # ── 2. Flush settings ──
        try:
            from src.config.settings import get_settings
            settings = get_settings()
            if hasattr(settings, 'sync'):
                settings.sync()
            elif hasattr(settings, 'save'):
                settings.save()
            log.info(f"[SHUTDOWN] Settings flushed (reason: {reason})")
        except Exception as e:
            log.warning(f"[SHUTDOWN] Failed to flush settings: {e}")

        # Persist chat history so chats survive any crash. Skip if main_window.closeEvent
        # already saved + flushed DB (avoids duplicate racing JS saves that lose
        # messages); that is the normal clean close, closeEvent then aboutToQuit.
        if getattr(window, '_shutdown_save_done', False):
            log.debug(f"[SHUTDOWN] Chat already saved by closeEvent, skipping (reason: {reason})")
        else:
            _chat_saved = False
            try:
                if window and hasattr(window, '_ai_chat') and window._ai_chat:
                    try:
                        window._ai_chat.run_javascript(
                            "if(window.saveProjectChats) saveProjectChats(window.chats);"
                        )
                        log.info(f"[SHUTDOWN] Chat persistence via JS (reason: {reason})")
                        _chat_saved = True
                    except Exception as exc:
                        # Chromium may already be dead. The DB fallback below
                        # covers it, so this is the reason it was needed.
                        log.debug("[SHUTDOWN] JS chat save failed, using fallback: %s",
                                  exc)

                # Direct DB fallback, works even when Chromium is dead
                if not _chat_saved:
                    try:
                        from src.ai.agent_bridge import get_agent_bridge
                        bridge = get_agent_bridge()
                        if bridge is not None:
                            saved = bridge.save_conversation_to_db()
                            if saved:
                                log.info(f"[SHUTDOWN] Chat persistence via direct DB (reason: {reason})")
                                _chat_saved = True
                    except Exception as e:
                        log.warning(f"[SHUTDOWN] Direct DB chat save failed: {e}")

                if not _chat_saved:
                    log.warning(f"[SHUTDOWN] Chat persistence FAILED, chats may be lost (reason: {reason})")
            except Exception as e:
                log.warning(f"[SHUTDOWN] Failed to trigger chat persistence: {e}")

        # ── 4. Register with stability engine for future emergency saves ──
        try:
            from src.core.stability_engine import get_stability_engine
            engine = get_stability_engine()
            engine.register_callback("emergency_save_main", lambda: _emergency_save("stability_engine"))
        except Exception as exc:
            # Without this the stability engine cannot trigger an emergency
            # save on memory pressure, which is the whole point of it.
            log.warning("[SHUTDOWN] emergency-save callback not registered: %s", exc)

    def _auto_save_tick() -> None:
        """Periodic background save, fires every 30s when IDE is idle."""
        try:
            from src.ai.agent_bridge import get_agent_bridge
            bridge = get_agent_bridge()
            if bridge is None:
                return
            # Skip if an LLM call is in progress (avoid race conditions)
            if getattr(bridge, '_streaming', None) and getattr(bridge._streaming, '_active', False):
                return
            # Skip if no new turns since last save
            current_turn = getattr(bridge, '_tool_turn_count', 0)
            if current_turn == _last_turn_count[0]:
                return
            _last_turn_count[0] = current_turn
            _auto_save_seq[0] += 1
            from src.core.agent_session_manager import save_snapshot
            save_snapshot(bridge)
            log.debug(f"[AUTO-SAVE #{_auto_save_seq[0]}] Agent state snapshot saved (turn {current_turn})")
        except Exception as e:
            log.debug(f"[AUTO-SAVE] Skipped: {e}")

    # ── Qt aboutToQuit, fires when event loop is ending (catches more scenarios) ──
    app.aboutToQuit.connect(lambda: _emergency_save("aboutToQuit"))

    # ── Periodic auto-save timer, every 30 seconds ──
    _auto_save_timer = QTimer()
    _auto_save_timer.timeout.connect(_auto_save_tick)
    _auto_save_timer.start(30_000)  # 30 seconds
    log.info("[AUTO-SAVE] Periodic snapshot timer started (every 30s)")

    # Prune the tool-result cache: cleanup_old_results() existed but had no caller,
    # so the cache grew to 468 files / 1,126 MB in %APPDATA%\Cortex\tool-results-cache
    # on a machine with under 1GB free RAM. Its 24h retention removed 467, so the
    # policy was right and only lacked a caller. Defer 5s (past first frame): it
    # stats every file and startup is already slow.
    def _prune_tool_cache():
        try:
            from src.ai.tool_result_storage import cleanup_old_results
            n = cleanup_old_results()
            if n:
                log.info(f"[CACHE] Pruned {n} tool-result file(s) older than 24h")
        except Exception as e:
            log.debug(f"[CACHE] Tool-result prune skipped: {e}")

    QTimer.singleShot(5_000, _prune_tool_cache)

    # Stability pump runs on the GUI thread: the monitor only SETS flags
    # (stability_engine._handle_pressure), while gc.collect() and saves must run
    # here. On the monitor thread they held the GIL mid-repaint (freeze) and could
    # finalize QObjects from the wrong thread (crash).
    def _stability_pump() -> None:
        # Both jobs below block the GUI and are triggered by memory pressure, exactly
        # what a running agent creates (typing froze 2.2s after "Pressure snapshot").
        # They stay on the GUI thread; what changes is WHEN: never mid-turn, never
        # both in one tick. Delaying a snapshot one tick costs nothing; freezing while
        # someone types loses a keystroke.
        import time as _t
        try:
            from src.core.stability_engine import get_stability_engine
            _engine = get_stability_engine()

            # Defer entirely while a turn is in flight; the engine's flags are sticky, so
            # nothing is lost. Check _agentic_turn_active, NOT the worker's _is_running:
            # that stays true for the worker's whole life and would disable this permanently.
            try:
                from src.ai.agent_bridge import get_agent_bridge
                _b = get_agent_bridge()
                if _b is not None and getattr(_b, '_agentic_turn_active', False):
                    return
            except Exception:  # silent-ok: the bridge may not exist this early
                pass

            if _engine.consume_gc_request():
                import gc as _gc
                _t0 = _t.perf_counter()
                _gc.collect()
                _dt = (_t.perf_counter() - _t0) * 1000
                if _dt > 250:
                    log.warning("[STABILITY] gc.collect() held the GUI thread "
                                "%.0fms", _dt)
                return          # one job per tick, the next runs in 15s

            if _engine.consume_save_request():
                try:
                    from src.core.agent_session_manager import save_snapshot
                    from src.ai.agent_bridge import get_agent_bridge
                    _bridge = get_agent_bridge()
                    if _bridge is not None:
                        _t0 = _t.perf_counter()
                        save_snapshot(_bridge)
                        _dt = (_t.perf_counter() - _t0) * 1000
                        log.info("[STABILITY] Pressure snapshot saved "
                                 "(GUI thread, %.0fms)", _dt)
                        if _dt > 250:
                            log.warning("[STABILITY] snapshot held the GUI "
                                        "thread %.0fms", _dt)
                except Exception as _e:
                    log.debug(f"[STABILITY] Pressure snapshot skipped: {_e}")
        except Exception:
            # Runs on a 60s timer, so this is throttled: a pump that fails
            # every tick would otherwise mean memory pressure is never acted
            # on, with nothing in the log.
            _warn_once("stability_pump", "[STABILITY] GUI-thread pump failed")

    _stability_pump_timer = QTimer()
    _stability_pump_timer.timeout.connect(_stability_pump)
    # 15s, not 5s: the monitor thread only sets these flags every 30s and each
    # protective action is itself throttled to 30-60s, so a 5s pump was two
    # wasted GUI-thread wakeups out of every three.
    _stability_pump_timer.start(60_000)  # 60s, monitor sets flags at most hourly now
    log.info("[STABILITY] GUI-thread pump started (every 5s)")

    # Crash heartbeat: write a file every 3s during normal operation. If startup
    # finds it without a clean-shutdown marker, the IDE crashed and can offer
    # session recovery.
    _heartbeat_path = crash_dir / "heartbeat.lock"
    _clean_shutdown_path = crash_dir / "clean_shutdown.marker"
    # Check if we had a clean shutdown last time
    _had_clean_shutdown = _clean_shutdown_path.exists()
    
    # Mark as unclean on startup (will be cleared on clean exit)
    try:
        _heartbeat_path.write_text(str(time.time()))
        if _clean_shutdown_path.exists():
            _clean_shutdown_path.unlink()
    except Exception as exc:
        # Without this write, an unclean shutdown is indistinguishable from a
        # clean one and the recovery offer never appears.
        log.debug("[HEARTBEAT] initial write failed, crash detection limited: %s", exc)

    def _heartbeat_tick() -> None:
        """Write heartbeat every 3 seconds to track liveness."""
        try:
            _heartbeat_path.write_text(str(time.time()))
        except Exception:  # silent-ok: retried every 30s by its own timer
            pass

    _heartbeat_timer = QTimer()
    _heartbeat_timer.timeout.connect(_heartbeat_tick)
    _heartbeat_timer.start(30_000)  # Every 30 seconds
    log.info("[HEARTBEAT] Crash heartbeat started (every 30s)")

    # ── atexit handler, always save state on clean exit ──
    import atexit as _atexit

    def _atexit_clean_shutdown() -> None:
        # Release the single-instance mutex
        try:
            import ctypes
            # Find and close the mutex handle for this process
            _h = ctypes.windll.kernel32.OpenMutexW(0x00100000, False, "Global\\CortexAIAgentIDE_v1")
            if _h:
                ctypes.windll.kernel32.CloseHandle(_h)
        except Exception:  # silent-ok: process is ending, the handle dies with it
            pass

        # Release the POSIX single-instance lock. The kernel drops it when the
        # process exits anyway; closing it here keeps both branches symmetric
        # and lets a later launch inside the same session acquire it at once.
        try:
            from src.core.instance_ipc import release_instance_lock
            release_instance_lock(globals().get('_CORTEX_LOCK_HANDLE'))
        except Exception:  # silent-ok: process is ending
            pass
        """Mark clean shutdown so next startup knows we didn't crash."""
        try:
            _heartbeat_path.unlink(missing_ok=True)
            _clean_shutdown_path.write_text("clean")
        except Exception as exc:
            # The marker decides whether the next launch offers recovery, so a
            # failure here produces a false "Cortex crashed" on every start.
            log.debug("[SHUTDOWN] clean-shutdown marker not written: %s", exc)
    from src.utils.exit_hooks import register as _register_exit_hook
    _register_exit_hook(_atexit_clean_shutdown)
    log.info("[SHUTDOWN] atexit clean-shutdown handler registered")

    # ── OS signal handlers (SIGTERM, SIGINT) for terminal-based kills ──
    def _signal_handler(signum, frame):
        sig_name = signal.Signals(signum).name
        log.warning(f"[SHUTDOWN] Received {sig_name}, performing emergency save...")
        _emergency_save(sig_name)
        # Stop the timer to prevent re-entry
        try:
            _auto_save_timer.stop()
        except Exception:  # silent-ok: the quit below still runs
            pass
        # Don't sys.exit(0): Qt runs this handler inside an active callback (main_window.
        # event, a streaming slot) and SystemExit triggers full teardown, destroying the
        # chat's render thread and aborting (Linux crash.log 2026-10-31/11-03/11-19).
        # Ask Qt to quit so app.exec() returns, aboutToQuit stops threads, and main()
        # exits via _exit_without_teardown. A 5s watchdog ends a stuck loop.
        try:
            _qapp = QApplication.instance()
            if _qapp is not None:
                _qapp.quit()
        except Exception as exc:
            log.debug("[SHUTDOWN] quit request failed: %s", exc)

        def _force_exit():
            time.sleep(5)
            log.warning("[SHUTDOWN] event loop did not stop after %s; exiting", sig_name)
            _exit_without_teardown(0)

        threading.Thread(target=_force_exit, daemon=True, name="signal-exit").start()

    try:
        signal.signal(signal.SIGTERM, _signal_handler)
        signal.signal(signal.SIGINT, _signal_handler)
        log.info("[SHUTDOWN] SIGTERM/SIGINT handlers installed")
    except Exception as e:
        log.warning(f"[SHUTDOWN] Could not install signal handlers: {e}")

    # CLI paths: double-click on an associated file, "Open with Cortex IDE" on a
    # file/folder, or a drop on the icon. First folder becomes the project, every
    # file opens in a tab; later launches hand paths over via src/core/instance_ipc.
    def _open_launch_paths(paths):
        folder_opened = False
        for p in paths:
            if os.path.isdir(p) and not folder_opened:
                folder_opened = True
                window._open_folder_programmatic(p)
            elif os.path.isfile(p):
                window._open_file(p)

    _argv_paths = [a for a in sys.argv[1:] if not a.startswith('--') and os.path.exists(a)]
    if _argv_paths:
        QTimer.singleShot(200, lambda: _open_launch_paths(_argv_paths))

    from PyQt6.QtCore import QObject, pyqtSignal

    class _OpenRelay(QObject):
        # Emitted on the listener thread, delivered on the GUI thread.
        paths_received = pyqtSignal(list)
        activate_requested = pyqtSignal()

    def _on_forwarded_paths(paths):
        _open_launch_paths(paths)
        if window.isMinimized():
            window.showNormal()
        window.raise_()
        window.activateWindow()

    _open_relay = _OpenRelay()
    _open_relay.paths_received.connect(_on_forwarded_paths)
    # A second launch that only wants the window back (no files) lands here.
    _open_relay.activate_requested.connect(window.restore_from_background)
    window._open_relay = _open_relay  # keep it alive with the window
    try:
        from src.core.instance_ipc import start_listener
        start_listener(
            _open_relay.paths_received.emit,
            _open_relay.activate_requested.emit,
        )
    except Exception as e:
        log.warning(f"[OpenWith] could not start the listener: {e}")

    log.info("Application ready. Entering event loop...")
    _profile("event_loop_entry")
    from src.utils.startup_profiler import summary as _profile_summary
    QTimer.singleShot(3000, _profile_summary)  # Print summary after 3s to catch deferred init
    
    
    # Simple timer to prove the loop is at least starting (debug only)
    QTimer.singleShot(1000, lambda: log.debug("Main: Loop is ALIVE! (1s check)"))
    QTimer.singleShot(2000, lambda: log.debug("Main: Loop is ALIVE! (2s check)"))
    QTimer.singleShot(3000, lambda: log.debug("Main: Loop is ALIVE! (3s check)"))
    
    try:
        # Freeze the startup object graph before the event loop: the stability pump's
        # pressure-triggered gc.collect() held the GUI 3041ms (2026-10-27 13:37:25),
        # walking every long-lived Qt/bridge object at 1.3GB resident. gc.freeze() moves
        # them to a permanent generation later collections skip, so collect only sweeps
        # what the session created after this point. No behaviour change.
        try:
            import gc as _gc
            _gc.collect()
            _frozen_n = _gc.freeze()
            log.info("[STABILITY] gc.freeze(): %d startup objects parked out "
                     "of later collections", _frozen_n)
        except Exception as _gc_exc:
            log.debug("[STABILITY] gc.freeze() skipped: %s", _gc_exc)

        log.info("Calling app.exec()...")
        # Force a faulthandler dump NOW so we capture the state right before
        # any potential crash during the first Chromium paint
        try:
            import faulthandler as _fh
            _fh.dump_traceback(file=_crash_fp, all_threads=True)
            _crash_fp.write("\n--- Pre-app.exec() dump (all threads alive) ---\n")
            _crash_fp.flush()
        except Exception as exc:
            # A missing pre-exec dump means a native crash leaves no stack.
            log.debug("[CRASH] pre-app.exec() dump skipped: %s", exc)
        # Debug: check if window is visible
        log.info(f"Window is visible: {window.isVisible()}")
        log.info(f"Window is active: {window.isActiveWindow()}")
        log.info(f"Window geometry: {window.geometry()}")
        
        res = app.exec()
        log.info(f"Application exited with code {res}")
        _exit_without_teardown(res)
    except Exception as e:
        log.critical(f"FATAL EXCEPTION in main loop: {e}", exc_info=True)
        # Same reason as the signal handler: a full teardown here crashes in
        # native code and hides the real error behind an abort.
        _exit_without_teardown(1)


def _exit_without_teardown(code: int) -> None:
    """Leave after the event loop, skipping Python's object teardown.

    sys.exit() made the interpreter destroy every PyQt wrapper in arbitrary
    order while the Qt objects were already gone: a segfault in
    sip_api_get_address under Py_Exit on most closes (6 identical traces
    2026-10-17..20). Everything Cortex must do at exit has run by now
    (closeEvent/aboutToQuit save the chat and state); the atexit hooks
    (src/utils/exit_hooks.py) run here, logs flush, and the process ends.
    """
    try:
        from src.utils.exit_hooks import run_all
        run_all()                      # Cortex's own hooks only, not PyQt's
    except Exception:  # silent-ok: process is ending, logging may already be closed
        pass
    try:
        logging.shutdown()
    except Exception:  # silent-ok: process is ending, nothing left to report to
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # silent-ok: process is ending, os._exit follows
            pass
    os._exit(int(code) if isinstance(code, int) else 0)


if __name__ == "__main__":
    main()
