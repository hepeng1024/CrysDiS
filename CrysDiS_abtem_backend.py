"""Optional abTEM calculations and portable, non-pickle SAED projects.

This module deliberately does not import NiceGUI or CrysDiS. Calculations run in
a disposable process, so cancellation cannot leave the UI's scientific state
or abTEM's global configuration partially modified.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import sys
import tempfile
import time
import traceback
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import CrysDiS_numerics as numerics

PROJECT_FORMAT = "crysdis-saed"
JOB_FORMAT = "crysdis-saed-job"
MAX_PROJECT_BYTES = 256 * 1024 * 1024
MAX_ATOMS = 100_000_000
MAX_FRAMES = 101
MAX_WORKERS = 16
MAX_MEMORY_MB = 10240
MAX_SIGMA_ANGSTROM = 10
MAX_CONFIGURATIONS = 1024
MAX_CELL_SEARCH = 100
MAX_AFFINE_PERCENT = 100
MAX_MULTISLICE_GRID = 16384
MAX_MANUAL_REPEATS = 100
MAX_AUTO_REPEATS = 4096
DETECTOR_GRID_TARGETS = (128, 256, 512, 1024, 2048, 4096)
AFFINE_NUMERICAL_TOLERANCE_PERCENT = 1e-4
AFFINE_COMPARISON_EPS_PERCENT = 1e-7


@dataclass(frozen=True)
class RuntimeResources:
    """Local batch overrides, kept separate from the portable GUI parameters."""
    workers: int
    memory_mb: int | None

    def __post_init__(self):
        if type(self.workers) is not int or self.workers < 1:
            raise ValueError("Runtime workers must be a positive integer.")
        if self.memory_mb is not None and (type(self.memory_mb) is not int or self.memory_mb < 128):
            raise ValueError("Runtime memory must be at least 128 MB, or null for no memory-budget check.")

    @property
    def memory_bytes(self):
        return math.inf if self.memory_mb is None else self.memory_mb * 1024**2


def compute_resources(spec, resources=None):
    return resources if resources is not None else RuntimeResources(spec.workers, spec.memory_mb)


@dataclass
class SimulationSpec:
    source: dict = field(default_factory=dict)
    method: str = "multislice"
    zone: list[float] = field(default_factory=lambda: [0., 0., 1.])
    horizontal: list[float] | None = None
    roll_deg: float = 0.
    voltage_kv: float = 200.
    thickness_nm: float = 30.
    experiment: str = "single"
    series_start: float = 0.
    series_stop: float = 30.
    series_count: int = 11
    rotation_axis: str = "y"
    precession_mrad: float = 10.
    precession_steps: int = 12
    parametrization: str = "lobato"
    sampling_angstrom: float = .05
    slice_angstrom: float = 1.
    projection: str = "finite"
    grid_mode: str = "commensurate"
    slice_mode: str = "uniform"
    propagator: str = "exact"
    bloch_equation: str = "exact"
    numerical_plan: list[dict] | None = None
    repeat_x: int = 3
    repeat_y: int = 3
    auto_square_pixels: bool = False
    # Exported auto-search choices, one pair per rotation orientation (otherwise one).
    repeat_plan: list[list[int]] | None = None
    detector_grid_target: int = 128
    max_grid_points: int = 4096
    max_repetitions: int = 6
    allow_transform: bool = False
    max_transform_percent: float = .5
    max_angle_mrad: float = 30.
    g_max_inv_nm: float = 15.
    sg_max_inv_nm: float = 1.
    centering: str = "P"
    thermal: bool = False
    sigma_angstrom: float = .08
    element_sigmas: dict = field(default_factory=dict)
    configurations: int = 8
    seed: int = 42
    # Zero-based global IDs in a master-seed ensemble; None keeps ordinary jobs.
    configuration_indices: list[int] | None = None
    # Retain old project values; occupancy handling is now automatic for both solvers.
    occupancy_mode: str = "auto"
    workers: int = 4
    precision: str = "float64"
    max_beams: int = 1200
    memory_mb: int = 4096
    stack: dict | None = None
    apertures: list[dict] = field(default_factory=list)
    padding: str = "native"
    wave_storage: str = "off"
    control: dict | None = None

    @property
    def extended(self):
        return bool(self.stack or self.control or self.apertures or self.padding != "native" or self.wave_storage != "off")

    @classmethod
    def from_dict(cls, values: dict) -> "SimulationSpec":
        if not isinstance(values, dict):
            raise ValueError("Invalid experiment settings.")
        unknown = set(values) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"Unknown experiment setting: {sorted(unknown)[0]}")
        spec = cls(**values)
        spec.validate()
        return spec

    def validate(self) -> None:
        choices = {"method": ("bloch", "multislice"), "experiment": ("single", "thickness", "rotation", "precession"),
                   "rotation_axis": ("x", "y", "z"), "parametrization": ("lobato", "kirkland"),
                   "projection": ("finite", "infinite"), "precision": ("float32", "float64"),
                   "grid_mode": ("plain", "commensurate"), "slice_mode": tuple(numerics.MODES),
                   "propagator": ("exact", "fresnel"), "bloch_equation": ("exact", "conventional"),
                   "detector_grid_target": DETECTOR_GRID_TARGETS,
                   "occupancy_mode": ("auto", "average", "sampled"), "centering": ("P", "F", "I", "A", "B", "C", "auto")}
        for key, allowed in choices.items():
            if getattr(self, key) not in allowed:
                raise ValueError(f"Invalid {key.replace('_', ' ')}.")
        bounds = {"voltage_kv": (20, 1000), "thickness_nm": (.01, 1000), "sampling_angstrom": (.02, 1),
                  "slice_angstrom": (.05, 10), "max_angle_mrad": (1, 250), "g_max_inv_nm": (1, 100),
                  "sg_max_inv_nm": (.001, 10), "sigma_angstrom": (0, MAX_SIGMA_ANGSTROM), "precession_mrad": (0, 100),
                  "max_transform_percent": (0, MAX_AFFINE_PERCENT), "roll_deg": (-3600, 3600)}
        for key, (low, high) in bounds.items():
            value = float(getattr(self, key))
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{key.replace('_', ' ')} must be between {low} and {high}.")
            setattr(self, key, value)
        for key, low, high in (("series_count", 2, MAX_FRAMES), ("precession_steps", 3, 180),
                               ("repeat_x", 1, MAX_AUTO_REPEATS if self.repeat_plan is not None else MAX_MANUAL_REPEATS),
                               ("repeat_y", 1, MAX_AUTO_REPEATS if self.repeat_plan is not None else MAX_MANUAL_REPEATS),
                               ("max_repetitions", 1, MAX_CELL_SEARCH),
                               ("max_grid_points", 32, MAX_MULTISLICE_GRID),
                               ("configurations", 1, MAX_CONFIGURATIONS), ("seed", 0, 2**31-1), ("workers", 1, MAX_WORKERS),
                               ("max_beams", 10, 6000), ("memory_mb", 128, MAX_MEMORY_MB)):
            value = float(getattr(self, key))
            if not math.isfinite(value) or value != int(value) or not low <= value <= high:
                raise ValueError(f"{key.replace('_', ' ')} must be an integer between {low} and {high}.")
            setattr(self, key, int(value))
        for name in ("thermal", "allow_transform", "auto_square_pixels"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"Invalid {name} switch.")
        if self.numerical_plan is not None:
            count = self.series_count if self.experiment == "rotation" else 1
            if (self.method != "multislice" or self.auto_square_pixels
                    or not isinstance(self.numerical_plan, list) or len(self.numerical_plan) != count):
                raise ValueError("Expected one locked numerical plan per specimen orientation.")
            for plan in self.numerical_plan:
                numerics.validate_plan(plan)
        if self.repeat_plan is not None:
            count = self.series_count if self.experiment == "rotation" else 1
            if (self.method != "multislice" or self.auto_square_pixels
                    or not isinstance(self.repeat_plan, list) or len(self.repeat_plan) != count
                    or any(not isinstance(pair, list) or len(pair) != 2
                           or any(type(r) is not int or not 1 <= r <= MAX_AUTO_REPEATS for r in pair)
                           for pair in self.repeat_plan)
                    or self.repeat_plan[0] != [self.repeat_x, self.repeat_y]):
                raise ValueError("Invalid locked repeat plan: use one Repeat X/Y pair per orientation, "
                                 "with auto-search disabled and Repeat X/Y matching the first pair.")
        for key in ("zone", "horizontal"):
            v = getattr(self, key)
            if v is None and key == "horizontal":
                continue
            a = np.asarray(v, dtype=float)
            if a.shape != (3,) or not np.isfinite(a).all() or np.linalg.norm(a) < 1e-10:
                raise ValueError(f"{key.capitalize()} must contain three finite, nonzero direction indices.")
            setattr(self, key, a.tolist())
        self.series_start, self.series_stop = float(self.series_start), float(self.series_stop)
        if not np.isfinite([self.series_start, self.series_stop]).all():
            raise ValueError("Series endpoints must be finite.")
        if self.experiment == "thickness" and not 0 <= self.series_start < self.series_stop <= 1000:
            raise ValueError("Thickness series requires 0 <= start < stop <= 1000 nm.")
        if self.experiment == "rotation" and (self.series_start == self.series_stop or
                max(abs(self.series_start), abs(self.series_stop)) > 180):
            raise ValueError("Rotation series requires different endpoints between -180 and 180 degrees.")
        if self.method == "multislice" and self.experiment == "precession" and self.precession_mrad > 17:
            raise ValueError("Multislice beam-tilt precession is limited to 17 mrad; use Bloch waves for larger cones.")
        if not isinstance(self.element_sigmas, dict):
            raise ValueError("Element displacements must be a JSON object.")
        for symbol, sigma in self.element_sigmas.items():
            a = np.asarray(sigma, dtype=float)
            if a.shape not in ((), (3,)) or not np.isfinite(a).all() or np.any(a < 0) or np.any(a > MAX_SIGMA_ANGSTROM):
                raise ValueError(f"Invalid displacement for {symbol}: use 0 to {MAX_SIGMA_ANGSTROM} \u00c5, or an x/y/z triplet.")
        validate_source(self.source)
        if self.stack is not None:
            from CrysDiS_stack import validate_stack
            validate_stack(self)
        if self.control is not None:
            from CrysDiS_stack import validate_control
            validate_control(self)
        elif self.extended and (self.method != "multislice" or self.experiment != "single"):
            raise ValueError("Stacks, exit waves and apertures require Multislice / Single pattern.")
        from CrysDiS_observation import validate_settings
        validate_settings(self)
        if self.configuration_indices is not None:
            ids = self.configuration_indices
            if (self.method != "multislice" or self.auto_square_pixels
                    or not isinstance(ids, list) or not ids
                    or any(type(i) is not int or not 0 <= i < self.configurations for i in ids)
                    or ids != sorted(set(ids))):
                raise ValueError("Configuration IDs must be unique, sorted, zero-based IDs below Configurations, "
                                 "for a multislice job with fixed repeats.")
            if not self.thermal and not any(abs(site.get("occupancy", 1.) - 1.) > 1e-6
                                            for site in preview_source(asdict(self))["sites"]):
                raise ValueError("Configuration checkpoints require thermal displacements or mixed/partial occupancies. "
                                 "An ordered static specimen only needs one calculation.")


def validate_source(source: dict) -> None:
    from ase.data import atomic_numbers
    if not isinstance(source, dict):
        raise ValueError("Select a crystal or import a CIF first.")
    cell = np.asarray(source.get("cell_angstrom"), dtype=float)
    if cell.shape != (3, 3) or not np.isfinite(cell).all() or np.linalg.det(cell) < 1e-6:
        raise ValueError("The specimen requires a finite, right-handed, nondegenerate unit cell.")
    sites = source.get("sites", [])
    if not isinstance(sites, list) or not 1 <= len(sites) <= 20000:
        raise ValueError("The unit cell must contain 1 to 20000 species entries.")
    totals: dict[tuple, float] = {}
    for site in sites:
        if "color" in site and (not isinstance(site["color"], str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", site["color"])):
            raise ValueError("Site colors must be six-digit hex colors.")
        if site.get("symbol") not in atomic_numbers or site["symbol"] == "X":
            raise ValueError("Every site needs a real chemical element.")
        p = np.asarray(site.get("fractional"), dtype=float)
        o = float(site.get("occupancy", 1))
        if p.shape != (3,) or not np.isfinite(p).all() or not math.isfinite(o) or not 0 < o <= 1:
            raise ValueError("Invalid atomic position or occupancy.")
        key = site_key(p)
        totals[key] = totals.get(key, 0.) + o
    if any(v > 1.00001 for v in totals.values()):
        raise ValueError("Occupancies at a site exceed 1. Correct the structure before simulation.")


def site_key(position) -> tuple:
    p = np.mod(np.asarray(position, dtype=float), 1.)
    p[np.isclose(p, 1., rtol=0, atol=1e-7)] = 0
    return tuple(np.round(p, 7))


def orientation_matrix(cell, zone, horizontal=None, roll_deg=0.) -> np.ndarray:
    from scipy.spatial.transform import Rotation
    cell = np.asarray(cell, dtype=float)
    z = np.asarray(zone, dtype=float) @ cell
    z /= np.linalg.norm(z)
    x = (np.asarray(horizontal) @ cell if horizontal is not None
         else np.eye(3)[int(np.argmin(np.abs(z)))])
    x = x - np.dot(x, z) * z
    if np.linalg.norm(x) < 1e-9:
        raise ValueError("Horizontal direction must not be parallel to the zone axis.")
    x /= np.linalg.norm(x)
    return np.stack([x, np.cross(z, x), z], axis=1) @ Rotation.from_euler("z", roll_deg, degrees=True).as_matrix().T


def base_atoms(spec: SimulationSpec):
    from ase import Atoms
    cell = np.asarray(spec.source["cell_angstrom"])
    transform = (np.asarray(spec.control["frame"]) if spec.control else
                 orientation_matrix(cell, spec.zone, spec.horizontal, spec.roll_deg))
    sites = spec.source["sites"]
    atoms = Atoms([s["symbol"] for s in sites], scaled_positions=[s["fractional"] for s in sites],
                  cell=cell @ transform, pbc=True)
    atoms.set_array("source_index", np.arange(len(sites)))
    return atoms, np.array([s.get("occupancy", 1.) for s in sites], dtype=float)


def chemical_groups(spec):
    groups: dict[tuple, list] = {}
    for s in spec.source["sites"]:
        groups.setdefault(site_key(s["fractional"]), []).append((s["symbol"], s.get("occupancy", 1.)))
    return groups


def preview_source(values):
    if not values.get("stack"):
        return values["source"]
    grains = values["stack"]["grains"]
    return dict(sites=[dict(s, grain=i) for i, g in enumerate(grains) for s in g["source"]["sites"]])


def site_component_indices(source):
    """Source species belonging to each geometric site, including periodic aliases."""
    groups = {}
    keys = [(site.get("grain"), site_key(site["fractional"])) for site in source["sites"]]
    for index, key in enumerate(keys):
        groups.setdefault(key, []).append(index)
    return [groups[key] for key in keys]


def beam_sampling_info(voltage_kv, sampling_angstrom=None):
    """abTEM's relativistic relation/constants, without importing its engine in the UI."""
    from ase import units
    energy = float(voltage_kv) * 1000
    if not math.isfinite(energy) or energy <= 0:
        raise ValueError("Voltage must be finite and positive.")
    wavelength = (units._hplanck * units._c
                  / math.sqrt(energy * (2 * units._me * units._c**2 / units._e + energy))
                  / units._e * 1e10)
    info = dict(wavelength_angstrom=wavelength)
    if sampling_angstrom is not None:
        sampling = float(sampling_angstrom)
        if not math.isfinite(sampling) or sampling <= 0:
            raise ValueError("XY sampling must be finite and positive.")
        kmax = 1 / (3 * sampling)
        alpha = 1000 * wavelength * kmax
        info.update(kmax_inv_nm=10 * kmax, alpha_circle_mrad=alpha, alpha_square_mrad=alpha / math.sqrt(2))
    return info


