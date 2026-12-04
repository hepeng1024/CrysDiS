"""Run exported CrysDiS SAED jobs sequentially, without NiceGUI or a browser."""
from __future__ import annotations

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()

import argparse
import glob
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from dataclasses import asdict
from datetime import datetime, timezone

import psutil

import CrysDiS_abtem_backend as backend


def progress_bar(progress):
    """Plain ASCII also stays readable in redirected logs and Windows terminals."""
    progress = float(progress)
    progress = min(1., max(0., progress)) if math.isfinite(progress) else 0.
    filled = int(progress * 20)
    return f"[{'#' * filled}{'-' * (20 - filled)}] {progress:6.1%}"


def format_elapsed(seconds):
    # Round before splitting so 59.96 seconds becomes 1m 00.0s, not 60.0s.
    hours, remainder = divmod(round(max(0., seconds) * 10), 36000)
    minutes, tenths = divmod(remainder, 600)
    if hours:
        return f"{hours}h {minutes:02d}m {tenths / 10:04.1f}s"
    if minutes:
        return f"{minutes}m {tenths / 10:04.1f}s"
    return f"{tenths / 10:.1f}s"


def cgroup_directories(membership=Path("/proc/self/cgroup"), mounts=Path("/proc/self/mountinfo")):
    """Locate this process's unified cgroup and all enforced ancestor limits."""
    fallback = [Path("/sys/fs/cgroup")]
    try:
        group = next(line.split(":", 2)[2] for line in membership.read_text().splitlines() if line.startswith("0::"))
        group = PurePosixPath(group)
        for line in mounts.read_text().splitlines():
            before, _, after = line.partition(" - ")
            if not after.startswith("cgroup2 "):
                continue
            fields = before.split()
            unescape = lambda value: re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)
            root, mount = PurePosixPath(unescape(fields[3])), Path(unescape(fields[4]))
            if not group.is_relative_to(root):
                continue
            relative = group.relative_to(root)
            if ".." in relative.parts:
                continue
            current = mount.joinpath(*relative.parts)
            directories = [current]
            while current != mount:
                current = current.parent
                directories.append(current)
            return directories
    except (OSError, ValueError, StopIteration, IndexError):
        pass
    return fallback


def machine_resources():
    """Leave RAM for the OS; respect CPU affinity and Linux cgroup v2 limits."""
    logical = psutil.cpu_count() or 1
    try:
        logical = min(logical, len(psutil.Process().cpu_affinity()))
    except (AttributeError, psutil.Error):
        pass
    workers = max(1, min(logical, psutil.cpu_count(logical=False) or logical))
    available = psutil.virtual_memory().available
    for directory in cgroup_directories():
        try:
            limit = (directory / "memory.max").read_text().strip()
            if limit != "max":
                used = int((directory / "memory.current").read_text())
                available = min(available, max(0, int(limit) - used))
        except (OSError, ValueError):
            pass
        try:
            quota, period = (directory / "cpu.max").read_text().split()
            if quota != "max":
                workers = min(workers, max(1, math.floor(int(quota) / int(period))))
        except (OSError, ValueError, ZeroDivisionError):
            pass
    return workers, int(available * .75 / 1024**2)


def select_resources(workers=None, memory=None, *, interactive=False):
    default_workers, default_memory = machine_resources()
    if interactive and workers is None:
        workers = input(f"CPU workers [auto: {default_workers}]: ").strip() or "auto"
    if interactive and memory is None:
        memory = input(f"Memory budget in MB [auto: {default_memory}; or unlimited]: ").strip() or "auto"
    workers = "auto" if workers is None else str(workers).lower()
    memory = "auto" if memory is None else str(memory).lower()
    runtime = backend.RuntimeResources(default_workers if workers == "auto" else int(workers),
        None if memory == "unlimited" else default_memory if memory == "auto" else int(memory))
    if runtime.memory_mb is None:
        print("WARNING: unlimited memory disables budget checks and the worker RSS guard. "
              "The OS may kill a calculation or the entire batch; system freezes remain possible.", flush=True)
    if runtime.workers > (psutil.cpu_count() or 1):
        print("WARNING: workers exceed detected logical CPUs; this is unlikely to be faster.", flush=True)
    return runtime, dict(workers=workers, memory_mb=memory)


