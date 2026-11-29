"""Dedicated, optional dynamical diffraction workspace for CrysDiS."""
from __future__ import annotations

import asyncio
import base64
import copy
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from dataclasses import asdict
from itertools import product
from pathlib import Path

import numpy as np
import plotly.graph_objects as go
from nicegui import app, ui

import CrysDiS_abtem_backend as backend

_JOB_SLOT = threading.BoundedSemaphore(1)
_JOBS = weakref.WeakSet()
AFFINE_DISPLAY_ZERO = 1e-12
SINGLE_COLOR_DEFAULT = "#60D0C0"


def specimen_atom_batch(group_id, positions, colors, sectors, radius):
    """Compact GPU input: exact atom membership, float32 display coordinates."""
    palette, lookup = [], {}
    indices = np.empty(len(positions), dtype="<u4")
    for i, (color, parts) in enumerate(zip(colors, sectors)):
        key = (color, tuple((float(end), c) for end, c in parts) if len(parts) > 1 else ())
        if key not in lookup:
            lookup[key] = len(palette)
            palette.append(dict(color=color, sectors=key[1]))
        indices[i] = lookup[key]
    return dict(id=group_id, count=len(positions), radius=radius, styles=palette,
                positions=base64.b64encode(np.asarray(positions, dtype="<f4").tobytes()).decode("ascii"),
                style_indices=base64.b64encode(indices.tobytes()).decode("ascii"))


def displayed_affine(matrix, adjustment_percent):
    """Suppress round-off in the log only; never change a simulation or its metadata."""
    matrix = np.asarray(matrix, dtype=float).copy()
    identity = np.eye(3)
    close = np.abs(matrix - identity) < AFFINE_DISPLAY_ZERO
    matrix[close] = identity[close]
    change = 0. if abs(adjustment_percent) < 100 * AFFINE_DISPLAY_ZERO else adjustment_percent
    return matrix, change


class SpecimenScene(ui.scene):
    """Batch analytical sphere surfaces without dropping atoms or surface depth."""

    def __init__(self, *args, sector_script="", **kwargs):
        self.atom_batch = None
        self.atom_sectors = {}
        self.sector_script = sector_script
        super().__init__(*args, **kwargs)

    def _handle_init(self):
        super()._handle_init()
        self.apply_atom_batch()
        self.install_orientation_axes()

    def install_orientation_axes(self):
        # A second render pass shares the WebGL context but not the specimen's
        # zoom, translation or depth buffer. Nothing is added to the atom model.
        ui.run_javascript(f"""
            const {{default: SceneLib}} = await import('nicegui-scene');
            const {{THREE}} = SceneLib;
            const scene = getElement({self.id});
            if (!scene?.renderer || scene.saedAxes) return;
            const renderer = scene.renderer;
            const axes = new THREE.Scene();
            const camera = new THREE.OrthographicCamera(-1.7, 1.7, 1.7, -1.7, 0.1, 20);
            const labels = [];
            for (const [name, direction, color] of [
                ['X', [1,0,0], '#ff7676'], ['Y', [0,1,0], '#8fdb9b'], ['Z', [0,0,1], '#81baff']
            ]) {{
                const dir = new THREE.Vector3(...direction);
                const arrow = new THREE.ArrowHelper(dir, new THREE.Vector3(), 1, color, .25, .18);
                arrow.name = name;
                axes.add(arrow);
                const canvas = document.createElement('canvas');
                canvas.width = canvas.height = 128;
                const ctx = canvas.getContext('2d');
                ctx.font = 'bold 96px sans-serif';
                ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
                ctx.strokeStyle = scene.backgroundColor; ctx.lineWidth = 10;
                ctx.strokeText(name, 64, 64);
                ctx.fillStyle = color; ctx.fillText(name, 64, 64);
                const texture = new THREE.CanvasTexture(canvas);
                texture.colorSpace = THREE.SRGBColorSpace;
                const label = new THREE.Sprite(new THREE.SpriteMaterial({{map:texture, depthTest:false}}));
                label.position.copy(dir).multiplyScalar(1.3);
                label.scale.set(.65, .65, 1);
                label.renderOrder = 1;
                axes.add(label);
                labels.push({{label, dir}});
            }}
            const originalRender = renderer.render;
            const viewport = new THREE.Vector4(), scissor = new THREE.Vector4(), size = new THREE.Vector2();
            const right = new THREE.Vector3(), up = new THREE.Vector3(), projected = new THREE.Vector3();
            renderer.render = function(model, view) {{
                originalRender.call(this, model, view);
                if (model !== scene.scene || !scene.$el.isConnected || !scene.$el.getClientRects().length) return;
                camera.quaternion.copy(view.quaternion);
                camera.position.set(0,0,5).applyQuaternion(view.quaternion);
                camera.updateMatrixWorld();
                right.set(1,0,0).applyQuaternion(view.quaternion);
                up.set(0,1,0).applyQuaternion(view.quaternion);
                for (const {{label, dir}} of labels) {{
                    label.position.copy(dir).multiplyScalar(1.3);
                    projected.copy(dir).project(camera);
                    if (Math.hypot(projected.x, projected.y) < .12)
                        label.position.addScaledVector(right, -.3).addScaledVector(up, -.3);
                }}
                this.getViewport(viewport); this.getScissor(scissor); this.getSize(size);
                const scissorTest = this.getScissorTest(), autoClear = this.autoClear;
                const edge = Math.min(128, size.x - 16, size.y - 16);
                if (edge <= 0) return;
                try {{
                    this.autoClear = false;
                    this.setViewport(8, 8, edge, edge);
                    this.setScissor(8, 8, edge, edge); this.setScissorTest(true);
                    this.clearDepth();
                    originalRender.call(this, axes, camera);
                }} finally {{
                    this.setViewport(viewport); this.setScissor(scissor);
                    this.setScissorTest(scissorTest); this.autoClear = autoClear;
                }}
            }};
            const cleanup = new MutationObserver(() => {{
                // Quasar caches tab contents by detaching them without unmounting.
                if (scene.$el.isConnected || !scene.$?.isUnmounted) return;
                renderer.render = originalRender;
                const geometries = new Set(), materials = new Set();
                axes.traverse(o => {{
                    if (o.geometry) geometries.add(o.geometry);
                    if (o.material) materials.add(o.material);
                }});
                geometries.forEach(g => g.dispose());
                materials.forEach(m => {{m.map?.dispose(); m.dispose();}});
                axes.clear(); cleanup.disconnect(); scene.saedAxes = null;
            }});
            cleanup.observe(document.body, {{childList:true, subtree:true}});
            scene.saedAxes = {{scene:axes, camera, size:128}};
        """)

    def apply_atom_batch(self):
        if self.atom_batch is None and not self.atom_sectors:
            return
        ui.run_javascript(f"""
            const {{default: SceneLib}} = await import('nicegui-scene');
            const {{THREE}} = SceneLib;
            const scene = getElement({self.id});
            {self.sector_script}
            for (const [id, sectors] of Object.entries({json.dumps(self.atom_sectors)})) {{
                const atom = scene?.objects.get(id);
                if (atom) applyOccupancySectors(atom, sectors);
            }}
            const batch = {json.dumps(self.atom_batch)};
            const group = batch && scene?.objects.get(batch.id);
            if (group && !group.userData.saedAtoms) {{
                const decode = (text, Type) => {{
                    const binary = atob(text), bytes = new Uint8Array(binary.length);
                    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
                    return new Type(bytes.buffer);
                }};
                const positions = decode(batch.positions, Float32Array);
                const styleIds = decode(batch.style_indices, Uint32Array);
                const counts = new Uint32Array(batch.styles.length);
                styleIds.forEach(i => counts[i]++);
                const buffers = Array.from(counts, n => new Float32Array(3 * n));
                const offsets = new Uint32Array(counts.length);
                for (let i = 0; i < batch.count; i++) {{
                    const style = styleIds[i], offset = 3 * offsets[style]++;
                    buffers[style].set(positions.subarray(3*i, 3*i+3), offset);
                }}
                const quad = new THREE.PlaneGeometry(2*batch.radius, 2*batch.radius);
                for (let i = 0; i < batch.styles.length; i++) {{
                    if (!counts[i]) continue;
                    const style = batch.styles[i];
                    const geometry = new THREE.InstancedBufferGeometry().copy(quad);
                    const centers = new THREE.InstancedBufferAttribute(buffers[i], 3);
                    geometry.setAttribute('saedCenter', centers);
                    geometry.instanceCount = counts[i];
                    geometry.boundingBox = new THREE.Box3().setFromBufferAttribute(centers).expandByScalar(batch.radius);
                    geometry.boundingSphere = geometry.boundingBox.getBoundingSphere(new THREE.Sphere());
                    const material = new THREE.MeshPhongMaterial({{color:style.color}});
                    const atoms = new THREE.Mesh(geometry, material);
                    if (style.sectors.length > 1) applyOccupancySectors(atoms, style.sectors);
                    const sectorShader = material.onBeforeCompile;
                    const sectorKey = material.customProgramCacheKey();
                    material.onBeforeCompile = shader => {{
                        sectorShader(shader);
                        shader.uniforms.saedRadius = {{value:batch.radius}};
                        shader.uniforms.saedProjection = {{value:scene.camera.projectionMatrix}};
                        shader.vertexShader = `
                            attribute vec3 saedCenter;
                            uniform float saedRadius;
                            varying vec2 saedDisk;
                            varying vec3 saedViewCenter;
                        ` + shader.vertexShader;
                        shader.vertexShader = shader.vertexShader.replace('#include <project_vertex>', `
                            vec4 mvPosition = modelViewMatrix * vec4(saedCenter, 1.0);
                            saedViewCenter = mvPosition.xyz;
                            saedDisk = position.xy / saedRadius;
                            mvPosition.xy += position.xy;
                            gl_Position = projectionMatrix * mvPosition;
                        `);
                        if (style.sectors.length > 1)
                            shader.vertexShader = shader.vertexShader.replace('#include <logdepthbuf_vertex>', `
                                crysdisSectorPosition = position.xy;
                                #include <logdepthbuf_vertex>
                            `);
                        shader.fragmentShader = `
                            uniform float saedRadius;
                            uniform mat4 saedProjection;
                            varying vec2 saedDisk;
                            varying vec3 saedViewCenter;
                        ` + shader.fragmentShader;
                        // Orthographic sphere impostors use one quad per atom,
                        // retaining curved surface normals and true sphere depth.
                        shader.fragmentShader = shader.fragmentShader.replace('#include <clipping_planes_fragment>', `
                            float saedR2 = dot(saedDisk, saedDisk);
                            if (saedR2 > 1.0) discard;
                            vec3 saedNormal = vec3(saedDisk, sqrt(max(0.0, 1.0-saedR2)));
                            vec4 saedClip = saedProjection * vec4(saedViewCenter + saedRadius*saedNormal, 1.0);
                            gl_FragDepth = 0.5 * saedClip.z / saedClip.w + 0.5;
                            #include <clipping_planes_fragment>
                        `);
                        shader.fragmentShader = shader.fragmentShader.replace('#include <normal_fragment_begin>', `
                            float faceDirection = 1.0;
                            vec3 normal = saedNormal;
                            vec3 nonPerturbedNormal = normal;
                        `);
                    }};
                    material.customProgramCacheKey = () => 'saed-sphere-v1-' + sectorKey;
                    material.needsUpdate = true;
                    atoms.userData.saedAtomCount = counts[i];
                    group.add(atoms);
                }}
                quad.dispose();
                group.userData.saedAtoms = true;
            }}
        """)

    def clear(self):
        # NiceGUI removes objects but does not dispose their GPU resources.
        ui.run_javascript(f"""
            const scene = getElement({self.id});
            const geometries = new Set(), materials = new Set();
            scene?.objects.forEach(object => object.traverse(child => {{
                if (child.isInstancedMesh) child.dispose();
                if (child.geometry) geometries.add(child.geometry);
                if (child.material) materials.add(child.material);
            }}));
            geometries.forEach(geometry => geometry.dispose());
            materials.forEach(material => material.dispose());
        """)
        self.atom_batch = None
        self.atom_sectors.clear()
        return super().clear()


