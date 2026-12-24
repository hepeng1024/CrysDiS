# CrysDiS Windows Packaging Handoff

**Windows update, December 10, 2026.** For the current build and extraction
commands, see [Windows Desktop Package](PACKAGING.md#windows-desktop-package).
The checkout now has nine application modules, including `CrysDiS_scene.py`.
`package_windows.ps1` builds a windowed GUI and a console batch runner,
collects the dedicated empty seed and supports `-VerifyOnly -Bundle <folder>`.
The dated handoff below records the earlier recipe and the recipient's original
startup evidence. A retest on the affected laptop is still needed.

**Source update (2026-12-07), still v0.3.0:** transfer all **eight** modules from
`pyproject.toml`, including `CrysDiS_batch.py`, plus the current tests and guides.
The Linux rebuild now exercises master-seed groups, checkpoint resume and
partial/full merging. Include SciPy distribution metadata alongside abTEM, ASE
and NumPy so frozen checkpoint version validation works. Adapt these checks to
the Windows console launcher; Linux results do not validate Windows startup.
Also inspect the new kinematic Histogram defaults, Auto color contrast, saved
views and export colors in the actual Windows UI. See README and
`docs/SAED_BATCH_GUIDE.md` for current behavior.

**Batch follow-up (2026-12-03):** Linux now dispatches `--batch` to
`CrysDiS_batch.main(sys.argv[2:])` and `--batch-worker` to
`CrysDiS_batch.worker_main(sys.argv[2])` before importing the UI. The batch module
can launch frozen workers and fingerprint the executable for resume. To offer
this on Windows, add equivalent dispatch after early `freeze_support()` and
provide a console-capable executable/launcher (a windowed GUI build alone is not
enough for prompts/progress). Preserve normal native-window startup. Adapt the
batch smoke test to Windows launchers/signals and test both solvers, failure
continuation, resume, cancellation and importing result ZIPs. The Linux shell
launcher and POSIX smoke test are not Windows implementations or verification.

**Current handoff (2026-12-01), release v0.3.0 with abTEM:** `CrysDiS_startup.py` and early
`freeze_support()` are now implemented, with per-process logs, native worker
exception capture, shown/loaded acknowledgements, diagnostic timeout stack dumps,
and a separate browser recovery prompt. This is **not a verified fix** for the
recipient's failure; no Windows build or affected-machine retest has occurred.
Include this module along with both abTEM modules when transferring the source.
The current `package_windows.ps1` is shorter than the historical script described
below: it has abTEM collection, but does **not** implement `-VerifyOnly` or the
extensive archive checks described in the old handoff. Inspect the actual script
and run `tests/smoke_abtem_bundle.py` after building. Do not treat the historical
feature list as evidence of checks performed by the present script.

This walkthrough combines the original laptop's Windows experience with the current eight-module NiceGUI application. The v0.1.4 and v0.2.1 ZIPs under `docs/` are diagnostic/layout references only: they predate abTEM. Do not reuse their `_internal` folders, DLL sets, or generated specs as the new application bundle.

The expected result is a native desktop window launched by `dist\CrysDiS\CrysDiS.exe`. Distribute the entire `dist\CrysDiS` folder. The separate Tkinter application has its own build script and is outside this walkthrough.

**Compatibility status:** success on the original laptop did not establish compatibility on other computers. A recipient reported that v0.1.4 opens normally but v0.2.1 runs without a native window. Read [Native Startup Regression](#native-startup-regression-required-before-the-next-build). The safeguards are now in source; verifying their behavior on Windows and the affected machine is still pending. Linux browser-mode success does not validate WebView2 or the Windows release.

### Most Important Checks Before Building

- Transfer the latest working tree, including relevant untracked files. A Git clone alone omits untracked tests/build helpers and uncommitted changes. Read `git status --short` and preserve unrelated user work.
- Build with a **Windows** x86_64 Python 3.12 interpreter and its Windows dependencies. The Linux `crysdis-linux-build` environment, ELF libraries, and glibc audit are not Windows build inputs, even on the same physical laptop.
- Keep Windows native-window behavior. Do not copy the Linux browser-only entry point, `--exclude-module webview`, X11 libraries, or shell launcher into the Windows recipe.
- Install abTEM and build requirements, then test real frozen worker jobs. Successful imports or an executable appearing in `dist` are insufficient.
- Inspect the release seed before building. Prefer the dedicated empty `packaging/custom_crystals_local.json`; the current Windows script still points to the root seed and needs that collection path reviewed before public release.
- Add/restore missing preflight and post-build checks in `package_windows.ps1` on Windows, where they can be exercised. Its current minimal implementation is described in section 6; there is no `-VerifyOnly` switch today.

## 1. Locate the Project and Check the Inputs

Use Windows PowerShell in the directory containing `CrysDiS.py` and `package_windows.ps1`. On the new laptop, substitute its actual checkout path:

```powershell
Set-Location "D:\projects\CrysDiS"
```

These inputs must be available:

```text
CrysDiS.py
CrysDiS_animation.py
CrysDiS_markers.py
CrysDiS_views.py
CrysDiS_abtem.py
CrysDiS_abtem_backend.py
CrysDiS_batch.py
CrysDiS_startup.py
package_windows.ps1
pyproject.toml
requirements.txt
requirements-build.txt
environment.yml
packaging/custom_crystals_local.json
tests/smoke_abtem_bundle.py
tests/test_packaging.py
tests/test_startup.py
assets/CrysDiS.ico
assets/CrysDiS.png
```

Read any `AGENTS.md` instructions applicable to the checkout. The current Windows script also requires the root `custom_crystals_local.json` until its seed path is updated as described in section 5. Inspect current imports and dependency declarations; `[tool.setuptools].py-modules` in `pyproject.toml` is the authoritative list of eight local modules. Include all eight in collection and archive checks, using explicit hidden imports where necessary.

Use `package_windows.ps1` as the build entry point. Regenerate `CrysDiS.spec` on the new laptop: old generated spec files can contain absolute paths to the old computer's Conda environment. There is no need to transfer the old `.venv`, Conda environment directory, `build`, or `dist` directories.

The historical build target was Windows 11 with 64-bit Python 3.12. Use the same target architecture for the closest reproduction. An ARM64 build needs its own dependency and runtime validation.

## 2. Prepare the Python Environment

Install 64-bit Miniconda first if Conda is not already installed. Use its PowerShell prompt for the following commands. Git is only needed here if the checkout still needs to be cloned or updated.

The proven environment was a dedicated Miniconda environment named `crysdis`, using Python 3.12. From the project root, create it on the new laptop:

```powershell
conda env create -f environment.yml
conda activate crysdis
python -m pip install -e ".[package]"
python -m pip install -r requirements-build.txt
python -m pip check
```

If `crysdis` already exists, activate it and install the current declarations instead of recreating it:

```powershell
conda activate crysdis
python -m pip install -r requirements.txt
python -m pip install -e ".[package]"
python -m pip install -r requirements-build.txt
python -m pip check
```

`environment.yml` selects Python 3.12 and installs `requirements.txt`. The `package` extra in `pyproject.toml` adds **PyInstaller and pywebview**. Installing runtime requirements alone is insufficient for the desktop build. The installed distribution is named `pywebview`, but the Python import is `webview`.

If Conda is unavailable in the terminal, use the Miniconda PowerShell prompt or fix shell initialization before proceeding. Avoid accidentally continuing with a different system Python.

A standard Python 3.12 virtual environment is an alternative, although the repeated successful builds used Conda:

```powershell
py -3.12 -m venv .venv
$env:PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $env:PYTHON -m pip install -r requirements.txt
& $env:PYTHON -m pip install -e ".[package]"
& $env:PYTHON -m pip install -r requirements-build.txt
& $env:PYTHON -m pip check
```

Do not install both Conda and virtual-environment dependencies indiscriminately. Choose one interpreter and use it throughout the build.

## 3. Select the Exact Build Interpreter

After activating the intended Conda environment, resolve its interpreter dynamically:

```powershell
$env:PYTHON = (python -c "import sys; print(sys.executable)").Trim()
& $env:PYTHON -c "import sys, struct; print(sys.executable); print(sys.version); print(str(struct.calcsize('P') * 8) + '-bit')"
& $env:PYTHON -m pip --version
```

If using the virtual-environment alternative, retain the `$env:PYTHON` value set in step 2 instead. Check that the reported interpreter and pip belong to the intended environment. The packaging script reads `$env:PYTHON`; if unset, it uses whichever `python` is on `PATH`.

**Never reuse the old laptop's absolute interpreter path.** Resolving `sys.executable` is the portable replacement. Also check for a stale `$env:PYTHON` left by another project.

## 4. Check the Source and Native Runtime

Compile all eight source files and check imports:

```powershell
& $env:PYTHON -m py_compile CrysDiS.py CrysDiS_animation.py CrysDiS_markers.py CrysDiS_views.py CrysDiS_abtem.py CrysDiS_abtem_backend.py CrysDiS_batch.py CrysDiS_startup.py
& $env:PYTHON -c "import CrysDiS, CrysDiS_animation, CrysDiS_markers, CrysDiS_views, CrysDiS_abtem, CrysDiS_abtem_backend, CrysDiS_batch, CrysDiS_startup, webview, abtem, ase, dask, numba, pyfftw, threadpoolctl; print('Application imports OK'); print('abTEM:', abtem.__version__)"
```

Treat a nonzero exit code as a failed check. Fix syntax errors, missing modules, or incompatible dependency versions before building.

Run focused source tests, including packaging and startup tests, before building.
Some startup-test fixtures currently set Linux `XDG_STATE_HOME`; on Windows the
logger uses `LOCALAPPDATA` instead. Adapt those temporary-directory fixtures for
Windows before running them rather than disabling their assertions. This is a
test-portability issue, not proof of an application startup failure. Isolate both
startup logs and application data; neither test should modify a real user library.

Test source mode:

```powershell
& $env:PYTHON CrysDiS.py
```

With the current defaults, open `http://127.0.0.1:8080` manually. `show=False` means the source app need not open a browser automatically. If that port is occupied, set `$env:NICEGUI_PORT = "8094"` before starting and use the matching URL. Stop that source run before continuing.

Then test the native window from source:

```powershell
$env:CRYSDIS_DESKTOP = "1"
$env:CRYSDIS_NATIVE = "1"
try {
    & $env:PYTHON CrysDiS.py
} finally {
    Remove-Item Env:\CRYSDIS_DESKTOP -ErrorAction SilentlyContinue
    Remove-Item Env:\CRYSDIS_NATIVE -ErrorAction SilentlyContinue
}
```

Close the test window before building. Use a fresh test terminal for these environment overrides; if either variable already had an intentional value, restore that value afterward.

On Windows, the pywebview Chromium backend needs the **WebView2 Runtime** on the computer running the app. The runtime is a separate system prerequisite, not something this PyInstaller script installs. Do not assume that installing the Edge browser alone satisfies it. See [Microsoft's WebView2 distribution guidance](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution) and [pywebview's Windows installation dependencies](https://pywebview.flowrl.com/guide/installation.html).

## 5. Check the Release Seed and User Data

The current script collects the project-root `custom_crystals_local.json`, which
may contain personal structures. For the public v0.3.0 build, change its
`--add-data` source to the dedicated `packaging\custom_crystals_local.json`, still
with destination `.`. This path change belongs in the recipe, not just `dist`.
Do not empty or overwrite the root seed to achieve this. Check the dedicated seed:

```powershell
$Seed = Get-Content -Raw .\packaging\custom_crystals_local.json | ConvertFrom-Json
"Bundled structures: $(@($Seed.structures).Count)"
if (@($Seed.structures).Count -ne 0) { throw "Public release seed is not empty." }
```

For the empty public seed used in previous builds, its contents are:

```json
{
  "structures": []
}
```

If the file is nonempty, inspect which structures are intended for publication. Do not silently erase the user's seed or personal library to obtain an empty release.

Personal data normally lives outside the bundle:

```text
%LOCALAPPDATA%/CrysDiS/custom_crystals.json
%LOCALAPPDATA%/CrysDiS/display_presets.json
%LOCALAPPDATA%/CrysDiS/element_colors.json
%LOCALAPPDATA%/CrysDiS/theme.json
%LOCALAPPDATA%/CrysDiS/saved_themes.json
```

The application also reads a legacy crystal library under `~/.crystal_diffraction_simulator/custom_crystals.json`. Seeing personal structures while testing on the developer's account does not prove that they were bundled. Check the bundled seed or test with a clean account.

Do not add AppData files, the legacy library, export folders, or personal presets to PyInstaller's data collection. Zipping only `dist\CrysDiS` does not include the separate AppData directory. User edits must continue to be saved outside the bundled seed.

The current code defaults image exports to the user's **Downloads folder**, with `USER_DATA_DIR / "exports"` as a fallback. Some older documentation says `Downloads/CrysDiS`; inspect `default_export_dir()` when checking a future revision. During testing, choose a temporary export folder explicitly.

## Native Startup Regression: Required Before the Next Build

### Windows download marks in v0.3.0

The December 20 recipient logs showed a .NET Framework origin restriction
(`0x80131515`) loading WebView2 Core after Python.Runtime.dll had been unblocked.
Unblocking WebView2 Core and WinForms restored native startup. The older v0.2.1
case has no comparable traceback.

The Windows build places `packaging/CrysDiS.exe.config` beside the GUI executable.
Its [loadFromRemoteSources setting](https://learn.microsoft.com/en-us/dotnet/framework/configure-apps/file-schema/runtime/loadfromremotesources-element)
grants full trust to remote-origin managed assemblies loaded by this executable.
The scope includes every managed assembly the GUI loads. Distribute a verified
bundle and reassess this policy before adding support for external .NET plugins.
Windows download marks stay in place. The batch executable has its own host name.

On a Windows desktop with an NTFS temporary directory, run
`python tests/smoke_windows_download.py path\to\release.zip` on the trusted build.
The test uses a disposable extraction, simulates download marks on the GUI
libraries and configuration, and checks for a visible native window, WebView2,
page load and shutdown. It withholds the configuration from that copy to check
the Python.NET and WebView2 recovery paths. For a distribution check, also
download the published ZIP onto a separate PC, extract it with Explorer and
launch through the normal desktop workflow.

### Confirmed Evidence and Its Limits

The recipient's Traditional Chinese report, `docs/CrysDiS Windows launching problem.txt`, describes tests on 2026-11-27. It is diagnostic evidence, not an instruction to replace the native application with Chrome. Its final section about hidden PowerShell startup is truncated, so it does not establish a cause related to hidden windows.

On 2026-11-29, the local release archives were inspected without launching or rebuilding them. SHA-256 hashes identify the report's exact executables:

| Release | Executable SHA-256 |
| --- | --- |
| v0.1.4, working for the recipient | `6fedb844cb8ef4c45843302c5e1083a0fbd636c678f1eccb4d5287ea9d8dba5b` |
| v0.2.0, also inspected locally | `7cc1cfda15c1f0eb2038d6d5696da6ae19033911f1296145372db088d21255d8` |
| v0.2.1, failing in the recipient's report | `0be288dbd6b569c3691c5f215ab5679b532f31496ea05e85a7f8a33fc0d68afc` |

The comparison established the following:

- Each archive has 3,458 files under `_internal`. Against v0.1.4, both newer releases have 3,457 byte-identical files and only a different `base_library.zip`; all 155 members inside that ZIP are byte-identical too.
- The executable's `PYZ.pyz` archive contains 6,157 module entries in v0.1.4 and 6,160 in each newer version. The only added or changed Python modules in that archive are `CrysDiS_animation`, `CrysDiS_markers`, and `CrysDiS_views`. The main application is stored separately inside the executable and has also changed.
- The frozen `main()` startup function has unchanged executable instructions and constants across all three releases. The bundled NiceGUI native-mode module and PyInstaller multiprocessing runtime hook are also unchanged. This is not evidence of a newly broken `PORT` branch or a missing new pywebview installation.
- In the recipient's tests, v0.2.1 starts a localhost HTTP server, returns HTTP 200, and renders the interface and tested crystal/diffraction views in Chrome. Its native-window child exists and loads part of the .NET runtime, but WinForms/WebView2 window creation is not observed.

This points first to **native-window worker initialization**, rather than a general server failure or an incomplete ZIP. It does not prove a specific deadlock, missing runtime, DLL conflict, or security-software interference. Identical bundled files also do not imply identical Windows, .NET, WebView2, environment variables, user profiles, or security policies. The original laptop's successful smoke tests cannot rule those differences out.

### Implemented: Dispatch Frozen Workers Early

None of the three releases calls `multiprocessing.freeze_support()` explicitly at the start of `CrysDiS.py`. NiceGUI does call it, but only later when native mode is activated. Until then, a frozen `--multiprocessing-fork` invocation executes the main script's imports and top-level initialization.

In v0.2.x, those imports now include `CrysDiS_markers`, which imports `scipy.spatial` and `matplotlib.path` at module scope. That means the native-window worker unnecessarily initializes application-specific scientific code before reaching its actual NiceGUI target. This is a concrete avoidable startup risk consistent with the report, **not a proven explanation of the recipient's hang**. v0.1.4 also lacked the early call, so its absence alone is not the regression.

The current `CrysDiS.py` already has this bootstrap immediately after the future
import. Preserve it, including lightweight diagnostics before worker dispatch:

```python
from __future__ import annotations

if __name__ == "__main__":
    from CrysDiS_startup import initialize, stage
    initialize()
    stage("Before multiprocessing worker dispatch")
    import multiprocessing
    multiprocessing.freeze_support()

# Recovery dispatch and remaining application code follow; retain the actual source.
```

Do not put the call only inside the bottom `main()` function: that leaves the preceding imports in the worker path. Do not manually parse or discard `--multiprocessing-fork` arguments, change the spawn method, or remove NiceGUI's internal multiprocessing handling. The existing bottom `__main__`/`__mp_main__` guard need not be changed just to add this bootstrap; test source native mode as well as the frozen executable.

PyInstaller explicitly recommends early dispatch when imports initialize GUI frameworks or unnecessarily load heavyweight modules in workers. See [PyInstaller's multiprocessing guidance](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#when-to-call-multiprocessing-freeze-support). The purpose here is to let the frozen native worker import its NiceGUI target without first executing the entire CrysDiS application. Check all eight bundled modules; do not remove dependencies merely because the worker no longer imports them at startup. Preserve the separate `--abtem-worker` and `--startup-error` branches as well.

### Implemented Diagnostics: Verify on Windows

`CrysDiS_startup.py` implements lightweight diagnostics in the main process and
native worker. Review and test the following behavior on Windows; do not replace
it with a second competing bootstrap or watchdog:

1. Use a writable per-user directory such as `%LOCALAPPDATA%\CrysDiS\logs`, with a temporary-directory fallback. Do not write beside the executable, under `_internal`, or require administrator rights. Document the actual log location in the release.
2. Each process has a bounded `startup-<PID>.log` with timestamps, PID/parent PID, application version, frozen status and worker role. The parent records mode and local URL. Arbitrary command arguments and crystal contents are deliberately not logged.
3. Record stages before/after application imports, before worker dispatch, server readiness, and native-window shown/page-loaded events. A log saying only "server started" is insufficient for this failure. Ensure native-stage exceptions are captured in the worker, not just around the parent's `ui.run()` call.
4. Capture unhandled Python and thread exceptions and useful pywebview/NiceGUI errors. Enable `faulthandler` to a retained file handle and, in a diagnostic mode, dump thread stacks on a startup timeout. Cancel scheduled dumps after successful startup. An exception hook alone will not explain a hang.
5. Handle the fact that `sys.stdout` and `sys.stderr` may be `None` in a PyInstaller `--windowed` build. Do not rely on terminal redirection alone to capture failures. See [PyInstaller's windowed standard-stream guidance](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#sys-stdin-sys-stdout-and-sys-stderr-in-noconsole-windowed-applications-windows-only).
6. Relevant inherited settings include `CRYSDIS_NATIVE`, `PYTHONNET_RUNTIME`, `PYWEBVIEW_GUI`, and the names of `WEBVIEW2_*` overrides. Do not indiscriminately clear the recipient's environment or log unrelated secrets.

The current native watchdog waits for both shown and loaded acknowledgements,
normally for 60 seconds. `CRYSDIS_STARTUP_TIMEOUT` changes that interval, and
`CRYSDIS_DIAGNOSTICS=1` enables timeout stack dumps. On failure, a separate Tkinter
process offers a **new browser-mode session**, coordinated to avoid duplicate
prompts; the failed native attempt is asked to shut down. Verify both accepting
and declining recovery, including child-process cleanup, on Windows. A failed
recovery dialog is logged; it is not a guarantee that a visible prompt can appear
on every broken system. Do not treat HTTP 200 as native startup success.

These are **implemented application safeguards, not Windows-verified fixes** and
not functionality supplied by the PowerShell build script. Collect the worker's
stack dump and last completed stage on the affected machine if startup still
fails before changing .NET/pywebview versions or DLL collection. If a console
build is needed, use a separate name/output directory and retest the actual
windowed candidate afterward.

### Runtime Prerequisites and Release Acceptance

Check and document WebView2 Runtime availability, architecture, and the .NET requirements of the selected pywebview version. `find_spec("webview")` establishes only that a Python module is present; it does not prove that the Windows native backend can initialize. Provide Microsoft's official Evergreen Runtime installer link for online users, or plan an offline prerequisite installer where needed. Do not ship a copied Edge installation or assume pip bundles the WebView2 Runtime. See [Microsoft's distribution guidance](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution).

However, **do not label this recipient's failure "missing WebView2" without new evidence**: v0.1.4 opens natively on that same computer, the bundled runtime files match, and the newer child did not visibly reach WebView2 initialization. Reinstalling Python, copying random DLLs, disabling antivirus, or changing machine-wide execution policy are not justified first fixes.

The next release candidate must be tested on a separate Windows machine or clean Windows VM/Sandbox, without Python/Conda installed or activated, using only the fully extracted distribution and documented prerequisites. Also arrange a retest on the friend's affected machine if possible. A clean local account or a sanitized `PATH` on the build laptop is useful but is not an equivalent test.

Require all of the following, and record the Windows/WebView2 versions and launch method:

1. Double-click the extracted `CrysDiS.exe` in Explorer, using a normal unelevated account. Require a visible, interactive native window, not just HTTP 200 or background processes.
2. Repeat launch/close cycles; verify only this run's server and native child exit when its window closes. Check that an older release and unrelated browsers are not terminated.
3. Run from a directory containing spaces and, where possible, a non-ASCII user/folder name. Confirm logs, native profile/cache, and user-data paths are writable without relying on the installation directory.
4. Test a clean application-data profile, then a copy of an existing profile without deleting personal data. Check first-run startup and later launches, rendering, previews, and a small export.
5. Test the explicit browser recovery separately. Label it as recovery, not proof that native startup is fixed. If promising a helpful missing-runtime error or automatic fallback, test that failure path too.

Run the normal Explorer test even if DevTools automation passes. Avoid `SW_HIDE`, `CREATE_NO_WINDOW`, or `Start-Process -WindowStyle Hidden` when testing whether the product's GUI appears. Use hidden launches only for separate intentional tests. The attachment's incomplete final section is not enough to blame hidden startup, but the launch method must be recorded.

### Recovery for Existing v0.2.0/v0.2.1 Packages

The frozen `main()` logic in all three inspected releases was checked with a stubbed `ui.run`: `CRYSDIS_NATIVE=0` selects `native=False, show=True` on a dynamic `127.0.0.1` port, even if `PORT` is set. This verifies the existing branch, not native or browser startup on the recipient's computer.

From a fresh PowerShell terminal in the extracted package folder, try the built-in local browser mode before writing a Chrome-specific launcher:

```powershell
$Exe = (Resolve-Path .\CrysDiS.exe).Path
$PreviousNative = $env:CRYSDIS_NATIVE
try {
    $env:CRYSDIS_NATIVE = "0"
    $AppProcess = Start-Process -FilePath $Exe -WorkingDirectory (Split-Path $Exe) -PassThru
    "Browser recovery started; CrysDiS process ID: $($AppProcess.Id)"
} finally {
    if ($null -eq $PreviousNative) {
        Remove-Item Env:\CRYSDIS_NATIVE -ErrorAction SilentlyContinue
    } else {
        $env:CRYSDIS_NATIVE = $PreviousNative
    }
}
```

This requests the default browser directly and avoids the native-window worker. No fixed port, Chrome installation path, or system-wide setting is required. It remains a local app, not a hosted deployment. If a release includes a double-click browser-recovery launcher, it should set the same variable only for its child process.

Closing a browser tab does **not** necessarily stop the local server. Stop only the recorded CrysDiS process you started, after confirming its identity, or provide an explicitly tested launcher with owned-process cleanup. The recipient's Chrome app-mode workaround already addresses this lifecycle issue; it is a viable optional recovery mechanism, not evidence that the native defect is repaired. Never kill every Chrome, Python, or CrysDiS process by name.

## 6. Build the Windows Package

Close any running copy of the packaged app, then run:

```powershell
.\package_windows.ps1
```

As inspected on 2026-12-01, the current minimal script:

1. Selects `$env:PYTHON`, falling back to `python` on PATH.
2. Imports abTEM, ASE, Dask, threadpoolctl, PyInstaller and webview as a basic dependency check.
3. Builds with `--clean --noconfirm --onedir --windowed --name CrysDiS`.
4. Includes the executable icon, full assets, root crystal seed, pywebview, NiceGUI resources, and pymatgen/periodictable data.
5. Collects all abTEM resources, ASE/Dask data, abTEM/ASE/NumPy metadata and SciPy's dynamically imported FFT compatibility module.
6. Adds the chosen Conda environment's `Library\bin` search path and DLLs, when present.
7. Checks the import command and PyInstaller exit codes.

It does **not** yet validate all source inputs, Python/dependency versions, seed
privacy, frozen module contents or solver results, nor does it create the ZIP.
Those checks existed in an older script described by the original handoff.
Restore/adapt them in the Windows recipe and test them there. Do not infer
success from historical documentation. Resolve local module names from
`pyproject.toml` and inspect all eight in the finished bundle; import analysis
alone is not an acceptance test. Change the seed source as described in section 5.

**Keep the existing DLL collection when reproducing the Conda build.** It was part of the successful packaging setup. Removing it to reduce package size needs separate testing. Do not substitute DLLs from an unrelated Python environment or an arbitrary system folder.

**Keep `--onedir` for this workflow.** Do not change to `--onefile` while trying to reproduce the tested package. A one-file package introduces a different extraction and startup path.

The build replaces `dist\CrysDiS` and regenerates `CrysDiS.spec`. Preserve a previous release elsewhere first if it is needed. Avoid concurrent builds using the same output directory.

Builds may take several minutes. `Analysis` and `COLLECT` can be slow. Wait for a
successful exit and complete the checks below; the current script does not print
the historical **`Build verified:`** marker. Do not stop when an `.exe` first appears.

If PowerShell blocks the trusted local build script, a process-only invocation is:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\package_windows.ps1
```

This inherits `$env:PYTHON` from the current terminal. Do not change machine-wide execution policy for this workflow. `-NoProfile` can also avoid slow or interfering PowerShell startup profiles.

## 7. Verify the Bundle and Its Behavior

The current script has **no `-VerifyOnly` parameter**. Do not invoke it expecting
a non-building check. The Windows agent may add an explicit verification mode,
but must implement and test it before documenting it as available. For now run
the following checks separately and stop on any nonzero exit code:

```powershell
& $env:PYTHON -m pip check
if ($LASTEXITCODE -ne 0) { throw "Dependency check failed." }
& $env:PYTHON tests\smoke_abtem_bundle.py .\dist\CrysDiS\CrysDiS.exe
if ($LASTEXITCODE -ne 0) { throw "Packaged abTEM verification failed." }
```

Expected layout:

```text
dist/CrysDiS/
  CrysDiS.exe
  CrysDiS.exe.config
  CrysDiS_batch.exe
  README-Windows.txt
  _internal/
    assets/CrysDiS.ico
    assets/CrysDiS.png
    custom_crystals_local.json
    ... bundled Python runtime, packages, and DLLs ...
```

The support `.py` files are compiled into `PYZ.pyz` inside the executable. They do not need to appear as loose source files beside it. Compiled extensions such as scipy's `_qhull` can instead be `.pyd` files under `_internal`; requiring every dependency to appear in the Python archive would incorrectly reject a valid bundle.

The abTEM smoke test runs four real jobs in the packaged executable: Multislice
and Bloch waves, each with Lobato and Kirkland potentials and thermal
displacements. It checks status files, finite intensities, metadata and
multislice pixel/potential arrays. This exercises `--abtem-worker` and its
dependencies without a native GUI. It does not validate the native window,
large simulations, interactive exports or cancellation. Repeat it on the
freshly extracted ZIP, not only the build directory. Preserve this worker
dispatch; a second GUI opening instead of a worker is a failure.

After a fresh build, this optional check compares all eight bundled modules with
the current source using the same build interpreter. Presence alone does not
establish that an old executable matches newly edited source:

```powershell
@'
import marshal
import tomllib
import types
from pathlib import Path
from PyInstaller.archive.readers import CArchiveReader

exe = CArchiveReader("dist/CrysDiS/CrysDiS.exe")
archive = exe.open_embedded_archive("PYZ.pyz")

def signature(code):
    return (code.co_code, code.co_names, tuple(
        signature(value) if isinstance(value, types.CodeType) else value
        for value in code.co_consts))

modules = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["setuptools"]["py-modules"]
for name in modules:
    frozen = marshal.loads(exe.extract(name)) if name == "CrysDiS" else archive.extract(name)
    source = compile(Path(name + ".py").read_bytes(), name + ".py", "exec")
    assert signature(frozen) == signature(source), "Stale bundled source: " + name
    print("OK: bundled code matches source:", name)
'@ | & $env:PYTHON -
```

Then launch `dist\CrysDiS\CrysDiS.exe` and perform these checks:

| Check | Expected result |
| --- | --- |
| Desktop startup | A native window titled CrysDiS opens; a browser-only fallback is not sufficient. |
| Crystal and diffraction | Both views finish rendering, with visible atoms and diffraction spots. |
| Download dialog | Both real-space and diffraction image previews render. |
| Create animation | The dialog opens and its initial preview renders. |
| Panel settings | Settings and crystal marker controls open successfully. |
| Exports | Save a small PNG and short GIF/PNG sequence to a test folder; check the resulting files. |
| Saved views | Save and reopen a test view in a test account or isolated data directory. |
| Dynamical workspace | Import a CIF, prepare and run small Multislice and Bloch jobs, and inspect specimen/diffraction/potential views. |
| Worker lifecycle | Cancel a job and close the app during a job; its owned workers exit, with no extra native windows. |
| Dynamical exports | Test PNG, numerical/experiment exports, series output and auto-save to a temporary location. Verify content, not only file existence. |
| Native dialogs | Save As, folder selection, cancellation and timeout recovery work in the windowed executable. |
| Release independence | The extracted release runs from a different folder without the source checkout or activated Conda environment. |
| Other-machine compatibility | The extracted windowed release opens natively on a separate Windows machine/VM; request a retest on the previously affected machine. |

Previous packaged-app smoke tests on the original laptop covered startup, both rendered views, both static previews, the animation starting-view preview, and marker/settings controls, with no recorded JavaScript exceptions. They did not establish portability to the recipient's computer. Separate source checks exercised marker geometry, GIF/ZIP encoding, and saved-view storage. An initial animation preview is not evidence that a complete animated GIF export was tested; distinguish these results in the build report.

### Automating the Native Smoke Test

The earlier Codex sessions also automated the native WebView2 window. A new Codex can reproduce that method using the build interpreter's `websockets.sync.client` and Python's standard library:

1. Launch the packaged executable from a separate temporary working directory, with source paths and Conda/Python entries removed from the child process's `PATH`, `PYTHONPATH`, and `PYTHONHOME` as appropriate. Keep normal Windows system paths available. Do not hide the process's GUI for the visible-window acceptance test; earlier automation used `SW_HIDE`, so it must be supplemented by a normal Explorer launch.
2. Set `WIN_PD_OVERRIDE_LOCAL_APPDATA` in the child environment to a temporary directory if supported by the installed platformdirs version, and verify the effective data path. Set `LOCALAPPDATA` in that child environment too: `CrysDiS_startup.py` reads it directly for logs. These do not redirect `Path.home()`, the legacy crystal library, or Downloads. Keep exports in an explicit test folder and avoid modifying legacy structures; a clean Windows test account is preferable for release acceptance.
3. Set `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=<unused-local-port>` in that child environment only.
4. Poll `http://127.0.0.1:<debug-port>/json/list`, select the page for the app's local URL, and connect to its `webSocketDebuggerUrl`.
5. Use DevTools `Runtime.evaluate` to wait for actual rendered content and click the controls in the table. Check image `naturalWidth`, not just the presence of an image element. Use Boolean DOM conditions when returning results by value.
6. Capture screenshots and `Runtime.exceptionThrown` events. Inspect the screenshots and save evidence outside the release directory.
7. Close only the test process tree that this test launched, including its native-window child. Keep debugging arguments confined to the test environment.

Useful selectors in the current UI include `.real-scene canvas`, `.js-plotly-plot .scatterlayer path`, `.panel-download-button`, `.static-download-card`, `.animation-card`, `.animation-preview`, and `.panel-colors-button`. Recheck selectors after UI changes; a stale selector can fail a test even when the application works.

## 8. Archive and Check the Release

After verification, zip the whole app folder:

```powershell
$ReleaseZip = Join-Path .\dist "CrysDiS-Windows-v0.3.0.zip"
if (Test-Path $ReleaseZip) { throw "Preserve the existing release ZIP before replacing it." }
Compress-Archive -LiteralPath .\dist\CrysDiS -DestinationPath $ReleaseZip
$Hash = (Get-FileHash -Algorithm SHA256 $ReleaseZip).Hash.ToLowerInvariant()
"$Hash  $(Split-Path -Leaf $ReleaseZip)" | Set-Content -Encoding ASCII "$ReleaseZip.sha256"
```

The archive should contain `CrysDiS/CrysDiS.exe` and its `_internal` directory. Sharing only the `.exe` will omit required runtime files. Include both icon assets even though the executable also has an embedded icon.

Extract the archive to a fresh directory and run that extracted copy. This catches incomplete archives and accidental dependence on the source directory. Check the bundled crystal seed again before publishing. Do not add personal AppData or export directories to the release.

The `.sha256` file is optional for users but useful for checking download
integrity. It is not a signature, malware scan or compatibility guarantee.
Provide a brief release README with native prerequisites, startup-log location
and recovery instructions. Keep diagnostic screenshots and development logs
outside the public ZIP; do not publish automatically.

Record the source revision, interpreter, installed versions, and test results for the release. For example:

```powershell
git rev-parse HEAD
& $env:PYTHON -c "import sys; print(sys.executable); print(sys.version)"
& $env:PYTHON -m pip list --format=json | Set-Content -Encoding UTF8 .\dist\CrysDiS-build-environment.json
```

The environment report is a record, not a pip requirements file. Do not treat an editable installation's old absolute path in `pip freeze` as a portable dependency declaration. Report local modifications as well as the Git revision when applicable.

The recipient of the packaged app does not need the build environment, Python, Conda, or the source checkout. They still need the Windows native runtime prerequisites described in step 4.

## Troubleshooting and Caveats

| Symptom | What to check |
| --- | --- |
| Wrong Python or missing packages | Print `$env:PYTHON`, `sys.executable`, and that interpreter's pip location. Use `python -m pip`, not an unrelated `pip`. |
| Native test opens only a browser | Confirm `pywebview` imports as `webview`; check `CRYSDIS_NATIVE` and WebView2. Do not accept browser fallback as native-test success. |
| Processes and localhost UI work, but no native window appears | Follow the native-startup regression section: early worker dispatch, per-process startup logs/stacks, runtime checks, and an affected-machine retest. Use `CRYSDIS_NATIVE=0` only as explicit recovery. |
| Missing `CrysDiS_animation`, `_markers`, or `_views` | Keep the files beside the main source, their setuptools declarations, and explicit hidden imports in the build script. Extend these lists when adding modules. |
| A DLL fails to load | Check interpreter architecture, the complete `_internal` directory, Conda `Library\bin` collection, and the native runtime prerequisites. |
| Module present but interface/export fails | Check bundled NiceGUI resources, scipy/Matplotlib/Pillow dependencies, application errors, and browser JavaScript exceptions. Presence checks alone cannot validate behavior. |
| Runtime errors are hard to see | The release is `--windowed`. Capture startup output and runtime errors, inspect WebView2 DevTools, or make a separate diagnostic console build. Preserve the tested release configuration. |
| Invalid requirement or version mismatch | Compare `requirements.txt` and `pyproject.toml`. A previous edit accidentally merged `pymatgen` and `periodictable` into one invalid line. Keep them separate. |
| New library versions break a previously working build | Compare with the reference versions below and inspect the actual error. Do not blindly upgrade the entire working environment or force old versions that conflict with current source requirements. |
| PyInstaller reports optional missing imports | Inspect `build\CrysDiS\warn-CrysDiS.txt`. Previous successful builds warned about `pycparser.lextab`, `pycparser.yacctab`, `scipy.special._cdflib`, and optional `netCDF4`. These historical warnings do not justify ignoring missing application dependencies or runtime failures. |
| Build cannot replace the output | Close the previous packaged app and any test-launched child processes. Do not indiscriminately terminate other Python or browser processes. |
| Personal structures appear on the developer's machine | Inspect AppData and the legacy library separately from `_internal/custom_crystals_local.json`. Test with a clean account or carefully isolated data. |
| An existing `.exe` passes a module-presence check after source changes | Rebuild; presence does not compare source revisions. Use the bytecode comparison when appropriate. There is no current `-VerifyOnly` implementation. |

Keep the current desktop/hosted branching intact: packaged execution is detected through `sys.frozen`, uses `127.0.0.1`, an available port, `reload=False`, and native mode when pywebview is available. A stray Windows `PORT` variable must not turn the packaged app into a hosted server. Browser/hosted downloads must retain their browser behavior.

## Original-Laptop Version Reference

These versions were read from the original working `crysdis` environment on 2026-11-29; its latest completed package build was 2026-11-19. They are a pre-abTEM comparison baseline, not a complete dependency lock, a latest-version list, or a configuration proven on the recipient's computer. Follow the current project requirements, including abTEM 1.0.11. The native-startup safeguards still require Windows testing even with these historical dependency versions.

| Component | Version |
| --- | --- |
| Python | 3.12.13, 64-bit |
| nicegui | 3.13.0 |
| numpy | 2.4.6 |
| plotly | 6.8.0 |
| matplotlib | 3.11.0 |
| pillow | 12.2.0 |
| scipy | 1.17.1 |
| pymatgen | 2026.5.4 |
| periodictable | 2.1.0 |
| platformdirs | 4.10.0 |
| pywebview | 6.2.1 |
| pyinstaller | 6.21.0 |
| pyinstaller-hooks-contrib | 2026.6 |
| pythonnet | 3.1.0 |
| clr-loader | 0.3.1 |
| spglib | 2.7.0 |
| packaging | 26.2 |

For option meanings, consult the [official PyInstaller usage documentation](https://pyinstaller.org/en/stable/usage.html). Reproduce the repository script first; evaluate tool upgrades separately.

## Prompt for Codex on the New Laptop

```text
Please build CrysDiS-Windows-v0.3.0.zip for the main NiceGUI desktop app,
including abTEM dynamical diffraction, and produce a companion SHA-256 file.

Read docs/PACKAGING.md, docs/WINDOWS_PACKAGING_HANDOFF.md,
"docs/CrysDiS Windows launching problem.txt", package_windows.ps1,
pyproject.toml, requirements.txt, requirements-build.txt and applicable AGENTS.md.
Use the old v0.1.4/v0.2.1 Windows ZIPs only as diagnostic/layout references,
not as a source of reusable DLLs or abTEM dependencies. Check git status and
all eight py-modules; include relevant untracked source and build helpers.

Use a dedicated Windows x86_64 Python 3.12 environment, preferably Conda crysdis,
and install current runtime/build requirements and the .[package] extra.
Run pip check. Resolve THIS laptop's Windows interpreter and set $env:PYTHON
explicitly. Do not reuse the Linux Conda environment, glibc/X11 fixes, Linux
entry point or browser-only build settings. Preserve Windows native mode. Use the
reference version table to investigate regressions, not to override incompatible
requirements in newer source.

Keep the existing onedir/windowed CrysDiS.exe build, executable ICO, full assets
folder, support modules, pywebview/NiceGUI resources, scientific package data,
and Conda DLL handling. Regenerate the spec locally. The current PowerShell
script only does basic imports, collection and exit-code checks: restore needed
preflight, clean-seed, local-module and post-build checks in the recipe and test
them. Do not assume -VerifyOnly or a Build verified marker exists. Use the empty
packaging/custom_crystals_local.json as the release seed without overwriting
the personal root seed. Preserve unrelated changes and previous release files.

Before building, read the native-startup regression section. The recipient's
v0.1.4 worked, but v0.2.1 started its server without a native window. The guide
records archive comparisons and distinguishes evidence from hypotheses.
Early freeze_support, per-process logs, worker exception reporting and the
shown/loaded timeout/recovery mechanism ALREADY EXIST in CrysDiS.py and
CrysDiS_startup.py. Preserve and verify them; do not add duplicate watchdogs.
Retain --abtem-worker and --startup-error dispatch. Check diagnostic stack dumps
and accepting/declining recovery, with cleanup of only owned processes.
These safeguards passed Linux source tests but are not Windows-verified fixes.

Compile all eight application modules. Run packaging/startup tests, adapting
Linux-only XDG log fixtures to Windows temporary LOCALAPPDATA where needed,
without dropping assertions or changing real user data. Build, then run
tests/smoke_abtem_bundle.py against the frozen EXE: both solvers, both potential
tables, thermal configurations, arrays and metadata must pass. Check frozen
modules against current source. Do not accept a stale executable or skip a
failed check. Fix packaging, not scientific algorithms, to solve build failures.

Launch the packaged executable from a separate directory and check the native
window, visible crystal and diffraction rendering, both image previews,
animation preview, marker/settings controls, PNG/GIF exports and native Save As
including cancellation. Test small jobs in both dynamical solvers, job cancel,
closing during a job, series exports and auto-save. Use temporary data, logs and
export folders; do not change or bundle my personal
crystals, saved views, colors, or themes. The guide describes the previous
WebView2/DevTools automation method if useful. Keep screenshots/logs outside
the release folder and close only the test processes you started.

Verify the complete dist/CrysDiS folder and test a freshly extracted release
archive; repeat the packaged solver check on that extraction. Require a normal
Explorer launch as an ordinary user, repeated start/close checks, and a
native-window test on a separate Windows machine/clean VM without Python/Conda;
request a retest on the previously affected computer where possible. Developer-
laptop smoke tests, HTTP 200, or browser recovery do not prove that the native
regression is fixed. If the affected-machine test is unavailable, report that
limitation explicitly. Do not blame missing WebView2 without supporting evidence.
Keep the separate Tkinter build outside this task unless I request it.
If a check fails, investigate the actual failure and fix it within scope before
claiming success. Report changed files, exact commands/interpreter, output and
archive paths/size/hash, Windows/WebView2/dependency versions, tests passed and
checks still untested. Include source hashes for dirty/untracked files, not just
the Git commit. Do not commit, push or publish unless explicitly asked.
```
