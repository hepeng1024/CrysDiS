# CrysDiS Packaging Notes

This document is for developers who want to build CrysDiS desktop packages.

**v0.3.0 rebuild (2026-12-07):** the Linux recipe explicitly bundles the
compatible Conda X11 libraries and enforces CAEN's confirmed glibc 2.34 target.
The build environment is `crysdis-linux-build` on the new glibc 2.43 laptop. Read the
[current Linux guide and old-laptop handoff](LINUX_PACKAGING_GUIDE.md) for build
commands and acceptance-test status. The earlier candidate that included host
libraries requiring glibc 2.38 has been archived under `dist/previous-candidates/`.
The destination is RHEL 9.9, x86_64, glibc 2.34. A binary-symbol audit is necessary
but does not replace testing on the actual CAEN graphical desktop.
See the Linux guide's dated verification record for the current archive checksum,
ELF audit and extracted-package checks. Historical checks do not certify a rebuild.
The Linux release remains browser-based, not a GTK/Qt native app.
It includes `run_CrysDiS_batch.sh`, configuration checkpoints, resume, and partial/full
merging without installing Python. Frozen checks now exercise these workflows and
the current kinematic histogram/color defaults. Checkpoint version validation needs
the abTEM, ASE, NumPy and SciPy distribution metadata in the bundle.

Early frozen multiprocessing dispatch and desktop startup diagnostics are now
implemented in source, but the reported Windows native-window regression is
**not yet demonstrated fixed**. Source tests are not Windows release acceptance.

Desktop packages are operating-system specific:

```text
Build on Windows → Windows package
Build on Linux   → Linux package
Build on macOS   → macOS package
```

Do **not** commit generated package folders such as `build/`, `dist/`, or `*.spec`. Upload final release archives as GitHub Release assets.

Suggested release asset names:

```text
CrysDiS-Windows-v0.3.0.zip
CrysDiS-Linux-v0.3.0.tar.gz
CrysDiS-macOS-arm64-v0.3.0.zip
```

## Dynamical Diffraction Dependencies

Use the same Python interpreter for installation and packaging:

```bash
python -m pip install -e ".[package]"
python -m pip check
```

abTEM 1.0.11, ASE, Dask and threadpoolctl are standard runtime requirements. abTEM's
dependencies include Numba/llvmlite, pyFFTW, Zarr and the other scientific helpers;
pip installs them transitively. PyInstaller and pywebview are provided by the
`package` extra, not the server/runtime requirements file.

PyInstaller analyzes imports in the build environment; adding a dependency to
`requirements.txt` does not install or bundle it by itself. The Windows and macOS
scripts fail early if the required build imports fail, and collect abTEM's data,
source files and metadata as well as ASE/Dask data. The local `CrysDiS_abtem.py`
and `CrysDiS_abtem_backend.py` modules must remain next to `CrysDiS.py` in the repo.
The scripts also include the dynamically imported NumPy FFT compatibility module
used by newer SciPy releases; static import analysis can otherwise miss it.

After building, verify both packaged solvers without opening the GUI:

```bash
# macOS
python tests/smoke_abtem_bundle.py dist/CrysDiS.app/Contents/MacOS/CrysDiS
# Windows
python tests/smoke_abtem_bundle.py dist/CrysDiS/CrysDiS.exe
```

This exercises both potential parameter tables, thermal displacements, numerical
outputs and version metadata using the frozen worker. macOS CI runs this check
before uploading the artifact. Also test launching the UI, CIF import, native
Save As and cancellation on the target OS. A successful Linux build does not
certify a Windows or macOS bundle.

## Package Data Behavior

Packaged apps include a clean bundled `custom_crystals_local.json` seed library. User-created structures and uploaded CIF structures are saved in the user's app-data folder, not inside the bundled app folder.

Common user-data locations:

```text
Windows: %LOCALAPPDATA%\CrysDiS\custom_crystals.json
Linux:   ${XDG_DATA_HOME:-~/.local/share}/CrysDiS/custom_crystals.json
macOS:   ~/Library/Application Support/CrysDiS/custom_crystals.json
```

