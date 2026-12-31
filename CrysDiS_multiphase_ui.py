"""Editors for vertical specimens and selected-area observations."""
import asyncio
import copy
from dataclasses import asdict
from pathlib import Path
import tempfile

import numpy as np
from nicegui import ui

import CrysDiS_abtem_backend as b
import CrysDiS_observation as obs
from CrysDiS_stack import grain


def panel_grains(workspace, ids):
    from CrysDiS import orientation_frame
    result = []
    for key in ids:
        state = workspace.simulator.panel_state_by_id(key)
        if state is None:
            raise ValueError(f"Panel {key} no longer exists.")
        source = workspace.make_source(workspace.simulator.library.get(state.crystal_name))
        result.append(grain(copy.deepcopy(source), orientation_frame(state.view_vector, state.roll),
                            f"P{key}: {state.crystal_name}"))
    return result


def rotate(grains, axis, degrees):
    from scipy.spatial.transform import Rotation
    matrix = Rotation.from_euler(axis, degrees, degrees=True).as_matrix()
    for g in grains:
        g["frame"] = (np.asarray(g["frame"]) @ matrix.T).tolist()


def _field(item, key, label, numeric=True):
    constructor = ui.number if numeric else ui.input
    widget = constructor(label, value=item[key], on_change=lambda e: item.update({key: e.value}))
    if numeric:
        widget.props("step=any")
    return widget.props("dense outlined").classes("w-full min-w-0")


def _tool(icon, tip, click):
    return ui.button(icon=icon, on_click=click).props(f'flat dense round aria-label="{tip}"').tooltip(tip)


def _dialog(title):
    # The controls that launch these editors are rebuilt on Apply.
    with ui.context.client.content:
        dialog = ui.dialog()
    with dialog, ui.card().classes("w-full gap-3").style("max-width:min(1000px,96vw)"):
        with ui.row().classes("w-full items-center"):
            ui.label(title).classes("text-lg font-semibold")
            ui.space()
            _tool("close", "Cancel", dialog.close)
        body = ui.column().classes("w-full gap-2 flex-nowrap").style("overflow:auto;max-height:68vh")
        footer = ui.row().classes("w-full justify-end items-center")
    dialog.on("hide", lambda: dialog.delete())
    return dialog, body, footer


