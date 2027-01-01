"""Exit-plane observation and optional per-configuration archives."""
from dataclasses import asdict, replace
from pathlib import Path
import hashlib
import json
import math
import os
import tempfile
import zipfile

import numpy as np

import CrysDiS_abtem_backend as b


def validate_settings(spec):
    if spec.padding not in ("native", "square", "target") or spec.wave_storage not in ("off", "native", "complex64"):
        raise ValueError("Invalid padding or exit-wave precision.")
    limit = b.MAX_FRAMES // (2 if spec.control else 1)
    if not isinstance(spec.apertures, list) or len(spec.apertures) > limit:
        raise ValueError(f"Expected up to {limit} selected areas.")
    if spec.padding != "native" and not spec.apertures:
        raise ValueError("Zero-padding requires a selected area. Padding the full periodic wave would introduce edge fringes.")
    for area in spec.apertures:
        if not isinstance(area, dict) or area.get("shape") not in ("circle", "rectangle"):
            raise ValueError("Choose a circular or rectangular aperture.")
        if not isinstance(area.get("name"), str) or not area["name"].strip():
            raise ValueError("Give each aperture a name.")
        for k in ("width", "height", "x", "y", "edge"):
            if not isinstance(area.get(k), (float, int)) or not math.isfinite(area[k]):
                raise ValueError(f"Invalid aperture {k}.")
        if min(area["width"], area["height"]) <= 0 or not 0 <= area["edge"] <= min(dimensions(area))/2:
            raise ValueError("Aperture dimensions must be positive; taper must fit inside the aperture.")


def dimensions(area):
    return np.array([area["width"], area["width"] if area["shape"] == "circle" else area["height"]])


def preflight(spec, details, resources):
    n = np.array(details["grid"])
    extent = np.diag(details["slab_cell_nm"])[:2] * 10
    if not np.all(np.isfinite(extent)) or min(extent) <= 0 or min(n) <= 0 or max(n) > spec.max_grid_points:
        raise ValueError(f"Propagation grid {n.tolist()} is outside the FFT edge limit ({spec.max_grid_points}).")
    spacing = extent / n
    beam = b.beam_sampling_info(spec.voltage_kv, max(spacing))
    if spec.max_angle_mrad > beam["alpha_square_mrad"]:
        raise ValueError(f"Detector exceeds alias-free square limit {beam['alpha_square_mrad']:.4g} mrad.")
    m = n.copy()
    if spec.padding != "native":
        length = max(extent)
        if spec.padding == "target":
            length = max(length, (spec.detector_grid_target - 1) * 500 * beam["wavelength_angstrom"] / spec.max_angle_mrad)
        m = np.maximum(n, np.rint(length / spacing).astype(int))
    if max(m) > spec.max_grid_points:
        raise ValueError(f"Padded grid {m.tolist()} exceeds FFT edge limit {spec.max_grid_points}.")
    final_extent = spacing * m
    detector = b.detector_grid_shape(final_extent, spec.max_angle_mrad, spec.voltage_kv)
    if np.any(detector > m):
        raise ValueError("Requested detector extends beyond the FFT grid.")
    margins = []
    for a in spec.apertures:
        margin = (extent/10 - dimensions(a))/2 - np.abs([a["x"], a["y"]])
        if min(margin) < -1e-10 or np.any(dimensions(a) < spacing/10):
            raise ValueError(f"Aperture {a['name']} must fit the specimen and span at least one real-space pixel.")
        margins.append(margin.tolist())
    working = b.multislice_memory_bytes(spec, n, detector, resources)[0]
    exits = 2 if spec.control else 1
    output = int(detector.prod()) * 8 * max(1, len(spec.apertures)) * exits
    estimate = working + 3 * output + 64 * int(m.prod())
    if spec.control:
        estimate += 32 * int(n.prod())  # Both complex exit planes can be resident together.
    if estimate > resources.memory_bytes:
        raise ValueError(f"Propagation, observation FFT and result buffers require about {estimate/1024**2:.0f} MiB. "
                         "Reduce workers, padding, repeats or aperture count.")
    wave_bytes = exits * int(n.prod()) * (8 if spec.precision == "float32" or spec.wave_storage == "complex64" else 16)
    details.update(detector_grid_estimate=detector.tolist(), fft_grid=m.tolist(), dq_inv_nm=(10/final_extent).tolist(),
                   aperture_margins_nm=margins, working_memory_estimate_mb=round(estimate / 1024**2, 1),
                   wave_bytes=wave_bytes * details["configurations"] if spec.wave_storage != "off" else 0)


