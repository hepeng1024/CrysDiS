"""Build a laterally periodic, beam-ordered stack from independent crystal frames."""
from dataclasses import asdict, replace
import math

import numpy as np

import CrysDiS_abtem_backend as backend


def grain(source, frame, label, shift=(0., 0., 0.)):
    return dict(source=source, frame=np.asarray(frame).tolist(), label=label, shift=list(shift))


def validate_stack(spec):
    stack = spec.stack
    if not isinstance(stack, dict) or set(stack) - {"grains", "layers", "locked", "plan"}:
        raise ValueError("Invalid vertical stack.")
    grains, layers = stack.get("grains"), stack.get("layers")
    if not isinstance(grains, list) or not 1 <= len(grains) <= 100 or not isinstance(layers, list) or not 1 <= len(layers) <= 500:
        raise ValueError("A stack requires 1-100 grains and 1-500 layers.")
    for g in grains:
        backend.validate_source(g["source"])
        matrix = np.asarray(g["frame"], float)
        shift = np.asarray(g["shift"], float)
        if (matrix.shape != (3, 3) or not np.allclose(matrix.T @ matrix, np.eye(3), atol=1e-9, rtol=0)
                or np.linalg.det(matrix) < 0 or shift.shape != (3,) or not np.all(np.abs(shift) <= 1e5)
                or not isinstance(g["label"], str) or not g["label"].strip()):
            raise ValueError("Each grain needs a name, proper rotation and finite translation in angstroms.")
    if spec.source != grains[0]["source"] or type(stack.get("locked", True)) is not bool:
        raise ValueError("Invalid reference grain or orientation lock.")
    for layer in layers:
        idx = layer["grain"]
        if (type(idx) is not int or not 0 <= idx < len(grains)
                or not .01 <= layer["nm"] <= 1000 or not .05 <= layer.get("slice", spec.slice_angstrom) <= 10):
            raise ValueError("Invalid layer grain, thickness (0.01-1000 nm) or maximum slice thickness (0.05-10 \u00c5).")
    if set(l["grain"] for l in layers) != set(range(len(grains))):
        raise ValueError("Assign every grain to a layer or remove the unused grains.")
    if not math.isclose(sum(l["nm"] for l in layers), spec.thickness_nm, abs_tol=1e-9):
        raise ValueError("Layer thicknesses must sum to the specimen thickness.")


def common_axis(lengths, axis, spec):
    # Try integer ratios against the first crystal. No hidden strain: both
    # this fit and the combined orthogonalization transform must pass.
    tol = spec.max_transform_percent if spec.allow_transform else backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT
    best = math.inf
    for i in range(1, 101):
        multiples = np.maximum(1, np.rint(i * lengths[0] / lengths)).astype(int)
        if max(multiples) > 100:
            break
        sizes = multiples * lengths
        # Minimax relative strain between the shortest and longest periods.
        size = 2 * sizes.min() * sizes.max() / (sizes.min() + sizes.max())
        error = max(abs(size / sizes - 1)) * 100
        best = min(best, error)
        if error <= tol + backend.AFFINE_COMPARISON_EPS_PERCENT:
            return float(size), multiples
    raise ValueError(f"No common {'XY'[axis]} period within 100 repeats per grain. "
                     f"Best mismatch: {best:.5g}%; permitted: {tol:g}%. Check orientation or explicitly authorize strain.")


def interface_gap(left, right, depth, lengths):
    from scipy.spatial import cKDTree
    a = left.positions
    b = right.positions
    # Only atoms near the junction can be closer than 3 angstroms. Wrap X/Y, never Z.
    a = a[a[:, 2] >= depth - 3]
    b = b[b[:, 2] <= depth + 3]
    if not len(a) or not len(b):
        return None
    for points in (a, b):
        # Tiny negative roundoff can give (-eps % L) == L exactly.
        xy = points[:, :2]
        xy %= lengths
        xy[xy >= lengths] = 0.
    tree = cKDTree(a, boxsize=[*lengths, 0])
    gap = float(tree.query(b)[0].min())
    if gap < .5:
        raise ValueError(f"Overlapping sites at depth {depth/10:g} nm ({gap:.4g} \u00c5). Adjust the grain translation or layer thickness.")
    return gap


def layer_slices(layer, default):
    depth = layer["nm"] * 10
    count = max(1, math.ceil(depth / layer.get("slice", default) - 1e-10))
    return count, depth / count