def detector_grid_shape(lengths_angstrom, angle_mrad, voltage_kv):
    qmax = angle_mrad / (1000 * beam_sampling_info(voltage_kv)["wavelength_angstrom"])
    # abTEM diffraction_patterns defaults to odd parity, keeping (000) centered.
    return (2 * np.ceil(qmax * np.asarray(lengths_angstrom[:2])).astype(int) + 1)


def multislice_memory_bytes(spec, grid, detector_grid, resources=None):
    frames = spec.series_count if spec.experiment in {"rotation", "thickness"} else 1
    working = int(np.prod(grid)) * (16 if spec.precision == "float64" else 8) * 16 * compute_resources(spec, resources).workers
    output = int(np.prod(detector_grid)) * 8 * frames
    return working, working + 2 * output


def square_pixel_score(lx, ly, dx, dy, target):
    return 4 * np.log(lx / ly)**2 + np.log(dx / target)**2 + np.log(dy / target)**2


def square_pixel_diagnosis(spec, lengths, atoms_per_repeat, nz, resources=None, *, positions=None):
    """Estimate a target-oriented alternative without allocating atoms or FFT arrays."""
    resources = compute_resources(spec, resources)
    xy = np.asarray(lengths[:2], dtype=float)
    target = spec.detector_grid_target
    qmax = spec.max_angle_mrad / (1000 * beam_sampling_info(spec.voltage_kv)["wavelength_angstrom"])
    initial = np.clip(np.rint((target - 1) / (2 * qmax * xy)), 1, MAX_AUTO_REPEATS).astype(int)
    extent = xy * initial
    shape = detector_grid_shape(extent, spec.max_angle_mrad, spec.voltage_kv)
    initial_score = float(square_pixel_score(*extent, *shape, target))
    # Each squared log-size term bounds the search: a better score cannot have
    # either detector dimension above target * exp(sqrt(initial_score)).
    upper = target * math.exp(min(math.sqrt(initial_score), 50.))
    maximum = np.clip(np.ceil((upper - 1) / (2 * qmax * xy)) + 1, 1, MAX_AUTO_REPEATS).astype(int)
    ys = np.arange(1, maximum[1] + 1)
    ly = xy[1] * ys
    dy = 2 * np.ceil(qmax * ly).astype(int) + 1
    best = None
    for x in range(1, int(maximum[0]) + 1):
        lx = xy[0] * x
        dx = 2 * math.ceil(qmax * lx) + 1
        scores = square_pixel_score(lx, ly, dx, dy, target)
        index = int(np.argmin(scores))
        y = int(ys[index])
        candidate = (float(scores[index]), x * y, x, y)
        if best is None or candidate < best:
            best = candidate
    repeats = best[2:]
    extent = xy * repeats
    shape = detector_grid_shape(extent, spec.max_angle_mrad, spec.voltage_kv)
    grid = (numerics.grid_for(positions, lengths, repeats, spec) if positions is not None
            else np.ceil(extent / spec.sampling_angstrom).astype(int))
    atoms = int(atoms_per_repeat) * int(nz) * math.prod(repeats)
    working, total = multislice_memory_bytes(spec, grid, shape, resources)
    one_worker, one_total = multislice_memory_bytes(spec, grid, shape, RuntimeResources(1, resources.memory_mb))
    exceeded = []
    if atoms > MAX_ATOMS:
        exceeded.append("Atom cap")
    if max(grid) > spec.max_grid_points:
        exceeded.append("FFT grid edge limit")
    if total > resources.memory_bytes:
        exceeded.append("Memory budget")
    return dict(repeat_xy=list(repeats), detector_grid=shape.tolist(), grid=grid.tolist(),
        atom_count_upper_bound=atoms, atom_limit=MAX_ATOMS, grid_limit=spec.max_grid_points,
        grid_maximum=MAX_MULTISLICE_GRID, repeat_limit=MAX_AUTO_REPEATS,
        target_reached=bool(np.max(abs(shape / target - 1)) <= .05),
        workers=resources.workers, memory_budget_mb=resources.memory_mb,
        estimated_memory_mb=total / 1024**2, one_worker_memory_mb=one_total / 1024**2,
        workers_within_budget=(None if resources.memory_mb is None else
                              max(0, math.floor((resources.memory_bytes - (total - working)) / one_worker))),
        limits_exceeded=exceeded)


