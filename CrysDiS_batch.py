"""Run exported CrysDiS SAED jobs sequentially, without NiceGUI or a browser."""
from __future__ import annotations

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()

import argparse
import copy
import glob
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import signal
import shutil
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


CHECKPOINT_FORMAT = "crysdis-saed-configuration"
CHECKPOINT_VERSION = 1


def ensemble_key(spec):
    """Resource choices and assignment do not change the exported experiment."""
    values = asdict(spec)
    if spec.control is None:
        values.pop("control")
    if not spec.extended:  # Preserve the identity of pre-stack checkpoint ensembles.
        for key in ("stack", "apertures", "padding", "wave_storage"):
            values.pop(key)
    for name in ("configuration_indices", "workers", "memory_mb"):
        values.pop(name)
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def checkpoint_versions():
    return backend.scientific_versions()


def checkpoint_record(spec):
    if spec.configuration_indices is None or len(spec.configuration_indices) != 1:
        raise ValueError("A checkpoint must represent exactly one global configuration ID.")
    index = spec.configuration_indices[0]
    chemical, thermal = backend.configuration_seeds(spec.seed, index)
    return dict(format=CHECKPOINT_FORMAT, version=CHECKPOINT_VERSION, ensemble_key=ensemble_key(spec),
                configuration_index=index, total_configurations=spec.configurations,
                master_seed=spec.seed, chemical_seed=chemical, thermal_seed=thermal)


def save_checkpoint(path, spec, meta, arrays):
    """Commit a self-contained, checksummed checkpoint without staging arrays in RAM."""
    import numpy as np
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"Checkpoint already exists: {path}")
    meta = dict(meta, configuration_checkpoint=checkpoint_record(spec),
                checkpoint_versions=checkpoint_versions())
    backend.validate_result(meta, arrays)
    with tempfile.TemporaryDirectory(prefix=".config-", dir=path.parent) as temporary:
        folder = Path(temporary)
        backend.write_json(folder / "result.json", meta)
        np.savez_compressed(folder / "arrays.npz", **arrays)
        checksums = {name: file_digest(folder / name) for name in ("result.json", "arrays.npz")}
        staged = folder / "checkpoint.zip"
        with staged.open("wb") as stream:
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                archive.writestr("experiment.json", json.dumps(dict(format=backend.PROJECT_FORMAT,
                    version=1, spec=asdict(spec)), allow_nan=False))
                archive.write(folder / "result.json", "result.json")
                archive.write(folder / "arrays.npz", "arrays.npz", compress_type=zipfile.ZIP_STORED)
                archive.writestr("checksums.json", json.dumps(checksums))
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            raise FileExistsError(f"Checkpoint already exists: {path}")
        os.replace(staged, path)