def stack_dialog(ws, panel_ids=None):
    from CrysDiS_abtem import direction
    if ws.job or ws.exporting:
        ui.notify("Wait for the active calculation or export.", type="warning")
        return
    values = ws.values
    stack = copy.deepcopy(values.get("stack"))
    if panel_ids or not stack:
        try:
            if panel_ids:
                grains = panel_grains(ws, panel_ids)
            else:
                spec = ws.spec()
                grains = [grain(spec.source, b.orientation_matrix(spec.source["cell_angstrom"], spec.zone,
                                spec.horizontal, spec.roll_deg), spec.source["name"])]
            layers = [dict(grain=i, nm=values["thickness_nm"]/len(grains)) for i in range(len(grains))]
            stack = dict(grains=grains, layers=layers, locked=bool(panel_ids))
        except Exception as exc:
            ui.notify(str(exc), type="negative")
            return
    grains, layers = stack["grains"], stack["layers"]
    stack.setdefault("locked", True)
    stack.pop("plan", None)
    dialog, body, footer = _dialog("Vertical stack")
    draft = {}
    initial = {}
    layer_rows = None

    def apply_frames():
        pending = []
        for g in grains:
            fields = draft[id(g)]
            if fields != initial[id(g)]:
                pending.append((g, b.orientation_matrix(np.array(g["source"]["cell_angstrom"]),
                                direction(fields["zone"]), direction(fields["horizontal"], optional=True),
                                fields["roll"]).tolist()))
        for g, frame in pending:
            g["frame"] = frame
            draft.pop(id(g))

    def append(items):
        for g in items:
            layers.append(dict(grain=len(grains), nm=10.))
            grains.append(g)
        draw()

    def remove_grain(i):
        if len(grains) == 1 or any(l["grain"] == i for l in layers):
            ui.notify("Reassign or remove this grain's layers first.", type="warning")
            return
        grains.pop(i)
        for layer in layers:
            if layer["grain"] > i:
                layer["grain"] -= 1
        draw()

    def move_layer(i, j):
        if i != j and 0 <= i < len(layers) and 0 <= j < len(layers):
            layers.insert(j, layers.pop(i))
            draw_layers()

    def add_layer():
        layers.append(dict(grain=0, nm=10.))
        draw_layers()

    def remove_layer(i):
        if len(layers) > 1:
            layers.pop(i)
            draw_layers()

    def rotate_all():
        if angle.value is not None:
            try:
                apply_frames()
            except (TypeError, ValueError) as e:
                ui.notify(str(e), type="negative")
                return
            rotate(grains, axis.value, angle.value)
            draft.clear()
            draw()

    def change_lock(e):
        try:
            apply_frames()
        except (TypeError, ValueError) as exc:
            ui.notify(str(exc), type="negative")
            draw()
            return
        stack["locked"] = e.value
        draw()

    def grain_row(i, g):
        cell = np.asarray(g["source"]["cell_angstrom"])
        with ui.row().classes("w-full items-center gap-2"):
            ui.label(f"G{i+1}   {g['label']}").classes("font-medium")
            ui.space()
            _tool("delete_outline", "Remove unused grain", lambda: remove_grain(i))
        frame = np.asarray(g["frame"])
        # Keep imported frames lossless until a direction is explicitly edited.
        def uvw(col):
            v = frame[:, col] @ np.linalg.inv(cell)
            v[abs(v) < 1e-12] = 0.
            return ",".join(f"{a:.9g}" for a in v / np.max(abs(v)))
        if id(g) not in draft:
            draft[id(g)] = dict(zone=uvw(2), horizontal=uvw(0), roll=0.)
            initial[id(g)] = draft[id(g)].copy()
        inputs = draft[id(g)]
        with ui.element("div").classes("w-full grid gap-2 grid-cols-2 md:grid-cols-6"):
            for key, label, tip in (
                ("zone", "Beam [uvw]", "Crystal direction along the beam (lab +Z)."),
                ("horizontal", "X [uvw]", "Crystal direction projected onto the detector to define +X before roll."),
                ("roll", "Extra roll (deg)", "Rotate this grain about the beam after setting X."),
            ):
                widget = _field(inputs, key, label, key == "roll")
                widget.tooltip(tip)
                widget.set_enabled(not stack["locked"])
            for n, label in enumerate("XYZ"):
                shift = ui.number(f"Shift {label} (\u00c5)", value=g["shift"][n],
                    on_change=lambda e, k=n: g["shift"].__setitem__(k, e.value)).props("dense outlined step=any").classes("w-full min-w-0")
                shift.tooltip(f"Translate this grain along lab {label} in every layer that uses it. Layer boundaries stay fixed.")

    def layer_row(i, layer):
        with ui.row().classes("w-full items-center gap-2"):
            handle = ui.button(icon="drag_indicator").props('flat round dense size=sm aria-label="Reorder layer"')
            handle.classes("combo-source-drag").tooltip("Drag to change the layer order")
            handle.set_enabled(len(layers) > 1)
            ui.label(str(i+1)).classes("text-sm")
            ui.select({j:f"G{j+1}: {g['label']}" for j,g in enumerate(grains)}, value=layer["grain"],
                      label="Grain", on_change=lambda e: layer.update(grain=e.value)).props("dense outlined").classes("flex-1 min-w-32")
            ui.number("Thickness (nm)", value=layer["nm"], on_change=lambda e: layer.update(nm=e.value)).props("outlined dense step=any").classes("w-36")
            ui.number("Max slice (\u00c5)", value=layer.get("slice"),
                      on_change=lambda e: layer.pop("slice", None) if e.value is None else layer.update(slice=e.value)
                      ).props("outlined dense step=any clearable").classes("w-36").tooltip(
                          "Equal slices fit this layer without exceeding this value. Blank uses Calculation > Slice thickness.")
            _tool("arrow_upward", "Move toward entrance", lambda: move_layer(i, i-1)).set_enabled(i > 0)
            _tool("arrow_downward", "Move toward exit", lambda: move_layer(i, i+1)).set_enabled(i+1 < len(layers))
            _tool("delete_outline", "Remove layer", lambda: remove_layer(i)).set_enabled(len(layers)>1)

    def draw_layers():
        layer_rows.clear()
        with layer_rows:
            for i, layer in enumerate(layers):
                layer_row(i, layer)

    def draw():
        nonlocal layer_rows
        body.clear()
        with body:
            with ui.row().classes("w-full items-center gap-2"):
                names = list(ws.simulator.library.options())
                crystal = ui.select(names, label="Crystal", value=names[0], with_input=True).props("outlined dense").classes("w-48")
                def add_crystal():
                    if crystal.value:
                        source = ws.make_source(ws.simulator.library.get(crystal.value))
                        append([grain(source, np.eye(3), crystal.value)])
                ui.button("Add grain", icon="add", on_click=add_crystal).props("outline dense")
                options = {s.panel_id:f"P{s.panel_id}: {s.crystal_name}" for s in ws.simulator.panel_states}
                panels = ui.select(options, label="Kinematic panels", multiple=True, value=[]).props("dense outlined").classes("grow min-w-44")
                ui.button("Import", icon="input", on_click=lambda: append(panel_grains(ws, panels.value))).props("outline dense").tooltip("Snapshot the synced panel orientations")
            ui.checkbox("Lock orientation relationship", value=stack["locked"], on_change=change_lock).tooltip(
                "Lock individual rotations. Grain shifts and Rotate all remain available.")
            for i,g in enumerate(grains):
                grain_row(i, g)
            ui.separator()
            with ui.row().classes("w-full items-center"):
                ui.label("Layers: entrance to exit").classes("font-semibold")
                ui.space()
                ui.button("Add layer", icon="add", on_click=add_layer).props("dense outline")
            layer_rows = ui.column().classes("w-full gap-2")
            sortable = layer_rows.make_sortable(
                options={"forceFallback": True, "fallbackTolerance": 4,
                         "chosenClass": "combo-source-chosen", "fallbackClass": "combo-source-ghost"},
                handle=".combo-source-drag", on_end=lambda e: move_layer(e.old_index, e.new_index))
            sortable.move(body)
            draw_layers()

    def commit():
        try:
            if ws.job or ws.exporting:
                raise ValueError("Calculation or export in progress.")
            updated = copy.deepcopy(stack)
            for g, saved in zip(grains, updated["grains"]):
                fields = draft[id(g)]
                if fields != initial[id(g)]:
                    saved["frame"] = b.orientation_matrix(np.array(g["source"]["cell_angstrom"]),
                        direction(fields["zone"]), direction(fields["horizontal"], optional=True), fields["roll"]).tolist()
            data = dict(ws.values, source=grains[0]["source"], stack=updated, method="multislice", experiment="single",
                        thickness_nm=sum(l["nm"] for l in layers), configuration_indices=None, repeat_plan=None,
                        repeat_x=1, repeat_y=1, zone=[0.,0.,1.], roll_deg=0., horizontal=None)
            if ws.values.get("stack") and not panel_ids:
                for key in ("repeat_x", "repeat_y"):
                    data[key] = min(ws.values[key], b.MAX_MANUAL_REPEATS)
            if isinstance(data["element_sigmas"], str):
                import json
                data["element_sigmas"] = json.loads(data["element_sigmas"] or "{}")
            ws.values = asdict(b.SimulationSpec.from_dict(data))
            ws.build_controls()
            ws.mark_stale()
            dialog.close()
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    with footer:
        axis = ui.select(["x", "y", "z"], value="y", label="Lab axis").props("outlined dense").classes("w-24")
        axis.tooltip("X and Y are detector axes. Z is the beam axis.")
        angle = ui.number("Tilt (deg)", value=0., step=.1).props("outlined dense").classes("w-28")
        angle.tooltip("Rotation added with each click, in degrees about the selected lab axis.")
        ui.button("Rotate all", on_click=rotate_all, icon="rotate_right").props("outline dense").tooltip(
            "Rotate all grain orientations together. Layer boundaries and shifts stay fixed.")
        ui.space()
        ui.button("Apply stack", on_click=commit, icon="done").props("dense")
    draw()
    dialog.open()


