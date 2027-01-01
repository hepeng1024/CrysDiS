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
from math import ceil
from pathlib import Path
from uuid import uuid4

import numpy as np
import plotly.graph_objects as go
from plotly.colors import get_colorscale, unlabel_rgb
from nicegui import app, ui

import CrysDiS_abtem_backend as backend
import CrysDiS_multiphase_ui as multi
from CrysDiS_stack import layer_slices
import CrysDiS_numerics as numerics
from CrysDiS_scene import THREE_SCENE_IMPORT, THREE_SCENE_OBJECTS

_JOB_SLOT = threading.BoundedSemaphore(1)
_JOBS = weakref.WeakSet()
AFFINE_DISPLAY_ZERO = 1e-12
SINGLE_COLOR_DEFAULT = "#60D0C0"
LARGE_PREVIEW_ATOMS = 1_000_000
MAX_SPECIMEN_EXPORT_EDGE = 4096
INDEX_LABEL_LIMIT = 80
INDEX_LABEL_MIN_RELATIVE = .01  # Caption selection only; never a diffraction intensity cutoff.
DIFFRACTION_COLOR_SCALES = {"default": "Default", **{name: name for name in (
    "Viridis", "Magma", "Cividis", "Inferno", "Plasma", "Turbo", "Gray", "Hot", "Blues", "Greens", "Ice", "Thermal")}}

# Fit labels in screen space after Plotly has established the actual axes/zoom.
INDEX_LABEL_LAYOUT = r"""
    if (!el.saedIndexLayout) {
        el.saedIndexLayout = () => {
            const xa = el._fullLayout?.xaxis, ya = el._fullLayout?.yaxis;
            if (!xa || !ya || !el.getClientRects().length) return;
            const labels = [];
            let limit = 80;
            for (const group of el.querySelectorAll('.scatterlayer .trace')) {
                const trace = group.__data__?.[0]?.trace;
                if (!trace?.meta?.saed_indices) continue;
                limit = trace.meta.saed_label_limit;
                for (const node of group.querySelectorAll('.textpoint')) {
                    const text = node.querySelector('text'), i = text?.__data__?.i;
                    node.style.visibility = 'hidden';
                    if (i === undefined || !trace.meta.saed_label_eligible[i]) continue;
                    const x = xa.l2p(trace.x[i]), y = ya.l2p(trace.y[i]);
                    if (!Number.isFinite(x + y) || x < 0 || y < 0 || x > xa._length || y > ya._length) continue;
                    text.setAttribute('x', 0); text.setAttribute('y', 0);
                    text.setAttribute('text-anchor', 'start');
                    text.style.fontSize = '12px';
                    labels.push({node, text, x, y, i, priority: trace.customdata[i][1],
                                 gap: trace.meta.saed_label_gap, box: text.getBBox()});
                }
            }
            // Spatial buckets keep dense patterns from requiring all-pairs comparisons.
            const grid = new Map(), cell = 48;
            const keys = b => {
                const result = [];
                for (let x = Math.floor(b[0]/cell); x <= Math.floor(b[2]/cell); x++)
                    for (let y = Math.floor(b[1]/cell); y <= Math.floor(b[3]/cell); y++) result.push(`${x},${y}`);
                return result;
            };
            const insert = b => {for (const k of keys(b)) {if (!grid.has(k)) grid.set(k, []); grid.get(k).push(b);}};
            const intersects = b => keys(b).some(k => (grid.get(k) || []).some(a =>
                b[0] < a[2] && b[2] > a[0] && b[1] < a[3] && b[3] > a[1]));
            // Visit columns in rounds so one dense column cannot consume every caption.
            const columns = [];
            for (const p of labels.sort((a,b) => a.x-b.x || a.i-b.i)) {
                let column = columns[columns.length-1];
                if (!column || p.x-column.x > 1) {column = {x:p.x, points:[], next:0}; columns.push(column);}
                column.points.push(p);
            }
            for (const column of columns) column.points.sort((a,b) => b.priority-a.priority || a.i-b.i);
            columns.sort((a,b) => b.points[0].priority-a.points[0].priority || a.x-b.x);
            let shown = 0, pending = true;
            while (pending && shown < limit) {
                pending = false;
                for (const column of columns) {
                    if (shown >= limit) break;
                    while (column.next < column.points.length) {
                        pending = true;
                        const p = column.points[column.next++], w = p.box.width, h = p.box.height;
                        const left = p.x-w/2, top = p.y-p.gap-h, b = [left-3,top-3,left+w+3,top+h+3];
                        if (b[0] < 0 || b[1] < 0 || b[2] > xa._length || b[3] > ya._length || intersects(b)) continue;
                        p.node.setAttribute('transform', `translate(${left-p.box.x},${top-p.box.y})`);
                        p.node.style.visibility = 'visible';
                        insert(b);
                        insert([p.x-3, p.y-3, p.x+3, p.y+3]);
                        shown++;
                        break;
                    }
                }
            }
        };
    }
    el.saedIndexLayout();
"""


class ImageExportCancelled(Exception):
    pass