def mask(area, shape, extent_nm):
    x, y = [np.abs((np.arange(size) - size/2) * length/size - offset)
            for size, length, offset in zip(shape, extent_nm, (area["x"], area["y"]))]
    if area["shape"] == "circle":
        distance = area["width"]/2 - np.hypot(x[:, None], y)
    else:
        distance = np.minimum(area["width"]/2 - x[:, None], area["height"]/2 - y)
    if area["edge"]:
        return .5 - .5*np.cos(np.pi*np.clip(distance/area["edge"], 0, 1))
    return distance >= 0


def diffraction(psi, weights, grid, detector):
    from scipy.fft import fft2
    if weights is not None:
        psi = psi * weights
    transformed = fft2(psi, s=grid)
    ix, iy = [np.arange(k) - k//2 for k in detector]
    # Parseval normalization per pixel: pad without changing the total
    # transmitted fraction. The incident plane wave has unit amplitude.
    return np.abs(transformed[np.ix_(ix, iy)])**2 / (psi.size * math.prod(grid))


def wave_shape(spec, grid):
    return (2, *grid) if spec.control else tuple(grid)


def observe(spec, details, psi, accum, count):
    if wave_shape(spec, details["grid"]) != psi.shape or not np.isfinite(psi).all():
        raise ValueError("Unexpected exit-wave shape or nonfinite amplitude.")
    extent = np.diag(details["slab_cell_nm"])[:2]
    areas = spec.apertures or [None]
    planes = psi if spec.control else [psi]
    for index, area in enumerate(areas):
        weights = mask(area, details["grid"], extent) if area else None
        if area and not weights.any():
            raise ValueError("Selected area contains no real-space samples.")
        for j, plane in enumerate(planes):
            values = diffraction(plane, weights, details["fft_grid"], details["detector_grid_estimate"])
            key = f"pixels_{j*len(areas)+index}"
            if key not in accum:
                accum[key] = np.zeros(values.shape, float)
            accum[key] += values / count


def index_patterns(spec, meta, arrays):
    import abtem
    from abtem.bloch.utils import reciprocal_space_gpts
    details = meta["preflight"]
    dq = np.asarray(details["dq_inv_nm"])
    meta["frames"] = []
    depths = ([t/10 for t in details["numerics"]["depths"]] if spec.control
              else [details["slab_cell_nm"][2][2]])
    for depth in depths:
        for a in spec.apertures or [None]:
            meta["frames"].append(dict(thickness_nm=depth, angle_deg=0., area=a["name"] if a else "Full field"))
    for i in range(len(meta["frames"])):
        pixels = arrays[f"pixels_{i}"]
        for key, k, step in zip(("qx", "qy"), pixels.shape, dq):
            arrays[f"{key}_{i}"] = np.arange(-(k//2), k//2+1) * step
    indices, intensities, positions, owners = [], [], [], []
    for j, cell in enumerate(details["references"]):
        values = []
        for i in range(len(meta["frames"])):
            dp = abtem.DiffractionPatterns(arrays[f"pixels_{i}"], sampling=tuple(dq/10), fftshift=True)
            if math.prod(reciprocal_space_gpts(np.asarray(cell), max(dp.max_frequency))) * 128 > spec.memory_mb * 1024**2:
                raise ValueError("Reflection search exceeds memory budget. Reduce detector angle or use a smaller reference cell.")
            result = dp.index_diffraction_spots(np.asarray(cell), centering="P", energy=spec.voltage_kv*1000).compute()
            # Use the same h,k,l order as the native single-pattern result.
            keep = np.lexsort(result.miller_indices.T[::-1])
            if j:
                keep = keep[np.any(result.miller_indices[keep] != 0, axis=1)]
            if len(indices) + len(keep) > 100000:
                raise ValueError("More than 100000 indexed reflections. Reduce detector angle or number of independent layers.")
            values.append(result.array.reshape(-1)[keep])
        indices.extend(result.miller_indices[keep])
        owners.extend([j] * len(keep))
        positions.extend(np.asarray(result.positions).reshape(-1, 3)[keep] * 10)
        intensities.append(np.asarray(values))
    arrays.update(hkl=np.asarray(indices), positions=np.repeat([positions], len(meta["frames"]), axis=0),
                  intensities=np.concatenate(intensities, axis=1))
    if spec.stack:
        arrays["grain_ids"] = np.asarray(owners, int)
    if meta.get("specimen_geometries"):
        meta["specimen_frames"] = [dict(geometry=0, thickness_nm=f["thickness_nm"], angle_deg=0., result_frame=i)
                                   for i, f in enumerate(meta["frames"])]


def signature(spec, details):
    data = asdict(spec)
    if spec.control is None:
        data.pop("control")  # Preserve existing single-plane wave identities.
    if "numerics" not in details:
        # Pre-1.1 wave archives were signed before these controls existed.
        for key in ("grid_mode", "slice_mode", "propagator", "bloch_equation", "numerical_plan"):
            data.pop(key)
    for key in ("configuration_indices", "workers", "memory_mb", "apertures", "padding", "max_angle_mrad",
                "detector_grid_target", "wave_storage", "max_grid_points"):
        data.pop(key)
    data.update(grid=details["grid"], specimen=details["slab_cell_nm"])
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def save_wave(folder, psi, spec, details, index):
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True)
    name = f"config_{index+1:04d}.saed-wave.zip"
    path = folder / name
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite exit wave {path}")
    wave = np.ascontiguousarray(psi, dtype="complex64" if spec.wave_storage == "complex64" else psi.dtype)
    info = dict(version=1, experiment=signature(spec, details), index=index, dtype=wave.dtype.str,
                sha256=hashlib.sha256(wave).hexdigest())
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        staged = Path(temp) / name
        with zipfile.ZipFile(staged, "w", allowZip64=True) as z:
            z.writestr("wave.json", json.dumps(info))
            with z.open("wave.npy", "w", force_zip64=True) as f:
                np.lib.format.write_array(f, wave, allow_pickle=False)
        os.replace(staged, path)
    return info


def load_wave(path, expected, grid):
    with zipfile.ZipFile(path) as z:
        if sorted(z.namelist()) != ["wave.json", "wave.npy"] or z.getinfo("wave.json").file_size > 4096:
            raise ValueError("Invalid exit-wave archive.")
        info = json.loads(z.read("wave.json"))
        if info != expected or info.get("version") != 1:
            raise ValueError("Wave belongs to another configuration or experiment.")
        with z.open("wave.npy") as f:
            if np.lib.format.read_magic(f) != (1, 0):
                raise ValueError("Unsupported exit-wave format.")
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(f)
            if (shape != tuple(grid) or dtype.kind != "c" or dtype.itemsize not in (8, 16)
                    or fortran or dtype.str != info["dtype"] or z.getinfo("wave.npy").file_size - f.tell() != math.prod(grid)*dtype.itemsize):
                raise ValueError("Invalid exit-wave array.")
        with z.open("wave.npy") as f:
            wave = np.lib.format.read_array(f, allow_pickle=False)
        if hashlib.sha256(wave).hexdigest() != info["sha256"]:
            raise ValueError("Exit-wave checksum mismatch.")
        return wave


def reprocess(result, paths, apertures, padding, angle, target, memory_mb, grid_limit):
    """Observe the same configurations again without invoking the propagator."""
    import copy
    meta = copy.deepcopy(result[0])
    original = b.project_settings(meta["spec"])
    spec = replace(original, apertures=apertures, padding=padding, max_angle_mrad=angle,
                   detector_grid_target=target, memory_mb=memory_mb, max_grid_points=grid_limit)
    spec.validate()
    waves = meta.get("waves", [])
    if not waves or len(paths) != len(waves):
        raise ValueError(f"Select all {len(waves)} wave files belonging to this result.")
    details = meta["preflight"]
    preflight(spec, details, b.RuntimeResources(1, memory_mb))
    expected = signature(original, details)
    arrays = {k: v for k, v in result[1].items() if k == "potential"}
    for info in waves:
        filename = f"config_{info['index']+1:04d}.saed-wave.zip"
        if info["experiment"] != expected or filename not in paths:
            raise ValueError(f"Missing or incompatible exit wave: {filename}")
        wave = load_wave(paths[filename], info, wave_shape(spec, details["grid"]))
        observe(spec, details, wave, arrays, len(waves))
        del wave
    meta["spec"] = asdict(spec)
    meta["preview_preflight"] = details
    for geometry in meta.get("specimen_geometries", []):
        geometry["preflight"] = details
    index_patterns(spec, meta, arrays)
    meta["reprocessed"] = True
    b.validate_result(meta, arrays)
    return meta, arrays


def _overlap(src, dst):
    """Sparse pixel overlap: preserve integrated intensity, not peak height."""
    from scipy.sparse import csr_matrix
    edges = []
    for axis in (src, dst):
        step = np.diff(axis)
        if not len(step) or step[0] <= 0 or not np.allclose(step, step[0], rtol=1e-3):
            raise ValueError("Comparison requires uniform, increasing reciprocal axes.")
        edges.append(np.r_[axis - step[0]/2, axis[-1] + step[0]/2])
    a, d = edges
    i = j = 0
    rows, cols, weights = [], [], []
    while i < len(src) and j < len(dst):
        width = min(a[i+1], d[j+1]) - max(a[i], d[j])
        if width > 0:
            rows.append(j)
            cols.append(i)
            weights.append(width/(a[i+1]-a[i]))
        if a[i+1] < d[j+1]:
            i += 1
        else:
            j += 1
    valid = (d[:-1] >= a[0]-1e-7) & (d[1:] <= a[-1]+1e-7)
    return csr_matrix((weights, (rows, cols)), shape=(len(dst), len(src))), valid


def compare(target, references, weights, threshold):
    """Compare raw detector fractions on the target grid, within common coverage."""
    from scipy.ndimage import maximum_filter
    from scipy.spatial import cKDTree
    if not references or len(weights) != len(references) or min(weights) < 0 or not 0 < sum(weights) < math.inf:
        raise ValueError("Set at least one positive reference weight.")
    axes, image, voltage = target or references[0]
    mixed = np.zeros_like(image, dtype=float)
    valid = np.ones(image.shape, bool)
    aligned = []
    for (source, array, energy), weight in zip(references, weights):
        if energy != voltage:
            raise ValueError("References must use the same voltage.")
        (x, vx), (y, vy) = [_overlap(a, d) for a, d in zip(source, axes)]
        valid &= vx[:, None] & vy
        projected = (y @ (x @ array).T).T
        aligned.append(projected)
        mixed += projected * (weight/sum(weights))
    if not valid.any():
        raise ValueError("No common detector coverage.")
    mixed[~valid] = np.nan
    if not target:
        return axes, aligned, mixed, None, []
    excess = image - mixed
    peaks = (image == maximum_filter(image, size=3)) & valid & (image > 0)
    peaks[tuple(np.argmin(abs(a)) for a in axes)] = False
    cutoff = max(0., float(threshold))
    coords = np.argwhere(peaks & (excess > cutoff))
    order = np.argsort(excess[tuple(coords.T)])[::-1][:100]
    # Only suggest sums of measured, strong off-axis peaks from separate references.
    def points(pattern):
        mask = (pattern == maximum_filter(pattern, size=3)) & valid & (pattern > cutoff)
        mask[tuple(np.argmin(abs(a)) for a in axes)] = False
        indices = np.argwhere(mask)
        top = indices[np.argsort(pattern[tuple(indices.T)])[::-1][:100]]
        return np.column_stack([a[top[:, k]] for k, a in enumerate(axes)])
    candidates = []
    strong = [points(p) for p in aligned]
    spacing = np.array([a[1]-a[0] for a in axes])
    independent = np.vstack(strong)
    sums = [(a[:, None, :] + c).reshape(-1, 2) for i, a in enumerate(strong) for c in strong[:i]]
    known = cKDTree(independent/spacing)
    double = cKDTree(np.vstack(sums)/spacing) if sums else None
    for ix, iy in coords[order]:
        q = np.array([axes[0][ix], axes[1][iy]])
        note = "Extra candidate"
        if known.query(q/spacing)[0] <= 1:
            note = "Enhanced reference"
        elif double and double.query(q/spacing)[0] <= 1:
            note = "Possible vector sum"
        candidates.append(dict(qx=f"{q[0]:.5g}", qy=f"{q[1]:.5g}", excess=f"{excess[ix,iy]:.5g}", match=note))
    return axes, aligned, mixed, excess, candidates
