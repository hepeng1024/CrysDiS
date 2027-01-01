# Headless SAED Batch Calculations

Use CrysDiS to design experiments, calculate them on another computer without NiceGUI or a browser, and open each completed result in CrysDiS for analysis.

## Export Jobs

1. In **Dynamical SAED**, select the crystal and set **Specimen & beam**, **Experiment**, **Calculation**, and **Thermal & site disorder**.
2. Click **Export job**, enter a unique descriptive name, and save the `.saed-job.json` file. Prepare and Run are not required. With Auto square-pixel search, export resolves repeats locally without allocating the full slab or running diffraction; matching Prepare/Run results are reused.
3. Repeat for each experiment. Put the files into a folder such as `jobs`. Prefix filenames with `001_`, `002_`, etc. to choose their order.

Each job includes the structure, occupancies, random seed and calculation settings. The batch computer does not need the original CIF or your crystal library. Export uses the current inputs, not the settings of a previously calculated result. JSON files contain data, not executable Python.

**Fixed tiling:** exported auto-search jobs contain `auto_square_pixels: false`, actual `repeat_x`/`repeat_y`, and a `repeat_plan` with one pair per rotation orientation (one pair for other experiments). The ordinary repeat fields show the first orientation. Batch resources are checked again, but the worker never searches again or silently shrinks the specimen. An insufficient budget fails that job and proceeds to the next; reduce workers or supply an appropriate memory budget to keep the intended geometry.

**Job format 5 (development source):** use the same source revision and matching versions of abTEM (1.1.0), ASE, NumPy and SciPy on the exporting and computing machines. Every multislice job locks the actual grid, sampling, slice widths, exit indices and physical depths per orientation, even with manual repeats. Each worker checks the resolved geometry before propagation. To finish an older job or resume older checkpoints use the original runner and environment. Old `.saed.zip` results remain viewable. For a new calculation, review the settings in the GUI and export a new job to a separate output directory. Do not combine old and new checkpoints.

**Inspect jobs:** use **Dynamical SAED > Open** to load a `.saed-job.json` into all simulation controls without starting a calculation. The Calculation menu shows locked repeats and, for rotation series, a per-angle table. **Edit repeats** releases the plan for manual editing; checking Auto square-pixel search requests a new local search. Editing the rotation schedule also releases the plan with a notification. Manual repeats support 1 to 100; previously automatic choices above 100 remain supported as locked plans and offer **New search** instead of manual editing.

## Vertical Stacks, Selected Areas and Exit Waves

Use the **same updated source build and scientific libraries** for export, calculation and merge. Released v0.3.0 runners do not understand version-5 jobs. Choose **Multislice > Single pattern**, prepare the stack, review the common cell, adjustments and contacts, and export normally. Stack export builds one common repeat to lock the layer matches, reference cells, layer slices, lateral repeats and grid. It does not run diffraction. A receiving runner checks the lock and its local resources; it cannot silently search for a smaller geometry. Use the same master-seed assignment, unequal group sizes and merge commands below.

Selected areas are frames of one result, not extra propagation jobs. Optional **Save complex exit waves** writes one unmasked wave per configuration, not one per selected area. Budget approximately Nx times Ny times 8 bytes (32-bit components) or 16 bytes (64-bit components) per configuration, using the propagation grid, plus space for projects, checkpoints and any upload copies.

- Ordinary jobs put waves beside the result in `<stem>.saed.waves/`. Distributed jobs save `config_0001.saed-wave.zip` etc. alongside the corresponding `.saed-config.zip` checkpoints. Preserve both for resume. The runner verifies requested waves before skipping a checkpoint.
- Merge **checkpoints**, not wave files. Intensity merging does not require moving the waves. For replay, collect exactly the corresponding wave files with their original names (only the included IDs for a partial result). Open the merged `.saed.zip`, change observation settings under **Selected area & waves**, choose **Reprocess waves**, and select those files. A mismatched or corrupt file is rejected. Save the new result separately.
- To inspect excess spots without launching any more calculations, open a combined pattern and use **Compare** to load independently calculated reference results. Keep voltage, orientation, apertures and normalization comparable.

