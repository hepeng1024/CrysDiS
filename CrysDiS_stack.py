"""Build a laterally periodic, beam-ordered stack from independent crystal frames."""
from dataclasses import asdict, replace
import math

import numpy as np

import CrysDiS_abtem_backend as backend
import CrysDiS_numerics as numerics


def grain(source, frame, label, shift=(0., 0., 0.)):
    return dict(source=source, frame=np.asarray(frame).tolist(), label=label, shift=list(shift))


def validate_stack(spec):
    stack = spec.stack
    if not isinstance(stack, dict) or set(stack) - {"grains", "layers", "locked", "plan", "policy",
                                                   "reference", "match", "contact", "radius_factor"}:
        raise ValueError("Invalid vertical stack.")
    grains, layers = stack.get("grains"), stack.get("layers")
    if not isinstance(grains, list) or not 1 <= len(grains) <= 100 or not isinstance(layers, list) or not 1 <= len(layers) <= 500:
        raise ValueError("A stack requires 1-500 layers and 1-100 independent layer definitions.")
    ref = stack.get("reference", 0)
    if (stack.get("policy", "balanced") not in ("balanced", "reference", "none") or
            type(ref) is not int or not 0 <= ref < len(grains) or not .5 <= stack.get("contact", 1.5) <= 5
            or not 0 <= stack.get("radius_factor", 0.) <= 2):
        raise ValueError("Invalid deformation policy, reference layer or contact criterion.")
    if "match" in stack:
        m = np.asarray(stack["match"])
        if m.shape != (len(grains), 2) or m.dtype.kind not in "iu" or not np.all((m >= 1) & (m <= 100)):
            raise ValueError("Invalid common-cell selection.")
    for g in grains:
        backend.validate_source(g["source"])
        matrix = np.asarray(g["frame"], float)
        shift = np.asarray(g["shift"], float)
        if (matrix.shape != (3, 3) or not np.allclose(matrix.T @ matrix, np.eye(3), atol=1e-9, rtol=0)
                or np.linalg.det(matrix) < 0 or shift.shape != (3,) or not np.all(np.abs(shift) <= 1e5)
                or not isinstance(g["label"], str) or not g["label"].strip()):
            raise ValueError("Each layer needs a name, proper rotation and finite translation in angstroms.")
    if spec.source != grains[0]["source"] or type(stack.get("locked", True)) is not bool:
        raise ValueError("Invalid reference layer or saved orientation settings.")
    for layer in layers:
        idx = layer["grain"]
        if (type(idx) is not int or not 0 <= idx < len(grains)
                or layer.get("mode", spec.slice_mode) not in numerics.MODES
                or not .01 <= layer["nm"] <= 1000 or not .05 <= layer.get("slice", spec.slice_angstrom) <= 10):
            raise ValueError("Invalid layer reference, thickness (0.01-1000 nm) or maximum slice thickness (0.05-10 \u00c5).")
    if set(l["grain"] for l in layers) != set(range(len(grains))):
        raise ValueError("Remove unused layer definitions from the stack.")
    if not math.isclose(sum(l["nm"] for l in layers), spec.thickness_nm, abs_tol=1e-9):
        raise ValueError("Layer thicknesses must sum to the specimen thickness.")


def _axis_options(lengths, reference, fixed):
    # Keep only trade-offs: additional repeats must improve the worst mismatch.
    options = []
    best = math.inf
    for n in range(1, 101):
        m = np.maximum(1, np.rint(n * lengths[reference] / lengths)).astype(int)
        if max(m) > 100:
            break
        sizes = m * lengths
        low, high = sizes.min(), sizes.max()
        size = sizes[reference] if fixed else 2 * low * high / (low + high)
        error = float(max(abs(size / sizes - 1)) * 100)
        if error < best - 1e-9:
            options.append((float(size), m, error))
            best = error
        if error < 1e-10:
            break
    return options


def common_axis(lengths, axis, spec):
    tol = spec.max_transform_percent if spec.allow_transform else backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT
    options = _axis_options(lengths, 0, False)
    for size, m, error in options:
        if error <= tol + backend.AFFINE_COMPARISON_EPS_PERCENT:
            return size, m
    best = options[-1][2] if options else math.inf
    raise ValueError(f"No common {'XY'[axis]} period within 100 repeats per layer. "
                     f"Best mismatch: {best:.5g}%; permitted: {tol:g}%. Check orientation or explicitly authorize strain.")


