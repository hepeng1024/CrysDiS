"""Exercise the Windows batch launcher and read its files with the GUI's project importer."""
from __future__ import annotations

import argparse
import ctypes
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np
import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import CrysDiS_abtem_backend as backend


def records(folder):
    return [json.loads(line) for line in (folder / "batch-log.jsonl").read_text(encoding="utf-8").splitlines()]


def read_result(path, method):
    spec, result = backend.read_project(path.read_bytes())
    assert result is not None and spec.method == method, path
    meta, arrays = result
    assert meta["versions"]["abtem"] == "1.0.11"
    intensities = arrays["intensities"]
    assert intensities.size > 1 and np.isfinite(intensities).all() and intensities.max() > 0
    return meta, arrays


def exercise_interrupt(command, env, root, output):
    # Give the queue a private console, so a genuine Ctrl+C cannot reach the caller.
    # Some noninteractive runners start with the inherited ignore-Ctrl+C flag set.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.SetConsoleCtrlHandler(None, False):
        raise ctypes.WinError(ctypes.get_last_error())
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    controller = """
import ctypes, sys, time
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.FreeConsole()
if not kernel.AttachConsole(int(sys.argv[1])) or not kernel.SetConsoleCtrlHandler(None, True):
    raise ctypes.WinError(ctypes.get_last_error())
if not kernel.GenerateConsoleCtrlEvent(0, 0):
    raise ctypes.WinError(ctypes.get_last_error())
time.sleep(0.3)
"""
    with (root / "interrupt.log").open("w", encoding="utf-8") as log:
        runner = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                  stderr=subprocess.STDOUT, startupinfo=startup,
                                  creationflags=subprocess.CREATE_NEW_CONSOLE)
        parent = psutil.Process(runner.pid)
        owned = []
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                owned = parent.children(recursive=True)
                if owned and list(output.glob(".crysdis-job-*/request.json")):
                    break
                if runner.poll() is not None:
                    raise RuntimeError((root / "interrupt.log").read_text(errors="replace"))
                time.sleep(.1)
            else:
                raise TimeoutError("Queue did not start its calculation worker")
            subprocess.run([sys.executable, "-I", "-S", "-c", controller, str(runner.pid)], check=True, timeout=15)
            assert runner.wait(timeout=30) == 130, (root / "interrupt.log").read_text(errors="replace")
            _, survivors = psutil.wait_procs(owned, timeout=5)
            assert not survivors, survivors
        finally:
            if runner.poll() is None:
                owned += parent.children(recursive=True)
                runner.kill()
                runner.wait(timeout=10)
            for child in owned:
                if child.is_running():
                    child.kill()
    assert [r["state"] for r in records(output)] == ["interrupted"]
    assert not list(output.glob("*.saed.zip")) and not list(output.glob(".crysdis-job-*"))


