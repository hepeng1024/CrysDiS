# Dynamical SAED: numerical settings and migration

This guide describes the development source, not the published v0.3.0 executables.
Use the same checkout and scientific packages for job export, calculation and merge.
For an environment cloned from an earlier editable CrysDiS install, run the following
from the project root in the **clone** to refresh its package metadata:

```bash
conda activate crysdis-abtem110
python -m pip install -e .
python -m pip check
python CrysDiS.py
```

## Choosing the numerical model

- Multislice defaults to **Exact** Fourier propagation, a **Commensurate** XY grid and **Uniform** slicing.
  To compare against earlier runs, try **Fresnel**, **Plain**, **Uniform** first. Change one control at a time.
  Bloch waves offers **Exact** (default) and **Conventional**. These controls do not guarantee identical results across releases.
- **XY sampling** is a target in angstroms. Plain uses the minimum grid count; Commensurate uses abTEM's
  grid planner on the undisturbed specimen. More grid points can increase memory without changing cell lengths.
  A vertical stack uses one XY grid for propagation through **all layers**. After matching the common
  cell, CrysDiS passes the combined X and Y positions (including layer shifts and lateral repeats) to
  abTEM. The reference layer for deformation does not get priority here. The planner considers each
  axis separately; an exact match for every spacing is not guaranteed. Check the resolved grid when
  comparing shifts, and test weak reflections at finer sampling before interpreting them.
  Neither mode strains the lattice. Repeat X/Y changes the physical extent and therefore reciprocal sampling.
  Padding a selected area affects only the final FFT.
- **Prepare** shows the resolved grid, spacings, layer thicknesses, slice count and range, and measurement depths.
  Check these before expensive runs. The memory budget is an estimate, not a process limit.

## Slice placement

| Mode | Held fixed | 10 nm requested, 1.26 angstroms per slice |
| --- | --- | --- |
| Uniform | Physical thickness | 80 equal slices of 1.25 angstroms |
| Plane-aware | Physical thickness | abTEM chooses boundaries from the atomic planes, with 1.26 as the maximum |
| Fixed slice thickness | Slice width | 79 slices of 1.26 angstroms, actual thickness 9.954 nm |

Fixed mode rounds to the nearest positive integer count (ties upward); it cuts or extends the slab,
not the lattice spacing. A change can add or remove whole atomic planes. For stacks this rounding is
independent per layer. **Global** inherits the default mode, and a blank width inherits the global width.
Every interface is a boundary. Inspect the plane gaps and dotted slice lines before choosing a fixed width.
Plane gaps are distinct site-height separations, not necessarily one crystallographic d-spacing.
Plane-aware uses abTEM's commensurate slice planner on each translated reference layer, before
thermal displacements or site sampling. Cell faces and layer boundaries can still cut through a plane.
For nonperiodic terminations, check the boundary positions and convergence, especially with infinite projection.

Thickness series select the nearest cumulative boundary to each requested depth and combine duplicate exits.
For example, a 10.86-angstrom Si [001] cell with 1-angstrom maximum slices can have 17 slices, not 11.
The exit of slice 11 in this example is at 7.126875 angstroms. Measuring there instead of at slice 17
would simulate a different thickness.

## Matching layers and inspecting interfaces

1. In **Multislice > Single pattern**, open **Vertical stack** or use **Send to dynamical simulation**
   from a kinematic combo panel. Each layer has independent orientation and shift controls. The beam is +Z.
   Edit X or Y to project that crystal direction into the detector plane and calculate the other axis.
   The most recently edited transverse direction defines the orientation together with the beam.
   Imported rotations are retained at full precision until a direction or phase is changed.
2. **Common cell candidates** compares integer multiples of each orthogonal repeat (up to 100 per axis).
   **Balanced** shares mismatch between the shortest and longest spans per direction. **Fixed reference**
   leaves the reference layer unchanged within numerical tolerance. **No deformation** requires an
   unstrained match within numerical tolerance. The automatic choice is the smallest-area permitted
   candidate among the matches found, not a guarantee of the best physical interface.
3. Compare the original and transformed lattice lengths, orthogonalization adjustment, lateral X/Y match,
   rotation and shear. The reported maximum adjustment is a component difference from the identity matrix,
   not a principal strain. Candidate memory figures are approximate; review the selected grid and full
   estimate before running. Large changes to lattice parameters can move or create apparent reflections.
4. Choose an interface and depth at the top of the **Interface inspector**. **Layers** uses the
   editable color of each layer; **Elements** uses crystal site colors. Select either adjacent layer
   in the lower-right controls. Left/right decrease/increase X or Y by 0.1 angstrom. In XZ and YZ,
   depth increases downwards, so up decreases Z and down increases it. Shifts move the lattice relative
   to the fixed layer boundaries. Recheck the nearest pair after changing shifts, orientations or order.
   The preview shows one common repeat, not all lateral repeats. It subsamples dense projections and slice
   guides for display. Numerical contact checks use the sites near the interface, including lateral images.
5. Short nearest contacts are flagged by a distance limit, or by a positive factor times the sum of the
   covalent radii. Distances below 0.5 angstroms block calculation independently of the warning criterion.
   No atoms are automatically removed or relaxed. These checks do not establish a physically stable interface.

### Worked example: FCC Ni and D024 Ni3Ti

This is a small software check, not a recommended interface structure. For a cubic Ni lattice
parameter of 3.524 angstroms and hexagonal Ni3Ti parameters a = 5.053601, c = 8.231432 angstroms:

