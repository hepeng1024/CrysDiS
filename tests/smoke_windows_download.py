"""Launch a trusted Windows release ZIP with simulated internet marks on its GUI libraries."""
import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import tempfile
import time
from zipfile import ZipFile

import psutil


ZONE = b"[ZoneTransfer]\r\nZoneId=3\r\n"


def mark_download(bundle):
    internal = bundle / "_internal"
    webview = internal / "webview/lib"
    files = {
        bundle / "CrysDiS.exe.config",
        internal / "pythonnet/runtime/Python.Runtime.dll",
        internal / "clr_loader/ffi/dlls/amd64/ClrLoader.dll",
        webview / "Microsoft.Web.WebView2.Core.dll",
        webview / "Microsoft.Web.WebView2.WinForms.dll",
        *webview.rglob("*.dll"),
    }
    streams = []
    for path in sorted(files):
        if not path.is_file():
            raise FileNotFoundError(path)
        stream = Path(str(path) + ":Zone.Identifier")
        stream.write_bytes(ZONE)
        streams.append(stream)
    return streams


def isolated_environment(profile):
    env = {key: value for key, value in os.environ.items() if not key.startswith(
        ("CRYSDIS_", "_PYI_", "PYTHON", "CONDA", "WEBVIEW2_", "PYWEBVIEW_", "NICEGUI_"))}
    system = Path(env["SYSTEMROOT"])
    env["PATH"] = os.pathsep.join(map(str, (system / "System32", system, system / "System32/Wbem")))
    for key, folder in {
        "HOME": "user", "USERPROFILE": "user", "APPDATA": "roaming", "LOCALAPPDATA": "local",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA": "local", "TEMP": "temp", "TMP": "temp",
        "MPLCONFIGDIR": "mpl", "NUMBA_CACHE_DIR": "numba", "WEBVIEW2_USER_DATA_FOLDER": "webview",
    }.items():
        path = profile / folder
        path.mkdir(parents=True, exist_ok=True)
        env[key] = str(path)
    return env


def close_window(pid, recovery):
    # Another CrysDiS session can be open on the desktop. Only close this test's window.
    title = "CrysDiS startup problem" if recovery else "CrysDiS"
    # Send WM_COMMAND / IDNO to decline browser mode, or WM_CLOSE to the native window.
    message, command = (0x0111, 7) if recovery else (0x0010, 0)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    find = user32.FindWindowExW
    find.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    find.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    hwnd = None
    while hwnd := find(None, hwnd, None, title):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            if not user32.PostMessageW(hwnd, message, command, 0):
                raise ctypes.WinError(ctypes.get_last_error())
            return True
    return False


def has_webview(children):
    for process in children:
        try:
            if process.name().lower() == "msedgewebview2.exe":
                return True
        except psutil.NoSuchProcess:
            continue
    return False


def read_logs(directory):
    return {int(path.stem.split("-")[1]): path.read_text(encoding="utf-8", errors="replace")
            for path in directory.glob("startup-*.log")}


def check_launch(executable, profile, *, expected_error=None):
    env = isolated_environment(profile)
    logs = profile / "local/CrysDiS/logs"
    app = psutil.Popen([str(executable)], cwd=profile, env=env)
    owned = {app.pid: app}
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if app.poll() is not None:
                raise RuntimeError(f"Application exited early with code {app.returncode}")
            children = app.children(recursive=True)
            owned.update((p.pid, p) for p in children)
            records = read_logs(logs)
            parent = records.get(app.pid, "")
            dialogs = [pid for pid, log in records.items() if pid in owned and "role=recovery-dialog" in log]
            if dialogs:
                assert expected_error, "Marked release opened the recovery dialog"
                if close_window(dialogs[0], recovery=True):
                    break
            elif "Native startup acknowledged (shown and loaded)" in parent:
                assert not expected_error, "Negative control unexpectedly opened the native window"
                workers = [pid for pid, log in records.items() if pid in owned and "Native page loaded" in log]
                if workers and has_webview(children) and close_window(workers[0], recovery=False):
                    break
            time.sleep(.2)
        else:
            raise TimeoutError("Did not find the expected CrysDiS window")
        _, survivors = psutil.wait_procs(list(owned.values()), timeout=35)
        assert not survivors, survivors
        assert "INFO crysdis.startup: NiceGUI ready to go" in parent
        assert "ERROR crysdis.startup: NiceGUI ready to go" not in parent
        combined = "\n".join(read_logs(logs).values())
        assert combined.count("role=recovery-dialog") == int(expected_error is not None)
        assert "Desktop mode=browser" not in combined
        assert "Microsoft.Web.WebView2.Core.dll ZoneId=3" in combined
        assert "Microsoft.Web.WebView2.WinForms.dll ZoneId=3" in combined
        if expected_error:
            assert "GUI configuration CrysDiS.exe.config present=False" in combined
            assert expected_error in combined
            assert "Windows marked this file as downloaded" in combined
        else:
            assert "GUI configuration CrysDiS.exe.config present=True" in combined
            assert "Python.Runtime.dll ZoneId=3" in combined
            assert "Native window closed" in combined
    except Exception:
        for path in logs.glob("startup-*.log"):
            print(path.name, path.read_text(encoding="utf-8", errors="replace"))
        raise
    finally:
        for process in reversed(list(owned.values())):
            try:
                if process.is_running():
                    process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(list(owned.values()), timeout=10)


def check_zip(archive):
    with tempfile.TemporaryDirectory(prefix="CrysDiS 晶體 ") as directory:
        root = Path(directory)
        with ZipFile(archive) as release:
            release.extractall(root)
        bundle = root / "CrysDiS"
        streams = mark_download(bundle)
        check_launch(bundle / "CrysDiS.exe", root / "profile")
        for stream in streams:
            assert stream.read_bytes() == ZONE, stream
        print(f"PASS: native window shown, loaded and closed with {len(streams)} download marks intact", flush=True)

        # Leave the marks in place and change just the config in this disposable extraction.
        (bundle / "CrysDiS.exe.config").rename(root / "withheld.config")
        check_launch(bundle / "CrysDiS.exe", root / "control",
                     expected_error="Failed to resolve Python.Runtime.Loader.Initialize")
        print("PASS: without the config, Python.Runtime failed and declining recovery exited cleanly")

        # Reproduce the second reported failure after the bridge could load.
        bridge = bundle / "_internal/pythonnet/runtime/Python.Runtime.dll"
        original = bridge.rename(root / "marked-bridge.dll")
        bridge.write_bytes(original.read_bytes())
        check_launch(bundle / "CrysDiS.exe", root / "webview-control",
                     expected_error=".NET could not load Microsoft.Web.WebView2.Core.dll or a dependency (0x80131515)")
        print("PASS: detected the WebView2 origin restriction and exited after declining recovery")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    check_zip(parser.parse_args().archive)