def check_batch(executable, root):
    executable = executable.resolve(strict=True)
    source_mode = executable.suffix.lower() == ".py"
    command = [sys.executable, str(executable)] if source_mode else [str(executable)]
    env = dict(os.environ, USERPROFILE=str(root), LOCALAPPDATA=str(root / "local"), APPDATA=str(root / "roaming"),
               WIN_PD_OVERRIDE_LOCAL_APPDATA=str(root / "local"), MPLCONFIGDIR=str(root / "matplotlib"),
               NUMBA_CACHE_DIR=str(root / "numba"), TEMP=str(root), TMP=str(root), PYTHONUTF8="1")
    if not source_mode:
        env["PATH"] = os.pathsep.join(str(Path(os.environ["SYSTEMROOT"]) / name) for name in ("System32", ""))
        for variable in ("PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX", "PYTHON"):
            env.pop(variable, None)

    def run(*args, expected=0):
        result = subprocess.run(command + list(args), cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=300)
        if result.returncode != expected:
            raise RuntimeError(f"{result.args} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
        return result.stdout + result.stderr

    def job(label, spec):
        path = root / (label + ".saed-job.json")
        path.write_bytes(backend.job_bytes(spec, label))
        return path

    source = dict(name="FCC nickel", cell_angstrom=(np.eye(3) * 3.52).tolist(), sites=[
        dict(symbol="Ni", fractional=pos, occupancy=1.)
        for pos in ([0, 0, 0], [0, .5, .5], [.5, 0, .5], [.5, .5, 0])])
    spec = backend.SimulationSpec(source=source, thickness_nm=.704, repeat_x=1, repeat_y=1,
                                  sampling_angstrom=.3, slice_angstrom=1, max_angle_mrad=20,
                                  g_max_inv_nm=8, sg_max_inv_nm=.5, workers=1,
                                  thermal=True, configurations=3, seed=491)
    a, b = backend.configuration_job_groups(spec, group_sizes=[2, 1])
    group_a, group_b = job("group A", a), job("group B", b)
    bloch = job("Bloch", replace(spec, method="bloch"))
    bad = root / "invalid.saed-job.json"
    bad.write_text("{}", encoding="utf-8")
    flags = ["--workers", "1", "--memory-mb", "4096"]
    queue = root / "queue results"
    run("--help")
    run(group_a, group_b, bloch, "--dry-run", "--output", root / "dry run", *flags)
    run(bad, bloch, group_a, group_b, "--output", queue, *flags, expected=1)
    entries = records(queue)
    if [r["state"] for r in entries] != ["failed", "complete", "complete", "complete"]:
        diagnostics = [(p.name, p.read_text(errors="replace")[-3200:]) for p in (queue / "logs").glob("*.log")]
        raise RuntimeError(f"Unexpected queue outcomes: {entries}\n{diagnostics}")
    read_result(queue / entries[1]["output"], "bloch")
    summaries = [read_result(queue / r["output"], "multislice") for r in entries[2:]]
    skipped = run(bloch, "--resume", "--output", queue, *flags)
    assert "1 skipped" in skipped and len(records(queue)) == 4
    print("PASS both solvers, failure continuation, import of numerical projects, successful-job resume", flush=True)

    checkpoint_a = queue / entries[2]["checkpoint_directory"]
    checkpoint_b = queue / entries[3]["checkpoint_directory"]
    snapshots = sorted(checkpoint_a.glob("*.saed-config.zip"))
    assert len(snapshots) == 2 and len(list(checkpoint_b.glob("*.saed-config.zip"))) == 1
    # Simulate a transferred, partly completed assignment with just configuration 1 present.
    recovery = root / "resume results"
    transferred = recovery / entries[2]["checkpoint_directory"] / snapshots[0].name
    transferred.parent.mkdir(parents=True)
    shutil.copy2(snapshots[0], transferred)
    before = (transferred.stat().st_mtime_ns, hashlib.sha256(transferred.read_bytes()).digest())
    run(group_a, "--resume", "--output", recovery, *flags)
    recovered, = records(recovery)
    assert recovered["state"] == "complete"
    assert (transferred.stat().st_mtime_ns, hashlib.sha256(transferred.read_bytes()).digest()) == before
    assert "checkpoint verified; skipped" in (recovery / recovered["log"]).read_text(errors="replace")
    _, recovered_arrays = read_result(recovery / recovered["output"], "multislice")
    for name in ("intensities", "pixels_0"):
        np.testing.assert_allclose(recovered_arrays[name], summaries[0][1][name])
    print("PASS transferred-checkpoint resume reuses configuration 1 and reproduces group A", flush=True)

    def merge(name, *args, expected=0):
        destination = root / (name + ".saed.zip")
        run("--merge-checkpoints", *args, "--output", destination, expected=expected)
        if expected:
            assert not destination.exists()
            return None
        return read_result(destination, "multislice")

    merge("missing", checkpoint_a, expected=1)
    merge("duplicate", checkpoint_a, checkpoint_b, snapshots[0], expected=1)
    partial, partial_arrays = merge("partial", checkpoint_b, "--allow-partial")
    full, full_arrays = merge("complete", checkpoint_a, checkpoint_b)
    for meta, ids in ((partial, [2]), (full, [0, 1, 2])):
        record = meta["configuration_ensemble"]
        assert record["master_seed"] == 491 and record["configuration_indices"] == ids
        assert record["completed"] == len(ids) and record["requested"] == 3
        assert record["complete"] == (len(ids) == 3)
    assert "potential" not in partial_arrays and full_arrays["potential"].size > 1
    for name in ("intensities", "pixels_0"):
        np.testing.assert_allclose(partial_arrays[name], summaries[1][1][name])
        np.testing.assert_allclose(full_arrays[name], (2 * summaries[0][1][name] + summaries[1][1][name]) / 3)
    print("PASS missing/duplicate IDs rejected, 1/3 partial and 3/3 weighted full merges imported", flush=True)

    timed = root / "timeout"
    run(group_a, "--timeout-hours", ".00001", "--output", timed, *flags, expected=1)
    timed_record, = records(timed)
    assert timed_record["state"] == "failed" and "timeout" in timed_record["error"]
    assert not list(timed.glob("*.saed.zip")) and not list(timed.glob(".crysdis-job-*"))
    interrupted = root / "interrupted"
    exercise_interrupt(command + [group_a, group_b, "--output", interrupted, *flags], env, root, interrupted)
    print("PASS timeout and Windows console Ctrl+C, interrupted manifest, worker cleanup", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="CrysDiS_batch.exe or CrysDiS_batch.py for source checks")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="crysdis batch QA ") as workspace:
        check_batch(args.executable, Path(workspace))