def close_jobs():
    for job in list(_JOBS):
        job.close()


app.on_shutdown(close_jobs)


class SimulationJob:
    """Own one subprocess and release its server-wide capacity on every exit path."""

    def __init__(self, spec, prepare_only=False):
        if not _JOB_SLOT.acquire(blocking=False):
            raise ValueError("Another dynamical simulation is running on this server. Please try again after it finishes.")
        self.closed = False
        self.process = None
        self.directory = None
        self.log = None
        self.started = time.monotonic()
        try:
            self.directory = tempfile.TemporaryDirectory(prefix="crysdis-saed-")
            self.path = Path(self.directory.name)
            backend.write_json(self.path / "request.json", {"spec": asdict(spec), "prepare_only": prepare_only})
            command = ([sys.executable, "--abtem-worker", str(self.path)] if getattr(sys, "frozen", False)
                       else [sys.executable, str(Path(backend.__file__).resolve()), str(self.path)])
            env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                       NUMBA_NUM_THREADS=str(spec.workers), PYTHONUNBUFFERED="1")
            self.log = (self.path / "worker.log").open("wb")
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            self.process = subprocess.Popen(command, env=env, stdout=self.log, stderr=self.log, creationflags=flags)
            _JOBS.add(self)
        except Exception:
            self.close()
            raise

    def poll(self):
        status = {"state": "running", "stage": "Starting abTEM", "progress": 0.}
        if (self.path / "status.json").exists():
            status = json.loads((self.path / "status.json").read_text())
        if self.process.poll() is not None and status["state"] == "running":
            status = {"state": "error", "stage": f"Calculation worker exited ({self.process.returncode}). Reduce memory use or inspect the job log.", "progress": 0.}
        return status

    def result(self):
        meta = json.loads((self.path / "result.json").read_text())
        with np.load(self.path / "arrays.npz", allow_pickle=False) as archive:
            arrays = {name: archive[name] for name in archive.files}
        return meta, arrays

    def diagnostics(self):
        return "\n".join((self.path / name).read_text(errors="replace")[-20000:]
                         for name in ("traceback.txt", "worker.log") if (self.path / name).exists())

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.process is not None:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                self.process.wait(timeout=5)
        finally:
            if self.log is not None:
                self.log.close()
            if self.directory is not None:
                self.directory.cleanup()
            _JOB_SLOT.release()


def direction(text, optional=False):
    if optional and not str(text).strip():
        return None
    values = [float(v) for v in re.split(r"[,\s]+", str(text).strip().strip("[]")) if v]
    if len(values) != 3 or not np.isfinite(values).all() or np.linalg.norm(values) < 1e-10:
        raise ValueError("Enter three direction indices separated by commas, for example 0,0,1.")
    return values


def display_values(values, scale="log", floor=1e-8):
    values = np.maximum(np.asarray(values, dtype=float), 0)
    if scale == "log":
        return np.log10(np.maximum(values, floor))
    if scale == "sqrt":
        return np.sqrt(values)
    return values


def single_color_spot_style(values, peak, size_scaling, scale="linear", floor=1e-8):
    """Display-only contrast, anchored to the unfiltered frame's peak."""
    values = np.maximum(np.asarray(values, dtype=float), 0.)
    relative = np.clip(values / peak, 0., 1.) if peak > 0 else np.zeros_like(values)
    brightness = relative
    if scale == "sqrt":
        brightness = np.sqrt(relative)
    elif scale == "log" and peak > 0:
        floor = max(float(floor), np.finfo(float).tiny)
        lower, upper = np.log10(floor), np.log10(peak)
        if upper > lower:
            brightness = np.clip((display_values(values, "log", floor) - lower) / (upper - lower), 0., 1.)
    # Keep diameters independent of contrast; the size-scaling control remains separate.
    sizes = 5. + 22. * size_scaling * relative**1.18
    return brightness, sizes


def format_intensity(value):
    if value == 0:
        return "0.000"
    if abs(value) < .01:
        mantissa, exponent = f"{value:.3e}".split("e")
        return f"{mantissa}e{int(exponent)}"
    return f"{value:.3f}"


def visible_reflections(arrays, frame, floor, direct=True, detector=False):
    values = arrays["intensities"][frame]
    positions = arrays["positions"][frame]
    mask = values >= floor
    if not direct:
        mask &= np.any(arrays["hkl"] != 0, axis=1)
    if detector:
        for axis, key in enumerate(("qx", "qy")):
            extent = arrays[f"{key}_{frame}"]
            mask &= (positions[:, axis] >= extent.min()) & (positions[:, axis] <= extent.max())
    labels = ["(" + ",".join(str(int(n)) for n in row) + ")" for row in arrays["hkl"][mask]]
    return positions[mask], values[mask], labels


def detector_labels(positions, labels):
    # Coincident projected reflections share a label instead of overlapping text.
    groups = {}
    for position, label in zip(positions, labels):
        key = tuple(np.round(position[:2], 7))
        groups.setdefault(key, []).append(label)
    return list(groups), [" / ".join(items) for items in groups.values()]


def specimen_view(points, view, radius):
    direction, up = {"beam": ([0, 0, 1], [0, 1, 0]),
                     "side": ([1, 0, 0], [0, 0, 1]),
                     "oblique": ([5, -7, 5], [0, 0, 1])}[view]
    return fitted_specimen_view(points, direction, up, radius)


def fitted_specimen_view(points, direction, up, radius):
    direction = np.asarray(direction, dtype=float)
    direction /= np.linalg.norm(direction)
    right = np.cross(up, direction)
    right /= np.linalg.norm(right)
    vertical = np.cross(direction, right)
    basis = np.column_stack([right, vertical, direction])
    projected = np.asarray(points) @ basis
    center = ((projected.min(0) + projected.max(0)) / 2) @ basis.T
    span = np.ptp(projected, axis=0) + 2 * radius
    return dict(position=(center + direction * 10).tolist(), target=center.tolist(), up=np.asarray(up).tolist(),
                width=float(span[0] * 1.15), height=float(span[1] * 1.15))


def rotated_specimen_view(points, camera, axis, angle, radius):
    from scipy.spatial.transform import Rotation
    if axis not in ("x", "y", "z") or not np.isfinite(angle) or abs(angle) > 3600:
        raise ValueError("Choose X, Y or Z and a finite rotation angle between -3600 and 3600 degrees.")
    # Orbit the camera inversely: the specimen appears to rotate positively
    # about its fixed simulation Cartesian axis, without changing any atoms.
    turn = Rotation.from_rotvec(-angle * np.eye(3)["xyz".index(axis)], degrees=True)
    direction = np.asarray(camera["position"]) - camera["target"]
    return fitted_specimen_view(points, turn.apply(direction), turn.apply(camera["up"]), radius)