1. Set L1 to Ni with beam `1,1,0` and X `-1,1,2`. Set L2 to Ni3Ti with beam `1,0,0`
   and X `0.5,1,0`. Use one 1 nm layer of each, Ni first. Use **Fixed slice thickness** of
   1.26 angstroms for Ni and **Plane-aware** with a 1 angstrom maximum for Ni3Ti.
2. With **Balanced** and a 1% permitted adjustment, the small common-cell match is L1: 1 x 4,
   L2: 1 x 3. The cell is approximately 0.8692 x 2.4554 nm. The signed X/Y matches are
   +0.697% / +0.569% for Ni and -0.697% / -0.569% for Ni3Ti. Changing the reference layer,
   orientation, tolerance or lattice constants can change the selected match.
3. With the origin used in the test, the Ni layer resolves to 1.008 nm and the initial
   closest contact is only 0.140 angstroms. The solver blocks the overlap. Setting L2 Shift Z
   to +0.9 angstroms raises the minimum to 1.040 angstroms. This still triggers a short-contact
   warning with the default limit; passing the overlap check does not establish physical validity.
4. The regression test splits three thermal configurations into two jobs (2 + 1), resumes the
   first, reopens a two-configuration partial merge, and compares the complete merged intensities
   and detector pixels to one unsplit run. Run it from the repository root with
   `python -m unittest discover -s tests -p test_abtem110.py`.

### Matched single-phase controls

In **Specimen & beam > Vertical stack** (or **Edit vertical stack**), choose **Matched control**
once at least two layers pass the geometry checks. Select a layer, check the two measurement
depths, and choose **Create control**. This uses the current edits and closes both windows.
Canceling the selection leaves the stack editor open. Then choose
**Run** or **Export job**. Save the result before running the next control. **Back to stack**
returns to the resolved stack in this session. Keep the original stack project for later use.

For 40 nm FCC on 40 nm Ni3Ti, create one control per phase. Each configuration propagates
through 80 nm of that phase once, recording diffraction at 40 and 80 nm. More generally the
first depth is the selected layer's actual thickness, not its cumulative depth in the stack.
The second is the actual total thickness. Both include any fixed-slice rounding in the stack.

- The control reuses the layer's orientation, transformed reference cell, entrance termination,
  lateral shifts and original slice boundaries up to the first exit. The crystal continues
  without an internal interface. The extension uses the selected slicing mode; for fixed slices
  only the final slice may be shortened to reach the total depth.
- The propagation grid, lateral box and observation settings are inherited. Each selected area
  produces a frame at each depth. Optional wave archives contain both planes per configuration.
  Use the updated batch runner and keep checkpoints from different controls separate.
- The first measurement is inside a continuous crystal. For the same incident wave, grid,
  propagation settings and slice potentials through 40 nm, the wave at 40 nm is identical
  whether propagation stops or continues. Building a separate 40 nm specimen can change
  those potentials. CrysDiS uses abTEM's default periodic potential, not explicit vacuum.
  With **Finite** projection, nearby atoms across slice boundaries contribute, including
  periodic images near the two ends of the box. With **Infinite** projection each atom
  contributes to one slice. The parent seed is inherited, but changing the number or order
  of atoms need not preserve individual displacements.
- To inspect extra spots, open the stack result and use **Compare** to load the controls. Choose
  the depth and area for each reference. A residual is a candidate for investigation, not proof
  of double diffraction.

## Batch and results

Format 5 jobs freeze the propagation grid, actual spacings, full slice schedule, measurement exits, repeats
and orientation geometry. Stack jobs also contain layer matches and transformed reference cells.
The same geometry is used across configurations. A different local resource budget may cause an error,
but must not silently change the experiment. See [batch workflow](SAED_BATCH_GUIDE.md) for grouping,
checkpointing, partial merges and resuming.

Keep the original executable or checkout **and** environment for finishing old jobs and checkpoints.
Old result ZIPs still open; viewing does not repeat propagation. For new calculations on an old project,
review inputs, prepare and export a fresh job. Keep old and new checkpoint folders separate.

## Small migration checks

These examples are numerical comparisons, not convergence thresholds. Values are direct-beam pixel
intensities relative to incident intensity. Static ordered specimens, 200 kV, 2 nm, two repeats per
lateral axis, Lobato, finite projection, 0.1 angstrom XY, 1 angstrom slice limit, 30 mrad, CPU float64.
The original column used abTEM 1.0.11 directly on the same slabs; the remaining columns use CrysDiS
with abTEM 1.1.0. Each column changes one setting from the preceding column.

| Specimen (beam; horizontal) | Original | Plain/Fresnel | Plain/Exact | Commensurate/Exact | Also plane-aware |
| --- | ---: | ---: | ---: | ---: | ---: |
| FCC Ni (110; -1,1,2) | 0.693293757 | 0.693293757 | 0.693269736 | 0.695945341 | 0.696197725 |
| BCC Fe (001; 100) | 0.755958127 | 0.755958127 | 0.755958890 | 0.758474522 | 0.758599573 |
| D024 Ni3Ti (100; 0.5,1,0) | 0.726620098 | 0.726620098 | 0.726607894 | 0.729421291 | 0.729327736 |

The commensurate grids were 192 x 126, 60 x 60 and 192 x 168 respectively. Plane-aware used
31, 29 and 31 slices rather than 20. Agreement at the central pixel does not establish agreement at
weak reflections. Check the reflections of interest with finer grids and slices, larger lateral cells
and more configurations. Intensity conservation alone does not diagnose periodic wraparound.