## Configuration Checkpoints and Multiple Computers

This optional workflow is for **multislice** with thermal displacements and/or mixed or partial occupancies. Bloch waves uses an averaged periodic potential, not independent configurations. An ordered specimen with thermal displacements disabled needs only one ordinary calculation.

1. Set **Configurations** to the total ensemble size, for example 16.
2. In **Export job**, enable **Master-seed configuration checkpoints**. Set **Master seed** (42 is fine).
3. Set **Job groups / computers** for an even split, or enter custom counts in **Configurations per group (optional)**, such as `12, 3, 1`. Custom counts determine the group count automatically and must be positive whole numbers adding up to the available configurations. Leave the field blank to return to an even split. A single group produces one JSON job; multiple groups produce a ZIP containing separate `.saed-job.json` files. Extract this ZIP before running jobs.
4. Give each computer different group files. For 16 configurations, `12, 3, 1` assigns IDs 1-12 to group 1, 13-15 to group 2 and 16 to group 3. Filenames include each group's configuration count, for example `experiment_group_001_12configs.saed-job.json`. An even four-group split assigns IDs 1-4, 5-8, 9-12 and 13-16. A computer can run several group files sequentially.
5. Run with `--resume` from the first invocation, keeping the same output folder on subsequent invocations:

```bash
python CrysDiS_batch.py experiment_group_001_12configs.saed-job.json --output results-A --workers 4 --memory-mb 8192 --resume
```

The JSON includes the source crystal, sampling, geometry inputs, locked Repeat X/Y plan, master seed, total configuration count, and assigned `configuration_indices` (zero-based in JSON; one-based in the interface/log). Opening a group JSON in CrysDiS restores the controls and shows its assigned IDs under **Thermal & site disorder**. **All configurations** explicitly releases an imported assignment. Exporting an already assigned group splits only those IDs, not the whole ensemble.

**Reassigning work:** group files are not tied to a particular computer. If computer C cannot complete its one-configuration job, stop that run and give the same JSON to A or B; do not change the seed or configuration ID. For a partly completed larger group, transfer its output/checkpoints folder too and use `--resume` with that transferred output folder. Keep only one checkpoint per global ID when merging. To split an imported group further, enter counts totaling that group's assigned count, not the original ensemble size.

Random streams are derived from `(master seed, global configuration index)`, with separate chemistry and thermal streams. IDs never restart at zero on another computer. Keep the same master seed and matching CrysDiS/abTEM/ASE/NumPy/SciPy versions everywhere; do **not** manually change the seed of each group. Different CPU/memory budgets are allowed. Each machine rechecks its capacity, but will fail rather than silently change locked tiling or scientific settings.

### What Is Saved

Each completed configuration is immediately committed as
`results-A/checkpoints/<experiment-and-assignment-id>/config_0001.saed-config.zip`.
These checksummed, compressed checkpoints contain raw detector and indexed intensities, numerical coordinates and compact repeating-cell metadata. No images, 3D scenes or full-slab preview arrays are generated. Configuration 1 also contains the representative static potential; this is not an ensemble-averaged potential.

For a thickness, rotation or precession experiment, one checkpoint contains the **entire series for one configuration**. An interruption halfway through that configuration reruns that configuration's series, not earlier completed configurations. `--resume` verifies completed checkpoints and computes only missing ones. Invalid checksums or incompatible versions are reported, never silently used. Incomplete temporary files are not counted as completed checkpoints. Run only one process per assignment/output folder at a time.

When a group finishes, its normal `.saed.zip` contains that group's average. Partial groups are clearly marked as, for example, 4/16 configurations. A one-group job automatically produces the complete final result. Ordinary jobs with the checkbox off retain their previous whole-job resume behavior.

### Merge All Computers' Checkpoints

Copy each computer's **checkpoints folder** into a separate directory on one machine. Do not combine only the group-average `.saed.zip` files. Then run:

```bash
python CrysDiS_batch.py --merge-checkpoints results-A/checkpoints results-B/checkpoints results-C/checkpoints results-D/checkpoints --output combined.saed.zip
```

