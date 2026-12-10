"""Run small real calculations inside a packaged executable, without opening its UI."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

import numpy as np


def check_bundle(executable: Path) -> None:
    executable = executable.resolve(strict=True)
    source = dict(name="FCC Ni packaging test", cell_angstrom=(np.eye(3) * 3.52).tolist(), sites=[
        dict(symbol="Ni", fractional=position, occupancy=1.)
        for position in ([0, 0, 0], [0, .5, .5], [.5, 0, .5], [.5, .5, 0])])
    with tempfile.TemporaryDirectory(prefix="crysdis-frozen-test-") as directory:
        root = Path(directory)
        env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                   NUMBA_NUM_THREADS="1", XDG_DATA_HOME=str(root / "data"),
                   XDG_STATE_HOME=str(root / "state"), MPLCONFIGDIR=str(root / "matplotlib"),
                   NUMBA_CACHE_DIR=str(root / "numba-cache"))
        if os.name == "nt":
            env.update(LOCALAPPDATA=str(root / "local"), WIN_PD_OVERRIDE_LOCAL_APPDATA=str(root / "local"),
                       USERPROFILE=str(root), APPDATA=str(root / "roaming"))
            env["PATH"] = os.pathsep.join(str(Path(os.environ["SYSTEMROOT"]) / directory)
                                          for directory in ("System32", ""))
            for variable in ("PYTHONHOME", "PYTHONPATH", "CONDA_PREFIX"):
                env.pop(variable, None)
        # Both parameter tables, Numba compilation, and the two solvers must work frozen.
        for method in ("bloch", "multislice"):
            for parametrization in ("lobato", "kirkland"):
                folder = root / f"{method}-{parametrization}"
                folder.mkdir()
                settings = dict(source=source, method=method, parametrization=parametrization,
                                thickness_nm=.704, repeat_x=1, repeat_y=1, sampling_angstrom=.3,
                                slice_angstrom=1., max_angle_mrad=20., g_max_inv_nm=8.,
                                sg_max_inv_nm=.5, workers=1, thermal=True, configurations=2)
                (folder / "request.json").write_text(json.dumps(dict(spec=settings)), encoding="utf-8")
                result = subprocess.run([str(executable), "--abtem-worker", str(folder)], cwd=root,
                                        env=env, capture_output=True, text=True, timeout=180)
                status_path = folder / "status.json"
                status = json.loads(status_path.read_text()) if status_path.exists() else {}
                if result.returncode or status.get("state") != "complete":
                    trace = folder / "traceback.txt"
                    detail = trace.read_text() if trace.exists() else result.stdout + result.stderr
                    raise RuntimeError(f"Frozen {method}/{parametrization} failed: {status}\n{detail}")
                metadata = json.loads((folder / "result.json").read_text())
                assert metadata["versions"]["abtem"] == "1.0.11", metadata["versions"]
                assert metadata["versions"]["ase"] and metadata["versions"]["numpy"]
                with np.load(folder / "arrays.npz", allow_pickle=False) as arrays:
                    intensity = arrays["intensities"]
                    assert intensity.size > 1 and np.isfinite(intensity).all()
                    assert np.all(intensity >= 0) and intensity.max() > 0
                    if method == "multislice":
                        assert arrays["pixels_0"].size > 1 and arrays["potential"].size > 1
                print(f"PASS: packaged {method}, {parametrization}, thermal displacements", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    check_bundle(parser.parse_args().executable)