## Windows Desktop Package

For a new laptop or a handoff to another Codex session, use the [Windows packaging handoff](WINDOWS_PACKAGING_HANDOFF.md). It includes the interpreter setup, proven build configuration, release checks, caveats, version reference, and a ready-to-use Codex prompt.

**Before the next Windows release:** read the handoff's [native-startup regression section](WINDOWS_PACKAGING_HANDOFF.md#native-startup-regression-required-before-the-next-build). A recipient could run v0.1.4 but not show v0.2.1's native window, even though its localhost interface worked. Early multiprocessing dispatch, per-process diagnostics and shown/loaded timeout recovery are now implemented in `CrysDiS.py` and `CrysDiS_startup.py`. Preserve and test them; they are not an affected-machine-verified fix. The old ZIPs are diagnostic references, not reusable abTEM runtime bundles.

The current `package_windows.ps1` is a minimal abTEM-aware builder. It does not
implement the historical `-VerifyOnly`, full preflight or frozen-archive checks.
The Windows agent should add and test the missing checks there, using the
updated handoff. Build with Windows Python, not the Linux environment, and
retain Windows native-window behavior rather than the Linux browser-only entry.

From Windows PowerShell in this folder, create and activate an environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e ".[package]"
python -m pip install -r requirements-build.txt
python -m pip check
```

If you already have the `crysdis` conda environment, activate it instead:

```powershell
conda activate crysdis
python -m pip install -e ".[package]"
python -m pip install -r requirements-build.txt
python -m pip check
```

Run normally during development:

```powershell
python CrysDiS.py
```

Test the desktop/native branch:

```powershell
$env:CRYSDIS_DESKTOP = "1"
python CrysDiS.py
Remove-Item Env:\CRYSDIS_DESKTOP
```

Build the Windows package:

```powershell
.\package_windows.ps1
```

If PowerShell has not activated the desired environment, point the script at a specific interpreter:

```powershell
$env:PYTHON = (python -c "import sys; print(sys.executable)").Trim()
.\package_windows.ps1
Remove-Item Env:\PYTHON
```

The output appears at:

```text
dist\CrysDiS\CrysDiS.exe
```

The build uses `assets\CrysDiS.ico` as the executable icon and bundles the full `assets\` folder, including `CrysDiS.ico` and `CrysDiS.png`.

Keep all modules listed in `pyproject.toml` together, including
`CrysDiS_abtem.py`, `CrysDiS_abtem_backend.py`, `CrysDiS_scene.py` and `CrysDiS_startup.py`. Transfer
untracked files as well as committed source. The current script checks basic
imports and PyInstaller exit status, but the broader source/module/asset checks
must be performed separately or restored to the recipe. It collects abTEM
resources and metadata; run the real packaged solver smoke test before release.

The script currently collects the root `custom_crystals_local.json`. For the
public release, change that source to the dedicated empty
`packaging/custom_crystals_local.json`, keeping destination `.`. Check the
resulting `_internal/custom_crystals_local.json`; do not delete personal data
from the root seed or AppData to prepare a clean release.

`requirements.txt` lists runtime dependencies; the `.[package]` extra in `pyproject.toml` also installs PyInstaller and pywebview for Windows desktop builds. The source `.py` files are compiled into the executable's Python archive and do not need to be copied beside the distributed executable.

Do not pass `-VerifyOnly` to the current script; that mode is not implemented.
Run the checks documented in the Windows handoff, including
`python tests/smoke_abtem_bundle.py dist/CrysDiS/CrysDiS.exe`, and repeat against
a freshly extracted ZIP. A separate Windows native-window test is required.

For distribution, zip the whole folder:

```text
dist\CrysDiS\
```

Do not share only `CrysDiS.exe`, because the `--onedir` executable needs the bundled support files next to it.

## Linux Desktop Package

The December 3 v0.3.0 rebuild also includes `run_CrysDiS_batch.sh` for headless
SAED queues, with the bundled Python/abTEM runtime and no browser requirement.
See [the batch guide](SAED_BATCH_GUIDE.md). This is wired into the Linux entry
point; Windows/macOS builders must add equivalent early `--batch` and
`--batch-worker` dispatch before claiming standalone batch support there.

For the new-laptop walkthrough, previous Linux failure modes, and a ready-to-use
Codex handoff, see the [Linux Packaging Guide](LINUX_PACKAGING_GUIDE.md).

Use the current root-level `pack_onedir.py`, `packaging/`, and `scripts/`.
`pack_onedir.py` is for Linux, not Windows; the obsolete duplicate in `docs/`
has been removed. The older helper archives under `docs/` are reference material,
not the abTEM-enabled build recipe. Transfer untracked build inputs as well as Git
changes; the full checklist is in the Linux guide.

Use an isolated build environment (do not recreate it if it already exists):

```bash
conda create -n crysdis-linux-build --clone crysdis
conda activate crysdis-linux-build
```

Install/update the scientific and packaging dependencies in the active environment:

```bash
conda install -c conda-forge libstdcxx-ng libgcc-ng bzip2 tk xorg-libx11 xorg-libxdmcp xorg-libxau libxcb
python -m pip install -r requirements.txt -r requirements-build.txt
python -m pip check
```

Prefer building on the oldest supported distribution. For the explicitly audited
newer-host route on this laptop:

```bash
python pack_onedir.py --dry-run --target-glibc 2.34 --allow-newer-host
python pack_onedir.py --target-glibc 2.34 --allow-newer-host
```

On a RHEL 9-compatible builder, `--allow-newer-host` is unnecessary. The target
is the maximum permitted GLIBC symbol version in every bundled ELF, not a
cross-compilation switch. The explicit newer-host opt-in does not relax that
limit. The packer checks installed requirements, imports, clean seed data,
Conda runtime hashes and dependency resolution, bundled ELF requirements, and
frozen numerical/export checks including Tkinter/Tcl loading. Inspect the included
`elf-audit.json` and `build-info.json`, then test on CAEN.

Application modules are read from `[tool.setuptools].py-modules` in
`pyproject.toml`. Keep `CrysDiS.py`, `CrysDiS_markers.py`, `CrysDiS_views.py`, and
`CrysDiS_animation.py` together in the checkout. The packer includes these modules
in the executable's Python archive, including the animation code loaded when an
export dialog opens. Users do not need separate Python source files to run it.
NiceGUI's scene/sortable assets, pymatgen/spglib data and libraries, and
periodictable's scattering coefficients are bundled as well. The module list also
includes `CrysDiS_abtem.py`, `CrysDiS_abtem_backend.py`, `CrysDiS_scene.py`, and
`CrysDiS_startup.py`. The current Linux packer collects abTEM data/dependencies and
dispatches frozen worker processes before importing the UI.

The Linux output appears at:

```text
dist/CrysDiS/
```

The Linux helper also verifies the bundle, writes launcher files, and creates a release archive like:

```text
dist/CrysDiS-Linux-v0.3.0.tar.gz
dist/CrysDiS-Linux-v0.3.0.tar.gz.sha256
```

Share the `.tar.gz` archive for Linux users. This preserves executable permissions and library symlinks more reliably than a Windows-created `.zip`.

Linux users can run:

```bash
sha256sum -c CrysDiS-Linux-v0.3.0.tar.gz.sha256
tar -xzf CrysDiS-Linux-v0.3.0.tar.gz
cd CrysDiS
./run_CrysDiS.sh
```

Optional Linux application-menu launcher:

```bash
./install_launcher.sh
```

After running `install_launcher.sh`, users can search for **CrysDiS** in their Linux application menu. This installs a user-local launcher in `~/.local/share/applications` and does not require `sudo`.

Users can also try double-clicking `CrysDiS.desktop` inside the extracted `CrysDiS` folder. Some Linux desktops may ask the user to right-click and choose **Allow Launching**, **Trust and Launch**, or a similar trust option the first time.

For Linux packaged releases, use `run_CrysDiS.sh`, `CrysDiS.desktop`, or the installed app-menu launcher. The raw `CrysDiS` executable is not the recommended double-click target because the launcher prepares bundled runtime libraries before starting the app.

To verify an existing Linux bundle manually:

```bash
bash scripts/verify_linux_bundle.sh /path/to/extracted/CrysDiS
```

Verification also runs the executable's `--verify-bundle` self-check through
`run_CrysDiS.sh`. It checks both diffraction methods for FCC/BCC/HCP, marker
geometry, saved-view storage, PNG rendering, and GIF/PNG-sequence export. It uses
temporary app-data folders and does not modify personal structures or saved views.
The Linux entry point for packaging is `packaging/linux_entry.py`; normal startup
still calls `CrysDiS.main()`.

Verification also runs both frozen abTEM solvers with Lobato and Kirkland
potentials and thermal displacements. These are real small numerical jobs, not
import-only checks. A successful self-check or HTTP response still does not prove
the browser UI works on a clean supported machine. Test the extracted launcher,
visible rendering, exports, repeated launch/close, and owned-process cleanup.
The launcher keeps a terminal open for errors and Ctrl+C; closing a browser tab
does not stop the server.

For faster repeated local test builds after the first successful Linux build:

```bash
python pack_onedir.py --target-glibc 2.34 --allow-newer-host --no-clean
```

## macOS Desktop Package

The macOS package can be built with GitHub Actions on a macOS runner or manually on a Mac.

The expected output is a zipped macOS app bundle:

```text
dist/CrysDiS-macOS.zip
```

When unzipped on a Mac, it should contain:

```text
CrysDiS.app
```

### Required Repo Files

For GitHub Actions macOS packaging, keep these files in the repo:

```text
package_macos.sh
.github/workflows/build-macos.yml
assets/CrysDiS.png
assets/CrysDiS.ico
custom_crystals_local.json
CrysDiS.py
CrysDiS_animation.py
CrysDiS_markers.py
CrysDiS_views.py
CrysDiS_scene.py
CrysDiS_abtem.py
CrysDiS_abtem_backend.py
tests/smoke_abtem_bundle.py
pyproject.toml
requirements.txt
```

The script can generate `assets/CrysDiS.icns` from `assets/CrysDiS.png` during the macOS build if `CrysDiS.icns` is not already present.

### Run The GitHub Actions Build

On GitHub:

```text
Repository → Actions → Build macOS CrysDiS → Run workflow
```

After the workflow finishes:

```text
Open the workflow run → Artifacts → download CrysDiS-macOS-arm64
```

The downloaded artifact should contain `CrysDiS-macOS.zip`.

### Manual macOS Build

On a Mac:

```bash
git clone https://github.com/hepeng1024/CrysDiS.git
cd CrysDiS
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[package]"
bash package_macos.sh
```

### macOS Signing Note

The current package is intended for testing or lab sharing. If the app is unsigned, macOS may warn users the first time they open it. Users can usually right-click `CrysDiS.app`, choose **Open**, and confirm. For polished public distribution, macOS apps should eventually be Developer ID signed and notarized.

## Release Checklist

Before creating a release:

1. Update the version/tag name, for example `v0.1.0`.
2. Build and test the Windows package on Windows.
3. Build and test the Linux package on Linux. Confirm dynamical diffraction bundle verification coverage.
4. Build the macOS package with GitHub Actions or on a Mac.
5. Complete the applicable dynamical diffraction smoke tests and target-OS UI checks described above before uploading the generated archives to GitHub Releases.
6. Do not commit `dist/`, `build/`, generated archives, or `*.spec` files to the normal source tree.

Useful local checks:

```bash
git status
git ls-files assets
```

Expected important icon assets:

```text
assets/CrysDiS.png
assets/CrysDiS.ico
```