For the Linux package, run the same merge with its bundled launcher:

```bash
./run_CrysDiS_batch.sh --merge-checkpoints results-A/checkpoints results-B/checkpoints --output combined.saed.zip
```

By default, the merge requires every configuration ID exactly once. Duplicate IDs, missing configurations, altered files, different experiment/master-seed settings, software versions or incompatible grids are rejected. It averages **raw intensities with equal weight per configuration**, so unequal group sizes introduce no weighting error. Display contrast, normalization and Gaussian blur are not averaged. It streams checkpoints one at a time, retaining an average and the current configuration rather than all N arrays. Open `combined.saed.zip` through **Dynamical SAED > Open** as usual.

### Inspect Results Before All Configurations Finish

Add `--allow-partial` to merge the completed checkpoints while other configurations are still running:

```bash
python CrysDiS_batch.py --merge-checkpoints results-A/checkpoints results-B/checkpoints --allow-partial --output partial.saed.zip
```

The updated packaged launcher accepts the same option in place of `python CrysDiS_batch.py`. This option requires `--merge-checkpoints` and does not change how calculations or `--resume` work.

The command collects the completed checkpoint filenames at the start and averages only those configurations. For example, 12 completed configurations from a planned 16 produce a clearly marked **12/16 partial ensemble**, divided by 12, not 16. Open the resulting `.saed.zip` normally in CrysDiS. Temporary files from unfinished configurations are ignored; the merge does not alter checkpoints or interrupt workers. It needs extra memory and CPU while reading and averaging results, so use another computer if the calculation machine is already near its resource limits.

At least one valid checkpoint is required. Duplicate IDs, corruption, mismatched settings, library versions and incompatible grids are still rejected. If configuration 1 is not included, the partial result has no representative Potential plot. Once all configurations finish, merge all checkpoints again without `--allow-partial`, using a new output filename. Existing result files are never overwritten.

Checkpointing improves recovery and distribution; it is not guaranteed to make a single computer faster or dramatically reduce peak RAM. The original backend already averaged configurations incrementally. A full slab and one configuration's calculation workspace must still fit, preparation is repeated for each configuration, and checkpoint compression/readback adds disk work. Leave disk space for one numerical result per configuration, the final result and temporary files. Grouping does not bypass affine tolerances, FFT/atom caps or memory checks. After a job fails, completed checkpoints remain and the batch proceeds to the next job.

Version-5 jobs require the updated runner. Existing packaged releases must be rebuilt to include this functionality; copying only JSON files into an older release does not update its code.

## Set Up the Calculation Computer

### Extracted Windows v0.3.0 Package

Extract the entire ZIP. Open PowerShell in the extracted `CrysDiS` folder,
which contains `CrysDiS_batch.exe`, `CrysDiS.exe` and the shared `_internal`
folder. The console executable includes Python and abTEM. These examples use
jobs and results folders under the current user's Documents folder.

```powershell
.\CrysDiS_batch.exe --help
.\CrysDiS_batch.exe "$env:USERPROFILE\Documents\SAED jobs" --output "$env:USERPROFILE\Documents\SAED results" --workers 4 --memory-mb 4096 --resume
```

The terminal shows queue progress and accepts Ctrl+C to stop a run. Use the
same output folder and `--resume` to continue. For example, after copying the
checkpoint folders from two computers into a working directory, run this from
the extracted `CrysDiS` folder with the paths adjusted for your files.

```powershell
.\CrysDiS_batch.exe --merge-checkpoints "D:\SAED\results-A\checkpoints" "D:\SAED\results-B\checkpoints" --output "D:\SAED\combined.saed.zip"
```

Open `CrysDiS.exe` and choose **Dynamical SAED > Open** to inspect a result.

### Extracted Linux v0.3.0 Package

The rebuilt Linux package includes Python and abTEM. No separate Python/Conda
installation or browser is needed for batch calculations. Keep the entire
extracted `CrysDiS` folder together. From a terminal in that folder:

```bash
./run_CrysDiS_batch.sh --help
./run_CrysDiS_batch.sh /path/to/jobs --output /path/to/results --workers 4 --memory-mb 4096 --resume
```

Quote paths containing spaces. Jobs run in filename order. Omit `--workers` and
`--memory-mb` to answer the resource prompts in an interactive terminal. The
equivalent executable command is `./CrysDiS --batch ...`; prefer the shell
launcher because it sets up the bundled runtime libraries. It does not open the
GUI or render a specimen. Use `./run_CrysDiS.sh` separately to analyze results.

For older Linux candidates, check that the extracted folder contains
`run_CrysDiS_batch.sh` before following these commands.

### Source Installation (Any Supported OS)

Use the same CrysDiS revision and Python dependencies on both computers. From the project directory, activate your working environment and install the project if necessary:

```bash
conda activate crysdis
python -m pip install -e .
python -m pip check
```

The source runner uses Python with abTEM, NumPy, ASE, Dask, threadpoolctl and psutil. The packaged Windows and Linux launchers use their bundled interpreters.

## Run the Queue

```bash
python CrysDiS_batch.py jobs --output results
```

In an interactive terminal, this asks once for CPU workers and memory budget. Press Enter for the detected defaults. With redirected input, missing choices default automatically instead of waiting for input. The installed command `crysdis-saed-batch` accepts the same options.

For an unattended run with explicit resources:

```bash
python CrysDiS_batch.py jobs --output results --workers 8 --memory-mb 16384 --resume
```

Quote paths containing spaces, including Windows paths. A directory selects its `.saed-job.json` files in filename order; explicit files, quoted wildcards, and existing `.saed.zip` projects are also accepted. Current projects supply their experiment settings, not their old numerical results. Open pre-migration projects in the GUI to review and export a new job. The file list is collected at startup, not watched continuously: jobs added later need a new runner invocation.

Useful options:

- `--dry-run`: validate and list inputs without a simulation. This does not test cell preparation or prove the calculation will fit in memory.
- `--workers auto`: use detected physical-core capacity, restricted by CPU affinity and available Linux cgroup v2 limits. An explicit positive count can exceed the GUI's 16-worker limit.
- `--memory-mb auto`: use 75% of currently available RAM at batch startup, including a detected Linux cgroup v2 memory limit. Explicit budgets can exceed the GUI's 10240 MB limit.
- `--memory-mb unlimited`: explicitly disable the working-memory budget and worker memory guard. Atom, grid, slice, beam and scientific validation limits remain. This is not recommended for an unattended first run.
- `--timeout-hours 6`: stop a job that exceeds six hours, log it, and proceed. The default is no timeout.
- `--resume`: skip a matching successful job only when its saved result checksum still matches. Failed or interrupted jobs are retried. For master-seed checkpoint jobs, verified completed configurations are reused too; only unfinished configurations run. The original invocation did not need `--resume` for checkpoints to be saved. Without this flag, work is calculated again into new outputs rather than overwriting earlier results.

Jobs run **sequentially**, each in a fresh process. Multislice uses Dask workers with single-threaded BLAS; Bloch uses the requested BLAS thread count with one Dask worker. More workers are not always faster: memory bandwidth, matrix size and available parallel work can limit scaling. Concurrent multislice tasks can consume more memory.

Workers are not a one-worker-per-configuration assignment: the runner processes checkpoint configurations sequentially. To run independent groups simultaneously on the same machine, use separate terminals with **different assigned configuration IDs and output folders**. Divide the total memory allowance between runners and leave space for the OS and preparation peaks; `auto` chooses a budget independently for each process and does not coordinate them. CPU utilization alone is not a reason to start more groups when physical RAM or the Windows commit limit is nearly full. Use the same build and master seed for all groups in one ensemble.

Terminal output includes an ASCII progress bar beside each reported calculation stage, retaining the orientation/configuration counts. It advances at backend checkpoints, not continuously within an abTEM solve, and is not an estimate of remaining time. A separate **Batch** bar counts processed jobs, including failures and resume skips. Stage updates use separate lines so redirected output remains readable.