def _candidates(spec, lengths, transforms, resources):
    stack = spec.stack
    policy = stack.get("policy", "balanced")
    ref = stack.get("reference", 0)
    fixed = policy == "reference"
    limit = spec.max_transform_percent if spec.allow_transform and policy != "none" else backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT
    axes = [_axis_options(lengths[:, i], ref if fixed else 0, fixed) for i in range(2)]
    choices = []
    for x, mx, ex in axes[0]:
        for y, my, ey in axes[1]:
            multiples = np.column_stack((mx, my))
            scale = [x, y] / (lengths[:, :2] * multiples)
            adjustments = [float(np.max(abs(a @ np.diag([*s, 1.]) - np.eye(3))) * 100)
                           for a, s in zip(transforms, scale)]
            repeats = [1, 1] if spec.auto_square_pixels else [spec.repeat_x, spec.repeat_y]
            extent = np.array([x, y]) * repeats
            grid = np.ceil(extent / spec.sampling_angstrom).astype(int)
            detector = backend.detector_grid_shape(extent, spec.max_angle_mrad, spec.voltage_kv)
            memory = backend.multislice_memory_bytes(spec, grid, detector, resources)[1]
            worst = max(*adjustments, ex, ey)
            allowed = worst <= limit + backend.AFFINE_COMPARISON_EPS_PERCENT
            if fixed and adjustments[ref] > backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT + backend.AFFINE_COMPARISON_EPS_PERCENT:
                allowed = False
            choices.append(dict(xy=[x, y], multiples=multiples.tolist(), adjustments=adjustments,
                                worst=worst, mismatch=[ex, ey], allowed=bool(allowed),
                                memory=memory/1024**2, scale=(100*(scale-1)).tolist()))
    if not choices:
        raise ValueError("No common period within 100 repeats per layer.")
    return sorted(choices, key=lambda c: (math.prod(c["xy"]), c["worst"]))


def _deformation(cell, affine, scale):
    from scipy.linalg import polar
    from scipy.spatial.transform import Rotation
    full = affine @ np.diag([*scale, 1.])
    rotation, stretch = polar(full)
    return dict(original=np.linalg.norm(cell, axis=1).tolist(),
                transformed=np.linalg.norm(cell @ full, axis=1).tolist(),
                orthogonal=float(np.max(abs(affine - np.eye(3))) * 100),
                lateral=((scale-1)*100).tolist(), matrix=full.tolist(),
                rotation=float(np.rad2deg(Rotation.from_matrix(rotation).magnitude())),
                shear=float(np.max(abs(stretch - np.diag(np.diag(stretch)))) * 100))


def contacts(left, right, depth, lengths, stack):
    """Nearest contacts across this junction, including lateral periodic images."""
    from scipy.spatial import cKDTree
    from ase.data import covalent_radii
    factor = stack.get("radius_factor", 0.)
    threshold = stack.get("contact", 1.5)
    radius = max(3., threshold, 2 * factor * max(covalent_radii))
    ia = np.flatnonzero(left.positions[:, 2] >= depth-radius)
    ib = np.flatnonzero(right.positions[:, 2] <= depth+radius)
    if not len(ia) or not len(ib):
        return None
    a, b = left.positions[ia], right.positions[ib]
    for points in (a, b):
        xy = points[:, :2]
        xy %= lengths
        xy[xy >= lengths] = 0.
    tree = cKDTree(a, boxsize=[*lengths, 0])
    gaps, near = tree.query(b)
    j = int(np.argmin(gaps))
    i = int(near[j])
    limits = (factor * (covalent_radii[left.numbers[ia[near]]] + covalent_radii[right.numbers[ib]])
              if factor else np.full(len(gaps), threshold))
    flagged = np.flatnonzero(gaps < limits)
    start = a[i].copy()
    delta = b[j]-start
    delta[:2] -= np.rint(delta[:2] / lengths) * lengths
    return dict(distance=float(gaps[j]), start=start.tolist(), end=(start+delta).tolist(),
                symbols=[left[ia[i]].symbol, right[ib[j]].symbol], count=len(flagged),
                left=int(ia[i]), right=int(ib[j]), limit=float(limits[j]),
                warnings_a=ia[near[flagged[:500]]].tolist(), warnings_b=ib[flagged[:500]].tolist())


def interface_gap(left, right, depth, lengths):
    pair = contacts(left, right, depth, lengths, {})
    gap = pair["distance"] if pair else None
    check_overlap(gap, depth)
    return gap


