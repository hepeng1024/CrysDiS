# CrysDiS Linux Packaging Guide

Updated 2026-12-10 for **v0.3.0**, including abTEM, configuration checkpoints, 3D scene compatibility and external thickness annotations.
This is the current handoff for the main NiceGUI application, not the separate
Tkinter application. Do not change scientific calculations to solve packaging
problems.

## Release Plan and CAEN Compatibility

The user confirmed the actual CAEN destination as **RHEL 9.9 (Plow), x86_64,
glibc 2.34**. The build laptop runs Ubuntu 26.04 under WSL2 with glibc 2.43.
The `crysdis-linux-build` environment now supplies compatible Conda X11 libraries;
the packer explicitly includes them and enforces a 2.34 ceiling on the completed
bundle. A newer-host candidate still needs testing on the actual CAEN desktop.

CAEN's [Linux CLSE documentation](https://caen.engin.umich.edu/software/clse/linux/)
currently identifies **64-bit Red Hat Enterprise Linux 9**. Red Hat documents
[glibc 2.34 in RHEL 9](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/9.0_release_notes/overview).
Confirm the actual destination before deciding compatibility:

```bash
cat /etc/os-release
uname -m
getconf GNU_LIBC_VERSION
```

The old laptop's glibc 2.35 is also newer than RHEL 9's standard 2.34. Rebuilding
there may help, but is **not automatically a CAEN-compatible solution**. If the
finished archive requires a newer glibc than CAEN supplies, use a build environment
with glibc 2.34 or older and compatible dependencies, preferably a RHEL 9-compatible
environment. This can be on either laptop in a VM/container; a new physical
computer is not required. Test the actual extracted archive on CAEN afterwards.