def job_files(inputs):
    paths = []
    seen = set()
    for value in inputs:
        path = Path(value).expanduser()
        if path.is_dir():
            matches = sorted(path.glob("*.saed-job.json"))
        elif path.exists():
            matches = [path]
        else:
            matches = [Path(p) for p in sorted(glob.glob(str(path)))] or [path]
        for match in matches:
            resolved = match.resolve()
            if resolved not in seen:
                seen.add(resolved)
                paths.append(resolved)
    return paths


def load_job(path):
    if path.suffix.lower() == ".json":
        if path.stat().st_size > backend.MAX_PROJECT_BYTES:
            raise ValueError("Job JSON exceeds the import limit.")
        return backend.read_job(path.read_bytes())
    # Existing Save project archives are also valid inputs; ignore any old result arrays.
    with zipfile.ZipFile(path) as archive:
        entry = archive.getinfo("experiment.json")
        if entry.file_size > backend.MAX_PROJECT_BYTES:
            raise ValueError("Experiment settings exceed the import limit.")
        info = json.loads(archive.read(entry))
    if info.get("format") != backend.PROJECT_FORMAT or info.get("version") != 1:
        raise ValueError("Unsupported SAED project.")
    spec = backend.SimulationSpec.from_dict(info["spec"])
    return spec.source.get("name", path.stem), spec


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def job_key(name, spec, policy):
    # Frozen modules live inside the executable, not at their reported .py path.
    implementation = sys.executable if getattr(sys, "frozen", False) else backend.__file__
    payload = dict(name=name, spec=asdict(spec), resources=policy,
                   backend_sha256=file_digest(implementation))
    return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()


def safe_name(name):
    return re.sub(r"[^\w.()-]+", "_", str(name)).strip("._")[:70] or "saed"


def unused_path(folder, stem, suffix):
    candidate = folder / (stem + suffix)
    index = 2
    while candidate.exists():
        candidate = folder / f"{stem}_{index}{suffix}"
        index += 1
    return candidate


def append_record(path, record):
    with path.open("ab+") as stream:
        if stream.tell():
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                stream.write(b"\n")  # Keep a torn final record separate from this completion.
        stream.write((json.dumps(dict(time=datetime.now(timezone.utc).isoformat(), **record), allow_nan=False) + "\n").encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())


def completed_jobs(manifest):
    result = {}
    if manifest.exists():
        with manifest.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                    if item.get("state") == "complete":
                        result[item["key"]] = item
                except (ValueError, KeyError):
                    continue  # A power loss may leave an incomplete final log line.
    return result


def saved_result_matches(record, folder):
    path = folder / record.get("output", "")
    return (path.parent.resolve() == folder.resolve() and path.is_file()
            and file_digest(path) == record.get("sha256"))


def stop_worker(process):
    try:
        root = psutil.Process(process.pid)
        owned = root.children(recursive=True) + [root]
        for item in owned:
            try:
                item.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(owned, timeout=5)
        for item in alive:
            try:
                item.kill()
            except psutil.NoSuchProcess:
                pass
    except psutil.NoSuchProcess:
        pass
    process.wait(timeout=10)


