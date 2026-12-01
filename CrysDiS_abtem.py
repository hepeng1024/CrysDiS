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
import zipfile
from dataclasses import asdict
from datetime import datetime, timezone
from ipaddress import ip_address
from itertools import product
from pathlib import Path
from uuid import uuid4

import numpy as np
import plotly.graph_objects as go
from plotly.colors import get_colorscale, unlabel_rgb
from nicegui import app, ui

import CrysDiS_abtem_backend as backend

_JOB_SLOT = threading.BoundedSemaphore(1)
_JOBS = weakref.WeakSet()
AFFINE_DISPLAY_ZERO = 1e-12
SINGLE_COLOR_DEFAULT = "#60D0C0"
LARGE_PREVIEW_ATOMS = 1_000_000
MAX_SPECIMEN_EXPORT_EDGE = 4096
DIFFRACTION_COLOR_SCALES = {"default": "Default", **{name: name for name in (
    "Viridis", "Magma", "Cividis", "Inferno", "Plasma", "Turbo", "Gray", "Hot", "Blues", "Greens", "Ice", "Thermal")}}


class ImageExportCancelled(Exception):
    pass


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
                const texture = new THREE.CanvasTexture(canvas);
                texture.colorSpace = THREE.SRGBColorSpace;
                const setBackground = background => {{
                    ctx.clearRect(0, 0, 128, 128);
                    ctx.font = 'bold 96px sans-serif';
                    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
                    if (background !== null) {{
                        ctx.strokeStyle = background; ctx.lineWidth = 10;
                        ctx.strokeText(name, 64, 64);
                    }}
                    ctx.fillStyle = color; ctx.fillText(name, 64, 64);
                    texture.needsUpdate = true;
                }};
                setBackground(scene.backgroundColor);
                const label = new THREE.Sprite(new THREE.SpriteMaterial({{map:texture, depthTest:false}}));
                label.position.copy(dir).multiplyScalar(1.3);
                label.scale.set(.65, .65, 1);
                label.renderOrder = 1;
                axes.add(label);
                labels.push({{label, dir, setBackground}});
            }}
            const originalRender = renderer.render;
            const viewport = new THREE.Vector4(), scissor = new THREE.Vector4(), size = new THREE.Vector2();
            const right = new THREE.Vector3(), up = new THREE.Vector3(), projected = new THREE.Vector3();
            const drawAxes = (view, width, height, scale=1) => {{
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
                renderer.getViewport(viewport); renderer.getScissor(scissor);
                const scissorTest = renderer.getScissorTest(), autoClear = renderer.autoClear;
                const edge = Math.min(128 * scale, width - 16 * scale, height - 16 * scale);
                if (edge <= 0) return;
                const ratio = renderer.getPixelRatio();
                try {{
                    renderer.autoClear = false;
                    renderer.setViewport(8*scale/ratio, 8*scale/ratio, edge/ratio, edge/ratio);
                    renderer.setScissor(8*scale/ratio, 8*scale/ratio, edge/ratio, edge/ratio);
                    renderer.setScissorTest(true);
                    renderer.clearDepth();
                    originalRender.call(renderer, axes, camera);
                }} finally {{
                    renderer.setViewport(viewport); renderer.setScissor(scissor);
                    renderer.setScissorTest(scissorTest); renderer.autoClear = autoClear;
                }}
            }};
            renderer.render = function(model, view) {{
                originalRender.call(this, model, view);
                if (scene.saedExporting || model !== scene.scene || !scene.$el.isConnected ||
                    !scene.$el.getClientRects().length) return;
                this.getSize(size);
                if (size.x > 0 && size.y > 0 && view.projectionMatrix.elements.every(Number.isFinite)) {{
                    scene.saedLastCamera ??= view.clone();
                    scene.saedLastCamera.copy(view);
                    scene.saedLastSize = size.clone();
                }}
                const ratio = this.getPixelRatio();
                drawAxes(view, size.x * ratio, size.y * ratio, ratio);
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
            scene.saedAxes = {{scene:axes, camera, size:128, draw:drawAxes,
                setBackground: color => labels.forEach(item => item.setBackground(color))}};
        """)

    async def wait_ready(self):
        batch_id = self.atom_batch["id"] if self.atom_batch else None
        ready = await ui.run_javascript(f"""
            const scene = getElement({self.id}), ids = {json.dumps(list(self.objects))};
            const batch = {json.dumps(batch_id)}, start = performance.now();
            while (!scene?.is_initialized || !ids.every(id => scene.objects.has(id)) ||
                   (batch && !scene.objects.get(batch)?.userData.saedAtoms) || scene.camera_tween?.isPlaying()) {{
                if (performance.now()-start > 20000) return false;
                await new Promise(resolve => setTimeout(resolve, 20));
            }}
            return true;
        """, timeout=25)
        if not ready:
            raise ValueError("The specimen view did not finish updating. Open Specimen and try again.")

    async def save_export_view(self):
        await self.wait_ready()
        return await ui.run_javascript(f"""
            const scene = getElement({self.id});
            scene.saedSavedExportView = {{camera:scene.camera.clone(), target:scene.controls.target.clone(),
                lookAt:scene.look_at.clone(), fit:scene.saedViewFit, pending:scene.saedFitPending,
                lastCamera:scene.saedLastCamera?.clone(), lastSize:scene.saedLastSize?.clone()}};
            return {{position:scene.camera.position.toArray(), up:scene.camera.up.toArray(),
                     target:scene.controls.target.toArray()}};
        """)

    async def restore_export_view(self):
        await self.wait_ready()
        await ui.run_javascript(f"""
            const scene = getElement({self.id}), saved = scene.saedSavedExportView;
            if (!saved) return;
            scene.camera_tween?.stop();
            scene.controls.target.copy(saved.target);
            scene.look_at.copy(saved.lookAt);
            scene.camera.copy(saved.camera);
            scene.saedViewFit = saved.fit; scene.saedFitPending = saved.pending;
            scene.saedLastCamera = saved.lastCamera; scene.saedLastSize = saved.lastSize;
            delete scene.saedSavedExportView;
        """)

    async def png(self, dpi, background, transparent=False, hide_axes=False):
        """Render the existing GPU scene offscreen; never duplicate the atomic model."""
        from PIL import Image
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", background):
            raise ValueError("Specimen background must be a six-digit hex color, such as #FFFFFF.")
        if not 72 <= dpi <= 1200:
            raise ValueError("Image quality must be 72 to 1200 dpi.")
        await self.wait_ready()
        options = dict(edge=round(6*dpi), background=background, transparent=bool(transparent), hideAxes=bool(hide_axes))
        result = await ui.run_javascript(f"""
            const {{default: SceneLib}} = await import('nicegui-scene');
            const {{THREE}} = SceneLib;
            const scene = getElement({self.id}), opts = {json.dumps(options)};
            if (!scene?.renderer || !scene.camera || !scene.is_initialized)
                return {{error:'The specimen renderer is not ready. Open Specimen and try again.'}};
            const renderer = scene.renderer, gl = renderer.getContext();
            if (gl.isContextLost()) return {{error:'WebGL context lost. Reload the specimen before exporting.'}};
            const limit = Math.min({MAX_SPECIMEN_EXPORT_EDGE}, renderer.capabilities.maxTextureSize,
                gl.getParameter(gl.MAX_RENDERBUFFER_SIZE), ...gl.getParameter(gl.MAX_VIEWPORT_DIMS));
            if (opts.edge > limit) return {{error:`Specimen export supports at most ${{limit}} pixels per side; reduce Image quality to ${{Math.floor(limit/6)}} dpi or less.`}};
            const size = scene.saedLastSize || renderer.getSize(new THREE.Vector2());
            let view = scene.camera.clone();
            if (!view.projectionMatrix.elements.every(Number.isFinite))
                view = scene.saedLastCamera?.clone() || view;
            if (scene.saedFitPending) {{
                const fit = scene.saedViewFit;
                if (!fit) return {{error:'Open Specimen once to initialize its viewing angle.'}};
                const aspect = size.x > 0 && size.y > 0 ? size.x/size.y : 1;
                view = new THREE.OrthographicCamera(-aspect, aspect, 1, -1, scene.camera.near, scene.camera.far);
                view.position.fromArray(fit.position); view.up.fromArray(fit.up);
                view.lookAt(...fit.target);
                view.zoom = Math.min(2*aspect/fit.width, 2/fit.height);
                view.updateProjectionMatrix();
            }}
            const aspect = (view.right-view.left)/(view.top-view.bottom);
            if (!(aspect > 0) || !Number.isFinite(aspect)) return {{error:'Invalid specimen view. Open Specimen and select a view shortcut.'}};
            const width = Math.max(1, Math.round(opts.edge*Math.min(1, aspect)));
            const height = Math.max(1, Math.round(opts.edge/Math.max(1, aspect)));
            const target = new THREE.WebGLRenderTarget(width, height, {{
                depthBuffer:true, samples:Math.min(4, renderer.capabilities.maxSamples),
                colorSpace:renderer.outputColorSpace
            }});
            const oldTarget = renderer.getRenderTarget(), oldColor = renderer.getClearColor(new THREE.Color());
            const oldAlpha = renderer.getClearAlpha(), oldAutoClear = renderer.autoClear;
            const oldViewport = renderer.getViewport(new THREE.Vector4()), oldScissor = renderer.getScissor(new THREE.Vector4());
            const oldScissorTest = renderer.getScissorTest(), oldCamera = scene.camera.clone();
            try {{
                scene.saedExporting = true;
                // The instanced sphere shaders reference this camera's projection matrix.
                scene.camera.copy(view);
                renderer.autoClear = true;
                renderer.setRenderTarget(target);
                renderer.setClearColor(opts.transparent ? 0x000000 : opts.background, opts.transparent ? 0 : 1);
                renderer.render(scene.scene, scene.camera);
                if (!opts.hideAxes && scene.saedAxes) {{
                    scene.saedAxes.setBackground(opts.transparent ? null : opts.background);
                    scene.saedAxes.draw(scene.camera, width, height, height/Math.max(1,size.y || 600));
                }}
                const pixels = new Uint8Array(width*height*4);
                renderer.readRenderTargetPixels(target, 0, 0, width, height, pixels);
                const canvas = document.createElement('canvas'); canvas.width=width; canvas.height=height;
                const context = canvas.getContext('2d'), image = context.createImageData(width, height);
                const linear = c => c <= 0.04045 ? c/12.92 : ((c+0.055)/1.055)**2.4;
                const srgb = c => c <= 0.0031308 ? 12.92*c : 1.055*c**(1/2.4)-0.055;
                const srgbTarget = target.texture.colorSpace === THREE.SRGBColorSpace;
                for (let y=0; y<height; y++) for (let x=0; x<width; x++) {{
                    const src=4*((height-1-y)*width+x), dst=4*(y*width+x), alpha=pixels[src+3];
                    for (let c=0; c<3; c++) {{
                        let value = pixels[src+c]/255;
                        // Multisample coverage is premultiplied in linear light, not sRGB.
                        if (alpha > 0 && alpha < 255) value = srgbTarget
                            ? srgb(Math.min(1, linear(value)*255/alpha))
                            : Math.min(1, value*255/alpha);
                        image.data[dst+c] = Math.round(255*value);
                    }}
                    image.data[dst+3]=alpha;
                }}
                context.putImageData(image,0,0);
                return {{png:canvas.toDataURL('image/png')}};
            }} catch (error) {{
                return {{error:String(error.message || error)}};
            }} finally {{
                scene.camera.copy(oldCamera);
                renderer.setRenderTarget(oldTarget);
                renderer.setViewport(oldViewport); renderer.setScissor(oldScissor);
                renderer.setScissorTest(oldScissorTest);
                renderer.setClearColor(oldColor, oldAlpha); renderer.autoClear=oldAutoClear;
                scene.saedAxes?.setBackground(scene.backgroundColor);
                scene.saedExporting = false;
                target.dispose();
            }}
        """, timeout=120)
        if not isinstance(result, dict) or result.get("error"):
            raise ValueError(result.get("error", "Specimen capture failed.") if isinstance(result, dict) else "Specimen capture failed.")
        prefix = "data:image/png;base64,"
        if not result.get("png", "").startswith(prefix):
            raise ValueError("The specimen renderer did not return a PNG image.")
        with Image.open(io.BytesIO(base64.b64decode(result["png"][len(prefix):], validate=True))) as image:
            output = io.BytesIO()
            image.save(output, format="PNG", dpi=(dpi, dpi))
        return output.getvalue()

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

    def __init__(self, spec, prepare_only=False, *, autosave_name=None, autosave_folder=None):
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
            self.autosave_download = bool(autosave_name and autosave_folder is None and not prepare_only)
            self.autosave_name = autosave_name
            self.autosave_path = ((autosave_folder or self.path) / autosave_name
                                  if autosave_name and not prepare_only else None)
            backend.write_json(self.path / "request.json", {"spec": asdict(spec), "prepare_only": prepare_only,
                "autosave_path": str(self.autosave_path) if self.autosave_path else None})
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


def direct_beam_reference(arrays, frame, detector=False):
    """Return a safe display divisor, or None when the direct beam is unavailable."""
    if detector:
        values = arrays[f"pixels_{frame}"]
        axes = [arrays[f"{key}_{frame}"] for key in ("qx", "qy")]
        indices = [int(np.argmin(abs(axis))) for axis in axes]
        if any(not np.isclose(axis[index], 0., atol=1e-10, rtol=0) for axis, index in zip(axes, indices)):
            return None
        reference = float(values[tuple(indices)])
    else:
        values = arrays["intensities"][frame]
        indices = np.flatnonzero(np.all(arrays["hkl"] == 0, axis=1))
        if len(indices) != 1:
            return None
        reference = float(values[indices[0]])
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        valid = reference > 0 and np.isfinite(reference) and np.isfinite(np.max(values, initial=0.) / reference)
    return reference if valid else None


def diffraction_colormap(name):
    """Use the same Plotly color stops in PNG exports, including reversed scales."""
    from matplotlib.colors import LinearSegmentedColormap
    stops = [(position, tuple(v / 255 for v in unlabel_rgb(color)) if color.startswith("rgb") else color)
             for position, color in get_colorscale(name)]
    return LinearSegmentedColormap.from_list(name, stops, N=256)


def visible_reflections(arrays, frame, floor, direct=True, detector=False, divisor=1.):
    values = arrays["intensities"][frame] / divisor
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
    if not len(points):
        return np.empty((0, 3)), np.empty(0, dtype=int)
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
        self.specimen_index = 0
        self.specimen_series_meta = None
        self.specimen_request = 0
        self.specimen_frame_lock = asyncio.Lock()
        self.diagnostics = ""
        self.refreshing = False
        self.sections = {}
        self.section_values = {}
        self.specimen_views = {}
        self.specimen_fit_points = None
        self.preview_dialog = None
        self.preview_meta = None
        self.view_lock = asyncio.Lock()
        self.exporting = False
        self.export_cancelled = False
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
                        self.autosave = ui.checkbox("Auto save after calculation", value=False,
                            on_change=lambda _: self.update_autosave_controls()).tooltip(
                            "Save a complete result project after each successful Run, including every series frame. "
                            "Prepare, cancelled jobs and failed calculations are not autosaved. This is not a progress checkpoint.")
                        ui.space()
                        self.result_badge = ui.label("No calculation").classes("text-sm")
                        self.export_button = ui.button("Export", icon="download", on_click=self.open_export_dialog).props("outline dense")
                        self.export_button.disable()
                    with ui.column().classes("w-full gap-1"):
                        with ui.row().classes("w-full items-center no-wrap gap-2") as self.autosave_destination_row:
                            self.autosave_folder = ui.input("Autosave folder", value=str(Path.home() / "Downloads")) \
                                .props("outlined dense").classes("grow min-w-0")
                            self.autosave_browse = ui.button(icon="folder_open", on_click=self.choose_autosave_folder) \
                                .props("flat round aria-label='Choose autosave folder'").tooltip("Choose autosave folder")
                        self.autosave_browser_note = ui.label("Browser download destination").classes("text-sm").tooltip(
                            "Your browser controls the destination and any Save As prompt. Keep this page open until the download completes. "
                            "Use the local desktop app to save directly to a chosen folder without a completion-time prompt.")
                        self.autosave_status = ui.label("").classes("saed-status text-sm")
                        self.update_autosave_controls()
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
                            self.show_preview_button = ui.button("Show specimen", icon="view_in_ar",
                                on_click=lambda: self.render_specimen(self.preview_meta) if self.preview_meta else None).props("outline dense")
                            self.show_preview_button.set_visibility(False)
                            self.scene = SpecimenScene(grid=False, background_color=self.specimen_background(), camera=ui.scene.orthographic_camera(size=7),
                                                  fps=20).classes("saed-scene")
                            self.specimen_slider = ui.slider(min=0, max=1, step=1, value=0,
                                on_change=self.change_specimen_frame).props('aria-label="Specimen frame"').classes("w-full")
                            self.specimen_slider.set_visibility(False)
                            self.specimen_frame_label = ui.label("").classes("text-sm")
                            with ui.expansion("Prepared cell", icon="straighten").classes("w-full") as self.cell_details:
                                self.cell_info = ui.label("").classes("text-sm whitespace-pre-wrap break-words")
                            self.cell_details.set_visibility(False)
                        with ui.tab_panel("diffraction"):
                            with ui.row().classes("w-full items-center gap-3"):
                                self.view_mode = ui.select({"indexed": "Indexed spots", "monochrome": "Single-color spots", "pixels": "Detector pixels"}, value="indexed", label="Display",
                                                           on_change=lambda _: self.render_result()).props("dense outlined").classes("w-48")
                                self.scale = ui.select({"log": "Logarithmic", "sqrt": "Square root", "linear": "Linear"}, value="log", label="Contrast",
                                                       on_change=lambda _: self.render_result()).props("dense outlined").classes("w-36")
                                self.color_scale = ui.select(DIFFRACTION_COLOR_SCALES, value="default", label="Color scale",
                                    on_change=lambda _: self.render_result()).props("dense outlined").classes("w-40")
                                self.reverse_scale = ui.checkbox("Reverse colors", on_change=lambda _: self.render_result())
                            with ui.row().classes("w-full items-center gap-3"):
                                self.floor = ui.number("Display floor", value=1e-8, min=1e-16, max=1.,
                                                       on_change=lambda _: self.render_result()).props("dense outlined step=any").classes("w-36")
                                self.central = ui.checkbox("Direct beam", value=True, on_change=lambda _: self.render_result())
                                self.normalize_direct = ui.checkbox("Normalize direct beam to 1", on_change=lambda _: self.render_result()).tooltip(
                                    "Display I/I000 per frame, before contrast. Detector pixels use the central pixel; spots use the integrated (000) reflection. Raw data and curves are unchanged.")
                                self.labels = ui.checkbox("Indices", on_change=lambda _: self.render_result()).tooltip(
                                    "Label indexed Bragg positions, including over detector pixels. Diffuse pixels do not have unique Miller indices.")
                            self.normalization_note = ui.label("").classes("text-sm text-warning")
                            self.normalization_note.set_visibility(False)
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
                            self.frame_slider = ui.slider(min=0, max=1, step=1, value=0, on_change=self.change_frame).props('aria-label="Diffraction frame"').classes("w-full")
                            self.frame_slider.set_visibility(False)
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
                        self.number("max_repetitions", "Cell search limit", 1, backend.MAX_CELL_SEARCH, integer=True,
                                    tip="Maximum lattice repetitions searched for an orthogonal cell, up to 100. Larger searches may reduce deformation but can require much more memory and produce very large cells.")
                        self.number("max_transform_percent", "Affine tolerance", 0, backend.MAX_AFFINE_PERCENT, "%",
                                    tip="Maximum permitted affine adjustment, used only when Allow cell adjustment is checked. Large values can substantially change the crystal and its diffraction; 100% is a limit, not a recommended setting.")
                        self.check("allow_transform", "Allow cell adjustment", "Enable this only to permit extra affine strain/rotation within the tolerance. Prepare shows the resulting cells and adjustment.")
            with self.section("Thermal & site disorder", "blur_on"):
                with ui.element("div").classes("saed-fields"):
                    self.check("thermal", "Thermal displacements", "Multislice averages frozen-phonon intensities; Bloch waves applies Debye-Waller damping to the coherent potential. Neither produces energy-resolved phonon spectra.")
                    self.number("sigma_angstrom", "RMS displacement", 0, backend.MAX_SIGMA_ANGSTROM, "\u00c5", tip="Standard deviation along each Cartesian direction, not a temperature or a crystallographic B factor.")
                    self.number("configurations", "Configurations", 1, backend.MAX_CONFIGURATIONS, integer=True, tip="Number of independent whole-specimen thermal/chemical snapshots. Multislice averages their diffraction intensities, not their atomic positions or wave amplitudes.").set_enabled(self.values["method"] == "multislice")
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
        with ui.dialog() as self.export_dialog, ui.card().classes("w-[480px] max-w-full"):
            ui.label("Export result").classes("text-lg")
            with ui.column().classes("w-full gap-4") as self.export_fields:
                self.export_name = ui.input("File name base", value="saed").props("outlined dense").classes("w-full")
                self.export_format_options = {"png": "Images (PNG)", "csv": "All indexed intensities (CSV)",
                                               "npz": "Raw numerical arrays (NPZ)", "project": "Experiment + result (ZIP)", "python": "Python recipe"}
                self.export_format = ui.select(self.export_format_options, value="png", label="Format").props("outlined dense").classes("w-full")
                with ui.row().classes("w-full gap-3") as self.export_images:
                    self.export_specimen = ui.checkbox("Specimen", value=False)
                    self.export_diffraction = ui.checkbox("Diffraction", value=True)
                    self.export_potential = ui.checkbox("Potential", value=False).tooltip("Available for multislice results with a saved projected potential.")
                self.export_series = ui.checkbox("Download all series", value=False).tooltip(
                    "Save each selected image series in its own ZIP. Images without a series, including Potential, remain single PNGs.")
                self.export_dpi = ui.number("Image quality", value=300, min=72, max=1200, step=1).props("outlined dense suffix=dpi").classes("w-full")
                with ui.column().classes("w-full gap-3") as self.export_plot_options:
                    with ui.row().classes("w-full items-center no-wrap gap-3 text-primary"):
                        ui.label("Diffraction & Potential").classes("text-sm whitespace-nowrap")
                        ui.element("div").classes("grow").style("border-top: 1px dashed currentColor")
                    self.export_hide_labels = ui.checkbox("Hide all labels", value=False)
                with ui.column().classes("w-full gap-3") as self.export_specimen_options:
                    with ui.row().classes("w-full items-center no-wrap gap-3 text-primary"):
                        ui.label("Specimen").classes("text-sm whitespace-nowrap")
                        ui.element("div").classes("grow").style("border-top: 1px dashed currentColor")
                    self.export_transparent = ui.checkbox("Transparent specimen background", value=False)
                    self.export_background = ui.color_input("Specimen background", value=self.specimen_background(), preview=True).props("outlined dense").classes("w-full")
                    self.export_hide_axes = ui.checkbox("Hide axis markers", value=False)
            for control in (self.export_format, self.export_specimen, self.export_diffraction, self.export_potential,
                            self.export_transparent):
                control.on_value_change(lambda _: self.update_export_controls())
            self.export_progress = ui.label("").classes("text-sm")
            self.export_progress.set_visibility(False)
            with ui.row().classes("w-full justify-end"):
                self.export_cancel = ui.button("Cancel", on_click=self.cancel_export).props("flat")
                self.export_save = ui.button("Save as", icon="save", on_click=self.export_result)
            self.update_export_controls()

    def open_export_dialog(self):
        if self.exporting:
            return
        self.export_format.set_options(self.export_format_options if self.result else {"png": "Images (PNG)"},
                                       value=self.export_format.value if self.result else "png")
        available = {"specimen": self.specimen_fit_points is not None, "diffraction": self.result is not None,
                     "potential": self.result is not None and "potential" in self.result[1]}
        for kind, enabled in available.items():
            control = getattr(self, f"export_{kind}")
            control.set_enabled(enabled)
            if not enabled:
                control.set_value(False)
        if not any(getattr(self, f"export_{kind}").value for kind in available):
            default = "diffraction" if available["diffraction"] else "specimen"
            if available[default]:
                getattr(self, f"export_{default}").set_value(True)
        if not self.result and self.preview_meta:
            self.export_name.set_value(self.safe_name(self.preview_meta["spec"]["source"]["name"]) + "_saed")
        self.export_background.set_value(self.specimen_background())
        self.update_export_controls()
        self.export_dialog.open()

    def update_export_controls(self):
        images = self.export_format.value == "png"
        self.export_images.set_visibility(images)
        self.export_dpi.set_visibility(images)
        self.export_hide_labels.set_visibility(images and (self.export_diffraction.value or self.export_potential.value))
        self.export_plot_options.set_visibility(self.export_hide_labels.visible)
        self.export_specimen_options.set_visibility(images and self.export_specimen.value)
        self.export_background.set_enabled(not self.export_transparent.value)
        has_series = any(self.export_frame_count(kind) > 1 for kind in ("specimen", "diffraction"))
        self.export_series.set_visibility(images and has_series)
        self.export_series.set_enabled(any(getattr(self, f"export_{kind}").value and self.export_frame_count(kind) > 1
                                          for kind in ("specimen", "diffraction")))
        if not has_series:
            self.export_series.set_value(False)
        self.export_cancel.set_text("Cancel export" if self.exporting else "Cancel")
        self.export_save.set_enabled(not self.exporting and (not images or any(
            control.value for control in (self.export_specimen, self.export_diffraction, self.export_potential))))

    def export_frame_count(self, kind):
        if not self.result:
            return 1
        key = "specimen_frames" if kind == "specimen" else "frames" if kind == "diffraction" else None
        return max(1, len(self.result[0].get(key, []))) if key else 1

    def cancel_export(self):
        if self.exporting:
            self.export_cancelled = True
            self.export_progress.set_text("Stopping export...")
        else:
            self.export_dialog.close()

    def help_dialog(self):
        with ui.dialog() as dialog, ui.card().classes("w-[700px] max-w-full"):
            ui.label("Dynamical SAED").classes("text-lg font-semibold")
            ui.markdown("""**Bloch waves** couples reciprocal-lattice beams in a periodic crystal. Average site occupancies and Debye-Waller damping describe the coherent average potential; they do not include diffuse scattering.

**Multislice** propagates a plane wave through a finite-thickness, laterally periodic slab. Frozen phonons and sampled chemical configurations are averaged as **intensities**, not amplitudes. Cell orthogonalization never silently applies an appreciable affine adjustment.

**Occupancies are handled automatically.** For multislice, CrysDiS independently samples elements or vacancies at mixed/partially occupied sites before abTEM calculates each pattern. Configurations sets the number of whole-specimen snapshots whose intensities are averaged. Thermal displacements use abTEM's built-in FrozenPhonons and the same configuration count, not an extra nested ensemble. Fully occupied ordered structures with thermal displacements off run once. Increase Configurations to check convergence; a fixed seed reproduces the same ensemble. Bloch waves uses the occupancy-weighted periodic potential, without chemical sampling.

**Specimen colors and counts.** Colored sectors show each site's composition; gray sectors denote vacancies. They are a display convention, not fractional atoms in a sampled specimen. Site counts exclude display-only periodic boundary copies. Occupancy-weighted element counts give expected composition; sampled element/vacancy counts fluctuate. The simulation uses unique periodic sites in x/y and a finite thickness cut in z, never the extra balls used to close the preview's boundary faces.

Specimen boundary copies are display-only and never enter the scattering calculation. Bloch unit cells are closed on all faces; multislice slabs are closed transversely, and along z only for an integer number of repeat cells. View shortcuts and Cartesian rotation buttons change only the preview camera, not the simulated specimen orientation or diffraction results.

**Specimen series.** After a rotation or thickness calculation, the Specimen slider and Diffraction slider select the same frame. Rotation views show the actual oriented Bloch reference cell or the prepared multislice slab, including that angle's affine adjustment in Prepared cell. Multislice thickness views show the slab up to the actual exit depth; zero thickness contains no atoms. Bloch thickness changes the propagation distance, not the displayed periodic reference cell. Camera direction is retained while fitting each selected geometry. Saved projects retain compact repeat-cell geometries so inspection needs no new orthogonalization or diffraction calculation; older projects with only one preview need to be run again for this feature. Prepare alone still inspects only the initial orientation.

Bloch precession provides an azimuth slider for its sampled effective crystal orientations; the diffraction remains the one precession-averaged pattern. Multislice precession tilts the illumination while leaving the specimen fixed, so no specimen geometry slider is needed. Thermal/chemical configurations change atomic arrangements, not the cell; the specimen preview still represents prepared sites and occupancy sectors, not individual random snapshots. The Potential tab retains the first orientation's full-slab static projection.

Previews with more than 1,000,000 atoms/sites, including boundary copies, require confirmation before rendering. **Skip preview** retains the calculation and diffraction results; **Show specimen** lets you reconsider. This avoids sending the large scene to the browser without permission, but preparing the specimen and retaining its numerical data still require memory.

**Allow cell adjustment** permits an additional affine strain/rotation within the selected tolerance, not the formation of an exact orthogonal supercell. For example, a hexagonal lattice can have a rectangular supercell without strain even with this option off. **Prepared cell** reports the original cell, beam-oriented reference, orthogonal repeat cell, final slab and affine matrix. The reported adjustment is the largest absolute component of A minus the identity, expressed as a percentage, not a principal-strain measurement.

**Cell search limit** accepts 1 to 100, and **Affine tolerance** accepts 0 to 100%. These are CrysDiS limits; defaults remain 6 and 0.5%. Larger searches can consume substantial memory or create very large supercells. Large affine adjustments can change the specimen's physics; inspect Prepared cell before interpreting diffraction. Affine tolerance is ignored while Allow cell adjustment is unchecked.

The log displays affine deviations below 1e-12 from the identity as zero (below 1e-10% adjustment). This only suppresses floating-point round-off in the log; saved matrices and simulation inputs retain their full precision. The separate preparation safety tolerance with cell adjustment off remains 0.0001%, plus a 1e-7 percentage-point comparison margin. Exceeding the allowed tolerance stops that job with an error, retains the previous completed result, and does not automatically switch methods or permit strain.

Lengths in the specimen and thickness controls are **nm**; sampling, slices and RMS displacements are **angstroms**. Reciprocal cutoffs are **1/nm**, without a 2-pi factor. RMS is a per-Cartesian-direction displacement, not temperature. Imported CIF displacement parameters are not applied automatically.

Contrast, direct-beam visibility and the display floor only affect visualization. By default, hover values show calculated intensities relative to the incident beam. **Normalize direct beam to 1** instead displays I/I000 for each frame, before contrast: detector pixels use the central pixel, while spot views use the integrated (000) reflection. The reference includes the direct beam even when hidden. Other reflections can exceed 1. If the reference is missing or zero, the view keeps incident-beam-relative intensities and shows a warning. The display floor and PNG follow the selected normalization; tables, curves, CSV, NPZ and saved raw results remain incident-beam-relative. Multislice pixel data preserve diffuse scattering; indexed spots are an integration of those pixels.

**Color scale** and **Reverse colors** apply to detector pixels, indexed spots and their PNG exports. **Default** retains Magma for pixels and Viridis for indexed spots. Single-color spots instead uses its own spot-color control.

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
            self.autosave_status.set_text("")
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
        self.autosave_status.set_text("")
        self.frame = 0
        self.close_preview_dialog()
        self.preview_meta = None
        self.configure_specimen_series(None)
        self.show_preview_button.set_visibility(False)
        self.clear_specimen_view()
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
        self.normalization_note.set_visibility(False)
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
            if self.job or self.exporting:
                return
            self.job_spec = self.spec()
            name, folder = self.autosave_destination() if self.autosave.value and not prepare_only else (None, None)
            self.job = SimulationJob(self.job_spec, prepare_only, autosave_name=name, autosave_folder=folder)
            self.autosave_status.set_text("Autosave pending" if name else "")
            self.update_autosave_controls()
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
        if self.autosave_status.text == "Autosave pending":
            self.autosave_status.set_text("Calculation failed; no result was autosaved.")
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
                self.handle_autosave_result(job, status)
                meta, arrays = job.result()
                if meta["prepared_only"]:
                    self.configure_specimen_series(None)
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
        self.update_autosave_controls()

    def cancel(self):
        self.finish_job()
        self.status.set_text("Cancelled; previous result retained")
        if self.autosave_status.text == "Autosave pending":
            self.autosave_status.set_text("Cancelled; no autosave was requested after cancellation.")

    def local_autosave_allowed(self):
        from CrysDiS import is_hosted_mode, direct_file_exports_enabled
        if is_hosted_mode():
            return False
        if direct_file_exports_enabled():
            return True
        try:
            return ip_address(self.client.ip).is_loopback
        except (ValueError, TypeError, RuntimeError):
            return False

    def update_autosave_controls(self):
        local = self.local_autosave_allowed()
        self.autosave.set_enabled(self.job is None)
        self.autosave_destination_row.set_visibility(bool(self.autosave.value and local))
        if self.job:
            self.autosave_destination_row.props("inert")
        else:
            self.autosave_destination_row.props(remove="inert")
        self.autosave_browser_note.set_visibility(bool(self.autosave.value and not local))

    async def choose_autosave_folder(self):
        if self.job or not self.local_autosave_allowed():
            return
        from CrysDiS import normalize_export_path, system_export_folder_dialog
        start = normalize_export_path(self.autosave_folder.value)
        if not start.is_dir():
            start = Path.home()
        folder, available = None, False
        window = app.native.main_window
        if window is not None:
            try:
                import webview
                dialog_type = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
                result = await window.create_file_dialog(dialog_type=dialog_type, directory=str(start))
                folder = Path(result[0] if isinstance(result, (list, tuple)) else result) if result else None
                available = True
            except Exception:
                pass
        if not available:
            folder, available = await asyncio.to_thread(system_export_folder_dialog, start)
        if folder is not None:
            self.autosave_folder.set_value(str(folder))
        elif not available:
            ui.notify("Folder picker unavailable. Enter the path in Autosave folder.", type="warning")

    def autosave_destination(self):
        name = (f"{self.safe_name(self.job_spec.source['name'])}_saed_"
                f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}.saed.zip")
        if not self.local_autosave_allowed():
            return name, None
        from CrysDiS import normalize_export_path
        folder = normalize_export_path(self.autosave_folder.value)
        if not str(self.autosave_folder.value or "").strip() or not folder.is_absolute():
            raise ValueError("Choose an absolute autosave folder path before running the calculation.")
        folder.mkdir(parents=True, exist_ok=True)
        # Fail early for an unwritable destination, before a potentially long calculation.
        with tempfile.TemporaryFile(dir=folder) as probe:
            probe.write(b"CrysDiS autosave check")
            probe.flush()
        return name, folder

    def handle_autosave_result(self, job, status):
        saved = status.get("autosave")
        if not saved:
            if self.autosave_status.text == "Autosave pending":
                self.autosave_status.set_text("No autosave was produced. Use Save project to retain this result.")
            return
        try:
            if saved["state"] != "saved":
                raise OSError(saved.get("message", "Unknown save error"))
            if job.autosave_download:
                ui.download(job.autosave_path.read_bytes(), job.autosave_name)
                self.autosave_status.set_text(f"Download requested: {job.autosave_name}")
            else:
                self.autosave_status.set_text(f"Saved: {saved['path']}")
        except Exception as exc:
            self.autosave_status.set_text(f"Autosave failed: {exc}. Result retained; use Save project to retry.")
            ui.notify(self.autosave_status.text, type="warning", timeout=0, close_button=True)

    def dispose(self):
        self.specimen_request += 1
        self.close_preview_dialog()
        if self.job:
            self.job.close()
            self.job = None
        self.timer.cancel()

    def show(self):
        self.refresh_crystal_options()
        self.refresh_specimen_background()
        self.simulator.viewer_header.set_visibility(False)
        self.simulator.viewer_shell.set_visibility(False)
        self.root.set_visibility(True)

    def hide(self):
        self.root.set_visibility(False)
        self.simulator.viewer_header.set_visibility(True)
        self.simulator.viewer_shell.set_visibility(True)

    def specimen_background(self):
        settings = getattr(self.simulator, "global_display_settings", self.simulator.theme)
        return settings.backgrounds.crystal

    def refresh_specimen_background(self):
        background = self.specimen_background()
        if self.scene._props.get("background-color") == background:
            return
        self.scene.props(f"background-color={background}")
        # NiceGUI initializes the clear color once; update an existing renderer too.
        ui.run_javascript(f"""
            const scene = getElement({self.scene.id});
            scene?.renderer?.setClearColor({json.dumps(background)});
            scene?.saedAxes?.setBackground({json.dumps(background)});
        """)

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
                if (!scene.saedFitObserver) {{
                    const observer = new ResizeObserver(() => {{
                        scene.saedFitPending = true;
                        scene.saedFit();
                    }});
                    observer.observe(scene.$el);
                    scene.saedFitObserver = observer;
                    const removal = new MutationObserver(() => {{
                        if (scene.$?.isUnmounted) {{
                            observer.disconnect();
                            removal.disconnect();
                        }}
                    }});
                    removal.observe(document.body, {{childList:true, subtree:true}});
                }}
            }}
        """)

    def clear_specimen_view(self):
        self.scene.clear()
        self.specimen_views = {}
        self.specimen_fit_points = None
        for button in self.view_buttons:
            button.disable()
        self.export_button.set_enabled(self.result is not None)

    def close_preview_dialog(self):
        if self.preview_dialog is not None:
            dialog, self.preview_dialog = self.preview_dialog, None
            dialog.close()
            dialog.delete()

    def warn_large_preview(self, meta, count, includes_boundary=False):
        self.clear_specimen_view()
        self.show_preview_button.set_visibility(True)
        self.specimen_info.set_text(f"{meta['spec']['source']['name']} | preview not displayed")
        cell = np.asarray(meta["preview"]["cell_nm"])
        self.render_cell_details(meta, meta.get("preview_preflight", meta.get("preflight", {})), cell)
        with ui.dialog().props("persistent") as dialog, ui.card().classes("w-[520px] max-w-full"):
            ui.label("Large specimen preview").classes("text-lg font-semibold")
            scope = "including boundary copies" if includes_boundary else "before adding boundary copies"
            ui.label(f"This preview contains {count:,} atoms/sites ({scope}), exceeding {LARGE_PREVIEW_ATOMS:,}. "
                     "Displaying it can use substantial memory and make the browser slow or unresponsive. "
                     "Skipping the preview keeps your calculation and diffraction results.")
            with ui.row().classes("w-full justify-end"):
                ui.button("Skip preview", on_click=self.close_preview_dialog).props("outline")
                def show():
                    if self.preview_dialog is dialog and self.preview_meta is meta:
                        # Rendering deletes the dialog; keep subsequent UI calls in a live slot.
                        with self.root:
                            self.render_specimen(meta, allow_large=True)
                ui.button("Display anyway", on_click=show)
        self.preview_dialog = dialog
        dialog.open()

    def render_specimen(self, meta, *, allow_large=False, camera=None, preserve_view=False):
        self.close_preview_dialog()
        self.preview_meta = meta
        preview = meta["preview"]
        self.occupancy_note.set_text(meta.get("occupancy_summary", ""))
        if not allow_large and len(preview["positions_nm"]) > LARGE_PREVIEW_ATOMS:
            self.warn_large_preview(meta, len(preview["positions_nm"]))
            return
        cell = np.asarray(preview["cell_nm"])
        vertices = np.asarray(list(product((0, 1), repeat=3))) @ cell
        points, original_indices = specimen_display_atoms(preview, specimen_periodic_axes(meta))
        if not allow_large and len(points) > LARGE_PREVIEW_ATOMS:
            self.warn_large_preview(meta, len(points), includes_boundary=True)
            return
        self.show_preview_button.set_visibility(False)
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
        if not preserve_view:
            if camera:
                self.apply_specimen_view(fitted_specimen_view(self.specimen_fit_points,
                    np.asarray(camera["position"]) - camera["target"], camera["up"], radius))
            else:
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
        if not count:
            info += " | entrance plane: no specimen traversed"
        self.specimen_info.set_text(info)
        self.render_cell_details(meta, details, cell)
        self.export_button.enable()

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
            angles = [f"{np.rad2deg(np.arccos(np.clip(np.dot(matrix[i], matrix[j]) / (lengths[i] * lengths[j]), -1, 1))):.6g}"
                      if lengths[i] * lengths[j] > 0 else "n/a" for i, j in ((1, 2), (0, 2), (0, 1))]
            lines.append(f"{label}:\n  a, b, c = {', '.join(f'{v:.6g}' for v in lengths)} nm"
                         f"; alpha, beta, gamma = {', '.join(angles)} deg")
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
            lines.append(f"Actual atoms per sampled full slab: {min(counts)} to {max(counts)}; mean {np.mean(counts):.6g}")
        if meta.get("occupancy_summary"):
            lines.append(meta["occupancy_summary"])
        if "preview_thickness_nm" in meta and meta["method"] == "bloch":
            lines.append(f"Bloch propagation thickness: {meta['preview_thickness_nm']:.6g} nm; the periodic reference cell is unchanged.")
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
        self.configure_specimen_series(meta)
        self.render_specimen(backend.specimen_frame_meta(meta, 0) if self.specimen_series_meta else meta)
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

    def configure_specimen_series(self, meta):
        self.specimen_request += 1
        self.specimen_series_meta = meta if meta and meta.get("specimen_frames") else None
        self.specimen_index = 0
        frames = meta.get("specimen_frames", []) if meta else []
        self.specimen_slider.props(f"max={max(1, len(frames)-1)}")
        self.specimen_slider.set_value(0)
        self.specimen_slider.set_visibility(len(frames) > 1)
        self.update_specimen_frame_label()
        if meta and not frames and len(meta.get("frames", [])) > 1:
            self.specimen_frame_label.set_text("Only the initial specimen geometry is available in this saved result.")

    def update_specimen_frame_label(self):
        meta = self.specimen_series_meta
        if not meta:
            self.specimen_frame_label.set_text("")
            return
        frames = meta["specimen_frames"]
        frame = frames[self.specimen_index]
        if meta["spec"]["experiment"] == "precession":
            text = (f"Azimuth {self.specimen_index+1}/{len(frames)} | {frame['angle_deg']:.6g} deg"
                    f" | cone {meta['spec']['precession_mrad']:g} mrad | diffraction: precession average")
        else:
            text = (f"Frame {self.specimen_index+1}/{len(frames)} | thickness {frame['thickness_nm']:.6g} nm"
                    f" | rotation {frame['angle_deg']:.6g} deg")
        self.specimen_frame_label.set_text(text)

    def show_specimen_frame(self):
        # Capture before NiceGUI schedules the coroutine; a newer project can invalidate it.
        meta, index = self.specimen_series_meta, self.specimen_index
        self.specimen_request += 1
        return self._show_specimen_frame(meta, index, self.specimen_request)

    async def _show_specimen_frame(self, meta, index, request):
        async with self.specimen_frame_lock:
            if request != self.specimen_request:
                return
            self.specimen_frame_label.set_text(f"Loading specimen frame {index+1}...")
            try:
                camera = None
                if self.specimen_fit_points is not None:
                    camera = await ui.run_javascript(f"""
                        const scene = getElement({self.scene.id});
                        if (!scene?.camera) return null;
                        return {{position: scene.camera.position.toArray(), up: scene.camera.up.toArray(),
                                 target: scene.controls.target.toArray()}};
                    """)
                selected = await asyncio.to_thread(backend.specimen_frame_meta, meta, index)
                if request != self.specimen_request:
                    return
                self.render_specimen(selected, camera=camera)
                self.update_specimen_frame_label()
            except Exception as exc:
                if request == self.specimen_request:
                    self.clear_specimen_view()
                    self.specimen_frame_label.set_text(f"Unable to display specimen frame: {exc}")

    def change_specimen_frame(self, event):
        meta = self.specimen_series_meta
        if self.refreshing or self.exporting or not meta or int(event.value) == self.specimen_index:
            return
        self.specimen_index = min(max(0, int(event.value)), len(meta["specimen_frames"])-1)
        self.frame = meta["specimen_frames"][self.specimen_index]["result_frame"]
        self.frame_slider.set_value(self.frame)
        self.render_result()
        return self.show_specimen_frame()

    def change_frame(self, event):
        if self.refreshing or self.exporting or not self.result or int(event.value) == self.frame:
            return
        meta = self.result[0]
        self.frame = min(max(0, int(event.value)), len(meta["frames"])-1)
        self.frame_slider.set_value(self.frame)
        self.render_result()
        if meta.get("specimen_frames"):
            if self.specimen_series_meta is not meta:
                self.configure_specimen_series(meta)
            self.specimen_index = next(i for i, f in enumerate(meta["specimen_frames"]) if f["result_frame"] == self.frame)
            self.specimen_slider.set_value(self.specimen_index)
            return self.show_specimen_frame()

    def selected_colorscale(self):
        name = self.color_scale.value
        if name == "default":
            name = "Magma" if self.view_mode.value == "pixels" else "Viridis"
        return name + ("_r" if self.reverse_scale.value else "")

    def display_normalization(self, detector=False, frame=None):
        frame = self.frame if frame is None else frame
        if self.normalize_direct.value:
            reference = direct_beam_reference(self.result[1], frame, detector)
            if reference is not None:
                return reference, "I / direct beam", ""
            return 1., "I / incident beam", (
                "Direct-beam normalization unavailable: the reference is missing, zero or too small for a finite ratio. "
                "Showing incident-beam-relative intensities for this frame.")
        return 1., "I / incident beam", ""

    def render_result(self):
        if self.refreshing:
            return
        monochrome = self.view_mode.value == "monochrome"
        self.single_color_controls.set_visibility(monochrome)
        self.color_scale.set_visibility(not monochrome)
        self.reverse_scale.set_visibility(not monochrome)
        if not self.result:
            return
        meta, arrays = self.result
        i = self.frame
        floor = max(float(self.floor.value or 1e-8), 1e-16)
        detector = self.view_mode.value == "pixels" and f"pixels_{i}" in arrays
        divisor, intensity_label, note = self.display_normalization(detector)
        self.normalization_note.set_text(note)
        self.normalization_note.set_visibility(bool(note))
        colorbar_title = f"{self.scale.value}<br>{intensity_label}"
        colorscale = self.selected_colorscale()
        fig = self.empty_figure()
        if detector:
            raw = arrays[f"pixels_{i}"] / divisor
            qx, qy = arrays[f"qx_{i}"], arrays[f"qy_{i}"]
            if not self.central.value:
                raw[np.argmin(abs(qx)), np.argmin(abs(qy))] = 0
            z = display_values(raw, self.scale.value, floor)
            fig.add_trace(go.Heatmap(x=qx.tolist(), y=qy.tolist(), z=z.T.tolist(),
                          customdata=[[format_intensity(v) for v in row] for row in raw.T],
                          colorscale=colorscale, colorbar=dict(title=colorbar_title),
                          hovertemplate="qx: %{x:.5g} nm^-1<br>qy: %{y:.5g} nm^-1<br>" + intensity_label + ": %{customdata}<extra></extra>"))
            if self.labels.value:
                label_divisor, _, _ = self.display_normalization()
                pos, _vals, labels = visible_reflections(arrays, i, floor, self.central.value, detector=True, divisor=label_divisor)
                xy, labels = detector_labels(pos, labels)
                fig.add_trace(go.Scatter(x=[p[0] for p in xy], y=[p[1] for p in xy], mode="text", text=labels,
                                        textposition="top right", textfont=dict(color="white", size=12,
                                            shadow="0 0 2px #000, 0 0 2px #000"),
                                        hoverinfo="skip", showlegend=False))
        else:
            pos, vals, labels = visible_reflections(arrays, i, floor, self.central.value, divisor=divisor)
            custom = [[label, format_intensity(v)] for label, v in zip(labels, vals)]
            if monochrome:
                color, brightness, sizes = self.single_color_style(vals, divisor)
                marker = dict(size=sizes.tolist(), color=color, opacity=brightness.tolist(), line=dict(width=0))
                fig.update_layout(plot_bgcolor="#000000", xaxis_showgrid=False, yaxis_showgrid=False)
            else:
                marker = dict(size=10, color=display_values(vals, self.scale.value, floor).tolist(), colorscale=colorscale,
                              showscale=True, colorbar=dict(title=colorbar_title))
            fig.add_trace(go.Scatter(x=pos[:,0].tolist(), y=pos[:,1].tolist(), mode="markers+text" if self.labels.value else "markers",
                          text=labels if self.labels.value else None, textposition="top right", customdata=custom,
                          marker=marker, textfont=dict(color="#E5E7EB") if monochrome else None,
                          hovertemplate="%{customdata[0]}<br>" + intensity_label + ": %{customdata[1]}<br>qx: %{x:.5g} nm^-1<br>qy: %{y:.5g} nm^-1<extra></extra>"))
        fig.update_layout(xaxis=dict(title="qx (1/nm)", zeroline=False), yaxis=dict(title="qy (1/nm)", scaleanchor="x", scaleratio=1, zeroline=False))
        self.pattern.update_figure(self.plot_data(fig))
        frame = meta["frames"][i]
        self.frame_label.set_text(f"Frame {i+1}/{len(meta['frames'])} | thickness {frame['thickness_nm']:.6g} nm | rotation {frame['angle_deg']:.6g} deg")
        order = np.argsort(arrays["intensities"][i])[::-1][:2000]
        self.table.rows = [{"hkl": " ".join(str(int(n)) for n in arrays["hkl"][j]), "intensity": float(f"{arrays['intensities'][i,j]:.8g}"),
                           **{k: float(f"{v:.6g}") for k, v in zip(("qx", "qy", "qz"), arrays["positions"][i,j])}} for j in order]
        self.table.update()
        self.table_note.set_text(f"{len(order)} of {len(arrays['hkl'])} reflections; CSV contains all calculated reflections.")

    def single_color_style(self, values, divisor=1., frame=None):
        color = str(self.spot_color.value or "").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = SINGLE_COLOR_DEFAULT
        peak = float(self.result[1]["intensities"][self.frame if frame is None else frame].max(initial=0.)) / divisor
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

    def check_export_cancelled(self):
        if self.export_cancelled:
            raise ImageExportCancelled()

    async def image_png(self, kind):
        if kind == "specimen":
            async with self.specimen_frame_lock:
                if self.specimen_fit_points is None:
                    raise ValueError("Display the specimen before exporting it. A skipped large preview is not rendered automatically.")
                return await self.scene.png(self.image_dpi(), str(self.export_background.value),
                                             self.export_transparent.value, self.export_hide_axes.value)
        return self.png_bytes() if kind == "diffraction" else self.potential_png_bytes()

    def series_image_name(self, name, kind, index):
        meta = self.result[0]
        frame = meta["specimen_frames" if kind == "specimen" else "frames"][index]
        experiment = meta["spec"]["experiment"]
        value, unit = (frame["thickness_nm"], "nm") if experiment == "thickness" else (frame["angle_deg"], "deg")
        label = "azimuth" if experiment == "precession" else experiment
        return f"{name}_{kind}_{index+1:04d}_{label}_{value:.6g}{unit}.png"

    async def write_specimen_series(self, archive, name):
        async with self.specimen_frame_lock:
            if self.specimen_fit_points is None:
                raise ValueError("Display the specimen before exporting its series.")
            original = self.preview_meta
            original_camera = copy.deepcopy(self.scene.camera)
            approved_count = max(LARGE_PREVIEW_ATOMS, len(self.specimen_fit_points)-8)
            camera = await self.scene.save_export_view()
            try:
                count = self.export_frame_count("specimen")
                for index in range(count):
                    self.check_export_cancelled()
                    self.export_progress.set_text(f"Specimen: {index+1} / {count}")
                    selected = await asyncio.to_thread(backend.specimen_frame_meta, self.result[0], index)
                    if len(selected["preview"]["positions_nm"]) <= approved_count:
                        points, _ = specimen_display_atoms(selected["preview"], specimen_periodic_axes(selected))
                        allowed = len(points) <= approved_count
                        del points
                    else:
                        allowed = False
                    if not allowed:
                        raise ValueError(f"Specimen frame {index+1} exceeds the approved preview size. "
                                         "Display and approve the largest specimen frame first, then retry the series export.")
                    self.check_export_cancelled()
                    self.render_specimen(selected, allow_large=True, camera=camera)
                    png = await self.scene.png(self.image_dpi(), str(self.export_background.value),
                                               self.export_transparent.value, self.export_hide_axes.value)
                    self.check_export_cancelled()
                    archive.writestr(self.series_image_name(name, "specimen", index), png)
            finally:
                self.render_specimen(original, allow_large=True, preserve_view=True)
                self.scene.camera = original_camera
                await self.scene.restore_export_view()

    async def image_series_bytes(self, kind, name):
        # Keep only one rendered frame in memory while assembling the archive.
        with tempfile.TemporaryFile() as output:
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
                if kind == "specimen":
                    await self.write_specimen_series(archive, name)
                else:
                    count = self.export_frame_count(kind)
                    for index in range(count):
                        self.check_export_cancelled()
                        self.export_progress.set_text(f"Diffraction: {index+1} / {count}")
                        await asyncio.sleep(0)
                        png = self.png_bytes(frame=index)
                        self.check_export_cancelled()
                        archive.writestr(self.series_image_name(name, kind, index), png)
            self.check_export_cancelled()
            output.seek(0)
            return output.read()

    async def export_result(self):
        if self.exporting:
            return
        try:
            if self.job:
                raise ValueError("Wait for the current calculation to finish before exporting.")
            self.exporting = True
            self.export_cancelled = False
            self.export_dialog.props("persistent")
            self.export_fields.props("inert")
            self.export_progress.set_text("Preparing export...")
            self.export_progress.set_visibility(True)
            self.update_export_controls()
            name = self.safe_name(self.export_name.value)
            kind = self.export_format.value
            if kind == "png":
                selected = [key for key in ("specimen", "diffraction", "potential") if getattr(self, f"export_{key}").value]
                if not selected:
                    raise ValueError("Select at least one image to export.")
                if any(key != "specimen" for key in selected) and not self.result:
                    raise ValueError("Run a calculation before exporting diffraction or potential images.")
                if self.export_series.value:
                    for key in selected:
                        self.check_export_cancelled()
                        if self.export_frame_count(key) > 1:
                            data = await self.image_series_bytes(key, name)
                            filename = f"{name}_{key}_series.zip"
                        else:
                            data = await self.image_png(key)
                            filename = f"{name}_{key}.png"
                        self.check_export_cancelled()
                        await self.deliver(data, filename)
                    self.export_dialog.close()
                    return
                images = {}
                for key in selected:
                    self.check_export_cancelled()
                    images[name + "_" + key + ".png"] = await self.image_png(key)
                for filename, data in images.items():
                    self.check_export_cancelled()
                    await self.deliver(data, filename)
                self.export_dialog.close()
                return
            if not self.result:
                raise ValueError("Run a calculation before exporting numerical results.")
            meta, arrays = self.result
            spec = backend.SimulationSpec.from_dict(meta["spec"])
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
                raise ValueError("Unknown export format.")
            self.check_export_cancelled()
            await self.deliver(data, name + suffix)
            self.export_dialog.close()
        except ImageExportCancelled:
            ui.notify("Export cancelled. Any files already saved are retained.", type="info")
        except Exception as exc:
            ui.notify(f"Export failed: {exc}", type="negative")
        finally:
            self.exporting = False
            self.export_dialog.props(remove="persistent")
            self.export_fields.props(remove="inert")
            self.export_progress.set_visibility(False)
            self.update_export_controls()

    def image_dpi(self):
        dpi = int(self.export_dpi.value or 300)
        if not 72 <= dpi <= 1200:
            raise ValueError("Image quality must be 72 to 1200 dpi.")
        return dpi

    def potential_png_bytes(self):
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        if not self.result or "potential" not in self.result[1]:
            raise ValueError("This result has no projected potential. Run a multislice calculation to export it.")
        meta, arrays = self.result
        values = arrays["potential"]
        extent = meta["potential_extent_nm"]
        x, y = [np.arange(n)*length/n for n, length in zip(values.shape, extent)]
        fig = Figure(figsize=(6, 6), dpi=self.image_dpi(), layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot()
        artist = ax.pcolormesh(x, y, values.T, cmap=diffraction_colormap("Cividis"), shading="nearest")
        fig.colorbar(artist, ax=ax, label="V \u00c5")
        ax.set(xlabel="x (nm)", ylabel="y (nm)", aspect="equal",
               title=meta.get("potential_description", "Static projected potential"))
        return self.finish_plot_png(fig)

    def png_bytes(self, frame=None):
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        meta, arrays = self.result
        fig = Figure(figsize=(6, 6), dpi=self.image_dpi(), layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot()
        hide_labels = self.export_hide_labels.value
        i = self.frame if frame is None else frame
        floor = max(float(self.floor.value or 1e-8), 1e-16)
        monochrome = self.view_mode.value == "monochrome"
        detector = self.view_mode.value == "pixels" and f"pixels_{i}" in arrays
        divisor, intensity_label, _ = self.display_normalization(detector, frame=i)
        cmap = diffraction_colormap(self.selected_colorscale())
        if detector:
            raw = arrays[f"pixels_{i}"] / divisor
            qx, qy = arrays[f"qx_{i}"], arrays[f"qy_{i}"]
            if not self.central.value:
                raw[np.argmin(abs(qx)), np.argmin(abs(qy))] = 0
            artist = ax.pcolormesh(qx, qy, display_values(raw, self.scale.value, floor).T, cmap=cmap, shading="nearest")
            if self.labels.value and not hide_labels:
                from matplotlib import patheffects
                label_divisor, _, _ = self.display_normalization(frame=i)
                pos, _vals, labels = visible_reflections(arrays, i, floor, self.central.value, detector=True, divisor=label_divisor)
                xy, labels = detector_labels(pos, labels)
                for point, label in zip(xy, labels):
                    ax.annotate(label, point, xytext=(4, 4), textcoords="offset points", fontsize=7, color="white",
                                path_effects=[patheffects.withStroke(linewidth=1.5, foreground="black")], clip_on=True)
        else:
            pos, vals, labels = visible_reflections(arrays, i, floor, self.central.value, divisor=divisor)
            if monochrome:
                from matplotlib.colors import to_rgb
                color, brightness, sizes = self.single_color_style(vals, divisor, frame=i)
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
                artist = ax.scatter(pos[:,0], pos[:,1], c=display_values(vals, self.scale.value, floor), cmap=cmap, s=28)
            if self.labels.value and not hide_labels:
                for xy, label in zip(pos, labels):
                    ax.annotate(label, xy[:2], xytext=(4,4), textcoords="offset points", fontsize=7,
                                color="white" if monochrome else "black")
        if not monochrome:
            fig.colorbar(artist, ax=ax, label=self.scale.value + " " + intensity_label)
        ax.set(xlabel="qx (1/nm)", ylabel="qy (1/nm)", aspect="equal", title=meta["spec"]["source"]["name"])
        return self.finish_plot_png(fig)

    def finish_plot_png(self, fig):
        if self.export_hide_labels.value:
            for axes in fig.axes:
                axes.set(title="", xlabel="", ylabel="")
                for minor in (False, True):
                    axes.set_xticks([], minor=minor)
                    axes.set_yticks([], minor=minor)
                axes.xaxis.offsetText.set_visible(False)
                axes.yaxis.offsetText.set_visible(False)
        out = io.BytesIO()
        fig.savefig(out, format="png")
        return out.getvalue()
