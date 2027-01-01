"""Resolve numerical geometry from the static reference sites, before disorder."""
import math
import numpy as np

ENGINE = "1.1.0"
MODES = {"uniform": "Uniform", "planes": "Plane-aware", "fixed": "Fixed slice thickness"}
MAX_SLICES = 20000


def validate_plan(plan):
    if (not isinstance(plan, dict) or set(plan) != {"grid", "sizes", "exits", "depths", "cell",
                                                  "repeat_xy", "sampling", "reference", "oriented"}):
        raise ValueError("Incomplete numerical plan.")
    for key in ("grid", "repeat_xy"):
        values = plan[key]
        if not isinstance(values, list) or len(values) != 2 or any(type(n) is not int or n < 1 for n in values):
            raise ValueError(f"Invalid locked {key}.")
    sizes, exits = plan["sizes"], plan["exits"]
    if (not isinstance(sizes, list) or not 1 <= len(sizes) <= MAX_SLICES or
            any(type(t) not in (float, int) or not 0 < t <= 10.00000001 for t in sizes) or
            not isinstance(exits, list) or not exits or any(type(i) is not int for i in exits) or
            exits != sorted(set(exits)) or exits[0] < -1 or exits[-1] != len(sizes)-1):
        raise ValueError("Invalid locked slices or exit indices.")
    for key, shape in (("cell", (3, 3)), ("oriented", (3, 3)), ("reference", (3, 3)),
                       ("sampling", (2,)), ("depths", (len(exits),))):
        if key == "reference" and plan[key] is None:
            continue
        a = np.asarray(plan[key])
        if a.shape != shape or a.dtype.kind not in "fiu" or not np.isfinite(a).all():
            raise ValueError(f"Invalid locked {key}.")
    if not np.allclose(np.r_[0., np.cumsum(sizes)][np.array(exits)+1], plan["depths"], rtol=1e-11, atol=1e-8):
        raise ValueError("Locked exit depths disagree with the slices.")


def depth_for(nm, step, mode):
    requested = 10 * nm
    if mode == "fixed":
        return max(1, math.floor(requested / step + .5 + 1e-10)) * step
    return requested


def grid_for(positions, lengths, repeats, spec):
    """Repeat the two coordinate projections, not the full 3D specimen."""
    extent = np.asarray(lengths[:2]) * repeats
    plain = np.ceil(extent / spec.sampling_angstrom - 1e-10).astype(int).clip(min=1)
    if spec.grid_mode == "plain" or max(plain) > spec.max_grid_points:
        return plain
    from abtem.slicing import commensurate_gpts
    axes = [(np.unique(np.round(positions[:, i], 10))[:, None]
             + lengths[i] * np.arange(n)).ravel() for i, n in enumerate(repeats)]
    # commensurate_gpts considers each axis independently. Duplicates are harmless.
    size = max(map(len, axes))
    xy = np.column_stack([np.resize(axis, size) for axis in axes])
    return np.array(commensurate_gpts(tuple(extent), xy, spec.sampling_angstrom), dtype=int)


def layer_schedule(z, nm, step, mode):
    """Coordinates are relative to this layer's entrance, after grain translation."""
    depth = depth_for(nm, step, mode)
    count = max(1, math.ceil(depth / step - 1e-10))
    if count > MAX_SLICES:
        raise ValueError("Requested layer exceeds 20000 slices.")
    z = np.unique(np.round(z, 10))
    z = z[(z >= -1e-7) & (z < depth - 1e-7)].clip(min=0)
    if not len(z):
        raise ValueError("Layer contains no sites. Check thickness and translation.")
    if mode == "planes":
        from ase import Atoms
        from abtem.slicing import commensurate_slice_thickness
        planes = Atoms(positions=np.column_stack((np.zeros((len(z), 2)), z)),
                       cell=[1, 1, depth], pbc=True)
        sizes = list(commensurate_slice_thickness(planes, step))
    else:
        sizes = [step if mode == "fixed" else depth / count] * count
    if (not sizes or len(sizes) > MAX_SLICES or min(sizes) <= 0 or max(sizes) > step + 1e-8
            or not math.isclose(math.fsum(sizes), depth, abs_tol=1e-7)):
        raise ValueError("Invalid slice schedule. Check plane positions or select Uniform.")
    # Symmetry expansion of rounded CIF coordinates can split one plane by
    # several millionths of an angstrom. Do not report a zero plane spacing.
    heights = z[np.r_[True, np.diff(z) > 1e-5]]
    gaps = np.diff(heights)
    info = dict(mode=mode, requested_nm=nm, actual_nm=depth / 10, step=step,
                count=len(sizes), minimum=min(sizes), maximum=max(sizes), planes=len(heights),
                spacings=np.unique(np.round(gaps, 5))[:32].tolist())
    return sizes, info