def worker_main(folder):
    """One isolated job. Never imports the application UI or creates a preview image."""
    import numpy as np
    folder = Path(folder)

    def report(stage, progress=0.):
        backend.write_json(folder / "status.json", dict(state="running", stage=stage, progress=float(progress)))
        print(f"{progress_bar(progress)} {stage}", flush=True)

    try:
        request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
        spec = backend.SimulationSpec.from_dict(request["spec"])
        resources = backend.RuntimeResources(**request["resources"])
        meta, arrays = backend.simulate(spec, report, resources=resources, compact_preview=True)
        backend.validate_result(meta, arrays)
        meta["batch_job"] = request["batch_job"]
        report("Writing numerical results", 1.)
        np.savez_compressed(folder / "arrays.npz", **arrays)
        backend.write_json(folder / "result.json", meta)
        del arrays, meta
        report("Saving SAED result project", 1.)
        staged = folder / "completed.saed.zip"
        backend.autosave_project(folder, staged, spec)
        destination = Path(request["destination"])
        if destination.exists():
            raise FileExistsError(f"Refusing to replace existing result: {destination}")
        os.replace(staged, destination)
        backend.write_json(folder / "status.json", dict(state="complete", stage="Saved result", progress=1.))
        return 0
    except Exception as exc:
        traceback.print_exc()
        backend.write_json(folder / "status.json", dict(state="error", stage=str(exc), progress=0.))
        return 1


def worker_command(folder):
    if getattr(sys, "frozen", False):
        return [sys.executable, "--batch-worker", str(folder)]
    return [sys.executable, str(Path(__file__).resolve()), "--worker", str(folder)]


def run_job(path, name, spec, runtime, key, output, log, timeout_hours=0.):
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".crysdis-job-", dir=output.parent) as temporary:
        folder = Path(temporary)
        backend.write_json(folder / "request.json", dict(spec=asdict(spec), resources=asdict(runtime),
            destination=str(output), batch_job=dict(name=name, key=key, input_file=path.name)))
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        threads = runtime.workers if spec.method == "bloch" else 1
        for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
            env[variable] = str(threads)
        env["NUMBA_NUM_THREADS"] = str(runtime.workers)
        command = worker_command(folder)
        flags = dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else dict(start_new_session=True)
        with log.open("w", encoding="utf-8") as logfile:
            process = subprocess.Popen(command, stdout=logfile, stderr=subprocess.STDOUT, env=env, **flags)
            reason = None
            last_status = None
            try:
                print(f"  {progress_bar(0)} Starting calculation worker", flush=True)
                while process.poll() is None:
                    try:
                        status = json.loads((folder / "status.json").read_text(encoding="utf-8"))
                        current = (status.get("stage", "Calculating"), status.get("progress", 0.))
                        if current != last_status:
                            last_status = current
                            print(f"  {progress_bar(current[1])} {current[0]}", flush=True)
                    except (OSError, ValueError):
                        pass
                    if timeout_hours and time.monotonic() - started > timeout_hours * 3600:
                        reason = f"Job exceeded the {timeout_hours:g}-hour timeout."
                    if runtime.memory_mb is not None:
                        try:
                            root = psutil.Process(process.pid)
                            rss = sum(p.memory_info().rss for p in [root, *root.children(recursive=True)])
                            if rss > runtime.memory_bytes:
                                reason = f"Worker memory {rss / 1024**2:.0f} MB exceeded the {runtime.memory_mb} MB budget."
                        except psutil.Error:
                            pass
                    if reason:
                        stop_worker(process)
                        break
                    time.sleep(.5)
            except BaseException:
                stop_worker(process)
                raise
        try:
            status = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
        if process.returncode != 0 or status.get("state") != "complete" or not output.is_file():
            raise RuntimeError(reason or (status.get("stage") if status.get("state") == "error" else
                f"Worker exited with code {process.returncode} without a completed result. "
                "Possible native-library failure or OS memory termination; inspect the job log."))
        if last_status != ("Saved result", 1.):
            print(f"  {progress_bar(1)} Saved result", flush=True)
    return time.monotonic() - started


