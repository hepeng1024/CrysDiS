# Headless SAED Batch Calculations

Use CrysDiS to design experiments, calculate them on another computer without NiceGUI or a browser, and open each completed result in CrysDiS for analysis.

## Export Jobs

1. In **Dynamical SAED**, select the crystal and set **Specimen & beam**, **Experiment**, **Calculation**, and **Thermal & site disorder**.
2. Click **Export job**, enter a unique descriptive name, and save the `.saed-job.json` file. Prepare and Run are not required.
3. Repeat for each experiment. Put the files into a folder such as `jobs`. Prefix filenames with `001_`, `002_`, etc. to choose their order.

Each job includes the structure, occupancies, random seed and calculation settings. The batch computer does not need the original CIF or your crystal library. Export uses the current inputs, not the settings of a previously calculated result. JSON files contain data, not executable Python.

## Set Up the Calculation Computer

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

Earlier v0.3.0 candidates without `run_CrysDiS_batch.sh` do not provide this
entry point. Windows/macOS builds need equivalent early batch/worker dispatch
and their own verification; this Linux launcher cannot be used on those OSes.

### Source Installation (Any Supported OS)

Use the same CrysDiS revision and Python dependencies on both computers. From the project directory, activate your working environment and install the project if necessary:

```bash
conda activate crysdis
python -m pip install -e .
python -m pip check
```

The requirements include abTEM, NumPy, ASE, Dask, threadpoolctl and psutil. The runner itself never imports NiceGUI or launches a browser. Running the `.py` source requires a regular Python environment; the rebuilt Linux launcher above uses its bundled interpreter instead.

## Run the Queue

```bash
python CrysDiS_batch.py jobs --output results
```

In an interactive terminal, this asks once for CPU workers and memory budget. Press Enter for the detected defaults. With redirected input, missing choices default automatically instead of waiting for input. The installed command `crysdis-saed-batch` accepts the same options.

For an unattended run with explicit resources:

```bash
python CrysDiS_batch.py jobs --output results --workers 8 --memory-mb 16384 --resume
```

Quote paths containing spaces, including Windows paths. A directory selects its `.saed-job.json` files in filename order; explicit files, quoted wildcards, and existing `.saed.zip` projects are also accepted. Existing projects supply their experiment settings, not their old numerical results.

Useful options:

- `--dry-run`: validate and list inputs without a simulation. This does not test cell preparation or prove the calculation will fit in memory.
- `--workers auto`: use detected physical-core capacity, restricted by CPU affinity and available Linux cgroup v2 limits. An explicit positive count can exceed the GUI's 16-worker limit.
- `--memory-mb auto`: use 75% of currently available RAM at batch startup, including a detected Linux cgroup v2 memory limit. Explicit budgets can exceed the GUI's 10240 MB limit.
- `--memory-mb unlimited`: explicitly disable the working-memory budget and worker memory guard. Atom, grid, slice, beam and scientific validation limits remain. This is not recommended for an unattended first run.
- `--timeout-hours 6`: stop a job that exceeds six hours, log it, and proceed. The default is no timeout.
- `--resume`: skip a matching successful job only when its saved result checksum still matches. Failed or interrupted jobs are retried.

Jobs run **sequentially**, each in a fresh process. Multislice uses Dask workers with single-threaded BLAS; Bloch uses the requested BLAS thread count with one Dask worker. More workers are not always faster: memory bandwidth, matrix size and available parallel work can limit scaling. Concurrent multislice tasks can consume more memory.

Terminal output includes an ASCII progress bar beside each reported calculation stage, retaining the orientation/configuration counts. It advances at backend checkpoints, not continuously within an abTEM solve, and is not an estimate of remaining time. A separate **Batch** bar counts processed jobs, including failures and resume skips. Stage updates use separate lines so redirected output remains readable.

