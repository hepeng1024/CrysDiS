# CrysDiS Packaging Notes

This document is for developers who want to build CrysDiS desktop packages.

Desktop packages are operating-system specific:

```text
Build on Windows → Windows package
Build on Linux   → Linux package
Build on macOS   → macOS package
```

Do **not** commit generated package folders such as `build/`, `dist/`, or `*.spec`. Upload final release archives as GitHub Release assets.

Suggested release asset names:

```text
CrysDiS-Windows-v0.1.0.zip
CrysDiS-Linux-v0.1.0.tar.gz
CrysDiS-macOS-arm64-v0.1.0.zip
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

**Before the next Windows release:** read the handoff's [native-startup regression section](WINDOWS_PACKAGING_HANDOFF.md#native-startup-regression-required-before-the-next-build). A recipient could run v0.1.4 but not show v0.2.1's native window, even though its localhost interface worked. The guide records verified archive comparisons, early multiprocessing bootstrap and logging work to implement, explicit browser recovery, and required other-machine testing. The earlier handoff recorded these hardening changes as not yet implemented in the application; confirm their status before release, because the new packaging notes do not establish that this regression was fixed; successful packaging on the build laptop alone is insufficient release validation.

From Windows PowerShell in this folder, create and activate an environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e ".[package]"
```

If you already have the `crysdis` conda environment, activate it instead:

```powershell
conda activate crysdis
python -m pip install -e ".[package]"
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
$env:PYTHON = "C:\Users\MaxPeng\miniconda3\envs\crysdis\python.exe"
.\package_windows.ps1
Remove-Item Env:\PYTHON
```

The output appears at:

```text
dist\CrysDiS\CrysDiS.exe
```

The build uses `assets\CrysDiS.ico` as the executable icon and bundles the full `assets\` folder, including `CrysDiS.ico` and `CrysDiS.png`.

Keep `CrysDiS_animation.py`, `CrysDiS_markers.py`, and `CrysDiS_views.py` next to `CrysDiS.py` when building. The Windows script checks the Python version and installed dependencies, compiles the four original source files, and explicitly includes the three original support modules. The new dynamical diffraction modules and their packaging requirements are described in the Dynamical Diffraction Dependencies section above. After building, it checks the executable's Python archive for these modules, pywebview, and the animation/marker rendering dependencies. A failed preflight, build, or bundle check stops the script with an error.

`requirements.txt` lists runtime dependencies; the `.[package]` extra in `pyproject.toml` also installs PyInstaller and pywebview for Windows desktop builds. The source `.py` files are compiled into the executable's Python archive and do not need to be copied beside the distributed executable.

To repeat the dependency and bundle checks without rebuilding, run `./package_windows.ps1 -VerifyOnly` with the same Python environment.

For distribution, zip the whole folder:

```text
dist\CrysDiS\
```

Do not share only `CrysDiS.exe`, because the `--onedir` executable needs the bundled support files next to it.

## Linux Desktop Package

For the new-laptop walkthrough, previous Linux failure modes, and a ready-to-use
Codex handoff, see the [Linux Packaging Guide](LINUX_PACKAGING_GUIDE.md).

These commands apply to the Linux packaging checkout that contains the Ubuntu packaging helpers such as `pack_onedir.py`, `requirements-build.txt`, and `scripts/verify_linux_bundle.sh`.

Install the normal environment first:

```bash
conda env create -f environment.yml
conda activate crysdis
```

Install the packaging helper dependencies:

```bash
python -m pip install -r requirements-build.txt
```

Build the Linux app folder:

```bash
python pack_onedir.py
```

The packer checks the active Python environment against `pyproject.toml`,
`requirements.txt`, and `requirements-build.txt` before building. If dependencies
have changed, update that environment first:

```bash
python -m pip install -r requirements.txt -r requirements-build.txt
```

Application modules are read from `[tool.setuptools].py-modules` in
`pyproject.toml`. Keep `CrysDiS.py`, `CrysDiS_markers.py`, `CrysDiS_views.py`, and
`CrysDiS_animation.py` together in the checkout. The packer includes these modules
in the executable's Python archive, including the animation code loaded when an
export dialog opens. Users do not need separate Python source files to run it.
NiceGUI's scene/sortable assets, pymatgen/spglib data and libraries, and
periodictable's scattering coefficients are bundled as well. Keep the two new abTEM modules in the checkout as well. Confirm that they are listed in `pyproject.toml` and that the Linux packer collects their dependencies and required data before releasing a dynamical diffraction build.

The Linux output appears at:

```text
dist/CrysDiS/
```

The Linux helper also verifies the bundle, writes launcher files, and creates a release archive like:

```text
dist/CrysDiS-Linux-YYYYMMDD.tar.gz
```

Share the `.tar.gz` archive for Linux users. This preserves executable permissions and library symlinks more reliably than a Windows-created `.zip`.

Linux users can run:

```bash
tar -xzf CrysDiS-Linux-YYYYMMDD.tar.gz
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
scripts/verify_linux_bundle.sh
```

Verification also runs the executable's `--verify-bundle` self-check through
`run_CrysDiS.sh`. It checks both diffraction methods for FCC/BCC/HCP, marker
geometry, saved-view storage, PNG rendering, and GIF/PNG-sequence export. It uses
temporary app-data folders and does not modify personal structures or saved views.
The Linux entry point for packaging is `packaging/linux_entry.py`; normal startup
still calls `CrysDiS.main()`.

The verification coverage described above predates the new abTEM packaging notes.
Do not assume it verifies the dynamical diffraction solvers: confirm Linux-specific
smoke-test coverage before release. The new notes provide explicit frozen-worker
smoke-test commands for Windows and macOS, not Linux.

For faster repeated local test builds after the first successful Linux build:

```bash
python pack_onedir.py --no-clean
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