def area_dialog(ws):
    areas = copy.deepcopy(ws.values["apertures"])
    dialog, body, footer = _dialog("Selected areas")
    def add():
        areas.append(dict(name=f"Area {len(areas)+1}", shape="circle", x=0., y=0., width=1., height=1., edge=0.))
        draw()
    def remove(i):
        areas.pop(i)
        draw()
    def row(i, a):
        with ui.row().classes("items-center w-full"):
            _field(a, "name", "Name", False).classes("flex-1")
            def shape(e):
                a["shape"] = e.value
                draw()
            ui.select({"circle":"Circle", "rectangle":"Rectangle"}, value=a["shape"], label="Shape",
                      on_change=shape).props("outlined dense").classes("w-40")
            _tool("delete_outline", "Remove area", lambda: remove(i))
        with ui.element("div").classes("w-full grid grid-cols-2 md:grid-cols-5 gap-2"):
            _field(a, "x", "Center X (nm)").tooltip("From the center of the specimen")
            _field(a, "y", "Center Y (nm)").tooltip("From the center of the specimen")
            _field(a, "width", "Diameter (nm)" if a["shape"] == "circle" else "Width (nm)")
            if a["shape"] == "rectangle":
                _field(a, "height", "Height (nm)")
            _field(a, "edge", "Taper (nm)").tooltip(
                "Width of the soft edge inside the aperture. Zero is sharp. A wider taper reduces rings but broadens spots.")
    def draw():
        body.clear()
        with body:
            if not areas:
                ui.label("Full field")
            for i,a in enumerate(areas):
                row(i,a)
    def commit():
        try:
            obs.validate_settings(b.SimulationSpec(apertures=areas))
            ws.values["apertures"] = areas
            if not areas:
                ws.values["padding"] = "native"
            ws.mark_stale()
            ws.build_controls()
            dialog.close()
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
    with footer:
        ui.button("Add area", icon="add", on_click=add).props("dense outline")
        ui.button("Apply", icon="done", on_click=commit).props("dense")
    draw()
    dialog.open()