def square_pixel_diagnosis_text(search):
    diagnostic = search.get("diagnosis")
    if not diagnostic:
        return ""
    d = diagnostic
    nx, ny = d["detector_grid"]
    rx, ry = d["repeat_xy"]
    gx, gy = d["grid"]
    budget = "unlimited" if d["memory_budget_mb"] is None else f"{d['memory_budget_mb']:,} MB"
    lines = [f"Square-pixel search diagnosis: target {search['target']} x {search['target']}; "
             f"selected {search['detector_grid'][0]} x {search['detector_grid'][1]}.",
             f"Target-oriented candidate: Repeat X = {rx}, Repeat Y = {ry}; detector image {nx} x {ny} "
             "at the selected semi-angle. Same square-pixel/size scoring, ignoring atom, FFT and memory budgets.",
             f"Atoms before thickness cut: {d['atom_count_upper_bound']:,}; cap: {d['atom_limit']:,}.",
             f"Required real-space FFT grid: {gx} x {gy}; current edge limit: {d['grid_limit']:,} "
             f"(maximum configurable: {d['grid_maximum']:,}).",
             f"Estimated FFT workspace + detector buffers: {d['estimated_memory_mb']:,.1f} MB with "
             f"{d['workers']} CPU worker(s); budget: {budget}. With one worker: {d['one_worker_memory_mb']:,.1f} MB."]
    if d["limits_exceeded"]:
        lines.append("Limits exceeded by this candidate: " + ", ".join(d["limits_exceeded"]) + ".")
        if "FFT grid edge limit" in d["limits_exceeded"]:
            lines.append(f"The FFT grid edge limit would need to be at least {max(gx, gy):,}. "
                         "Coarser XY sampling also reduces FFT size, but must remain converged and alias-free.")
        if "Atom cap" in d["limits_exceeded"]:
            lines.append("The atom cap is an application safeguard, not a Memory budget control. "
                         "Reducing thickness reduces atoms but changes the experiment.")
        if "Memory budget" in d["limits_exceeded"]:
            workers = d["workers_within_budget"]
            lines.append((f"At most {workers} worker(s) fit this workspace estimate within the current budget. "
                          if workers else "Even one worker exceeds the current memory budget. ")
                         + "Raise Memory budget only if the machine has enough free RAM; other exceeded limits still apply.")
    else:
        lines.append("This candidate exceeds none of the current resource limits. The shortfall reflects "
                     "integer-cell tiling and the balance between square pixels and target dimensions.")
    if max(gx, gy) > d["grid_maximum"]:
        lines.append("This candidate also exceeds the application's maximum configurable FFT grid edge.")
    if not d["target_reached"]:
        lines.append(f"Even the target-oriented candidate is not within 5% in both dimensions; "
                     f"whole-cell tiling and the {d['repeat_limit']:,}-repeat search bound still apply.")
    lines.append("Estimates are not total process RAM: atom arrays, potential storage, Python and browser overhead "
                 f"are additional. Coordinates alone require about {d['atom_count_upper_bound'] * 24 / 1024**3:.2f} GiB. "
                 "The alternative slab was not allocated; no settings were changed.")
    return "\n".join(lines)


def square_pixel_repeats(spec, lengths, atoms_per_repeat, nz, resources=None, *, positions=None):
    """Search physical tiling, without interpolating intensities or straining a cell."""
    xy = np.asarray(lengths[:2], dtype=float)
    info = beam_sampling_info(spec.voltage_kv, spec.sampling_angstrom)
    wavelength = info["wavelength_angstrom"]
    # A square detector must fit inside the multislice antialias circle.
    safe_angle = info["alpha_square_mrad"]
    if spec.max_angle_mrad > safe_angle:
        raise ValueError(f"Square-pixel search: Detector semi-angle {spec.max_angle_mrad:g} mrad exceeds "
                         f"the conservative alias-free square limit ({safe_angle:.4g} mrad) at this XY sampling. "
                         f"The circular cutoff is {safe_angle * math.sqrt(2):.4g} mrad; dividing by sqrt(2) keeps "
                         "all four detector corners inside that circle. "
                         "Use finer XY sampling or a smaller detector semi-angle.")
    maximum = np.minimum(np.floor(spec.max_grid_points * spec.sampling_angstrom / xy).astype(int), MAX_AUTO_REPEATS)
    if np.any(maximum < 1):
        raise ValueError("Square-pixel search: even one orthogonal repeat exceeds the real-space grid limit. "
                         "Use a smaller cell/orientation or coarser XY sampling.")
    ys = np.arange(1, maximum[1] + 1)
    ly = xy[1] * ys
    gy = np.ceil(ly / spec.sampling_angstrom - 1e-10).astype(int)
    qmax = spec.max_angle_mrad / (1000 * wavelength)
    dy = 2 * np.ceil(qmax * ly).astype(int) + 1
    frames = spec.series_count if spec.experiment in {"rotation", "thickness"} else 1
    resources = compute_resources(spec, resources)
    bytes_per_grid = (16 if spec.precision == "float64" else 8) * 16 * resources.workers
    # First rank with lower bounds. Only ask abTEM for precise commensurate
    # dimensions of contenders; the two grid axes are independent.
    import heapq
    gx = np.ceil(xy[0] * np.arange(1, maximum[0]+1) / spec.sampling_angstrom - 1e-10).astype(int)
    if spec.extended:
        bytes_per_grid += 64  # minimum footprint of the final observation FFT
    heap = []
    def rank(x):
        lx = xy[0] * x
        dx = 2 * math.ceil(qmax * lx) + 1
        memory = gx[x-1] * gy * bytes_per_grid + dx * dy * 16 * frames
        allowed = ((atoms_per_repeat * nz * x * ys <= MAX_ATOMS) &
                   (memory <= resources.memory_bytes) & (dy <= gy) & (dx <= gx[x-1]) &
                   (gx[x-1] <= spec.max_grid_points) & (gy <= spec.max_grid_points))
        score = square_pixel_score(lx, ly, dx, dy, spec.detector_grid_target)
        score[~allowed] = np.inf
        index = int(np.argmin(score))
        if np.isfinite(score[index]):
            heapq.heappush(heap, (float(score[index]), x * int(ys[index]), x, int(ys[index])))

    for x in range(1, int(maximum[0]) + 1):
        rank(x)
    while heap:
        _, _, x, y = heapq.heappop(heap)
        repeats = (x, y)
        if positions is None or spec.grid_mode == "plain":
            break
        grid = numerics.grid_for(positions, lengths, repeats, spec)
        gx[x-1], gy[y-1] = grid
        dx = 2 * math.ceil(qmax * (xy[0] * x)) + 1
        memory = gx[x-1] * gy[y-1] * bytes_per_grid + dx * dy[y-1] * 16 * frames
        if max(grid) <= spec.max_grid_points and memory <= resources.memory_bytes:
            break
        rank(x)
    else:
        raise ValueError("Square-pixel search found no tiling within the atom, grid and memory limits. "
                         "Reduce thickness/series size or workers, or raise Memory budget only if RAM permits.")
    extent = xy * repeats
    shape = detector_grid_shape(extent, spec.max_angle_mrad, spec.voltage_kv)
    search = dict(target=spec.detector_grid_target, detector_grid=shape.tolist(),
        reciprocal_step_inv_nm=(10 / extent).tolist(),
        pixel_aspect_ratio=float(max(extent) / min(extent)),
        target_reached=bool(np.max(abs(shape / spec.detector_grid_target - 1)) <= .05))
    if not search["target_reached"]:
        search["diagnosis"] = square_pixel_diagnosis(spec, lengths, atoms_per_repeat, nz, resources,
                                                    positions=positions)
    return repeats, search


def orthogonal_repeat(spec, atoms):
    import abtem
    from ase import Atoms
    groups = chemical_groups(spec)
    disordered = any(len(group) != 1 or abs(group[0][1] - 1.) > 1e-6 for group in groups.values())
    positions, populations = list(groups), list(groups.values())
    unique = Atoms([max(g, key=lambda p: p[1])[0] for g in populations], scaled_positions=positions, cell=atoms.cell, pbc=True)
    unique.set_array("site_group", np.arange(len(unique)))
    representatives = {}
    for index, site in enumerate(spec.source["sites"]):
        key = site_key(site["fractional"])
        previous = representatives.get(key)
        if previous is None or site.get("occupancy", 1.) > spec.source["sites"][previous].get("occupancy", 1.):
            representatives[key] = index
    unique.set_array("source_index", np.array([representatives[key] for key in positions]))
    # Bound orthogonalization before ASE can allocate a huge repeated model.
    box = abtem.atoms.best_orthogonal_cell(unique.cell, max_repetitions=spec.max_repetitions)
    estimate = len(unique) * np.prod(box) / unique.get_volume()
    if estimate > MAX_ATOMS:
        raise ValueError(f"Orthogonalization would exceed the {MAX_ATOMS:,}-atom limit. Reduce repetitions or choose Bloch waves.")
    orthogonal, affine = abtem.atoms.orthogonalize_cell(unique, max_repetitions=spec.max_repetitions,
                                                       return_transform_matrix=True)
    change = float(np.max(np.abs(affine - np.eye(3))) * 100)
    allowed = spec.max_transform_percent if spec.allow_transform else AFFINE_NUMERICAL_TOLERANCE_PERCENT
    if change > allowed + AFFINE_COMPARISON_EPS_PERCENT:
        if not spec.allow_transform:
            reason = (f"Allow cell adjustment is unchecked, but this orientation requires a {change:.4g}% "
                      "affine adjustment (strain/rotation). Affine tolerance is not used while adjustment is disabled. "
                      "Enable Allow cell adjustment with sufficient Affine tolerance only if this deformation is acceptable")
        else:
            reason = (f"this orientation requires a {change:.4g}% affine adjustment (strain/rotation), "
                      f"above the selected Affine tolerance of {allowed:.4g}%. "
                      "Increase Affine tolerance only if this deformation is acceptable")
        raise ValueError(f"Multislice preparation stopped: {reason}, or increase Cell search limit, "
                         "choose a commensurate orientation, or select Bloch waves. "
                         "No simulation was run for this specimen orientation.")
    return orthogonal, affine, populations, disordered