def specimen_display_atoms(preview, periodic_axes):
    """Return display-only boundary copies and their original color/site indices."""
    points = np.asarray(preview["positions_nm"], dtype=float)
    cell = np.asarray(preview["cell_nm"], dtype=float)
    fractional = np.linalg.solve(cell.T, points.T).T
    boundary = np.any(np.isclose(fractional, 0., atol=1e-8, rtol=0) |
                      np.isclose(fractional, 1., atol=1e-8, rtol=0), axis=1)
    identity = lambda i: (preview["symbols"][i], preview["colors"][i])
    seen = {(tuple(np.round(fractional[i], 8)), identity(i)) for i in np.flatnonzero(boundary)}
    extra_points, extra_indices = [], []
    for shift in product(*[(-1, 0, 1) if periodic else (0,) for periodic in periodic_axes]):
        if not any(shift):
            continue
        mask = np.ones(len(points), dtype=bool)
        for axis, offset in enumerate(shift):
            if offset:
                mask &= np.isclose(fractional[:, axis], 0 if offset > 0 else 1, atol=1e-8, rtol=0)
        for index in np.flatnonzero(mask):
            key = (tuple(np.round(fractional[index] + shift, 8)), identity(index))
            if key in seen:
                continue
            seen.add(key)
            extra_points.append(points[index] + np.asarray(shift) @ cell)
            extra_indices.append(index)
    if len(extra_points):
        return np.concatenate([points, extra_points]), np.concatenate([np.arange(len(points)), extra_indices])
    return points.copy(), np.arange(len(points))


def specimen_periodic_axes(meta):
    if meta["method"] == "bloch":
        return (True, True, True)
    # A finite slab is only periodic transversely. Its exit face can be closed
    # as a display cell when the thickness is an integer number of repeat cells.
    details = meta.get("preview_preflight", meta.get("preflight", {}))
    repeat = details.get("orthogonal_cell_nm")
    if repeat is not None:
        count = np.linalg.norm(meta["preview"]["cell_nm"][2]) / np.linalg.norm(repeat[2])
        if count >= 1 and np.isclose(count, round(count), atol=1e-8, rtol=0):
            return (True, True, True)
    return (True, True, False)