def replay_dialog(ws):
    if not ws.result or not ws.result[0].get("waves"):
        ui.notify("Open a result containing an exit-wave manifest.", type="warning")
        return
    original = ws.result
    count = len(original[0]["waves"])
    dialog, body, footer = _dialog("Reprocess saved waves")
    folder = tempfile.TemporaryDirectory(prefix="crysdis-replay-")
    dialog.on("hide", folder.cleanup)
    files = {}
    async def upload(e):
        if not e.file.name.endswith(".saed-wave.zip") or Path(e.file.name).name != e.file.name or len(files) >= count:
            ui.notify("Expected one .saed-wave.zip per configuration.", type="warning")
            return
        path = Path(folder.name) / e.file.name
        await e.file.save(path)
        files[path.name] = path
        status.set_text(f"{len(files)} / {count} waves")
    async def replay():
        if ws.job or ws.exporting or ws.result is not original:
            ui.notify("The active result changed or is busy.", type="warning")
            return
        ws.exporting = True
        button.disable()
        try:
            s = ws.spec()
            meta, arrays = await asyncio.to_thread(obs.reprocess, original, files, s.apertures, s.padding,
                s.max_angle_mrad, s.detector_grid_target, s.memory_mb, s.max_grid_points)
            ws.values = copy.deepcopy(meta["spec"])
            ws.build_controls()
            ws.accept_result(meta, arrays, reset_view=True)
            ws.status.set_text(f"Reprocessed {count} saved waves without propagation")
            dialog.close()
        except Exception as exc:
            ui.notify(str(exc), type="negative")
        finally:
            ws.exporting = False
            button.enable()
    with body:
        ui.label("Original specimen and propagation settings").classes("font-semibold")
        ui.label(f"{len(ws.values['apertures']) or 1} field(s) | {ws.values['padding']} FFT | {ws.values['max_angle_mrad']} mrad")
        status = ui.label(f"0 / {count} waves")
        ui.upload(multiple=True, auto_upload=True, on_upload=upload, max_files=count,
                  max_file_size=math_wave_size(original[0])).props('accept=".zip"').classes("w-full")
    with footer:
        button = ui.button("Reprocess", icon="refresh", on_click=replay)
    dialog.open()