def plan_multislice(spec: SimulationSpec, atoms, *, include_geometry=False, resources=None, orientation_index=0):
    """Resolve tiling and check resources without allocating the repeated slab."""
    resources = compute_resources(spec, resources)
    if spec.stack:
        from CrysDiS_stack import plan_stack
        return plan_stack(spec, resources, include_geometry)
    orthogonal, affine, populations, disordered = orthogonal_repeat(spec, atoms)
    if spec.control:
        from CrysDiS_stack import matched_repeat
        orthogonal, affine = matched_repeat(spec, atoms.cell.array, orthogonal, affine, resources)
    change = float(np.max(np.abs(affine - np.eye(3))) * 100)
    target = (spec.series_stop * 10 if spec.control else
              numerics.depth_for(spec.series_stop if spec.experiment == "thickness" else spec.thickness_nm,
                                 spec.slice_angstrom, spec.slice_mode))
    if target > 10000 + 1e-7:
        raise ValueError("Fixed slices make the specimen thicker than 1000 nm. Reduce the requested thickness.")
    nz = max(1, math.ceil(target / orthogonal.cell[2, 2]))
    sites = orthogonal.positions[orthogonal.positions[:, 2] < target - 1e-7]
    if not len(sites):
        raise ValueError("The selected slab contains no atoms.")
    repeats = (spec.repeat_x, spec.repeat_y)
    search = None
    if spec.repeat_plan is not None:
        repeats = tuple(spec.repeat_plan[orientation_index if spec.experiment == "rotation" else 0])
    elif spec.auto_square_pixels:
        repeats, search = square_pixel_repeats(spec, orthogonal.cell.lengths(), len(orthogonal), nz, resources,
                                               positions=sites)
    if len(orthogonal) * repeats[0] * repeats[1] * nz > MAX_ATOMS:
        raise ValueError(f"Prepared slab would exceed {MAX_ATOMS:,} atoms before the thickness cut. Reduce thickness or lateral repetitions.")
    extent = orthogonal.cell.lengths()[:2] * repeats
    grid = (np.array(spec.control["grid"]) if spec.control else
            numerics.grid_for(sites, orthogonal.cell.lengths(), repeats, spec))
    detector_grid = detector_grid_shape(extent, spec.max_angle_mrad, spec.voltage_kv)
    sizes, layer = numerics.single_schedule(orthogonal, target, spec)
    slices = len(sizes)
    if max(grid) > spec.max_grid_points or slices > 20000:
        raise ValueError(f"Requested grid/slices are too large ({grid.tolist()}, {slices} slices). "
                         f"The FFT grid edge limit is {spec.max_grid_points}. Use coarser sampling or a smaller slab; "
                         "raise the grid limit only if the memory/atom budgets also permit it.")
    memory, _ = multislice_memory_bytes(spec, grid, detector_grid, resources)
    if memory > resources.memory_bytes:
        raise ValueError(f"Estimated multislice working memory {memory / 1024**2:.0f} MB exceeds the "
                         f"{resources.memory_mb} MB budget (grid {grid[0]} x {grid[1]}, {resources.workers} CPU workers). "
                         "Increase XY sampling for a coarser grid, decrease Repeat x/y or CPU workers, "
                         "or raise Memory budget only if sufficient RAM is available.")
    slab_cell = orthogonal.cell.array.copy()
    slab_cell[0] *= repeats[0]
    slab_cell[1] *= repeats[1]
    slab_cell[2, 2] = target
    details = {
        "affine_adjustment_percent": change, "affine_matrix": affine.tolist(), "grid": grid.tolist(),
        "oriented_cell_nm": (atoms.cell.array / 10).tolist(),
        "orthogonal_cell_nm": (orthogonal.cell.array / 10).tolist(),
        "slab_cell_nm": (slab_cell / 10).tolist(),
        "slices": slices, "working_memory_estimate_mb": round(memory / 1024**2, 1), "disordered": disordered,
        "configurations": (len(spec.configuration_indices) if spec.configuration_indices is not None
                           else spec.configurations) if spec.thermal or disordered else 1}
    details.update(repeat_xy=list(repeats), detector_grid_estimate=detector_grid.tolist())
    numerics.resolve(spec, details, sizes, [layer], orientation_index)
    if spec.extended:
        from CrysDiS_observation import preflight
        preflight(spec, details, resources)
    if search is not None:
        details["square_pixel_search"] = search
    if include_geometry:
        details["repeat_preview"] = preview_atoms(orthogonal, spec.source)
    return orthogonal, atoms.cell.array @ affine, populations, details


def prepare_multislice(spec: SimulationSpec, atoms, *, include_geometry=False, resources=None, orientation_index=0):
    try:
        orthogonal, reference, populations, details = plan_multislice(spec, atoms,
            include_geometry=include_geometry, resources=resources, orientation_index=orientation_index)
    except ValueError as exc:
        if spec.repeat_plan is not None:
            raise ValueError(f"{exc} Saved repeats were not changed; no new search was performed.") from exc
        raise
    target = details["slab_cell_nm"][2][2] * 10
    nz = 1 if spec.stack else max(1, math.ceil(target / orthogonal.cell[2, 2] - 1e-10))
    slab = orthogonal * (*details["repeat_xy"], nz)
    slab = slab[slab.positions[:, 2] < target - 1e-7]
    slab.cell[2, 2] = target
    if not len(slab):
        raise ValueError("The selected slab contains no atoms.")
    return slab, reference, populations, details


def sigmas_for(spec, atoms):
    if not spec.element_sigmas:
        return spec.sigma_angstrom
    values = {symbol: spec.element_sigmas.get(symbol, spec.sigma_angstrom) for symbol in sorted(set(atoms.get_chemical_symbols()))}
    # abTEM requires every species to use the same scalar/vector shape.
    if any(np.asarray(value).shape == (3,) for value in values.values()):
        values = {symbol: np.broadcast_to(value, (3,)).astype(float).tolist() for symbol, value in values.items()}
    return values


def configuration_seeds(seed, index):
    chemistry, thermal = np.random.SeedSequence([seed, index]).spawn(2)
    return int(chemistry.generate_state(1)[0]), int(thermal.generate_state(1)[0])


def sampled_atoms(slab, populations, rng):
    from ase.data import atomic_numbers
    result = slab.copy()
    keep = np.ones(len(result), dtype=bool)
    for i, group in enumerate(result.arrays["site_group"]):
        choices = populations[int(group)]
        probs = np.array([c[1] for c in choices])
        probs = np.append(probs, max(0., 1. - probs.sum()))
        probs /= probs.sum()
        chosen = int(rng.choice(len(probs), p=probs))
        if chosen == len(choices):
            keep[i] = False
        else:
            result.numbers[i] = atomic_numbers[choices[chosen][0]]
    result = result[keep]
    if not len(result):
        raise ValueError("A sampled configuration contains no atoms. Increase the simulation area.")
    return result


def preview_atoms(atoms, source=None, merge_sites=False) -> dict:
    from ase.data.colors import jmol_colors
    components = site_component_indices(source) if source is not None and "source_index" in atoms.arrays else None
    if merge_sites and components is not None:
        # Bloch's species rows can share a position. Only the display combines
        # them; the occupancy-weighted StructureFactor still receives every row.
        representatives = {}
        for i, source_index in enumerate(atoms.arrays["source_index"]):
            key = tuple(components[source_index])
            previous = representatives.get(key)
            if previous is None or source["sites"][source_index].get("occupancy", 1.) > source["sites"][atoms.arrays["source_index"][previous]].get("occupancy", 1.):
                representatives[key] = i
        atoms = atoms[list(representatives.values())]
    element_counts = {}
    disordered = False
    if components is not None:
        for index, count in zip(*np.unique(atoms.arrays["source_index"], return_counts=True)):
            group = components[index]
            disordered |= len(group) != 1 or abs(source["sites"][group[0]].get("occupancy", 1.) - 1.) > 1e-6
            for part in group:
                site = source["sites"][part]
                element_counts[site["symbol"]] = element_counts.get(site["symbol"], 0.) + float(count) * site.get("occupancy", 1.)
    palette = {z: "#" + "".join(f"{int(round(c*255)):02x}" for c in jmol_colors[z]) for z in np.unique(atoms.numbers)}
    colors = [palette[z] for z in atoms.numbers]
    preview = {"positions_nm": (atoms.positions / 10).tolist(), "symbols": atoms.get_chemical_symbols(),
               "colors": colors, "cell_nm": (atoms.cell.array / 10).tolist(), "atom_count": len(atoms),
               "preview_sampling": "all"}
    if source is not None and "source_index" in atoms.arrays:
        indices = atoms.arrays["source_index"].tolist()
        preview["source_indices"] = indices
        preview["colors"] = [source["sites"][index].get("color", color) for index, color in zip(indices, colors)]
        preview.update(disordered=disordered, element_counts=element_counts,
                       expected_atom_count=sum(element_counts.values()))
    return preview


def specimen_frame_summary(meta, index):
    """Describe a frame without tiling atoms; counts exclude display-only copies."""
    frame = meta["specimen_frames"][index]
    geometry = meta["specimen_geometries"][frame["geometry"]]
    preview = geometry["preview"]
    details = dict(geometry["preflight"])
    if meta["method"] == "multislice":
        cell = np.asarray(preview["cell_nm"], dtype=float).copy()
        nz = max(1, math.ceil((frame["thickness_nm"] - 1e-8) / cell[2, 2]))
        count = len(preview["symbols"]) * math.prod(geometry["repeat_xy"]) * nz
        # Count retained sites from the repeat alone, including a partial exit layer.
        z = np.asarray(preview["positions_nm"], dtype=float)[:, 2]
        layers = np.clip(np.ceil((frame["thickness_nm"] - 1e-8 - z) / cell[2, 2]), 0, nz)
        retained = int(layers.sum()) * math.prod(geometry["repeat_xy"])
        cell[0] *= geometry["repeat_xy"][0]
        cell[1] *= geometry["repeat_xy"][1]
        cell[2, 2] = frame["thickness_nm"]
        preview = dict(cell_nm=cell.tolist(), atom_count_upper_bound=count, atom_count=retained)
        details["slab_cell_nm"] = preview["cell_nm"]
        details["slices"] = numerics.frame_slices(geometry["preflight"], frame["thickness_nm"])
    result = dict(meta, preview=preview, preview_repeat=geometry["preview"], preview_preflight=details,
                  preview_angle_deg=frame["angle_deg"], preview_thickness_nm=frame["thickness_nm"],
                  deferred_specimen_index=index)
    counts = meta.get("configuration_atom_counts")
    if counts:
        orientation = frame["geometry"] if meta["spec"]["experiment"] == "rotation" else 0
        result["configuration_atom_counts"] = [counts[orientation]]
    return result


def specimen_frame_meta(meta, index):
    """Rebuild a saved prepared geometry, without an orthogonal-cell search or simulation."""
    from ase import Atoms
    frame = meta["specimen_frames"][index]
    geometry = meta["specimen_geometries"][frame["geometry"]]
    preview = geometry["preview"]
    details = dict(geometry["preflight"])
    if meta["method"] == "multislice":
        repeat = Atoms(preview["symbols"], positions=np.asarray(preview["positions_nm"]) * 10,
                       cell=np.asarray(preview["cell_nm"]) * 10, pbc=True)
        repeat.set_array("source_index", np.asarray(preview["source_indices"], dtype=int))
        thickness = frame["thickness_nm"] * 10
        repeats = (*geometry["repeat_xy"], max(1, math.ceil((thickness - 1e-7) / repeat.cell[2, 2])))
        if len(repeat) * math.prod(repeats) > MAX_ATOMS:
            raise ValueError("Saved specimen geometry exceeds the atom limit.")
        slab = repeat * repeats
        slab = slab[slab.positions[:, 2] < thickness - 1e-7]
        slab.cell[2, 2] = thickness
        preview = preview_atoms(slab, preview_source(meta["spec"]))
        details["slab_cell_nm"] = preview["cell_nm"]
        details["slices"] = numerics.frame_slices(geometry["preflight"], frame["thickness_nm"])
    result = dict(meta, preview=preview, preview_repeat=geometry["preview"], preview_preflight=details, preview_angle_deg=frame["angle_deg"],
                  preview_thickness_nm=frame["thickness_nm"])
    counts = meta.get("configuration_atom_counts")
    if counts:
        orientation = frame["geometry"] if meta["spec"]["experiment"] == "rotation" else 0
        result["configuration_atom_counts"] = [counts[orientation]]
    return result