def load_checkpoint(path):
    """Verify before using any arrays. Extract only known files, never archive paths."""
    import numpy as np
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(prefix="crysdis-config-") as temporary:
        if sorted(archive.namelist()) != ["arrays.npz", "checksums.json", "experiment.json", "result.json"]:
            raise ValueError(f"Invalid configuration checkpoint: {path}")
        for name in ("checksums.json", "experiment.json", "result.json"):
            if archive.getinfo(name).file_size > backend.MAX_PROJECT_BYTES:
                raise ValueError("Checkpoint metadata exceeds the import limit.")
        checksums = json.loads(archive.read("checksums.json"))
        folder = Path(temporary)
        for name in ("result.json", "arrays.npz"):
            with archive.open(name) as source, (folder / name).open("wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
            if file_digest(folder / name) != checksums.get(name):
                raise ValueError(f"Checkpoint checksum mismatch ({name}): {path}")
        meta = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        if "grid_mode" not in meta["spec"]:
            raise ValueError("Legacy checkpoint: merge or resume with its original CrysDiS runner and environment.")
        spec = backend.SimulationSpec.from_dict(meta["spec"])
        info = json.loads(archive.read("experiment.json"))
        if (info.get("format") != backend.PROJECT_FORMAT or info.get("version") != 1
                or info.get("spec") != meta["spec"] or meta.get("configuration_checkpoint") != checkpoint_record(spec)):
            raise ValueError(f"Checkpoint experiment/seed identity mismatch: {path}")
        with zipfile.ZipFile(folder / "arrays.npz") as inner:
            entries = inner.infolist()
            if len(entries) > 3 * backend.MAX_FRAMES + 10 or len({e.filename for e in entries}) != len(entries):
                raise ValueError("Invalid checkpoint array count.")
            for entry in entries:
                with inner.open(entry) as stream:
                    version = np.lib.format.read_magic(stream)
                    if version == (1, 0):
                        shape, _, dtype = np.lib.format.read_array_header_1_0(stream)
                    elif version == (2, 0):
                        shape, _, dtype = np.lib.format.read_array_header_2_0(stream)
                    else:
                        raise ValueError("Unsupported checkpoint array format.")
                    if dtype.kind not in "fiu" or math.prod(shape) * dtype.itemsize > entry.file_size - stream.tell():
                        raise ValueError("Invalid checkpoint array header.")
        with np.load(folder / "arrays.npz", allow_pickle=False) as loaded:
            arrays = {key: loaded[key] for key in loaded.files}
        backend.validate_result(meta, arrays)
    return spec, meta, arrays


def merge_checkpoints(paths, *, require_complete=True, report=lambda *args: None):
    """Stream one configuration at a time; never average display-transformed data."""
    import numpy as np
    paths = list(paths)
    if not paths:
        raise ValueError("No .saed-config.zip checkpoints found.")
    ids, timings, counts, resources = [], [], [], []
    waves, diagnostics = {}, {}
    base_spec = meta = averaged = None
    for ordinal, path in enumerate(paths):
        spec, current, arrays = load_checkpoint(path)
        index = spec.configuration_indices[0]
        if spec.wave_storage != "off":
            records = current.get("waves", [])
            if len(records) != 1 or records[0]["index"] != index:
                raise ValueError("Invalid checkpoint wave manifest.")
            waves[index] = records[0]
        if current.get("exit_intensity"):
            diagnostics[index] = current["exit_intensity"][0]
        if index in ids:
            raise ValueError(f"Duplicate configuration ID {index + 1}; do not merge overlapping assignments.")
        if base_spec is None:
            base_spec, meta = spec, copy.deepcopy(current)
            averaged = {key: value.astype(float) if key == "intensities" or key.startswith("pixels_")
                        else value.copy() for key, value in arrays.items()}
        else:
            if ensemble_key(spec) != ensemble_key(base_spec):
                raise ValueError("Checkpoints belong to different experiments, master seeds or ensemble sizes.")
            if current.get("checkpoint_versions") != meta.get("checkpoint_versions"):
                raise ValueError("Checkpoints use different scientific library versions; use matching environments.")
            if current["frames"] != meta["frames"] or current.get("specimen_frames") != meta.get("specimen_frames"):
                raise ValueError("Checkpoint frame geometry does not match.")
            left, right = current.get("specimen_geometries", []), meta.get("specimen_geometries", [])
            if len(left) != len(right) or any(
                    a["preview"] != b["preview"] or a.get("repeat_xy") != b.get("repeat_xy")
                    or a["preflight"]["slab_cell_nm"] != b["preflight"]["slab_cell_nm"]
                    for a, b in zip(left, right)):
                raise ValueError("Checkpoint prepared cells do not match.")
            if set(arrays) - {"potential"} != set(averaged) - {"potential"}:
                raise ValueError("Checkpoint detector arrays do not match.")
            for key, value in arrays.items():
                if key == "potential":
                    continue
                if value.shape != averaged[key].shape:
                    raise ValueError(f"Checkpoint grid/reflection shape mismatch: {key}")
                if key == "intensities" or key.startswith("pixels_"):
                    averaged[key] += (value - averaged[key]) / (ordinal + 1)
                elif not np.allclose(value, averaged[key], rtol=1e-10, atol=1e-12):
                    raise ValueError(f"Checkpoint reciprocal coordinates/indices differ: {key}")
            if "potential" in arrays:
                averaged["potential"] = arrays["potential"].copy()
                for key in ("potential_extent_nm", "potential_description"):
                    meta[key] = current[key]
        ids.append(index)
        meta["warnings"] = list(dict.fromkeys(meta["warnings"] + current["warnings"]))
        timings.append(current["elapsed_seconds"])
        counts.append(current.get("configuration_atom_counts", []))
        resources.append(current.get("runtime_resources", {}))
        report(f"Merged configuration {index + 1} ({ordinal + 1}/{len(paths)})", (ordinal + 1) / len(paths))
        del arrays, current
    missing = sorted(set(range(base_spec.configurations)) - set(ids))
    if require_complete and missing:
        sample = ", ".join(str(i + 1) for i in missing[:20])
        raise ValueError(f"Missing {len(missing)} configuration(s), IDs: {sample}. No complete ensemble was saved.")
    order = sorted(range(len(ids)), key=ids.__getitem__)
    base_spec.configuration_indices = sorted(ids)
    meta["spec"] = asdict(base_spec)
    if waves:
        meta["waves"] = [waves[i] for i in sorted(ids)]
    if len(diagnostics) == len(ids):
        meta["exit_intensity"] = [diagnostics[i] for i in sorted(ids)]
    meta.pop("configuration_checkpoint", None)
    meta.pop("checkpoint_versions", None)
    meta["configuration_ensemble"] = dict(master_seed=base_spec.seed, configuration_indices=sorted(ids),
        completed=len(ids), requested=base_spec.configurations, complete=not missing,
        configuration_elapsed_seconds=[timings[i] for i in order],
        runtime_resources=[resources[i] for i in order], checkpoint_version=CHECKPOINT_VERSION)
    meta["elapsed_seconds"] = round(sum(timings), 3)
    if counts and counts[0]:
        meta["configuration_atom_counts"] = [
            [counts[i][orientation][0] for i in order] for orientation in range(len(counts[0]))]
    details = [meta.get("preflight", {}), meta.get("preview_preflight", {})]
    details += [geometry["preflight"] for geometry in meta.get("specimen_geometries", [])]
    for detail in details:
        detail["configurations"] = len(ids)
        if detail.get("wave_bytes"):
            detail["wave_bytes"] = int(math.prod(detail["grid"])) * len(ids) * (2 if base_spec.control else 1) * (
                8 if base_spec.precision == "float32" or base_spec.wave_storage == "complex64" else 16)
    meta["occupancy_summary"] = (f"Master seed {base_spec.seed}: averaged raw intensities from {len(ids)} of "
        f"{base_spec.configurations} independent thermal/chemical configurations per orientation.")
    if missing:
        meta["warnings"].append(f"Partial ensemble: {len(ids)}/{base_spec.configurations} configurations. "
                                "Merge all configuration checkpoints for the complete result.")
    backend.validate_result(meta, averaged)
    return base_spec, meta, averaged


def calculate_configurations(spec, runtime, directory, resume, report):
    """A completed checkpoint contains all angles/thicknesses of one realization."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    ids = spec.configuration_indices
    for ordinal, index in enumerate(ids):
        one = backend.SimulationSpec.from_dict(asdict(spec) | {"configuration_indices": [index]})
        path = directory / f"config_{index + 1:04d}.saed-config.zip"
        if resume and path.exists():
            saved, meta, arrays = load_checkpoint(path)
            if (ensemble_key(saved) != ensemble_key(spec) or saved.configuration_indices != [index]
                    or meta.get("checkpoint_versions") != checkpoint_versions()):
                raise ValueError(f"Incompatible checkpoint: {path}. Use a new output folder or matching software.")
            if spec.wave_storage != "off":
                from CrysDiS_observation import load_wave, wave_shape
                load_wave(directory / f"config_{index+1:04d}.saed-wave.zip", meta["waves"][0],
                          wave_shape(spec, meta["preflight"]["grid"]))
            del meta, arrays
            report(f"Configuration {index + 1}/{spec.configurations}: checkpoint verified; skipped", ordinal / len(ids))
        else:
            if path.exists():
                raise FileExistsError(f"Checkpoint already exists. Use --resume or a new output folder: {path}")
            def progress(stage, fraction=0.):
                report(f"Configuration {index + 1}/{spec.configurations}: {stage}",
                       (ordinal + fraction) / len(ids))
            wave = directory / f"config_{index+1:04d}.saed-wave.zip"
            if resume and spec.wave_storage != "off" and wave.exists():
                # Interrupted after a wave was committed, but before its checkpoint.
                wave.rename(unused_path(directory, wave.name, ".orphan"))
            meta, arrays = backend.simulate(one, progress, resources=runtime, compact_preview=True,
                                             include_potential=index == 0, wave_folder=directory)
            save_checkpoint(path, one, meta, arrays)
            report(f"Saved configuration {index + 1}/{spec.configurations}: {path.name}; "
                   f"time taken {format_elapsed(meta['elapsed_seconds'])}", (ordinal + 1) / len(ids))
            del meta, arrays
        paths.append(path)
    _, meta, arrays = merge_checkpoints(paths, require_complete=False, report=report)
    return meta, arrays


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
    if "grid_mode" not in info["spec"]:
        raise ValueError("Legacy project: use the original runner or open in CrysDiS and re-export the job.")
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
                   versions=checkpoint_versions(), backend_sha256=file_digest(implementation))
    if not getattr(sys, "frozen", False):
        payload["numerics"] = file_digest(backend.numerics.__file__)
    if spec.extended and not getattr(sys, "frozen", False):
        import CrysDiS_stack
        import CrysDiS_observation
        payload["extensions"] = [file_digest(mod.__file__) for mod in (CrysDiS_stack, CrysDiS_observation)]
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
    for name, digest in record.get("wave_files", {}).items():
        wave = (folder / name).resolve()
        if not wave.is_relative_to(folder.resolve()) or not wave.is_file() or file_digest(wave) != digest:
            return False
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
        if spec.configuration_indices is not None:
            meta, arrays = calculate_configurations(spec, resources, request["checkpoint_directory"],
                                                   request.get("resume", False), report)
        else:
            meta, arrays = backend.simulate(spec, report, resources=resources, compact_preview=True,
                wave_folder=Path(request["destination"]).with_suffix(".waves"))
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


def run_job(path, name, spec, runtime, key, output, log, timeout_hours=0., *, checkpoint_directory=None, resume=False):
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".crysdis-job-", dir=output.parent) as temporary:
        folder = Path(temporary)
        backend.write_json(folder / "request.json", dict(spec=asdict(spec), resources=asdict(runtime),
            destination=str(output), batch_job=dict(name=name, key=key, input_file=path.name),
            checkpoint_directory=str(checkpoint_directory) if checkpoint_directory is not None else None,
            resume=resume))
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
    parser.add_argument("inputs", nargs="*", help="Exported .saed-job.json files, a folder of jobs, or .saed.zip projects")
    parser.add_argument("--output", type=Path, default=Path("saed-results"), help="Result/log folder (default: saed-results)")
    parser.add_argument("--workers", help="CPU worker count or auto; prompts once in an interactive terminal")
    parser.add_argument("--memory-mb", help="Budget in MB, auto (75%% available RAM), or unlimited; prompts once")
    parser.add_argument("--resume", action="store_true", help="Reuse verified configuration checkpoints and matching successful jobs")
    parser.add_argument("--merge-checkpoints", nargs="+", metavar="PATH", help="Merge checkpoint files/folders into one complete .saed.zip")
    parser.add_argument("--allow-partial", action="store_true",
                        help="With --merge-checkpoints, average completed configurations even when some are missing")
    parser.add_argument("--timeout-hours", type=float, default=0., help="Per-job timeout; 0 means no timeout")
    parser.add_argument("--dry-run", action="store_true", help="Validate/list jobs without calculating")
    args = parser.parse_args(argv)
    if args.allow_partial and not args.merge_checkpoints:
        parser.error("--allow-partial requires --merge-checkpoints.")
    if args.merge_checkpoints:
        if args.inputs or args.dry_run or args.resume:
            parser.error("Use --merge-checkpoints separately from job inputs, --dry-run and --resume.")
        if not str(args.output).endswith(".saed.zip"):
            parser.error("For merging, --output must name a .saed.zip file.")
        try:
            paths = []
            for value in args.merge_checkpoints:
                path = Path(value).expanduser()
                paths.extend(sorted(path.rglob("*.saed-config.zip")) if path.is_dir() else [path])
            destination = args.output.expanduser().resolve()
            if destination.exists():
                raise FileExistsError(f"Refusing to replace existing result: {destination}")
            started = time.monotonic()
            spec, meta, arrays = merge_checkpoints(paths, require_complete=not args.allow_partial, report=lambda stage, p: print(
                f"{progress_bar(p)} {stage}", flush=True))
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".crysdis-merge-", dir=destination.parent) as temporary:
                import numpy as np
                folder = Path(temporary)
                backend.write_json(folder / "result.json", meta)
                np.savez_compressed(folder / "arrays.npz", **arrays)
                del arrays
                backend.autosave_project(folder, destination, spec)
            ensemble = meta["configuration_ensemble"]
            label = "Complete ensemble" if ensemble["complete"] else "PARTIAL ensemble"
            print(f"{label}: {ensemble['completed']}/{ensemble['requested']} configurations averaged.\n"
                  f"Saved {destination}\nMerge time: {format_elapsed(time.monotonic() - started)}", flush=True)
            return 0
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            print(f"MERGE FAILED: {exc}", file=sys.stderr)
            return 1
    if not args.inputs:
        parser.error("Supply job inputs, or use --merge-checkpoints PATH ... --output result.saed.zip.")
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
            if spec.method == "multislice" and spec.auto_square_pixels:
                print("  WARNING: this older job/project has an unresolved auto-search. Repeat X/Y may change "
                      "with this machine's resource settings. Re-export it with the updated CrysDiS to lock repeats.", flush=True)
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
            if spec.wave_storage != "off" and spec.configuration_indices is None:
                while destination.with_suffix(".waves").exists():
                    stem += "_new"
                    destination = unused_path(folder, stem, ".saed.zip")
            log = unused_path(folder / "logs", destination.name.removesuffix(".saed.zip"), ".log")
            record.update(output=destination.name, log=str(log.relative_to(folder)))
            checkpoints = None
            if spec.configuration_indices is not None:
                assignment = hashlib.sha256(json.dumps(spec.configuration_indices).encode()).hexdigest()[:10]
                root = folder / "checkpoints"
                root.mkdir(exist_ok=True)
                stem = f"{ensemble_key(spec)[:20]}_{assignment}"
                checkpoints = root / stem
                record["checkpoint_directory"] = str(checkpoints.relative_to(folder))
                print(f"  Master seed {spec.seed}; assigned configuration IDs "
                      + ", ".join(str(i + 1) for i in spec.configuration_indices)
                      + f"\n  Checkpoints: {checkpoints}", flush=True)
            elapsed = run_job(path, name, spec, runtime, key, destination, log, args.timeout_hours,
                              checkpoint_directory=checkpoints, resume=args.resume)
            if spec.wave_storage != "off":
                wave_directory = checkpoints or destination.with_suffix(".waves")
                record["wave_files"] = {str(p.relative_to(folder)): file_digest(p)
                                        for p in wave_directory.glob("*.saed-wave.zip")}
                print(f"  Exit waves: {wave_directory}", flush=True)
            record.update(state="complete", elapsed_seconds=round(elapsed, 3), sha256=file_digest(destination))
            previous[key] = record
            success += 1
            print(f"  Saved {destination.name}\n  Time taken: {format_elapsed(elapsed)}", flush=True)
        except KeyboardInterrupt:
            elapsed = time.monotonic() - started
            record.update(state="interrupted", elapsed_seconds=round(elapsed, 3),
                          error="Stopped by user; remaining jobs were not started.")
            append_record(manifest, record)
            print(f"\nStopped after {format_elapsed(elapsed)} in this job. Completed results and configuration "
                  "checkpoints are retained. Use --resume with the same output folder.", flush=True)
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