def single_schedule(atoms, depth, spec):
    # Only one lateral repeat is needed, even for large simulation boxes.
    if depth / spec.slice_angstrom > MAX_SLICES + 1e-10:
        raise ValueError("Specimen exceeds 20000 slices.")
    period = atoms.cell[2, 2]
    heights = np.unique(np.round(atoms.positions[:, 2], 10))
    heights = (heights[:, None] + period * np.arange(math.ceil(depth / period))).ravel()
    if spec.control:
        # Never redistribute the original layer's slices to fit the longer slab.
        prefix = spec.control["prefix"]
        start = math.fsum(prefix)
        extra = depth - start
        step = spec.slice_angstrom
        planes = heights[(heights >= start - 1e-7) & (heights < depth - 1e-7)] - start
        if spec.slice_mode == "planes" and len(planes):
            tail, _ = layer_schedule(planes, extra / 10, step, "planes")
        elif spec.slice_mode == "fixed":
            # The other layers may not be integer multiples of this phase's step.
            tail = [step] * int(extra / step)
            remainder = extra - math.fsum(tail)
            if remainder > 1e-8:
                tail.append(remainder)
        else:
            count = max(1, math.ceil(extra / step - 1e-10))
            tail = [extra / count] * count
        sizes = prefix + tail
        return sizes, dict(mode=spec.slice_mode, requested_nm=spec.series_stop, actual_nm=depth/10,
                           count=len(sizes), minimum=min(sizes), maximum=max(sizes), step=step)
    nm = spec.series_stop if spec.experiment == "thickness" else spec.thickness_nm
    return layer_schedule(heights, nm, spec.slice_angstrom, spec.slice_mode)


def resolve(spec, details, sizes, layers, orientation=0):
    if len(sizes) > MAX_SLICES:
        raise ValueError("Specimen exceeds 20000 slices.")
    boundaries = np.r_[0., np.cumsum(sizes)]
    depth = details["slab_cell_nm"][2][2] * 10
    if not np.isclose(depth, boundaries[-1], rtol=1e-10, atol=1e-7):
        raise ValueError("Slice depths do not span the specimen.")
    # abTEM indexes the entrance as -1. Use physical depths, not a mean step.
    exits = [len(sizes)-1]
    if spec.experiment == "thickness":
        targets = np.linspace(spec.series_start, spec.series_stop, spec.series_count) * 10
        # The stop target defines the resolved physical slab. A fixed width
        # can round very short slabs up by more than half a slice.
        exits = sorted({int(np.argmin(abs(boundaries - t))) - 1 for t in targets[:-1]} | {len(sizes)-1})
    grid = details["grid"]
    sampling = (np.diag(details["slab_cell_nm"])[:2] * 10 / grid).tolist()
    plan = dict(grid=grid, sizes=sizes, exits=exits, depths=boundaries[np.array(exits)+1].tolist(),
                cell=details["slab_cell_nm"], repeat_xy=details["repeat_xy"], sampling=sampling,
                reference=details.get("affine_matrix"), oriented=details["oriented_cell_nm"])
    if spec.numerical_plan is not None:
        locked = spec.numerical_plan[orientation if spec.experiment == "rotation" else 0]
        for key, values in plan.items():
            saved = locked.get(key)
            if values is None and saved is None:
                continue
            if (np.shape(saved) != np.shape(values) or
                    not np.allclose(saved, values, atol=1e-9, rtol=1e-11)):
                raise ValueError(f"Prepared {key} differs from the locked geometry. Re-export this job.")
        plan = locked
    details.update(numerics=plan, slices=len(sizes), layer_reports=layers)


def interface_depths_nm(meta):
    reports = meta.get("preflight", {}).get("layer_reports")
    if reports:
        return np.cumsum([r["actual_nm"] for r in reports[:-1]])
    return np.cumsum([layer["nm"] for layer in meta["spec"]["stack"]["layers"][:-1]])


def frame_slices(details, nm):
    if "numerics" in details:
        schedule = details["numerics"]["sizes"]
        return int(np.argmin(abs(np.r_[0., np.cumsum(schedule)] - nm*10)))
    return round(nm / details["slab_cell_nm"][2][2] * details["slices"])