def simulate(spec: SimulationSpec, report: Callable = lambda *a, **k: None, prepare_only=False,
             *, resources: RuntimeResources | None = None, compact_preview=False,
             include_potential=True, wave_folder=None) -> tuple[dict, dict]:
    """Calculate results, optionally retaining only repeat geometry for multislice previews.

    Prepare-only and ordinary beam-tilt precession retain their original previews.
    """
    import abtem
    import dask
    from threadpoolctl import threadpool_limits
    spec.validate()
    runtime = compute_resources(spec, resources)
    if spec.wave_storage != "off" and not prepare_only and wave_folder is None:
        raise ValueError("Saving complex exit waves requires a wave output folder.")
    # Bloch's dense eigensolve benefits from BLAS threads; avoid nested Dask/BLAS pools.
    blas_threads = runtime.workers if resources is not None and spec.method == "bloch" else 1
    dask_workers = 1 if blas_threads > 1 else runtime.workers
    with abtem.config.set({"device": "cpu", "fft": "numpy", "precision": spec.precision,
                           "diagnostics.progress_bar": False, "diagnostics.task_progress": False}), \
         dask.config.set(scheduler="threads", num_workers=dask_workers), threadpool_limits(limits=blas_threads):
        meta, arrays = _simulate(spec, report, prepare_only, runtime, compact_preview=compact_preview,
                                 include_potential=include_potential, wave_folder=wave_folder)
    if resources is not None:
        meta["runtime_resources"] = dict(asdict(runtime), dask_workers=dask_workers, blas_threads=blas_threads)
    return meta, arrays