def check_overlap(gap, depth):
    if gap is not None and gap < .5:
        raise ValueError(f"Overlapping sites at depth {depth/10:g} nm ({gap:.4g} \u00c5). Adjust the layer shift or thickness.")


def layer_slices(layer, default):
    depth = layer["nm"] * 10
    count = max(1, math.ceil(depth / layer.get("slice", default) - 1e-10))
    return count, depth / count


def matched_control(spec, index, *, prepared=()):
    """One continuous crystal, starting at the original layer's entrance termination."""
    if not spec.stack or len(spec.stack["layers"]) < 2 or not 0 <= index < len(spec.stack["layers"]):
        raise ValueError("Choose a layer from a stack with at least two layers.")
    parent = backend.frozen_job_spec(spec, prepared)
    stack = parent.stack
    if not stack.get("plan"):
        raise ValueError("Prepare the stack again to obtain its common-cell match.")
    plan = stack["plan"]
    layer = stack["layers"][index]
    j = layer["grain"]
    g = stack["grains"][j]
    step = layer.get("slice", parent.slice_angstrom)
    mode = layer.get("mode", parent.slice_mode)
    depths = [numerics.depth_for(l["nm"], l.get("slice", parent.slice_angstrom),
                                l.get("mode", parent.slice_mode)) for l in stack["layers"]]
    start = sum(depths[:index])
    total = sum(depths)
    bounds = np.r_[0., np.cumsum(plan["slices"])]
    a, b = [int(np.argmin(abs(bounds - t))) for t in (start, start + depths[index])]
    if (a >= b or not np.allclose(bounds[[a, b, -1]], [start, start+depths[index], total], rtol=1e-10, atol=1e-7)
            or plan["grid"] != parent.numerical_plan[0]["grid"] or plan["repeats"] != parent.repeat_plan[0]):
        raise ValueError("The stack plan does not match the layer boundaries or grid. Prepare the stack again.")
    control = dict(layer=index+1, frame=g["frame"], shift=g["shift"], origin=start,
                   xy=plan["cell"][:2], multiples=plan["multiples"][j], reference=plan["references"][j],
                   grid=plan["grid"], repeats=plan["repeats"], prefix=plan["slices"][a:b], total=total)
    stop = min(1000., total/10)
    directions = np.asarray(g["frame"]).T @ np.linalg.inv(g["source"]["cell_angstrom"])
    result = replace(parent, source=g["source"], stack=None, control=control, numerical_plan=None,
                     zone=directions[2].tolist(), horizontal=directions[0].tolist(), roll_deg=0.,
                     experiment="thickness", series_count=2, series_start=depths[index]/10,
                     series_stop=stop, thickness_nm=stop, slice_angstrom=step, slice_mode=mode)
    # Disorder in another phase must not force an ordered control to run duplicate snapshots.
    if not result.thermal and all(abs(s.get("occupancy", 1.)-1.) <= 1e-6 for s in result.source["sites"]):
        result.configuration_indices = None
    result.validate()
    return result


def validate_control(spec):
    c = spec.control
    if (not isinstance(c, dict) or spec.stack is not None or spec.method != "multislice"
            or spec.experiment != "thickness" or spec.series_count != 2 or not spec.repeat_plan
            or spec.repeat_plan[0] != c.get("repeats") or type(c.get("layer")) is not int
            or not 1 <= c["layer"] <= 500 or spec.series_start <= 0
            or spec.thickness_nm != spec.series_stop or not 0 <= c.get("origin", -1) <= 10000
            or not math.isclose(spec.series_stop*10, c.get("total", 0), abs_tol=1e-7)):
        raise ValueError("Invalid matched control or changed measurement depths.")
    for key, shape in (("frame", (3, 3)), ("reference", (3, 3)), ("shift", (3,)), ("xy", (2,))):
        arr = np.asarray(c.get(key))
        if arr.shape != shape or arr.dtype.kind not in "iuf" or not np.isfinite(arr).all():
            raise ValueError(f"Invalid matched {key}.")
    for key, limit in (("grid", backend.MAX_MULTISLICE_GRID), ("multiples", 100)):
        if (not isinstance(c.get(key), list) or len(c[key]) != 2
                or any(type(n) is not int or not 1 <= n <= limit for n in c[key])):
            raise ValueError(f"Invalid matched {key}.")
    frame = np.asarray(c["frame"])
    sizes = c.get("prefix")
    if (min(c["xy"]) <= 0 or not np.allclose(frame.T @ frame, np.eye(3), atol=1e-9, rtol=0)
            or np.linalg.det(frame) < 0 or not isinstance(sizes, list) or not 1 <= len(sizes) < numerics.MAX_SLICES
            or any(type(t) not in (int, float) or not 0 < t <= spec.slice_angstrom + 1e-8 for t in sizes)
            or not math.isclose(math.fsum(sizes), spec.series_start*10, abs_tol=1e-7)):
        raise ValueError("Invalid matched orientation or layer slices.")