class DynamicalWorkspace:
    def __init__(self, simulator, make_source, preview_colors=None, sector_colors=None, sector_script=""):
        self.simulator = simulator
        self.make_source = make_source
        self.preview_colors = preview_colors
        self.sector_colors = sector_colors
        self.sector_script = sector_script
        self.values = asdict(backend.SimulationSpec())
        self.values["source"] = make_source(simulator.library.get("FCC"))
        self.result = None
        self.job = None
        self.job_spec = None
        self.frame = 0
        self.diagnostics = ""
        self.refreshing = False
        self.sections = {}
        self.section_values = {}
        self.specimen_views = {}
        self.specimen_fit_points = None
        self.view_lock = asyncio.Lock()
        self.available = importlib.util.find_spec("abtem") is not None
        self.client = ui.context.client
        self.client.on_delete(self.dispose)
        self.build()

    def build(self):
        ui.add_css("""
        .saed-workspace { width:100%; padding:12px; gap:12px; }
        .saed-toolbar { width:100%; align-items:center; gap:8px; }
        .saed-layout { width:100%; display:grid; grid-template-columns:minmax(290px,350px) minmax(0,1fr); gap:16px; }
        .saed-controls { position:sticky; top:12px; align-self:start;
          height:var(--saed-controls-height,calc(100dvh - 110px)); max-height:calc(100dvh - 24px);
          overflow:auto; padding-right:6px; }
        .saed-controls .q-expansion-item__content { padding:8px 4px 16px; }
        .saed-fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; width:100%; }
        .saed-fields > * { min-width:0; }
        .saed-full { grid-column:1/-1; }
        .saed-results { min-width:0; width:100%; }
        .saed-results .q-tab-panels { background:transparent; width:100%; }
        .saed-results .q-tab-panel { padding:12px 0; min-width:0; }
        .saed-plot { width:100%; height:clamp(360px,64dvh,820px); }
        .saed-scene { width:100%; height:clamp(360px,64dvh,820px); border-radius:4px; }
        .saed-status { white-space:pre-wrap; overflow-wrap:anywhere; }
        @media(max-width:850px) { .saed-layout { grid-template-columns:minmax(0,1fr); }
          .saed-controls { position:static; height:auto; max-height:45dvh; } .saed-plot,.saed-scene { height:440px; } }
        """)
        with ui.column().classes("saed-workspace") as self.root:
            with ui.row().classes("saed-toolbar"):
                ui.button(icon="arrow_back", on_click=self.hide).props("flat round aria-label='Return to crystal viewer'").tooltip("Return to crystal viewer")
                ui.label("Dynamical SAED").classes("text-xl font-semibold")
                ui.space()
                ui.button("Open", icon="folder_open", on_click=lambda: self.project_dialog.open()).props("flat dense")
                ui.button("Save project", icon="save", on_click=self.save_project).props("flat dense")
                ui.button("New", icon="add", on_click=self.new_project).props("flat dense")
                ui.button(icon="help_outline", on_click=self.help_dialog).props("flat round").tooltip("Simulation methods and units")
            if not self.available:
                ui.label("abTEM is not installed in this Python environment.").classes("text-warning")
                ui.code('python -m pip install -e ".[abtem]"', language="bash")
            with ui.element("div").classes("saed-layout"):
                self.controls = ui.column().classes("saed-controls w-full gap-1")
                self.build_controls()
                with ui.column().classes("saed-results gap-2"):
                    with ui.row().classes("w-full items-center gap-2"):
                        self.prepare_button = ui.button("Prepare", icon="view_in_ar", on_click=lambda: self.start(True)).props("outline dense")
                        self.run_button = ui.button("Run", icon="play_arrow", on_click=lambda: self.start(False)).props("dense")
                        self.cancel_button = ui.button("Cancel", icon="stop", on_click=self.cancel).props("flat dense")
                        self.cancel_button.disable()
                        ui.space()
                        self.result_badge = ui.label("No calculation").classes("text-sm")
                        self.export_button = ui.button("Export", icon="download", on_click=lambda: self.export_dialog.open()).props("outline dense")
                        self.export_button.disable()
                    self.progress = ui.linear_progress(value=0, show_value=False).classes("w-full")
                    self.status = ui.label("Ready").classes("saed-status text-sm")
                    self.warnings = ui.label("").classes("saed-status text-warning text-sm")
                    self.occupancy_note = ui.label("").classes("saed-status text-sm")
                    with ui.tabs().classes("w-full") as self.tabs:
                        ui.tab("specimen", label="Specimen", icon="view_in_ar")
                        ui.tab("diffraction", label="Diffraction", icon="grain")
                        ui.tab("potential", label="Potential", icon="layers")
                        ui.tab("curves", label="Intensity curves", icon="show_chart")
                        ui.tab("reflections", label="Reflections", icon="table_chart")
                    with ui.tab_panels(self.tabs, value="specimen", animated=False).classes("w-full"):
                        with ui.tab_panel("specimen"):
                            with ui.row().classes("w-full items-center gap-2"):
                                self.view_buttons = []
                                for key, label, icon, tip in (
                                    ("beam", "Beam view", "filter_center_focus", "Look along the beam axis; detector x is right and y is up. Fit specimen to view."),
                                    ("side", "Side view", "view_sidebar", "Look from simulation +x, with specimen thickness along vertical z. Fit specimen to view."),
                                    ("oblique", "Oblique view", "view_in_ar", "Restore the fitted three-dimensional view."),
                                ):
                                    button = ui.button(label, icon=icon, on_click=lambda _, v=key: self.set_specimen_view(v)).props("outline dense").tooltip(tip)
                                    button.disable()
                                    self.view_buttons.append(button)
                            with ui.row().classes("w-full items-center gap-2"):
                                self.rotation_angle = ui.number("Rotation angle", value=90, min=-3600, max=3600, step=.01).props("outlined dense suffix=deg").classes("w-36")
                                self.rotation_angle.tooltip("Specimen preview only. Positive angles use the right-hand rule; negative angles reverse the rotation.")
                                for axis in "xyz":
                                    button = ui.button(f"Rotate along {axis.upper()}", icon="rotate_right",
                                                       on_click=lambda _, a=axis: self.rotate_specimen(a)).props("outline dense")
                                    button.tooltip(f"Rotate only the specimen view about simulation Cartesian {axis.upper()}, then fit it to view. Diffraction inputs/results are unchanged.")
                                    button.disable()
                                    self.view_buttons.append(button)
                            self.specimen_info = ui.label(self.values["source"]["name"]).classes("text-sm mb-2")
                            self.scene = SpecimenScene(grid=False, background_color="#101417", camera=ui.scene.orthographic_camera(size=7),
                                                  fps=20).classes("saed-scene")
                            with ui.expansion("Prepared cell", icon="straighten").classes("w-full") as self.cell_details:
                                self.cell_info = ui.label("").classes("text-sm whitespace-pre-wrap break-words")
                            self.cell_details.set_visibility(False)
                        with ui.tab_panel("diffraction"):
                            with ui.row().classes("w-full items-center gap-3"):
                                self.view_mode = ui.select({"indexed": "Indexed spots", "monochrome": "Single-color spots", "pixels": "Detector pixels"}, value="indexed", label="Display",
                                                           on_change=lambda _: self.render_result()).props("dense outlined").classes("w-48")
                                self.scale = ui.select({"log": "Logarithmic", "sqrt": "Square root", "linear": "Linear"}, value="log", label="Contrast",
                                                       on_change=lambda _: self.render_result()).props("dense outlined").classes("w-36")
                                self.floor = ui.number("Display floor", value=1e-8, min=1e-16, max=1.,
                                                       on_change=lambda _: self.render_result()).props("dense outlined step=any").classes("w-36")
                                self.central = ui.checkbox("Direct beam", value=True, on_change=lambda _: self.render_result())
                                self.labels = ui.checkbox("Indices", on_change=lambda _: self.render_result()).tooltip(
                                    "Label indexed Bragg positions, including over detector pixels. Diffuse pixels do not have unique Miller indices.")
                            with ui.row().classes("w-full items-center gap-4") as self.single_color_controls:
                                self.spot_color = ui.color_input("Spot color", value=SINGLE_COLOR_DEFAULT, preview=True,
                                                                on_change=lambda _: self.render_result()).props("dense outlined").classes("w-48")
                                with ui.column().classes("gap-1").style("width:260px;max-width:100%"):
                                    ui.label("Spot size scaling effect").classes("text-sm")
                                    self.spot_size_scaling = ui.slider(min=0, max=1, step=.01, value=.3,
                                                                      on_change=lambda _: self.render_result()).props("label-always").classes("w-full")
                                    self.spot_size_scaling.tooltip("Zero gives equal spot diameters; one gives full intensity-dependent size variation. Brightness, the display floor, and calculated intensities are unchanged.")
                            self.single_color_controls.set_visibility(False)
                            self.pattern = ui.plotly(self.plot_data(self.empty_figure())).classes("saed-plot")
                            self.frame_slider = ui.slider(min=0, max=1, step=1, value=0, on_change=self.change_frame).classes("w-full")
                            self.frame_label = ui.label("").classes("text-sm")
                        with ui.tab_panel("potential"):
                            self.potential_label = ui.label("No potential projection").classes("text-sm")
                            self.potential = ui.plotly(self.plot_data(self.empty_figure())).classes("saed-plot")
                        with ui.tab_panel("curves"):
                            self.reflections = ui.select({}, value=[], multiple=True, label="Reflections", on_change=lambda _: self.render_curves()).props("outlined dense use-chips").classes("w-full")
                            self.curves = ui.plotly(self.plot_data(self.empty_figure())).classes("saed-plot")
                        with ui.tab_panel("reflections"):
                            self.table = ui.table(columns=[{"name": k, "label": label, "field": k, "sortable": True} for k, label in
                                (("hkl", "h k l"), ("intensity", "Intensity / incident beam"), ("qx", "qx (1/nm)"), ("qy", "qy (1/nm)"), ("qz", "qz (1/nm)"))],
                                rows=[], row_key="hkl", pagination=20).classes("w-full")
                            self.table_note = ui.label("").classes("text-sm")
                    with ui.expansion("Job log", icon="terminal").classes("w-full") as self.job_log:
                        self.job_message = ui.label("").classes("saed-status w-full")
                        with ui.expansion("Technical details", icon="code").classes("w-full") as self.log_details:
                            self.log_text = ui.textarea(value="").props("readonly outlined rows=10").classes("w-full")
            self.build_dialogs()
        if not self.available:
            self.prepare_button.disable()
            self.run_button.disable()
        self.timer = ui.timer(.5, self.poll)
        self.tabs.on_value_change(self.resize_plots)
        ui.timer(.5, self.resize_plots, once=True)

    def build_controls(self):
        self.section_values = {name: section.value for name, section in self.sections.items()}
        self.sections = {}
        self.controls.clear()
        with self.controls:
            with self.section("Specimen & beam", "science", True):
                with ui.element("div").classes("saed-fields"):
                    name = self.values["source"]["name"]
                    self.crystal_select = ui.select(self.crystal_options(), value=name, label="Crystal", on_change=self.change_crystal).props("dense outlined").classes("saed-full")
                    ui.button("Load crystal", icon="upload_file", on_click=lambda: self.cif_dialog.open()).props("outline dense").classes("saed-full").tooltip("Load a CIF into the shared crystal library and select it for this experiment.")
                    self.select("method", "Method", {"bloch": "Bloch waves", "multislice": "Multislice"}, full=True, rebuild=True)
                    self.text("zone", "Zone [u,v,w]", "Three direct-lattice indices, separated by commas. This direction is aligned with the incident beam.")
                    self.text("horizontal", "Horizontal [u,v,w]", "Optional projected lattice direction along detector x. Leave blank for an automatic orientation.")
                    self.number("roll_deg", "Roll", -3600, 3600, "deg")
                    self.number("voltage_kv", "Voltage", 20, 1000, "kV")
                    self.number("thickness_nm", "Thickness", .01, 1000, "nm").set_enabled(self.values["experiment"] != "thickness")
                    self.select("parametrization", "Potential", {"lobato": "Lobato", "kirkland": "Kirkland"})
            with self.section("Experiment", "timeline"):
                with ui.element("div").classes("saed-fields"):
                    self.select("experiment", "Experiment", {"single": "Single pattern", "thickness": "Thickness series", "rotation": "Rotation series", "precession": "Precession average"}, full=True, rebuild=True)
                    experiment = self.values["experiment"]
                    if experiment in {"thickness", "rotation"}:
                        unit = "nm" if experiment == "thickness" else "deg"
                        self.number("series_start", "Start", 0 if experiment == "thickness" else -180, 1000 if experiment == "thickness" else 180, unit)
                        self.number("series_stop", "Stop", 0 if experiment == "thickness" else -180, 1000 if experiment == "thickness" else 180, unit)
                        self.number("series_count", "Samples", 2, 101, integer=True)
                    if experiment == "rotation":
                        self.select("rotation_axis", "Lab rotation axis", {"x": "x", "y": "y", "z": "z"})
                    if experiment == "precession":
                        self.number("precession_mrad", "Cone semi-angle", 0, 17 if self.values["method"] == "multislice" else 100, "mrad")
                        self.number("precession_steps", "Azimuth samples", 3, 180, integer=True)
            with self.section("Calculation", "tune"):
                with ui.element("div").classes("saed-fields"):
                    if self.values["method"] == "bloch":
                        self.number("g_max_inv_nm", "Beam cutoff |g|", 1, 100, "1/nm", tip="Maximum reciprocal vector magnitude. The structure-factor cutoff is twice this value to retain beam-to-beam coupling.")
                        self.number("sg_max_inv_nm", "Excitation cutoff", .001, 10, "1/nm", step=.001, tip="Maximum excitation error for beams included in the coupled Bloch-wave calculation.")
                        self.select("centering", "Centering", {k: k for k in ("P", "auto", "F", "I", "A", "B", "C")}, full=True)
                    else:
                        self.number("sampling_angstrom", "XY sampling", .02, 1, "\u00c5")
                        self.number("slice_angstrom", "Slice thickness", .05, 10, "\u00c5")
                        self.number("repeat_x", "Repeat x", 1, 20, integer=True)
                        self.number("repeat_y", "Repeat y", 1, 20, integer=True)
                        self.number("max_angle_mrad", "Detector semi-angle", 1, 250, "mrad", tip="Angular range from the direct beam to the detector edge along x/y. Increase it to record higher-angle spots; sufficiently fine XY sampling is also required. This is not the illumination convergence angle.")
                        self.select("projection", "Projection", {"finite": "Finite", "infinite": "Infinite"})
                        self.number("max_repetitions", "Cell search limit", 1, 12, integer=True)
                        self.number("max_transform_percent", "Affine tolerance", 0, 5, "%")
                        self.check("allow_transform", "Allow cell adjustment", "Enable this only to permit extra affine strain/rotation within the tolerance. Prepare shows the resulting cells and adjustment.")
            with self.section("Thermal & site disorder", "blur_on"):
                with ui.element("div").classes("saed-fields"):
                    self.check("thermal", "Thermal displacements", "Multislice averages frozen-phonon intensities; Bloch waves applies Debye-Waller damping to the coherent potential. Neither produces energy-resolved phonon spectra.")
                    self.number("sigma_angstrom", "RMS displacement", 0, 1, "\u00c5", tip="Standard deviation along each Cartesian direction, not a temperature or a crystallographic B factor.")
                    self.number("configurations", "Configurations", 1, 128, integer=True, tip="Number of independent whole-specimen thermal/chemical snapshots. Multislice averages their diffraction intensities, not their atomic positions or wave amplitudes.").set_enabled(self.values["method"] == "multislice")
                    sigma_text = self.values["element_sigmas"]
                    if not isinstance(sigma_text, str):
                        sigma_text = json.dumps(sigma_text)
                    sigma = ui.textarea("Element RMS overrides (\u00c5, JSON)", value=sigma_text, on_change=lambda e: self.set_value("element_sigmas", e.value)).props("dense outlined autogrow").classes("saed-full")
                    sigma.tooltip('Optional per-element RMS in \u00c5, e.g. {"Ni": 0.08}. Triplets refer to the prepared simulation Cartesian x/y/z axes, not the original crystallographic axes.')
                    self.number("seed", "Random seed", 0, 2**31-1, integer=True, tip="Repeat the same random snapshots with the same specimen and settings. Different configuration numbers still use different random draws.").set_enabled(self.values["method"] == "multislice")
            with self.section("Compute limits", "memory"):
                with ui.element("div").classes("saed-fields"):
                    self.number("workers", "CPU workers", 1, backend.MAX_WORKERS, integer=True,
                                tip="Up to 16 workers. More workers can help parallel tasks but also increase memory use; exceeding available CPU capacity can slow a job down.")
                    self.number("memory_mb", "Memory budget", 128, backend.MAX_MEMORY_MB, "MB", integer=True,
                                tip="Preflight allowance, up to 10240 MB; not a reservation or a hard operating-system RAM limit. Keep below available RAM. Raising it alone does not accelerate a calculation.")
                    self.number("max_beams", "Bloch beam limit", 10, 6000, integer=True)
                    self.select("precision", "Precision", {"float64": "64 bit", "float32": "32 bit"})

    def section(self, name, icon, default=False):
        section = ui.expansion(name, icon=icon, value=self.section_values.get(name, default)).classes("w-full")
        self.sections[name] = section
        return section

    def number(self, key, label, low, high, unit=None, integer=False, tip=None, step=.01):
        # Omitting step makes browsers use 1, invalidating fractional defaults.
        widget = ui.number(label, value=self.values[key], min=low, max=high, step=1 if integer else step,
                           on_change=lambda e: self.set_value(key, e.value)).props("outlined dense").classes("w-full")
        if unit:
            widget.props(f'suffix="{unit}"')
        if tip:
            widget.tooltip(tip)
        return widget

    def select(self, key, label, options, full=False, rebuild=False):
        return ui.select(options, value=self.values[key], label=label,
                         on_change=lambda e: self.set_value(key, e.value, rebuild)).props("outlined dense").classes("w-full" + (" saed-full" if full else ""))

    def text(self, key, label, tip):
        value = self.values[key]
        text = ",".join(f"{n:g}" for n in value) if isinstance(value, list) else (value or "")
        return ui.input(label, value=text, on_change=lambda e: self.set_value(key, e.value)).props("outlined dense").classes("w-full").tooltip(tip)

    def check(self, key, label, tip):
        return ui.checkbox(label, value=self.values[key], on_change=lambda e: self.set_value(key, e.value)).classes("saed-full").tooltip(tip)

    def set_value(self, key, value, rebuild=False):
        self.values[key] = value
        self.mark_stale()
        if rebuild:
            self.build_controls()

    def mark_stale(self):
        if self.result:
            self.result_badge.set_text("Inputs changed; result unchanged")

    def spec(self):
        data = copy.deepcopy(self.values)
        for key in ("zone", "horizontal"):
            if not isinstance(data[key], list):
                data[key] = direction(data[key] or "", optional=key == "horizontal")
        if isinstance(data["element_sigmas"], str):
            data["element_sigmas"] = json.loads(data["element_sigmas"] or "{}")
        return backend.SimulationSpec.from_dict(data)

    def change_crystal(self, event):
        if event.value not in self.simulator.library.definitions:
            return
        self.values["source"] = self.make_source(self.simulator.library.get(event.value))
        self.mark_stale()
        self.specimen_info.set_text(f"{event.value}: specimen preparation pending")

    def crystal_options(self):
        names = {n: n for n in self.simulator.library.options() if n in self.simulator.library.definitions}
        # Projects can contain a self-contained specimen not in the local library.
        name = self.values["source"]["name"]
        names.setdefault(name, name)
        return names

    def refresh_crystal_options(self):
        # Refresh only the choices, without replacing a loaded project snapshot,
        # changing the selected specimen, or disturbing an in-flight calculation.
        self.crystal_select.set_options(self.crystal_options())

    def build_dialogs(self):
        with ui.dialog() as self.cif_dialog, ui.card().classes("w-96 max-w-full"):
            ui.label("Load CIF").classes("text-lg")
            ui.upload(label="Choose a .cif file", on_upload=self.import_cif, auto_upload=True, max_file_size=25_000_000).props('accept=".cif"').classes("w-full")
            ui.button("Cancel", on_click=self.cif_dialog.close).props("flat")
        with ui.dialog() as self.project_dialog, ui.card().classes("w-96 max-w-full"):
            ui.label("Open SAED project").classes("text-lg")
            ui.upload(on_upload=self.import_project, auto_upload=True, max_file_size=backend.MAX_PROJECT_BYTES).props('accept=".zip,.saed"').classes("w-full")
            ui.button("Cancel", on_click=self.project_dialog.close).props("flat")
        with ui.dialog() as self.export_dialog, ui.card().classes("w-96 max-w-full"):
            ui.label("Export result").classes("text-lg")
            self.export_name = ui.input("File name base", value="saed").props("outlined dense").classes("w-full")
            self.export_format = ui.select({"png": "Current diffraction image (PNG)", "csv": "All indexed intensities (CSV)",
                                           "npz": "Raw numerical arrays (NPZ)", "project": "Experiment + result (ZIP)", "python": "Python recipe"},
                                          value="png", label="Format").props("outlined dense").classes("w-full")
            self.export_dpi = ui.number("Image quality", value=300, min=72, max=1200, step=1).props("outlined dense suffix=dpi").classes("w-full")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=self.export_dialog.close).props("flat")
                ui.button("Save as", icon="save", on_click=self.export_result)

    def help_dialog(self):
        with ui.dialog() as dialog, ui.card().classes("w-[700px] max-w-full"):
            ui.label("Dynamical SAED").classes("text-lg font-semibold")
            ui.markdown("""**Bloch waves** couples reciprocal-lattice beams in a periodic crystal. Average site occupancies and Debye-Waller damping describe the coherent average potential; they do not include diffuse scattering.

**Multislice** propagates a plane wave through a finite-thickness, laterally periodic slab. Frozen phonons and sampled chemical configurations are averaged as **intensities**, not amplitudes. Cell orthogonalization never silently applies an appreciable affine adjustment.

**Occupancies are handled automatically.** For multislice, CrysDiS independently samples elements or vacancies at mixed/partially occupied sites before abTEM calculates each pattern. Configurations sets the number of whole-specimen snapshots whose intensities are averaged. Thermal displacements use abTEM's built-in FrozenPhonons and the same configuration count, not an extra nested ensemble. Fully occupied ordered structures with thermal displacements off run once. Increase Configurations to check convergence; a fixed seed reproduces the same ensemble. Bloch waves uses the occupancy-weighted periodic potential, without chemical sampling.

**Specimen colors and counts.** Colored sectors show each site's composition; gray sectors denote vacancies. They are a display convention, not fractional atoms in a sampled specimen. Site counts exclude display-only periodic boundary copies. Occupancy-weighted element counts give expected composition; sampled element/vacancy counts fluctuate. The simulation uses unique periodic sites in x/y and a finite thickness cut in z, never the extra balls used to close the preview's boundary faces.

Specimen boundary copies are display-only and never enter the scattering calculation. Bloch unit cells are closed on all faces; multislice slabs are closed transversely, and along z only for an integer number of repeat cells. View shortcuts and Cartesian rotation buttons change only the preview camera, not the simulated specimen orientation or diffraction results.

**Allow cell adjustment** permits an additional affine strain/rotation within the selected tolerance, not the formation of an exact orthogonal supercell. For example, a hexagonal lattice can have a rectangular supercell without strain even with this option off. **Prepared cell** reports the original cell, beam-oriented reference, orthogonal repeat cell, final slab and affine matrix. The reported adjustment is the largest absolute component of A minus the identity, expressed as a percentage, not a principal-strain measurement.

The log displays affine deviations below 1e-12 from the identity as zero (below 1e-10% adjustment). This only suppresses floating-point round-off in the log; saved matrices and simulation inputs retain their full precision. The separate preparation safety tolerance with cell adjustment off remains 0.0001%, plus a 1e-7 percentage-point comparison margin. Exceeding the allowed tolerance stops that job with an error, retains the previous completed result, and does not automatically switch methods or permit strain.

Lengths in the specimen and thickness controls are **nm**; sampling, slices and RMS displacements are **angstroms**. Reciprocal cutoffs are **1/nm**, without a 2-pi factor. RMS is a per-Cartesian-direction displacement, not temperature. Imported CIF displacement parameters are not applied automatically.

Contrast, direct-beam visibility and the display floor only affect visualization. Hover values, curves, CSV and NPZ retain calculated intensities relative to the incident beam. Multislice pixel data preserve diffuse scattering; indexed spots are an integration of those pixels.

**Indices** in detector-pixel view overlays indexed Bragg positions above the display floor; diffuse pixels do not have unique Miller indices. Coincident projected reflections share a label. Hover intensities use three decimal places, with scientific notation below 0.01; saved numerical data retain full precision.

Converge the reciprocal/excitation cutoffs for Bloch waves, or sampling/slices/cell size/configuration count for multislice. Memory estimates are safeguards, not guaranteed peak-RAM limits. A saved project includes the structure, calculation settings, software versions and optional raw results; the Python recipe requires the CrysDiS abTEM backend.
""")
            ui.link("abTEM documentation", "https://abtem.github.io/doc/intro.html", new_tab=True)
            ui.button("Close", on_click=dialog.close).props("flat")
        dialog.open()

    async def import_cif(self, event):
        try:
            if self.job:
                raise ValueError("Cancel the current job before changing the specimen.")
            definition = await self.simulator.load_cif_upload(event, open_panel=False)
            if definition is None:
                return
            self.refresh_crystal_options()
            self.crystal_select.set_value(definition.name)
            self.cif_dialog.close()
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    async def import_project(self, event):
        try:
            if self.job:
                raise ValueError("Cancel the current job before opening a project.")
            spec, result = await asyncio.to_thread(backend.read_project, await event.file.read())
            self.values = asdict(spec)
            self.result = result
            self.frame = 0
            self.build_controls()
            self.project_dialog.close()
            if result:
                self.accept_result(*result)
                self.mark_stale() if asdict(spec) != result[0]["spec"] else None
            else:
                self.clear_result()
                self.status.set_text("Project loaded")
        except Exception as exc:
            ui.notify(f"Cannot open project: {exc}", type="negative")

    def new_project(self):
        if self.job:
            ui.notify("Cancel the current job first.", type="warning")
            return
        with ui.dialog() as dialog, ui.card():
            ui.label("Discard this experiment and start a new one?")
            with ui.row():
                ui.button("Cancel", on_click=dialog.close).props("flat")
                def reset():
                    self.values = asdict(backend.SimulationSpec(source=self.make_source(self.simulator.library.get("FCC"))))
                    self.build_controls()
                    self.clear_result()
                    dialog.close()
                ui.button("New experiment", on_click=reset)
        dialog.open()

    def clear_result(self):
        self.result = None
        self.frame = 0
        self.scene.clear()
        self.specimen_views = {}
        self.specimen_fit_points = None
        self.job_message.set_text("")
        self.occupancy_note.set_text("")
        self.log_text.set_value("")
        self.diagnostics = ""
        for button in self.view_buttons:
            button.disable()
        self.cell_details.set_visibility(False)
        self.result_badge.set_text("No calculation")
        self.status.set_text("Ready")
        self.warnings.set_text("")
        self.specimen_info.set_text(self.values["source"]["name"])
        self.export_button.disable()
        self.table.rows = []
        self.table.update()
        for widget in (self.pattern, self.potential, self.curves):
            widget.update_figure(self.plot_data(self.empty_figure()))
        self.frame_slider.set_visibility(False)
        self.frame_label.set_text("")
        self.table_note.set_text("")

    def start(self, prepare_only=False):
        try:
            if self.job:
                return
            self.job_spec = self.spec()
            self.job = SimulationJob(self.job_spec, prepare_only)
            self.controls.props("inert").style("opacity:0.6")
            self.run_button.disable()
            self.prepare_button.disable()
            self.cancel_button.enable()
            self.status.set_text("Starting abTEM")
            self.progress.set_value(0)
            self.warnings.set_text("")
            self.occupancy_note.set_text("")
            self.job_message.set_text("Preparing specimen..." if prepare_only else "Calculation running...")
            self.log_text.set_value("")
            self.log_details.set_value(False)
        except Exception as exc:
            self.show_job_error(str(exc))

    def show_job_error(self, message):
        self.status.set_text(message)
        self.job_message.set_text(message)
        self.job_log.set_value(True)
        ui.notify(message.split("\n", 1)[0], type="negative")

    async def poll(self):
        job = self.job
        if job is None or job.closed:
            return
        try:
            status = job.poll()
            self.progress.set_value(status.get("progress", 0))
            elapsed = time.monotonic() - job.started
            self.status.set_text(f"{status['stage']}  |  {elapsed:.0f} s")
            if status["state"] not in {"complete", "error"}:
                return
            if job.process.poll() is None:
                return
            self.diagnostics = job.diagnostics()
            self.log_text.set_value(self.diagnostics or "No warnings from the calculation worker.")
            if status["state"] == "error":
                self.show_job_error(status["stage"])
            else:
                meta, arrays = job.result()
                if meta["prepared_only"]:
                    self.render_specimen(meta)
                    self.tabs.set_value("specimen")
                    self.status.set_text("Specimen prepared")
                else:
                    self.accept_result(meta, arrays)
                self.warnings.set_text("\n".join(meta.get("warnings", [])))
                self.job_message.set_text(("Specimen prepared successfully." if meta["prepared_only"] else "Calculation completed successfully.")
                                          + " " + meta.get("occupancy_summary", ""))
            self.finish_job()
        except Exception as exc:
            self.show_job_error(f"Unable to read job result: {exc}")
            self.finish_job()

    def finish_job(self):
        if self.job:
            self.job.close()
            self.job = None
        self.controls.props(remove="inert").style("opacity:1")
        self.run_button.set_enabled(self.available)
        self.prepare_button.set_enabled(self.available)
        self.cancel_button.disable()

    def cancel(self):
        self.finish_job()
        self.status.set_text("Cancelled; previous result retained")

    def dispose(self):
        if self.job:
            self.job.close()
            self.job = None
        self.timer.cancel()

    def show(self):
        self.refresh_crystal_options()
        self.simulator.viewer_header.set_visibility(False)
        self.simulator.viewer_shell.set_visibility(False)
        self.root.set_visibility(True)

    def hide(self):
        self.root.set_visibility(False)
        self.simulator.viewer_header.set_visibility(True)
        self.simulator.viewer_shell.set_visibility(True)

    def empty_figure(self):
        fig = go.Figure()
        fig.update_layout(template="plotly_dark" if self.simulator.theme.dark else "plotly_white", margin=dict(l=55,r=25,t=25,b=50),
                          paper_bgcolor="rgba(0,0,0,0)", uirevision="saed")
        return fig

    @staticmethod
    def plot_data(figure):
        return {**figure.to_plotly_json(), "config": {"responsive": False, "displaylogo": False}}

    async def resize_plots(self, _event=None):
        # NiceGUI's default Plotly observer also resizes hidden tab contents.
        # Replace it for these plots so hiding a tab cannot reject a resize promise.
        await asyncio.sleep(.15)
        ui.run_javascript(f"""
            const controls = getHtmlElement({self.controls.id});
            const root = getHtmlElement({self.root.id});
            if (controls && root) {{
                if (!controls.saedResize) {{
                    let frame;
                    const fit = () => {{
                        if (!controls.isConnected || !controls.getClientRects().length || window.innerWidth <= 850) return;
                        const top = Math.max(12, controls.getBoundingClientRect().top);
                        const bottom = Math.min(window.innerHeight - 12, controls.parentElement.getBoundingClientRect().bottom);
                        controls.style.setProperty('--saed-controls-height', Math.max(120, bottom - top) + 'px');
                    }};
                    const schedule = () => {{cancelAnimationFrame(frame); frame = requestAnimationFrame(fit);}};
                    const observer = new ResizeObserver(schedule);
                    observer.observe(root);
                    observer.observe(controls);
                    window.addEventListener('resize', schedule, {{passive:true}});
                    window.addEventListener('scroll', schedule, {{passive:true}});
                    const removal = new MutationObserver(() => {{
                        if (root.isConnected) return;
                        observer.disconnect(); removal.disconnect(); cancelAnimationFrame(frame);
                        window.removeEventListener('resize', schedule);
                        window.removeEventListener('scroll', schedule);
                    }});
                    removal.observe(document.body, {{childList:true, subtree:true}});
                    controls.saedResize = schedule;
                }}
                controls.saedResize();
            }}
            for (const id of {json.dumps([self.pattern.id, self.potential.id, self.curves.id])}) {{
                const component = getElement(id);
                if (!component?.Plotly || !component.$el?.isConnected) continue;
                const el = component.$el;
                const resize = () => {{
                    if (!el.isConnected || !el.clientWidth || !el.clientHeight || !el.getClientRects().length) return;
                    component.Plotly.Plots.resize(el).catch(error => {{
                        if (el.isConnected && el.getClientRects().length) console.warn(error);
                    }});
                }};
                if (!component.saedResizeInstalled) {{
                    component.resizeObserver?.disconnect();
                    component.resizeObserver = new ResizeObserver(resize);
                    component.resizeObserver.observe(el);
                    component.saedResizeInstalled = true;
                }}
                resize();
            }}
            const scene = getElement({self.scene.id});
            if (scene?.$el.clientWidth && scene.$el.clientHeight) {{
                scene.resize();
                scene.saedFit?.();
            }}
        """)

    def set_specimen_view(self, view):
        if view not in self.specimen_views:
            return
        self.apply_specimen_view(self.specimen_views[view])

    async def rotate_specimen(self, axis):
        if self.specimen_fit_points is None:
            return
        try:
            angle = float(self.rotation_angle.value)
            async with self.view_lock:
                points = self.specimen_fit_points
                camera = await ui.run_javascript(f"""
                    const scene = getElement({self.scene.id});
                    return {{position: scene.camera.position.toArray(), up: scene.camera.up.toArray(),
                             target: scene.controls.target.toArray()}};
                """)
                if points is not self.specimen_fit_points:
                    return
                fit = rotated_specimen_view(points, camera, axis, angle, self.specimen_radius)
                self.apply_specimen_view(fit)
                # Let NiceGUI finish the camera update before a queued click reads it.
                await ui.run_javascript(f"""
                    const scene = getElement({self.scene.id});
                    await new Promise(resolve => {{
                        const done = () => scene?.camera_tween?.isPlaying() ? requestAnimationFrame(done) : resolve();
                        requestAnimationFrame(done);
                    }});
                """)
        except (TypeError, ValueError):
            ui.notify("Enter a finite rotation angle between -3600 and 3600 degrees.", type="warning")
        except Exception as exc:
            ui.notify(f"Unable to rotate the specimen view: {exc}", type="negative")

    def apply_specimen_view(self, fit):
        x, y, z = fit["position"]
        tx, ty, tz = fit["target"]
        ux, uy, uz = fit["up"]
        self.scene.move_camera(x=x, y=y, z=z, look_at_x=tx, look_at_y=ty, look_at_z=tz,
                               up_x=ux, up_y=uy, up_z=uz, duration=0)
        # Fit projected dimensions, not slab thickness. Defer when the tab is hidden.
        ui.run_javascript(f"""
            const scene = getElement({self.scene.id});
            if (scene) {{
                scene.saedViewFit = {json.dumps(fit)};
                scene.saedFitPending = true;
                if (!scene.saedFit) {{
                    scene.saedFit = () => {{
                        if (!scene.saedFitPending || !scene.camera || !scene.$el.clientWidth ||
                            !scene.$el.clientHeight || !scene.$el.getClientRects().length) return;
                        scene.resize();
                        const fit = scene.saedViewFit;
                        scene.camera.zoom = Math.min(
                            (scene.camera.right - scene.camera.left) / fit.width,
                            (scene.camera.top - scene.camera.bottom) / fit.height);
                        scene.camera.updateProjectionMatrix();
                        scene.saedFitPending = false;
                    }};
                }}
                scene.saedFit();
            }}
        """)

    def render_specimen(self, meta):
        preview = meta["preview"]
        self.occupancy_note.set_text(meta.get("occupancy_summary", ""))
        cell = np.asarray(preview["cell_nm"])
        vertices = np.asarray(list(product((0, 1), repeat=3))) @ cell
        points, original_indices = specimen_display_atoms(preview, specimen_periodic_axes(meta))
        all_points = np.concatenate([vertices, points])
        center = (all_points.max(0) + all_points.min(0)) / 2
        scale = 4 / max(float(np.ptp(all_points, axis=0).max()), 1e-6)
        radius = min(.035 * scale, .3)
        self.scene.clear()
        self.scene.sector_script = self.sector_script
        atom_colors = self.preview_colors(preview, meta["spec"]["source"]) if self.preview_colors else preview["colors"]
        atom_colors = [atom_colors[index] for index in original_indices]
        sector_styles = self.specimen_sector_colors(preview, meta["spec"]["source"])
        atom_sectors = [sector_styles[index] for index in original_indices]
        with self.scene:
            scaled = (points - center) * scale
            if len(points) > 500:
                group = self.scene.group()
                self.scene.atom_batch = specimen_atom_batch(group.id, scaled, atom_colors, atom_sectors, radius)
            else:
                for p, color, sectors in zip(scaled, atom_colors, atom_sectors):
                    atom = self.scene.sphere(radius, 16, 12).material(color).move(*p)
                    if len(sectors) > 1:
                        self.scene.atom_sectors[atom.id] = sectors
            bits = list(product((0, 1), repeat=3))
            for i, a in enumerate(bits):
                for j, b in enumerate(bits):
                    if j > i and sum(x != y for x, y in zip(a, b)) == 1:
                        self.scene.line(((vertices[i]-center)*scale).tolist(), ((vertices[j]-center)*scale).tolist()).material("#91a4b3")
        self.scene.apply_atom_batch()
        self.specimen_fit_points = (all_points - center) * scale
        self.specimen_radius = radius
        self.specimen_views = {view: specimen_view(self.specimen_fit_points, view, radius)
                              for view in ("beam", "side", "oblique")}
        for button in self.view_buttons:
            button.enable()
        self.set_specimen_view("oblique")
        details = meta.get("preview_preflight", meta.get("preflight", {}))
        count_label = (f"{preview['atom_count']} sites; {preview['expected_atom_count']:.6g} atoms (occupancy-weighted)"
                       if preview.get("disordered") else f"{preview['atom_count']} atoms")
        count_label += " in reference cell" if meta["method"] == "bloch" else " in slab"
        info = f"{meta['spec']['source']['name']} | {count_label} | cell {', '.join(f'{v:.4g}' for v in np.linalg.norm(cell,axis=1))} nm"
        count = len(preview["positions_nm"])
        if count < preview["atom_count"]:
            noun = "sites" if preview.get("disordered") else "atoms"
            info += f" | saved partial preview: {count} of {preview['atom_count']} {noun}; Prepare again to show all atoms"
        else:
            info += " | all sites displayed"
        if len(points) > count:
            info += f" | {len(points) - count} display-only boundary copies"
        if "beams" in details:
            info += f" | {details['beams']} beams"
        if "grid" in details:
            info += f" | grid {details['grid'][0]} x {details['grid'][1]} | {details['slices']} slices"
        if meta["spec"]["experiment"] == "rotation":
            info += f" | prepared orientation: {meta.get('preview_angle_deg',0):g} deg"
        self.specimen_info.set_text(info)
        self.render_cell_details(meta, details, cell)

    def specimen_sector_colors(self, preview, source):
        if not self.sector_colors or not self.sector_script or "source_indices" not in preview:
            return [[] for _ in preview["symbols"]]
        sites = source["sites"]
        source_preview = dict(symbols=[s["symbol"] for s in sites], source_indices=list(range(len(sites))))
        colors = (self.preview_colors(source_preview, source) if self.preview_colors else
                  [s.get("color", "#B8B8B8") for s in sites])
        groups = backend.site_component_indices(source)
        styles = {}
        for index in set(preview["source_indices"]):
            styles[index] = self.sector_colors(tuple((sites[i]["symbol"], sites[i].get("occupancy", 1.), colors[i])
                                                    for i in groups[index]))
        return [styles[index] for index in preview["source_indices"]]

    def render_cell_details(self, meta, details, cell):
        cells = [("Original crystallographic cell", np.asarray(meta["spec"]["source"]["cell_angstrom"]) / 10)]
        for key, label in (("oriented_cell_nm", "Beam-oriented reference cell"),
                           ("orthogonal_cell_nm", "Orthogonal repeat cell (before slab repeats/cut)")):
            if key in details:
                cells.append((label, np.asarray(details[key])))
        cells.append(("Displayed simulation cell", cell))
        lines = []
        for label, matrix in cells:
            lengths = np.linalg.norm(matrix, axis=1)
            angles = [np.rad2deg(np.arccos(np.clip(np.dot(matrix[i], matrix[j]) / (lengths[i] * lengths[j]), -1, 1)))
                      for i, j in ((1, 2), (0, 2), (0, 1))]
            lines.append(f"{label}:\n  a, b, c = {', '.join(f'{v:.6g}' for v in lengths)} nm"
                         f"; alpha, beta, gamma = {', '.join(f'{v:.6g}' for v in angles)} deg")
        if "affine_matrix" in details:
            matrix, change = displayed_affine(details["affine_matrix"], details["affine_adjustment_percent"])
            lines.append(f"Affine adjustment (max |A - I|): {change:.6g}%")
            lines.append("A =\n" + "\n".join("  " + ", ".join(f"{v:.13g}" for v in row) for row in matrix))
        counts = meta["preview"].get("element_counts", {})
        if counts:
            scope = "reference cell" if meta["method"] == "bloch" else "slab"
            lines.append("Element counts (occupancy-weighted; boundary copies excluded): "
                         + ", ".join(f"{element}: {count:.6g}" for element, count in counts.items()) + f" [{scope}]")
        if meta.get("configuration_atom_counts"):
            counts = [n for orientation in meta["configuration_atom_counts"] for n in orientation]
            lines.append(f"Actual atoms per sampled slab: {min(counts)} to {max(counts)}; mean {np.mean(counts):.6g}")
        if meta.get("occupancy_summary"):
            lines.append(meta["occupancy_summary"])
        self.cell_info.set_text("\n".join(lines))
        self.cell_details.set_visibility(True)

    def accept_result(self, meta, arrays):
        backend.validate_result(meta, arrays)
        previous_mode = self.view_mode.value if self.result is not None or self.view_mode.value == "monochrome" else None
        self.refreshing = True
        self.result = (meta, arrays)
        self.frame = 0
        self.frame_slider.props(f"max={max(1,len(meta['frames'])-1)}")
        self.frame_slider.set_value(0)
        self.frame_slider.set_visibility(len(meta["frames"]) > 1)
        self.render_specimen(meta)
        modes = {"indexed": "Indexed spots", "monochrome": "Single-color spots",
                 **({"pixels": "Detector pixels"} if "pixels_0" in arrays else {})}
        self.view_mode.set_options(modes, value=previous_mode if previous_mode in modes else
                                   ("pixels" if "pixels_0" in arrays else "indexed"))
        options = {str(i): "(" + ",".join(str(int(n)) for n in hkl) + ")" for i, hkl in enumerate(arrays["hkl"])}
        order = np.argsort(arrays["intensities"].max(0))[::-1]
        initial = [str(i) for i in order if np.any(arrays["hkl"][i])][:3]
        self.reflections.set_options(options, value=initial)
        self.export_name.set_value(self.safe_name(meta["spec"]["source"]["name"]) + "_saed")
        self.export_button.enable()
        self.result_badge.set_text(f"{meta['method'].capitalize()} | {len(meta['frames'])} frame(s)")
        self.status.set_text(f"Complete in {meta.get('elapsed_seconds',0):g} s")
        self.refreshing = False
        self.render_result()
        self.render_curves()
        self.render_potential()
        self.tabs.set_value("diffraction")

    def change_frame(self, event):
        if self.result:
            self.frame = min(max(0, int(event.value)), len(self.result[0]["frames"])-1)
            self.render_result()

    def render_result(self):
        if self.refreshing:
            return
        monochrome = self.view_mode.value == "monochrome"
        self.single_color_controls.set_visibility(monochrome)
        if not self.result:
            return
        meta, arrays = self.result
        i = self.frame
        floor = max(float(self.floor.value or 1e-8), 1e-16)
        fig = self.empty_figure()
        if self.view_mode.value == "pixels" and f"pixels_{i}" in arrays:
            raw = arrays[f"pixels_{i}"].copy()
            qx, qy = arrays[f"qx_{i}"], arrays[f"qy_{i}"]
            if not self.central.value:
                raw[np.argmin(abs(qx)), np.argmin(abs(qy))] = 0
            z = display_values(raw, self.scale.value, floor)
            fig.add_trace(go.Heatmap(x=qx.tolist(), y=qy.tolist(), z=z.T.tolist(),
                          customdata=[[format_intensity(v) for v in row] for row in raw.T],
                          colorscale="Magma", colorbar=dict(title=self.scale.value),
                          hovertemplate="qx: %{x:.5g} nm^-1<br>qy: %{y:.5g} nm^-1<br>Intensity: %{customdata}<extra></extra>"))
            if self.labels.value:
                pos, _vals, labels = visible_reflections(arrays, i, floor, self.central.value, detector=True)
                xy, labels = detector_labels(pos, labels)
                fig.add_trace(go.Scatter(x=[p[0] for p in xy], y=[p[1] for p in xy], mode="text", text=labels,
                                        textposition="top right", textfont=dict(color="white", size=12,
                                            shadow="0 0 2px #000, 0 0 2px #000"),
                                        hoverinfo="skip", showlegend=False))
        else:
            pos, vals, labels = visible_reflections(arrays, i, floor, self.central.value)
            custom = [[label, format_intensity(v)] for label, v in zip(labels, vals)]
            if monochrome:
                color, brightness, sizes = self.single_color_style(vals)
                marker = dict(size=sizes.tolist(), color=color, opacity=brightness.tolist(), line=dict(width=0))
                fig.update_layout(plot_bgcolor="#000000", xaxis_showgrid=False, yaxis_showgrid=False)
            else:
                marker = dict(size=10, color=display_values(vals, self.scale.value, floor).tolist(), colorscale="Viridis",
                              showscale=True, colorbar=dict(title=self.scale.value))
            fig.add_trace(go.Scatter(x=pos[:,0].tolist(), y=pos[:,1].tolist(), mode="markers+text" if self.labels.value else "markers",
                          text=labels if self.labels.value else None, textposition="top right", customdata=custom,
                          marker=marker, textfont=dict(color="#E5E7EB") if monochrome else None,
                          hovertemplate="%{customdata[0]}<br>Intensity: %{customdata[1]}<br>qx: %{x:.5g} nm^-1<br>qy: %{y:.5g} nm^-1<extra></extra>"))
        fig.update_layout(xaxis=dict(title="qx (1/nm)", zeroline=False), yaxis=dict(title="qy (1/nm)", scaleanchor="x", scaleratio=1, zeroline=False))
        self.pattern.update_figure(self.plot_data(fig))
        frame = meta["frames"][i]
        self.frame_label.set_text(f"Frame {i+1}/{len(meta['frames'])} | thickness {frame['thickness_nm']:.6g} nm | rotation {frame['angle_deg']:.6g} deg")
        order = np.argsort(arrays["intensities"][i])[::-1][:2000]
        self.table.rows = [{"hkl": " ".join(str(int(n)) for n in arrays["hkl"][j]), "intensity": float(f"{arrays['intensities'][i,j]:.8g}"),
                           **{k: float(f"{v:.6g}") for k, v in zip(("qx", "qy", "qz"), arrays["positions"][i,j])}} for j in order]
        self.table.update()
        self.table_note.set_text(f"{len(order)} of {len(arrays['hkl'])} reflections; CSV contains all calculated reflections.")

    def single_color_style(self, values):
        color = str(self.spot_color.value or "").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = SINGLE_COLOR_DEFAULT
        peak = float(self.result[1]["intensities"][self.frame].max(initial=0.))
        brightness, sizes = single_color_spot_style(values, peak, float(self.spot_size_scaling.value or 0.),
                                                    self.scale.value, max(float(self.floor.value or 1e-8), 1e-16))
        return color, brightness, sizes

    def render_curves(self):
        if self.refreshing or not self.result:
            return
        meta, arrays = self.result
        rotation = meta["spec"]["experiment"] == "rotation"
        key = "angle_deg" if rotation else "thickness_nm"
        fig = self.empty_figure()
        for selected in (self.reflections.value or [])[:24]:
            j = int(selected)
            fig.add_trace(go.Scatter(x=[f[key] for f in meta["frames"]], y=arrays["intensities"][:,j].tolist(),
                                    name="(" + ",".join(str(int(n)) for n in arrays["hkl"][j]) + ")", mode="lines+markers"))
        fig.update_layout(xaxis_title="Rotation (deg)" if rotation else "Thickness (nm)", yaxis_title="Intensity / incident beam")
        self.curves.update_figure(self.plot_data(fig))

    def render_potential(self):
        meta, arrays = self.result
        fig = self.empty_figure()
        if "potential" in arrays:
            values = arrays["potential"]
            extent = meta["potential_extent_nm"]
            fig.add_trace(go.Heatmap(z=values.T.tolist(), x=(np.arange(values.shape[0])*extent[0]/values.shape[0]).tolist(),
                                    y=(np.arange(values.shape[1])*extent[1]/values.shape[1]).tolist(), colorscale="Cividis", colorbar=dict(title="V \u00c5")))
            fig.update_layout(xaxis_title="x (nm)", yaxis=dict(title="y (nm)", scaleanchor="x"))
            self.potential_label.set_text(meta.get("potential_description", "Static projected potential") + " (V \u00c5)")
        else:
            self.potential_label.set_text("Real-space potential projection is available for multislice results.")
        self.potential.update_figure(self.plot_data(fig))

    @staticmethod
    def safe_name(name):
        return re.sub(r'[^\w.()-]+', '_', str(name)).strip('._')[:100] or "saed"

    async def deliver(self, data, filename):
        if self.simulator.direct_file_exports_enabled():
            path = await self.simulator.choose_save_file(filename, Path(filename).suffix)
            if path is not None:
                await asyncio.to_thread(path.write_bytes, data)
                ui.notify(f"Saved {path}", type="positive")
        else:
            ui.download(data, filename)

    async def save_project(self):
        try:
            spec = self.spec()
            data = await asyncio.to_thread(backend.project_bytes, spec, self.result)
            await self.deliver(data, self.safe_name(spec.source["name"]) + ".saed.zip")
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    async def export_result(self):
        if not self.result:
            return
        try:
            meta, arrays = self.result
            spec = backend.SimulationSpec.from_dict(meta["spec"])
            name = self.safe_name(self.export_name.value)
            kind = self.export_format.value
            if kind == "csv":
                data, suffix = await asyncio.to_thread(backend.reflection_csv, meta, arrays), ".csv"
            elif kind == "npz":
                out = io.BytesIO()
                await asyncio.to_thread(np.savez_compressed, out, **arrays)
                data, suffix = out.getvalue(), ".npz"
            elif kind == "project":
                data, suffix = await asyncio.to_thread(backend.project_bytes, spec, self.result), ".saed.zip"
            elif kind == "python":
                data, suffix = backend.reproducible_script(spec), ".py"
            else:
                data, suffix = self.png_bytes(), ".png"
            await self.deliver(data, name + suffix)
            self.export_dialog.close()
        except Exception as exc:
            ui.notify(f"Export failed: {exc}", type="negative")

    def png_bytes(self):
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        meta, arrays = self.result
        dpi = int(self.export_dpi.value or 300)
        if not 72 <= dpi <= 1200:
            raise ValueError("Image quality must be 72 to 1200 dpi.")
        fig = Figure(figsize=(6, 6), dpi=dpi, layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot()
        i = self.frame
        floor = max(float(self.floor.value or 1e-8), 1e-16)
        monochrome = self.view_mode.value == "monochrome"
        if self.view_mode.value == "pixels" and f"pixels_{i}" in arrays:
            raw = arrays[f"pixels_{i}"].copy()
            qx, qy = arrays[f"qx_{i}"], arrays[f"qy_{i}"]
            if not self.central.value:
                raw[np.argmin(abs(qx)), np.argmin(abs(qy))] = 0
            artist = ax.pcolormesh(qx, qy, display_values(raw, self.scale.value, floor).T, cmap="magma", shading="nearest")
            if self.labels.value:
                from matplotlib import patheffects
                pos, _vals, labels = visible_reflections(arrays, i, floor, self.central.value, detector=True)
                xy, labels = detector_labels(pos, labels)
                for point, label in zip(xy, labels):
                    ax.annotate(label, point, xytext=(4, 4), textcoords="offset points", fontsize=7, color="white",
                                path_effects=[patheffects.withStroke(linewidth=1.5, foreground="black")], clip_on=True)
        else:
            pos, vals, labels = visible_reflections(arrays, i, floor, self.central.value)
            if monochrome:
                from matplotlib.colors import to_rgb
                color, brightness, sizes = self.single_color_style(vals)
                rgba = np.column_stack([np.tile(to_rgb(color), (len(vals), 1)), brightness])
                artist = ax.scatter(pos[:,0], pos[:,1], c=rgba, s=(sizes * .75)**2, linewidths=0)
                fig.set_facecolor("black")
                ax.set_facecolor("black")
                ax.tick_params(colors="white")
                for spine in ax.spines.values():
                    spine.set_edgecolor("white")
                for text in (ax.title, ax.xaxis.label, ax.yaxis.label):
                    text.set_color("white")
            else:
                artist = ax.scatter(pos[:,0], pos[:,1], c=display_values(vals, self.scale.value, floor), cmap="viridis", s=28)
            if self.labels.value:
                for xy, label in zip(pos, labels):
                    ax.annotate(label, xy[:2], xytext=(4,4), textcoords="offset points", fontsize=7,
                                color="white" if monochrome else "black")
        if not monochrome:
            fig.colorbar(artist, ax=ax, label=self.scale.value + " intensity")
        ax.set(xlabel="qx (1/nm)", ylabel="qy (1/nm)", aspect="equal", title=meta["spec"]["source"]["name"])
        out = io.BytesIO()
        fig.savefig(out, format="png")
        return out.getvalue()
