"""Exercise the extracted batch launcher and its real frozen worker processes."""
from pathlib import Path
import json
import os
import subprocess
import tempfile
import time

import numpy as np
import psutil

import CrysDiS_abtem_backend as backend
import CrysDiS_batch as batch


def check_batch_bundle(executable):
    launcher = Path(executable).resolve().parent / "run_CrysDiS_batch.sh"
    source = dict(name="FCC Ni", cell_angstrom=(np.eye(3) * 3.52).tolist(), sites=[
        dict(symbol="Ni", fractional=position, occupancy=1.)
        for position in ([0, 0, 0], [0, .5, .5], [.5, 0, .5], [.5, .5, 0])])
    settings = dict(source=source, thickness_nm=.704, repeat_x=1, repeat_y=1,
                    sampling_angstrom=.3, slice_angstrom=1., max_angle_mrad=20.,
                    g_max_inv_nm=8., sg_max_inv_nm=.5, workers=1)
    with tempfile.TemporaryDirectory(prefix="crysdis batch with spaces ") as directory:
        root = Path(directory)
        jobs, results = root / "jobs", root / "results"
        jobs.mkdir()
        env = dict(os.environ, PYTHONUNBUFFERED="1", NUMBA_CACHE_DIR=str(root / "numba"))
        for variable in ("DISPLAY", "WAYLAND_DISPLAY", "CONDA_PREFIX", "PYTHONPATH", "VIRTUAL_ENV"):
            env.pop(variable, None)
        command = [str(launcher), str(jobs), "--output", str(results),
                   "--workers", "1", "--memory-mb", "2048"]
        bad = backend.SimulationSpec(**(settings | dict(sampling_angstrom=.02, max_grid_points=32)))
        (jobs / "00-too-fine.saed-job.json").write_bytes(backend.job_bytes(bad, "Deliberate grid failure"))
        for method in ("bloch", "multislice"):
            spec = backend.SimulationSpec(**(settings | dict(method=method)))
            (jobs / f"01-{method}.saed-job.json").write_bytes(backend.job_bytes(spec, method))

        def run(extra=()):
            proc = subprocess.run(command + list(extra), cwd=root, env=env, capture_output=True,
                                  text=True, timeout=240, stdin=subprocess.DEVNULL)
            assert proc.returncode == 1, proc.stdout + proc.stderr  # Only the intentional failure.
            assert "Time taken:" in proc.stdout and "100.0%" in proc.stdout, proc.stdout
            return proc.stdout

        assert "2 saved, 0 skipped, 1 failed" in run()
        records = [json.loads(line) for line in (results / "batch-log.jsonl").read_text().splitlines()]
        assert [r["state"] for r in records] == ["failed", "complete", "complete"]
        assert "grid" in records[0]["error"].lower(), records[0]
        completed = [r for r in records if r["state"] == "complete"]
        for record in completed:
            spec, result = backend.read_project((results / record["output"]).read_bytes())
            meta, arrays = result
            backend.validate_result(meta, arrays)
            assert arrays["intensities"].size > 1 and arrays["intensities"].max() > 0
            assert meta["spec"]["method"] == spec.method
        assert "0 saved, 2 skipped, 1 failed" in run(["--resume"])
        damaged = results / completed[0]["output"]
        with damaged.open("ab") as stream:
            stream.write(b"checksum test")
        assert "1 saved, 1 skipped, 1 failed" in run(["--resume"])
        assert damaged.read_bytes().endswith(b"checksum test"), "Resume overwrote an existing result"
        assert not list(results.glob(".crysdis-job-*"))
        print("PASS: frozen batch, both solvers, failure continuation, elapsed/progress, project import, checksum resume", flush=True)

        ensemble = backend.SimulationSpec(**(settings | dict(thermal=True, configurations=3)))
        groups = backend.configuration_job_groups(ensemble, group_sizes=[2, 1])
        outputs = [root / "computer A", root / "computer B"]

        def run_group(index, extra=()):
            job = root / f"group-{index}.saed-job.json"
            job.write_bytes(backend.job_bytes(groups[index], f"Group {index}"))
            proc = subprocess.run([str(launcher), str(job), "--output", str(outputs[index]),
                "--workers", "1", "--memory-mb", "2048", *extra], cwd=root, env=env,
                capture_output=True, text=True, timeout=240, stdin=subprocess.DEVNULL)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            return proc.stdout

        run_group(0)
        checkpoints = sorted(outputs[0].rglob("*.saed-config.zip"))
        assert len(checkpoints) == 2
        digest = batch.file_digest(checkpoints[0])
        # Model an interrupted assignment: only the first committed configuration remains.
        checkpoints[1].unlink()
        for result in outputs[0].glob("*.saed.zip"):
            result.unlink()
        resumed = run_group(0, ["--resume"])
        assert resumed.count("checkpoint verified; skipped") == 1, resumed
        assert batch.file_digest(checkpoints[0]) == digest
        assert len(list(outputs[0].rglob("*.saed-config.zip"))) == 2

        def merge(paths, output, partial=False):
            proc = subprocess.run([str(launcher), "--merge-checkpoints", *map(str, paths),
                "--output", str(output), *(["--allow-partial"] if partial else [])],
                cwd=root, env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            spec, result = backend.read_project(output.read_bytes())
            backend.validate_result(*result)
            return spec, result

        _, (partial, _) = merge([outputs[0] / "checkpoints"], root / "partial.saed.zip", partial=True)
        assert partial["configuration_ensemble"]["completed"] == 2
        assert not partial["configuration_ensemble"]["complete"]
        run_group(1)
        spec, (complete, arrays) = merge([out / "checkpoints" for out in outputs], root / "complete.saed.zip")
        assert spec.configuration_indices == [0, 1, 2]
        assert complete["configuration_ensemble"]["complete"]
        assert complete["configuration_ensemble"]["completed"] == 3
        assert arrays["pixels_0"].max() > 0
        print("PASS: frozen unequal configuration groups, checkpoint resume, partial/full merge and project import", flush=True)

        long_job = root / "interrupt.saed-job.json"
        long_job.write_bytes(backend.job_bytes(backend.SimulationSpec(**(settings | dict(
            thermal=True, configurations=1024))), "interrupt"))
        process = subprocess.Popen([str(launcher), str(long_job), "--output", str(root / "interrupted"),
            "--workers", "1", "--memory-mb", "2048"], cwd=root, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
        owned = []
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and process.poll() is None:
                owned = psutil.Process(process.pid).children(recursive=True)
                if owned:
                    break
                time.sleep(.05)
            assert owned, "Frozen batch did not start a worker"
            process.terminate()
            stdout, stderr = process.communicate(timeout=25)
            assert process.returncode == 130, stdout + stderr
            assert all(not child.is_running() for child in owned)
            records = (root / "interrupted/batch-log.jsonl").read_text().splitlines()
            assert json.loads(records[-1])["state"] == "interrupted"
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for child in owned:
                if child.is_running():
                    child.kill()
                    child.wait(timeout=10)
        print("PASS: frozen batch interruption stops its owned workers", flush=True)