After each successful or failed calculation, **Time taken** reports elapsed wall-clock time in hours, minutes and seconds as needed. Successful-job timing includes worker startup, calculation and result saving. Interrupted jobs also report their elapsed time; skipped and validation-only jobs do not claim a calculation time. Numeric timings remain in `batch-log.jsonl` as `elapsed_seconds`.

The memory budget feeds preparation estimates and a best-effort monitor of the worker and its child processes. It is not a hard OS allocation limit or a guarantee against exhaustion: a fast allocation can outrun the monitor. Unlimited mode may allow the OS to terminate the worker, the whole queue, or other applications. Leave RAM for the operating system and start with a smaller test batch.

The preparation cap is 100,000,000 atomic sites, including repeats before the thickness cut; this is not a promise that such a job fits in RAM. If automatic square-pixel search misses its target, the worker log and saved result include a target-oriented candidate and its required atoms, FFT grid, estimated memory at the actual batch worker count and with one worker, and exceeded limits. The candidate is only estimated, not allocated. Reopening the result in CrysDiS displays this diagnosis under **Job log**. The FFT workspace estimate scales with workers; actual memory also includes atom arrays, potential storage and other overhead.

## Saved Results and Failures

Each successful job writes a separate `.saed.zip`, including input settings, software versions, raw detector/indexed arrays, potential data when available, specimen geometry and actual runtime resources. No preview images or 3D scenes are rendered during calculation. Multislice single patterns and thickness/rotation series store their prepared repeating cells and frame descriptors rather than millions of redundant preview coordinates; CrysDiS reconstructs these slabs only after you request a preview. Ordinary multislice precession retains its existing full-slab coordinate metadata, so large precession archives can still be sizable. Configuration-checkpoint jobs use compact repeating-cell metadata for precession too.

Files use the job name and a short settings/backend fingerprint. Existing results are not overwritten. Archives are written atomically: only complete archives receive their final filename. Keep adequate disk space for temporary arrays as well as results.

- `results/logs/`: per-job progress and diagnostic tracebacks.
- `results/batch-log.jsonl`: one JSON record per attempted job, including outcome, output path and successful-file checksum.
- Terminal summary: numbers saved, skipped and failed. Exit status is 0 for success, 1 if any job failed, and 130 after Ctrl+C.

Affine tolerance, incompatible cells, resource checks and other calculation errors fail **that entire job**; the next job starts. A failed rotation series does not produce a misleading partial result archive. The runner never silently changes tolerances, removes difficult orientations or invents results. Ctrl+C stops the current job and queue while retaining earlier completed outputs. On POSIX systems, SIGTERM and terminal hangup also stop the owned worker. Forced kills, power loss and operating-system memory termination cannot guarantee cleanup; completed archives remain usable.

Resume identifies a job by its complete settings, name, resource-selection policy and backend source fingerprint (the bundled executable fingerprint in frozen builds). It does not promise to reuse results across code updates, rebuilt executables or changed resource policies. Review logs rather than assuming a completed overnight queue means every job succeeded.

## Analyze and Compare

Open the resulting `.saed.zip` in CrysDiS using **Dynamical SAED > Open**. Diffraction views, reflections, curves, exports and specimen previews use the normal analysis workspace. Multislice projects open in **Detector pixels**. The import safety allowance is automatic: about 50% of available RAM, respecting Linux hosting/container limits, with a 16 GB ceiling and a 1 GB fallback when memory information is unavailable. This bounds archive and expanded numerical data, not total application memory. Loading and plotting may need several times that space; the check cannot guarantee that every large project will fit. If a project is refused, free memory or open it on a larger-memory machine. No manual expanded-size field is needed.

The runner calls the same simulation backend as the GUI. Display contrast, blur and colors do not change calculated intensities. Numerical roundoff can vary across library versions and hardware. The original GUI compute settings stay in the saved experiment; actual batch resources are recorded separately. Exported locked repeat plans stay unchanged across different memory/worker budgets. For strict comparisons, also use the same scientific parameters, seed and software versions.
