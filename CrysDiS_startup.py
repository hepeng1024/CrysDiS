"""Lightweight desktop diagnostics; safe to import before frozen worker dispatch."""
from __future__ import annotations

import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import threading
import time


VERSION = "0.3.0"
_logger = logging.getLogger("crysdis.startup")
_log_path: Path | None = None
_fault_file = None


def desktop_enabled() -> bool:
    return bool(getattr(sys, "frozen", False)) or os.environ.get("CRYSDIS_DESKTOP") == "1"


class _LogStream:
    def __init__(self, level: int):
        self.level = level

    def isatty(self) -> bool:
        return False

    def write(self, message: str) -> int:
        if message.strip():
            _logger.log(self.level, "%s", message.rstrip())
        return len(message)

    def flush(self) -> None:
        pass


def initialize() -> None:
    global _log_path, _fault_file
    if _log_path is not None or not desktop_enabled():
        return
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Logs"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    directory = base / "CrysDiS/logs"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(directory / f"startup-{os.getpid()}.log",
                                      maxBytes=2_000_000, backupCount=1, encoding="utf-8")
    except OSError:
        directory = Path(tempfile.mkdtemp(prefix="crysdis-logs-"))
        handler = RotatingFileHandler(directory / f"startup-{os.getpid()}.log",
                                      maxBytes=2_000_000, backupCount=1, encoding="utf-8")
    _log_path = Path(handler.baseFilename)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _logger.setLevel(logging.INFO)
    logging.getLogger().addHandler(handler)
    # Windowed PyInstaller executables have no standard streams.
    if sys.stdout is None:
        sys.stdout = _LogStream(logging.INFO)
    if sys.stderr is None:
        sys.stderr = _LogStream(logging.ERROR)
    previous_hook = sys.excepthook

    def exception_hook(kind, value, traceback):
        _logger.error("Unhandled exception", exc_info=(kind, value, traceback))
        previous_hook(kind, value, traceback)

    sys.excepthook = exception_hook
    previous_thread_hook = threading.excepthook

    def thread_hook(args):
        _logger.error("Unhandled thread exception", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        previous_thread_hook(args)

    threading.excepthook = thread_hook
    _fault_file = (directory / f"stacks-{os.getpid()}.log").open("a", encoding="utf-8")
    faulthandler.enable(file=_fault_file)
    if os.environ.get("CRYSDIS_DIAGNOSTICS") == "1":
        faulthandler.dump_traceback_later(startup_timeout(), file=_fault_file)
    role = "worker" if any(a.startswith("--multiprocessing") for a in sys.argv) else "application"
    if "--abtem-worker" in sys.argv:
        role = "abtem-worker"
    elif "--batch-worker" in sys.argv:
        role = "batch-worker"
    elif "--batch" in sys.argv:
        role = "batch-runner"
    elif "--startup-error" in sys.argv:
        role = "recovery-dialog"
    # Do not record arbitrary command arguments (which may contain user paths/data).
    _logger.info("v%s pid=%s parent=%s frozen=%s role=%s python=%s", VERSION, os.getpid(),
                 os.getppid(), bool(getattr(sys, "frozen", False)), role, sys.version.split()[0])
    for key in ("CRYSDIS_NATIVE", "PYTHONNET_RUNTIME", "PYWEBVIEW_GUI"):
        if key in os.environ:
            _logger.info("%s=%s", key, os.environ[key])
    _logger.info("WebView2 overrides present: %s", ", ".join(k for k in os.environ if k.startswith("WEBVIEW2_")))
    if role == "application":
        os.environ["CRYSDIS_SOURCE_ENTRY"] = str(Path(sys.argv[0]).resolve())
        os.environ["CRYSDIS_STARTUP_RUN"] = f"{os.getpid()}-{time.time_ns()}"


def startup_timeout() -> float:
    try:
        return max(5., float(os.environ.get("CRYSDIS_STARTUP_TIMEOUT", "60")))
    except ValueError:
        return 60.


def stage(message: str) -> None:
    _logger.info("%s", message)


def ready(message: str) -> None:
    stage(message)
    if _fault_file is not None:
        faulthandler.cancel_dump_traceback_later()


def external_environment() -> dict[str, str]:
    env = dict(os.environ)
    # Our launcher records the value *before* it and PyInstaller prepend bundle paths.
    if sys.platform.startswith("linux") and getattr(sys, "frozen", False):
        old = env.get("CRYSDIS_SYSTEM_LIBRARY_PATH", env.get("LD_LIBRARY_PATH_ORIG", ""))
        if old:
            env["LD_LIBRARY_PATH"] = old
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def application_command(*args: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, os.environ.get("CRYSDIS_SOURCE_ENTRY", str(Path(__file__).with_name("CrysDiS.py"))), *args]


def open_linux_browser(url: str) -> None:
    """Open the system browser without leaking bundled C++/GLib libraries into it."""
    from urllib.request import urlopen
    for _ in range(120):
        try:
            with urlopen(url, timeout=1):
                break
        except OSError:
            time.sleep(.25)
    else:
        stage(f"Browser launch skipped: server did not become ready. URL={url}")
        return
    opener = shutil.which("xdg-open")
    if opener is None:
        stage(f"No xdg-open found. Open this URL manually: {url}")
        print(f"Open CrysDiS in your browser: {url}", flush=True)
        return
    try:
        result = subprocess.run([opener, url], env=external_environment(), check=False)
        stage(f"System browser launcher exited with {result.returncode}; URL={url}")
    except OSError:
        _logger.exception("System browser launch failed; open %s manually", url)


def recovery_dialog(message: str) -> None:
    """Runs on the main thread of a separate, lightweight process."""
    initialize()
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        use_browser = messagebox.askyesno(
            "CrysDiS startup problem", message + "\n\nOpen a new browser-mode session instead? "
            "This failed native-window attempt will close.", parent=root)
        root.destroy()
        if use_browser:
            env = dict(os.environ, CRYSDIS_NATIVE="0", CRYSDIS_DESKTOP="1", PYINSTALLER_RESET_ENVIRONMENT="1")
            subprocess.Popen(application_command(), env=env, start_new_session=sys.platform != "win32")
    except Exception:
        _logger.exception("Could not display recovery dialog. Restart with CRYSDIS_NATIVE=0. %s", message)


def show_failure(message: str) -> bool:
    # The worker exception path and parent's watchdog can fail concurrently.
    # Only one of them should offer recovery for this launch.
    if _log_path is not None and os.environ.get("CRYSDIS_STARTUP_RUN"):
        token = "".join(c for c in os.environ["CRYSDIS_STARTUP_RUN"] if c.isdigit() or c == "-")
        try:
            with (_log_path.parent / f"recovery-{token}.lock").open("x"):
                pass
        except FileExistsError:
            stage("Recovery is already being offered for this launch")
            return False
        except OSError:
            _logger.exception("Could not coordinate recovery prompt")
    message += f"\n\nLogs: {_log_path.parent if _log_path else 'unavailable'}\nRecovery: restart with CRYSDIS_NATIVE=0."
    _logger.error("%s", message)
    try:
        subprocess.run(application_command("--startup-error", message),
                       env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"), check=False)
    except OSError:
        _logger.exception("Could not start recovery dialog")
    return True


def _download_zone(path: Path) -> str:
    """Read only ZoneId. The same stream can contain private download URLs."""
    try:
        path.stat()
    except FileNotFoundError:
        return "missing file"
    except OSError:
        return "unknown"
    try:
        with open(f"{path}:Zone.Identifier", "rb") as stream:
            for line in stream.read(4096).splitlines():
                key, _, value = line.partition(b"=")
                if key.strip().lower() == b"zoneid" and value.strip().isdigit():
                    return value.strip().decode("ascii")
    except FileNotFoundError:
        return "no mark observed"
    except OSError:
        pass
    return "unknown"


def _windows_assembly_zones() -> dict[str, str]:
    """Record the packaged GUI's managed dependencies without changing any files."""
    if sys.platform != "win32" or not hasattr(sys, "_MEIPASS"):
        return {}
    config = Path(sys.executable + ".config")
    try:
        stage(f"GUI configuration {config.name} present={config.is_file()}")
    except OSError:
        stage(f"Could not check {config.name}")
    internal = Path(sys._MEIPASS)
    assemblies = (
        internal / "pythonnet/runtime/Python.Runtime.dll",
        internal / "webview/lib/Microsoft.Web.WebView2.Core.dll",
        internal / "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
    )
    zones = {dll.name: _download_zone(dll) for dll in assemblies}
    for name, zone in zones.items():
        stage(f"{name} ZoneId={zone}")
    return zones


def _native_failure_message(error: Exception, zones: dict[str, str]) -> str:
    details = str(error)
    for name, zone in zones.items():
        if name not in details:
            continue
        if zone == "missing file":
            reason = f"The package is missing {name}."
        elif "0x80131515" in details:
            reason = f".NET could not load {name} or a dependency (0x80131515)."
        elif "Failed to resolve Python.Runtime.Loader.Initialize" in details:
            reason = f"The native window could not initialize {name}."
        else:
            break
        if zone == "3":
            reason += " Windows marked this file as downloaded, which may restrict loading."
        return (reason + "\n\nExtract the complete trusted Windows ZIP into a new local folder. "
                "Keep CrysDiS.exe.config beside CrysDiS.exe.")
    return "The native window could not start. The startup log contains the backend error."


def native_window_worker(*args, **kwargs) -> None:
    """Picklable NiceGUI worker wrapper; no scientific application imports."""
    initialize()
    stage("Native worker entered; importing native backend")
    zones = _windows_assembly_zones()
    window = None
    try:
        from nicegui.native import native_mode
        import webview
        create_window = webview.create_window

        def instrumented_window(*window_args, **window_kwargs):
            nonlocal window
            stage("Creating native window")
            window = create_window(*window_args, **window_kwargs)
            if window is not None:
                window.events.shown += lambda: stage("Native window shown")
                window.events.loaded += lambda: ready("Native page loaded")
                window.events.closed += lambda: stage("Native window closed")
            return window

        webview.create_window = instrumented_window
        try:
            original = getattr(native_mode, "_crysdis_original_open_window", native_mode._open_window)
            original(*args, **kwargs)
        finally:
            webview.create_window = create_window
    except Exception as error:
        _logger.exception("Native-window worker failed")
        # NiceGUI starts its method thread before webview.start(). A backend
        # import failure would leave it waiting forever for the close event.
        if window is not None and not window.events.closed.is_set():
            window.events.closed.set()
        show_failure(_native_failure_message(error, zones))
        raise


def configure_native(app) -> None:
    from nicegui.native import native_mode
    # Keep the dependency unchanged; replace only its picklable Process target.
    if not hasattr(native_mode, "_crysdis_original_open_window"):
        native_mode._crysdis_original_open_window = native_mode._open_window
    native_mode._open_window = native_window_worker
    completed = threading.Event()
    shown = threading.Event()
    loaded = threading.Event()

    def acknowledge(event: threading.Event, description: str) -> None:
        event.set()
        stage(description)
        if shown.is_set() and loaded.is_set():
            completed.set()
            ready("Native startup acknowledged (shown and loaded)")

    app.native.on("shown", lambda: acknowledge(shown, "Parent received native shown"))
    app.native.on("loaded", lambda: acknowledge(loaded, "Parent received native loaded"))
    app.native.on("closed", completed.set)
    app.on_shutdown(completed.set)

    def watch() -> None:
        if not completed.wait(startup_timeout()):
            if _fault_file is not None and os.environ.get("CRYSDIS_DIAGNOSTICS") == "1":
                faulthandler.dump_traceback(file=_fault_file)
            offered = show_failure("The native window did not report both shown and loaded within the startup timeout. "
                                   "A running localhost server alone does not mean that the window opened.")
            from nicegui import core
            if offered and core.loop is not None and not completed.is_set():
                core.loop.call_soon_threadsafe(app.shutdown)

    threading.Thread(target=watch, name="crysdis-native-startup", daemon=True).start()