def run_queue(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", help="Exported .saed-job.json files, a folder of jobs, or .saed.zip projects")
    parser.add_argument("--output", type=Path, default=Path("saed-results"), help="Result/log folder (default: saed-results)")
    parser.add_argument("--workers", help="CPU worker count or auto; prompts once in an interactive terminal")
    parser.add_argument("--memory-mb", help="Budget in MB, auto (75%% available RAM), or unlimited; prompts once")
    parser.add_argument("--resume", action="store_true", help="Skip matching successful jobs whose result checksum still matches")
    parser.add_argument("--timeout-hours", type=float, default=0., help="Per-job timeout; 0 means no timeout")
    parser.add_argument("--dry-run", action="store_true", help="Validate/list jobs without calculating")
    args = parser.parse_args(argv)
    try:
        if not math.isfinite(args.timeout_hours) or args.timeout_hours < 0:
            raise ValueError("Timeout must be a finite, nonnegative number of hours.")
        runtime, policy = select_resources(args.workers, args.memory_mb, interactive=bool(sys.stdin and sys.stdin.isatty()))
        paths = job_files(args.inputs)
        if not paths:
            raise ValueError("No .saed-job.json files found in the selected folder.")
        folder = args.output.expanduser().resolve()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "logs").mkdir(exist_ok=True)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Jobs: {len(paths)} | CPU workers: {runtime.workers} | memory: "
          + (f"{runtime.memory_mb} MB" if runtime.memory_mb is not None else "unlimited")
          + f"\nResults: {folder}", flush=True)
    manifest = folder / "batch-log.jsonl"
    previous = completed_jobs(manifest) if args.resume else {}
    success = skipped = failed = 0
    for index, path in enumerate(paths, 1):
        started = time.monotonic()
        record = dict(input=str(path), state="failed", resources=asdict(runtime))
        try:
            name, spec = load_job(path)
            key = job_key(name, spec, policy)
            record.update(key=key, name=name)
            print(f"\n[{index}/{len(paths)}] {name} ({spec.method}, {spec.experiment})", flush=True)
            if key in previous and saved_result_matches(previous[key], folder):
                print("  Already completed; checksum verified.", flush=True)
                skipped += 1
                continue
            if args.dry_run:
                print("  Settings valid. No simulation performed.", flush=True)
                success += 1
                continue
            stem = f"{safe_name(name)}_{key[:10]}"
            destination = unused_path(folder, stem, ".saed.zip")
            log = unused_path(folder / "logs", destination.name.removesuffix(".saed.zip"), ".log")
            record.update(output=destination.name, log=str(log.relative_to(folder)))
            elapsed = run_job(path, name, spec, runtime, key, destination, log, args.timeout_hours)
            record.update(state="complete", elapsed_seconds=round(elapsed, 3), sha256=file_digest(destination))
            previous[key] = record
            success += 1
            print(f"  Saved {destination.name}\n  Time taken: {format_elapsed(elapsed)}", flush=True)
        except KeyboardInterrupt:
            elapsed = time.monotonic() - started
            record.update(state="interrupted", elapsed_seconds=round(elapsed, 3),
                          error="Stopped by user; remaining jobs were not started.")
            append_record(manifest, record)
            print(f"\nStopped after {format_elapsed(elapsed)} in this job. Completed result files are retained.", flush=True)
            return 130
        except Exception as exc:
            failed += 1
            elapsed = time.monotonic() - started
            record.update(error=str(exc), elapsed_seconds=round(elapsed, 3))
            print(f"  FAILED ({path.name}): {exc}\n  Time taken: {format_elapsed(elapsed)}"
                  "\n  Continuing to the next job.", flush=True)
        finally:
            processed = success + skipped + failed
            print(f"  Batch {progress_bar(processed / len(paths))} {processed}/{len(paths)} jobs processed", flush=True)
        append_record(manifest, record)
    print(f"\nFinished: {success} {'validated' if args.dry_run else 'saved'}, {skipped} skipped, {failed} failed.", flush=True)
    return 1 if failed else 0


def main(argv=None):
    handlers = {}
    def interrupt(_signum, _frame):
        raise KeyboardInterrupt
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is not None:
                handlers[signum] = signal.signal(signum, interrupt)
    try:
        return run_queue(argv)
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        raise SystemExit(worker_main(sys.argv[2]))
    raise SystemExit(main())