def math_wave_size(meta):
    import math
    return 4096 + 16 * math.prod(meta["preflight"]["grid"])


def _comparison_preview(axes, pattern, signed):
    # Preserve narrow peaks in the browser preview. Analysis uses the original pixels.
    step = max(1, int(np.ceil(max(pattern.shape)/600)))
    if step == 1:
        return axes, pattern.T
    def blocks(op):
        return op.reduceat(op.reduceat(pattern, np.arange(0, len(axes[0]), step), axis=0),
                           np.arange(0, len(axes[1]), step), axis=1)
    values = blocks(np.fmax)
    if signed:
        low = blocks(np.fmin)
        values = np.where(-low > values, low, values)
    edges = [np.r_[a[::step] - (a[1]-a[0])/2, a[-1] + (a[1]-a[0])/2] for a in axes]
    return edges, values.T


def compare_dialog(ws):
    from CrysDiS_abtem import project_import_limit_bytes
    from plotly.subplots import make_subplots
    import plotly.graph_objects as go

    dialog, body, footer = _dialog("Compare diffraction patterns")
    refs = []

    def extract(result, index):
        meta, arrays = result
        if f"pixels_{index}" not in arrays:
            raise ValueError("Select a multislice result with detector pixels.")
        axes = [arrays[f"q{k}_{index}"] for k in ("x", "y")]
        return axes, arrays[f"pixels_{index}"], meta["spec"]["voltage_kv"]

    def remove(ref):
        refs.remove(ref)
        ref["row"].delete()
        output.clear()

    async def upload(e):
        try:
            limit = project_import_limit_bytes()
            if e.file.size() > limit or len(refs) >= 4:
                raise ValueError("Up to four references within the project import limit.")
            _, result = await asyncio.to_thread(b.read_project, await e.file.read(), max_bytes=limit)
            if not result:
                raise ValueError("No saved diffraction data.")
            frames = result[0]["frames"]
            ref = dict(name=e.file.name, weight=1., data=[extract(result, i) for i in range(len(frames))])
            with inputs, ui.row().classes("w-full items-center gap-2") as ref["row"]:
                ui.label(ref["name"]).classes("flex-1 break-all")
                choices = {i:f"{i+1}: {f.get('area', str(round(f['thickness_nm'],4))+' nm')}" for i,f in enumerate(frames)}
                ref["frame"] = ui.select(choices, value=0, label="Frame").props("outlined dense").classes("w-44")
                ui.number("Weight", value=1., min=0., step=.1, on_change=lambda e: ref.update(weight=e.value)).props("dense outlined").classes("w-24")
                _tool("close", "Remove reference", lambda: remove(ref))
            refs.append(ref)
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    async def compare():
        button.disable()
        try:
            target = extract(ws.result, ws.frame) if ws.result and use.value else None
            data = [r["data"][r["frame"].value] for r in refs]
            axes, aligned, mixed, residual, rows = await asyncio.to_thread(obs.compare, target, data,
                [r["weight"] for r in refs], threshold.value)
            plots = [(f"Reference {i+1}", a) for i,a in enumerate(aligned)] + [("Weighted intensity", mixed)]
            if target:
                plots.extend([("Current frame", target[1]), ("Current minus weighted", residual)])
            height = (len(plots)+1)//2
            fig = make_subplots(rows=height, cols=2, subplot_titles=[p[0] for p in plots],
                                horizontal_spacing=.06, vertical_spacing=.1)
            peak = max(float(np.nanmax(a)) for name, a in plots if a is not residual)
            for i, (name, a) in enumerate(plots):
                signed = a is residual
                (x, y), values = _comparison_preview(axes, a, signed)
                bound = max(1e-15, float(np.nanmax(abs(a)))) if signed else 0.
                fig.add_trace(go.Heatmap(x=x.tolist(), y=y.tolist(),
                    z=(values if signed else np.log10(np.maximum(values, 1e-16))).tolist(),
                    colorscale="RdBu_r" if signed else "Magma", showscale=False,
                    zmin=-bound if signed else np.log10(max(peak,1e-16))-6,
                    zmax=bound if signed else np.log10(max(peak,1e-16)),
                    customdata=values.tolist(), hovertemplate="qx %{x:.4g} | qy %{y:.4g}<br>%{customdata:.5g}<extra></extra>"),
                    row=i//2+1, col=i%2+1)
            fig.update_xaxes(matches="x", title_text="qx (1/nm)", constrain="domain")
            fig.update_yaxes(matches="y", title_text="qy (1/nm)", constrain="domain")
            fig.update_xaxes(matches=None, row=1, col=1)
            fig.update_yaxes(matches=None, scaleanchor="x", scaleratio=1, row=1, col=1)
            fig.update_layout(template="plotly_dark" if ws.simulator.theme.dark else "plotly_white",
                              margin=dict(l=55,r=20,b=45,t=40), height=height*365)
            output.clear()
            with output:
                ui.label("Common log scale (6 decades). Residual: red positive, blue negative.").classes("text-sm")
                if max(mixed.shape) > 600:
                    ui.label("Preview shows the strongest pixel per block. Candidate analysis uses the full grid.").classes("text-sm")
                if any(any(not np.array_equal(x,y) for x,y in zip(a, axes)) for a,_,_ in data):
                    ui.label("Different grids: area-weighted rebinning. Check peak positions and aperture broadening before interpreting differences.").classes("text-warning")
                ui.plotly(ws.plot_data(fig)).classes("w-full").style(f"height:{height*365}px")
                if target:
                    ui.label("Candidate maxima within common coverage; matches within one pixel are hypotheses.").classes("text-sm")
                    ui.table(columns=[dict(name=k,label=v,field=k) for k,v in (("qx","qx (1/nm)"), ("qy","qy (1/nm)"),
                        ("excess","Excess intensity"), ("match","Candidate"))], rows=rows, pagination=8).classes("w-full")
            ui.run_javascript(f'document.getElementById("c{output.id}")?.scrollIntoView({{block:"start"}})')
        except Exception as exc:
            ui.notify(str(exc), type="negative")
        finally:
            button.enable()

    with body:
        with ui.row().classes("items-center w-full"):
            use = ui.checkbox("Compare with current frame", value=bool(ws.result)).set_enabled(bool(ws.result))
            threshold = ui.number("Minimum excess", value=1e-7, min=0., format="%.9f").props("dense outlined step=any")
        ui.upload(label="Reference results (.saed.zip)", multiple=True, auto_upload=True, on_upload=upload,
                  max_file_size=project_import_limit_bytes()).props('accept=".zip"').classes("w-full")
        inputs = ui.column().classes("w-full gap-1")
        output = ui.column().classes("w-full")
    with footer:
        button = ui.button("Compare", icon="difference", on_click=compare)
    dialog.open()