def project_import_limit_bytes():
    """Reserve memory for decompression, array copies and plotting, including on hosts."""
    from CrysDiS_batch import machine_resources
    try:
        _, budget_mb = machine_resources()  # 75% of available RAM; use two-thirds for a 50% import allowance.
        return max(1, min(16 * 1024**3, budget_mb * 1024**2 * 2 // 3))
    except (OSError, ValueError, RuntimeError):
        return 1024**3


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
            {THREE_SCENE_IMPORT}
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
            {THREE_SCENE_OBJECTS}
            const scene = getElement({self.id}), ids = {json.dumps(list(self.objects))};
            const batch = {json.dumps(batch_id)}, start = performance.now();
            while (!scene?.renderer || scene.is_initialized === false ||
                   !ids.every(id => sceneMesh(scene.objects.get(id)) && !scene.objects.get(id).ready_promise) ||
                   (batch && !sceneMesh(scene.objects.get(batch))?.userData.saedAtoms) || scene.camera_tween?.isPlaying()) {{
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
            {THREE_SCENE_IMPORT}
            const scene = getElement({self.id}), opts = {json.dumps(options)};
            if (!scene?.renderer || !scene.camera || scene.is_initialized === false)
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
            {THREE_SCENE_IMPORT}
            {THREE_SCENE_OBJECTS}
            const scene = getElement({self.id});
            {self.sector_script}
            for (const [id, sectors] of Object.entries({json.dumps(self.atom_sectors)})) {{
                const atom = await readySceneMesh(scene, id);
                if (atom) applyOccupancySectors(atom, sectors);
            }}
            const batch = {json.dumps(self.atom_batch)};
            const group = batch && await readySceneMesh(scene, batch.id);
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
            {THREE_SCENE_OBJECTS}
            const scene = getElement({self.id});
            const geometries = new Set(), materials = new Set();
            scene?.objects.forEach(object => sceneMesh(object)?.traverse(child => {{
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
            self.wave_folder = None
            if spec.wave_storage != "off" and not prepare_only:
                if not self.autosave_path or not autosave_folder:
                    raise ValueError("Save waves requires local autosave. For hosted sessions export a batch job.")
                self.wave_folder = self.autosave_path.with_suffix(".waves")
            backend.write_json(self.path / "request.json", {"spec": asdict(spec), "prepare_only": prepare_only,
                "autosave_path": str(self.autosave_path) if self.autosave_path else None,
                "wave_folder": str(self.wave_folder) if self.wave_folder else None})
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


def intensity_range(values, scale="linear"):
    """Raw data extrema, excluding exact zeros only for a logarithmic minimum."""
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values) & (values >= 0)]
    high = float(values.max(initial=0.))
    if scale == "log":
        values = values[values > 0]
    return (float(values.min()) if values.size else 0., high)


def logarithmic_minimum(values, limits):
    low, high = limits
    if 0 < low < high:
        return low
    positive, _ = intensity_range(values, "log")
    if 0 < positive < high:
        return positive
    # A zero lower bound needs a finite log coordinate, even outside the data range.
    return max(high / 10, np.nextafter(0., 1.)) if high > 0 else 1.


def display_values(values, scale="log", floor=None):
    values = np.maximum(np.asarray(values, dtype=float), 0)
    if scale == "log":
        if floor is None:
            floor = logarithmic_minimum(values, intensity_range(values, "log"))
        return np.log10(np.maximum(values, floor))
    if scale == "sqrt":
        return np.sqrt(values)
    return values


def contrast_domain(values, scale, floor=None, limits=None):
    """Color limits in transformed units; input limits are linear intensities."""
    if limits is None:
        low, high = intensity_range(values, scale)
    else:
        low, high = map(float, limits)
        if not np.isfinite([low, high]).all() or not 0 <= low <= high:
            raise ValueError("Intensity limits require 0 <= minimum <= maximum.")
    if floor is None:
        floor = logarithmic_minimum(values, (low, high))
    bounds = display_values([low, high], scale, floor)
    if bounds[1] <= bounds[0]:
        # Constant data still need a nonzero plotting span; keep reported extrema exact.
        if high > 0:
            bounds[0] -= max(abs(bounds[0]) * 1e-6, 1e-6 if scale == "log" else np.finfo(float).tiny)
        else:
            bounds[1] = bounds[0] + 1.
    return bounds


def detector_display(values, qx, qy, sigma=0., direct=True):
    """Blur linear intensity, never the log values or the stored simulation."""
    from scipy.ndimage import gaussian_filter
    output = np.maximum(np.asarray(values, dtype=float), 0.).copy()
    if not direct:
        output[np.argmin(abs(qx)), np.argmin(abs(qy))] = 0.
    if sigma > 0:
        output = gaussian_filter(output, sigma=float(sigma), mode="reflect")
    return output


def detector_axis_range(coordinates):
    """Outer pixel edges from saved reciprocal-space pixel-center coordinates."""
    q = np.asarray(coordinates, dtype=float)
    if len(q) < 2:
        return None  # One center alone does not define the pixel width.
    edges = (float(q[0] - (q[1] - q[0]) / 2), float(q[-1] + (q[-1] - q[-2]) / 2))
    return min(edges), max(edges)


def intensity_histogram(values, logarithmic=True, bins=100):
    """Return bin centers, widths, counts and the exact edges used for counting."""
    values = np.asarray(values, dtype=float).ravel()
    values = values[np.isfinite(values) & (values >= 0)]
    low, high = intensity_range(values, "log" if logarithmic else "linear")
    if logarithmic:
        if high == 0:
            low, high = 1., 10.
        elif low == high:
            low = max(high / 10, np.nextafter(0., 1.))
            if low == high:
                high = np.nextafter(high, np.inf)
        edges = np.unique(np.geomspace(low, high, bins + 1))
        values = np.maximum(values, low)  # Include zeros in the leftmost bin.
        centers = np.exp((np.log(edges[:-1]) + np.log(edges[1:])) / 2)
    else:
        if low == high:
            low, high = (0., high) if high > 0 else (0., 1.)
        edges = np.unique(np.linspace(low, high, bins + 1))
        centers = (edges[:-1] + edges[1:]) / 2
    counts, _ = np.histogram(values, edges)
    return centers, np.diff(edges), counts, edges


def single_color_spot_style(values, peak, size_scaling, scale="linear", floor=None):
    """Display-only contrast, anchored to the unfiltered frame's peak."""
    values = np.maximum(np.asarray(values, dtype=float), 0.)
    relative = np.clip(values / peak, 0., 1.) if peak > 0 else np.zeros_like(values)
    brightness = relative
    if scale == "sqrt":
        brightness = np.sqrt(relative)
    elif scale == "log" and peak > 0:
        if floor is None:
            floor = logarithmic_minimum(values, intensity_range(values, "log"))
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


def intensity_ticks(low, high, logarithmic=False):
    """Readable positions with the same value-based formatting as spot hover labels."""
    from matplotlib.ticker import LogLocator, MaxNLocator
    low, high = sorted((float(low), float(high)))
    if not np.isfinite([low, high]).all():
        return {}
    if low == high:
        return dict(tickmode="array", tickvals=[low], ticktext=[format_intensity(low)])
    locator = LogLocator(numticks=7) if logarithmic and low > 0 else MaxNLocator(nbins=5)
    ticks = locator.tick_values(low, high)
    ticks = ticks[np.isfinite(ticks) & (ticks >= low) & (ticks <= high)]
    if len(ticks) < 2:
        ticks = np.linspace(low, high, 3)
    return dict(tickmode="array", tickvals=ticks.tolist(), ticktext=[format_intensity(v) for v in ticks])


class IntensityInput(ui.number):
    """Format the input without rounding the stored numerical value."""
    def _value_to_model_value(self, value):
        return None if value is None else format_intensity(float(value))

    def sanitize(self):
        super().sanitize()
        self._props[self.VALUE_PROP] = self._value_to_model_value(self.value)
        self.update()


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


def reflection_name(arrays, j, layers=None):
    prefix = ""
    if "grain_ids" in arrays:
        ref = int(arrays["grain_ids"][j])
        prefix = (layers[ref] if layers else f"L{ref+1}") + " "
    return prefix + "(" + ",".join(str(int(n)) for n in arrays["hkl"][j]) + ")"


def visible_reflections(arrays, frame, direct=True, detector=False, divisor=1., layers=None):
    values = np.asarray(arrays["intensities"][frame], dtype=float) / divisor
    positions = arrays["positions"][frame]
    mask = values > 0
    if not direct:
        mask &= np.any(arrays["hkl"] != 0, axis=1)
    if detector:
        for axis, key in enumerate(("qx", "qy")):
            extent = arrays[f"{key}_{frame}"]
            mask &= (positions[:, axis] >= extent.min()) & (positions[:, axis] <= extent.max())
    labels = [reflection_name(arrays, j, layers) for j in np.flatnonzero(mask)]
    return positions[mask], values[mask], labels


def detector_labels(positions, labels):
    # Coincident projected reflections share a label instead of overlapping text.
    groups = {}
    for position, label in zip(positions, labels):
        key = tuple(np.round(position[:2], 7))
        groups.setdefault(key, []).append(label)
    return list(groups), [" / ".join(items) for items in groups.values()]


def index_label_data(positions, values, labels):
    """One compact caption per projected spot, with all indices retained for hover."""
    order = np.argsort(-np.asarray(values), kind="stable")
    groups = {}
    for i in order:
        key = tuple(np.round(positions[i][:2], 7))
        groups.setdefault(key, []).append((labels[i], float(values[i])))
    members = list(groups.values())
    captions = [items[0][0] + (f" +{len(items)-1}" if len(items) > 1 else "") for items in members]
    return list(groups), captions, members, [items[0][1] for items in members]


def index_label_eligibility(xy, strengths):
    """Keep weak reflections hoverable, but label relative to the diffracted beams."""
    strengths = np.asarray(strengths, dtype=float)
    if not len(strengths):
        return np.zeros(0, dtype=bool)
    diffracted = np.any(np.abs(xy) > 1e-7, axis=1)
    reference = strengths[diffracted].max(initial=0.) or strengths.max(initial=0.)
    threshold = INDEX_LABEL_MIN_RELATIVE * reference * (1 - 8 * np.finfo(float).eps)
    return (strengths > 0) & (strengths >= threshold)


def index_label_trace(positions, values, labels, color, intensity_label, pixels=None, shadow=False, marker_diameter=10):
    xy, captions, groups, strengths = index_label_data(positions, values, labels)
    custom = [[" / ".join(label for label, _ in items), strength,
               "<br>".join(f"{label}: {format_intensity(value)}" for label, value in items)]
              for items, strength in zip(groups, strengths)]
    pixel_hover = ""
    if pixels is not None:
        qx, qy, raw, pixel_units = pixels
        for point, row in zip(xy, custom):
            row.append(format_intensity(raw[np.argmin(abs(qx-point[0])), np.argmin(abs(qy-point[1]))]))
        pixel_hover = f"Pixel {pixel_units}: %{{customdata[3]}}<br>"
    return go.Scatter(x=[p[0] for p in xy], y=[p[1] for p in xy], text=captions,
        mode="markers+text", textposition="top center", meta=dict(saed_indices=True,
            saed_label_eligible=index_label_eligibility(xy, strengths).tolist(), saed_label_limit=INDEX_LABEL_LIMIT,
            saed_label_gap=max(8., float(marker_diameter)/2 + 4)),
        marker=dict(size=8, color="rgba(0,0,0,0)", line=dict(width=0)),
        textfont=dict(size=12, color=color, shadow="0 0 2px #000, 0 0 2px #000" if shadow else "none"),
        customdata=custom,
        hovertemplate=pixel_hover + f"Indexed {intensity_label}:<br>%{{customdata[2]}}"
            + "<br>qx: %{x:.5g} nm^-1<br>qy: %{y:.5g} nm^-1<extra></extra>",
        showlegend=False)


def draw_index_labels(ax, positions, values, labels, color, shadow=False, gap=6.):
    """Center PNG captions above their spots, omitting weak or crowded labels."""
    from matplotlib.font_manager import FontProperties
    from matplotlib.transforms import Bbox
    xy, captions, _groups, strengths = index_label_data(positions, values, labels)
    if not xy:
        return
    ax.figure.canvas.draw()
    renderer = ax.figure.canvas.get_renderer()
    unit = 72 / ax.figure.dpi
    points = ax.transData.transform(xy) * unit
    bounds = ax.bbox.extents * unit
    visible = np.all((points >= bounds[:2]) & (points <= bounds[2:]), axis=1) & index_label_eligibility(xy, strengths)
    columns = []
    for index in sorted(np.flatnonzero(visible), key=lambda i: (points[i, 0], i)):
        if not columns or points[index, 0] - points[columns[-1][0], 0] > .75:
            columns.append([])
        columns[-1].append(index)
    # index_label_data is already sorted by intensity; round-robin balances columns.
    columns = [iter(column) for column in sorted((sorted(column) for column in columns), key=lambda column: column[0])]
    pending = [next(column, None) for column in columns]
    occupied = []
    selected = []
    while any(index is not None for index in pending) and len(selected) < INDEX_LABEL_LIMIT:
        for slot in range(len(columns)):
            while pending[slot] is not None and len(selected) < INDEX_LABEL_LIMIT:
                index = pending[slot]
                pending[slot] = next(columns[slot], None)
                x, y = points[index]
                width, height, descent = renderer.get_text_width_height_descent(captions[index], FontProperties(size=9), False)
                w, h = width * unit, (height + descent) * unit
                box = Bbox.from_extents(x-w/2-2.25, y+gap-2.25, x+w/2+2.25, y+gap+h+2.25)
                if (box.x0 < bounds[0] or box.y0 < bounds[1] or box.x1 > bounds[2] or box.y1 > bounds[3]
                        or any(box.overlaps(other) for other in occupied)):
                    continue
                selected.append(index)
                occupied.extend((box, Bbox.from_extents(x-2.25, y-2.25, x+2.25, y+2.25)))
                break
    for index in selected:
        annotation = ax.annotate(captions[index], xy[index], xytext=(0, gap), textcoords="offset points",
                                 fontsize=9, color=color, va="bottom", ha="center", clip_on=True)
        annotation.set_in_layout(False)
        if shadow:
            from matplotlib import patheffects
            annotation.set_path_effects([patheffects.withStroke(linewidth=1.5, foreground="black")])


def specimen_view(points, view, radius):
    # Camera positions are relative to the specimen, not the viewing direction.
    direction, up = {"beam": ([0, 0, -1], [0, -1, 0]),
                     "side": ([-1, 0, 0], [0, 0, -1]),
                     "oblique": ([-5, 7, -5], [0, 0, -1])}[view]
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
    if meta.get("spec", {}).get("stack"):
        return (True, True, False)
    # A finite slab is only periodic transversely. Its exit face can be closed
    # as a display cell when the thickness is an integer number of repeat cells.
    details = meta.get("preview_preflight", meta.get("preflight", {}))
    repeat = details.get("orthogonal_cell_nm")
    if repeat is not None:
        count = np.linalg.norm(meta["preview"]["cell_nm"][2]) / np.linalg.norm(repeat[2])
        if count >= 1 and np.isclose(count, round(count), atol=1e-8, rtol=0):
            return (True, True, True)
    return (True, True, False)


def specimen_repeat_preview(meta):
    """Use the prepared repeat, not the unrotated source crystal."""
    if meta.get("preview_repeat") is not None:
        return meta["preview_repeat"]
    preview = meta["preview"]
    if meta["method"] == "bloch":
        return preview
    # Older projects only stored the slab; recover its first complete repeat.
    details = meta.get("preview_preflight", meta.get("preflight", {}))
    cell = details.get("orthogonal_cell_nm")
    if cell is None:
        return None
    points = np.asarray(preview["positions_nm"], dtype=float).reshape(-1, 3)
    cell = np.asarray(cell)
    if np.linalg.norm(preview["cell_nm"][2]) + 1e-8 < np.linalg.norm(cell[2]):
        return None
    frac = points @ np.linalg.inv(cell)
    selected = np.flatnonzero(((frac >= -1e-8) & (frac < 1 - 1e-8)).all(axis=1))
    result = dict(preview, positions_nm=points[selected].tolist(), cell_nm=cell.tolist(), atom_count=len(selected))
    for key in ("symbols", "colors", "source_indices"):
        if key in preview:
            result[key] = [preview[key][i] for i in selected]
    return result


def static_specimen_is_schematic(meta):
    preview = meta["preview"]
    count = preview.get("atom_count", preview.get("atom_count_upper_bound", len(preview.get("positions_nm", []))))
    return meta["method"] == "multislice" and count > LARGE_PREVIEW_ATOMS


def static_specimen_frame_meta(meta, index):
    """Keep large static views compact; small views still show every site."""
    summary = backend.specimen_frame_summary(meta, index)
    return summary if static_specimen_is_schematic(summary) else backend.specimen_frame_meta(meta, index)


def static_specimen_png(meta, colors, repeat_colors, *, background="#000000", transparent=False,
                        hide_axes=False, size=1200):
    """Bounded-resolution projection or large-slab schematic, without 3D objects.

    Depth is reduced per output pixel in chunks; coincident projected atoms do
    not need separate drawing primitives. Above one million sites, only the
    repeat cell is projected inside the full slab outline. Simulation is untouched.
    """
    from PIL import Image, ImageColor, ImageDraw, ImageFont
    from matplotlib.font_manager import findfont
    size = max(600, min(int(size), MAX_SPECIMEN_EXPORT_EDGE))
    height = round(size * .84)
    bg = ImageColor.getrgb(background)
    canvas = Image.new("RGBA", (size, height), (*bg, 0 if transparent else 255))
    channels = np.asarray(bg, dtype=float) / 255
    luminance = np.where(channels <= .04045, channels / 12.92, ((channels + .055) / 1.055) ** 2.4)
    text_color = "#000000" if np.dot(luminance, [.2126, .7152, .0722]) > .179 else "#FFFFFF"
    font = ImageFont.truetype(findfont("DejaVu Sans"), max(12, size // 80))
    padding = max(8, round(size / 100))
    preview, repeat = meta["preview"], specimen_repeat_preview(meta)
    schematic = static_specimen_is_schematic(meta)
    schematic_font = findfont("DejaVu Sans:weight=bold")
    dimension_font = ImageFont.truetype(schematic_font, max(16, size // 50))
    if schematic and repeat is None:
        raise ValueError("Repeating cell unavailable; Prepare again for the schematic preview.")
    full_model, full_colors = (repeat, repeat_colors) if schematic else (preview, colors)
    full_axes = (True, True, True) if schematic else specimen_periodic_axes(meta)
    description = "specimen schematic" if schematic else "full specimen"
    panels = ((full_model, full_colors, (0, 1), f"Beam view: {description}", full_axes),
              (full_model, full_colors, (1, 2), f"Side view: {description}", full_axes),
              (repeat, repeat_colors, (0, 1), "Beam view: one repeating cell", (True, True, True)),
              (repeat, repeat_colors, (1, 2), "Side view: one repeating cell", (True, True, True)))
    for number, (model, palette, axes, title, periodic) in enumerate(panels):
        if meta.get("spec", {}).get("stack"):
            periodic = (True, True, False)
            title = title.replace("one repeating cell", "one lateral repeat")
        w, h = size // 2, height // 2
        tile = Image.new("RGBA", (w, h), (*bg, 0 if transparent else 255))
        draw = ImageDraw.Draw(tile)
        draw.text((padding, padding), title, font=font, fill=text_color, anchor="lt")
        if model is None:
            draw.text((padding, padding * 3 + font.size), "Repeat cell unavailable; Prepare again.",
                      font=font, fill=text_color, anchor="lt")
            canvas.paste(tile, (number % 2 * w, number // 2 * h))
            continue
        schematic_view = schematic and number < 2
        cell = np.asarray(model["cell_nm"], dtype=float)
        frame_cell = np.asarray(preview["cell_nm"], dtype=float) if schematic_view else cell
        vertices = np.asarray(list(product((0, 1), repeat=3))) @ frame_cell
        xy = vertices[:, axes]
        low, high = xy.min(0), xy.max(0)
        names = "XYZ"
        dimensions = f"{names[axes[0]]}: {high[0]-low[0]:.4g} nm    {names[axes[1]]}: {high[1]-low[1]:.4g} nm"
        captions = [dimensions]
        if schematic_view:
            details = meta.get("preview_preflight", meta.get("preflight", {}))
            repeats = details.get("repeat_xy")
            if repeats is None:
                repeats = np.rint(np.linalg.norm(frame_cell[:2], axis=1) / np.linalg.norm(cell[:2], axis=1)).astype(int)
            # Schematic spacing keeps the representative repeat legible; captions
            # retain physical dimensions, not these compressed drawing dimensions.
            drawing_cell = frame_cell.copy()
            if number == 0 and not meta.get("spec", {}).get("apertures"):
                drawing_cell[0] = cell[0] * max(2, min(repeats[0], 4))
                drawing_cell[1] = cell[1] * 2
            elif number == 1 and not meta.get("spec", {}).get("stack"):
                drawing_cell[1] = cell[1]
                drawing_cell[2, 2] = max(3 * cell[2, 2], min(frame_cell[2, 2], max(12 * cell[2, 2], 3 * cell[1, 1])))
            xy = (np.asarray(list(product((0, 1), repeat=3))) @ drawing_cell)[:, axes]
            low, high = xy.min(0), xy.max(0)
        # Reserve text bands using rendered font bounds at every export resolution.
        plot_top = 2 * padding + draw.textbbox((0, 0), title, font=font, anchor="lt")[3]
        plot_bottom = h - padding
        if not hide_axes:
            plot_bottom -= padding + sum(draw.textbbox((0, 0), text, font=font, anchor="lt")[3]
                                         for text in captions) + (len(captions) - 1) * padding
        thickness_label = None
        dimension_width = 0
        if axes == (1, 2) and not hide_axes:
            thickness_label = f"{np.linalg.norm(frame_cell[2]):.6g} nm"
            label_box = draw.textbbox((0, 0), thickness_label, font=dimension_font, anchor="lt")
            # Reserve a label gutter independently of the cell's aspect ratio.
            dimension_width = label_box[2] + size / 60 + 2 * padding + max(3, size / 240)
        scale = min((w - 4 * padding - dimension_width) / (high[0] - low[0] + .09),
                    (plot_bottom - plot_top) / (high[1] - low[1] + .09))
        # Pixel rows increase downwards, like +Y in beam view and +Z in side view.
        offset = np.array([(w - dimension_width) / 2, (plot_top + plot_bottom) / 2]) - (low + high) / 2 * scale
        projected = xy * scale + offset
        bits = list(product((0, 1), repeat=3))
        for i, a in enumerate(bits):
            for j, b in enumerate(bits):
                if j > i and sum(x != y for x, y in zip(a, b)) == 1:
                    draw.line([tuple(projected[i]), tuple(projected[j])], fill="#91A4B3", width=max(1, size // 1200))
        if schematic_view:
            repeat_xy = (np.asarray(bits) @ cell)[:, axes]
            repeat_xy = np.clip(repeat_xy, low, high) * scale + offset
            for i, a in enumerate(bits):
                for j, b in enumerate(bits):
                    if j > i and sum(x != y for x, y in zip(a, b)) == 1:
                        draw.line([tuple(repeat_xy[i]), tuple(repeat_xy[j])], fill="#91A4B3", width=max(1, size // 1200))
        rgba = np.array(tile)
        depth = np.full(w * h, -np.inf)
        style = np.zeros(w * h, dtype=int)
        positions = model["positions_nm"]
        inverse = np.linalg.pinv(cell)
        depth_axis = ({0, 1, 2} - set(axes)).pop()
        style_ids, styles = palette
        rgb = np.asarray([ImageColor.getrgb(color) for color, _ in styles], dtype=np.uint8).reshape(-1, 3)

        def project(points, ids):
            if schematic_view:
                inside = ((points[:, axes] >= low - 1e-8) & (points[:, axes] <= high + 1e-8)).all(axis=1)
                points, ids = points[inside], ids[inside]
            pixels = np.rint(points[:, axes] * scale + offset).astype(int)
            valid = (pixels[:, 0] >= 0) & (pixels[:, 0] < w) & (pixels[:, 1] >= 0) & (pixels[:, 1] < h)
            indices = pixels[valid, 1] * w + pixels[valid, 0]
            z = -points[valid, depth_axis]
            order = np.argsort(z, kind="stable")[::-1]
            unique, first = np.unique(indices[order], return_index=True)
            chosen = order[first]
            front = z[chosen] >= depth[unique]
            chosen, unique = chosen[front], unique[front]
            depth[unique] = z[chosen]
            style[unique] = ids[valid][chosen]

        for start in range(0, len(positions), 65536):
            points = np.asarray(positions[start:start + 65536], dtype=float)
            ids = style_ids[start:start + 65536]
            project(points, ids)
            frac = points @ inverse
            for shift in product(*[(0, 1) if p else (0,) for p in periodic]):
                if not any(shift):
                    continue
                mask = np.all(np.isclose(frac[:, np.array(shift, bool)], 0, atol=1e-8, rtol=0), axis=1)
                if mask.any():
                    project(points[mask] + np.asarray(shift) @ cell, ids[mask])
        centers = np.flatnonzero(np.isfinite(depth))
        cy, cx = np.divmod(centers, w)
        surface = np.full((h, w), -np.inf)
        radius = max(.75, min(.035 * scale, size / 60))
        for dy in range(-ceil(radius), ceil(radius) + 1):
            for dx in range(-ceil(radius), ceil(radius) + 1):
                if dx * dx + dy * dy > radius * radius:
                    continue
                x, y = cx + dx, cy + dy
                valid = (x >= 0) & (x < w) & (y >= 0) & (y < h)
                source = centers[valid]
                x, y = x[valid], y[valid]
                z = depth[source] + np.sqrt(radius * radius - dx * dx - dy * dy) / scale
                front = z >= surface[y, x]
                x, y, source = x[front], y[front], source[front]
                surface[y, x] = z[front]
                rgba[y, x, :3] = rgb[style[source]]
                angle = (np.arctan2(-dy, dx) / (2 * np.pi)) % 1
                for index, (_, sectors) in enumerate(styles):
                    if len(sectors) > 1:
                        color = next((color for end, color in sectors if angle <= end), sectors[-1][1])
                        mask = style[source] == index
                        rgba[y[mask], x[mask], :3] = ImageColor.getrgb(color)
                rgba[y, x, 3] = 255
        tile = Image.fromarray(rgba)
        if not hide_axes:
            draw = ImageDraw.Draw(tile)
            if number == 0:
                for a in meta.get("spec", {}).get("apertures", []):
                    center = (low + high)/2 + (high-low) * [a["x"], a["y"]] / np.diag(frame_cell)[:2]
                    extent = (high-low) * multi.obs.dimensions(a) / np.diag(frame_cell)[:2]
                    x, y = center * scale + offset
                    dx, dy = extent * scale / 2
                    outline = draw.ellipse if a["shape"] == "circle" else draw.rectangle
                    outline((x-dx,y-dy,x+dx,y+dy), outline=text_color, width=max(2, size//600))
            if number in (1,3) and meta.get("spec", {}).get("stack"):
                for depth in numerics.interface_depths_nm(meta):
                    y = offset[1] + scale*depth
                    draw.line([(offset[0], y), (offset[0]+high[0]*scale, y)], fill=text_color, width=max(1,size//800))
            if schematic_view:
                def inset_label(text, bounds, *, left=False):
                    x0, y0, x1, y1 = bounds
                    available_width, available_height = max(1., x1 - x0), max(1., y1 - y0)
                    font_size = max(16, size // 50)
                    while True:
                        label_font = ImageFont.truetype(schematic_font, font_size)
                        spacing = max(1, font_size // 6)
                        box = draw.multiline_textbbox((0, 0), text, font=label_font, spacing=spacing, align="center")
                        width, height = box[2] - box[0], box[3] - box[1]
                        if font_size == 1 or width <= available_width and height <= available_height:
                            break
                        font_size = max(1, min(font_size - 1, int(font_size * min(available_width / width, available_height / height))))
                    x = x0 if left else x0 + (available_width - width) / 2
                    draw.multiline_text((x - box[0], y0 - box[1]), text, font=label_font,
                                        fill=text_color, spacing=spacing, align="center")

                frame_low, frame_high = projected.min(0), projected.max(0)
                repeat_low, repeat_high = repeat_xy.min(0), repeat_xy.max(0)
                gap = max(padding, 2 * radius)
                if number == 0 and repeats[0] > 1:
                    inset_label(f"\u00d7 {repeats[0]}",
                                (repeat_high[0] + gap, repeat_low[1] + (repeat_high[1] - repeat_low[1]) / 4,
                                 frame_high[0] - padding, repeat_high[1] - padding), left=True)
                if number == 0 and repeats[1] > 1:
                    inset_label(f"\u00d7\n{repeats[1]}",
                                (repeat_low[0] + padding, repeat_high[1] + gap,
                                 repeat_high[0] - padding, frame_high[1] - padding))
            if thickness_label is not None:
                frame_low, frame_high = projected.min(0), projected.max(0)
                top, bottom = frame_low[1], frame_high[1]
                arrow_x = frame_high[0] + radius + padding
                head_height = min(max(4, size / 150), (bottom - top) / 3)
                head_width = min(max(3, size / 240), (bottom - top) / 3)
                stroke = max(1, round(size / 600))
                draw.line([(arrow_x, top), (arrow_x, bottom)], fill=text_color, width=stroke)
                draw.line([(arrow_x - head_width, top + head_height), (arrow_x, top),
                           (arrow_x + head_width, top + head_height)], fill=text_color, width=stroke)
                draw.line([(arrow_x - head_width, bottom - head_height), (arrow_x, bottom),
                           (arrow_x + head_width, bottom - head_height)], fill=text_color, width=stroke)
                draw.text((arrow_x + head_width + padding, (top + bottom - label_box[3]) / 2),
                          thickness_label, font=dimension_font, fill=text_color, anchor="lt")
            bottom = h - padding
            for text in reversed(captions):
                draw.text((padding, bottom), text, font=font, fill=text_color, anchor="lb")
                bottom = draw.textbbox((padding, bottom), text, font=font, anchor="lb")[1] - padding
        canvas.paste(tile, (number % 2 * w, number // 2 * h))
    output = io.BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue()


class SectionedReport(ui.column):
    """Keep report values as plain text, including names from loaded projects."""

    def set_sections(self, sections):
        entries = [(title, "\n".join(lines)) for title, lines in sections.items() if lines]
        if entries == getattr(self, "_entries", None):
            return
        self._entries = entries
        self.clear()
        with self:
            for title, text in entries:
                ui.label(title).classes("text-base font-semibold mt-2")
                ui.label(text).classes("saed-status w-full text-sm")

    @property
    def text(self):
        return "\n".join(label.text for label in self)


class DynamicalWorkspace:
    def __init__(self, simulator, make_source, preview_colors=None, sector_colors=None, sector_script=""):
        self.simulator = simulator
        self.make_source = make_source
        self.preview_colors = preview_colors
        self.sector_colors = sector_colors
        self.sector_script = sector_script
        self.values = asdict(backend.SimulationSpec())
        self.values["source"] = make_source(simulator.library.get("FCC"))
        self.control_parent = None
        self.result = None
        self.result_message = ""
        self.job = None
        self.job_spec = None
        self.frame = 0
        self.specimen_index = 0
        self.specimen_series_meta = None
        self.specimen_request = 0
        self.specimen_frame_lock = asyncio.Lock()
        self.diagnostics = ""
        self.refreshing = False
        self.updating_contrast = False
        self.contrast_bounds = None  # Incident-beam units, independent of normalization.
        self.histogram_bounds = None  # Explicit zoom only; independent of frozen color limits.
        self.contrast_kind = None
        self.presented_contrast_values = None
        self.sections = {}
        self.section_values = {}
        self.specimen_views = {}
        self.specimen_fit_points = None
        self.preview_dialog = None
        self.preview_meta = None
        self.specimen_preview_mode = None
        self.approved_preview_atoms = 0
        self.static_preview_data = None
        self.static_preview_request = 0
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
        .saed-stack-layout.nicegui-column { display:grid; grid-template-columns:minmax(370px,1fr) minmax(0,2fr);
          grid-template-rows:minmax(0,1fr); align-items:stretch; flex:1 1 0; min-height:0; gap:16px; }
        .saed-stack-pane { min-width:0; min-height:0; overflow:auto; overscroll-behavior:contain;
          padding:2px 8px 4px 2px; scrollbar-gutter:stable; }
        .saed-stack-pane > * { flex-shrink:0; }
        .saed-layer .q-item { padding:6px 0; align-items:center; gap:6px; }
        .saed-layer .q-item__section--side { padding-left:0; }
        .saed-layer-swatch { flex:none; width:17px; height:17px; border-radius:50%; border:1px solid #8887; }
        .saed-layer .nicegui-expansion-content { display:grid; gap:8px; padding:4px 0 14px; }
        .saed-layer .q-field, .saed-interface-settings .q-field { min-width:0; }
        @media(max-width:440px) {
          .saed-layer .grid-cols-3 .q-field__control { padding-inline:5px; }
          .saed-layer .grid-cols-3 .q-field__label { font-size:13px; }
        }
        .saed-interface-grid { position:relative; display:grid; width:100%;
          grid-template-columns:55% 45%; grid-template-rows:55% 45%; height:clamp(650px,95dvh - 136px,1480px); }
        .saed-interface-plot { position:absolute; inset:0; width:100%; height:100%; }
        .saed-interface-settings { grid-area:2/2; position:relative; align-self:center; justify-self:center;
          min-width:0; max-width:400px; }
        .saed-shift-buttons .q-btn { width:20%; max-width:64px; aspect-ratio:1; border-radius:8px; font-size:17px; }
        .saed-shift-values { grid-template-columns:auto repeat(3,minmax(0,1fr)); text-align:center;
          font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
        .saed-shift-values > :nth-child(4n+1):not(:first-child) { font-weight:600; display:flex;
          align-items:center; gap:5px; }
        .saed-shift-values > :nth-child(4n+1):not(:first-child)::before { content:""; background:var(--layer-color);
          width:10px; height:10px; border-radius:50%; border:1px solid #8887; }
        .saed-interface-grid.narrow, .saed-interface-grid.no-preview { display:block; height:auto; }
        .saed-interface-grid.narrow:not(.no-preview) .saed-interface-plot { position:relative; height:1100px; }
        @media(max-width:1050px) {
          .saed-stack-layout.nicegui-column { display:flex; }
          .saed-stack-pane { flex:none; width:100%; overflow:visible; padding-right:2px; }
        }
        .saed-results { min-width:0; width:100%; }
        .saed-results .q-tab-panels { background:transparent; width:100%; }
        .saed-results .q-tab-panel { padding:12px 0; min-width:0; }
        .saed-series-slider { width:calc(100% - 40px); margin-inline:20px; }
        .saed-frame-summary { max-width:100%; overflow-wrap:anywhere; }
        .saed-plot { width:100%; height:clamp(360px,64dvh,820px); }
        .saed-pattern-wrap { position:relative; width:100%; min-width:0; padding-top:36px; }
        .saed-pattern-expand { position:absolute; top:0; right:0; z-index:2; }
        /* Plotly tooltips overhang the modebar by 6px; keep them inside the plot. */
        .saed-pattern-wrap .js-plotly-plot .plotly .modebar,
        .saed-pattern-dialog .js-plotly-plot .plotly .modebar { right:8px; }
        .saed-pattern-dialog .q-dialog__inner { overflow:hidden; }
        .saed-pattern-dialog .saed-pattern-card { width:100%; height:100dvh; max-width:none;
          max-height:100dvh; padding:8px; gap:0; overflow:hidden; border-radius:0; background:var(--crys-page); }
        .saed-pattern-card .saed-pattern-heading { flex:none; min-height:36px; width:100%; }
        .saed-pattern-card .saed-pattern-large { flex:1 1 0; width:100%; min-height:0; min-width:0; }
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
                ui.button("Open", icon="folder_open", on_click=self.open_project_dialog).props("flat dense").tooltip(
                    "Open a saved experiment ZIP or load a simulation job JSON into the controls.")
                ui.button("Save project", icon="save", on_click=self.save_project).props("flat dense")
                ui.button("Compare", icon="difference", on_click=lambda: multi.compare_dialog(self)).props("flat dense").tooltip("Compare saved diffraction patterns")
                ui.button("Export job", icon="file_download", on_click=self.open_job_export).props("flat dense").tooltip(
                    "Export current inputs for the batch runner. Auto-search repeats are resolved here and locked; no diffraction calculation required.")
                ui.button("New", icon="add", on_click=self.new_project).props("flat dense")
                ui.button(icon="help_outline", on_click=self.help_dialog).props("flat round").tooltip("Simulation methods and units")
            if not self.available:
                ui.label("abTEM is not installed in this Python environment.").classes("text-warning")
                ui.code('python -m pip install -e ".[abtem]"', language="bash")
            with ui.element("div").classes("saed-layout"):
                self.controls = ui.column().classes("saed-controls w-full gap-1")
                # Replacing all expansion panels briefly empties the scroll container.
                # Keep its offset locally across the Vue patch, without a server round trip.
                self.controls.on("vnodeBeforeUpdate", js_handler="""({el}) => {
                    const first = el.firstElementChild, top = el.scrollTop;
                    if (top) Vue.nextTick(() => {
                        if (el.firstElementChild !== first) el.scrollTop = top;
                    });
                }""")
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
                                    ("beam", "Beam view", "filter_center_focus", "Look from the entrance along +Z, with +X right and +Y down."),
                                    ("side", "Side view", "view_sidebar", "Look along +X, with +Y right and +Z down."),
                                    ("oblique", "Oblique view", "view_in_ar", "Fit the specimen with its entrance on top and +Z down."),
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
                            self.specimen_info = ui.label(self.values["source"]["name"]).classes("text-sm mb-2 saed-frame-summary")
                            self.show_preview_button = ui.button("Choose preview", icon="view_in_ar",
                                on_click=lambda: self.render_specimen(self.preview_meta, choose_preview=True) if self.preview_meta else None).props("outline dense")
                            self.show_preview_button.set_visibility(False)
                            self.scene = SpecimenScene(grid=False, background_color=self.specimen_background(), camera=ui.scene.orthographic_camera(size=7),
                                                  fps=20).classes("saed-scene")
                            self.scene.set_visibility(False)
                            self.static_specimen = ui.image().props('fit=contain no-spinner').classes("w-full")
                            self.static_specimen.set_visibility(False)
                            self.specimen_slider = ui.slider(min=0, max=1, step=1, value=0,
                                on_change=self.change_specimen_frame).props('aria-label="Specimen frame"').classes("saed-series-slider")
                            self.specimen_slider.set_visibility(False)
                            self.specimen_frame_label = ui.label("").classes("text-sm")
                            with ui.expansion("Prepared cell", icon="straighten").classes("w-full") as self.cell_details:
                                self.cell_info = SectionedReport().classes("w-full gap-1 pb-3")
                            self.cell_details.set_visibility(False)
                        with ui.tab_panel("diffraction"):
                            with ui.row().classes("w-full items-center gap-3"):
                                self.view_mode = ui.select({"indexed": "Indexed spots", "monochrome": "Single-color spots", "pixels": "Detector pixels"}, value="pixels", label="Display",
                                                           on_change=lambda _: self.render_result()).props("dense outlined").classes("w-48")
                                self.scale = ui.select({"log": "Logarithmic", "sqrt": "Square root", "linear": "Linear"}, value="log", label="Contrast",
                                                       on_change=lambda _: self.render_result()).props("dense outlined").classes("w-36")
                                self.color_scale = ui.select(DIFFRACTION_COLOR_SCALES, value="default", label="Color scale",
                                    on_change=lambda _: self.render_result()).props("dense outlined").classes("w-40")
                                self.reverse_scale = ui.checkbox("Reverse colors", on_change=lambda _: self.render_result())
                                self.blur = ui.checkbox("Gaussian blur", on_change=lambda _: self.render_result()).tooltip(
                                    "Detector display only. Smooths linear intensities before contrast; original hover values and numerical exports are unchanged.")
                                self.blur_sigma = ui.number("Blur sigma", value=1., min=.05, max=10, step=.05,
                                    on_change=lambda _: self.render_result()).props("dense outlined suffix=px").classes("w-28").tooltip(
                                    "Standard deviation in native detector pixels along each axis. No new diffraction information is calculated.")
                            with ui.row().classes("w-full items-center gap-3"):
                                self.central = ui.checkbox("Direct beam", value=True, on_change=lambda _: self.render_result())
                                self.normalize_direct = ui.checkbox("Normalize direct beam to 1", on_change=lambda _: self.render_result()).tooltip(
                                    "Display I/I000 per frame, before contrast. Detector pixels use the central pixel; spots use the integrated (000) reflection. Raw data and curves are unchanged.")
                                self.labels = ui.checkbox("Indices", on_change=lambda _: self.render_result()).tooltip(
                                    "Up to 80 strong spots are labeled. +1 means one more index at the same projected position. Hover over the spot to see all indices.")
                            self.normalization_note = ui.label("").classes("text-sm text-warning")
                            self.normalization_note.set_visibility(False)
                            with ui.row().classes("w-full items-center gap-4") as self.single_color_controls:
                                self.spot_color = ui.color_input("Spot color", value=SINGLE_COLOR_DEFAULT, preview=True,
                                                                on_change=lambda _: self.render_result()).props("dense outlined").classes("w-48")
                                with ui.column().classes("gap-1").style("width:260px;max-width:100%"):
                                    ui.label("Spot size scaling effect").classes("text-sm")
                                    self.spot_size_scaling = ui.slider(min=0, max=1, step=.01, value=.3,
                                                                      on_change=lambda _: self.render_result()).props("label-always").classes("w-full")
                                    self.spot_size_scaling.tooltip("Zero gives equal spot diameters; one gives full intensity-dependent size variation. Brightness and calculated intensities are unchanged.")
                            self.single_color_controls.set_visibility(False)
                            with ui.element("div").classes("saed-pattern-wrap"):
                                self.pattern_expand = ui.button(icon="open_in_full", on_click=self.expand_pattern).props(
                                    "flat round dense aria-label='Enlarge diffraction pattern'").classes("saed-pattern-expand").tooltip(
                                    "Enlarge diffraction pattern")
                                self.pattern_expand.disable()
                                self.pattern = ui.plotly(self.plot_data(self.empty_figure())).classes("saed-plot")
                            self.histogram = ui.plotly(self.plot_data(self.empty_figure())).classes("w-full").style("height:230px")
                            self.histogram.on("plotly_relayout", self.drag_contrast_limit)
                            self.histogram.on("plotly_doubleclick", self.reset_contrast)
                            with ui.row().classes("w-full items-center gap-3"):
                                self.auto_contrast = ui.checkbox("Auto contrast", value=True, on_change=self.toggle_auto_contrast)
                                self.contrast_min = IntensityInput("Minimum intensity", value=0., min=0).props("outlined dense step=any").classes("w-40")
                                self.contrast_max = IntensityInput("Maximum intensity", value=1., min=0).props("outlined dense step=any").classes("w-40")
                                for widget in (self.contrast_min, self.contrast_max):
                                    widget.on("blur", self.set_contrast_numbers)
                                    widget.on("keydown.enter", self.set_contrast_numbers)
                                    widget.tooltip("Color limits only, in the current normalization units. Hover, curves and numerical exports retain the original intensities.")
                                self.hist_log_x = ui.checkbox("Log intensity axis", value=True, on_change=lambda _: self.render_result())
                                self.hist_log_y = ui.checkbox("Log counts", value=True, on_change=lambda _: self.render_result())
                            self.contrast_note = ui.label("").classes("text-sm text-warning")
                            self.frame_slider = ui.slider(min=0, max=1, step=1, value=0, on_change=self.change_frame).props('aria-label="Diffraction frame"').classes("saed-series-slider")
                            self.frame_slider.set_visibility(False)
                            with ui.expansion("Result summary", icon="summarize", value=True).classes("w-full") as self.result_summary:
                                self.previous_result_notice = ui.label(
                                    "New specimen prepared. The displayed results are from the previous calculation."
                                ).classes("text-primary text-sm font-semibold w-full").props('role="status"')
                                self.previous_result_notice.set_visibility(False)
                                self.frame_label = SectionedReport().classes("w-full gap-1 pb-3")
                            self.result_summary.set_visibility(False)
                        with ui.tab_panel("potential"):
                            self.potential_label = ui.label("No potential projection").classes("text-sm")
                            self.potential = ui.plotly(self.plot_data(self.empty_figure())).classes("saed-plot")
                        with ui.tab_panel("curves"):
                            self.reflections = ui.select({}, value=[], multiple=True, label="Reflections", on_change=lambda _: self.render_curves()).props("outlined dense use-chips").classes("w-full")
                            self.curves = ui.plotly(self.plot_data(self.empty_figure())).classes("saed-plot")
                            self.curves.on("plotly_relayout", self.update_curve_ticks)
                        with ui.tab_panel("reflections"):
                            self.table = ui.table(columns=[{"name": k, "label": label, "field": k, "sortable": True} for k, label in
                                (("hkl", "h k l"), ("intensity", "Intensity / incident beam"), ("qx", "qx (1/nm)"), ("qy", "qy (1/nm)"), ("qz", "qz (1/nm)"))],
                                rows=[], row_key="hkl", pagination=20).classes("w-full")
                            self.table.add_slot("body-cell-intensity", '''
                                <q-td :props="props">{{ props.row.intensity_text }}</q-td>
                            ''')
                            self.table_note = ui.label("").classes("text-sm")
                    with ui.expansion("Job log", icon="terminal").classes("w-full") as self.job_log:
                        with ui.column().classes("w-full gap-1 pb-3"):
                            with ui.column().classes("w-full gap-1") as self.job_status:
                                ui.label("Status").classes("text-base font-semibold mt-2")
                                self.job_message = ui.label("No job yet.").classes("saed-status text-sm w-full")
                            self.job_info = SectionedReport().classes("w-full gap-1")
                            self.search_heading = ui.label("Square-pixel search").classes("text-base font-semibold mt-2")
                            self.search_diagnosis = ui.label("").classes("saed-status text-sm w-full")
                            self.show_search_diagnosis({})
                        with ui.expansion("Technical details", icon="code").classes("w-full") as self.log_details:
                            self.log_text = ui.textarea(value="").props("readonly outlined rows=10").classes("w-full")
                        self.log_details.set_visibility(False)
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
                    stack = self.values.get("stack")
                    control = self.values.get("control")
                    if control:
                        ui.label(f"Matched control: L{control['layer']} / {self.values['source']['name']}").classes(
                            "saed-full saed-status font-semibold")
                        ui.button("Back to stack" if self.control_parent else "Single phase", icon="undo",
                                  on_click=self.leave_control).props("outline dense").classes("saed-full")
                    else:
                        ui.button("Edit vertical stack" if stack else "Vertical stack", icon="layers",
                                  on_click=lambda: multi.stack_dialog(self)).props("outline dense").classes("saed-full")
                    if stack:
                        for i, layer in enumerate(stack["layers"]):
                            g = stack["grains"][layer["grain"]]
                            ui.label(f"L{i+1}: {g['source']['name']} / {layer['nm']:g} nm").classes("text-sm saed-full")
                        ui.button("Single phase", icon="undo", on_click=self.single_phase).props("flat dense").classes("saed-full")
                    name = self.values["source"]["name"]
                    self.crystal_select = ui.select(self.crystal_options(), value=name, label="Crystal", on_change=self.change_crystal).props("dense outlined").classes("saed-full")
                    self.crystal_select.set_visibility(not stack and not control)
                    if not control:
                        ui.button("Load crystal", icon="upload_file", on_click=lambda: self.cif_dialog.open()).props("outline dense").classes("saed-full").tooltip(
                            "Load a CIF into the library for Add layer." if stack else "Load a CIF into the shared crystal library and select it for this experiment.")
                    self.select("method", "Method", {"bloch": "Bloch waves", "multislice": "Multislice"}, full=True, rebuild=True).set_enabled(not stack and not control)
                    if not stack and not control:
                        self.text("zone", "Zone [u,v,w]", "Three direct-lattice indices, separated by commas. This direction is aligned with the incident beam.")
                        self.text("horizontal", "Horizontal [u,v,w]", "Optional projected lattice direction along detector x. Leave blank for an automatic orientation.")
                        self.number("roll_deg", "Roll", -3600, 3600, "deg")
                    self.number("voltage_kv", "Voltage", 20, 1000, "kV")
                    self.number("thickness_nm", "Thickness", .01, 1000, "nm").set_enabled(not stack and self.values["experiment"] != "thickness")
                    self.select("parametrization", "Potential", {"lobato": "Lobato", "kirkland": "Kirkland"})
            with self.section("Experiment", "timeline"):
                with ui.element("div").classes("saed-fields"):
                    self.select("experiment", "Experiment", {"single": "Single pattern", "thickness": "Thickness series", "rotation": "Rotation series", "precession": "Precession average"}, full=True, rebuild=True).set_enabled(not stack and not control)
                    experiment = self.values["experiment"]
                    if control:
                        ui.label(f"Layer thickness: {self.values['series_start']:.8g} nm\n"
                                 f"Full thickness: {self.values['series_stop']:.8g} nm").classes("saed-full saed-status")
                    elif experiment in {"thickness", "rotation"}:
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
                    if control:
                        ui.label(f"Matched grid [Nx, Ny]: {control['grid']}\n"
                                 f"Repeat X/Y: {control['repeats']}\n"
                                 f"{numerics.MODES[self.values['slice_mode']]}: {self.values['slice_angstrom']:g} Å").classes("saed-full saed-status")
                        self.select("propagator", "Multislice propagator", {"exact": "Exact", "fresnel": "Fresnel"}, full=True)
                        self.number("max_angle_mrad", "Detector semi-angle", 1, 250, "mrad")
                        self.select("projection", "Projection", {"finite": "Finite", "infinite": "Infinite"})
                    elif self.values["method"] == "bloch":
                        self.select("bloch_equation", "Bloch-wave equation",
                                    {"exact": "Exact", "conventional": "Conventional"}, full=True)
                        self.number("g_max_inv_nm", "Beam cutoff |g|", 1, 100, "1/nm", tip="Maximum reciprocal vector magnitude. The structure-factor cutoff is twice this value to retain beam-to-beam coupling.")
                        self.number("sg_max_inv_nm", "Excitation cutoff", .001, 10, "1/nm", step=.001, tip="Maximum excitation error for beams included in the coupled Bloch-wave calculation.")
                        self.select("centering", "Centering", {k: k for k in ("P", "auto", "F", "I", "A", "B", "C")}, full=True)
                    else:
                        self.number("sampling_angstrom", "XY sampling", .02, 1, "\u00c5")
                        self.slice_input = self.number("slice_angstrom", "Max slice", .05, 10, "\u00c5",
                            tip="Fixed slices adjust the physical thickness. Other modes preserve it.")
                        self.select("grid_mode", "XY grid", {"commensurate": "Commensurate", "plain": "Plain"}, full=True)
                        self.select("slice_mode", "Default slicing" if stack else "Slicing", numerics.MODES, full=True)
                        self.depth_note = ui.label().classes("saed-full text-sm text-warning")
                        self.show_resolved_depth()
                        self.select("propagator", "Multislice propagator", {"exact": "Exact", "fresnel": "Fresnel"}, full=True)
                        plan = self.values.get("repeat_plan")
                        repeat_limit = backend.MAX_AUTO_REPEATS if plan else backend.MAX_MANUAL_REPEATS
                        self.number("repeat_x", "Repeat x", 1, repeat_limit, integer=True).set_enabled(not self.values["auto_square_pixels"] and not plan)
                        self.number("repeat_y", "Repeat y", 1, repeat_limit, integer=True).set_enabled(not self.values["auto_square_pixels"] and not plan)
                        if plan:
                            if self.values["experiment"] == "rotation":
                                angles = np.linspace(self.values["series_start"], self.values["series_stop"], len(plan))
                                ui.table(columns=[dict(name=k, label=label, field=k) for k, label in
                                    (("angle", "Angle (deg)"), ("x", "Repeat X"), ("y", "Repeat Y"))],
                                    rows=[dict(angle=f"{a:g}", x=p[0], y=p[1]) for a, p in zip(angles, plan)],
                                    row_key="angle", pagination=10).props("dense flat").classes("saed-full w-full")
                            ui.button("Edit repeats" if max(plan[0]) <= backend.MAX_MANUAL_REPEATS else "New search",
                                icon="lock_open", on_click=self.unlock_repeats).props("flat dense").classes("saed-full").tooltip(
                                    "Release the saved repeat plan. Batch jobs otherwise keep these exact repeats and only recheck resources.")
                        ui.checkbox("Auto square-pixel search", value=self.values["auto_square_pixels"],
                            on_change=lambda e: self.set_value("auto_square_pixels", e.value, rebuild=True)).classes("saed-full").tooltip(
                                "Search lateral repeats for nearly equal reciprocal pixel spacing and a native detector grid near the target. "
                                "Does not strain the cell, change XY sampling or interpolate pixels. Prepare reports actual repeats, resolution and resource limits.")
                        if self.values["auto_square_pixels"]:
                            self.select("detector_grid_target", "Target Kx/Ky grid",
                                {n: f"{n} x {n}" for n in backend.DETECTOR_GRID_TARGETS}, full=True).tooltip(
                                    "Approximate native reciprocal-space samples inside Detector semi-angle. "
                                    "abTEM uses odd dimensions to keep the direct beam centered. Larger targets may be limited by RAM, atoms or the real-space grid.")
                        self.number("max_angle_mrad", "Detector semi-angle", 1, 250, "mrad", tip="Angular range from the direct beam to the detector edge along x/y. Increase it to record higher-angle spots; sufficiently fine XY sampling is also required. This is not the illumination convergence angle.")
                        self.select("projection", "Projection", {"finite": "Finite", "infinite": "Infinite"})
                        self.number("max_repetitions", "Cell search limit", 1, backend.MAX_CELL_SEARCH, integer=True,
                                    tip="Maximum lattice repetitions searched for an orthogonal cell, up to 100. Larger searches may reduce deformation but can require much more memory and produce very large cells.")
                        self.number("max_transform_percent", "Affine tolerance", 0, backend.MAX_AFFINE_PERCENT, "%",
                                    tip="Maximum permitted affine adjustment, used only when Allow cell adjustment is checked. Large values can substantially change the crystal and its diffraction; 100% is a limit, not a recommended setting.")
                        self.check("allow_transform", "Allow cell adjustment", "Enable this only to permit extra affine strain/rotation within the tolerance. Prepare shows the resulting cells and adjustment.")
            if self.values["method"] == "multislice" and (experiment == "single" or control):
                with self.section("Selected area & waves", "filter_center_focus"):
                    with ui.element("div").classes("saed-fields"):
                        count = len(self.values["apertures"])
                        ui.button(f"Selected areas ({count})", icon="crop_free", on_click=lambda: multi.area_dialog(self)).props("outline dense").classes("saed-full")
                        self.select("padding", "Final FFT", {"native":"Native", "square":"Pad to square pixels",
                            "target":"Pad to target"}, full=True, rebuild=True).set_enabled(count > 0)
                        if self.values["padding"] == "target" and not self.values["auto_square_pixels"]:
                            self.select("detector_grid_target", "Minimum target", {n:str(n) for n in backend.DETECTOR_GRID_TARGETS}, full=True)
                        self.select("wave_storage", "Save complex exit waves", {"off":"Off", "native":"Native precision",
                            "complex64":"32-bit components"}, full=True).tooltip(
                                "Local runs automatically save one wave file per configuration beside the project. "
                                "Hosted sessions require Export job and a batch runner.")
                        ui.button("Reprocess waves", icon="refresh", on_click=lambda: multi.replay_dialog(self)).props("outline dense").classes("saed-full")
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
                    assigned = self.values.get("configuration_indices")
                    if assigned is not None:
                        ui.label("Assigned configuration IDs: " + ", ".join(str(i + 1) for i in assigned)).classes("saed-full break-words")
                        ui.button("All configurations", icon="select_all", on_click=lambda: self.set_value(
                            "configuration_indices", None, rebuild=True)).props("flat dense").classes("saed-full")
            with self.section("Compute limits", "memory"):
                with ui.element("div").classes("saed-fields"):
                    self.number("workers", "CPU workers", 1, backend.MAX_WORKERS, integer=True,
                                tip="Up to 16 workers. More workers can help parallel tasks but also increase memory use; exceeding available CPU capacity can slow a job down.")
                    self.number("memory_mb", "Memory budget", 128, backend.MAX_MEMORY_MB, "MB", integer=True,
                                tip="Preflight allowance, up to 10240 MB; not a reservation or a hard operating-system RAM limit. Keep below available RAM. Raising it alone does not accelerate a calculation.")
                    self.number("max_beams", "Bloch beam limit", 10, 6000, integer=True)
                    if self.values["method"] == "multislice":
                        self.number("max_grid_points", "FFT grid edge limit", 32, backend.MAX_MULTISLICE_GRID, integer=True,
                            tip="Maximum real-space grid points per axis; default 4096. A 4096-pixel reciprocal detector generally needs a larger FFT grid. "
                                "Increasing this cap does not change sampling or reserve RAM. Memory and atom limits still apply.")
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

    def show_resolved_depth(self):
        v = self.values
        if v["method"] != "multislice" or v.get("control") or not hasattr(self, "depth_note"):
            return
        self.slice_input.set_label("Fixed slice" if v["slice_mode"] == "fixed" else "Max slice")
        stop = v["series_stop"] if v["experiment"] == "thickness" else v["thickness_nm"]
        layers = v["stack"]["layers"] if v.get("stack") else [dict(nm=stop)]
        if not v["slice_angstrom"] or not stop:
            self.depth_note.set_text("")
            return
        actual = sum(numerics.depth_for(l["nm"], l.get("slice", v["slice_angstrom"]),
                                        l.get("mode", v["slice_mode"])) for l in layers) / 10
        self.depth_note.set_text(f"Actual thickness: {actual:.8g} nm" if abs(actual-stop) > 1e-9 else "")
        self.depth_note.set_visibility(bool(self.depth_note.text))

    def set_value(self, key, value, rebuild=False):
        if value != self.values.get(key) and key not in {"workers", "memory_mb", "max_grid_points", "max_beams"}:
            self.values["numerical_plan"] = None
        if (key == "method" and value != "multislice") or (key == "experiment" and value != "single"):
            self.values.update(apertures=[], padding="native", wave_storage="off")
        if self.values.get("stack") and key in {"auto_square_pixels", "sampling_angstrom", "max_repetitions",
                                              "allow_transform", "max_transform_percent", "slice_angstrom", "slice_mode", "grid_mode"}:
            self.values["stack"].pop("plan", None)
        if (self.values.get("configuration_indices") is not None and value != self.values.get(key)
                and key in {"method", "configurations", "auto_square_pixels", "thermal", "experiment",
                            "series_count", "series_start", "series_stop", "rotation_axis"}):
            self.values["configuration_indices"] = None
            rebuild = True
            ui.notify("Configuration assignment released for the changed experiment.", type="info")
        if self.values.get("repeat_plan") and value != self.values.get(key):
            if key == "auto_square_pixels" or key in {"method", "experiment", "series_count", "series_start", "series_stop", "rotation_axis"}:
                self.values["repeat_plan"] = None
                self.values["repeat_x"] = min(self.values["repeat_x"], backend.MAX_MANUAL_REPEATS)
                self.values["repeat_y"] = min(self.values["repeat_y"], backend.MAX_MANUAL_REPEATS)
                self.values["auto_square_pixels"] = True
                rebuild = True
                ui.notify("Saved repeat plan released; auto-search will resolve the changed experiment.", type="info")
        self.values[key] = value
        self.mark_stale()
        if rebuild:
            self.build_controls()
        elif key in {"slice_mode", "slice_angstrom", "thickness_nm", "series_stop"}:
            self.show_resolved_depth()

    def unlock_repeats(self):
        self.values["numerical_plan"] = None
        if self.values.get("stack"):
            self.values["stack"].pop("plan", None)
        self.values["repeat_plan"] = None
        self.values["auto_square_pixels"] = max(self.values["repeat_x"], self.values["repeat_y"]) > backend.MAX_MANUAL_REPEATS
        if self.values["auto_square_pixels"]:
            self.values["repeat_x"], self.values["repeat_y"] = 3, 3
            self.values["configuration_indices"] = None
            ui.notify("Configuration assignment released for the new repeat search.", type="info")
        self.mark_stale()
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

    def single_phase(self):
        self.values.update(stack=None, repeat_plan=None, numerical_plan=None, configuration_indices=None, repeat_x=3, repeat_y=3)
        self.mark_stale()
        self.build_controls()

    def leave_control(self):
        if self.job or self.exporting:
            return
        if self.control_parent:
            self.values = self.control_parent
            self.control_parent = None
            self.mark_stale()
            self.build_controls()
        else:
            self.values.update(control=None, experiment="single")
            self.single_phase()

    def change_crystal(self, event):
        if self.values.get("stack") or self.values.get("control"):
            return
        if event.value not in self.simulator.library.definitions:
            return
        self.values["source"] = self.make_source(self.simulator.library.get(event.value))
        self.values["numerical_plan"] = None
        if self.values.get("configuration_indices") is not None:
            self.values["configuration_indices"] = None
            self.build_controls()
            ui.notify("Configuration assignment released for the new crystal.", type="info")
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
        with ui.dialog().props("maximized transition-show=none transition-hide=none").classes("saed-pattern-dialog") as self.pattern_dialog:
            with ui.card().classes("saed-pattern-card"):
                with ui.row().classes("saed-pattern-heading items-center no-wrap"):
                    self.pattern_title = ui.label("Diffraction").classes("text-lg min-w-0")
                    ui.space()
                    ui.button(icon="close_fullscreen", on_click=self.pattern_dialog.close).props(
                        "flat round dense aria-label='Restore diffraction panel'").tooltip("Restore diffraction panel (Esc)")
                self.pattern_large = ui.plotly(self.plot_data(self.empty_figure())).classes("saed-pattern-large")
        for plot in (self.pattern, self.pattern_large):
            for event in ("plotly_afterplot", "plotly_relayout"):
                plot.on(event, js_handler=f"""() => {{
                    const el = getHtmlElement({plot.id});
                    if (!el) return;
                    {INDEX_LABEL_LAYOUT}
                }}""")
        self.pattern_dialog.on("show", self.resize_plots)
        self.pattern_dialog.on("hide", self.clear_expanded_pattern)
        with ui.dialog() as self.cif_dialog, ui.card().classes("w-96 max-w-full"):
            ui.label("Load CIF").classes("text-lg")
            ui.upload(label="Choose a .cif file", on_upload=self.import_cif, auto_upload=True, max_file_size=25_000_000).props('accept=".cif"').classes("w-full")
            ui.button("Cancel", on_click=self.cif_dialog.close).props("flat")
        with ui.dialog() as self.project_dialog, ui.card().classes("w-96 max-w-full"):
            ui.label("Open SAED project or job").classes("text-lg")
            self.project_upload = ui.upload(on_upload=self.import_project, auto_upload=True,
                max_file_size=project_import_limit_bytes(), on_rejected=self.project_upload_rejected
                ).props('accept=".zip,.saed,.json"').classes("w-full")
            ui.button("Cancel", on_click=self.project_dialog.close).props("flat")
        with ui.dialog() as self.job_export_dialog, ui.card().classes("w-[480px] max-w-full"):
            ui.label("Export simulation job").classes("text-lg")
            self.job_export_name = ui.input("Job name").props("outlined dense").classes("w-full")
            self.job_master = ui.checkbox("Master-seed configuration checkpoints", value=False).tooltip(
                "Assign fixed configuration IDs, save each completed configuration in batch, and resume with --resume. "
                "Available for multislice thermal or chemical disorder ensembles.")
            with ui.row().classes("w-full items-start gap-3") as self.job_master_fields:
                self.job_master_seed = ui.number("Master seed", value=42, min=0, max=2**31-1, step=1,
                    format="%d").props("outlined dense").classes("flex-1 min-w-0")
                self.job_groups = ui.number("Job groups / computers", value=1, min=1,
                    max=backend.MAX_CONFIGURATIONS, step=1, format="%d").props("outlined dense").classes("flex-1 min-w-0").tooltip(
                    "One group saves one JSON job. Multiple groups download a ZIP of JSON jobs with non-overlapping configuration IDs.")
            self.job_master_fields.bind_visibility_from(self.job_master, "value")
            self.job_group_sizes = ui.input("Configurations per group (optional)", placeholder="12, 3, 1",
                on_change=lambda _: self.update_job_allocation()).props("outlined dense").classes("w-full").tooltip(
                    "Comma-separated configuration counts, one per group. Counts must add up to the available configurations. "
                    "Leave blank to divide evenly using Job groups / computers.")
            self.job_group_sizes.bind_visibility_from(self.job_master, "value")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=self.job_export_dialog.close).props("flat")
                self.save_job_button = ui.button("Save job", icon="save", on_click=self.export_job)
        with ui.dialog() as self.export_dialog, ui.card().classes("w-[480px] max-w-full"):
            ui.label("Export result").classes("text-lg")
            with ui.column().classes("w-full gap-4") as self.export_fields:
                self.export_name = ui.input("File name base", value="saed").props("outlined dense").classes("w-full")
                self.export_format_options = {"png": "Images (PNG)", "csv": "All indexed intensities (CSV)",
                                               "npz": "Raw numerical arrays (NPZ)", "project": "Experiment + result (ZIP)"}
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
                    self.export_dark_theme = ui.checkbox("Use dark theme", value=False)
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
        available = {"specimen": self.specimen_fit_points is not None or self.static_preview_data is not None, "diffraction": self.result is not None,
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
            settings = self.preview_meta["spec"]
            self.export_name.set_value(self.safe_name(settings["source"]["name"], settings.get("control")) + "_saed")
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
        with ui.dialog() as dialog, ui.card().classes("intro-card"):
            with ui.row().classes("items-center justify-between full-width no-wrap"):
                ui.label("Simulation methods and units").classes("text-h6 flex-1 min-w-0")
                ui.button(icon="close", on_click=dialog.close).props("flat round dense").classes("shrink-0").tooltip("Close")
            ui.markdown("""
### What this workspace does
**SAED** stands for **Selected Area Electron Diffraction**.

Calculate dynamical electron diffraction using abTEM. Both methods include repeated scattering between beams, unlike a kinematic calculation.

### Basic workflow
1. Choose or load a crystal, select the simulation method, and set its zone axis, voltage and thickness.
2. Set the experiment, calculation and thermal/disorder parameters. Use **Prepare** to inspect the specimen, cell adjustment and resource estimates before running.
3. Choose a static 2D or interactive 3D specimen preview, or skip the preview. Click **Run** to calculate diffraction.
4. Inspect the diffraction pattern, histogram, reflections and intensity curves. Series sliders select individual frames where available.
5. Use **Export result** for images or numerical data. Save the experiment with results, or enable automatic saving, to retain a completed calculation.

### Headless batch calculations
- **Export job** saves the current structure and simulation settings without running diffraction. Automatic Repeat X/Y choices are resolved locally and locked, including each rotation orientation; matching Prepare/Run choices are reused. Changed inputs require a fresh local search before export.
- Batch workers recheck their resource budgets but never resize a locked specimen. Insufficient resources fail that job; adjust workers or budgets, or explicitly change the experiment.
- Run these files sequentially with `python CrysDiS_batch.py jobs --output results` in a Python environment containing the project dependencies. The runner prompts once for CPU workers and memory, then uses a separate process for each job without a browser or specimen rendering.
- Successful calculations are saved as `.saed.zip` projects. Failed jobs are logged and skipped; scientific tolerances are not relaxed. `--resume` skips verified completed results.
- Use **Open** for saved results or a `.saed-job.json` to restore simulation controls without running it. Locked rotation repeats appear in the Calculation table; **Edit repeats** releases the plan, or enable Auto square-pixel search to choose again. Archive and expanded-array sizes are checked automatically against available memory, including hosting limits. Loading and plotting need additional RAM; specimen reconstruction waits until a preview is requested.

### Simulation methods
- **Multislice:** propagates a plane wave through a finite-thickness, laterally periodic slab. Frozen phonons and sampled chemical configurations are averaged as **intensities**, not amplitudes. Cell orthogonalization never silently applies an appreciable affine adjustment.
- **Bloch waves:** couples reciprocal-lattice beams in a periodic crystal. Average site occupancies and Debye-Waller damping describe the coherent average potential; they do not include diffuse scattering.

### Numerical controls (abTEM 1.1.0)
- **Exact** is the default multislice propagator and Bloch-wave equation. For comparison with earlier multislice calculations use **Fresnel**, **Plain** XY grid and **Uniform** slices; for Bloch waves use **Conventional**. Recheck convergence for your specimen.
- **Commensurate** adjusts the grid point count to better sample repeated atomic positions. A vertical stack uses one shared XY grid planned from all layers after cell matching and shifts. Grid selection does not deform the crystal. **Plain** uses the minimum point count for the requested XY spacing.
- **Uniform** divides the thickness into equal slices at or below the limit. **Plane-aware** keeps the thickness and favors boundaries between planes of the undisturbed specimen. **Fixed slice thickness** rounds the layer thickness to the nearest whole number of slices, with at least one slice.
- **Prepared cell** lists the actual sampling and exit depths. A thickness series uses the nearest available boundaries, merging repeated exits. Version 5 jobs lock these values and require matching abTEM, ASE, NumPy and SciPy versions.

### Thermal displacements and site occupancies
- **Automatic occupancies:** multislice independently samples elements or vacancies at mixed/partially occupied sites before abTEM calculates each pattern. Fully occupied ordered structures with thermal displacements off run once. Bloch waves uses the occupancy-weighted periodic potential, without chemical sampling.
- **Configurations:** the number of whole-specimen snapshots whose intensities are averaged. Thermal displacements use abTEM's built-in FrozenPhonons and the same configuration count, not an extra nested ensemble. Increase this count to check convergence.
- **RMS displacement:** a per-Cartesian-direction displacement in angstroms, not a temperature. Element RMS overrides assign different values to different elements. Imported CIF displacement parameters are not applied automatically.
- **Random seed:** a fixed seed reproduces the same ensemble for the same structure and settings.

### Specimen colors and atom counts
- Colored sectors show each site's composition; gray sectors denote vacancies. These are display conventions, not fractional atoms in a sampled specimen.
- Site counts exclude display-only periodic boundary copies. Occupancy-weighted element counts give expected composition; sampled element/vacancy counts fluctuate.
- Multislice uses unique periodic sites in x/y and a finite thickness cut in z, never the extra balls used to close the preview's boundary faces. Bloch unit cells are closed visually on all faces; multislice slabs are closed transversely, and along z only for an integer number of repeat cells.

### Vertical stacks and selected areas
- **Multislice, Single pattern** propagates one wave through the layers from entrance to exit. Each layer has a phase, orientation and translation in specimen coordinates. In **Vertical stack**, Beam and the last edited X or Y direction set the orientation. A stack sent from a combo panel copies the applied orientations, not subsequent panel movements.
- In **Vertical stack**, **Matched control** extends one layer as a continuous crystal using the stack's deformation and lateral grid. One run measures the layer thickness and the total stack thickness. The first exit is inside the crystal, not a vacuum surface. Use **Back to stack** and **Edit vertical stack** to create the other controls.
- **Prepare** reports common lateral repeats, affine adjustments and interface contacts. Interfaces are unrelaxed. Check registry, thickness, allowed deformation and convergence before interpreting extra spots. L1, L2, etc. count layers from entrance to exit. Each index marks a candidate reflection of the complete stack, not a separate phase intensity.
- Each **Selected area** masks the exit wave before diffraction. Positions are relative to the specimen center. Taper is an inward cosine edge. Smaller apertures broaden peaks; padding only samples them more finely. The full-wave intensity ratio is measured before masking or cropping and cannot rule out periodic boundary artifacts.
- **Save complex exit waves** requires local autosave or a batch job. Saving is optional, even with a selected area. **Reprocess waves** uses the project and its unmasked wave files to change the selected areas, detector semi-angle or final FFT padding without repeating multislice propagation.

- **Balanced** shares lateral mismatch. **Fixed reference** preserves the chosen layer. **No deformation** requires a match within numerical tolerance. The inspector shows one common repeat; red outlines mark short nearest contacts across the selected interface, accounting for lateral periodicity. No sites are removed.

### Specimen previews
- Choose **Static 2D**, **Interactive 3D**, or **Skip preview** before atoms are sent to the browser. This choice is retained between Prepare, Run and series frames until a new project is opened or **Choose preview** changes it.
- The four static projections show full-specimen beam/side views and prepared-repeat beam/side views. They preserve visible projected columns and display-only boundary copies without changing simulation atoms. Static PNG and series exports retain this four-view layout.
- **Beam view** looks from the entrance along +Z, with +X right and +Y down. In **Side view** and **Oblique view**, +Z points down and the entrance is at the top.
- Above one million atoms/sites, the two full-specimen views become schematics: one repeating cell at the upper-left inside the slab outline. Inside the beam schematic, multipliers show Repeat X beside the cell and Repeat Y below it. A double-headed arrow beside each side view marks its thickness in nm. Schematic spacing is not to scale. The two enlarged repeat-cell views stay unchanged. This avoids expanding a compact saved specimen just to display it; simulation memory is unchanged.
- Static previews reduce browser/GPU and scene-building memory, not calculation or stored numerical-data memory. Very large calculations can still exceed RAM. A larger 3D specimen above one million sites asks for approval again if it exceeds the previously approved size.
- View shortcuts and Cartesian rotation buttons change only the preview camera, not the simulated specimen orientation or diffraction results. Older results lacking a complete repeat cell need Prepare again for the four static views.

### Experiments and series
- **Rotation series:** Specimen and Diffraction sliders select the same frame. The specimen shows the oriented Bloch reference cell or prepared multislice slab, including that angle's affine adjustment in **Prepared cell**.
- **Thickness series:** multislice views show the slab up to the actual exit depth; zero thickness contains no atoms. Bloch thickness changes propagation distance, not the displayed periodic reference cell.
- **Precession average:** Bloch provides an azimuth slider for sampled effective crystal orientations; diffraction remains the one averaged pattern. Multislice tilts illumination while leaving the specimen fixed, so it needs no specimen geometry slider.
- **Thermal/chemical snapshots:** these change atomic arrangements, not the cell. The preview represents prepared sites and occupancy sectors, not individual random snapshots.
- **Potential:** retains the first orientation's full-slab static projection, not a series of every configuration.

Camera direction is retained while fitting each selected geometry. Saved projects retain compact repeat-cell geometries, so inspection needs no new simulation; older projects with only one preview need to be run again. Prepare alone inspects only the initial orientation.

### Cell preparation and adjustment
- **Allow cell adjustment:** permits additional affine strain/rotation within the tolerance. It does not control the formation of an exact orthogonal supercell: a hexagonal lattice can have a rectangular supercell without strain even with this option off.
- **Cell search limit:** accepts 1 to 100 (default 6). Larger searches can consume substantial memory or create very large supercells.
- **Affine tolerance:** accepts 0 to 100% (default 0.5%). It is ignored while Allow cell adjustment is unchecked. Large adjustments can change the specimen's physics.
- **Prepared cell:** reports the original cell, beam-oriented reference, orthogonal repeat cell, final slab and affine matrix. The adjustment is the largest absolute component of A minus the identity, as a percentage, not a principal-strain measurement.

The log displays affine deviations below 1e-12 from the identity as zero (below 1e-10% adjustment). This suppresses round-off only in the log; saved matrices and simulation inputs retain full precision. With adjustment off, a separate numerical tolerance remains 0.0001%, plus a 1e-7 percentage-point comparison margin. Exceeding the allowed tolerance stops that job and retains the previous result; it never automatically switches methods or permits strain.

### Units
- **nm:** specimen lengths and thickness.
- **Angstroms:** XY sampling, slice thickness and RMS displacements; 1 angstrom = 0.1 nm.
- **1/nm:** reciprocal cutoffs and pixel spacing, without a 2-pi factor.
- **kV, degrees and mrad:** accelerating voltage, specimen rotations and detector/precession semi-angles, respectively.

### Intensities and diffraction displays
- **Incident beam:** default hover values are calculated intensities relative to the incoming beam.
- **Normalize direct beam to 1:** displays **I / direct beam** for each frame, before contrast. Pixels use the central pixel; spot views use the integrated (000) reflection. The reference includes the direct beam even when hidden. Other reflections can exceed 1. If the reference is missing or zero, incident-beam-relative values are retained with a warning.
- **Display only:** contrast, direct-beam visibility, normalization and Gaussian blur affect visualization and PNGs. Tables, curves, CSV, NPZ and saved raw results retain incident-beam-relative intensities.
- **Detector pixels:** preserve diffuse scattering. Indexed spots integrate those pixels. Indices stay centered above their spots, with up to 80 captions distributed across the spot columns, strongest first within each column. Labels below 1% of the strongest diffracted reflection or without enough space are omitted, never moved sideways or underneath. This selects captions only: all reflections and intensities remain unchanged and available on hover. Zoom in or enlarge the pattern to make room for more labels. Coincident projected reflections share a compact label; hover lists all their indices and intensities. Diffuse pixels have no unique Miller indices.
- **Color scale / Reverse colors:** apply to pixels, indexed spots and PNGs. Default uses Magma for pixels and Viridis for indexed spots; single-color spots use their own color control.
- **Enlarge diffraction pattern:** the expand icon above the plot opens the current frame in a full-window view with zoom, pan and hover. Use the shrink icon or Escape to return; the original panel and simulation data are unchanged.
- **Hover precision:** three decimal places, with scientific notation below 0.01. Saved numerical data retain full precision.

### Histogram contrast and Gaussian blur
- **Minimum / maximum intensity:** set the color range, not a physical detector full-well capacity. Values outside it receive the endpoint colors. Limits use the selected normalization in linear units, even with logarithmic contrast.
- **Histogram zoom:** drag horizontally to zoom and set both limits, or enter limits directly. Double-click or check Auto contrast to restore automatic contrast and the full histogram. Unchecking Auto contrast freezes the current limits without changing the histogram zoom. Invalid limits restore the previous limits and histogram view.
- **Auto contrast and blur:** Auto uses the minimum and maximum of the original, unblurred intensities counted in the histogram, including the direct beam even when hidden. Logarithmic contrast uses the smallest positive intensity because log(0) is undefined; exact zeros receive the lowest color. No adjustable Display floor or weak-spot cutoff is applied. A constant or all-zero frame needs a padded plotting range, but its reported extrema remain exact. Gaussian blur changes the displayed pixels, not the automatic color limits or histogram. For example, if blur reduces a peak from 0.520 to 0.083, the automatic maximum remains 0.520. With Auto off, the limits stay fixed until edited or Auto is enabled again. Direct-beam normalization is separate: it rescales the intensities used by both the display and histogram, without changing the stored results.
- **Histogram counts:** original pixels (or integrated reflections in spot views) before blur and clipping, including the direct beam even when hidden. A log intensity axis includes exact zeros in the first bin because zero has no logarithmic coordinate. Switching between pixels and integrated spots resets limits because their intensity units differ.
- **Gaussian blur:** optional detector-pixel filtering of linear intensities before contrast, with sigma in native pixels along each axis and reflecting boundaries. PNGs use the same filter and limits; hover, curves, tables, CSV and NPZ retain original intensities. Blur adds no physical resolution and does not model dose, gain, noise or saturation.

### Electron wavelength
The accelerating voltage determines the relativistic electron wavelength:

`lambda = h / sqrt(2 m_e e V (1 + e V / (2 m_e c^2)))`

Here V is voltage in volts (kV times 1000), h is Planck's constant, `m_e` is electron rest mass, e is elementary charge, and c is the speed of light. Using SI constants gives lambda in meters; multiply by 10^10 for angstroms. CrysDiS uses the same constants and relationship as abTEM.

### Multislice sampling and angular limits
Let delta be the requested XY sampling in angstroms:

- **FFT grid:** the transverse calculation mesh before detector cropping. For specimen widths Lx and Ly in angstroms, `Nx = ceil(Lx / delta)` and `Ny = ceil(Ly / delta)`. The Fourier transform has the same dimensions; antialias filtering and the chosen detector semi-angle reduce the usable output region. This is not the cropped detector image size.
- **Kmax**, the circular antialias cutoff: `Kmax = 1 / (3 delta)` in 1/angstrom, or `10 / (3 delta)` in 1/nm. This is not the detector pixel count or the Bloch beam cutoff.
- **Circular angular radius:** `alpha_circle = 1000 lambda / (3 delta)` in mrad, using lambda and delta in angstroms. This uses abTEM's small-angle relation, alpha = lambda K.
- **Conservative square semi-angle:** `alpha_square = alpha_circle / sqrt(2)`. A square's corner lies sqrt(2) farther from the center than the midpoint of its edge. This extra CrysDiS check keeps the whole square inside the antialias circle, not just its axes. It is based on requested sampling, before FFT-grid rounding.

**Example:** at 200 kV, lambda = 0.02507934 angstrom. With delta = 0.1 angstrom, Kmax = 3.333333 1/angstrom = 33.333333 1/nm, `alpha_circle = 83.598 mrad`, and `alpha_square = 59.113 mrad`. A 60 mrad square reaches 84.853 mrad at its corners, outside the circle. Choose a smaller detector semi-angle or finer XY sampling. Bloch waves has no XY-sampling antialias cutoff.

### Reciprocal pixel size and detector dimensions
- **Pixel spacing:** for prepared specimen widths Lx and Ly in nm, `dKx = 1 / Lx` and `dKy = 1 / Ly`, in 1/nm. For example, Lx = 5 nm and Ly = 10 nm give dKx = 0.200 and dKy = 0.100 1/nm.
- **Larger specimens:** give finer reciprocal pixels. Finer XY sampling instead extends the maximum usable scattering angle.
- **Detector grid Kx x Ky:** the number of pixels along each axis of the image at the **selected detector semi-angle**, not at the maximum allowed angle. It is distinct from the real-space FFT simulation grid and the number of reflections. Native means calculated pixels without image upscaling.
- **Total pixels:** multiply the two detector dimensions. A 121 x 121 detector image has **14,641 pixels**, including its corners and dark pixels, not just Bragg spots or pixels inside a circular aperture.
- **qx / qy ranges:** the detector image's outer pixel edges, including half a pixel beyond the first and last saved pixel centers. For a centered odd grid with N pixels and spacing dK, the outer edges are at +/- N dK / 2, while the outermost pixel centers are at +/- (N - 1) dK / 2. N dK is the full width, not the positive q maximum. These ranges describe the stored detector image, not a later mouse zoom or the blank plot margins.
- **Changing the semi-angle:** with specimen widths and voltage fixed, halving it roughly halves each detector dimension and quarters the total pixel count, subject to grid rounding. Pixel spacing stays unchanged. With auto search enabled, repeats may instead grow to maintain the target dimensions.

The diffraction summary reports the actual saved image dimensions, total pixels and pixel spacing (three decimal places), plus wavelength and multislice cutoffs. Values use the completed calculation's settings, not subsequently edited sidebar values; raw arrays retain full precision.

### Auto square-pixel search
- **Repeat X / Repeat Y:** integer lateral copies of the prepared orthogonal repeat cell. For example, repeats [14, 10] mean Repeat X = 14 and Repeat Y = 10, not detector dimensions.
- **Target Kx/Ky grid:** approximate detector dimensions at the selected semi-angle (128, 256, 512, 1024, 2048 or 4096 per axis; default 128 x 128). Similar specimen widths give similar reciprocal pixel spacing.
- **Pixel aspect ratio:** the larger reciprocal step divided by the smaller; 1 means square pixels. The search balances this ratio against proximity to the target dimensions.
- **Approximate targets:** integer-cell tiling and resource limits may prevent a close match. A target is considered reached when both dimensions are within 5%. Odd grid dimensions keep the direct beam centered, so a 128 x 128 target may yield 129 x 129. A shortfall does not necessarily mean memory ran out.
- **Limits:** FFT grid edge, memory budget, atom cap, up to 4096 repeats per axis, and the conservative square semi-angle. Large targets can require far more atoms and RAM. The FFT grid edge limit defaults to 4096 and can be explicitly raised to 16384.
- **Prepare report:** chosen repeats, estimated detector dimensions and total pixels at the selected semi-angle, aspect ratio and workspace. Each rotation orientation is searched separately. Manual Repeat x/y are retained for when search is disabled.
- **Manual repeats:** Repeat X and Y accept 1 to 100. The automatic search retains its separate 4096-repeat bound; exported choices above 100 can be inspected and run as locked repeats.
- **Shortfall diagnosis:** Job log compares the selected image with a target-oriented tiling, listing its atom count, FFT dimensions, memory estimate at the current worker count and with one worker, and the limits it exceeds. This estimate does not allocate the larger slab or change settings. The diagnosis is retained in saved results.
- **Workspace estimate:** `Nx Ny x complex bytes x 16 x workers`, plus two detector-output buffers across saved frames. Complex bytes are 16 in 64-bit mode and 8 in 32-bit mode. The factor 16 is a CrysDiS working-array allowance, not an exact abTEM allocation count. Doubling workers doubles the estimated workspace, not necessarily actual total RAM or speed. Atom arrays, potential storage and browser overhead are additional.

Search never resamples the detector, changes XY sampling or adds strain. Coarser sampling may reduce costs but must remain converged and support the detector angle. A larger repeated specimen is not an experimental selected-area aperture.

### Convergence and saving
- **Bloch waves:** converge reciprocal and excitation cutoffs.
- **Multislice:** converge XY sampling, slice thickness, cell size and configuration count.
- **Memory estimates:** safeguards, not guaranteed peak-RAM limits.
- **Saved projects:** include the structure, calculation settings, software versions and optional raw results. Use **Export job** and the batch runner to repeat calculations outside the GUI.

### Acknowledgements
CrysDiS uses abTEM for dynamical electron-diffraction simulations. We acknowledge Jacob Madsen, Toma Susi, and the abTEM contributors, and refer users to Madsen and Susi (2021).

### References
**Madsen, J., & Susi, T. (2021).** "The abTEM code: transmission electron microscopy from first principles." *Open Research Europe*, **1**, 24. [DOI: 10.12688/openreseurope.13015.2](https://doi.org/10.12688/openreseurope.13015.2)
""").classes("intro-text")
            ui.link("abTEM documentation", "https://abtem.github.io/doc/intro.html", new_tab=True)
        dialog.open()

    async def import_cif(self, event):
        try:
            if self.job:
                raise ValueError("Cancel the current job before changing the specimen.")
            definition = await self.simulator.load_cif_upload(event, open_panel=False)
            if definition is None:
                return
            self.refresh_crystal_options()
            if not self.values.get("stack"):
                self.crystal_select.set_value(definition.name)
            self.cif_dialog.close()
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    def open_project_dialog(self):
        self.project_upload.props(f"max-file-size={project_import_limit_bytes()}")
        self.project_upload.reset()
        self.project_dialog.open()

    def project_upload_rejected(self, _event):
        limit = self.project_upload.props["max-file-size"] / 1024**2
        ui.notify(f"Choose a SAED ZIP or job JSON smaller than the current automatic safety limit ({limit:.0f} MB). "
                  "Free memory or open the project on a machine with more available RAM.", type="warning")

    async def import_project(self, event):
        try:
            if self.job or self.exporting:
                raise ValueError("Cancel the current job before opening a project.")
            is_job = str(getattr(event.file, "name", "")).lower().endswith(".json")
            limit = min(project_import_limit_bytes(), backend.MAX_PROJECT_BYTES) if is_job else project_import_limit_bytes()
            if event.file.size() > limit:
                raise ValueError(f"Project exceeds the current automatic import limit ({limit / 1024**2:.0f} MB). "
                                 "Free memory or use a machine with more available RAM.")
            data = await event.file.read()
            if is_job:
                name, spec = await asyncio.to_thread(backend.read_job, data)
                result = None
            else:
                spec, result = await asyncio.to_thread(backend.read_project, data, max_bytes=limit)
            self.values = asdict(spec)
            self.control_parent = None
            self.specimen_preview_mode = None
            self.approved_preview_atoms = 0
            self.result = result
            self.autosave_status.set_text("")
            self.frame = 0
            self.build_controls()
            self.project_dialog.close()
            if result:
                self.accept_result(*result, reset_view=True)
                if asdict(spec) != asdict(backend.project_settings(result[0]["spec"])):
                    self.mark_stale()
            else:
                self.clear_result()
                self.status.set_text(f"Job loaded: {name}" if is_job else "Project loaded")
                if is_job and spec.repeat_plan:
                    self.sections["Calculation"].set_value(True)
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
                    self.control_parent = None
                    self.values = asdict(backend.SimulationSpec(source=self.make_source(self.simulator.library.get("FCC"))))
                    self.build_controls()
                    self.clear_result()
                    dialog.close()
                ui.button("New experiment", on_click=reset)
        dialog.open()

    def clear_result(self):
        self.result = None
        self.result_message = ""
        self.pattern_expand.disable()
        self.pattern_dialog.close()
        self.clear_expanded_pattern()
        self.specimen_preview_mode = None
        self.approved_preview_atoms = 0
        self.autosave_status.set_text("")
        self.frame = 0
        self.close_preview_dialog()
        self.preview_meta = None
        self.configure_specimen_series(None)
        self.show_preview_button.set_visibility(False)
        self.clear_specimen_view()
        self.reset_job_log("No job yet.")
        self.occupancy_note.set_text("")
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
        for widget in (self.pattern, self.histogram, self.potential, self.curves):
            widget.update_figure(self.plot_data(self.empty_figure()))
        self.contrast_bounds = None
        self.histogram_bounds = None
        self.auto_contrast.set_value(True)
        self.contrast_note.set_text("")
        self.view_mode.set_options({"indexed": "Indexed spots", "monochrome": "Single-color spots",
                                    "pixels": "Detector pixels"},
                                   value="pixels" if self.values["method"] == "multislice" else "indexed")
        self.frame_slider.set_visibility(False)
        self.frame_label.set_sections({})
        self.previous_result_notice.set_visibility(False)
        self.result_summary.set_value(True)
        self.result_summary.set_visibility(False)
        self.table_note.set_text("")

    def start(self, prepare_only=False):
        try:
            if self.job or self.exporting:
                return
            self.reset_job_log("Preparing specimen..." if prepare_only else "Calculation running...")
            self.job_spec = self.spec()
            if self.job_spec.wave_storage != "off" and not prepare_only:
                if not self.local_autosave_allowed():
                    raise ValueError("Saving exit waves requires a local run. Export the job for the batch runner.")
                self.autosave.set_value(True)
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
        except Exception as exc:
            self.show_job_error(str(exc))

    def show_job_error(self, message):
        if self.autosave_status.text == "Autosave pending":
            self.autosave_status.set_text("Calculation failed; no result was autosaved.")
        self.status.set_text(message)
        self.job_status.set_visibility(True)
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
            self.log_details.set_visibility(True)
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
                    self.show_job_report(meta)
                else:
                    self.accept_result(meta, arrays)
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

    def reset_job_log(self, message=""):
        self.job_status.set_visibility(bool(message))
        self.job_message.set_text(message)
        self.job_info.set_sections({})
        self.show_search_diagnosis({})
        self.diagnostics = ""
        self.log_text.set_value("")
        self.log_details.set_value(False)
        self.log_details.set_visibility(False)

    def show_job_report(self, meta):
        self.job_status.set_visibility(False)
        self.job_message.set_text("")
        self.previous_result_notice.set_visibility(bool(meta.get("prepared_only") and self.result))
        sections = {}
        warnings = "\n".join(meta.get("warnings", [])).replace(
            "candidate grain reflections", "candidate layer reflections").replace("grain shifts", "layer shifts")
        self.warnings.set_text(warnings)
        if warnings:
            sections["Warnings"] = [warnings]
        versions = meta.get("versions", {})
        sections["Software versions"] = [f"{label}: {versions[key]}" for key, label in
            (("abtem", "abTEM"), ("ase", "ASE"), ("numpy", "NumPy"), ("scipy", "SciPy")) if key in versions]
        self.job_info.set_sections(sections)
        self.show_search_diagnosis(meta)

    def show_search_diagnosis(self, meta):
        text = "\n\n".join(meta.get("search_diagnostics", []))
        self.search_heading.set_visibility(bool(text))
        self.search_diagnosis.set_text(text)
        self.search_diagnosis.set_visibility(bool(text))

    def cancel(self):
        self.finish_job()
        self.status.set_text("Cancelled; previous result retained")
        self.job_message.set_text(self.status.text)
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
        name = (f"{self.safe_name(self.job_spec.source['name'], self.job_spec.control)}_saed_"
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
                suffix = f"\nExit waves: {job.wave_folder}" if getattr(job, "wave_folder", None) else ""
                self.autosave_status.set_text(f"Saved: {saved['path']}" + suffix)
        except Exception as exc:
            self.autosave_status.set_text(f"Autosave failed: {exc}. Result retained; use Save project to retry.")
            ui.notify(self.autosave_status.text, type="warning", timeout=0, close_button=True)

    def dispose(self):
        self.specimen_request += 1
        self.static_preview_request += 1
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
        self.pattern_dialog.close()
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
        if self.specimen_preview_mode == "static" and self.preview_meta is not None:
            meta = self.preview_meta
            ui.timer(.01, lambda: self.render_static_specimen(meta), once=True)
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

    async def expand_pattern(self):
        if not self.result or not self.pattern.figure.get("data"):
            return
        # Preserve the current interactive zoom, which lives only in the browser.
        try:
            axes = await ui.run_javascript(f"""
                const plot = getHtmlElement({self.pattern.id});
                const layout = plot?._fullLayout;
                return layout ? Object.fromEntries(['xaxis', 'yaxis'].map(key => [key, {{
                    range:layout[key].range, autorange:layout[key].autorange
                }}])) : null;
            """, timeout=3)
        except (TimeoutError, RuntimeError):
            axes = None
        if self.root.is_deleted or not self.result:
            return
        self.update_expanded_pattern(axes)
        self.pattern_dialog.open()

    def update_expanded_pattern(self, axes=None):
        # Share immutable trace data on the server; only the layout is customized.
        figure = dict(self.pattern.figure, layout=copy.deepcopy(self.pattern.figure["layout"]))
        figure["layout"].pop("width", None)
        figure["layout"].pop("height", None)
        figure["layout"]["autosize"] = True
        if axes:
            for key in ("xaxis", "yaxis"):
                figure["layout"].setdefault(key, {}).update(axes[key])
        self.pattern_large.update_figure(figure)
        count = len(self.result[0]["frames"])
        self.pattern_title.set_text("Diffraction" if count == 1 else f"Diffraction: frame {self.frame + 1} / {count}")

    def clear_expanded_pattern(self):
        # Do not retain another large detector image when the overlay is closed.
        self.pattern_large.update_figure(self.plot_data(self.empty_figure()))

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
            for (const id of {json.dumps([self.pattern.id, self.pattern_large.id, self.potential.id, self.curves.id, self.histogram.id])}) {{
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
        self.static_preview_request += 1
        self.static_preview_data = None
        self.static_specimen.set_source("")
        self.static_specimen.set_visibility(False)
        self.scene.set_visibility(False)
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

    def choose_specimen_preview(self, meta, camera=None):
        self.clear_specimen_view()
        self.specimen_preview_mode = None
        self.show_preview_button.set_visibility(True)
        self.specimen_info.set_text(f"{meta['spec']['source']['name']} | preview not displayed")
        cell = np.asarray(meta["preview"]["cell_nm"])
        self.render_cell_details(meta, meta.get("preview_preflight", meta.get("preflight", {})), cell)
        upper_bound = meta["preview"].get("atom_count_upper_bound")
        count = upper_bound if upper_bound is not None else len(meta["preview"]["positions_nm"])
        count_label = f"Up to {count:,} atoms/sites (upper bound before thickness cut)" if upper_bound is not None else f"{count:,} atoms/sites"
        with self.root, ui.dialog().props("persistent") as dialog, ui.card().classes("w-[560px] max-w-full"):
            ui.label("Specimen preview").classes("text-lg font-semibold")
            ui.label(f"{count_label}; display-only boundary copies excluded. "
                     "Interactive 3D uses browser and graphics memory; large specimens can slow or disconnect the interface. "
                     "The static preview uses four 2D views and reduces display memory, not calculation memory.")
            if count > LARGE_PREVIEW_ATOMS:
                warning = "Upper bound exceeds one million sites" if upper_bound is not None else "More than one million sites"
                ui.label(warning + ": static 2D is strongly recommended.").classes("text-warning")
                if static_specimen_is_schematic(meta):
                    ui.label("Static 2D uses a single repeat inside the slab outline for the full views, labeled with repeats and thickness.")
            with ui.row().classes("w-full justify-end"):
                ui.button("Skip preview", on_click=self.skip_specimen_preview).props("outline")
                def show():
                    if self.preview_dialog is dialog and self.preview_meta is meta:
                        with self.root:
                            if "deferred_specimen_index" in meta:
                                self.tabs.set_value("specimen")
                                return self.render_deferred_specimen(meta, "3d", camera=camera)
                            self.render_specimen(meta, allow_large=True, camera=camera)
                            self.tabs.set_value("specimen")
                async def show_static():
                    if self.preview_dialog is dialog and self.preview_meta is meta:
                        with self.root:
                            await self.render_static_specimen(meta)
                            self.tabs.set_value("specimen")
                ui.button("Interactive 3D", icon="view_in_ar", on_click=show).props("outline")
                ui.button("Static 2D", icon="image", on_click=show_static)
        self.preview_dialog = dialog
        dialog.open()

    def skip_specimen_preview(self):
        self.close_preview_dialog()
        self.specimen_request += 1
        self.static_preview_request += 1
        self.specimen_preview_mode = "skip"

    async def render_deferred_specimen(self, meta, mode, *, camera=None, preserve_view=False):
        # The originating button's dialog is deleted below; use the surviving workspace slot.
        with self.root:
            if self.preview_meta is not meta:
                return
            if mode == "static" and static_specimen_is_schematic(meta):
                await self.render_static_specimen(meta)
                return
            source = self.specimen_series_meta
            if source is None:
                return
            self.close_preview_dialog()
            self.clear_specimen_view()
            self.specimen_preview_mode = mode
            request, display_request = self.specimen_request, self.static_preview_request
            self.specimen_info.set_text("Reconstructing specimen preview...")
            try:
                selected = await asyncio.to_thread(backend.specimen_frame_meta, source, meta["deferred_specimen_index"])
                if (request != self.specimen_request or display_request != self.static_preview_request
                        or self.preview_meta is not meta or self.specimen_preview_mode != mode):
                    return
                if mode == "static":
                    await self.render_static_specimen(selected)
                else:
                    self.approved_preview_atoms = max(self.approved_preview_atoms, meta["preview"].get("atom_count_upper_bound", 0))
                    self.render_specimen(selected, allow_large=True, camera=camera, preserve_view=preserve_view)
            except Exception as exc:
                if request == self.specimen_request and self.preview_meta is meta:
                    self.specimen_info.set_text(f"Specimen preview failed: {exc}")

    async def refresh_static_preview(self, meta, request):
        if self.preview_meta is meta and request == self.static_preview_request:
            await self.render_static_specimen(meta)

    def static_palette(self, preview, source):
        if preview is None:
            return np.empty(0, int), []
        if "source_indices" in preview:
            indices, inverse = np.unique(preview["source_indices"], return_inverse=True)
            compact = dict(source_indices=indices.tolist(), symbols=[source["sites"][i]["symbol"] for i in indices],
                           colors=[source["sites"][i].get("color", "#B8B8B8") for i in indices])
            colors = self.preview_colors(compact, source) if self.preview_colors else compact["colors"]
            sectors = self.specimen_sector_colors(compact, source)
            return inverse, list(zip(colors, sectors))
        colors = self.preview_colors(preview, source) if self.preview_colors else preview["colors"]
        palette = list(dict.fromkeys(colors))
        lookup = {color: i for i, color in enumerate(palette)}
        return np.fromiter((lookup[color] for color in colors), dtype=int, count=len(colors)), [(color, []) for color in palette]

    def static_specimen_bytes(self, meta, **options):
        source = backend.preview_source(meta["spec"])
        repeat_palette = self.static_palette(specimen_repeat_preview(meta), source)
        full_palette = repeat_palette if static_specimen_is_schematic(meta) else self.static_palette(meta["preview"], source)
        return static_specimen_png(meta, full_palette, repeat_palette, **options)

    async def render_static_specimen(self, meta):
        if "deferred_specimen_index" in meta and not static_specimen_is_schematic(meta):
            await self.render_deferred_specimen(meta, "static")
            return
        self.close_preview_dialog()
        self.clear_specimen_view()
        self.preview_meta = meta
        self.specimen_preview_mode = "static"
        request = self.static_preview_request
        series_request = self.specimen_request
        self.show_preview_button.set_visibility(True)
        self.specimen_info.set_text("Rendering static specimen views...")
        try:
            data = await asyncio.to_thread(self.static_specimen_bytes, meta, background=self.specimen_background())
            if request != self.static_preview_request or series_request != self.specimen_request or self.preview_meta is not meta:
                return
            self.static_preview_data = data
            self.static_specimen.set_source("data:image/png;base64," + base64.b64encode(data).decode("ascii"))
            self.static_specimen.set_visibility(True)
            description = "static schematics + repeating-cell views" if static_specimen_is_schematic(meta) else "static projections"
            self.specimen_info.set_text(f"{meta['spec']['source']['name']} | {meta['preview']['atom_count']:,} atoms/sites | {description}")
            self.render_cell_details(meta, meta.get("preview_preflight", meta.get("preflight", {})), np.asarray(meta["preview"]["cell_nm"]))
            self.export_button.enable()
        except Exception as exc:
            if request == self.static_preview_request:
                self.specimen_info.set_text(f"Static preview failed: {exc}")

    def render_specimen(self, meta, *, allow_large=False, camera=None, preserve_view=False, choose_preview=False):
        self.close_preview_dialog()
        self.preview_meta = meta
        preview = meta["preview"]
        self.occupancy_note.set_text(meta.get("occupancy_summary", ""))
        if not allow_large:
            count = preview.get("atom_count_upper_bound")
            if count is None:
                count = len(preview["positions_nm"])
            needs_approval = (self.specimen_preview_mode == "3d" and
                              count > max(LARGE_PREVIEW_ATOMS, self.approved_preview_atoms))
            if choose_preview or self.specimen_preview_mode is None or needs_approval:
                self.choose_specimen_preview(meta, camera)
                return
            if self.specimen_preview_mode in {"static", "skip"}:
                self.clear_specimen_view()
                self.show_preview_button.set_visibility(True)
                self.render_cell_details(meta, meta.get("preview_preflight", meta.get("preflight", {})),
                                         np.asarray(preview["cell_nm"]))
                if self.specimen_preview_mode == "static":
                    request = self.static_preview_request
                    self.specimen_info.set_text("Rendering static specimen views...")
                    ui.timer(.01, lambda: self.refresh_static_preview(meta, request), once=True)
                else:
                    self.specimen_info.set_text(f"{meta['spec']['source']['name']} | preview not displayed")
                return
        if "deferred_specimen_index" in meta:
            self.specimen_preview_mode = "3d"
            request = self.specimen_request
            async def show_deferred():
                if request == self.specimen_request and self.specimen_preview_mode == "3d":
                    await self.render_deferred_specimen(meta, "3d", camera=camera, preserve_view=preserve_view)
            ui.timer(.01, show_deferred, once=True)
            return
        self.static_preview_request += 1
        self.static_preview_data = None
        self.static_specimen.set_visibility(False)
        self.static_specimen.set_source("")
        self.specimen_preview_mode = "3d"
        self.approved_preview_atoms = max(self.approved_preview_atoms, len(preview["positions_nm"]))
        self.scene.set_visibility(True)
        cell = np.asarray(preview["cell_nm"])
        vertices = np.asarray(list(product((0, 1), repeat=3))) @ cell
        points, original_indices = specimen_display_atoms(preview, specimen_periodic_axes(meta))
        self.show_preview_button.set_visibility(True)
        all_points = np.concatenate([vertices, points])
        center = (all_points.max(0) + all_points.min(0)) / 2
        scale = 4 / max(float(np.ptp(all_points, axis=0).max()), 1e-6)
        radius = min(.035 * scale, .3)
        self.scene.clear()
        self.scene.sector_script = self.sector_script
        source = backend.preview_source(meta["spec"])
        atom_colors = self.preview_colors(preview, source) if self.preview_colors else preview["colors"]
        atom_colors = [atom_colors[index] for index in original_indices]
        sector_styles = self.specimen_sector_colors(preview, source)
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
            if meta["spec"].get("stack"):
                for z in numerics.interface_depths_nm(meta):
                    corners = np.array([[x*cell[0,0],y*cell[1,1],z] for x,y in ((0,0),(1,0),(1,1),(0,1))])
                    ring = (corners-center)*scale
                    for start, end in zip(ring, np.roll(ring, 1, axis=0)):
                        self.scene.line(start.tolist(), end.tolist()).material("#F4B845")
            for i, a in enumerate(bits):
                for j, b in enumerate(bits):
                    if j > i and sum(x != y for x, y in zip(a, b)) == 1:
                        self.scene.line(((vertices[i]-center)*scale).tolist(), ((vertices[j]-center)*scale).tolist()).material("#91a4b3")
        # NiceGUI ignores the initial client event while the scene is hidden.
        # Initialize the deferred scene only after the user chooses 3D.
        if not self.scene._initialized_event.is_set():
            self.scene._handle_init()
        else:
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
        stack = meta["spec"].get("stack")
        layers = backend.layer_labels(stack)
        sections = {}
        summary = self.calculation_sections(meta, details=details)
        if meta.get("prepared_only"):
            sections["Status"] = ["Specimen prepared successfully."]
            sections["Calculation"] = summary["Calculation"]
        cells = [("Original crystallographic cell", np.asarray(meta["spec"]["source"]["cell_angstrom"]) / 10)]
        if stack:
            references = dict.fromkeys(layer["grain"] for layer in stack["layers"])
            cells = [(f"{layers[i]}: {stack['grains'][i]['source']['name']} (original)",
                      np.asarray(stack["grains"][i]["source"]["cell_angstrom"]) / 10) for i in references]
        for key, label in (("oriented_cell_nm", "Beam-oriented reference cell"),
                           ("orthogonal_cell_nm", "Orthogonal repeat cell (before slab repeats/cut)")):
            if stack:
                label = f"{layers[0]} beam-oriented reference cell" if key == "oriented_cell_nm" else "Common lateral repeat (all layers)"
            if key in details:
                cells.append((label, np.asarray(details[key])))
        cells.append(("Displayed simulation cell", cell))
        lines = sections["Cell geometry"] = []
        for label, matrix in cells:
            lengths = np.linalg.norm(matrix, axis=1)
            angles = [f"{np.rad2deg(np.arccos(np.clip(np.dot(matrix[i], matrix[j]) / (lengths[i] * lengths[j]), -1, 1))):.6g}"
                      if lengths[i] * lengths[j] > 0 else "n/a" for i, j in ((1, 2), (0, 2), (0, 1))]
            lines.append(f"{label}:\n  a, b, c = {', '.join(f'{v:.6g}' for v in lengths)} nm"
                         f"; alpha, beta, gamma = {', '.join(angles)} deg")
        lines = sections["Cell matching and deformation"] = []
        if "affine_matrix" in details:
            matrix, change = displayed_affine(details["affine_matrix"], details["affine_adjustment_percent"])
            lines.append(f"Affine adjustment (max |A - I|): {change:.6g}%")
            lines.append("A =\n" + "\n".join("  " + ", ".join(f"{v:.13g}" for v in row) for row in matrix))
        if stack and "stack_plan" in details:
            for i in references:
                mult = details["stack_plan"]["multiples"][i]
                adj = details["grain_adjustments"][i]
                lines.append(f"{layers[i]}: common-cell repeats {mult}; max affine adjustment {adj:.6g}%")
                if "deformation" in details:
                    d = details["deformation"][i]
                    lines.append(f"  Orthogonalization {d['orthogonal']:.5g}%; X/Y match "
                                 f"{d['lateral'][0]:+.5g}% / {d['lateral'][1]:+.5g}%; "
                                 f"rotation {d['rotation']:.5g} deg; max off-diagonal stretch {d['shear']:.5g}%")
        lines = sections["Sampling and limits"] = summary["Sampling and limits"]
        if "numerics" in details:
            plan = details["numerics"]
            sx, sy = plan["sampling"]
            lines.append(f"XY sampling: {sx:.6g} x {sy:.6g} \u00c5; "
                         f"{meta['spec']['grid_mode']}, {meta['spec']['propagator']} propagation")
        if "working_memory_estimate_mb" in details:
            lines.append(f"Estimated workspace: {details['working_memory_estimate_mb']:.1f} MiB")
        lines = sections["Detector"] = []
        if "square_pixel_search" in details:
            search = details["square_pixel_search"]
            rx, ry = details["repeat_xy"]
            nx, ny = search["detector_grid"]
            dx, dy = search["reciprocal_step_inv_nm"]
            lines.append(f"Auto square-pixel search: Repeat X = {rx}, Repeat Y = {ry}\n"
                         f"  Estimated detector image at selected semi-angle {meta['spec']['max_angle_mrad']:g} mrad: "
                         f"{nx} x {ny} ({nx * ny:,} pixels total); target: {search['target']} x {search['target']}\n"
                         f"  Reciprocal steps: {dx:.6g}, {dy:.6g} 1/nm; pixel aspect ratio: {search['pixel_aspect_ratio']:.6g}")
            if not search["target_reached"]:
                lines.append("  Target not reached within 5% in both dimensions. Integer-cell tiling balances square pixels "
                             "and target dimensions under the resource limits; a shortfall need not mean a memory shortage. "
                             + ("Please see Job log for detailed diagnosis. " if search.get("diagnosis") else "") +
                             "No detector upscaling is applied.")
        if "detector_grid_estimate" in details and ("square_pixel_search" not in details
                or details["detector_grid_estimate"] != details["square_pixel_search"]["detector_grid"]):
            nx, ny = details["detector_grid_estimate"]
            lines.append(f"Estimated detector image at {meta['spec']['max_angle_mrad']:g} mrad: {nx} x {ny} pixels")
        for i, (x, y) in enumerate(details.get("aperture_margins_nm", [])):
            lines.append(f"Area {i+1}: nearest X/Y edges {x:.4g}, {y:.4g} nm")
        lines = sections["Thickness and slicing"] = []
        if "numerics" in details:
            control = meta["spec"].get("control")
            for i, layer in enumerate(details["layer_reports"]):
                label = f"Matched control L{control['layer']}" if control else f"Layer {i+1}"
                lines.append(f"{label}: {numerics.MODES[layer['mode']]}, requested {layer['requested_nm']:.7g} nm, "
                             f"actual {layer['actual_nm']:.7g} nm; {layer['count']} slices "
                             f"({layer['minimum']:.6g} to {layer['maximum']:.6g} \u00c5)")
            lines.append("Measurement depths (nm): " + ", ".join(f"{z/10:.7g}" for z in plan["depths"]))
        if "preview_thickness_nm" in meta and meta["method"] == "bloch":
            lines.append(f"Bloch propagation thickness: {meta['preview_thickness_nm']:.6g} nm; the periodic reference cell is unchanged.")
        if stack and "stack_plan" in details:
            if "numerics" not in details:
                for i, layer in enumerate(stack["layers"]):
                    count, step = layer_slices(layer, meta["spec"]["slice_angstrom"])
                    lines.append(f"Layer {i+1}: {layer['nm']:g} nm, {count} slices of {step:.6g} \u00c5")
            lines.append(f"Total slices: {details['slices']}")
            lines = sections["Interfaces and boundaries"] = []
            for i, gap in enumerate(details["interface_distances"]):
                lines.append(f"L{i+1} / L{i+2}: shortest contact " + (f"{gap:.4g} \u00c5" if gap is not None else ">3 \u00c5"))
            lines.append("Boundary convergence: not tested.")
        sections["Beam and exit waves"] = summary["Beam and exit waves"]
        lines = sections["Atoms and occupancy"] = []
        counts = meta["preview"].get("element_counts", {})
        if "atom_count_upper_bound" in meta["preview"]:
            lines.append(f"Specimen atoms/sites: at most {meta['preview']['atom_count_upper_bound']:,} "
                         "(upper bound before thickness cut; display-only boundary copies excluded).")
        if counts:
            scope = "reference cell" if meta["method"] == "bloch" else "slab"
            lines.append("Element counts (occupancy-weighted; boundary copies excluded): "
                         + ", ".join(f"{element}: {count:.6g}" for element, count in counts.items()) + f" [{scope}]")
        if meta.get("configuration_atom_counts"):
            counts = [n for orientation in meta["configuration_atom_counts"] for n in orientation]
            lines.append(f"Actual atoms per sampled full slab: {min(counts)} to {max(counts)}; mean {np.mean(counts):.6g}")
        lines.extend(summary.get("Occupancy and configurations", []))
        self.cell_info.set_sections(sections)
        self.cell_details.set_visibility(True)

    def accept_result(self, meta, arrays, *, reset_view=False):
        backend.validate_result(meta, arrays)
        same_method = self.result is not None and self.result[0]["spec"]["method"] == meta["spec"]["method"]
        previous_mode = (self.view_mode.value if not reset_view and
                         (same_method or self.result is None and self.view_mode.value == "monochrome") else None)
        self.refreshing = True
        self.result = (meta, arrays)
        self.contrast_bounds = None
        self.histogram_bounds = None
        self.contrast_kind = None
        self.auto_contrast.set_value(True)
        self.frame = 0
        self.frame_slider.props(f"max={max(1,len(meta['frames'])-1)}")
        self.frame_slider.set_value(0)
        self.frame_slider.set_visibility(len(meta["frames"]) > 1)
        self.configure_specimen_series(meta)
        selected = meta
        if self.specimen_series_meta:
            describe = (backend.specimen_frame_summary if meta.get("compact_preview") or self.specimen_preview_mode == "skip"
                        else static_specimen_frame_meta)
            selected = describe(meta, 0)
        self.render_specimen(selected)
        modes = {"indexed": "Indexed spots", "monochrome": "Single-color spots",
                 **({"pixels": "Detector pixels"} if "pixels_0" in arrays else {})}
        self.view_mode.set_options(modes, value=previous_mode if previous_mode in modes else
                                   ("pixels" if "pixels_0" in arrays else "indexed"))
        layers = backend.layer_labels(meta["spec"].get("stack"))
        options = {str(i): reflection_name(arrays, i, layers) for i in range(len(arrays["hkl"]))}
        order = np.argsort(arrays["intensities"].max(0))[::-1]
        initial = [str(i) for i in order if np.any(arrays["hkl"][i])][:3]
        self.reflections.set_options(options, value=initial)
        self.export_name.set_value(self.safe_name(meta["spec"]["source"]["name"], meta["spec"].get("control")) + "_saed")
        self.export_button.enable()
        badge = f"{meta['method'].capitalize()} | {len(meta['frames'])} frame(s)"
        ensemble = meta.get("configuration_ensemble", {})
        if ensemble and not ensemble.get("complete", True):
            badge += f" | Partial: {ensemble['completed']}/{ensemble['requested']} configurations"
        self.result_badge.set_text(badge)
        self.result_message = "Result loaded." if reset_view else "Calculation completed successfully."
        if meta.get("reprocessed"):
            self.result_message = "Result from reprocessed exit waves."
        if reset_view:
            self.reset_job_log()
        self.show_job_report(meta)
        self.result_summary.set_value(True)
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
                if meta.get("compact_preview") or self.specimen_preview_mode == "skip":
                    selected = backend.specimen_frame_summary(meta, index)
                    if self.specimen_preview_mode in {None, "skip"}:
                        self.render_specimen(selected)
                        self.update_specimen_frame_label()
                        return
                if self.specimen_preview_mode == "static":
                    selected = await asyncio.to_thread(static_specimen_frame_meta, meta, index)
                    if request == self.specimen_request:
                        await self.render_static_specimen(selected)
                        self.update_specimen_frame_label()
                    return
                camera = None
                if self.specimen_fit_points is not None:
                    camera = await ui.run_javascript(f"""
                        const scene = getElement({self.scene.id});
                        if (!scene?.camera) return null;
                        return {{position: scene.camera.position.toArray(), up: scene.camera.up.toArray(),
                                 target: scene.controls.target.toArray()}};
                    """)
                if request != self.specimen_request:
                    return
                if meta.get("compact_preview"):
                    self.preview_meta = selected
                    # Reuse the consent/size check before expanding a larger frame.
                    count = selected["preview"].get("atom_count_upper_bound", 0)
                    if self.specimen_preview_mode == "3d" and count > max(LARGE_PREVIEW_ATOMS, self.approved_preview_atoms):
                        self.render_specimen(selected, camera=camera)
                    else:
                        await self.render_deferred_specimen(selected, self.specimen_preview_mode, camera=camera)
                    self.update_specimen_frame_label()
                    return
                selected = await asyncio.to_thread(backend.specimen_frame_meta, meta, index)
                if request != self.specimen_request:
                    return
                if self.specimen_preview_mode == "static":
                    await self.render_static_specimen(selected)
                else:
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
        # A later Prepare detaches the old result's slider from the new specimen.
        if self.specimen_series_meta is meta:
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

    def reset_contrast(self):
        self.contrast_bounds = None
        self.histogram_bounds = None
        self.auto_contrast.set_value(True)
        self.render_result()

    def toggle_auto_contrast(self, event):
        if self.updating_contrast or self.refreshing:
            return
        if event.value:
            self.contrast_bounds = None
            self.histogram_bounds = None
            self.render_result()
        elif self.result and self.presented_contrast_values is not None:
            detector = self.view_mode.value == "pixels" and f"pixels_{self.frame}" in self.result[1]
            divisor, _, _ = self.display_normalization(detector)
            # Freeze the raw-data extrema, including constant/all-zero frames.
            self.contrast_bounds = tuple(value * divisor for value in self.presented_contrast_values)
            self.render_result()

    def contrast_limits(self, divisor):
        if self.auto_contrast.value or self.contrast_bounds is None:
            return None
        return np.asarray(self.contrast_bounds) / divisor

    def display_contrast(self, raw, divisor):
        limits = self.contrast_limits(divisor)
        if limits is None:
            limits = intensity_range(raw, self.scale.value)
        floor = logarithmic_minimum(raw, limits)
        return limits, floor, contrast_domain(raw, self.scale.value, floor, limits)

    def commit_contrast(self, low, high):
        if self.updating_contrast or not self.result:
            return
        try:
            low, high = float(low), float(high)
            if not np.isfinite([low, high]).all() or not 0 <= low < high:
                raise ValueError("Intensity limits require 0 <= minimum < maximum.")
        except (TypeError, ValueError) as exc:
            # Plotly has already applied a mouse zoom; undo it if its limits are invalid.
            self.render_result()
            self.contrast_note.set_text(f"{exc} Previous limits and histogram view restored.")
            return
        detector = self.view_mode.value == "pixels" and f"pixels_{self.frame}" in self.result[1]
        divisor, _, _ = self.display_normalization(detector)
        self.contrast_bounds = (low * divisor, high * divisor)
        self.histogram_bounds = self.contrast_bounds
        self.updating_contrast = True
        self.auto_contrast.set_value(False)
        self.updating_contrast = False
        self.render_result()

    def set_contrast_numbers(self, _event=None):
        values = (self.contrast_min.value, self.contrast_max.value)
        if values != self.presented_contrast_values:
            self.commit_contrast(*values)

    def drag_contrast_limit(self, event):
        if self.updating_contrast or not self.result:
            return
        data = event.args
        if data.get("xaxis.autorange"):
            self.reset_contrast()
            return
        zoom = data.get("xaxis.range")
        if zoom is None and all(f"xaxis.range[{i}]" in data for i in (0, 1)):
            zoom = [data[f"xaxis.range[{i}]"] for i in (0, 1)]
        if zoom is not None:
            try:
                limits = np.asarray(zoom, dtype=float)
                if limits.shape != (2,) or not np.isfinite(limits).all():
                    return
                current_range = self.histogram.figure.get("layout", {}).get("xaxis", {}).get("range")
                if current_range is not None and np.allclose(limits, current_range, rtol=1e-12, atol=0):
                    return  # An echoed layout is not a new user zoom/contrast selection.
                if self.hist_log_x.value:
                    limits = 10. ** np.clip(limits, -300, 300)
                limits = np.maximum(limits, 0.)
                self.commit_contrast(*limits)
            except (TypeError, ValueError):
                return
            return

    def render_histogram(self, raw, limits, label, detector):
        centers, widths, counts, edges = intensity_histogram(raw, self.hist_log_x.value)
        domain = (float(edges[0]), float(edges[-1]))
        self.updating_contrast = True
        try:
            self.presented_contrast_values = tuple(float(v) for v in limits)
            self.contrast_min.set_value(self.presented_contrast_values[0])
            self.contrast_max.set_value(self.presented_contrast_values[1])
            divisor, _, _ = self.display_normalization(detector)
            extent = list(domain) if self.histogram_bounds is None else [v / divisor for v in self.histogram_bounds]
            if self.hist_log_x.value and extent[0] <= 0:
                extent[0] = max(np.nextafter(0., 1.), min(domain[0], extent[1] / 10))
            ticks = intensity_ticks(*extent, logarithmic=self.hist_log_x.value)
            if self.hist_log_x.value:
                extent = np.log10(extent)
        finally:
            self.updating_contrast = False
        self.contrast_note.set_text("")
        fig = self.empty_figure()
        fig.add_trace(go.Bar(x=centers.tolist(), y=counts.tolist(), width=widths.tolist(),
            customdata=[[format_intensity(low), format_intensity(high)] for low, high in zip(edges[:-1], edges[1:])],
            marker_color=self.simulator.theme.primary,
            hovertemplate="Bin range: %{customdata[0]} to %{customdata[1]}<br>Count: %{y}<extra></extra>"))
        fig.update_layout(title=dict(text="Raw pixel histogram" if detector else "Reflection intensity histogram", font_size=14),
            xaxis=dict(title=label, type="log" if self.hist_log_x.value else "linear", range=list(extent), **ticks),
            yaxis=dict(title="Pixels" if detector else "Reflections", type="log" if self.hist_log_y.value else "linear", fixedrange=True),
            margin=dict(l=65, r=25, t=35, b=50), bargap=0, showlegend=False, dragmode="zoom",
            # histogram_bounds owns the zoom; never retain an unaccepted browser-only range.
            uirevision=False)
        options = self.plot_data(fig)
        # Keep the double-click event, but let only CrysDiS reset the x range.
        # Plotly's own reset otherwise emits a competing, sometimes delayed range.
        options["config"].update(displayModeBar=False, doubleClick=False)
        self.histogram.update_figure(options)

    @staticmethod
    def calculation_sections(meta, arrays=None, i=None, *, details=None):
        settings = meta["spec"]
        if details is None:
            details = meta.get("preflight", {})
        run = [f"Method: {settings['method'].capitalize()}"]
        if settings.get("control"):
            run.append(f"Matched control: L{settings['control']['layer']} / {settings['source']['name']}")
        sections = {"Calculation": run}
        if i is not None:
            frame = meta["frames"][i]
            run.extend([f"Thickness: {frame['thickness_nm']:.6g} nm",
                        f"Rotation: {frame['angle_deg']:.6g} deg"])
            # Rotations can use different propagation grids; preflight describes the last one.
            if settings.get("experiment") == "rotation":
                if meta.get("specimen_frames"):
                    geometry = meta["specimen_frames"][i]["geometry"]
                    details = meta["specimen_geometries"][geometry]["preflight"]
                elif i != len(meta["frames"]) - 1:
                    details = {}  # Older results lack per-orientation grids.
        if "elapsed_seconds" in meta:
            run.append(f"Elapsed time: {meta['elapsed_seconds']:g} s")
        if i is not None:
            if settings["method"] == "multislice":
                run.append(f"Area: {frame.get('area', 'Full field')}")
            run.append(f"Frame {i+1}/{len(meta['frames'])}")
        if arrays is not None and f"pixels_{i}" in arrays:
            nx, ny = arrays[f"pixels_{i}"].shape
            detector = sections["Detector"] = [
                f"Detector image at {settings['max_angle_mrad']:g} mrad: {nx} x {ny} ({nx * ny:,} pixels total)"]
            ranges = sections["Reciprocal-space coverage"] = []
            for axis in ("x", "y"):
                coordinates = arrays[f"q{axis}_{i}"]
                step = f"{abs(float(coordinates[1] - coordinates[0])):.3f} 1/nm" if len(coordinates) > 1 else "n/a"
                detector.append(f"Pixel size dK{axis}: {step}")
                bounds = detector_axis_range(coordinates)
                span = f"{bounds[0]:.3f} to {bounds[1]:.3f} 1/nm" if bounds is not None else "n/a"
                ranges.append(f"q{axis} range: {span}")
        info = backend.beam_sampling_info(settings["voltage_kv"],
            settings["sampling_angstrom"] if settings["method"] == "multislice" else None)
        sampling = sections["Sampling and limits"] = []
        if "grid" in details:
            sampling.append(f"Propagation grid [Nx, Ny]: {details['grid']}")
        fft_grid = details.get("fft_grid")
        if fft_grid is None and settings.get("padding", "native") == "native":
            fft_grid = details.get("grid")
        if fft_grid is not None:
            sampling.append(f"Final FFT: {fft_grid}")
        if "kmax_inv_nm" in info:
            sampling.extend([f"Kmax (antialias): {info['kmax_inv_nm']:.3f} 1/nm",
                             f"Max alpha_square: {info['alpha_square_mrad']:.3f} mrad"])
        beam = sections["Beam and exit waves"] = [f"Wavelength: {info['wavelength_angstrom']:.6f} Å"]
        if "wave_bytes" in details:
            beam.append(f"Estimated exit-wave storage: {details['wave_bytes']/1e6:.2f} MB")
        if meta.get("exit_intensity"):
            ratios = np.asarray(meta["exit_intensity"])
            if settings.get("control") and i is None:
                depths = (settings["series_start"], settings["series_stop"])
                values = "; ".join(f"{r:.7g} at {t:g} nm" for r, t in zip(ratios.mean(axis=0), depths))
                beam.append(f"Mean full exit / incident intensity (before observation): {values}")
            else:
                if settings.get("control"):
                    fields = max(1, len(settings.get("apertures", [])))
                    ratios = ratios[:, i // fields]
                beam.append(f"Mean full exit / incident intensity (before observation): {np.mean(ratios):.7g}")
                if len(ratios) > 1:
                    beam.append(f"Range: {min(ratios):.7g} to {max(ratios):.7g}")
        if meta.get("occupancy_summary"):
            sections["Occupancy and configurations"] = [meta["occupancy_summary"]]
        return sections

    def show_result_summary(self, meta, arrays, i):
        sections = {"Status": [self.result_message]}
        sections.update(self.calculation_sections(meta, arrays, i))
        self.frame_label.set_sections(sections)
        self.result_summary.set_visibility(True)

    def render_result(self):
        if self.refreshing or self.updating_contrast:
            return
        monochrome = self.view_mode.value == "monochrome"
        self.single_color_controls.set_visibility(monochrome)
        self.color_scale.set_visibility(not monochrome)
        self.reverse_scale.set_visibility(not monochrome)
        if not self.result:
            self.pattern_expand.disable()
            return
        meta, arrays = self.result
        i = self.frame
        layers = backend.layer_labels(meta["spec"].get("stack"))
        detector = self.view_mode.value == "pixels" and f"pixels_{i}" in arrays
        self.blur.set_enabled(detector)
        self.blur_sigma.set_enabled(detector and self.blur.value)
        if self.contrast_kind is not None and self.contrast_kind != detector:
            self.contrast_bounds = None  # Pixel and integrated reflection units differ.
            self.histogram_bounds = None
            self.updating_contrast = True
            self.auto_contrast.set_value(True)
            self.updating_contrast = False
        self.contrast_kind = detector
        divisor, intensity_label, note = self.display_normalization(detector)
        self.normalization_note.set_text(note)
        self.normalization_note.set_visibility(bool(note))
        colorbar_title = f"{self.scale.value}<br>{intensity_label}"
        colorscale = self.selected_colorscale()
        raw = np.asarray(arrays[f"pixels_{i}"] if detector else arrays["intensities"][i], dtype=float) / divisor
        active_limits, floor, (lower, upper) = self.display_contrast(raw, divisor)
        fig = self.empty_figure()
        if detector:
            qx, qy = arrays[f"qx_{i}"], arrays[f"qy_{i}"]
            displayed = detector_display(raw, qx, qy, self.blur_sigma.value or 1. if self.blur.value else 0., self.central.value)
            z = display_values(displayed, self.scale.value, floor)
            fig.add_trace(go.Heatmap(x=qx.tolist(), y=qy.tolist(), z=z.T.tolist(),
                          customdata=[[format_intensity(v) for v in row] for row in raw.T],
                          zmin=lower, zmax=upper, zsmooth="best" if self.blur.value else False,
                          colorscale=colorscale, colorbar=dict(title=colorbar_title, **intensity_ticks(lower, upper)),
                          hovertemplate="qx: %{x:.5g} nm^-1<br>qy: %{y:.5g} nm^-1<br>" + intensity_label + ": %{customdata}<extra></extra>"))
            if self.labels.value:
                label_divisor, label_units, _ = self.display_normalization()
                pos, vals, labels = visible_reflections(arrays, i, self.central.value, detector=True, divisor=label_divisor, layers=layers)
                fig.add_trace(index_label_trace(pos, vals, labels, "white", label_units,
                                               pixels=(qx, qy, raw, intensity_label), shadow=True))
        else:
            pos, vals, labels = visible_reflections(arrays, i, self.central.value, divisor=divisor, layers=layers)
            custom = [[label, format_intensity(v)] for label, v in zip(labels, vals)]
            if monochrome:
                color, brightness, sizes = self.single_color_style(vals, divisor)
                marker = dict(size=sizes.tolist(), color=color, opacity=brightness.tolist(), line=dict(width=0))
                fig.update_layout(plot_bgcolor="#000000", xaxis_showgrid=False, yaxis_showgrid=False)
            else:
                marker = dict(size=10, color=display_values(vals, self.scale.value, floor).tolist(), colorscale=colorscale,
                              cmin=lower, cmax=upper, showscale=True, colorbar=dict(title=colorbar_title, **intensity_ticks(lower, upper)))
            fig.add_trace(go.Scatter(x=pos[:,0].tolist(), y=pos[:,1].tolist(), mode="markers", customdata=custom,
                          marker=marker,
                          hovertemplate="%{customdata[0]}<br>" + intensity_label + ": %{customdata[1]}<br>qx: %{x:.5g} nm^-1<br>qy: %{y:.5g} nm^-1<extra></extra>"))
            if self.labels.value:
                color = "#E5E7EB" if monochrome or self.simulator.theme.dark else "#111111"
                fig.add_trace(index_label_trace(pos, vals, labels, color, intensity_label,
                                               marker_diameter=float(np.max(sizes, initial=10.)) if monochrome else 10.))
        fig.update_layout(xaxis=dict(title="qx (1/nm)", zeroline=False),
                          yaxis=dict(title="qy (1/nm)", scaleanchor="x", scaleratio=1, zeroline=False), showlegend=False)
        self.pattern.update_figure(self.plot_data(fig))
        self.pattern_expand.enable()
        if self.pattern_dialog.value:
            self.update_expanded_pattern()
        self.render_histogram(raw, active_limits, intensity_label, detector)
        self.show_result_summary(meta, arrays, i)
        order = np.argsort(arrays["intensities"][i])[::-1][:2000]
        self.table.rows = [{"hkl": reflection_name(arrays, j, layers) if "grain_ids" in arrays else " ".join(str(int(n)) for n in arrays["hkl"][j]),
                            "intensity": float(arrays["intensities"][i,j]),
                           "intensity_text": format_intensity(arrays["intensities"][i,j]),
                           **{k: float(f"{v:.6g}") for k, v in zip(("qx", "qy", "qz"), arrays["positions"][i,j])}} for j in order]
        self.table.update()
        self.table_note.set_text(f"{len(order)} of {len(arrays['hkl'])} reflections; CSV contains all calculated reflections.")

    def single_color_style(self, values, divisor=1., frame=None):
        color = str(self.spot_color.value or "").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = SINGLE_COLOR_DEFAULT
        raw = np.asarray(self.result[1]["intensities"][self.frame if frame is None else frame], dtype=float) / divisor
        peak = float(raw.max(initial=0.))
        _, sizes = single_color_spot_style(values, peak, float(self.spot_size_scaling.value or 0.))
        _, floor, (lower, upper) = self.display_contrast(raw, divisor)
        brightness = np.clip((display_values(values, self.scale.value, floor) - lower) / (upper - lower), 0., 1.)
        return color, brightness, sizes

    def render_curves(self):
        if self.refreshing or not self.result:
            return
        meta, arrays = self.result
        rotation = meta["spec"]["experiment"] == "rotation"
        apertures = meta["spec"].get("apertures", [])
        areas = bool(apertures) and not meta["spec"].get("control")
        stride = len(apertures) if apertures and not areas else 1
        layers = backend.layer_labels(meta["spec"].get("stack"))
        key = "angle_deg" if rotation else "thickness_nm"
        fig = self.empty_figure()
        selected_values = []
        for selected in (self.reflections.value or [])[:24]:
            j = int(selected)
            for offset in range(stride):
                values = arrays["intensities"][offset::stride, j]
                frames = meta["frames"][offset::stride]
                name = reflection_name(arrays, j, layers)
                if stride > 1:
                    name += f" / {frames[0]['area']}"
                selected_values.extend(values)
                fig.add_trace(go.Scatter(x=[k+1 if areas else f[key] for k, f in enumerate(frames)], y=values.tolist(),
                                        customdata=[format_intensity(v) for v in values],
                                        hovertemplate=("Area: %{x}" if areas else "Rotation: %{x:.3f} deg" if rotation else "Thickness: %{x:.3f} nm")
                                            + "<br>I / incident beam: %{customdata}<extra>%{fullData.name}</extra>",
                                        name=name, mode="lines+markers"))
        fig.update_layout(xaxis_title="Selected area" if areas else "Rotation (deg)" if rotation else "Thickness (nm)", yaxis_title="Intensity / incident beam")
        if selected_values:
            fig.update_yaxes(**intensity_ticks(min(selected_values), max(selected_values)))
        self.curves.update_figure(self.plot_data(fig))

    def update_curve_ticks(self, event):
        data = event.args
        if data.get("yaxis.autorange"):
            self.render_curves()
            return
        span = data.get("yaxis.range")
        if span is None and all(f"yaxis.range[{i}]" in data for i in (0, 1)):
            span = [data[f"yaxis.range[{i}]"] for i in (0, 1)]
        if span is None:
            return
        figure = copy.deepcopy(self.curves.figure)
        for axis in ("xaxis", "yaxis"):
            bounds = data.get(f"{axis}.range")
            if bounds is None and all(f"{axis}.range[{i}]" in data for i in (0, 1)):
                bounds = [data[f"{axis}.range[{i}]"] for i in (0, 1)]
            if bounds is not None:
                figure["layout"].setdefault(axis, {}).update(range=bounds, autorange=False)
        figure["layout"]["yaxis"].update(intensity_ticks(*span))
        self.curves.update_figure(figure)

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
    def safe_name(name, control=None):
        base = re.sub(r'[^\w.()-]+', '_', str(name)).strip('._')[:100] or "saed"
        return f"{base}_control_L{control['layer']}" if control else base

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
            await self.deliver(data, self.safe_name(spec.source["name"], spec.control) + ".saed.zip")
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    def open_job_export(self):
        name = self.values["source"].get("name", "saed")
        if self.values.get("control"):
            name += f"_control_L{self.values['control']['layer']}"
        self.job_export_name.set_value("_".join((name, str(self.values["method"]), str(self.values["experiment"]))))
        eligible = self.values["method"] == "multislice" and (self.values["thermal"] or any(
            abs(site.get("occupancy", 1.) - 1.) > 1e-6 for site in backend.preview_source(self.values).get("sites", [])))
        self.job_master.set_enabled(eligible)
        self.job_master.set_value(eligible and self.values.get("configuration_indices") is not None)
        self.job_master_seed.set_value(self.values["seed"])
        self.job_groups.set_value(1)
        self.job_groups.max = len(self.values.get("configuration_indices") or range(int(self.values["configurations"])))
        self.job_group_sizes.set_value("")
        self.update_job_allocation()
        self.job_export_dialog.open()

    def job_allocation_sizes(self):
        text = str(self.job_group_sizes.value or "").strip()
        if not text:
            return None
        try:
            return json.loads(f"[{text}]")
        except ValueError as exc:
            raise ValueError("Enter comma-separated configuration counts, for example 12, 3, 1.") from exc

    def update_job_allocation(self):
        self.job_groups.set_enabled(not str(self.job_group_sizes.value or "").strip())
        try:
            sizes = self.job_allocation_sizes()
        except ValueError:
            return  # Incomplete typing is validated only when Save job is pressed.
        if sizes is not None and 1 <= len(sizes) <= self.job_groups.max:
            self.job_groups.set_value(len(sizes))

    async def export_job(self):
        if self.job or self.exporting:
            ui.notify("Wait for the current calculation or export to finish first.", type="warning")
            return
        try:
            spec = self.spec()
            name = str(self.job_export_name.value or "").strip()
            if not name or len(name) > 500:
                raise ValueError("Enter a job name with 1 to 500 characters.")
            self.exporting = True
            self.save_job_button.disable()
            self.save_job_button.props("loading")
            prepared = [self.result[0] if self.result else None, self.preview_meta]
            if self.job_master.value:
                sizes = self.job_allocation_sizes()
                groups = float(self.job_groups.value or 0)
                if sizes is None and not groups.is_integer():
                    raise ValueError("Job groups must be a whole number.")
                spec.seed = self.job_master_seed.value
                spec.validate()
                jobs = await asyncio.to_thread(backend.configuration_job_groups, spec,
                    int(groups) if sizes is None else 1, group_sizes=sizes, prepared=prepared)
                if len(jobs) == 1:
                    data = backend.job_bytes(jobs[0], name)
                    filename = self.safe_name(name) + ".saed-job.json"
                else:
                    output = io.BytesIO()
                    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                        for index, job in enumerate(jobs, 1):
                            group_name = f"{name[:485]}_group_{index:03d}"
                            archive.writestr(f"{self.safe_name(name)}_group_{index:03d}_{len(job.configuration_indices)}configs.saed-job.json",
                                             backend.job_bytes(job, group_name))
                    data, filename = output.getvalue(), self.safe_name(name) + "_jobs.zip"
            else:
                spec.configuration_indices = None
                data = await asyncio.to_thread(backend.job_bytes, spec, name, prepared=prepared)
                filename = self.safe_name(name) + ".saed-job.json"
            await self.deliver(data, filename)
            self.job_export_dialog.close()
        except Exception as exc:
            ui.notify(f"Cannot export job: {exc}", type="negative")
        finally:
            self.exporting = False
            self.save_job_button.enable()
            self.save_job_button.props(remove="loading")

    def check_export_cancelled(self):
        if self.export_cancelled:
            raise ImageExportCancelled()

    async def image_png(self, kind):
        if kind == "specimen":
            async with self.specimen_frame_lock:
                if self.specimen_preview_mode == "static" and self.static_preview_data is not None:
                    return await asyncio.to_thread(self.static_specimen_bytes, self.preview_meta,
                        size=self.image_dpi() * 4, background=str(self.export_background.value),
                        transparent=self.export_transparent.value, hide_axes=self.export_hide_axes.value)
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
            if self.specimen_preview_mode == "static" and self.static_preview_data is not None:
                for index in range(self.export_frame_count("specimen")):
                    self.check_export_cancelled()
                    self.export_progress.set_text(f"Specimen: {index+1} / {self.export_frame_count('specimen')}")
                    selected = await asyncio.to_thread(static_specimen_frame_meta, self.result[0], index)
                    png = await asyncio.to_thread(self.static_specimen_bytes, selected,
                        size=self.image_dpi() * 4, background=str(self.export_background.value),
                        transparent=self.export_transparent.value, hide_axes=self.export_hide_axes.value)
                    self.check_export_cancelled()
                    archive.writestr(self.series_image_name(name, "specimen", index), png)
                return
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
            spec = backend.project_settings(meta["spec"])
            if kind == "csv":
                data, suffix = await asyncio.to_thread(backend.reflection_csv, meta, arrays), ".csv"
            elif kind == "npz":
                out = io.BytesIO()
                await asyncio.to_thread(np.savez_compressed, out, **arrays)
                data, suffix = out.getvalue(), ".npz"
            elif kind == "project":
                data, suffix = await asyncio.to_thread(backend.project_bytes, spec, self.result), ".saed.zip"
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
        layers = backend.layer_labels(meta["spec"].get("stack"))
        i = self.frame if frame is None else frame
        monochrome = self.view_mode.value == "monochrome"
        detector = self.view_mode.value == "pixels" and f"pixels_{i}" in arrays
        divisor, intensity_label, _ = self.display_normalization(detector, frame=i)
        cmap = diffraction_colormap(self.selected_colorscale())
        raw = np.asarray(arrays[f"pixels_{i}"] if detector else arrays["intensities"][i], dtype=float) / divisor
        _, floor, (lower, upper) = self.display_contrast(raw, divisor)
        index_args = None
        if detector:
            qx, qy = arrays[f"qx_{i}"], arrays[f"qy_{i}"]
            displayed = detector_display(raw, qx, qy, self.blur_sigma.value or 1. if self.blur.value else 0., self.central.value)
            # Image interpolation only follows the optional Gaussian display filter.
            dx = float(qx[1] - qx[0]) if len(qx) > 1 else 1.
            dy = float(qy[1] - qy[0]) if len(qy) > 1 else 1.
            if self.blur.value:
                artist = ax.imshow(display_values(displayed, self.scale.value, floor).T, origin="lower",
                    extent=(qx[0]-dx/2, qx[-1]+dx/2, qy[0]-dy/2, qy[-1]+dy/2), cmap=cmap,
                    vmin=lower, vmax=upper, interpolation="bilinear")
            else:
                artist = ax.pcolormesh(qx, qy, display_values(displayed, self.scale.value, floor).T,
                    cmap=cmap, shading="nearest", vmin=lower, vmax=upper)
            if self.labels.value and not hide_labels:
                label_divisor, _, _ = self.display_normalization(frame=i)
                pos, vals, labels = visible_reflections(arrays, i, self.central.value, detector=True, divisor=label_divisor, layers=layers)
                index_args = (ax, pos, vals, labels, "white", True)
        else:
            pos, vals, labels = visible_reflections(arrays, i, self.central.value, divisor=divisor, layers=layers)
            if monochrome:
                from matplotlib.colors import to_rgb
                color, brightness, sizes = self.single_color_style(vals, divisor, frame=i)
                rgba = np.column_stack([np.tile(to_rgb(color), (len(vals), 1)), brightness])
                artist = ax.scatter(pos[:,0], pos[:,1], c=rgba, s=(sizes * .75)**2, linewidths=0)
            else:
                artist = ax.scatter(pos[:,0], pos[:,1], c=display_values(vals, self.scale.value, floor), cmap=cmap,
                                    vmin=lower, vmax=upper, s=28)
            if self.labels.value and not hide_labels:
                gap = max(6., float(np.max(sizes, initial=0.)) * .375 + 3) if monochrome else 6.
                index_args = (ax, pos, vals, labels, "white" if self.export_dark_theme.value else "black", False, gap)
        if not monochrome:
            from matplotlib.ticker import FuncFormatter
            fig.colorbar(artist, ax=ax, label=self.scale.value + " " + intensity_label,
                         format=FuncFormatter(lambda value, _pos: format_intensity(value)))
        ax.set(xlabel="qx (1/nm)", ylabel="qy (1/nm)", aspect="equal", title=meta["spec"]["source"]["name"])
        return self.finish_plot_png(fig, index_args=index_args)

    def finish_plot_png(self, fig, index_args=None):
        background, foreground = ("black", "white") if self.export_dark_theme.value else ("white", "black")
        fig.set_facecolor(background)
        for axes in fig.axes:
            axes.set_facecolor(background)
            axes.tick_params(axis="both", which="both", colors=foreground)
            for spine in axes.spines.values():
                spine.set_edgecolor(foreground)
            for text in (axes.title, axes.xaxis.label, axes.yaxis.label,
                         axes.xaxis.offsetText, axes.yaxis.offsetText):
                text.set_color(foreground)
        if self.export_hide_labels.value:
            for axes in fig.axes:
                axes.set(title="", xlabel="", ylabel="")
                for minor in (False, True):
                    axes.set_xticks([], minor=minor)
                    axes.set_yticks([], minor=minor)
                axes.xaxis.offsetText.set_visible(False)
                axes.yaxis.offsetText.set_visible(False)
        if index_args is not None:
            draw_index_labels(*index_args)
        out = io.BytesIO()
        fig.savefig(out, format="png", facecolor=background, transparent=False)
        return out.getvalue()