def _simulate(spec, report, prepare_only, resources=None, *, compact_preview=False, include_potential=True, wave_folder=None):
    import abtem
    import CrysDiS_observation as observation
    if abtem.__version__ != numerics.ENGINE:
        raise ValueError(f"This backend requires abTEM {numerics.ENGINE}; found {abtem.__version__}.")
    from abtem.multislice import FourierMultislice
    from abtem.bloch import BlochWaves, StructureFactor
    from scipy.spatial.transform import Rotation

    resources = compute_resources(spec, resources)
    start = time.monotonic()
    atoms, occupancy = base_atoms(spec)
    meta = {"spec": asdict(spec), "versions": scientific_versions(),
            "warnings": [], "frames": [], "method": spec.method, "preview": preview_atoms(atoms, spec.source, merge_sites=True)}
    arrays: dict[str, np.ndarray] = {}
    compact_preview = bool((compact_preview or spec.extended) and not prepare_only and spec.method == "multislice"
                           and (spec.experiment != "precession" or spec.configuration_indices is not None))
    if compact_preview:
        meta["compact_preview"] = True
    inspect_series = not prepare_only and (spec.experiment in {"rotation", "thickness"} or
                                          spec.experiment == "precession" and spec.method == "bloch" or compact_preview)
    if inspect_series:
        meta.update(specimen_geometries=[], specimen_frames=[])
    if spec.experiment == "rotation":
        angles = np.linspace(spec.series_start, spec.series_stop, spec.series_count)
    elif spec.experiment == "precession":
        angles = np.linspace(0, 360, spec.precession_steps, endpoint=False)
    else:
        angles = np.array([0.])
    thicknesses = (np.linspace(spec.series_start, spec.series_stop, spec.series_count) * 10
                   if spec.experiment == "thickness" else np.array([spec.thickness_nm * 10]))
    records = []
    for angle_index, angle in enumerate(angles):
        report("Preparing specimen", angle_index / len(angles))
        oriented = atoms.copy()
        if spec.experiment == "rotation":
            r = Rotation.from_euler(spec.rotation_axis, angle, degrees=True).as_matrix()
            oriented.positions[:] = oriented.positions @ r.T
            oriented.cell[:] = oriented.cell.array @ r.T
        elif spec.experiment == "precession" and spec.method == "bloch":
            azimuth = np.deg2rad(angle)
            r = Rotation.from_rotvec(spec.precession_mrad / 1000 * np.array([-np.sin(azimuth), np.cos(azimuth), 0.])).as_matrix()
            oriented.positions[:] = oriented.positions @ r.T
            oriented.cell[:] = oriented.cell.array @ r.T
        if spec.method == "bloch":
            from abtem.bloch.utils import reciprocal_space_gpts
            candidates = math.prod(reciprocal_space_gpts(oriented.cell, 2 * spec.g_max_inv_nm / 10))
            if candidates > 2_000_000 or candidates * 128 > resources.memory_bytes:
                raise ValueError("The structure-factor search exceeds the memory budget. Reduce the reciprocal cutoff or use a smaller crystallographic unit cell.")
            centering = "P" if spec.centering == "auto" and np.any(occupancy != 1) else spec.centering
            if spec.centering == "auto" and centering == "P":
                meta["warnings"].append("Automatic centering disabled for weighted occupancies; all primitive-index candidates retained.")
            # A structure-factor sphere twice the beam cutoff includes all g-h couplings.
            sf = StructureFactor(oriented, g_max=2 * spec.g_max_inv_nm / 10,
                                 parametrization=spec.parametrization, occupancy=occupancy,
                                 thermal_sigma=sigmas_for(spec, oriented) if spec.thermal else 0., centering=centering)
            bw = BlochWaves(sf, energy=spec.voltage_kv * 1000, sg_max=spec.sg_max_inv_nm / 10,
                            use_wave_eq="exact" if spec.bloch_equation == "exact" else False,
                            g_max=spec.g_max_inv_nm / 10, centering=centering)
            estimate = bw.structure_matrix_nbytes * 8
            meta["preflight"] = {"beams": len(bw), "working_memory_estimate_mb": round(estimate / 1024**2, 1)}
            if len(bw) > spec.max_beams or estimate > resources.memory_bytes:
                raise ValueError(f"Bloch calculation has {len(bw)} beams; estimated matrix workspace {estimate/1024**2:.0f} MB. Reduce reciprocal/excitation cutoffs or raise the explicit limits.")
            if angle_index == 0 and spec.experiment != "precession":
                meta["preview"] = preview_atoms(oriented, spec.source, merge_sites=True)
                meta["preview_angle_deg"] = float(angle)
            meta["occupancy_summary"] = "Bloch waves uses the occupancy-weighted periodic potential; no chemical configurations are sampled."
            if prepare_only:
                break
            if inspect_series:
                geometry_index = len(meta["specimen_geometries"])
                meta["specimen_geometries"].append(dict(preview=preview_atoms(oriented, spec.source, merge_sites=True),
                                                        preflight=meta["preflight"]))
            report(f"Bloch waves: {len(bw)} beams, orientation {angle_index+1}/{len(angles)}", angle_index / len(angles))
            result = bw.calculate_diffraction_patterns(thicknesses).compute()
            values = np.asarray(result.array).reshape((len(thicknesses), -1))
            coords = np.asarray(result.positions).reshape((-1, len(result.miller_indices), 3))
            for ti, thickness in enumerate(thicknesses):
                if inspect_series:
                    meta["specimen_frames"].append(dict(geometry=geometry_index, thickness_nm=float(thickness / 10),
                        angle_deg=float(angle), result_frame=0 if spec.experiment == "precession" else len(records)))
                records.append((result.miller_indices, values[ti], coords[min(ti, len(coords)-1)]))
                meta["frames"].append({"thickness_nm": float(thickness / 10), "angle_deg": float(angle)})
        else:
            if spec.repeat_plan is not None:
                rx, ry = spec.repeat_plan[angle_index if spec.experiment == "rotation" else 0]
                report(f"Locked repeats: orientation {angle_index + 1}, Repeat X = {rx}, Repeat Y = {ry}. "
                       "Checking local resources; auto-search will not run.", angle_index / len(angles))
            slab, reference_cell, populations, details = prepare_multislice(spec, oriented, include_geometry=True,
                resources=resources, orientation_index=angle_index)
            repeat_preview = details.pop("repeat_preview", None)
            meta["preflight"] = details
            plan = details["numerics"]
            measurements = ", ".join(f"{d/10:.7g}" for d in plan["depths"]) if spec.control else f"{plan['depths'][-1]/10:.7g}"
            report(f"Grid {plan['grid']}, {details['slices']} slices, exit {measurements} nm", angle_index / len(angles))
            for i, layer in enumerate(details["layer_reports"], 1):
                if abs(layer["requested_nm"] - layer["actual_nm"]) > 1e-9:
                    meta["warnings"].append(f"Layer {i}: fixed slices changed {layer['requested_nm']:g} nm "
                                            f"to {layer['actual_nm']:.8g} nm.")
            if spec.extended:
                details["references"] = details.get("stack_plan", {}).get("references", [reference_cell.tolist()])
                if (spec.control and spec.slice_mode == "fixed"
                        and not math.isclose(plan["sizes"][-1], spec.slice_angstrom, abs_tol=1e-8)):
                    meta["warnings"].append(f"Matched control: shortened the last slice to {plan['sizes'][-1]:.7g} \u00c5 "
                                            "to reach the full stack thickness.")
                report(f"Final FFT {details['fft_grid']}; exit waves {details['wave_bytes']/1e6:.2f} MB", 0.)
                if spec.stack:
                    meta["warnings"].append("Vertical stack: boundary convergence not tested. Indices denote candidate layer reflections, not separate phase intensities.")
                    for i, gap in enumerate(details["interface_distances"]):
                        if gap is not None and details["contacts"][i]["count"]:
                            meta["warnings"].append(
                                f"Interface {i+1}: the closest sites in layers {i+1} and {i+2} are only {gap:.4g} \u00c5 apart. "
                                "Both sites were kept. Check layer shifts and thicknesses.")
                if spec.apertures:
                    meta["warnings"].append("The aperture selects the wave after it leaves the specimen. "
                                            "It broadens spots and cannot remove scattering that already entered the selected area.")
                if spec.wave_storage != "off" and not prepare_only:
                    import shutil
                    Path(wave_folder).mkdir(parents=True, exist_ok=True)
                    if shutil.disk_usage(wave_folder).free < details["wave_bytes"]:
                        raise ValueError("Insufficient free disk space for the requested exit waves.")
            if spec.auto_square_pixels:
                search = details["square_pixel_search"]
                rx, ry = details["repeat_xy"]
                nx, ny = search["detector_grid"]
                message = (f"Square-pixel search: Repeat X = {rx}, Repeat Y = {ry}; estimated detector image "
                           f"at selected semi-angle {spec.max_angle_mrad:g} mrad: {nx} x {ny} "
                           f"({nx * ny:,} pixels total); target {search['target']} x {search['target']}; "
                           f"pixel aspect ratio {search['pixel_aspect_ratio']:.5g}.")
                report(message, angle_index / len(angles))
                if not search["target_reached"]:
                    meta["warnings"].append(message + " Target not reached within 5% in both dimensions. "
                        "The search balances square pixels and target dimensions using integer Repeat X/Y, "
                        "subject to atom, FFT grid and memory limits. This is not necessarily a memory shortage. "
                        "Please see Job log for detailed diagnosis. "
                        "These dimensions are for the selected detector semi-angle, not the maximum allowed angle. "
                        "No image upscaling was used. Review Prepared cell for the chosen tiling and resource estimates.")
                    diagnosis = f"Orientation {angle_index + 1} ({angle:g} deg)\n" + square_pixel_diagnosis_text(search)
                    meta.setdefault("search_diagnostics", []).append(diagnosis)
                    report(diagnosis, angle_index / len(angles))
            if angle_index == 0:
                meta["preview"] = repeat_preview if compact_preview else preview_atoms(slab, preview_source(meta["spec"]))
                meta["preview_repeat"] = repeat_preview
                meta["preview_angle_deg"] = float(angle)
                meta["preview_preflight"] = details
            if details["affine_adjustment_percent"] > AFFINE_NUMERICAL_TOLERANCE_PERCENT:
                meta["warnings"].append(f"Applied affine adjustment: {details['affine_adjustment_percent']:.4g}%. Indexing uses the transformed reference cell.")
            nconfigs = details["configurations"]
            if details["disordered"]:
                meta["occupancy_summary"] = (
                    "Mixed or partial site occupancies detected. Multislice automatically samples elements/vacancies "
                    f"and averages {nconfigs} configuration(s) per orientation"
                    + (", including thermal displacements." if spec.thermal else ".")
                    + " Increase Configurations to check convergence.")
            elif spec.thermal:
                meta["occupancy_summary"] = f"Fully occupied ordered sites. Multislice averages {nconfigs} thermal configuration(s) per orientation."
            else:
                meta["occupancy_summary"] = "Fully occupied ordered sites; thermal displacements off. Multislice runs once per orientation."
            if prepare_only:
                break
            if inspect_series:
                geometry_index = len(meta["specimen_geometries"])
                meta["specimen_geometries"].append(dict(preview=repeat_preview, preflight=details,
                                                        repeat_xy=details["repeat_xy"]))
            slices = tuple(plan["sizes"])
            selected = tuple(plan["exits"])
            algorithm = FourierMultislice(order="exact" if spec.propagator == "exact" else 1)
            # Exit indices -1 and n-1 mean the entrance and the exit of slice n.
            stored_frames = len(selected) * (len(angles) if spec.experiment == "rotation" else 1)
            output_bytes = math.prod(details["detector_grid_estimate"]) * 8 * stored_frames
            working_bytes, _ = multislice_memory_bytes(spec, details["grid"], details["detector_grid_estimate"], resources)
            if working_bytes + 2 * output_bytes > resources.memory_bytes:
                raise ValueError(f"Estimated multislice workspace plus detector output "
                                 f"{(working_bytes + 2 * output_bytes) / 1024**2:.0f} MB exceeds the "
                                 f"{resources.memory_mb} MB budget. Increase XY sampling for a coarser grid, "
                                 "decrease Repeat x/y, CPU workers or series points, or raise Memory budget "
                                 "only if sufficient RAM is available.")
            total = None
            atom_counts = []
            ids = spec.configuration_indices if spec.configuration_indices is not None else range(nconfigs)
            for ordinal, ci in enumerate(ids):
                report(f"Multislice: orientation {angle_index+1}/{len(angles)}, configuration {ordinal+1}/{nconfigs}"
                       + (f" (global ID {ci+1}/{spec.configurations})" if spec.configuration_indices is not None else ""),
                       (angle_index + ordinal/nconfigs) / len(angles))
                chemical_seed, thermal_seed = configuration_seeds(spec.seed, ci)
                config = sampled_atoms(slab, populations, np.random.default_rng(chemical_seed)) if details["disordered"] else slab
                atom_counts.append(len(config))
                ensemble = (abtem.FrozenPhonons(config, num_configs=1, sigmas=sigmas_for(spec, config), seed=thermal_seed)
                            if spec.thermal else config)
                potential = abtem.Potential(ensemble, gpts=tuple(plan["grid"]), slice_thickness=slices,
                                            parametrization=spec.parametrization, projection=spec.projection, exit_planes=selected)
                if (tuple(potential.gpts) != tuple(plan["grid"]) or len(potential) != len(slices)
                        or tuple(potential.exit_planes) != selected
                        or not np.allclose(potential.exit_thicknesses, plan["depths"], atol=1e-7, rtol=1e-10)):
                    raise ValueError("abTEM grid or measurement depths disagree with the prepared specimen.")
                wave = abtem.PlaneWave(energy=spec.voltage_kv * 1000)
                if spec.experiment == "precession":
                    wave.tilt = (spec.precession_mrad * np.cos(np.deg2rad(angle)), spec.precession_mrad * np.sin(np.deg2rad(angle)))
                # abTEM 1.1 defaults to building the entire potential on CPU.
                # Stream slices so the workspace stays independent of slab depth.
                exit_wave = wave.multislice(potential, algorithm=algorithm, potential_chunk_size=1)
                if spec.experiment == "single" or spec.control:
                    exit_wave = exit_wave.compute()
                    psi = exit_wave.array.reshape(observation.wave_shape(spec, details["grid"]))
                    ratios = [float(np.mean(np.abs(plane)**2, dtype=np.float64))
                              for plane in (psi if spec.control else [psi])]
                    meta.setdefault("exit_intensity", []).append(ratios if spec.control else ratios[0])
                    for depth, ratio in zip(plan["depths"], ratios):
                        report(f"Configuration {ci+1} at {depth/10:g} nm: full exit / incident intensity = {ratio:.7g}", ordinal/nconfigs)
                        if ratio < .95 or ratio > 1.0001:
                            meta["warnings"].append("Check full-wave intensity balance and sampling convergence.")
                    if spec.extended:
                        observation.observe(spec, details, psi, arrays, nconfigs)
                        if spec.wave_storage != "off":
                            info = observation.save_wave(wave_folder, psi, spec, details, ci)
                            meta.setdefault("waves", []).append(info)
                        del psi, exit_wave
                        continue
                    del psi
                measurement = exit_wave.diffraction_patterns(max_angle=spec.max_angle_mrad).reduce_ensemble().compute()
                del exit_wave
                if total is None:
                    total = measurement.copy()
                    total.array[:] = measurement.array / nconfigs
                else:
                    total.array[:] += measurement.array / nconfigs
            meta.setdefault("configuration_atom_counts", []).append(atom_counts)
            if spec.extended:
                observation.index_patterns(spec, meta, arrays)
            else:
                xy = total.coordinates
                patterns = total.array.reshape((-1, len(xy[0]), len(xy[1])))
                actual_t = list(potential.exit_thicknesses)
                if len(actual_t) != len(patterns):
                    raise ValueError("Unexpected abTEM thickness-axis shape.")
                indexed = total.index_diffraction_spots(reference_cell, centering="P", energy=spec.voltage_kv * 1000).compute()
                intensities = indexed.array.reshape((len(patterns), -1))
                coords = np.asarray(indexed.positions).reshape((-1, len(indexed.miller_indices), 3))
                for ti, thickness in enumerate(actual_t):
                    frame = len(meta["frames"])
                    if inspect_series:
                        meta["specimen_frames"].append(dict(geometry=geometry_index, thickness_nm=float(thickness / 10),
                            angle_deg=float(angle), result_frame=0 if spec.experiment == "precession" else frame))
                    if spec.experiment == "precession":
                        contribution = np.asarray(patterns[ti], dtype=float) / len(angles)
                        if "pixels_0" in arrays:
                            arrays["pixels_0"] += contribution
                        else:
                            arrays["pixels_0"] = contribution
                            arrays["qx_0"], arrays["qy_0"] = np.asarray(xy[0]) * 10, np.asarray(xy[1]) * 10
                    else:
                        arrays[f"pixels_{frame}"] = np.asarray(patterns[ti])
                        arrays[f"qx_{frame}"] = np.asarray(xy[0]) * 10
                        arrays[f"qy_{frame}"] = np.asarray(xy[1]) * 10
                    records.append((indexed.miller_indices, intensities[ti], coords[min(ti, len(coords)-1)]))
                    meta["frames"].append({"thickness_nm": float(thickness / 10), "angle_deg": float(angle)})
            if angle_index == 0 and include_potential:
                # Stream the static projection instead of materializing a full 3D potential.
                preview_config = sampled_atoms(slab, populations, np.random.default_rng(configuration_seeds(spec.seed, 0)[0])) if details["disordered"] else slab
                pp = abtem.Potential(preview_config, gpts=tuple(plan["grid"]),
                                     slice_thickness=slices, parametrization=spec.parametrization, projection=spec.projection)
                projected = np.zeros(pp.gpts, dtype=float)
                for potential_slice in pp.generate_slices():
                    projected += np.asarray(potential_slice.array).sum(axis=-3)
                arrays["potential"] = projected
                meta["potential_extent_nm"] = (slab.cell.lengths()[:2] / 10).tolist()
                meta["potential_description"] = "Static projected potential of the first chemical configuration" if details["disordered"] else "Static projected potential"
    if records:
        keys = sorted({tuple(int(x) for x in row) for hkl, _i, _p in records for row in hkl})
        lookup = {hkl: i for i, hkl in enumerate(keys)}
        intensities = np.zeros((len(records), len(keys)))
        positions = np.zeros((len(records), len(keys), 3))
        for frame, (hkl, values, coords) in enumerate(records):
            reciprocal = np.linalg.inv(atoms.cell.array).T
            if spec.experiment == "rotation":
                reciprocal = reciprocal @ Rotation.from_euler(spec.rotation_axis, meta["frames"][frame]["angle_deg"], degrees=True).as_matrix().T
            positions[frame] = np.asarray(keys) @ reciprocal * 10
            for row, intensity, position in zip(hkl, values, coords):
                idx = lookup[tuple(int(x) for x in row)]
                intensities[frame, idx], positions[frame, idx] = float(intensity), position * 10
        arrays.update(hkl=np.array(keys, dtype=int), intensities=intensities, positions=positions)
        if spec.experiment == "precession":
            arrays["intensities"] = intensities.mean(axis=0, keepdims=True)
            arrays["positions"] = (np.asarray(keys) @ np.linalg.inv(atoms.cell.array).T * 10)[None]
            depth = meta["preflight"]["slab_cell_nm"][2][2] if spec.method == "multislice" else spec.thickness_nm
            meta["frames"] = [{"thickness_nm": depth, "angle_deg": 0.}]
        if not all(np.isfinite(a).all() for a in arrays.values()):
            raise ValueError("Calculation produced nonfinite values; review numerical settings.")
    meta["elapsed_seconds"] = round(time.monotonic() - start, 3)
    meta["warnings"] = list(dict.fromkeys(meta["warnings"]))
    meta["prepared_only"] = prepare_only
    return meta, arrays