def plan_stack(spec, resources, include_geometry):
    from ase import Atoms
    stack = spec.stack
    bases, cells, transforms, populations = [], [], [], []
    offset = 0
    disordered = False
    for g in stack["grains"]:
        source = g["source"]
        local = replace(spec, source=source, stack=None)
        cell = np.asarray(source["cell_angstrom"]) @ np.asarray(g["frame"])
        try:
            base, affine, groups, mixed = backend.orthogonal_repeat(local, Atoms(cell=cell))
        except ValueError as exc:
            raise ValueError(f"{g['label']}: {exc}") from exc
        base.arrays["source_index"] += offset
        offset += len(source["sites"])
        base.arrays["site_group"] += len(populations)
        populations.extend(groups)
        bases.append(base)
        cells.append(cell)
        transforms.append(affine)
        disordered |= mixed
    lengths = np.array([a.cell.lengths() for a in bases])
    locked = stack.get("plan")
    if locked is None:
        xy, multiples = zip(*(common_axis(lengths[:, i], i, spec) for i in range(2)))
        multiples = np.array(multiples).T
    else:
        # A receiving machine checks the exported match, never searches for a new one.
        xy = np.asarray(locked["cell"][:2], float)
        multiples = np.asarray(locked["multiples"])
        if (spec.auto_square_pixels or xy.shape != (2,) or not np.all(np.isfinite(xy) & (xy > 0))
                or multiples.shape != (len(bases), 2) or multiples.dtype.kind not in "iu"
                or not np.all((multiples >= 1) & (multiples <= 100))):
            raise ValueError("Invalid locked geometry for vertical stack.")
    references, adjustments = [], []
    for i, (cell, affine) in enumerate(zip(cells, transforms)):
        full = affine @ np.diag([*(xy / (multiples[i] * lengths[i, :2])), 1.])
        change = float(np.max(abs(full - np.eye(3))) * 100)
        limit = spec.max_transform_percent if spec.allow_transform else backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT
        if change > limit + backend.AFFINE_COMPARISON_EPS_PERCENT:
            raise ValueError(f"Grain {i+1} combined affine adjustment {change:.5g}% exceeds {limit:g}%.")
        adjustments.append(change)
        references.append((cell @ full).tolist())
    recipe = []
    sizes = []
    upper = 0
    z = 0.
    for layer in stack["layers"]:
        i = layer["grain"]
        h = layer["nm"] * 10
        count, step = layer_slices(layer, spec.slice_angstrom)
        if len(sizes) + count > 20000:
            raise ValueError("Stack exceeds the 20000 slice limit.")
        sizes.extend([step] * count)
        shift = np.array(stack["grains"][i]["shift"], float)
        # Grain translations use a shared specimen origin, including across
        # separated regions of the same grain.
        shift[2] = (shift[2] - z) % lengths[i, 2]
        nz = math.ceil(h / lengths[i, 2]) + 1
        upper += len(bases[i]) * int(multiples[i].prod()) * nz
        recipe.append((i, z, h, shift, nz))
        z += h
    repeat_lengths = np.array([*xy, z])
    repeats = (spec.repeat_x, spec.repeat_y)
    search = None
    if spec.auto_square_pixels:
        repeats, search = backend.square_pixel_repeats(spec, repeat_lengths, upper, 1, resources)
    if upper * math.prod(repeats) > backend.MAX_ATOMS:
        raise ValueError("Common stack exceeds the atom limit before cutting layers. Reduce repeats or thickness.")
    extent = repeat_lengths * [*repeats, 1]
    grid = np.ceil(extent[:2] / spec.sampling_angstrom).astype(int)
    plan = dict(multiples=multiples.tolist(), cell=repeat_lengths.tolist(), grid=grid.tolist(),
                repeats=list(repeats), references=references, slices=sizes)
    if locked is not None:
        if (any(plan[key] != locked[key] for key in ("grid", "repeats", "slices", "cell"))
                or np.shape(locked["references"]) != np.shape(references)
                or not np.allclose(locked["references"], references, rtol=1e-10, atol=1e-10)):
            raise ValueError("Prepared stack differs from the locked geometry. Re-export the job or check the environment.")
        plan = locked
    details = dict(grid=grid.tolist(), repeat_xy=list(repeats), slices=len(sizes),
                   slab_cell_nm=np.diag(extent / 10).tolist(), orthogonal_cell_nm=np.diag(repeat_lengths / 10).tolist(),
                   oriented_cell_nm=(cells[0]/10).tolist(), affine_adjustment_percent=max(adjustments),
                   grain_adjustments=adjustments, stack_plan=plan, interface_distances=[], disordered=disordered,
                   configurations=(len(spec.configuration_indices or range(spec.configurations)) if disordered or spec.thermal else 1))
    if search:
        details["square_pixel_search"] = search
    from CrysDiS_observation import preflight
    preflight(spec, details, resources)
    if upper * 160 > resources.memory_bytes:
        raise ValueError("Common cell construction alone exceeds the memory budget. Reduce mismatch or layer thickness.")
    layers = []
    for i, depth, h, shift, nz in recipe:
        base = bases[i].copy()
        base.set_cell(np.diag([*(xy / multiples[i]), lengths[i, 2]]), scale_atoms=True)
        base.translate(shift)
        base.wrap(eps=1e-8)
        part = base * (*multiples[i], nz)
        part = part[part.positions[:, 2] < h - 1e-7]
        if not len(part):
            raise ValueError(f"Layer {len(layers)+1} contains no sites. Check thickness and translation.")
        part.positions[:, 2] += depth
        if layers:
            details["interface_distances"].append(interface_gap(layers[-1], part, depth, xy))
        layers.append(part)
    repeat = Atoms(cell=np.diag(repeat_lengths), pbc=True)
    for part in layers:
        repeat.extend(part)
    if include_geometry:
        details["repeat_preview"] = backend.preview_atoms(repeat, backend.preview_source(asdict(spec)))
    return repeat, np.asarray(plan["references"][0]), populations, details