PyInstaller does not bundle glibc. The maximum required GLIBC symbol version in
the finished binaries matters more than the development laptop's version alone.
Other dependencies, CPU architecture/instruction requirements, browser support,
and system graphics libraries also matter. See
[PyInstaller's compatibility notes](https://pyinstaller.org/en/stable/usage.html#making-gnu-linux-apps-forward-compatible).
Do not replace CAEN's system glibc or copy a private glibc into `_internal` as a fix.
Changing the Conda environment does not downgrade the host glibc.

## December 10 Release: Animation Defaults

Distribute `dist/CrysDiS-Linux-v0.3.0.tar.gz` (256.5 MiB) and its adjacent
`.sha256` file. The release SHA-256 is:

```text
1ef455f143f8bbc7d765a158b29fe5e3faa12d3a8452db0132d1940cce068896
```

Animation opens with the panel's current diffraction method. For combos, the
default follows each source panel. Both renderers start with Mild shading, and
duration arrows select whole and half seconds without rounding saved timings.
Only the animation module changed in the executable. The Linux environment,
launcher, batch runner and scientific solvers are unchanged. Frozen solver and
batch tests passed; all 348 ELF files passed the 2.34 ceiling (highest: 2.27).
Build and browser checks are in `build/verification-v0.3.0-animation-defaults/`.
The archive below is now in `dist/previous-candidates/before-animation-defaults/`.

## Earlier December 10 Release: Three.js Crystal Exports

Previous SHA-256:

```text
a95597edd1edcce4e889b2141451d2bde29134309d0d865c167e6d087fa36371
```

The Windows source handoff patch is already incorporated. The offscreen crystal
exporter now uses the same Three.js import adapter as the interactive view;
console-free logging also implements `isatty()`. The previous Linux archive
exported PNGs and GIFs correctly with its bundled NiceGUI 3.14.0. With NiceGUI
3.19.0 on Linux, the previous source failed to find `THREE` during PNG preview;
the updated source exported both formats. No Linux dependency upgrade, solver
change, file conversion or recalculation is needed.

The final archive was extracted outside the checkout. Using its normal launcher
and the default Three.js renderer, the browser exported a real-space crystal PNG
(1380 x 1080) and a crystal GIF (540 x 540, 12 frames). Both reopened with
visible atom colors, and the GIF contained 11 distinct frames. OS file selection
was automated; the native picker itself was not tested. All nine application
modules, including `CrysDiS_scene`, were verified in the extracted executable.
All 348 bundled ELF files passed the glibc 2.34 ceiling (highest required: 2.27).
Actual CAEN acceptance remains separate.

Build, export and frozen-runtime evidence: `build/verification-v0.3.0-exporter/`.
The previous archive, checksum and source handoff are preserved in
`dist/previous-candidates/before-windows-exporter-fix/`. This Linux checkout
does not contain the Windows-only verifier, spec template or README required by
the revised `package_windows.ps1`; use the Windows checkout for that build.

## Earlier December 10 Rebuild: 3D Scenes and Static Thickness

The version remains **v0.3.0**. This rebuild includes `CrysDiS_scene.py`, the
shared compatibility adapter for NiceGUI's older direct meshes and newer
asynchronous scene-object records. It is embedded in the executable, not required
as a loose `.py` file beside it. Both the kinematic and dynamical viewers use it.
All nine application modules declared in `pyproject.toml` are included.

Static specimen side views now put the actual slab thickness or repeating-cell
depth outside the right edge, beside a full-height double-headed arrow. The
layout reserves label space for narrow cells and supports light/dark backgrounds,
transparent PNGs and specimen-series exports. The batch launcher, abTEM credit,
paper reference and 0.05 angstrom sampling default remain included.

Previous release (now archived under `before-windows-exporter-fix/`): **256.5 MiB** with an adjacent
`.sha256` file. SHA-256:

```text
1b8a9949241e8a66caac90295ffa83e9133360d515922e88f7c82a9d7169034c
```

The preceding package and source handoff are preserved in
`dist/previous-candidates/2026-12-09-before-dec10-rebuild/`. The refreshed source
handoff includes `CrysDiS_scene.py`, current tests and build documentation.
Detailed logs and screenshots are in `build/verification-v0.3.0-20261210/`.

Verified locally on December 10:

- Dependency preflight and 39 focused packaging, startup and static-preview tests
  passed. Scientific-library/build-tool versions are unchanged from December 9.
- All nine modules are present in the executable's Python archive; their source
  hashes match the checkout. The extracted scene adapter matches the current
  source. The release crystal seed contains no personal structures.
- All 348 bundled ELF files passed the 2.34 ceiling; maximum required GLIBC is
  still 2.27. The selected Conda X11/C++ runtime hashes and resolution passed.
- Frozen numerical/export tests passed before archiving and after fresh extraction
  outside the checkout, into a path with spaces and with isolated user settings.
  Both solvers/potentials, batch failure continuation, checksum resume, unequal
  checkpoint groups, partial/full merges, project import and interruption cleanup
  passed without an activated development environment.
- Headless Chrome through the extracted normal launcher verified all three 3D
  specimen views, visible atom pixels, rotation, desktop/mobile rendering and
  static previews. Diffraction import, histogram tooltips, centered indices,
  enlarged diffraction, sampling defaults and help/reference links also passed.
  No browser JavaScript errors occurred; the launcher exited with status 0.
- The final archive checksum and extracted application/runtime hashes passed.

Actual CAEN/baseline-VM testing, manual desktop-icon/native Save As interactions
and long/high-memory workloads remain untested. These Linux checks do not certify
Windows or macOS packages. The binary audit is not a destination-compatibility
guarantee.

## December 9 Rebuild: abTEM Credit and Reference (Historical)

The version remains **v0.3.0**. The **Simulation methods and units** help window
now acknowledges Jacob Madsen, Toma Susi and the abTEM contributors after
**Convergence and saving**, followed by the Madsen and Susi (2021) reference and
clickable DOI `10.12688/openreseurope.13015.2`. The abTEM documentation link and
the 0.05 angstrom XY sampling default remain unchanged.

The previous December 8 package, archive/checksum and source handoff are preserved
in `dist/previous-candidates/2026-12-08-before-dec09-rebuild/`. This December 9
candidate is now preserved in `dist/previous-candidates/2026-12-09-before-dec10-rebuild/`.
Rebuild logs are in `build/verification-v0.3.0-20261209/`.

Historical archive: **256.5 MiB**, SHA-256:

```text
6ead9b31f45f2f8d36a9c30c47348597a82ad17dfe47272f436c2660401d5e05
```

The same-day README refresh adds the `abtem` Python module name, official website,
Madsen and Susi (2021) citation/DOI and contributor acknowledgement to the main
README and packaged `README.txt`. The packer retains this credit in future builds.
Only `README.txt` changed across all 10,009 archive entries; application/runtime
contents, file modes and symlink targets are unchanged. All 14 packaging tests
passed. The pre-refresh archive/checksum and source handoff are preserved in
`dist/previous-candidates/2026-12-09-before-readme-credit/`; the checksum
above replaces `c0c120b667ab155a25d1668e42a27b4562010f39465af0527a85f263b5d4a8df`.

Verified locally on December 9:

- Clean build/preflight and 25 focused help, default, packaging and startup tests
  passed. Dependency versions and bundled runtime hashes match the December 8
  candidate; all eight application-source hashes match the current checkout.
- All 348 bundled ELF files passed the 2.34 ceiling; maximum required GLIBC
  remains 2.27. The release crystal seed is empty.
- Frozen numerical/export tests passed before archiving and after extraction
  outside the checkout into a path containing spaces, with isolated profiles
  and no activated development environment. Both solvers/potentials, batch
  failure continuation, checksum resume, unequal checkpoint groups, partial/full
  merging, project import and owned-worker interruption passed.
- Headless Chrome checked the extracted normal launcher, new acknowledgement,
  paper/DOI and documentation links, section order and desktop/mobile layout.
  The previous sampling, saved-result, histogram and index-label UI checks also
  passed. No browser JavaScript errors occurred; the launcher exited with status 0.
- The final archive checksum passed; the source handoff was refreshed.

Actual CAEN/baseline-VM testing, manual desktop-icon/native Save As interactions
and long/high-memory workloads remain untested. The binary audit alone is not
a destination-compatibility guarantee.

## December 8 Rebuild: Sampling, Help and Index Labels (Historical)

The version remains **v0.3.0**. New multislice experiments now default to
**0.05 angstrom XY sampling**. Explicit sampling in existing jobs and projects
is retained. **Simulation methods and units** defines **SAED** as
**Selected Area Electron Diffraction**.

This rebuild also includes histogram tooltip bin boundaries and the revised
dynamical index labels: centered above spots, with representative stronger
reflections selected across columns. Crowded or weak captions are omitted;
hover information and raw numerical results remain unchanged.

The previous December 7 package, archive/checksum and source handoff are preserved
in `dist/previous-candidates/2026-12-07-before-dec08-rebuild/`. This December 8
candidate is now archived in `dist/previous-candidates/2026-12-08-before-dec09-rebuild/`.
Detailed rebuild checks are recorded in `build/verification-v0.3.0-20261208/`.

Historical archive: **256.5 MiB**, SHA-256:

```text
6c08e140af508c41f23e6948949ad08bd03bb90a669f5ff87e1189e13b250afb
```

Verified locally on December 8:

- Clean build and dependency preflight passed in the existing
  `crysdis-linux-build` environment; scientific-library versions are unchanged
  from the December 7 candidate.
- All 348 bundled ELF files passed the 2.34 ceiling; highest required GLIBC
  symbol remains 2.27. All eight bundled application-source hashes match this
  checkout, and the release crystal seed contains no personal structures.
- 219 source regression tests passed, covering dynamical controls/calculations,
  index labels, kinematic histograms, startup and packaging. Historical resource
  test cases now explicitly retain their original 0.1 angstrom sampling.
- Frozen numerical/export checks passed before archiving and again after fresh
  extraction outside the checkout into a path containing spaces, with isolated
  profiles and no activated development environment. Both solvers/potentials,
  batch failure continuation, checksum resume, unequal checkpoint groups,
  partial/full merges, project import and worker interruption passed.
- Headless Chrome checks through the extracted normal launcher verified the
  visible 0.05 sampling default, SAED definition on desktop/mobile, saved-result
  sampling preservation, centered index labels, histogram bin-boundary tooltips
  and enlarged diffraction. Both launch/close checks exited with status 0 and no
  browser JavaScript errors. The archive checksum passed.

**Still untested:** the actual CAEN desktop or a separate baseline Linux VM,
manual desktop-icon/native Save As interactions, and long/high-memory workloads.
This remains a CAEN-targeted candidate, not a destination-compatibility guarantee.

## December 7 Rebuild: Display and Checkpoint Updates (Historical)

The version remains **v0.3.0**. This rebuild includes the latest application source:

- Kinematic Histogram/Classic contrast, 300 kV and 150 mm defaults, a 1e-7 Classic
  intensity threshold, exact-zone projected-column handling, and per-panel settings.
- Hue-preserving **Auto color contrast**, explicit custom-color/reset behavior,
  saved-view persistence, and Diffraction patterns first in the settings dialog.
- Static specimen projections and large-specimen schematics, dark-theme plot
  exports, locked job repeat plans and the current detector/contrast controls.
- Optional master-seed configuration groups, unequal assignments, per-configuration
  checkpoints, checksum-verified resume, and partial/full merging into `.saed.zip`.

The standalone batch launcher remains included; no separate Python installation
is needed. The frozen smoke test now runs unequal groups, retries an unfinished
assignment without rewriting its verified checkpoint, merges partial/full results,
and reopens the resulting projects. abTEM/ASE/NumPy/SciPy distribution metadata are
explicitly bundled for checkpoint compatibility validation. Do not mix executables
from different v0.3.0 candidates in one ensemble; compare `build-info.json` and use
matching source/dependency versions.

The previous December 3 bundle, release archive/checksum and source handoff are
preserved in `dist/previous-candidates/2026-12-03-before-dec07-rebuild/`.

Historical archive: `dist/previous-candidates/2026-12-07-before-dec08-rebuild/CrysDiS-Linux-v0.3.0.tar.gz` (256.5 MiB). Its adjacent
`.sha256` file verifies the download. SHA-256:

```text
61cfd20e6635299e9a9a8080134ac4559f15a679ad1b8226e6ecbcefda7df4c3
```

Verified locally on December 7:

- A clean PyInstaller rebuild and dependency preflight passed in
  `crysdis-linux-build` (Python 3.12.13, abTEM 1.0.11, ASE 3.29.0,
  NumPy 2.5.1, SciPy 1.18.0, NiceGUI 3.14.0, PyInstaller 6.20.0).
- All 348 bundled ELF files audited; highest required GLIBC symbol is 2.27,
  below the enforced 2.34 ceiling. Conda X11/C++ runtime checks passed and all
  eight application module hashes match the release sources. The empty release
  crystal seed excludes personal structures. `build-info.json` and
  `elf-audit.json` are included in the extracted folder.
- 488 selected source regression tests passed, covering the recent histogram,
  color controls, settings/saved views, exports, dynamical calculations,
  configuration checkpoints, startup and packaging. An obsolete custom-color
  test fixture was updated for the explicit Auto color contrast checkbox.
  The shutdown test now waits for calculation progress instead of signaling
  during process creation; its revised check also passed 20 consecutive runs.
- Frozen checks passed both in the build directory and after extracting the
  release archive outside the checkout into a path containing spaces, with
  isolated HOME/XDG settings and no activated development environment. These
  cover both kinematic methods, PNG/GIF/PNG-sequence exports, both abTEM solvers,
  both potential models, thermal displacements, and Tkinter/Tcl loading.
- The extracted headless batch launcher passed failure continuation, elapsed
  time/progress reporting, checksum resume, project import and worker shutdown.
  Unequal master-seed groups passed checkpoint saving, interrupted-assignment
  resume without rewriting the verified checkpoint, and partial/full merging.
- Local headless Chrome checks passed through the normal extracted launcher and
  `xdg-open`: nonblank/rotatable crystal rendering, current defaults, Auto color
  contrast interactions on desktop/mobile, batch-result import, static specimen
  preview, full-window diffraction and a nonblank PNG download. Two application
  launch/close cycles exited with status 0 and no remaining owned workers or
  browser JavaScript errors. Browser launching was captured for automation, not
  tested by manually clicking the desktop icon.
- The release archive checksum passed. Detailed logs and screenshots are in
  `build/verification-v0.3.0-20261207/` in the build checkout.

The build still reports the optional Numba TBB library as unavailable; the tested
CPU execution paths do not require that backend.

**Still untested:** the actual CAEN desktop, a separate baseline Linux VM,
manual desktop-icon launch, native Save As interaction, and long/high-memory
production workloads. This remains a CAEN-targeted candidate, not a claim that
destination testing has passed. No Windows/macOS release was built or certified
by these Linux checks.

## December 3 Rebuild: Batch Launcher (Historical)

The new candidate retains the browser-based GUI and adds `run_CrysDiS_batch.sh`.
It invokes `CrysDiS --batch`; each job starts the same bundled executable with
`--batch-worker` before any GUI imports. Python/abTEM are shared with the GUI
bundle, so no separate interpreter or Conda environment is needed on CAEN.
The frozen resume fingerprint uses the executable, not a nonexistent source file.
`--verify-bundle` now exercises both solvers through the batch launcher, failure
continuation, checksum resume, result-project reading, and interruption cleanup.
See [SAED_BATCH_GUIDE.md](SAED_BATCH_GUIDE.md) for commands and resource controls.

Historical archive: `dist/previous-candidates/2026-12-03-before-dec07-rebuild/CrysDiS-Linux-v0.3.0.tar.gz` (256.4 MiB). SHA-256:

```text
d02209cc6b93ff8e6b883a8816baeb8a96bfca49d4ddea8c20fd29af056b4341
```

Verified locally on December 3:

- All 348 bundled ELF files audited; highest required GLIBC symbol is 2.27,
  below the enforced 2.34 ceiling. All eight application module hashes match
  the current sources. The clean release seed contains no personal structures.
- 206 source tests passed: 186 dynamical/batch tests, 11 Linux packaging tests
  and 9 startup tests. The initial restricted-sandbox dynamical test run stalled;
  it was stopped and the complete 186-test suite passed outside that sandbox.
- Frozen numerical/export checks passed both in `dist` and after extracting the
  archive outside the checkout into a path containing spaces. This includes
  both kinematic methods, PNG/GIF/PNG sequences, both abTEM solvers, both potential
  models, thermal displacements and Tkinter/Tcl loading.
- The extracted batch launcher ran both solvers without an activated development
  environment or a display. Failure continuation, checksum resume, corrupted-result
  retry without overwriting, result import, progress/timing and interruption
  cleanup passed. CPU/memory prompts also passed in an interactive terminal.
- Automated headless Chrome tests through the extracted normal launcher and
  `xdg-open` verified nonblank 3D rendering and rotation, desktop/mobile specimen
  rendering, opening a batch-created result, expanded diffraction and PNG download.
  Two launch/close cycles exited with status 0 and no JavaScript exceptions or
  remaining test application/worker processes. Browser launching was captured
  into the automated test, not a manual desktop interaction.

**Still untested:** the actual CAEN desktop, manual desktop-icon launch, native
Save As interaction, and long/high-memory production workloads. This is a
CAEN-targeted candidate, not a claim that destination testing has already passed.
Windows/macOS standalone batch launch remains a separate platform task.

The previous December 1 archive, extraction and source handoff are preserved under
`dist/previous-candidates/2026-12-01-before-batch-launcher/`.

## December 1 Candidate: CAEN Baseline

The replacement is built with Python 3.12.13, abTEM 1.0.11 and PyInstaller 6.20.0
in `crysdis-linux-build`. It includes the Conda X11 dependency set rather than the
new laptop's system X11 libraries. All **348 bundled ELF files** were inspected;
the highest required GLIBC symbol version is **2.27**, below CAEN's 2.34. The
build does not bundle or replace glibc. This is a binary audit result, **not a
claim of compatibility with every glibc 2.27+ Linux distribution**.

Historical archive: `dist/previous-candidates/2026-12-01-before-batch-launcher/CrysDiS-Linux-v0.3.0.tar.gz`
(256.4 MiB). Its SHA-256 is:

```text
e3245241ad0d02d6452e98bef3a310acf44a67f92b203df45a4e79e1c2bc965a
```

The packer enforces the 2.34 ceiling, compares eight bundled runtime hashes with
their selected Conda copies, and checks bundled C++ and X11 resolution. Paths
containing `../` or SONAME symlinks are resolved before checking; resolving to
host libraries still fails. The complete report is included as `elf-audit.json`.

The 49 focused source tests pass. Frozen checks pass for both kinematic methods,
PNG/GIF/PNG-sequence exports, Tkinter/Tcl initialization, and both abTEM solvers
with both potential models and thermal displacements. These checks also passed
after extracting the final archive outside the checkout into a path containing
spaces, with an isolated HOME/XDG profile and no activated development environment.
The archive checksum was verified.

Local automated headless Chrome checks launched that extraction through
`run_CrysDiS.sh` and `xdg-open`. Screenshots and pixel checks confirmed nonblank
crystal rendering and a changed view after mouse rotation. A small multislice
calculation completed through the interface, specimen/diffraction views rendered,
and a Plotly camera PNG downloaded with nonblank content. Two launch/close cycles
exited with status 0 after Ctrl+C, with no JavaScript exceptions or remaining
test application/worker/browser processes.

**Still untested:** the actual CAEN desktop, manual desktop-icon launching and
native Save As dialog interaction. Headless browser tests on this laptop do not
replace those checks or demonstrate a fix for Windows native-window startup.
See the CAEN acceptance checklist below before declaring this a supported release.

## Previous Candidate: Superseded

The archive preserved under `dist/previous-candidates/glibc-2.38-before-caen/`
was built on this laptop using the `crysdis`
Python 3.12 environment and PyInstaller 6.20.0. It is approximately 257 MiB.
Its SHA-256 is:

```text
d3b27d190ad1387aed3c2b8cee725b7a21a878a056c2a4822a0c658d672a1a52
```

The actual bundled ELF minimum is **glibc 2.38**, due to `_internal/libX11.so.6`;
`libXdmcp.so.6` also requires 2.36. OpenMP, C++, GCC and bzip2 runtimes are taken
from Conda. These particular libraries cannot load normally on glibc 2.34. The
browser UI may open if it does not load them, but a working initial page does not
prove native file-dialog fallback and all other features work. Use the replacement
candidate, not this archived one, for further CAEN testing.

Verification completed here:

- 46 focused source tests for startup, packaging, animation and export encoding.
- Frozen numerical/export checks in the build directory and again after archive
  extraction outside the checkout into a path containing spaces, with isolated
  HOME/XDG folders and no activated development environment.
- The archive SHA-256 matches its companion checksum file.
- Local automated Chrome checks through the extracted `run_CrysDiS.sh` and system
  `xdg-open`: visible nonblank crystal rendering, mouse rotation, a small multislice
  job through the UI, specimen/diffraction views, and Plotly camera PNG export.
  These use headless Chrome with temporary profiles, not a manual GNOME desktop.
- Two launch/close cycles from the final extracted archive, both exiting with
  status 0 after Ctrl+C. No test application, worker or browser processes remained.

A separate supported Linux VM/CAEN graphical desktop has **not** been tested.
Manual desktop-icon launch and native Save As interaction still need testing on
the destination. The Windows native-window regression is not demonstrated fixed
by these Linux results. See the acceptance checklist below.

## What to Transfer to the Old Laptop

Use the **current root-level files**, including untracked changes. The root
`pack_onedir.py` is the Linux builder; the obsolete duplicate in `docs/` has been
removed. Windows builds use `package_windows.ps1` instead. Do not overwrite the
current helpers with `docs/packaging.tar` or `docs/scripts.tar`: those are
pre-abTEM reference copies from the old laptop.
They do not contain the current dynamical worker dispatch and verification.
Their cached `__pycache__` files are not build inputs.

The accompanying `dist/CrysDiS-v0.3.0-source-handoff.tar.gz` contains the current
application, build inputs, tests and guides in a `CrysDiS-source/` directory. It
excludes personal crystal libraries/CIFs, environments and binaries. Extract it
into a fresh directory on the old laptop; do not overwrite its unrelated work.

Required source and build inputs:

```text
CrysDiS.py
CrysDiS_animation.py
CrysDiS_markers.py
CrysDiS_views.py
CrysDiS_scene.py
CrysDiS_abtem.py
CrysDiS_abtem_backend.py
CrysDiS_batch.py
CrysDiS_startup.py
pack_onedir.py
pyproject.toml
requirements.txt
requirements-build.txt
environment.yml
README.md
package_macos.sh                 # used by shared packaging source tests
package_windows.ps1              # used by shared packaging source tests
.github/workflows/build-macos.yml
assets/                         # keep supplied icons
packaging/linux_entry.py
packaging/custom_crystals_local.json
packaging/run_CrysDiS.sh
packaging/run_CrysDiS_batch.sh
packaging/install_launcher.sh
packaging/CrysDiS.desktop
scripts/check_bundle_runtime.py
scripts/verify_linux_bundle.sh
tests/smoke_abtem_bundle.py
tests/smoke_batch_bundle.py
tests/test_configuration_checkpoints.py
tests/test_packaging.py
tests/test_linux_packaging.py
tests/test_startup.py
docs/PACKAGING.md
docs/LINUX_PACKAGING_GUIDE.md
docs/SAED_BATCH_GUIDE.md
```

The current application modules are read from `[tool.setuptools].py-modules` in
`pyproject.toml`. Keep that list synchronized if more modules are added.
Review `git status --short`: a GitHub source download or `git archive HEAD` omits
untracked/uncommitted changes. Transfer reviewed files explicitly or commit/push
them after review. Do not transfer development environments, generated spec
files, build caches, personal crystal libraries, or previous dist folders as
inputs. Keep old release archives separately as references.

The release seed is **`packaging/custom_crystals_local.json`**, containing only:

```json
{"structures": []}
```

FCC, BCC, and HCP are built into the code. Personal libraries, display presets,
element colors, and themes belong in user app-data and must not be bundled.
The packer checks the clean seed without erasing personal data.

## Prepare the Build Environment

Build with Linux Python on Linux/WSL, not Windows Python. On WSL, keep the checkout
on the Linux filesystem, such as `~/CrysDiS`. The recipe currently targets x86_64.
The new laptop's `crysdis-linux-build` environment is a separate copy of `crysdis`,
with the Conda X11 dependencies installed. No Qt/GTK Python backend is needed for
this browser-based Linux release.

On the old laptop, either update the intended `crysdis` build environment or create
a separate environment to avoid disturbing the existing installation:

```bash
# Fresh environment option; do not delete the old environment.
conda create -n crysdis-build-v030 -c conda-forge python=3.12 pip libstdcxx-ng libgcc-ng bzip2 tk xorg-libx11 xorg-libxdmcp xorg-libxau libxcb
conda activate crysdis-build-v030

# Or use the existing environment:
# conda activate crysdis
# conda install -c conda-forge libstdcxx-ng libgcc-ng bzip2 tk xorg-libx11 xorg-libxdmcp xorg-libxau libxcb

cd /path/to/CrysDiS
python -m pip install -r requirements.txt -r requirements-build.txt
python -m pip check
python -c "import sys, platform; print(sys.executable); print(sys.version); print(platform.libc_ver())"
python -c "import abtem, ase, dask, numba, pyfftw, threadpoolctl, PyInstaller; print(abtem.__version__)"
```

Use the current requirements, not the old helper's `pyinstaller>=6.0` minimum.
abTEM 1.0.11 is pinned in the runtime requirements. ASE, Dask and threadpoolctl
are explicit dependencies; Numba, llvmlite, pyFFTW, Zarr and other dependencies are
installed transitively. The packer collects abTEM data/source and version metadata
in addition to the original scientific dependencies.

Check system tools:

```bash
command -v bash tar ldd readelf
```

`readelf` is provided by `binutils`. On Ubuntu, install missing tools with the
system package manager; do not modify shared CAEN system software yourself.
The build uses `libstdc++.so.6`, `libgcc_s.so.1`, `libgomp.so.1`, `libbz2.so.1.0`,
`libX11.so.6`, `libXdmcp.so.6`, `libXau.so.6`, and `libxcb.so.1` from the actual
Python environment's `lib/` directory. Relative SONAME links are written into the
package. The audit verifies their hashes against the selected Conda copies and
checks that Matplotlib and Tkinter resolve the bundled runtimes. Do not hard-code
the old laptop's absolute Conda path or versioned names. Do not copy isolated old
libraries over a release archive or replace system glibc.
The optional Numba TBB backend may warn about missing `libtbb.so.12`; this build
passes both solvers with the available runtime and does not require TBB. Do not
silence other missing-library warnings without identifying and testing them.

## Build v0.3.0

The `--target-glibc` argument is a **maximum required GLIBC symbol version**, not
a cross-compilation switch. It does not install or emulate another glibc.
Preflight rejects a newer build host unless `--allow-newer-host` is explicitly
given. That flag only relaxes the host check: the complete bundled ELF audit,
runtime-resolution/hash checks and frozen numerical tests remain mandatory.

On the new laptop, use the prepared build environment and the CAEN target:

```bash
conda activate crysdis-linux-build
python pack_onedir.py --dry-run --target-glibc 2.34 --allow-newer-host
python pack_onedir.py --target-glibc 2.34 --allow-newer-host
```

On the old glibc 2.35 laptop, the same audited newer-host route is possible after
installing the full dependency set:

```bash
python pack_onedir.py --dry-run --target-glibc 2.34 --allow-newer-host
python pack_onedir.py --target-glibc 2.34 --allow-newer-host
```

For a dedicated CAEN/RHEL 9 build environment with glibc 2.34:

```bash
python pack_onedir.py --dry-run --target-glibc 2.34
python pack_onedir.py --target-glibc 2.34
```

Do not increase the ceiling merely to hide a compatibility failure. A newer-host
candidate must stay labeled as such. If a dependency has no compatible wheel on
the older build environment, resolve that dependency there and repeat all checks;
do not copy arbitrary libraries from another machine.

The first build uses a clean PyInstaller cache. `--no-clean` permits incremental
rebuilds; verification still runs. The output app directory is rebuilt, so keep
previous candidates elsewhere. Existing release archives are not overwritten:
move them to a clearly labeled archive directory before rebuilding.

The recipe retains `--onedir`, the clean seed, full NiceGUI assets (including scene
and sortable JavaScript), pymatgen/spglib data, periodictable scattering tables,
Matplotlib/Pillow assets, and the supplied icon. It explicitly includes all local
modules and the NumPy FFT compatibility module used by SciPy. Do not remove abTEM
source files merely to reduce size: Numba's frozen execution needs them.

Expected output:

```text
dist/CrysDiS-Linux-v0.3.0.tar.gz
dist/CrysDiS-Linux-v0.3.0.tar.gz.sha256
dist/CrysDiS/
  CrysDiS
  run_CrysDiS.sh
  run_CrysDiS_batch.sh
  SAED_BATCH_GUIDE.md
  CrysDiS.desktop
  install_launcher.sh
  README.txt
  build-info.json
  elf-audit.json
  assets/CrysDiS.png
  _internal/
```

`build-info.json` records Python/packages, the host, selected baseline, actual
maximum required GLIBC version, selected runtime hashes, and application-source
hashes. `elf-audit.json` lists each bundled ELF file's GLIBC requirement. Keep both
with bug reports. The tar format preserves executable bits and symbolic links; do not
repack this release using a Windows ZIP tool.

## Automated and Extracted-Package Verification

The packer runs the frozen application with an isolated HOME/XDG profile and a
minimal environment, not with an activated Conda environment. Checks include:

- Clean seed, bundled assets, scattering tables and fonts.
- FCC/BCC/HCP with both kinematic diffraction methods.
- Crystal/diffraction PNG rendering, marker geometry, saved views, GIF and PNG sequences.
- Both abTEM solvers with Lobato and Kirkland potentials and thermal displacements.
- Headless batch launch, both solvers, a deliberate failure followed by successful
  jobs, checksum-based resume, result ZIP import and owned-worker interruption.
- Unequal configuration groups, per-configuration checkpoint persistence and resume,
  partial/full checkpoint merging, and kinematic histogram/automatic-color defaults.
- Finite numerical intensities, detector/potential arrays and dependency metadata.
- ELF GLIBC requirements and resolution of the bundled C++ runtime.
- Tkinter/Tcl import and execution without a display; X11 dependency resolution
  to the bundled Conda copies, not the development host's X11 libraries.

No archive is published by the script when those checks fail. Do not bypass a
failure by archiving an unverified `dist` directory manually.

After building, verify the checksum and extract outside the checkout:

```bash
cd /path/to/CrysDiS/dist
sha256sum -c CrysDiS-Linux-v0.3.0.tar.gz.sha256
mkdir -p "$HOME/crysdis-v030-test"
tar -xzf CrysDiS-Linux-v0.3.0.tar.gz -C "$HOME/crysdis-v030-test"
bash /path/to/CrysDiS/scripts/verify_linux_bundle.sh "$HOME/crysdis-v030-test/CrysDiS"
```

Choose a fresh test directory to avoid mixing versions. The verifier creates and
removes its own temporary profile; it must not erase personal data. A successful
HTTP request or numerical check is **not** a successful graphical acceptance test.

## Test on CAEN

Use a CAEN graphical desktop or its VNC service so the local browser can display
the interface. An SSH terminal alone does not supply a desktop; advanced SSH
tunneling is a separate workflow. See [CAEN Linux remote login](https://caen.engin.umich.edu/connect/linux-login-service/).

Transfer the archive and checksum, extract them in a writable directory, and run:

```bash
cat /etc/os-release
uname -m
getconf GNU_LIBC_VERSION
cd /path/to/extracted/CrysDiS
./run_CrysDiS.sh
```

Keep the terminal output if startup fails. An error such as `GLIBC_2.xx not found`
is a binary compatibility failure before the GUI can start, not a missing Python
module. Record which library requested it. Do not try to fix it using pip.

For a real graphical acceptance test:

1. Require visible, interactive crystal and diffraction panels with no missing assets.
2. Rotate/zoom a crystal; open panel settings, annotations/markers, and download previews.
3. Export a small PNG and animation. Confirm images contain the intended content.
4. Prepare and run small multislice and Bloch-wave jobs; export results. Use small
   slabs, grids and configuration counts on shared university machines.
5. Close the server with Ctrl+C in its launcher terminal. Closing a browser tab
   alone does not stop a browser-based server. Repeat launch/close and verify only
   this run's processes exit; never kill all Python/Chrome/CrysDiS processes by name.
6. Repeat from a path containing spaces. Test a fresh profile and, separately, a
   copy of existing user data without deleting the original.

To install a menu shortcut after choosing the permanent extraction directory:

```bash
./install_launcher.sh
```

It installs a per-user `.desktop` entry without sudo. Re-run after moving the
folder. Desktop environments may require trusting the bundled `.desktop` file
before double-clicking it. Do not install shortcuts pointing to temporary tests.

## Diagnostics and Common Problems

Linux startup logs are stored at
`${XDG_STATE_HOME:-~/.local/state}/CrysDiS/logs/startup-<PID>.log`.
Use `CRYSDIS_DIAGNOSTICS=1 ./run_CrysDiS.sh` for startup timeout stack dumps.
An error before Python starts may appear only in the launcher terminal.

The Linux release uses the system browser and excludes pywebview. GTK/Qt and
Windows WebView2 are not prerequisites for this Linux package. Cross-platform
native startup hardening is present in source, but Linux browser success does
not establish that the friend's Windows native-window failure has been fixed.

| Symptom | Next check |
| --- | --- |
| Missing modules or files at preflight | Transfer the complete current source list, not only tracked files. |
| `libstdc++.so.6` or `libbz2.so.1.0` missing | Install the Conda runtime packages; rebuild from the recipe. |
| `CXXABI_...` missing | Check the real bundled C++ library and SONAME alias, and `ldd` resolution. |
| `GLIBC_...` missing on CAEN | Rebuild against a sufficiently old baseline; inspect all bundled libraries. |
| Frozen abTEM import/Numba/table error | Keep the current collection flags and both backend modules; read the frozen worker traceback. |
| localhost works but browser does not open | Open the printed URL manually; inspect xdg-open/default-browser configuration. |
| File picker fails only when frozen | Check external-process library paths and desktop availability. |
| Permission or symlink errors | Extract with Linux tar onto a filesystem supporting executable bits and symlinks. |
| Personal structures unexpectedly appear | Check the separate app-data profile versus the clean release seed. |

The launcher records the original library search path before adding `_internal`.
System browsers/file pickers receive that original path; bundled scientific
workers keep the bundle's libraries. Do not remove the scientific runtime fixes
to work around a system-browser problem.

## Prompt for Codex on the Old Laptop

```text
Please build CrysDiS Linux v0.3.0, including abTEM, for testing on U-M CAEN.
Read docs/LINUX_PACKAGING_GUIDE.md and the actual root-level pack_onedir.py,
packaging/, scripts/, requirements and pyproject.toml first. The helper archives
under docs/*.tar are historical references, not current inputs. Use only the
root-level pack_onedir.py; its obsolete duplicate in docs has been removed.

Verify that every listed current source file was transferred, including
CrysDiS_abtem.py, CrysDiS_abtem_backend.py, CrysDiS_batch.py and CrysDiS_startup.py. Do not assume
GitHub includes untracked changes. Use Linux Python 3.12 and the intended Conda
environment. Preserve personal structures and the previous working environment.

The user confirmed RHEL 9.9, x86_64, glibc 2.34 on CAEN. This old laptop's glibc
2.35 is not automatically compatible. Use --target-glibc 2.34; a newer-host
candidate additionally requires --allow-newer-host and must pass the same full
binary audit. Prefer a RHEL 9-compatible/glibc <=2.34 environment, and test on
the actual destination. Do not declare CAEN compatibility from the audit alone.
Never replace the host or CAEN system glibc as a workaround.

Install current runtime/build requirements, including abTEM 1.0.11, and Conda
libstdcxx-ng/libgcc-ng/bzip2/tk and xorg-libx11/xorg-libxdmcp/xorg-libxau/libxcb.
Use an isolated crysdis-linux-build environment and confirm pip check is clean.
Run preflight, a clean onedir build, the frozen
checks (including both abTEM solvers, both potentials, checkpoint resume and
partial/full merging through run_CrysDiS_batch.sh), and repeat verification
after extraction outside the checkout with no development environment activated.
Retain browser-based Linux behavior, supplied icons, full NiceGUI assets, the
clean seed and relative runtime-library aliases. Fix packaging in the recipe,
not only in dist. Do not alter diffraction algorithms or skip failing checks.
Check elf-audit.json, matching Conda runtime hashes, Tkinter/Tcl initialization
and resolution of the bundled C++ and X11 dependencies, not system replacements.

Verify visible rendering, previews and exports, small dynamical jobs, repeated
launch/close and owned-process cleanup. A live process or HTTP 200 is not a GUI
pass. Report any GUI/CAEN/native Windows tests that could not be performed.
Report interpreter/commands, dependency versions, ELF requirements, checks,
archive path/size/hash and remaining limitations. Do not commit, push or publish
unless explicitly requested.
```