def project_bytes(spec: SimulationSpec, result: tuple[dict, dict] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("experiment.json", json.dumps({"format": PROJECT_FORMAT, "version": 1, "spec": asdict(spec)}, allow_nan=False))
        if result:
            meta, arrays = result
            archive.writestr("result.json", json.dumps(meta, allow_nan=False))
            binary = io.BytesIO()
            np.savez_compressed(binary, **arrays)
            archive.writestr("arrays.npz", binary.getvalue())
    return out.getvalue()


def scientific_versions():
    from importlib.metadata import version
    return {name: version(name) for name in ("abtem", "ase", "numpy", "scipy")}


def frozen_job_spec(spec: SimulationSpec, prepared=()) -> SimulationSpec:
    """Freeze the actual grid, slice widths and measurements for every orientation."""
    spec = SimulationSpec.from_dict(asdict(spec))
    if spec.method != "multislice" or spec.numerical_plan is not None:
        return spec
    angles = (np.linspace(spec.series_start, spec.series_stop, spec.series_count)
              if spec.experiment == "rotation" else np.array([0.]))
    found = {}
    for meta in prepared:
        if not meta or {"control": None, **meta.get("spec", {})} != asdict(spec):
            continue
        def remember(angle, details):
            index = int(np.argmin(abs(angles - angle)))
            if abs(angles[index] - angle) < 1e-8 and "numerics" in details:
                found[index] = details
        remember(meta.get("preview_angle_deg", 0.), meta.get("preview_preflight", meta.get("preflight", {})))
        for frame in meta.get("specimen_frames", []):
            geometry = meta["specimen_geometries"][frame["geometry"]]
            remember(frame["angle_deg"], geometry.get("preflight", {}))
    if len(found) < len(angles):
        from scipy.spatial.transform import Rotation
        atoms, _ = base_atoms(spec)
        for index, angle in enumerate(angles):
            if index in found:
                continue
            oriented = atoms.copy()
            if spec.experiment == "rotation":
                r = Rotation.from_euler(spec.rotation_axis, angle, degrees=True).as_matrix()
                oriented.positions[:] = oriented.positions @ r.T
                oriented.cell[:] = oriented.cell.array @ r.T
            try:
                _, _, _, found[index] = plan_multislice(spec, oriented, orientation_index=index)
            except ValueError as exc:
                raise ValueError(f"Cannot lock geometry for orientation {index+1} ({angle:g} deg): {exc}") from exc
    spec.numerical_plan = [found[i]["numerics"] for i in range(len(angles))]
    spec.repeat_plan = [p["repeat_xy"] for p in spec.numerical_plan]
    spec.repeat_x, spec.repeat_y = spec.repeat_plan[0]
    spec.auto_square_pixels = False
    if spec.stack:
        spec.stack["plan"] = found[0]["stack_plan"]
    spec.validate()
    return spec


def job_bytes(spec: SimulationSpec, name: str = "", *, prepared=()) -> bytes:
    versions = scientific_versions()
    if versions["abtem"] != numerics.ENGINE:
        raise ValueError(f"Export requires abTEM {numerics.ENGINE}.")
    spec = frozen_job_spec(spec, prepared)
    job = dict(format=JOB_FORMAT, version=5, name=name or spec.source.get("name", "saed"),
               versions=versions, spec=asdict(spec))
    return (json.dumps(job, indent=2, allow_nan=False) + "\n").encode("utf-8")


def read_job(data: bytes) -> tuple[str, SimulationSpec]:
    if len(data) > MAX_PROJECT_BYTES:
        raise ValueError("Job file exceeds the import limit.")
    info = json.loads(data)
    if (not isinstance(info, dict) or info.get("format") != JOB_FORMAT or info.get("version") != 5
            or not isinstance(info.get("spec"), dict)):
        raise ValueError("Unsupported or legacy SAED job. Use its original CrysDiS and abTEM environment "
                         "or re-export the experiment with the current solver.")
    name = info.get("name", "saed")
    if not isinstance(name, str) or not name.strip() or len(name) > 500:
        raise ValueError("Job name must contain 1 to 500 characters.")
    versions = scientific_versions()
    if info.get("versions") != versions or versions["abtem"] != numerics.ENGINE:
        raise ValueError(f"Job requires matching scientific libraries: {info.get('versions')}. Installed: {versions}.")
    spec = SimulationSpec.from_dict(info["spec"])
    if spec.method == "multislice" and (spec.numerical_plan is None or not spec.repeat_plan
            or (spec.stack and not spec.stack.get("plan"))
            or [p["repeat_xy"] for p in spec.numerical_plan] != spec.repeat_plan):
        raise ValueError("Multislice jobs require fixed geometry, grid, slices and exit planes. Export again.")
    return name, spec


def configuration_job_groups(spec: SimulationSpec, groups=1, *, group_sizes=None, prepared=()) -> list[SimulationSpec]:
    """Resolve tiling once, then partition global IDs without changing the master seed."""
    spec = SimulationSpec.from_dict(asdict(spec))
    ids = spec.configuration_indices or list(range(spec.configurations))
    if group_sizes is not None:
        if (not isinstance(group_sizes, list) or not group_sizes
                or any(type(size) is not int or size < 1 for size in group_sizes)):
            raise ValueError("Configurations per group must be positive whole numbers, for example 12, 3, 1.")
        if sum(group_sizes) != len(ids):
            raise ValueError(f"Configurations per group must add up to {len(ids)} available configurations "
                             f"(received {sum(group_sizes)}).")
        parts = np.split(ids, np.cumsum(group_sizes)[:-1])
    else:
        if type(groups) is not int or not 1 <= groups <= len(ids):
            raise ValueError(f"Job groups must be between 1 and {len(ids)}.")
        parts = np.array_split(ids, groups)
    spec = frozen_job_spec(spec, prepared)
    if spec.repeat_plan is None and spec.method == "multislice":
        count = spec.series_count if spec.experiment == "rotation" else 1
        spec.repeat_plan = [[spec.repeat_x, spec.repeat_y] for _ in range(count)]
    jobs = []
    for part in parts:
        values = asdict(spec)
        values["configuration_indices"] = part.tolist()
        jobs.append(SimulationSpec.from_dict(values))
    return jobs


def project_settings(values):
    """Show historical controls without modifying the recorded result settings."""
    if "grid_mode" not in values:
        values = dict(values, grid_mode="plain", propagator="fresnel", bloch_equation="conventional")
    return SimulationSpec.from_dict(values)


def read_project(data: bytes, *, max_bytes=MAX_PROJECT_BYTES) -> tuple[SimulationSpec, tuple[dict, dict] | None]:
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("Project import limit must be a positive byte count.")
    if len(data) > max_bytes:
        raise ValueError(f"Project exceeds the {max_bytes / 1024**2:g} MB import limit. Free memory or use a machine with more available RAM.")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        expanded = sum(i.file_size for i in archive.infolist())
        if expanded > max_bytes:
            raise ValueError(f"Expanded project exceeds the {max_bytes / 1024**2:g} MB import limit. "
                             "Free memory or use a machine with more available RAM.")
        info = json.loads(archive.read("experiment.json"))
        if info.get("format") != PROJECT_FORMAT or info.get("version") != 1:
            raise ValueError("Unsupported SAED project version.")
        spec = project_settings(info["spec"])
        result = None
        if "result.json" in archive.namelist() and "arrays.npz" in archive.namelist():
            meta = json.loads(archive.read("result.json"))
            binary = archive.read("arrays.npz")
            with zipfile.ZipFile(io.BytesIO(binary)) as inner:
                if (len(inner.infolist()) > 3 * MAX_FRAMES + 10
                        or expanded - len(binary) + sum(i.file_size for i in inner.infolist()) > max_bytes):
                    raise ValueError(f"Expanded numerical arrays exceed the {max_bytes / 1024**2:g} MB import limit. "
                                     "Free memory or use a machine with more available RAM.")
                # Check declared array shapes before NumPy allocates from untrusted headers.
                for entry in inner.infolist():
                    with inner.open(entry) as stream:
                        version = np.lib.format.read_magic(stream)
                        if version == (1, 0):
                            shape, _order, dtype = np.lib.format.read_array_header_1_0(stream)
                        elif version == (2, 0):
                            shape, _order, dtype = np.lib.format.read_array_header_2_0(stream)
                        else:
                            raise ValueError("Unsupported numerical array format.")
                        size = math.prod(shape) * dtype.itemsize
                        if dtype.kind not in "fiu" or size > entry.file_size - stream.tell() or size > max_bytes:
                            raise ValueError("Invalid numerical array header.")
            with np.load(io.BytesIO(binary), allow_pickle=False) as loaded:
                arrays = {name: loaded[name] for name in loaded.files}
            validate_result(meta, arrays)
            result = meta, arrays
    return spec, result


def validate_result(meta, arrays):
    spec = SimulationSpec.from_dict(meta["spec"])
    n = len(meta.get("frames", []))
    if not 1 <= n <= MAX_FRAMES:
        raise ValueError("Invalid result frame count.")
    hkl = arrays.get("hkl", np.empty(0))
    if hkl.ndim != 2 or hkl.shape[1] != 3 or not 1 <= len(hkl) <= 100000 or hkl.dtype.kind not in "iu":
        raise ValueError("Invalid reflection indices.")
    if arrays.get("intensities", np.empty(0)).shape != (n, len(hkl)) or arrays.get("positions", np.empty(0)).shape != (n, len(hkl), 3):
        raise ValueError("Invalid diffraction result dimensions.")
    if spec.stack or "grain_ids" in arrays:
        ids = arrays.get("grain_ids", np.empty(0))
        if (not spec.stack or ids.shape != (len(hkl),) or ids.dtype.kind not in "iu" or ids.min() < 0
                or ids.max() >= len(spec.stack["grains"])):
            raise ValueError("Invalid reflection reference indices.")
    if spec.extended:
        fields = max(1, len(spec.apertures))
        if n != fields * (2 if spec.control else 1) or any(f"pixels_{i}" not in arrays for i in range(n)):
            raise ValueError("Missing selected-area detector data.")
        if spec.control:
            ratios = np.asarray(meta.get("exit_intensity"), float)
            if (ratios.shape != (meta["preflight"]["configurations"], 2) or not np.isfinite(ratios).all()
                    or meta["preflight"]["grid"] != spec.control["grid"]):
                raise ValueError("Invalid matched control grid or exit-wave diagnostics.")
            for i, frame in enumerate(meta["frames"]):
                expected = spec.series_start if i < fields else spec.series_stop
                if not math.isclose(frame["thickness_nm"], expected, abs_tol=1e-8):
                    raise ValueError("Matched control depths disagree with the saved layer and stack.")
        details = meta["preflight"]
        grid = details["grid"]
        references = np.asarray(details["references"], float)
        grains = len(spec.stack["grains"]) if spec.stack else 1
        if (len(grid) != 2 or any(type(v) is not int or not 1 <= v <= MAX_MULTISLICE_GRID for v in grid)
                or references.shape != (grains, 3, 3) or not np.isfinite(references).all()
                or np.any(np.linalg.det(references) <= 0)):
            raise ValueError("Invalid observation grid or reference cell.")
        if spec.wave_storage != "off":
            from CrysDiS_observation import signature
            waves = meta.get("waves", [])
            if type(details["configurations"]) is not int or not 1 <= details["configurations"] <= MAX_CONFIGURATIONS:
                raise ValueError("Invalid exit-wave configuration count.")
            expected_ids = spec.configuration_indices or list(range(details["configurations"]))
            identity = signature(spec, details)
            if (not 1 <= len(waves) <= MAX_CONFIGURATIONS or [w["index"] for w in waves] != expected_ids
                    or any(w["experiment"] != identity for w in waves)):
                raise ValueError("Exit-wave manifest does not match the saved experiment.")
    for a in arrays.values():
        if a.dtype.kind not in "fiu" or not np.isfinite(a).all():
            raise ValueError("Numerical results must contain finite numeric arrays.")
    source = preview_source(meta["spec"])
    validate_preview(meta.get("preview", {}), source)
    if "preview_repeat" in meta:
        validate_preview(meta["preview_repeat"], source)
    geometries, frames = meta.get("specimen_geometries"), meta.get("specimen_frames")
    if geometries is not None or frames is not None:
        precession = meta["spec"]["experiment"] == "precession"
        expected = meta["spec"]["precession_steps"] if precession else n
        if not isinstance(geometries, list) or not 1 <= len(geometries) <= expected or not isinstance(frames, list) or len(frames) != expected:
            raise ValueError("Invalid specimen series dimensions.")
        for geometry in geometries:
            validate_preview(geometry["preview"], source)
            cell = np.asarray(geometry["preview"]["cell_nm"])
            if np.linalg.det(cell) <= 0:
                raise ValueError("Invalid specimen series cell.")
            if meta["method"] == "multislice":
                repeats = geometry.get("repeat_xy", [])
                repeat_limit = (MAX_AUTO_REPEATS if meta["spec"].get("auto_square_pixels", False)
                                or meta["spec"].get("repeat_plan") is not None else MAX_MANUAL_REPEATS)
                if (len(repeats) != 2 or any(type(r) is not int or not 1 <= r <= repeat_limit for r in repeats)
                        or "source_indices" not in geometry["preview"]
                        or not np.allclose(cell, np.diag(np.diag(cell))) or np.any(np.diag(cell) <= 0)):
                    raise ValueError("Invalid specimen repeat geometry.")
        for i, frame in enumerate(frames):
            gi, ri = frame.get("geometry"), frame.get("result_frame")
            if type(gi) is not int or not 0 <= gi < len(geometries) or ri != (0 if precession else i):
                raise ValueError("Invalid specimen frame mapping.")
            t, angle = frame["thickness_nm"], frame["angle_deg"]
            if not np.isfinite([t, angle]).all() or not 0 <= t <= 1000 + 1e-7:
                raise ValueError("Invalid specimen frame coordinates.")
            if not precession and (t != meta["frames"][i]["thickness_nm"] or angle != meta["frames"][i]["angle_deg"]):
                raise ValueError("Specimen and diffraction frames do not match.")
            geometry = geometries[gi]
            if meta["method"] == "multislice":
                preview = geometry["preview"]
                count = len(preview["symbols"]) * math.prod(geometry["repeat_xy"]) * max(1, math.ceil((t - 1e-8) / preview["cell_nm"][2][2]))
                if count > MAX_ATOMS:
                    raise ValueError("Saved specimen geometry exceeds the atom limit.")
                details = geometry["preflight"]
                full_t = details["slab_cell_nm"][2][2]
                if not np.isfinite(full_t) or full_t <= 0 or t > full_t + 1e-7:
                    raise ValueError("Invalid prepared specimen thickness.")
    if "potential" in arrays and arrays["potential"].ndim != 2:
        raise ValueError("Invalid potential projection.")
    for i in range(n):
        if not np.isfinite([meta["frames"][i]["thickness_nm"], meta["frames"][i]["angle_deg"]]).all():
            raise ValueError("Invalid result frame coordinates.")
        if f"pixels_{i}" in arrays:
            if arrays[f"pixels_{i}"].shape != (len(arrays[f"qx_{i}"]), len(arrays[f"qy_{i}"])):
                raise ValueError("Pixel coordinates do not match the diffraction image.")


def validate_preview(preview, source):
    points = np.asarray(preview.get("positions_nm"), dtype=float)
    if points.ndim != 2 or points.shape[1] != 3 or not 1 <= len(points) <= MAX_ATOMS or not np.isfinite(points).all():
        raise ValueError("Invalid specimen preview.")
    colors = preview.get("colors", [])
    if len(colors) != len(points) or any(not isinstance(c, str) or len(c) != 7 or not c.startswith("#") or any(v not in "0123456789abcdefABCDEF" for v in c[1:]) for c in colors):
        raise ValueError("Invalid specimen preview colors.")
    if "source_indices" in preview:
        indices = np.asarray(preview["source_indices"])
        if (indices.shape != (len(points),) or indices.dtype.kind not in "iu" or np.any(indices < 0)
                or np.any(indices >= len(source["sites"]))):
            raise ValueError("Invalid specimen preview source indices.")
    if len(preview.get("symbols", [])) != len(points):
        raise ValueError("Invalid specimen preview symbols.")
    if "disordered" in preview:
        counts = preview.get("element_counts")
        expected = preview.get("expected_atom_count")
        if (not isinstance(preview["disordered"], bool) or not isinstance(counts, dict)
                or not isinstance(expected, (int, float)) or not math.isfinite(expected) or expected < 0
                or any(not isinstance(n, (int, float)) or not math.isfinite(n) or n < 0 for n in counts.values())
                or not math.isclose(sum(counts.values()), expected, rel_tol=1e-8, abs_tol=1e-8)):
            raise ValueError("Invalid occupancy-weighted specimen counts.")
    cell = np.asarray(preview.get("cell_nm"), dtype=float)
    if cell.shape != (3, 3) or not np.isfinite(cell).all():
        raise ValueError("Invalid preview cell.")


def layer_labels(stack):
    """Map stored reference IDs to physical layers, including shared legacy references."""
    if not stack:
        return []
    labels = [[] for _ in stack["grains"]]
    for index, layer in enumerate(stack["layers"], 1):
        labels[layer["grain"]].append(f"L{index}")
    return ["/".join(group) for group in labels]


def reflection_csv(meta, arrays) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    labels = layer_labels(meta.get("spec", {}).get("stack"))
    extra = (["layer"] if "grain_ids" in arrays else []) + (["area"] if meta.get("spec", {}).get("apertures") else [])
    writer.writerow(["frame", "thickness_nm", "angle_deg", "h", "k", "l", "qx_nm^-1", "qy_nm^-1", "qz_nm^-1", "intensity", *extra])
    for i, frame in enumerate(meta["frames"]):
        for j, (hkl, position, intensity) in enumerate(zip(arrays["hkl"], arrays["positions"][i], arrays["intensities"][i])):
            columns = ([labels[arrays["grain_ids"][j]]] if "layer" in extra else []) + ([i+1] if "area" in extra else [])
            writer.writerow([i+1, frame["thickness_nm"], frame["angle_deg"], *hkl, *position, f"{intensity:.12g}", *columns])
    return out.getvalue().encode()


def write_json(path: Path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
    os.replace(temp, path)


def autosave_project(folder: Path, destination: Path, spec: SimulationSpec) -> None:
    """Package completed worker files without duplicating the numerical arrays in RAM."""
    if destination.exists():
        raise FileExistsError(f"Autosave will not replace an existing file: {destination}")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".crysdis-", suffix=".partial", delete=False) as output:
            temporary = Path(output.name)
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                archive.writestr("experiment.json", json.dumps(
                    {"format": PROJECT_FORMAT, "version": 1, "spec": asdict(spec)}, allow_nan=False))
                archive.write(folder / "result.json", "result.json")
                archive.write(folder / "arrays.npz", "arrays.npz", compress_type=zipfile.ZIP_STORED)
            output.flush()
            os.fsync(output.fileno())
        if destination.exists():
            raise FileExistsError(f"Autosave will not replace an existing file: {destination}")
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def worker_main(folder: str | Path) -> None:
    folder = Path(folder)
    def report(stage, progress=0.):
        write_json(folder / "status.json", {"state": "running", "stage": stage, "progress": float(progress)})
        if "Square-pixel search diagnosis:" in stage or "exit / incident" in stage or "Final FFT" in stage:
            print(stage, flush=True)
    try:
        request = json.loads((folder / "request.json").read_text())
        report("Loading abTEM")
        spec = SimulationSpec.from_dict(request["spec"])
        meta, arrays = simulate(spec, report, request.get("prepare_only", False), wave_folder=request.get("wave_folder"))
        np.savez_compressed(folder / "arrays.npz", **arrays)
        write_json(folder / "result.json", meta)
        status = {"state": "complete", "stage": "Complete", "progress": 1.}
        if request.get("autosave_path") and not meta["prepared_only"]:
            report("Saving result project", 1.)
            try:
                destination = Path(request["autosave_path"])
                autosave_project(folder, destination, spec)
                status["autosave"] = {"state": "saved", "path": str(destination)}
            except Exception as exc:
                status["autosave"] = {"state": "error", "message": str(exc)}
        write_json(folder / "status.json", status)
    except Exception as exc:
        (folder / "traceback.txt").write_text(traceback.format_exc())
        write_json(folder / "status.json", {"state": "error", "stage": str(exc), "progress": 0.})


if __name__ == "__main__":
    worker_main(sys.argv[1])