def matched_repeat(spec, cell, base, affine, resources):
    """Apply the original common-cell match, not a new single-crystal search."""
    c = spec.control
    multiples = np.asarray(c["multiples"])
    lengths = base.cell.lengths()
    xy = np.asarray(c["xy"]) / multiples
    scale = xy / lengths[:2]
    full = affine @ np.diag([*scale, 1.])
    limit = spec.max_transform_percent if spec.allow_transform else backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT
    if (100*max(np.max(abs(full-np.eye(3))), max(abs(scale-1))) > limit + backend.AFFINE_COMPARISON_EPS_PERCENT
            or not np.allclose(cell @ full, c["reference"], rtol=1e-10, atol=1e-10)):
        raise ValueError("Matched control no longer reproduces the stack's transformed cell.")
    count = len(base) * math.prod(c["multiples"])
    if count > backend.MAX_ATOMS or count * 160 > resources.memory_bytes:
        raise ValueError("Matched repeat exceeds the atom or memory budget.")
    base.set_cell(np.diag([*xy, lengths[2]]), scale_atoms=True)
    shift = np.array(c["shift"], float)
    shift[2] = (shift[2] - c["origin"]) % lengths[2]
    base.translate(shift)
    base.wrap(eps=1e-8)
    return base * (*multiples, 1), full