After each successful or failed calculation, **Time taken** reports elapsed wall-clock time in hours, minutes and seconds as needed. Successful-job timing includes worker startup, calculation and result saving. Interrupted jobs also report their elapsed time; skipped and validation-only jobs do not claim a calculation time. Numeric timings remain in `batch-log.jsonl` as `elapsed_seconds`.

The memory budget feeds preparation estimates and a best-effort monitor of the worker and its child processes. It is not a hard OS allocation limit or a guarantee against exhaustion: a fast allocation can outrun the monitor. Unlimited mode may allow the OS to terminate the worker, the whole queue, or other applications. Leave RAM for the operating system and start with a smaller test batch.

The preparation cap is 100,000,000 atomic sites, including repeats before the thickness cut; this is not a promise that such a job fits in RAM. If automatic square-pixel search misses its target, the worker log and saved result include a target-oriented candidate and its required atoms, FFT grid, estimated memory at the actual batch worker count and with one worker, and exceeded limits. The candidate is only estimated, not allocated. Reopening the result in CrysDiS displays this diagnosis under **Job log**. The FFT workspace estimate scales with workers; actual memory also includes atom arrays, potential storage and other overhead.

## Saved Results and Failures

Each successful job writes a separate `.saed.zip`, including input settings, software versions, raw detector/indexed arrays, potential data when available, specimen geometry and actual runtime resources. No preview images or 3D scenes are rendered during calculation. Multislice single patterns and thickness/rotation series store their prepared repeating cells and frame descriptors rather than millions of redundant preview coordinates; CrysDiS reconstructs these slabs only after you request a preview. Multislice precession retains its existing full-slab coordinate metadata, so large precession archives can still be sizable.

Files use the job name and a short settings/backend fingerprint. Existing results are not overwritten. Archives are written atomically: only complete archives receive their final filename. Keep adequate disk space for temporary arrays as well as results.

- `results/logs/`: per-job progress and diagnostic tracebacks.
- `results/batch-log.jsonl`: one JSON record per attempted job, including outcome, output path and successful-file checksum.
- Terminal summary: numbers saved, skipped and failed. Exit status is 0 for success, 1 if any job failed, and 130 after Ctrl+C.

Affine tolerance, incompatible cells, resource checks and other calculation errors fail **that entire job**; the next job starts. A failed rotation series does not produce a misleading partial result archive. The runner never silently changes tolerances, removes difficult orientations or invents results. Ctrl+C stops the current job and queue while retaining earlier completed outputs. On POSIX systems, SIGTERM and terminal hangup also stop the owned worker. Forced kills, power loss and operating-system memory termination cannot guarantee cleanup; completed archives remain usable.

Resume identifies a job by its complete settings, name, resource-selection policy and backend source fingerprint (the bundled executable fingerprint in frozen builds). It does not promise to reuse results across code updates, rebuilt executables or changed resource policies. Review logs rather than assuming a completed overnight queue means every job succeeded.

## Analyze and Compare

Open the resulting `.saed.zip` in CrysDiS using **Dynamical SAED > Open**. Diffraction views, reflections, curves, exports and specimen previews use the normal analysis workspace. Multislice projects open in **Detector pixels**. The import safety allowance is automatic: about 50% of available RAM, respecting Linux hosting/container limits, with a 16 GB ceiling and a 1 GB fallback when memory information is unavailable. This bounds archive and expanded numerical data, not total application memory. Loading and plotting may need several times that space; the check cannot guarantee that every large project will fit. If a project is refused, free memory or open it on a larger-memory machine. No manual expanded-size field is needed.

The runner calls the same simulation backend as the GUI. Display contrast, blur and colors do not change calculated intensities. Numerical roundoff can vary across library versions and hardware. The original GUI compute settings stay in the saved experiment; actual batch resources are recorded separately. Changing the memory/worker budget can change the permitted tiling selected by **Auto square-pixel search**. For strict comparisons, fix Repeat X/Y and use the same scientific parameters, seed and software versions.
