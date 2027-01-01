# CrysDiS

**CrysDiS** stands for **Crystal Diffraction Simulator**. It is a NiceGUI-based crystal-structure and electron-diffraction simulator that can run as a hosted web app, a local browser app, or an operating-system-specific desktop-style package.

The easiest way to try CrysDiS is the hosted web app. However, it may be laggy and disconnect occasionally. The most robust way is to run the Python code directly (see Run From Source below). Desktop packages are useful when users want a double-click local app, which is convenient and performs better than the hosted web version.

## abTEM and Citation

CrysDiS uses **abTEM** (Python package/module: `abtem`) for dynamical electron-diffraction simulations, including multislice and Bloch-wave calculations. abTEM is included in CrysDiS's standard Python dependencies and the Linux desktop package.

- [abTEM website and documentation](https://abtem.github.io/doc/intro.html)
- **Madsen, J., & Susi, T. (2021).** "The abTEM code: transmission electron microscopy from first principles." *Open Research Europe*, **1**, 24. [DOI: 10.12688/openreseurope.13015.2](https://doi.org/10.12688/openreseurope.13015.2)

We acknowledge Jacob Madsen, Toma Susi, and the abTEM contributors. Please cite Madsen and Susi (2021) when reporting results obtained using CrysDiS's abTEM-based simulations.

## Introduction Slides

A short visual introduction to CrysDiS is available here:

- [CrysDiS introduction slides](docs/CrysDiS_intro.pdf)

## Launch Online

Hosted app:

```text
https://crysdis.onrender.com
```

## Download Desktop Packages

**CrysDiS v0.3.0** is available for Windows, Linux (x86_64), and macOS (Apple silicon). Download the archive for your operating system from [GitHub Releases](https://github.com/hepeng1024/CrysDiS/releases).

Release assets:

```text
CrysDiS-Windows-v0.3.0.zip
CrysDiS-Linux-v0.3.0.tar.gz
CrysDiS-macOS-arm64-v0.3.0.zip
```

### Windows

1. Download `CrysDiS-Windows-v0.3.0.zip`.
2. Before extracting, right-click the zip file → Properties → General → Unblock → Apply → OK.
3. Extract/unzip the folder.
4. Open the extracted `CrysDiS` folder.
5. Double-click:

```text
CrysDiS.exe
```

### Linux

1. Download `CrysDiS-Linux-v0.3.0.tar.gz` and, optionally, its `.sha256` checksum file. When both are in the same folder, `sha256sum -c CrysDiS-Linux-v0.3.0.tar.gz.sha256` verifies the download.
2. Extract it:

```bash
tar -xzf CrysDiS-Linux-v0.3.0.tar.gz
cd CrysDiS
```

3. Run:

```bash
./run_CrysDiS.sh
```

Optional application-menu launcher:

```bash
./install_launcher.sh
```

After installing the launcher, search for **CrysDiS** in your Linux application menu.

Keep the entire extracted folder together. No Python or Conda installation is needed. The GUI opens in the system browser; stop its server with Ctrl+C in the launcher terminal when finished. For batch calculations without a browser:

```bash
./run_CrysDiS_batch.sh /path/to/jobs --output /path/to/results --resume
```

The runner asks for CPU workers and memory budget in an interactive terminal. Its bundled `SAED_BATCH_GUIDE.md` describes checkpoint groups, partial/full merging and resource controls. Linux builds target x86_64 and CAEN's confirmed glibc 2.34 baseline; the [packaging guide](docs/LINUX_PACKAGING_GUIDE.md) distinguishes local verification from destination testing.

### macOS

1. Download `CrysDiS-macOS-arm64-v0.3.0.zip`.
2. Unzip it.
3. Double-click:

```text
CrysDiS.app
```

If macOS blocks the app because it is unsigned, right-click `CrysDiS.app`, choose **Open**, then confirm. This is usually only needed the first time.

## What It Does

- Visualizes real-space unit cells, atom sites, crystallographic planes, real-space vectors, and reciprocal vectors.
- Simulates electron diffraction patterns with the built-in Ewald sphere kinematic method or pymatgen TEMCalculator.
- Runs abTEM multislice/Bloch-wave experiments, with reloadable results and optional per-configuration checkpoints for distributed batch calculations.
- Supports custom structures, symmetry expansion, CIF upload, atom colors, occupancies, and lattice parameters.
- Supports multiple ordinary panels plus combo panels for overlapped multiphase diffraction patterns.
- Exports crystal and diffraction images with DPI and transparent-background options.

## Quick Use

### Dynamical SAED (abTEM Workspace)

The **Dynamic** toolbar button opens a separate Dynamical SAED experiment workspace. The existing crystal/combo panels are preserved; the back arrow returns to them. This workspace uses abTEM's own **Bloch-wave** and **multislice** implementations, not the kinematic panel calculations. New experiments default to **Multislice**; saved projects retain their chosen method.

abTEM is included in the standard requirements. Install and launch from the project directory:

```bash
conda activate crysdis
python -m pip install -e .
python CrysDiS.py
```

1. Select a Crystal List structure or import a CIF with **Load crystal**, which adds it to the shared Crystal List. The crystal dropdown updates after imports from either workspace. The experiment stores a symmetry-expanded structure snapshot. Display boundary copies and markers are not scattering atoms.
2. Choose the method, zone axis, voltage and thickness. Zone and optional horizontal directions use three comma-separated direct-lattice indices, e.g. `1,1,0`. The horizontal direction fixes the projected detector-x direction. This workspace does not yet accept four-index notation.
3. Use **Prepare** to inspect the actual simulation cell, atom count and numerical size before **Run**. **Beam view**, **Side view** and **Oblique view** fit the specimen to the viewport without changing the calculation orientation. Beam view looks from the entrance along +Z (+X right, +Y down). Side and Oblique views show the entrance at the top and +Z down. **Prepared cell** shows cell lengths/angles and any affine adjustment. **Cancel** terminates the separate calculation process while retaining the last completed result. Only one dynamical job runs per server at a time.
4. Choose a single pattern, thickness series, lab-axis rotation series, or azimuth-averaged precession experiment. Multislice thicknesses are rounded to slice boundaries and duplicate exits are merged; the actual thickness is displayed. Multislice precession uses tilted illumination (maximum 17 mrad). Bloch precession averages indexed intensities from tilted crystal orientations in a common untilted reciprocal-lattice projection.
5. Inspect interactive indexed diffraction, multislice detector pixels (including diffuse scattering), reflection tables and intensity curves. The specimen preview is independently rotatable; it does not change the calculation orientation. Completed rotation and thickness series have linked specimen/diffraction sliders. A multislice potential tab shows a static, streamed projected potential; for chemical disorder it uses the first sampled chemical configuration, not a thermal average.

**Physical controls:** Bloch waves exposes reciprocal-vector and excitation-error cutoffs and centering, and automatically uses average occupancies. Its structure-factor cutoff is twice the beam cutoff to retain inter-beam coupling. Multislice exposes lateral repetitions, real-space sampling, slice thickness, finite/infinite potential projection, detector angle and orthogonal-cell search limits. Both expose Lobato/Kirkland parametrizations. Finite multislice slabs are cut to the resolved thickness without rescaling atomic positions. Rotated/nonorthogonal crystals may require a commensurate supercell; appreciable affine adjustments are rejected unless explicitly permitted, and accepted adjustments are recorded. Bloch waves is usually more convenient for arbitrary small crystal tilts. Centering must match the actual chemical structure; primitive (`P`) is the conservative default.

**Allow cell adjustment:** exact orthogonal supercells are allowed with this checkbox off. For example, HCP can form a rectangular supercell without deforming the lattice. The checkbox permits extra affine strain/rotation within the specified tolerance when the finite supercell search cannot find an exact match. **Prepared cell** reports the original, beam-oriented, orthogonal-repeat and final slab dimensions, plus the affine matrix A. The adjustment percentage is `100 * max(abs(A - I))`, not a principal strain. Unchecked, only numerical deviations up to 0.0001% are accepted.

**Orthogonal-cell search controls:** Cell search limit accepts 1 to 100 (default 6); Affine tolerance accepts 0 to 100% (default 0.5%) and is used only when Allow cell adjustment is checked. These are CrysDiS limits, not abTEM maxima. Large searches can require substantial memory and produce large supercells, while large affine adjustments can alter the crystal and its diffraction. Existing atom, grid and working-memory checks still apply. Preparation errors distinguish disabled cell adjustment from an enabled adjustment exceeding the selected tolerance.

**Specimen series inspection:** completed rotation and thickness series have linked sliders under Specimen and Diffraction. Rotation frames show the actual oriented reference cell (Bloch) or prepared slab (multislice), with per-angle affine matrices and cell dimensions. Multislice thickness frames use actual exit depths without stretching the lattice, including an empty entrance plane at zero thickness. Bloch thickness changes propagation distance, not the periodic reference cell. Bloch precession has a separate azimuth selector while diffraction remains averaged; multislice precession leaves the specimen fixed. Thermal/chemical snapshots are not individually displayed. Compact prepared repeat cells are saved with new results and reconstructed on selection without rerunning the cell search or simulation. Old projects retain their initial preview and need recalculation for series inspection. Prepare alone still checks the initial orientation, and the Potential tab remains the first orientation's full-slab projection.

**Large static previews:** for multislice specimens above one million atoms/sites (excluding display-only boundary copies), the upper two static views show one repeating cell at the upper-left inside the full slab outline. Inside the beam schematic, multipliers show the actual Repeat X beside the cell and Repeat Y below it. Both side views show a vertical double-headed arrow outside the right edge, spanning the displayed cell height, with the actual slab thickness or repeating-cell depth in nm beside it. Space is reserved for the label even for very narrow cells. Text and arrows are white on dark backgrounds and black on light backgrounds. Schematic spacing is not to scale, keeping the representative cell readable; dimension labels retain the physical values. The lower two views enlarge the repeat cell. The same external thickness annotations apply to smaller full-specimen previews, on-screen images, PNGs, and specimen-series exports. Compact saved results do not need full-slab reconstruction for these schematics; the numerical specimen and simulation memory requirements are unchanged.

The prepared-cell log suppresses affine deviations below `1e-12` from the identity and adjustments below `1e-10%` as display-only round-off. Raw matrices in saved results and all calculation settings remain unchanged. This is separate from the preparation safety tolerance of `0.0001%` (with a `1e-7` percentage-point comparison margin). If preparation requires a larger adjustment and permission is off, the job stops with an explanatory error and retains the last completed result. Increase **Cell search limit**, choose a commensurate orientation, explicitly allow a sufficient affine tolerance, or select Bloch waves; no fallback or strain is applied silently.

The specimen preview uses the same element/site color palette as the main crystal viewer, including global element-color overrides. Its background follows the global crystal background, whether changed through Theme or Global Display Settings, without resetting the preview camera. Site identity and colors are preserved through supercell construction. Sidebar angstrom units are displayed as the proper angstrom symbol.

**Thermal and chemical disorder:** Frozen phonons in multislice average intensities over displaced configurations. Bloch waves instead applies Debye-Waller damping to the coherent average potential; it does not add thermal diffuse scattering. Enter RMS displacements in angstroms, either a common value or per-element JSON overrides, e.g. `{"Ni": 0.08, "Ti": 0.06}`. Anisotropic triplets refer to the prepared simulation Cartesian axes. These values are not temperatures or crystallographic B factors, and CIF displacement parameters are not imported automatically. Neither method here calculates energy-resolved phonon spectra. Multislice automatically samples mixed/partial occupancies; unoccupied fractions become vacancies. **Configurations** sets the number of independent whole-specimen snapshots whose intensities are averaged, including thermal displacements when enabled. Fully occupied ordered structures with thermal displacements off run once per orientation. Preparation reports the automatic policy and configuration count. Bloch waves always uses occupancy-weighted average potentials. The random seed makes disorder sampling reproducible; increase the configuration count to check convergence.

The dynamical specimen preview shows mixed sites as occupancy-colored sectors, using the same site/element colors as the crystal viewer; gray denotes vacancies. These sectors are display-only, not fractions of atoms in a sampled configuration. Counts exclude periodic boundary copies: for example, a closed FCC cell displays 14 spheres but contains 4 unique atoms. A multislice slab counts the sites actually retained after lateral repetition and the finite thickness cut, with expected element counts weighted by occupancy. Vacancies can change the actual number of atoms between configurations; the prepared-cell log reports their range after calculation. Boundary copies are added only to the preview and never enter the simulation potential.

**Units and intensity:** thickness/cell dimensions are nm; sampling, slices and RMS displacements are angstroms; voltage is kV; reciprocal cutoffs are 1/nm without a 2-pi factor. Contrast and Gaussian blur only change plotting. By default, hover values show calculated intensities relative to the incident beam, without the ordinary panels' compression or brightest-spot normalization. An indexed multislice intensity is integrated from detector pixels and can depend on sampling/indexing; inspect detector pixels for diffuse scattering.

**Normalize direct beam to 1** optionally displays `I / direct beam` for each frame before contrast. Detector pixels use the central pixel; indexed and single-color spots use the integrated (000) intensity. The direct beam remains the reference when hidden. Other reflections may exceed 1, since the direct beam is not necessarily the strongest. Missing/zero references or a ratio that cannot be represented trigger a warning and retain incident-beam-relative display values. Histogram, color limits and PNG exports follow this choice; tables, intensity curves, CSV/NPZ and saved raw results remain incident-beam-relative. No recalculation is needed.

Hover text and color bars label normalized intensities **I / direct beam** and unnormalized intensities **I / incident beam**, including PNG exports. The direct beam is the transmitted (000) beam, whose intensity can differ from that of the incoming beam.

**Color scale** offers Viridis, Magma, Cividis, Inferno, Plasma, Turbo, Gray, Hot, Blues, Greens, Ice and Thermal, with **Reverse colors** available for each. **Default** retains Magma for detector pixels and Viridis for indexed spots. PNG exports use the same palette. Single-color spots retains its separate color control.

The histogram below the diffraction plot counts raw pixels (integrated reflections in spot views). Drag horizontally to zoom and set minimum/maximum contrast limits; double-click or enable **Auto contrast** to restore the full range. Auto uses unblurred data extrema, including the direct beam even when hidden; logarithmic contrast uses the smallest positive intensity. **Gaussian blur** smooths the displayed detector pixels without changing the histogram, automatic limits, hover intensities or saved numerical data. There is no manual Display floor. Display clipping does not simulate detector dose, noise or a physical saturation capacity.

**Auto square-pixel search** targets approximate cropped detector grids from **128 x 128** (default) through 4096 x 4096 by choosing integer Repeat X/Y. It does not upscale the image or change XY sampling. New multislice experiments default to **0.05 angstrom** XY sampling; saved jobs retain their own sampling. The summary reports the actual detector dimensions/total pixels, dKx/dKy, visible q ranges, electron wavelength and antialias limits. The FFT calculation grid is larger than the angularly cropped detector image. See **Simulation methods and units** in the workspace for the relationships and convergence cautions and the definition of **SAED (Selected Area Electron Diffraction)**.

Diffraction hover text uses three decimal places and scientific notation for nonzero intensities below 0.01; raw saved arrays are unchanged. **Indices** also works in detector-pixel view and PNG exports: it labels indexed Bragg positions with positive intensity, not arbitrary diffuse pixels. Coincident projected reflections share a label.

The **Enlarge diffraction pattern** icon above the plot opens the current frame in a full-window, scroll-free view. Zoom, pan and hover remain available. Use the shrink icon or Escape to restore the normal workspace without changing its plot or calculation settings.

**Single-color spots** offers a kinematic-style view on black, with an editable spot color and **Contrast** options **Logarithmic** (default), **Square root**, and **Linear**. The selected intensity limits map to black and full brightness after the chosen transformation. **Spot size scaling effect** runs from 0 (equal diameters) to 1 (full intensity-dependent size variation), independently of contrast. Positive-intensity reflections have no additional display-floor filter. Contrast does not alter hover values or raw numerical data, and PNG exports follow the chosen contrast and style. The kinematic viewer uses a different intensity normalization and logarithmic mapping, so screenshots alone are not an absolute intensity comparison between solvers.

**Auto contrast** uses the raw histogram's minimum and maximum, including the direct beam even when hidden. For logarithmic contrast, the minimum is the smallest positive intensity; exact zeros use the lowest color. Gaussian blur changes the displayed pixels but not these automatic limits or the raw histogram. Turning Auto off freezes the current limits; zooming the histogram or editing its minimum/maximum sets manual limits. Double-clicking the histogram or enabling Auto restores the raw-data range. Constant/all-zero data receive a finite plotting span without changing their reported extrema.

**Save and export:** **Save project** stores input settings plus optional completed results in a `.saed.zip` file. This includes the structure snapshot, random seed, software versions and raw arrays. If inputs have changed since the calculation, both the new draft and the original result settings are retained. **Export** offers PNG, CSV, raw NPZ and result projects. Use **Export job** and the batch runner for calculations outside the GUI. Multislice results default to **Detector pixels**, including when opening saved projects; Bloch results default to indexed spots. An explicit display choice is retained when recalculating with the same method. Desktop builds use the existing native Save As dialog; hosted/browser mode uses browser downloads and the browser's save-location preferences. Projects contain JSON and numeric arrays, never pickle.

**Headless batch calculations:** **Export job** saves the current structure and inputs to a self-contained `.saed-job.json` without running a calculation. Run a folder of these files with `python CrysDiS_batch.py jobs --output results`. The runner prompts once for CPU/memory resources, calculates each job in a separate process without NiceGUI, saves a `.saed.zip` after every success, and logs failures before continuing. `--resume` skips verified completed results. CPU and memory overrides can exceed the GUI limits; unlimited memory is explicit opt-in and can exhaust the computer. Scientific tolerances remain enforced. See the [batch guide](docs/SAED_BATCH_GUIDE.md) for setup, commands, resource choices and reopening results.

Automatic square-pixel repeats are resolved on the exporting computer and locked into the job, including separate Repeat X/Y pairs for rotation orientations. Matching Prepare/Run choices are reused; changed inputs are searched locally before saving. The batch runner rechecks resources but fails an undersized budget instead of silently changing repeats. Use the updated runner for these jobs; older unresolved jobs should be re-exported. **Open** also accepts job JSON files to restore the controls and inspect the locked repeats without calculating. Manual Repeat X/Y support 1-100; the automatic search retains its separate 4096-repeat bound.

**Configuration checkpoints:** optionally enable **Master-seed configuration checkpoints** in Export job for multislice thermal/disorder ensembles. Export one job or several non-overlapping groups for different computers. Each completed configuration is saved immediately; `--resume` reuses verified checkpoints. Merge all groups with `python CrysDiS_batch.py --merge-checkpoints computer-A/checkpoints computer-B/checkpoints --output combined.saed.zip`, then open the result normally. The merge checks completeness, duplicate IDs, settings, versions and checksums, and averages raw intensities rather than displayed colors. See the [configuration workflow](docs/SAED_BATCH_GUIDE.md#configuration-checkpoints-and-multiple-computers). Existing executables need rebuilding to use version-5 jobs.

**Auto save after calculation**, beside the calculation controls, is off by default. For desktop apps and direct localhost sessions, enable it and choose or type an absolute **Autosave folder**. The folder is checked for write access before Run. Each successful calculation saves a new `{structure}_saed_{UTC timestamp}_{unique ID}.saed.zip`, containing the exact calculation inputs and all numerical result frames, without overwriting earlier results. The worker writes the project before reporting completion; the saved path appears below the option. Reopen it with **Open**, subject to the normal project-import size limits. Autosave destinations are session controls, not imported from project files.

On Render or other remote browser sessions, autosave requests a project download instead; browser preferences control its location and any prompt. Keep the page open until it completes, and verify the download. No arbitrary server folder is exposed to remote clients. Autosave does not run after Prepare alone, failed calculations or cancelled jobs, and is not an intermediate checkpoint: keep CrysDiS running until calculation and saving finish. A write failure is reported separately and leaves the completed result available for **Save project**. Autosave also does not create PNG images or change simulation settings.

**Images (PNG)** lets you select Specimen, Diffraction and/or Potential. Each selected image saves as a separate PNG named `{base}_specimen.png`, `{base}_diffraction.png`, or `{base}_potential.png`, without a ZIP. Desktop builds show a Save As dialog for each selected image; browser mode downloads the files separately. Labeled dividers distinguish the shared Diffraction & Potential label controls from the Specimen controls. Specimen export also works after Prepare alone. Potential is available only when the completed result includes a projected potential (multislice); it exports the same static first-orientation, full-slab projection as the Potential tab, not a new potential for the selected series frame.

When a result contains multiple frames, **Download all series** optionally saves each selected series in its own ZIP: `{base}_specimen_series.zip` and/or `{base}_diffraction_series.zip`. PNG filenames include the frame number and thickness, rotation angle or precession azimuth. Images without a series remain separate PNGs, including Potential. Bloch precession has a specimen azimuth series but just one averaged diffraction image. Older projects without saved specimen-series geometry export only their available specimen view. Series export reuses saved results, honors the image options, shows progress and supports cancellation. Specimen frames retain the current viewing direction and are individually fitted; the original view and slider selections are restored afterward. Frames larger than the already approved preview size require displaying/approving the largest specimen frame before export. No diffraction calculation is rerun.

Specimen export follows the chosen preview mode: **Static 2D** saves the four projections/schematics, while **Interactive 3D** uses the current Three.js view and lighting, including occupancy sectors, without constructing a second atomic model. It offers a transparent background, a custom background initialized from the global crystal background, and **Hide Cartesian coordinate markers** (unchecked by default). It preserves the view's aspect ratio with a 6-inch longest edge at the selected DPI, up to 4096 pixels or the browser's smaller GPU limit. Larger images still require more rendering memory and time. A skipped specimen preview must be displayed before export; exporting does not bypass preview confirmation. Alternate crystal renderers and shading controls are not added to this large-slab exporter.

For Diffraction and Potential, **Hide all labels** (unchecked by default) removes the title, reflection indices, axis labels, tick marks/numbers and color-bar text while retaining an unlabeled color bar. **Use dark theme** optionally exports white labels on a dark background instead of the default light image. These plots use 6-by-6-inch PNGs at the selected DPI. All image options leave the live views and numerical exports unchanged.

The indexed CSV contains every reflection at every result frame, including thickness, rotation angle, reciprocal coordinates and incident-beam-relative intensity (12 significant digits). It can reproduce the intensity curves by grouping rows by h/k/l. Reflections shows the same underlying data for the current frame, rounded and limited to the strongest 2000 entries; CSV is not subject to that display limit.

The workspace is CPU-only. Check convergence by repeating calculations with larger Bloch cutoffs or finer multislice sampling/slices, larger lateral cells and more configurations. Automatic convergence sweeps, GPU execution and absorptive Bloch potentials are not implemented. Resource limits are estimates, not guaranteed peak-RAM limits; large jobs belong on a local machine rather than a small hosted instance.

#### Numerical settings (development source)

The source now uses abTEM 1.1.0. **Commensurate** XY sampling and **Exact** propagation are the defaults. Slicing defaults to **Uniform**. **Plane-aware** optimizes boundaries at fixed thickness. **Fixed slice thickness** adjusts the physical thickness to a whole number of slices. Check **Prepared cell** for actual values before comparing intensities. See [settings, validation results and migration notes](docs/SAED_NUMERICS.md).

New batch jobs use format 5. Use the same source and scientific library versions across machines. Open existing results normally; finish earlier jobs and checkpoint groups with their original software.

#### Vertical stacks and selected areas (development source)

These controls require the updated source on all machines, not the published v0.3.0 packages. Use **Dynamic > Multislice > Single pattern**. Single crystals and the original full-field detector remain the defaults.

1. Choose **Vertical stack** in **Specimen & beam**, or set up an orientation relationship in a kinematic **Combo panel**. Adjust tilt and roll there, apply or sync the panel views, then choose **Send to dynamical simulation** (flask). This copies the structures, element colors and applied orientations into editable layers in panel order. Further panel motion does not change the stack.
2. Choose a crystal and **Add layer**. Expand a layer to set its phase, color, directions, shifts (angstroms), thickness (nm) and slicing. Drag layers into entrance-to-exit order. Blank slice widths and **Global** slicing inherit the calculation settings. Each interface is a slice boundary. Select an interface to inspect the two neighboring layers in XY, XZ and YZ. The arrow controls and the shift fields edit the same values. Review **Common cell candidates** for the size/deformation trade-off, using **Balanced**, **Fixed reference** or **No deformation**.
3. **Prepare** checks the joint lateral cell, interface contacts and resource estimates. The solver seeks integer matches up to 100 per layer and direction. Repeat X/Y then tile the common cell. Cell adjustment requires explicit permission; review the reported adjustments before running. The stack is one laterally periodic specimen, not a sum of patterns. Cuts are unrelaxed; check interface registry, short contacts and convergence. Side-by-side regions, inclusions and sloped interfaces are not supported.
4. **Selected area & waves** can define one or more circles or rectangles. Coordinates are nm relative to the specimen center; taper is an inward cosine edge applied to amplitude. Each area yields a separate frame from the same exit wave per configuration. These are ideal exit-plane masks, not microscope lens models. A smaller window broadens peaks and does not remove wraparound already present in the wave. Increase the surrounding margins and check convergence.
5. **Final FFT** can pad a masked wave for near-square reciprocal sampling or a target grid. This only increases sampling density, not physical resolution. Incident fractions are per pixel relative to illumination of the full field; compare integrated spots with consistent apertures and calibration. Full exit/incident intensity is measured before masking or cropping. A value near one does not establish boundary convergence.
6. **Save complex exit waves** is optional. Local runs use autosave; the project contains a manifest, not the large wave arrays. Keep the sibling `.saed.waves` folder. Open the result, edit areas, padding or detector angle, then choose **Reprocess waves** and select all its `.saed-wave.zip` files. Propagation settings come from the saved result. Existing intensity-only files cannot be replayed.
7. **Compare** loads up to four independent result ZIPs with adjustable weights. No simulations are launched. With a current detector frame it shows the difference from the normalized weighted sum, rebinned on the current grid over common coverage. Use comparable orientations, illumination and apertures. Candidate peaks and vector sums are clues, not proof of double diffraction. Layer labels (L1, L2, etc.) follow the entrance-to-exit order and identify possible reflections of the combined pattern, not phase-resolved intensities.

**Compute limits** permits up to **16 CPU workers** and a **10240 MB memory budget**; new experiments default to **4 workers and 4096 MB**. Existing projects retain their explicit values. More workers can accelerate parallel tasks but can also increase memory use and overhead. The memory budget is a preflight allowance, not an allocation or a speed control; keep it below available RAM and leave room for the application and operating system.

The multislice preparation safety cap is **100,000,000 atomic sites**, checked before orthogonal-cell expansion and before allocating the repeated slab (including the portion subsequently cut away). This is not an abTEM physics limit or a guarantee that a specimen will fit in RAM. Raising the cap does not change smaller manual-repeat calculations, but automatic searches may now select larger specimens when other limits permit. The independent memory, grid and slice checks remain in effect. The memory estimate does not account for every atom array, Python object or browser buffer. At 100 million sites, float64 coordinates alone take 2.4 GB, before atomic numbers, copies, potential arrays or FFT workspaces. Large previews can exhaust RAM or freeze a browser; increase specimen size gradually. The specimen view includes every prepared site plus display-only boundary copies, without atom subsampling. Large views use GPU-instanced analytical sphere surfaces and compact coordinate buffers to reduce rendering cost while preserving depth, colors and occupancy sectors. Rendering a very large specimen still depends on browser/GPU capacity. **Open** automatically checks archive and expanded-array sizes against about 50% of available RAM, including Linux container limits, with a 16 GB ceiling (1 GB fallback if memory information is unavailable). This replaces the manual expanded-size entry; it leaves headroom but cannot guarantee that loading and plotting will fit in memory. Headless multislice results defer slab-preview reconstruction until requested. Older saved projects with sampled previews must be prepared again to display the complete specimen.

Before rendering a specimen, choose **Static 2D**, **Interactive 3D**, or **Skip preview**. The choice is retained across Prepare, Run and series frames; use **Choose preview** to change it. Static 2D shows beam/side projections of the full specimen and the prepared repeating cell. Above **1,000,000 atoms/sites**, the two full-specimen panels become schematics with one repeating cell, Repeat X/Y multipliers and the actual thickness in nm inside the slab outline; the two enlarged repeating-cell panels remain. This can avoid expanding compact saved slab data just for a preview. Static images reduce scene/browser memory, not simulation memory. Interactive 3D asks again when a large frame exceeds the previously approved size. Skip preview leaves numerical results available; **Show specimen** allows a later retry. These controls are separate from the 100-million-site preparation cap.

When **Auto square-pixel search** misses its target by more than 5% in either dimension, **Job log** reports a target-oriented alternative: Repeat X/Y, detector dimensions, atoms before thickness cut, required FFT grid, estimated workspace plus detector buffers at the current worker count and with one worker, and the limits exceeded by that candidate. The diagnostic ignores atom, FFT and memory budgets only for estimating the alternative, never for allocating it. It retains the 4096-repeat search bound and the square-pixel/target-size scoring. Whole-cell tiling may still prevent a close match even without resource restrictions. Diagnostics are saved with the result and are also written to calculation-worker logs.

Standard installs and Docker images now include abTEM 1.1.0, ASE, Dask and threadpoolctl. For desktop builds, install `.[package]` before packaging; this also installs PyInstaller, its maintained hooks and pywebview. PyInstaller follows imports in the build environment, not `requirements.txt` directly. Both packaging scripts require abTEM and include its parameter tables, configuration, source files and version metadata. The macOS workflow tests small Bloch-wave and multislice calculations inside the packaged executable before publishing the artifact. Native UI and download-dialog behavior still require testing on each target OS. Docker/Render no longer needs `CRYSDIS_ABTEM=1`; standard builds include the larger dependency set, and cloud calculations must fit the server's actual CPU/RAM. The old `.[abtem]` installation spelling is retained as a compatibility alias.

For the module documentation and paper reference, see [abTEM and Citation](#abtem-and-citation).

### Crystal Viewer

1. Choose a crystal and enter a zone axis such as `100`, `110`, or `0001`.
2. Press `Apply`.
3. Add planes such as `123 (411) 1,1,4` or vectors such as `100 114 [123] *1,2,3` (see Input Formats below).
4. Rotate the 3D crystal with the mouse. Press `Sync` to update the diffraction pattern to the current view.
5. Use `Download` to export images.
6. Use `Combo panel` to overlay diffraction patterns from multiple panels.

`Add panel` cycles through the Crystal List: FCC, BCC, HCP, then custom structures in alphabetical order, before starting over. With only the built-in structures, it repeats FCC, BCC, and HCP.

### Builder Coordinates

The crystal builder offers **Fractional** and **Cartesian (nm)** beside **Atom sites**. Switching converts the existing coordinates, not just their labels. For a cubic cell with `a = b = c = 0.3 nm`, `(0.5, 0.5, 0.5)` becomes `(0.15, 0.15, 0.15) nm`.

Cartesian coordinates use the crystallographic Cartesian frame: **a** lies along x and **b** lies in the xy plane. Skew, hexagonal, and triclinic cells use the full lattice matrix, not independent multiplication by a, b, and c. Coordinates on screen stay in the selected representation when lattice parameters change: fractional values track the resized cell, while Cartesian values keep their physical positions. Saved structures, symmetry expansion, chemical formulas, and CIF export continue to use fractional coordinates internally.

### Input Formats

In the **Plane** and **Vector** fields, use **spaces to separate different entries** and **commas to separate the components of one entry**. Compact and bracketed forms can be mixed in the same field.

| Entry type | Accepted examples |
| --- | --- |
| Real-space vector (`u,v,w`) | `114`, `1,1,4`, `[114]`, `[1,1,4]`, `[1 1 4]` |
| Reciprocal vector (`*u,v,w`) | `*123`, `*1,2,3`, `*[123]`, `*[1,2,3]`, `*[1 2 3]` |
| Plane (`h,k,l`) | `411`, `4,1,1`, `(411)`, `(4,1,1)`, `(4 1 1)` |

The letters above stand for integer indices. Reciprocal vectors also accept `r` or `R` instead of `*`, for example `r123`, `R1,2,3`, `r[123]`, and `R[1,2,3]`.

Examples with multiple entries:

- Vector: `100 114 [123]` displays all three vectors.
- Vector: `1,1,4 *1,2,3` mixes a real-space vector and a reciprocal vector.
- Plane: `123 (411) 1,1,4` displays all three planes.

For negative or multi-digit components, use forms such as `1,-1,10`, `[13 3 0]`, or `(1 2 27)`. Compact notation treats each digit as a separate component, so use commas or spaces inside brackets/parentheses to make multi-digit indices unambiguous. When mixing entries, enclose space-separated components in brackets/parentheses, or use commas without brackets.

Use `100 114`, not `100,114`, for two separate vectors or planes: commas mean components, not separate entries. Hexagonal structures also accept four-index forms such as `10-10`, `1,0,-1,0`, `[1 0 -1 0]`, or `(1 0 -1 0)` in the corresponding field.

### Diffraction Brightness

New kinematic sessions default to **300 kV**, **150 mm** camera length and **Histogram** diffraction contrast. **Advanced > Diffraction contrast** sets the global mode; **Diffraction patterns > Contrast mode** in panel settings provides a local override. Both modes apply to ordinary/combo panels, previews, PNGs and animations.

**Histogram** maps uncompressed relative intensities from the panel background to the diffraction color, using linear, logarithmic or square-root contrast. Its histogram counts **reflections, not detector pixels**. Drag horizontally to set contrast limits; double-click or check **Auto contrast** to restore the full range. Turning Auto off freezes the current limits without moving the histogram. The direct beam stays in the histogram/reference even when hidden. Relative intensities at or below **1e-15** are omitted from this display and its automatic limits: this is a tolerance for negligible signals/numerical residue, not a universal physical definition of zero or a change to dynamical calculations.

**Classic** retains the original appearance. Only this mode enables **Spot intensity threshold**, **Uniform spot brightness**, and **Compression factor**. The threshold (default **1e-7**, range 1e-10 to 1) applies after compression. For positive C, compression is `log(1 + C*I) / log(1 + C)`; C=0 leaves normalized intensities unchanged. The 0-200 compression control remains available with uniform brightness enabled. Uniform brightness changes brightness, not which reflections survive the threshold. Classic retains its visibility floor; use numerical intensities for quantitative comparison.

**Spot size scaling effect** is independent of brightness in either mode; zero gives equal diameters. Hover always reports uncompressed relative intensity, with three decimal places and scientific notation for nonzero values below 0.01, such as `1.235e-5`. These kinematic intensities and dynamical incident-beam-relative intensities do not share an absolute scale.

For Ewald-sphere views labeled as an exact integer zone (within the same 0.5-degree tolerance used by the zone annotation), coincident reciprocal columns display one representative reflection, retaining the direct beam at the center. Off-zone views labeled `~[hkl]` retain distinct off-zone reflections. This display handling does not alter raw scattering calculations.

### Panel Display Settings

Open an ordinary panel's **gear icon** to customize its drawing. All sections start collapsed, with **Diffraction patterns** first, followed by **Crystal frame**, **Atom sizes**, **Displayed cells**, **Vector/Plane colors**, **Panel background colors**, and **Annotations**. These sections are also available in **Global display settings**.

- Show/hide frame lines, change their color and thickness (0.25x to 20x), and show either the **Original cell** frame or **Every cell** frame. Adjacent cells share their common edges; those lines are drawn only once.
- **Frame opacity** is in **Crystal frame**. **Vector/Plane colors** contains **Vector opacity**, **Reciprocal vector opacity**, **Plane fill opacity**, and **Plane edge opacity**. All use 0% for invisible and 100% for opaque. Their defaults are 72%, 95%, 78%, 36%, and 90%, respectively. Frame opacity follows frame inheritance; annotation opacities follow color inheritance. The panel preview, live crystal, PNG downloads, and both animation renderers use these settings. Reciprocal-vector bead opacity scales with its vector opacity. PNG frame and reciprocal-vector opacity match the interactive view.
- **Vector text size/opacity** and **Plane text size/opacity** control annotation labels independently of the arrows and planes. Text size ranges from 25% to 300% of the original size. Default text opacity is 95% for vectors (including reciprocal vectors) and 90% for planes; 0% hides only the corresponding labels. These settings follow color inheritance and affect the preview, live view, PNG downloads, and both animation renderers. The toolbar's **Crystal annotations** checkbox still shows/hides all labels.
- Change all atom radii together, or scale individual elements. The two percentage factors multiply. A mixed-occupancy sphere uses the occupancy-weighted average of its constituent elements' size factors.
- Set signed total cell counts along the lattice vectors **a (x)**, **b (y)**, and **c (z)**, not the screen axes. `2,1,2` displays four cells. `-2,1,2` also displays four, extending toward negative a instead of positive a. The original cell always remains included: `2` spans fractional coordinates 0 to 2, while `-2` spans -1 to 1. Counts of `1` and `-1` both mean just the original cell; zero is invalid.
- Enable **Extend planes and vectors** to clip planes to the expanded block and extend vectors to fit it, preserving their directions. Otherwise annotations remain in the original cell. Reciprocal arrows remain directional illustrations, not a physical real-space length scale.
- **Global display settings** in Advanced sets defaults for all seven sections, including per-element atom sizes, diffraction appearance, vector/plane palettes, backgrounds, and annotations. New panels follow these defaults. Until panel settings are first confirmed, opening the dialog starts the section-level **Use global...** checkboxes unchecked except **Use global background settings**. Existing local or saved-view overrides are preserved. After **Apply/Close**, each section's checked or unchecked choice is remembered when reopening. Uncheck a section to edit it locally; check individual sections or use **Follow global settings** to opt back in. Opening or closing without applying leaves live inheritance unchanged. Local sections remain unchanged when global settings are applied. In global settings, keep **Crystal default diffraction color** checked to retain each crystal's own default instead of assigning a common diffraction color. Panel settings instead have a reset icon beside the diffraction color field; it restores that crystal's default in the pending edits.
- **Diffraction patterns** contains **Simulation method**, **Camera length**, **Voltage**, **Thickness**, **Maximum hkl**, **Spot intensity threshold**, **Compression factor**, **Spot size scaling effect**, **Uniform spot brightness**, **Show direct beam (000)**, **Spot size** (10-300%), **Spot opacity** (0-100%), and diffraction color. Global controls share their scientific values with Advanced settings. Thickness is available only for the Ewald-sphere method. The threshold accepts scientific notation from 1e-10 to 1 and applies after compression (0-200; zero disables compression). Size scaling (0-1) controls intensity-dependent size variation; zero gives equal sizes. Spot size and opacity multiply the drawn sizes and brightness without altering physical intensities. Hiding the direct beam removes only the central (000) spot, without renormalizing the other reflections.
- **Use global diffraction settings** controls the whole diffraction section, including **Maximum hkl**. When unchecked, the maximum is editable from 1 to 30; there is no separate maximum-hkl inheritance checkbox. Previews, static downloads, saved local settings, and both animation renderers use panel parameters. The animation window's explicit diffraction-method choice overrides the panel method for that animation. Older saved views without scientific parameters continue to use global values. Combo overlays use each source's intensity and appearance settings but map positions to the global camera/voltage detector scale, so their shared reciprocal-space scale bar remains meaningful even when individual panels have different camera settings.
- **Auto color contrast**, beside diffraction color, is checked by default for every structure. It brightens the chosen color on dark backgrounds and darkens it on light backgrounds while retaining its hue, without forcing colored spots to black. Typing a color or choosing one in the palette unchecks it, even when manually returning to the default color. Recheck it to adapt a custom color. The reset icon restores the crystal's default color and checks Auto color contrast. The chosen base color and switch are retained in saved views; older saved views keep their already-rendered colors unchanged. These rules apply to previews, combo overlays and exports too.
- A custom panel's chosen base diffraction color stays unchanged when switching crystals, even if it matches one crystal's default. Resetting the color restores crystal-specific defaults after **Apply/Close**; those defaults then follow subsequent crystal changes. Auto color contrast independently determines whether the chosen base color is adapted to the background.
- Live previews on the left copy the panel's crystal view and diffraction pattern, while controls scroll independently on the right. Drag the vertical divider between them to resize the preview and controls areas in 11 positions, from 100:0 to 0:100 in 10% steps. Its edge handle can reopen either hidden side; double-click restores 50:50. The divider stays vertical on narrow screens, with horizontal scrolling available for narrow controls. Each preview has an upper-right magnify/shrink icon: magnifying one gives it the whole preview area and temporarily hides the other; shrinking restores both without resetting the view. The crystal preview supports mouse rotation, pan, and zoom without synchronizing diffraction or changing the real panel. Valid edits update the preview after a short typing delay, including palette changes, frame settings, atom sizes, and expanded cells. Incomplete or invalid display settings keep their last valid preview. Unfinished marker coordinates also keep the previous marker unchanged; completed invalid markers are individually hidden until corrected.
- All panel edits are drafts, including **Reset display** and **Follow global settings**. These two buttons ask for confirmation, then update the preview and leave the window open. Cancel keeps the edits unchanged. Press **Apply/Close** to commit the settings together and close the window; closing with X or Escape discards them. Only affected crystal drawings and diffraction patterns are refreshed, with the real panel's viewing direction and roll preserved; changing cell counts refits the enlarged block. Crystal definitions, chemical formulas, and CIF exports are unchanged. Diffraction appearance edits reuse calculated reflections; changing maximum hkl recalculates them.
- **Reset vector defaults** and **Reset plane defaults** restore the respective built-in palette, geometry opacity, text size, and text opacity in the pending edits, without changing other settings.
- **Panel background colors**, between Vector/Plane colors and Annotations, sets separate crystal and diffraction backgrounds. **White background** and **Black background** set both backgrounds to the chosen color and enable **Automatic text contrast**: vector/plane labels retain their corresponding palette hues, adjusting brightness only when needed for contrast against the crystal background. Scale bars, zone/spot annotations, and marker labels use black or white against the relevant background. Turning this off restores the original palette and stored annotation/marker label colors; it does not recolor atoms, spots, planes, or vectors. Edits preview immediately and commit with Apply/Close. Backgrounds have their own global-inheritance checkbox. Combined diffraction uses the global background. Static PNG/Three.js images and animations follow these colors; transparent exports remain transparent, with text contrast based on the configured panel background.
- **Annotations** controls the real-space scale bar, reciprocal-space scale bar, current-zone label, and spot indices globally or independently per panel. Each has a text color, font size (6-40 px in the live view), opacity, and position. Scale-bar colors also apply to their lines. Bars and zone labels can use any corner; if the reciprocal bar and zone label share a corner, the zone label is moved inward to avoid overlap. Spot indices have eight positions around their spots and a configurable gap from -20 to 40 px. Zero places the text box at the spot edge without extra padding; negative values compensate for remaining font whitespace and can overlap the spot (stopping at its center). Diagonal distances are measured radially, not once per axis. Scale-bar lengths remain physically calibrated regardless of styling.
- The two scale-bar checkboxes in **Annotations** select real space, reciprocal space, both, or neither. Applying **global** settings checks the toolbar **Scale bar** master switch when either or both bars are selected, and unchecks it when neither is selected. If the global choices match (both on or both off), toggling the toolbar switch also sets both global checkboxes and updates panels that follow global annotations. If exactly one is selected, the toolbar instead hides/restores that selection without changing it. Panel-only edits never change the toolbar switch, and toolbar toggles preserve local annotation choices. **Current zone** and **Spot indices** remain the master switches for those labels. **Use global annotation settings** or **Follow global settings** opts a panel into global annotation defaults; otherwise its local styling is preserved. **Reset annotations** restores built-in annotation defaults in the pending edits. Annotation edits stay pending until **Apply/Close**, and update PNG and animation exports as well. Combined diffraction overlays use each source's spot-index style and global styling for their shared scale bar and zone label.
- The global settings window also uses **Apply/Close** to commit edits and close on success; invalid edits leave it open. After confirmation, **Reset display** in that window restores the global built-in defaults and updates their followers without closing. It never changes element colors: both saved colors and pending element-color edits are preserved.

Both crystal and diffraction backgrounds start as pure black (`#000000`) in Classic dark, including non-transparent exports. Other themes supply coordinated backgrounds, and saved global background preferences are restored on startup. Custom panel backgrounds and transparent exports remain available. This changes only the drawing background, not calculated intensities or diffraction filtering; very dark custom colors may need adjusting for visibility.

### Saved Crystal Views

Use **Save view** in a panel's settings window to keep a named display configuration without duplicating its crystal structure. It saves the pending settings and the preview's current orientation, pan, and zoom; it does not apply them to the original panel. Choose **New saved view** or select an existing view to explicitly update it. **Apply/Close** changes the live panel but never overwrites a saved view.

- Only crystals with saved views gain a small expand arrow in the left gutter of their **Crystal list** row; color dots and names stay aligned across all rows. Expand a row to open, rename, delete, or star its views. Opening a view creates a new panel without replacing existing panels. Every crystal also has an **Open in new panel** button immediately before **Export CIF**, using its starred default view when one is available.
- A starred view is that crystal's default when it is opened in a new panel or selected in a panel, including the startup crystal. Only one view per crystal can be the default; clicking its star again removes the default.
- Views include frame styling, atom sizes, displayed cells, markers, backgrounds, annotation styling/visibility, element colors, vector/plane palettes and indices, diffraction color/size/opacity, contrast settings and maximum hkl, orientation, zoom, and the crystal/diffraction divider position. Current views also capture the panel's simulation method, camera length, voltage, thickness and intensity filtering. Values are captured rather than linked to future global edits. Older views without these fields fall back to the session values. **Follow global settings**, then **Apply/Close**, releases the loaded panel's overrides without changing the saved view. Toolbar annotation switches still override that visibility when toggled.
- Views do not store the interface theme, preview-only coordinate grid, animation timeline, or a whole multi-panel workspace.
- Renaming a custom crystal keeps its views attached. **Save as a new structure** creates a separate crystal, without copying views. If a crystal's definition changes, its old default view is skipped and manually opening a saved view asks for confirmation because markers or directions may no longer fit. Review it and explicitly update the view to accept the new structure. Deleting a crystal with views also requires confirmation; deleting only a view leaves the crystal and open panels intact.

Views are stored with atomic writes in the versioned `display_presets.json`, alongside `custom_crystals.json` in the CrysDiS app-data folder. Invalid files are reported and not overwritten. Back up both files to preserve custom structures and their views. On hosted deployments this is server-side storage, shared by users of that deployment; the folder must be persistent to survive redeploys.

### Saved Element Colors

The global display settings window also has an **Element colors** section. Search by element symbol, edit its color, and press **Apply/Close**. Edits and resets remain pending until Apply. Each element has a reset icon; **Reset element colors** clears all overrides. The bulk reset asks for confirmation if any pending element color differs from its built-in default (ignoring hex letter case). Cancel keeps all edits; confirming stages the reset until **Apply/Close**. **Reset display** does not reset element colors.

Only explicitly edited elements are overridden, across all panels following global element colors, independently of the vector/plane palette inheritance checkboxes. Loaded saved views retain their captured element colors until released with **Follow global settings**. Overrides affect existing and newly loaded crystals, display previews, PNG images, and animations. Mixed-occupancy atoms blend constituent colors according to their occupancies. Unedited elements keep their structure-specific atom-site colors or the built-in element defaults. Resetting an override restores those original colors; it does not rewrite the crystal builder's atom-site colors or saved crystal definitions. Diffraction colors are separate and do not change when element overrides change.

Preferences are stored automatically on Apply in `element_colors.json` in the same user app-data folder as `custom_crystals.json`, and loaded when a new CrysDiS session opens. This separate, versioned JSON file keeps personal display preferences out of the crystal library. Writes are atomic; a save failure does not commit the pending settings. Missing preferences use the original colors, and invalid preferences produce a warning and fall back without overwriting the file. This file covers element colors; theme and global background preferences are stored separately as described below.

### Interface Themes

Open **Advanced > Theme** for a separate theme window. It offers **Classic dark** (black views), **Graphite** (charcoal views with mint/gold accents), **Light** (white views), **Forest** (pale green views), **Carbon** (black views with gold/cyan accents), **Rose** (deep plum-neutral views with rose/sage accents), **Lagoon** (pale aqua views), **Ruby** (pale rose views), **Jade** (deep green views with mint/peach accents), **Ember** (warm charcoal views with coral/ice accents), **Orchid** (pale lilac views with orchid/teal accents), and **Sky** (pale blue views with blue/berry accents). Light presets enable automatic text contrast: vector/plane labels keep their palette hues with adjusted brightness, while other annotations and marker labels use black. Choose a preset or customize the accent, secondary accent, page, dialogs/menus, panel surround, toolbar, text, and crystal/diffraction backgrounds in one color grid. **White background** and **Black background** set both panel backgrounds and enable automatic text contrast. **Dark controls** selects dark styling when checked and light styling when unchecked for inputs, menus, and checkboxes; it does not independently change the crystal or diffraction backgrounds. A small sample previews the pending colors; **Apply/Close** applies and saves them. Closing without applying discards the edits.

**Panel background colors** remains available in Global display settings and individual panel settings. Theme and Global display settings edit the same global background colors and automatic-text-contrast setting: applying either updates the other. Panels following global backgrounds update immediately; panel-specific backgrounds and saved-view overrides are preserved. New panels use the updated global backgrounds. The built-in FCC, BCC, and HCP demonstration atoms use darker cyan, orange and violet on light crystal backgrounds; explicit element colors and other structures' atoms are unchanged. Diffraction spots for **all structures** adapt to the diffraction background when **Auto color contrast** is checked, including custom colors when explicitly enabled. Combo overlays use their shared global background. This adaptation also applies to previews and exports, independently of Automatic text contrast. Neither route changes simulation parameters, camera orientation, or zoom. Transparent exports remain transparent, with foreground colors based on their configured panel backgrounds.

To keep several designs, click **Save theme**, enter a name, and save. Named copies appear in the Theme selector with **(saved)** after their names. Each copy includes all ten colors, Dark controls, and Automatic text contrast. Selecting a saved theme stages it; **Apply/Close** makes it active. Editing a saved theme creates a working Custom draft without changing the saved copy. The save icon updates that copy after confirmation; the pencil renames it, and the trash icon deletes it after confirmation. **Save theme** can instead save the edited colors under another name. Built-in themes cannot be overwritten or deleted, and duplicate names are rejected without overwriting anything.

Named themes are saved immediately in `saved_themes.json`, separately from the currently applied theme in `theme.json`, beside `element_colors.json`. Closing Theme without applying does not undo an explicit save, rename, update, or deletion. Deleting a named theme leaves the current appearance unchanged. Applying themes, editing global backgrounds, **Reset theme**, and **Reset display** do not overwrite saved copies. Writes are atomic; an invalid saved-theme file is reported and left untouched rather than silently replaced. Back up `saved_themes.json` to keep the named designs.

The preferred active theme, including global panel backgrounds, is restored on startup from `theme.json`. Older theme files without background settings remain readable and keep the former black-background default. **Reset theme** stages Classic dark, including its black backgrounds. **Reset display** keeps interface colors but resets display settings, including backgrounds. These files use the same app-data location as existing preferences, including packaged desktop builds. On hosted deployments, that directory must be persistent to retain preferences across server redeploys; it is server-side storage, not a per-browser account preference.

PNG images and both animation renderers include these display settings. Larger displayed blocks cost more to draw and export. Counts are limited to eight in either direction per axis, 216 cells total, and an estimated 30,000 displayed atoms before shared-boundary deduplication. An oversized global request is rejected before any panel changes. If switching crystals would exceed that replication limit, that panel returns to one displayed cell and stops inheriting cell counts, while retaining its styling. Single-cell structures are not truncated by this limit.

### Static Image Export

The ordinary panel's camera/download dialog offers **Current PNG exporter** and **Three.js** under **Crystal renderer**, defaulting to **Three.js**. Both save PNG image files and use the current viewing direction and roll, including unsynced mouse rotations. Three.js renders lit spheres with the same near-orthographic camera as animations. It supports the transparent-background and DPI controls; very high resolutions depend on the browser's WebGL limits. Diffraction export is unchanged.

The download dialog previews the selected crystal and diffraction images below the export controls. Visual changes update the previews automatically, without changing the live panel. Checkerboard areas indicate transparency. Previews use a limited resolution for responsiveness; downloaded files use the selected DPI. The combo download dialog also previews its combined diffraction pattern.

Both export renderers offer **Shading: None, Mild, Strong, Very strong**. The PNG exporter shades atoms; Three.js adjusts the lighting and highlights on its solid 3D geometry. The light stays upper-left relative to the image during rotation. **None** gives flat colors; **Strong** matches the previous shaded-PNG option. Both renderers start with **Mild** shading for static downloads and animations. Switching renderers restores the shading you last chose for that renderer in the dialog. Shading preserves depth overlap, partial occupancies, and translucent planes. These are surface-lighting effects, not cast shadows between atoms or bonds, and do not change the live panels.

Under **Atom sizes** in panel or global display settings, **Site occupancy colors** switches between **Occupancy sectors** (the default) and **Blended colors**. This works in live Three.js panels, settings previews, and both export renderers. A 75% Ni / 25% Ti site becomes one sphere with 75% and 25% colored sectors, shaded continuously across the sphere. Sectors face the viewer as the crystal rotates, keeping the displayed proportions constant. They show statistical site composition, not physically separated pieces of an atom. Underoccupied sites include a neutral gray sector for the missing fraction; invalid totals above 1 are normalized for drawing only and still trigger the existing warning when saving a structure or exporting CIF. Existing occupancy-dependent atom size, opacity, and depth overlap are retained. Sector colors respect structure-specific colors and global element overrides, including repeated cells.

Static downloads use the panel's **Site occupancy colors** setting directly. Change it under **Atom sizes** before opening Download. Animation windows retain their occupancy-color override; for combo animations, **Panel settings** preserves each participating panel's own choice.

**Crystal background** and **Diffraction background** in Download start with the current panel colors. When **Transparent background** is unchecked, these colors can be changed just for the export; previews update without changing the live panel. The controls are disabled for transparent exports. Changing an export background also adjusts annotation contrast, built-in demonstration atom colors and diffraction colors with Auto color contrast enabled.

Static filenames default to `{structure_name}_structure.png` and `{structure_name}_diffraction.png`, with optional DPI/transparency suffixes. Unsafe filename characters are replaced, and very long names are shortened with a stable identifying suffix. Desktop image exports add a numeric suffix when a file already exists instead of overwriting it.

Use **Batch** on the top toolbar to open Batch download and export several panels into one ZIP. Select ordinary panels and/or combo diffraction panels, choose structure-only, diffraction-only, or both per ordinary panel, and edit their filename bases. DPI, renderer, shading, transparency, optional filename prefix, and suffix settings are shared. Keep **Use each panel's backgrounds** checked to retain individual colors, or choose common export backgrounds. Repeated filenames receive numeric suffixes. Rendering runs one image at a time; Cancel stops after the current image without saving an archive. Partial failures are reported in the dialog and an `export_errors.txt` file inside the ZIP. Desktop mode asks for the ZIP save location; browser mode uses the browser download settings.

These shading and occupancy-color options are also available for normal and combo animations, including GIF and PNG-sequence output. They do not change the CIF, chemical formula, or diffraction calculation.

### Crystal Markers

In a panel's gear window, expand **Crystal markers** to add **Point**, **Line segment**, **Plane patch**, or **Polyhedron** markers. These are drawing objects only: they do not add atoms, alter occupancies, change diffraction, or enter CIF files.

The **Coordinate grid** checkbox reveals preview-only grid controls. Choose spacing of 0.1, 0.2, 0.25, **1/3** (exactly one third), 0.5, or 1 in fractional cell coordinates. Leave **Full 3D grid** unchecked for guides on the ab, ac, and bc planes, or check it for a volume grid. **Grid extent** can follow the displayed cells and markers, extend to both sides of the origin in all three lattice directions, or use custom a/b/c minimum and maximum bounds. Custom bounds must include the origin. Very large/dense grids use a coarser multiple of the selected spacing to keep the preview responsive; the effective spacing is displayed when this happens. The single-headed a/b/c arrows and grid follow the crystal's actual lattice angles, including non-orthogonal cells. The guide rotates with the crystal, is independent of the Crystal annotations switch, and is never applied to the normal panel or included in exports.

- Positions use three fractional coordinates along a/b/c or Cartesian coordinates in nm. Negative and out-of-cell positions are allowed and are not periodically wrapped. Coordinate entries accept commas, spaces, and fractions such as `1/2`. A marker is attached to the crystal frame, not the screen.
- Click the crosshair beside a position or vertex field, then click an atom in the crystal preview to fill that field. The picker uses the field's fractional or Cartesian mode, works with all displayed atoms (including expanded cells), and turns off after one selection. Click the crosshair/cancel button again to cancel. Rotation and zoom remain available while picking. **Atom position** also offers a searchable list of the first 500 atoms. Points can be viewer-facing circles or colored spheres. Adjust the radius and line thickness in nm, color, opacity, visibility, and optional name label. Labels follow the toolbar's **Crystal annotations** switch.
- Line segments offer plain, single-headed (A to B), and double-headed styles. The **Edge style** selector offers solid, dashed, dotted, and dash-dotted shafts and surface edges, in both live views and exports.
- Plane patches accept 3-64 vertices in boundary order, including concave polygons. Add/remove vertices and use their drag handles or arrow buttons to reorder them. All vertices must be coplanar (within `1e-8` of the patch's extent); repeated vertices, crossing edges, and zero-area patches are invalid.
- Polyhedra use the convex hull of 4-64 non-coplanar vertices. They can be tilted or skewed, with configurable edge and face opacity. Interior points do not affect the hull; concave solids are not inferred. Coplanar hull triangles are merged into polygon faces so internal diagonals are not drawn. The separate Box tool has been removed; older Box markers become eight-vertex, unfilled polyhedra when edited, preserving their shape and edge styling.
- Colored spheres and viewer-facing circles use a single **Marker size** percentage control. At an occupied position it defaults to that exact atom's size, including element-specific scaling and occupancy; at an empty position it defaults to **All atom sizes**, never the nearest atom. The percentage follows these defaults until manually edited. All-atom and element-specific factors multiply (for example, 120% and 150% give a displayed marker percentage of 180%); the supported range is 1% to 900%. Enter a larger percentage to surround an atom with a circle. New circles have **Line thickness** 0.005 nm; that control is disabled for colored spheres. Spheres use the same lighting as atoms in the live view and the selected atom shading in either export renderer; they still do not contribute to diffraction.
- **Transparent (hide atom)** is a point-marker option that hides the atom at its exact three-dimensional position in the preview, live view, static exports, and animations. Use the atom picker to target a site. It is a display-only visibility mask, not a transparent object painted over the scene: frame lines remain intact, atoms behind the hidden site can still be seen, and structure data, composition, and diffraction are unchanged. Only that displayed copy is hidden, not all periodic copies; a point away from any site hides nothing. Marker size and opacity do not control this binary effect. Uncheck the option, turn off the marker's **Visible** checkbox, delete the marker, or reset the display to restore the atom. Apply/Close commits the preview changes.
- Labels have adjustable size, color, opacity, screen-relative placement (center or eight surrounding directions), and gap from the marker's center. By default their color follows the marker. Empty names fall back to the marker type. The toolbar's **Crystal annotations** switch controls their overall visibility, and enabling a marker label while that switch is off gives a reminder. Coordinate fields and atom-position choices display floating-point residues smaller than `1e-14` as exactly zero, as do builder coordinates.
- While a coordinate triple is unfinished, the previous marker preview is kept unchanged, without warnings. Once all three components of every position are entered, the preview updates; invalid coordinates or geometry hide that marker and show a warning beside the fields. Correcting the input restores the marker automatically. An already-hidden invalid marker stays hidden while its correction is incomplete. **Apply/Close** still rejects incomplete or invalid markers rather than silently committing an older preview or deleting them. Closing without applying discards the draft. **Reset display** asks for confirmation and clears markers while preserving element colors. **Follow global settings** asks for confirmation and preserves both. Panel changes remain in the preview until **Apply/Close**. Markers are panel-local and are not inherited from global settings.
- Drag a position's left-hand handle to reorder line endpoints, plane-patch vertices, or polyhedron vertices. The up/down buttons remain available. A line's single-headed arrow always runs from Position A to Position B, so swapping its endpoints reverses the arrow. Reordering preserves raw input, even while coordinates are incomplete, and cancels any active atom picker.
- The crystal preview stays above the diffraction preview on the left, while the settings scroll independently on the right. Their vertical divider adjusts the space given to previews and controls without changing pending edits. Rotate, pan, and zoom the preview crystal with the same mouse controls as the normal panel. This inspection view does not rotate the live panel or synchronize diffraction, and its orientation is not applied by **Apply/Close**.
- Live Three.js, static PNG/Three.js exports, and both animation renderers include markers, depth overlap, and translucent fills. The view refits when markers extend the drawing bounds. Markers are not replicated automatically when displaying more cells.
- Marker fields shrink to share rows as the settings divider moves, including the coordinate entry and atom-position selector; they stack only when their available area is very narrow.
- Limits: 300 markers, coordinate components between -1000 and 1000 in the chosen units, and 5000 edge pieces (segments or dots) per panel. Plane patches and polyhedra retain the 64-vertex limit. Markers are session display settings, not entries in the persistent crystal library; animation ZIP metadata records them.

Click an atom in either a normal crystal panel or the settings preview to inspect its element/site label, fractional coordinates along a/b/c, and Cartesian coordinates in nm. These describe the atom center relative to the crystal origin, not the mouse's intersection with the sphere surface or the centered drawing coordinates. Boundary copies and repeated cells retain their actual positions, including negative coordinates; they are not wrapped into the original cell. The nearest atom under the pointer is selected, ignoring frame lines and annotation surfaces. Click empty space or the readout's close icon to dismiss it. Picking runs only on clicks, not on hover or during rotation, and the readout is not included in exports.

For mixed or partially occupied sites, the readout also lists each element's occupancy fraction and percentage, such as `Ni: 0.75 (75%)`. These are the actual site occupancies, not normalized drawing-sector proportions; an underoccupied site remains underoccupied in this readout. Double-clicking an atom retains the usual view reset and displays that atom's details afterward, in both normal panels and settings previews.

In normal and combo panels, drag the divider to resize the two views within the same panel. It snaps to 11 positions in 10% increments, from 100:0 through 50:50 to 0:100, so either view can be completely hidden. The handle remains at the edge to reopen a hidden view; double-click it to restore equal sizes (the default for both panel types). The split is independent for each panel and survives panel magnification and crystal changes. On narrow screens the views stack vertically and the divider adjusts their heights instead. Resizing does not change crystal orientation or diffraction data.

In a combo panel's crystal list, drag the handle at the left of a row to reorder its source crystals. The up/down buttons remain available. Reordering changes the list and overlay order, not the crystals' orientations or their bound-motion settings.

### Animation Export

Open an ordinary panel's camera/download dialog, then choose **Create animation**. The starting orientation is captured from the live crystal view, including mouse rotations that have not been synced. Animation uses an isolated copy of that panel's structure, annotations, colors, and scientific settings; it does not rotate or refresh the original panels or their bound combo panels.

- Set the starting angle in the ordinary crystal panel before opening its download dialog. The animation window uses that panel view as its only starting point, shown as **Starting panel view: [100] zone, roll 0.000 deg**, for example. Reopening the window captures the latest panel view; there are no separate starting-orientation controls.
- Add and reorder **Rotation**, **Zone axis**, and **Pause** steps. The duration arrows use half-second increments; you can also type a duration between 0.05 and 600 seconds. Moving steps offer constant speed or ease-in/ease-out. Events occupy one row on desktop, with **Start event** after **Speed** and **Snap back view** between the zone axis and duration. Small screens wrap controls to keep them readable.
- Crystal-frame rotations accept the same real/reciprocal axis indices as the panel, such as `001`, `[1,1,0]`, or `*1,2,3`. Angles retain their sign and full turns: `720` means two complete revolutions.
- Lab/screen-frame rotations accept three Cartesian components separated by commas: X right = `1,0,0`, Y up = `0,1,0`, and Z toward the viewer = `0,0,1`. Arbitrary axes such as `1,2,0` also work. Positive angles follow the right-hand rule; positive screen-Z rotations appear counterclockwise.
- Zone-axis steps offer **Snap back view**. On: smoothly transition to the same fixed, zero-roll orientation as a snapped normal panel. Off: use the shortest tilt without additional twist; exactly opposite zone axes use the current screen-up axis to choose between equally short paths. New zone steps inherit the main app's snap-back setting. A pause holds the preceding endpoint.
- **Start event: With previous** joins an event to the previous simultaneous group. A group may contain one zone target and multiple rotations, but not two zone targets or a pause. At every frame the zone motion is applied first, followed by rotations in list order, regardless of the zone row's position. Thus a zone-plus-rotation group reaches the same endpoint as executing zone first and rotation second, while both progress together. A rotation away from the zone can change the final viewing direction, just as in a normal panel.
- Simultaneous rotations are an ordered composition, not a sum of angles about different axes: reordering them can change the result. Each keeps its duration, easing, signed angle, and complete turns. Shorter events hold their completed contribution until the longest finishes; use equal durations to finish together.
- Choose the **current PNG exporter** for the depth-composited illustration style, or **Three.js** (the default for normal and combo animations) for a 3D-rendered image. Both offer the four **Shading** presets and optional occupancy sectors. Three.js uses the normal panel's 1-degree field of view for the same near-orthographic appearance. Both include the panel's planes, vectors, annotations, and scale bar settings. View framing stays fixed throughout the animation.
- Press and hold the dotted handle beside the event number, drag the row to its new position, then release. Clicking the handle alone does not move an event; the up/down arrows are an alternative. **Duplicate event** inserts an independent copy immediately below, preserving its axis, angle, reference frame/crystal, duration, speed, snap-back setting, and timing. These controls work in ordinary and combo animations and are disabled during rendering. **With previous** always refers to the event's new position after a move or copy; the normal simultaneous-event validation still applies.
- **Diffraction method** starts with the panel's current method each time you open the animation window. Combo animations use each source panel's own method by default. You can select **Ewald Sphere Kinematic** or **Pymatgen TEMCalculator** for the animation without changing the panels. Ewald follows continuous orientation; Pymatgen selects reflections from the nearest integer zone, so reflections may change abruptly during a tilt.
- Export the crystal, diffraction, or both side by side as **GIF** or a **PNG sequence (ZIP)**. **Transparent background** works with either renderer and format. PNG preserves full color and alpha, including translucent planes. The ZIP includes numbered frames and `animation.json` with timing, the captured starting orientation, and calculation settings.
- **Show crystal name** optionally adds the crystal name above the animation, without a panel-number prefix. It works with either renderer, all content choices, GIFs, and PNG sequences. Ordinary animations start with it off; combo animations start with it on. Turning it off removes the title band without resizing the crystal or diffraction view.
- Transparent GIFs offer **Clean edges (matte)** (the default) and **Dithered alpha**. There is no plane-dependent automatic mode.
- **Clean edges (matte)** blends partially transparent pixels against **Matte / slide color**, without making pixel holes in lattice lines, atom edges, labels, or planes; fully empty pixels remain transparent. Match the matte color to the intended solid slide background. Planes retain their blended appearance and rear atoms remain visible, but their pixels and antialiased edges are now opaque RGB colors, not true partial transparency. A different or textured slide background can reveal halos or filled plane regions.
- Dithered alpha retains the original screen-fixed pixel-hole approximation for use over arbitrary backgrounds, at the cost of grain and crawling edges during rotation. GIF itself only has on/off transparency and a 256-entry palette (255 colors plus transparency). Higher resolution can reduce visible pixel size, but increasing fps will not remove this grain. Use PNG sequences when you need full-color, smooth alpha independent of the background.
- **Preview** renders the complete sequence with up to 360-pixel crystal/diffraction views and 10 fps. Export uses the selected resolution and frame rate. Status text identifies Preview or Export and the frame rate actually used. For example, a 9-second sequence has 90 preview frames at 10 fps and 180 exported frames at 20 fps; both play for 9 seconds. Frames include both endpoints; their playback durations sum to the requested sequence duration, rounded to GIF's 10 ms timing units. Very fast turns at low frame rates can appear stationary or rotate backwards due to temporal aliasing; increase the duration or frame rate.
- **Loop GIF** repeats the sequence without an automatic return transition. Use matching initial/final orientations for a seamless loop, or add a return step. Save/load the sequence as JSON to reuse its events; loading never replaces the captured panel starting view, including for older saved sequences. Crystal-frame axes are interpreted for the crystal in the receiving panel.

In browser/hosted mode, downloads use the browser's save preferences. In Chrome, enable **Settings > Downloads > Ask where to save each file before downloading** to choose the location and name. Animation exports use the **File name** field; saved event sequences suggest `crysdis_animation.json`.

Packaged desktop mode (or `CRYSDIS_DESKTOP=1`) explicitly opens a native **Save As** dialog for sequence JSON and normal/combo animation GIF or ZIP exports, even if the interface opens in a browser. Choose both filename and location there; the selected animation format determines the extension. The picker opens before animation rendering, and canceling saves nothing. The last selected folder becomes the current export folder. Native-window mode uses pywebview's save dialog; otherwise the app tries the system picker (Zenity/KDialog/Yad on Linux, or Tk). If no picker is available, it reports an error instead of silently saving. Static-image and CIF exports retain their existing export-folder controls.

Export runs on demand, supports cancellation, and removes temporary frames afterward. Large structures, high `Max hkl`, long sequences, and high resolutions increase export time. There is a 5000-frame limit per export. Pillow and SciPy are used; ImageIO and FFmpeg are not required for GIF or PNG-sequence export.

### Bound Multi-Panel Animation

Open a combo panel's camera/download dialog and choose **Create animation**. Its source crystals move together during export, regardless of the live **Bind crystal motion** checkbox; no live panels or binding settings are changed. Their starting views, structures, annotations, display settings, and colors are captured when the animation window opens. **Include other bound panels**, when available, also includes panels connected through other enabled motion bindings.

- Each moving event has a **Reference crystal**. For example, tilt to `[111]` in panel 1, then to `[001]` in panel 2. Crystal-frame axes and zone targets are interpreted using that event's reference crystal; every other crystal follows the same screen-frame motion, preserving the original orientation relationship. **Snap back view** applies to the reference crystal, not independently to each follower. Lab/screen axes are shared by all participants.
- Full turns, pauses, easing, and **With previous** work as in ordinary animations. A simultaneous group permits one zone target and multiple rotations, even with different reference crystals. Zone motion is composed first, then rotations in row order; reordering rotations can change the result. Missing reference panels are rejected rather than silently substituted.
- **Crystals + combined diffraction** creates a grid of crystal views and one diffraction overlay. **Individual panels in one image** creates one grid animation, with crystal-only, diffraction-only, or both chosen separately for each panel. **Combined diffraction only** exports the overlay alone. **Show crystal name** controls labels in every layout, including separate files: each source is labeled with its crystal name only, and an overlay lists its source crystal names joined by `+`. Source order and diffraction colors follow the combo's participants.
- **Separate files for each panel** exports a ZIP containing `panel_1.gif`, `panel_2.gif`, etc., or one numbered PNG-sequence folder per panel. Each panel has its own content selector. The ZIP includes `animation.json` with reference events, captured orientations, calculation settings, and shared timing. All files have identical frame counts and frame durations, but separate GIF playback in presentation software is not guaranteed to stay synchronized. Use a single composite GIF for guaranteed synchronization within the file.
- Separate-file **Preview** displays the outputs together in one grid; it does not change the separate-file export. Both crystal renderers, diffraction methods, and the matte/dithered GIF transparency choices remain available. The chosen GIF transparency mode applies consistently to all participants, regardless of whether they contain planes; PNG sequences always preserve full alpha.
- For **Individual panels in one image** and **Separate files for each panel**, each panel's content selector appears immediately below the export-layout/format row. These choices are retained when switching layouts; only included panels are shown.
- Saved bound sequences retain the reference panel IDs. Load them with those panels included; starting views remain those captured from the current panels. Ordinary single-panel sequences can also be loaded and initially use the first participating panel as their reference.

Bound exports additionally limit the total to 20,000 panel frames; combined images are limited to 32 megapixels per frame. **Tile height** specifies the size of each square crystal or diffraction view, not the total grid size. Three.js renders one panel stream at a time to avoid allocating an extra WebGL context for every participant. Export and preview both support cancellation.

## Run From Source

First install Git and Anaconda/Miniconda. Then clone the repository:

```bash
git clone https://github.com/hepeng1024/CrysDiS.git
cd CrysDiS
```

Create and activate the conda environment:

```bash
conda env create -f environment.yml
conda activate crysdis
```

Start CrysDiS:

```bash
python CrysDiS.py
```

Then open:

```text
http://127.0.0.1:8080
```

Choose another port when needed:

```bash
NICEGUI_PORT=8094 python CrysDiS.py
```

On Windows PowerShell:

```powershell
$env:NICEGUI_PORT = "8094"
python CrysDiS.py
Remove-Item Env:\NICEGUI_PORT
```

## Update A Clone

```bash
cd CrysDiS
git pull
conda env update -f environment.yml --prune
conda activate crysdis
python CrysDiS.py
```

## Run With Pip

From this folder:

```bash
python -m pip install -e .
python CrysDiS.py
```

Then open:

```text
http://127.0.0.1:8080
```

## User Data And Privacy

- CIF files are uploaded through the browser and parsed by the running CrysDiS app.
- Bundled structures are read from `custom_crystals_local.json`.
- User edits and CIF imports are saved to the operating system's CrysDiS app-data folder.
- Desktop package image exports are saved to the selected export folder, initially `Downloads` (falling back to the app-data exports folder if needed). Sequence JSON and animation exports use a native Save As dialog.
- Hosted web exports use the browser's normal download behavior instead of saving files on the server.
- On a shared hosted deployment, saved custom structures and crystal views may be visible to other users of that same deployment account.
- For sensitive unpublished data, prefer the local desktop package, a private lab server, a university VM, a VPN-protected service, or a private cloud app with authentication.

Common user-data locations:

```text
Windows: %LOCALAPPDATA%\CrysDiS\custom_crystals.json
Linux:   ${XDG_DATA_HOME:-~/.local/share}/CrysDiS/custom_crystals.json
macOS:   ~/Library/Application Support/CrysDiS/custom_crystals.json
```

## Developer Documentation

Developer notes have been moved out of the main README:

```text
docs/PACKAGING.md
docs/DEPLOYMENT.md
```

Use `docs/PACKAGING.md` for Windows/Linux/macOS package-building notes. Use `docs/DEPLOYMENT.md` for Docker, Render, and hosted deployment notes.

The 3D renderer supports both NiceGUI's older direct-mesh interface and its newer asynchronous scene-object interface. If an older CrysDiS checkout shows only the specimen outline after a NiceGUI upgrade, update the application source (including `CrysDiS_scene.py`) and restart/redeploy; an existing desktop executable needs rebuilding. Static 2D previews and simulation arrays are independent of this browser rendering issue. The optional `scripts/check_scene_browser.py` regression checks atoms, occupancy sectors, markers, redraws, rotation, PNG export, responsive rendering and Prepare/3D interaction using Playwright and local Chrome.

## Main Files

- `CrysDiS.py`: main app
- `CrysDiS_views.py`: versioned saved-view storage (bundled with the main app)
- `CrysDiS_scene.py`: shared NiceGUI/Three.js scene compatibility helpers (bundled with the main app)
- `CrysDiS_numerics.py`: propagation grids, layer slicing and physical exit depths
- `CrysDiS_stack.py`, `CrysDiS_observation.py`, `CrysDiS_multiphase_ui.py`: vertical specimen construction, exit-plane analysis and editors
- `custom_crystals_local.json`: bundled custom crystal seed/library data
- `assets/`: app icons and bundled runtime assets
- `environment.yml`: conda environment for running from source
- `requirements.txt`: pip dependency list used by `environment.yml`
- `pyproject.toml`: Python project metadata and dependencies
- `Dockerfile`: reproducible container build
- `.dockerignore`: keeps the Docker build context small