def plan_stack(spec, resources, include_geometry, *, inspector=None):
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
    policy = stack.get("policy", "balanced")
    ref = stack.get("reference", 0)
    if locked is None:
        choices = _candidates(spec, lengths, transforms, resources)
        if inspector is not None:
            inspector["choices"] = choices
        selected = next((c for c in choices if c["allowed"] and
                         ("match" not in stack or stack["match"] == c["multiples"])), None)
        if not selected:
            best = min(c["worst"] for c in choices)
            raise ValueError(f"No common X period / Y period pair within the authorized adjustment. Best candidate: {best:.5g}%. "
                             "Check the orientation, reference layer, selection and affine tolerance.")
        multiples = np.array(selected["multiples"])
        xy = np.array(selected["xy"])
        if inspector is not None:
            inspector["selected"] = selected
    else:
        xy = np.asarray(locked["cell"][:2], float)
        multiples = np.asarray(locked["multiples"])
        if (spec.auto_square_pixels or xy.shape != (2,) or not np.all(np.isfinite(xy) & (xy > 0))
                or multiples.shape != (len(bases), 2) or multiples.dtype.kind not in "iu"
                or not np.all((multiples >= 1) & (multiples <= 100))
                or ("match" in stack and stack["match"] != multiples.tolist())):
            raise ValueError("Invalid locked geometry for vertical stack.")
        spans = multiples * lengths[:, :2]
        expected = spans[ref] if policy == "reference" else 2 * spans.min(0)*spans.max(0)/(spans.min(0)+spans.max(0))
        if not np.allclose(expected, xy, rtol=1e-10, atol=1e-10):
            raise ValueError("Common cell differs from the locked geometry.")
    references, adjustments, deformation = [], [], []
    for i, (cell, affine) in enumerate(zip(cells, transforms)):
        scale = xy / (multiples[i] * lengths[i, :2])
        deformation.append(_deformation(cell, affine, scale))
        full = affine @ np.diag([*scale, 1.])
        change = float(np.max(abs(full - np.eye(3))) * 100)
        limit = spec.max_transform_percent if spec.allow_transform else backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT
        if policy == "none" or (policy == "reference" and i == ref):
            limit = backend.AFFINE_NUMERICAL_TOLERANCE_PERCENT
        if max(change, 100*max(abs(scale-1))) > limit + backend.AFFINE_COMPARISON_EPS_PERCENT:
            raise ValueError(f"{backend.layer_labels(stack)[i]} combined affine adjustment {change:.5g}% exceeds {limit:g}%.")
        adjustments.append(change)
        references.append((cell @ full).tolist())
    recipe = []
    sizes, reports = [], []
    upper = 0
    z = 0.
    for layer in stack["layers"]:
        i = layer["grain"]
        step, mode = layer.get("slice", spec.slice_angstrom), layer.get("mode", spec.slice_mode)
        h = numerics.depth_for(layer["nm"], step, mode)
        shift = np.array(stack["grains"][i]["shift"], float)
        # Grain translations use a shared specimen origin, including across
        # separated regions of the same grain.
        shift[2] = (shift[2] - z) % lengths[i, 2]
        nz = math.ceil(h / lengths[i, 2]) + 1
        upper += len(bases[i]) * int(multiples[i].prod()) * nz
        recipe.append((i, z, h, shift, nz, layer['nm'], step, mode))
        z += h
    repeat_lengths = np.array([*xy, z])
    if z > 10000 + 1e-7:
        raise ValueError("Resolved stack exceeds 1000 nm. Reduce layer widths or thicknesses.")
    repeats = (spec.repeat_x, spec.repeat_y)
    if spec.auto_square_pixels:
        repeats = (1, 1)
    if upper * math.prod(repeats) > backend.MAX_ATOMS:
        raise ValueError("Common stack exceeds the atom limit before cutting layers. Reduce repeats or thickness.")
    extent = repeat_lengths * [*repeats, 1]
    details = dict(repeat_xy=list(repeats),
                   slab_cell_nm=np.diag(extent / 10).tolist(), orthogonal_cell_nm=np.diag(repeat_lengths / 10).tolist(),
                   oriented_cell_nm=(cells[0]/10).tolist(), affine_adjustment_percent=max(adjustments),
                   grain_adjustments=adjustments, deformation=deformation, interface_distances=[],
                   contacts=[], disordered=disordered,
                   configurations=(len(spec.configuration_indices or range(spec.configurations)) if disordered or spec.thermal else 1))
    from CrysDiS_observation import preflight
    if upper * 160 > resources.memory_bytes:
        raise ValueError("Common cell construction alone exceeds the memory budget. Reduce mismatch or layer thickness.")
    layers = []
    for i, depth, h, shift, nz, requested, step, mode in recipe:
        base = bases[i].copy()
        base.set_cell(np.diag([*(xy / multiples[i]), lengths[i, 2]]), scale_atoms=True)
        base.translate(shift)
        base.wrap(eps=1e-8)
        part = base * (*multiples[i], nz)
        part = part[part.positions[:, 2] < h - 1e-7]
        if not len(part):
            raise ValueError(f"Layer {len(layers)+1} contains no sites. Check thickness and translation.")
        widths, report = numerics.layer_schedule(part.positions[:, 2], requested, step, mode)
        reports.append(report)
        sizes.extend(widths)
        if len(sizes) > numerics.MAX_SLICES:
            raise ValueError("Stack exceeds 20000 slices.")
        part.positions[:, 2] += depth
        if layers:
            pair = contacts(layers[-1], part, depth, xy, stack)
            gap = pair["distance"] if pair else None
            if inspector is None:
                check_overlap(gap, depth)
            details["contacts"].append(pair)
            details["interface_distances"].append(gap)
        layers.append(part)
    repeat = Atoms(cell=np.diag(repeat_lengths), pbc=True)
    for part in layers:
        repeat.extend(part)
    if spec.auto_square_pixels:
        repeats, search = backend.square_pixel_repeats(spec, repeat_lengths, upper, 1, resources,
                                                       positions=repeat.positions)
        extent = repeat_lengths * [*repeats, 1]
        details.update(repeat_xy=list(repeats), square_pixel_search=search,
                       slab_cell_nm=np.diag(extent / 10).tolist())
    grid = numerics.grid_for(repeat.positions, repeat_lengths, repeats, spec)
    plan = dict(multiples=multiples.tolist(), cell=repeat_lengths.tolist(), grid=grid.tolist(),
                repeats=list(repeats), references=references, slices=sizes)
    if locked is not None:
        if (any(plan[key] != locked[key] for key in ("grid", "repeats", "slices", "cell"))
                or np.shape(locked["references"]) != np.shape(references)
                or not np.allclose(locked["references"], references, rtol=1e-10, atol=1e-10)):
            raise ValueError("Prepared stack differs from the locked geometry. Re-export the job or check the environment.")
        plan = locked
    details.update(grid=grid.tolist(), stack_plan=plan)
    numerics.resolve(spec, details, sizes, reports)
    if inspector is not None:
        inspector.update(layers=layers, details=details)
    preflight(spec, details, resources)
    if include_geometry:
        details["repeat_preview"] = backend.preview_atoms(repeat, backend.preview_source(asdict(spec)))
    return repeat, np.asarray(plan["references"][0]), populations, details
