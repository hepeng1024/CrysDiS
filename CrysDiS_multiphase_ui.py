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
from CrysDiS_stack import grain, matched_control
import CrysDiS_numerics as numerics


LAYER_COLORS = ("#10B7A5", "#D66BC5", "#EB9434", "#5495DB", "#AF80DA", "#CC5975", "#88B443")


# Plotly's native wheel zoom temporarily transforms the scatter SVG separately
# from the slice shapes. Relayout all linked axes together, once per frame.
INTERFACE_WHEEL = r"""
(event, component) => {
    const plot = component.$el;
    const pane = Array.from(plot.querySelectorAll('.nsewdrag')).indexOf(event.target);
    if (pane < 0 || !event.deltaY || !plot._fullLayout) return;
    event.preventDefault();
    event.stopPropagation();
    const rect = event.target.getBoundingClientRect();
    const x = (event.clientX - rect.left) / rect.width;
    const y = (rect.bottom - event.clientY) / rect.height;
    const delta = event.deltaMode === 0 ? event.deltaY : 20 * Math.sign(event.deltaY);
    const factor = Math.exp(Math.max(-20, Math.min(20, delta)) / 200);
    if (!plot.saedWheelRanges) {
        plot.saedWheelRanges = {};
        const revision = plot._fullLayout.uirevision;
        requestAnimationFrame(() => {
            const ranges = plot.saedWheelRanges;
            delete plot.saedWheelRanges;
            if (plot.isConnected && plot._fullLayout?.uirevision === revision)
                component.run_plot_method('relayout', ranges);
        });
    }
    const ranges = plot.saedWheelRanges;
    function zoom(axis, fraction) {
        const key = axis + '.range';
        const [a, b] = ranges[key] ?? plot._fullLayout[axis].range;
        const center = a + (b - a) * fraction;
        ranges[key] = [a, b].map(value => center + (value - center) * factor);
    }
    // XY and XZ share X; XZ and YZ share Z. Keep the other axes centered.
    zoom('xaxis', pane === 2 ? .5 : x);
    zoom('yaxis', pane === 0 ? y : .5);
    zoom('xaxis2', pane === 2 ? .5 : x);
    zoom('yaxis2', pane === 0 ? .5 : y);
    zoom('xaxis3', pane === 2 ? x : .5);
    zoom('yaxis3', pane === 0 ? .5 : y);
}
"""


def _phase_source(workspace, name, state=None):
    """Snapshot the same site palette used in the kinematic crystal view."""
    from CrysDiS import display_element_colors, dynamical_source
    sim = workspace.simulator
    definition = sim.library.get(name)
    settings = getattr(state, "display_settings", None) if state else getattr(sim, "global_display_settings", None)
    if settings is None:
        return workspace.make_source(definition)
    overrides = sim.element_colors_for_state(state) if state else sim.element_colors
    colors = display_element_colors(sim.model_for(name), settings, overrides)
    return dynamical_source(definition, colors)


def panel_grains(workspace, ids):
    from CrysDiS import orientation_frame
    result = []
    for key in ids:
        state = workspace.simulator.panel_state_by_id(key)
        if state is None:
            raise ValueError(f"Panel {key} no longer exists.")
        source = _phase_source(workspace, state.crystal_name, state)
        result.append(grain(copy.deepcopy(source), orientation_frame(state.view_vector, state.roll),
                            f"P{key}: {state.crystal_name}"))
    return result


def _layer_grain(stack, layer):
    """Detach a shared grain from an older stack only when its geometry is edited."""
    i = layer["grain"]
    grains = stack["grains"]
    if any(other is not layer and other["grain"] == i for other in stack["layers"]):
        layer["grain"] = len(grains)
        grains.append(copy.deepcopy(grains[i]))
        if "match" in stack:
            stack["match"].append(stack["match"][i].copy())
    return grains[layer["grain"]]


def _directions(cell, frame):
    # The stored frame is Cartesian. Display direct-lattice indices, also for non-cubic cells.
    vectors = np.asarray(frame).T @ np.linalg.inv(cell)
    vectors /= np.max(abs(vectors), axis=1, keepdims=True)
    vectors[abs(vectors) < 1e-12] = 0
    return {key: ",".join(f"{v:.9g}" for v in vec) for key, vec in zip(("x", "y", "zone"), vectors)}


def _edited_frame(cell, fields):
    from CrysDiS_abtem import direction
    axis = fields["axis"]
    frame = b.orientation_matrix(cell, direction(fields["zone"]), direction(fields[axis], optional=True))
    if axis == "y":
        # The supplied reference is +Y instead of +X; X = Y cross Z.
        frame = np.column_stack((-frame[:, 1], frame[:, 0], frame[:, 2]))
    return frame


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


def control_dialog(ws, spec, editor):
    """Create a control from the checked draft without applying it on Cancel."""
    stack = spec.stack
    if not stack or len(stack["layers"]) < 2 or ws.job or ws.exporting:
        return
    layers = stack["layers"]
    labels = {i: f"L{i+1}: {stack['grains'][layer['grain']]['source']['name']}"
              for i, layer in enumerate(layers)}
    depths = [numerics.depth_for(layer["nm"], layer.get("slice", spec.slice_angstrom),
                                 layer.get("mode", spec.slice_mode))/10 for layer in layers]
    dialog, body, footer = _dialog("Create matched control")
    body.parent_slot.parent.style("max-width:min(500px,96vw)")
    with body:
        layer = ui.select(labels, value=0, label="Layer").props("outlined dense").classes("w-full")
        measurement = ui.label().classes("text-sm")
        def describe():
            measurement.set_text(f"Measurement depths: {depths[layer.value]:.8g} nm and {sum(depths):.8g} nm")
        layer.on_value_change(describe)
        describe()
        ui.label("Continuous single phase with the stack's deformation and XY grid. "
                 "The first exit is inside the crystal, not a free surface.").classes("text-sm")
        if spec.wave_storage != "off":
            ui.label("Both exit waves will be saved per configuration.").classes("text-sm")

    async def create():
        if ws.job or ws.exporting:
            return
        ws.exporting = True
        button.props("loading")
        layer.disable()
        try:
            prepared = [ws.result[0] if ws.result else None, ws.preview_meta]
            # Reuse this match when returning to the stack, even after a new result
            # has displaced the original stack preview or an automatic grid search.
            parent = await asyncio.to_thread(b.frozen_job_spec, spec, prepared)
            control = matched_control(parent, layer.value)
            if not dialog.value or not editor.value:
                return
            ws.control_parent = asdict(parent)
            ws.values = asdict(control)
            ws.build_controls()
            ws.mark_stale()
            ws.sections["Experiment"].set_value(True)
            dialog.close()
            editor.close()
        except Exception as exc:
            ui.notify(str(exc), type="negative")
        finally:
            ws.exporting = False
            if dialog.value:
                button.props(remove="loading")
                layer.enable()
    with footer:
        ui.button("Cancel", on_click=dialog.close).props("flat")
        button = ui.button("Create control", icon="science", on_click=create)
    dialog.open()


def interface_figure(spec, inspection, junction, margin, colors, boundaries, periodic, dark, narrow=False):
    """Linked beam and side views of one lateral repeat, with minimum-image contacts."""
    from plotly.subplots import make_subplots
    import plotly.graph_objects as go
    from CrysDiS import color_for_element, normalized_hex_color
    details, parts = inspection["details"], inspection["layers"]
    zcuts = np.cumsum([r["actual_nm"] * 10 for r in details["layer_reports"]])
    z = zcuts[junction] if len(parts) > 1 else zcuts[0]/2
    pair = details["contacts"][junction] if len(parts) > 1 else None
    xy = details["stack_plan"]["cell"][:2]
    sites = b.preview_source({"stack": spec.stack})["sites"] if colors == "element" else None
    # The empty quadrant holds the live NiceGUI controls, outside the plot traces.
    rows, cols = (3, 1) if narrow else (2, 2)
    fig = make_subplots(rows=rows, cols=cols, specs=None if narrow else [[{}, {}], [{}, None]],
                        subplot_titles=["Beam XY", "Side XZ", "Side YZ"],
                        horizontal_spacing=.13, vertical_spacing=.10 if narrow else .16)
    views = [(0, 1), (0, 2), (1, 2)]
    positions = []
    for k in range(junction, min(junction+2, len(parts))):
        part = parts[k]
        mask = abs(part.positions[:, 2]-z) <= margin
        indices = np.flatnonzero(mask)
        flagged = set()
        if pair:
            first = k == junction
            flagged = set(pair["warnings_a" if first else "warnings_b"])
            focus = [pair["left" if first else "right"], *flagged]
            indices = np.unique(np.r_[indices[::max(1, (len(indices)+1499)//1500)], focus])
        else:
            indices = indices[::max(1, (len(indices)+1499)//1500)]
        layer = spec.stack["layers"][k]
        layer_color = normalized_hex_color(layer.get("color")) or LAYER_COLORS[k % len(LAYER_COLORS)]
        for idx in indices:
            point = part.positions[idx].copy()
            point[:2] %= xy
            symbol = part[idx].symbol
            color = layer_color
            if sites is not None:
                site = sites[part.arrays["source_index"][idx]]
                color = normalized_hex_color(site.get("color")) or color_for_element(symbol)
            shifts = [[0,0]]
            if periodic:
                shifts = [[a,b] for a in (-xy[0],0,xy[0]) for b in (-xy[1],0,xy[1])
                          if all(-min(margin, l/2) <= p+d <= l+min(margin, l/2)
                                 for p,d,l in zip(point,(a,b),xy))]
            for dx,dy in shifts:
                x,y,h = point + [dx,dy,0]
                positions.append(([x,y,h], color, "#ff3759" if idx in flagged else "#687889",
                                  13 if idx in flagged else 9, .35 if dx or dy else .93,
                                  f"L{k+1} {symbol}<br>"
                                  f"({x:.3f}, {y:.3f}, {h:.3f}) \u00c5"))
    if positions:
        coords, fill, edge, size, opacity, text = zip(*positions)
        points = np.asarray(coords)
    lo, hi = max(0, z-margin), min(zcuts[-1], z+margin)
    cuts = np.cumsum(details["numerics"]["sizes"])
    cuts = cuts[(cuts > lo) & (cuts < hi)]
    for index, (u, v) in enumerate(views):
        row, col = index // cols + 1, index % cols + 1
        # Plotly paints the last marker on top. Screen right/down corresponds
        # to looking along +Z for XY, -Y for XZ, and +X for YZ.
        if positions:
            depth = 3 - u - v
            order = np.argsort(points[:, depth] if depth == 1 else -points[:, depth], kind="stable")
            markers = dict(color=[fill[j] for j in order], size=[size[j] for j in order],
                           opacity=[opacity[j] for j in order],
                           line=dict(width=1.4, color=[edge[j] for j in order]))
        if v == 2:
            if boundaries:
                for h in cuts[::max(1, (len(cuts)+119)//120)]:
                    fig.add_shape(type="line", x0=0, x1=xy[u], y0=h, y1=h, row=row, col=col,
                                  line=dict(width=1, color="#8694a6", dash="dot"), layer="below")
            if len(parts) > 1:
                fig.add_shape(type="line", x0=0, x1=xy[u], y0=z, y1=z, row=row, col=col,
                              line=dict(width=2, color="#d99a35"), layer="below")
        fig.add_shape(type="rect", x0=0, x1=xy[u], y0=0 if v == 1 else lo,
                      y1=xy[1] if v == 1 else hi, row=row, col=col, layer="below",
                      line=dict(color="#8196a4", width=1))
        if positions:
            fig.add_trace(go.Scatter(x=points[order,u].tolist(), y=points[order,v].tolist(), mode="markers",
                marker=markers, text=[text[j] for j in order], hovertemplate="%{text}<extra></extra>"), row=row, col=col)
        if pair:
            start, end = pair["start"], pair["end"]
            fig.add_trace(go.Scatter(x=[start[u],end[u]], y=[start[v],end[v]], mode="lines+markers",
                line=dict(color="#ff3759" if pair["count"] else "#45be8e",width=2),
                marker=dict(symbol="circle-open",size=15,line=dict(width=2)),
                hovertemplate=f"{pair['distance']:.4g} \u00c5<extra></extra>"), row=row, col=col)
        fig.update_xaxes(title_text="XY"[u]+" (\u00c5)", row=row, col=col, matches="x" if index==1 else None)
        fig.update_yaxes(title_text="XYZ"[v]+" (\u00c5)", row=row, col=col,
                         autorange="reversed", matches="y2" if index==2 else None)
    fig.update_layout(yaxis_scaleanchor="x", yaxis2_scaleanchor="x", xaxis3_scaleanchor="y",
                      template="plotly_dark" if dark else "plotly_white", showlegend=False,
                      margin=dict(l=48,r=18,t=56,b=45), dragmode="pan", hovermode="closest",
                      uirevision=str((junction,xy,z,margin,periodic)), paper_bgcolor="rgba(0,0,0,0)")
    return {**fig.to_plotly_json(), "config":dict(displaylogo=False, responsive=True, scrollZoom=False)}


def inspect_stack(spec, junction, margin, colors, boundaries, periodic, dark, narrow=False):
    from CrysDiS_stack import plan_stack
    result = {}
    try:
        plan_stack(spec, b.compute_resources(spec), False, inspector=result)
        result["plot"] = interface_figure(spec, result, junction, margin, colors, boundaries, periodic, dark, narrow)
    except Exception as exc:
        result["error"] = str(exc)
    result.pop("layers", None)
    return result


def stack_dialog(ws, panel_ids=None):
    from CrysDiS import normalized_hex_color
    if ws.job or ws.exporting:
        ui.notify("Wait for the active calculation or export.", type="warning")
        return
    values = ws.values
    library = ws.simulator.library
    library_names = [name for name in library.options() if name in library.definitions]
    stack = copy.deepcopy(values.get("stack"))
    if panel_ids or not stack:
        try:
            if panel_ids:
                grains = panel_grains(ws, panel_ids)
            else:
                spec = ws.spec()
                source = spec.source
                name = source["name"]
                # A saved specimen may differ from the library entry with the same name.
                if name in library_names and source == ws.make_source(library.get(name)):
                    source = _phase_source(ws, name)
                grains = [grain(source, b.orientation_matrix(source["cell_angstrom"], spec.zone,
                                spec.horizontal, spec.roll_deg), name)]
            layers = [dict(grain=i, nm=values["thickness_nm"]/len(grains)) for i in range(len(grains))]
            stack = dict(grains=grains, layers=layers)
        except Exception as exc:
            ui.notify(str(exc), type="negative")
            return
    grains, layers = stack["grains"], stack["layers"]
    stack.pop("locked", None)
    stack.pop("plan", None)
    stack.setdefault("policy", "balanced")
    stack.setdefault("reference", 0)
    stack.setdefault("contact", 1.5)
    stack.setdefault("radius_factor", 0.)
    for i, layer in enumerate(layers):
        layer["color"] = normalized_hex_color(layer.get("color")) or LAYER_COLORS[i % len(LAYER_COLORS)]
    original_stack = copy.deepcopy(stack) if values.get("stack") and not panel_ids else None

    dialog, columns, footer = _dialog("Vertical stack")
    columns.parent_slot.parent.style("max-width:97vw;height:95dvh;max-height:95dvh;overflow:hidden")
    columns.style("max-height:none").classes("saed-stack-layout")
    with columns:
        body = ui.column().classes("saed-stack-pane gap-2 flex-nowrap")
        inspector = ui.column().classes("saed-stack-pane gap-2 flex-nowrap")
    draft = {}
    expanded = {id(layers[0])}
    shifts = {}
    saved_sources = {g["source"]["name"]: g["source"] for g in grains}
    phases = list(dict.fromkeys([*library_names, *saved_sources]))

    def source_for(name):
        return _phase_source(ws, name) if name in library_names else saved_sources[name]

    def layer_name(i):
        return f"L{i+1}: {grains[layers[i]['grain']]['source']['name']}"

    def update_references():
        reference.set_options(dict(enumerate(b.layer_labels(stack))), value=stack["reference"])

    def editable(layer):
        count = len(grains)
        g = _layer_grain(stack, layer)
        if len(grains) != count:
            update_references()
        return g

    def visible_layers():
        start = junction.value or 0
        return range(start, min(start + 2, len(layers)))

    def show_shifts():
        for row, i in enumerate(visible_layers()):
            g = grains[layers[i]["grain"]]
            row_label, *cells = readouts[row]
            row_label.set_text(f"L{i+1}")
            row_label.style(f"--layer-color:{layers[i]['color']}")
            for value, label in zip(g["shift"], cells):
                label.set_text(f"{value:.8g}" if value is not None else "-")
            for label in readouts[row]:
                label.set_visibility(True)
        if len(layers) == 1:
            for label in readouts[1]:
                label.set_visibility(False)

    def update_targets():
        options = {i: layer_name(i) for i in visible_layers()}
        selected = target.value if target.value in options else next(iter(options))
        target.set_options(options, value=selected)
        show_shifts()

    def set_shift(i, axis, value):
        layer = layers[i]
        if grains[layer["grain"]]["shift"][axis] != value:
            editable(layer)["shift"][axis] = value
            show_shifts()

    def nudge(vertical, sign):
        axis = "XYZ".index(shift_direction.value)
        if vertical != (axis == 2) or target.value not in visible_layers():
            return
        field = shifts[target.value, axis]
        field.set_value(round((field.value or 0.) + sign * .1, 12))

    def enable_arrows():
        for button, vertical in arrows:
            button.set_enabled(vertical == (shift_direction.value == "Z"))

    def move_layer(i, j):
        if i != j and 0 <= i < len(layers) and 0 <= j < len(layers):
            layers.insert(j, layers.pop(i))
            draw_layers()

    def add_layer():
        if not crystal.value:
            return
        if len(grains) >= 100:
            ui.notify("A stack can have at most 100 independent layers.", type="warning")
            return
        source = source_for(crystal.value)
        color = next((c for c in LAYER_COLORS if all(l["color"] != c for l in layers)),
                     LAYER_COLORS[len(layers) % len(LAYER_COLORS)])
        layer = dict(grain=len(grains), nm=10., color=color)
        layers.append(layer)
        grains.append(grain(source, np.eye(3), crystal.value))
        stack.pop("match", None)
        expanded.add(id(layer))
        draw_layers()
        junction.set_value(len(layers)-2)
        target.set_value(len(layers)-1)
        ui.run_javascript(f"getHtmlElement({layer_rows.id})?.lastElementChild?.scrollIntoView({{block:'nearest'}})")

    def remove_layer(i):
        if len(layers) == 1:
            return
        layer = layers.pop(i)
        expanded.discard(id(layer))
        draft.pop(id(layer), None)
        idx = layer["grain"]
        if not any(l["grain"] == idx for l in layers):
            grains.pop(idx)
            stack.pop("match", None)
            ref = stack["reference"]
            stack["reference"] = 0 if ref == idx else ref - int(ref > idx)
            for other in layers:
                if other["grain"] > idx:
                    other["grain"] -= 1
        draw_layers()

    def layer_row(i, layer):
        uid = id(layer)
        g = grains[layer["grain"]]
        if uid not in draft:
            draft[uid] = _directions(g["source"]["cell_angstrom"], g["frame"])
        fields = draft[uid]
        inputs = {}

        def edit_direction(axis, value):
            if fields[axis] == value:
                return
            fields[axis] = value
            fields["axis"] = fields.get("axis", "x") if axis == "zone" else axis
            other = "y" if fields["axis"] == "x" else "x"
            cell = editable(layer)["source"]["cell_angstrom"]
            stack.pop("match", None)
            try:
                fields[other] = _directions(cell, _edited_frame(cell, fields))[other]
            except (TypeError, ValueError):
                # A partially typed direction is validated by the live preview.
                fields[other] = ""
            inputs[other].set_value(fields[other])

        def change_phase(e):
            if not e.value or e.value == grains[layer["grain"]]["source"]["name"]:
                return
            source = source_for(e.value)
            current = editable(layer)
            current.update(grain(source, np.eye(3), e.value, current["shift"]))
            stack.pop("match", None)
            fields.clear()
            fields.update(_directions(source["cell_angstrom"], current["frame"]))
            for axis, widget in inputs.items():
                widget.set_value(fields[axis])
            title.set_text(layer_name(i))
            update_targets()

        def change_color(e):
            color = normalized_hex_color(e.value)
            if color:
                layer["color"] = color
                swatch.style(f"background-color:{color}")
                show_shifts()

        def remember(e):
            if e.value:
                expanded.add(uid)
            else:
                expanded.discard(uid)

        with ui.expansion(value=uid in expanded, on_value_change=remember).props("dense expand-separator").classes("saed-layer w-full") as section:
            with section.add_slot("header"):
                handle = ui.button(icon="drag_indicator").props('flat round dense size=sm aria-label="Reorder layer"')
                handle.classes("combo-source-drag").tooltip("Drag to change the layer order")
                handle.on("click.stop", js_handler="() => {}")
                handle.set_enabled(len(layers) > 1)
                swatch = ui.element("span").classes("saed-layer-swatch").style(f"background-color:{layer['color']}")
                title = ui.label(layer_name(i)).classes("text-base font-medium flex-1 min-w-0 break-words")
                with ui.row().classes("items-center gap-0 flex-nowrap").on("click.stop", js_handler="() => {}"):
                    _tool("arrow_upward", "Move toward entrance", lambda: move_layer(i, i-1)).set_enabled(i > 0)
                    _tool("arrow_downward", "Move toward exit", lambda: move_layer(i, i+1)).set_enabled(i+1 < len(layers))
                    _tool("delete_outline", "Remove layer", lambda: remove_layer(i)).set_enabled(len(layers)>1)
            with ui.element("div").classes("saed-layer-phase w-full grid gap-2 grid-cols-2"):
                ui.select(phases, label="Phase", value=g["source"]["name"], with_input=True,
                          on_change=change_phase).props("dense outlined")
                color = ui.color_input("Color", value=layer["color"], preview=True, on_change=change_color).props("dense outlined")
                color.on("blur", lambda: color.set_value(layer["color"]))
            with ui.element("div").classes("w-full grid gap-2 grid-cols-3"):
                for key, label, tip in (
                    ("zone", "Beam [uvw]", "Crystal direction along the beam (lab +Z)."),
                    ("x", "X [uvw]", "Project this direction onto the detector to define +X and calculate Y."),
                    ("y", "Y [uvw]", "Project this direction onto the detector to define +Y and calculate X."),
                ):
                    widget = ui.input(label, value=fields[key], on_change=lambda e, k=key: edit_direction(k, e.value))
                    inputs[key] = widget.props("dense outlined").tooltip(tip)
                for n, label in enumerate("XYZ"):
                    shift = ui.number(f"Shift {label} (\u00c5)", value=g["shift"][n], step=.1,
                                      on_change=lambda e, k=n: set_shift(i, k, e.value)).props("dense outlined")
                    shifts[i, n] = shift.tooltip(f"Translate this layer along lab {label}. Layer boundaries stay fixed.")
            with ui.element("div").classes("w-full grid gap-2 grid-cols-3"):
                ui.number("Thickness (nm)", value=layer["nm"], on_change=lambda e: layer.update(nm=e.value)).props("outlined dense step=any")
                ui.select({"default":"Global", **numerics.MODES, "fixed":"Fixed slice"}, label="Slicing", value=layer.get("mode","default"),
                          on_change=lambda e: layer.pop("mode", None) if e.value=="default" else layer.update(mode=e.value)
                          ).props("dense outlined")
                ui.number("Slice (\u00c5)", value=layer.get("slice"),
                          on_change=lambda e: layer.pop("slice", None) if e.value is None else layer.update(slice=e.value)
                          ).props("outlined dense step=any clearable").tooltip(
                              "Exact for fixed slices; maximum otherwise. Blank uses the global value.")

    def draw_layers():
        options = {i:f"{i+1} / {i+2}" for i in range(len(layers)-1)} or {0:"Layer 1"}
        junction.set_options(options, value=min(junction.value or 0, max(options)))
        update_targets()
        update_references()
        shifts.clear()
        layer_rows.clear()
        with layer_rows:
            for i, layer in enumerate(layers):
                layer_row(i, layer)

    with body:
        with ui.element("div").classes("w-full grid items-center gap-2").style("grid-template-columns:minmax(0,1fr) auto"):
            crystal = ui.select(phases, label="Crystal", value=phases[0], with_input=True).props("outlined dense").classes("min-w-0")
            ui.button("Add layer", icon="add", on_click=add_layer).props("outline dense")
        ui.label("Layers: entrance to exit").classes("font-semibold")
        layer_rows = ui.column().classes("w-full gap-1")
        sortable = layer_rows.make_sortable(
            options={"forceFallback": True, "fallbackTolerance": 4,
                     "chosenClass": "combo-source-chosen", "fallbackClass": "combo-source-ghost"},
            handle=".combo-source-drag", on_end=lambda e: move_layer(e.old_index, e.new_index))
        sortable.move(body)

    def snapshot(*, for_control=False):
        updated = copy.deepcopy(stack)
        for layer in layers:
            fields = draft[id(layer)]
            if "axis" in fields:
                saved = updated["grains"][layer["grain"]]
                saved["frame"] = _edited_frame(saved["source"]["cell_angstrom"], fields).tolist()
        # An unedited, imported stack can have a frozen common cell, large auto
        # repeats and assigned configurations. Do not discard them on opening.
        if (for_control and updated == original_stack and permit.value == values["allow_transform"]
                and tolerance.value == values["max_transform_percent"]):
            return ws.spec()
        data = dict(ws.values, source=grains[0]["source"], stack=updated, control=None, method="multislice", experiment="single",
                    thickness_nm=sum(l["nm"] for l in layers), configuration_indices=None, repeat_plan=None,
                    numerical_plan=None, allow_transform=permit.value, max_transform_percent=tolerance.value,
                    repeat_x=1, repeat_y=1, zone=[0.,0.,1.], roll_deg=0., horizontal=None)
        if ws.values.get("stack") and not panel_ids:
            for key in ("repeat_x", "repeat_y"):
                data[key] = min(ws.values[key], b.MAX_MANUAL_REPEATS)
        if isinstance(data["element_sigmas"], str):
            import json
            data["element_sigmas"] = json.loads(data["element_sigmas"] or "{}")
        return b.SimulationSpec.from_dict(data)

    last = None
    running = False
    valid = False
    narrow = False

    def resize_inspector(e):
        nonlocal narrow
        if e.args["width"] > 0:
            narrow = e.args["width"] < 560

    def key():
        return repr(([(id(g["source"]), g["frame"], g["shift"]) for g in grains], layers, draft,
                     stack.get("match"), stack["policy"], stack["reference"], stack["contact"],
                     stack["radius_factor"], tolerance.value, permit.value, junction.value, margin.value,
                     colors.value, cuts.value, periodic.value, narrow))

    def choose(choice):
        if choice:
            stack["match"] = choice["multiples"]
        else:
            stack.pop("match", None)

    async def update_preview():
        nonlocal running, valid, last
        if running or not dialog.value:
            return
        revision = key()
        if revision == last:
            return
        last, running, valid = revision, True, False
        apply_button.disable()
        control_button.disable()
        status.set_text("Checking common cell...")
        try:
            spec = snapshot()
            if not margin.value or not .1 <= margin.value <= 50:
                raise ValueError("Interface depth must be between 0.1 and 50 \u00c5.")
            result = await asyncio.to_thread(inspect_stack, spec, junction.value or 0, margin.value, colors.value,
                                             cuts.value, periodic.value, ws.simulator.theme.dark, narrow)
            if not dialog.value or revision != key():
                last = None
                return
            labels = b.layer_labels(spec.stack)
            choices.clear()
            with choices:
                with ui.row().classes("w-full items-center"):
                    ui.button("Automatic", icon="auto_fix_high", on_click=lambda:choose(None)).props("dense flat")
                    ui.label("Estimated propagation memory" + (" per common cell" if spec.auto_square_pixels else "")).classes("text-xs")
                for option in result.get("choices", []):
                    label = " / ".join(f"{labels[i]}: {a} x {b} ({adjustment:.4g}%)"
                                       for i, ((a, b), adjustment) in enumerate(
                                           zip(option["multiples"], option["adjustments"])))
                    x,y = option["xy"]
                    active = option == result.get("selected")
                    with ui.row().classes("w-full items-center gap-1"):
                        _tool("radio_button_checked" if active else "radio_button_unchecked",
                              "Use candidate" if option["allowed"] else "Exceeds deformation limit",
                              lambda _, c=option:choose(c)).set_enabled(option["allowed"])
                        ui.label(f"{label} | {x/10:.4g} x {y/10:.4g} nm | "
                                 f"~{option['memory']:.1f} MiB").classes("text-xs flex-1").tooltip(
                            " / ".join(f"{labels[i]} lateral match: X {sx:+.4g}%, Y {sy:+.4g}%"
                                       for i, (sx, sy) in enumerate(option["scale"])))
            if result.get("error"):
                raise ValueError(result["error"])
            details = result["details"]
            grid.classes(remove="no-preview narrow", add="narrow" if narrow else None)
            figure.update_figure(result["plot"])
            figure.style("visibility:visible")
            notes = []
            for i,d in enumerate(details["deformation"]):
                old, new = (" / ".join(f"{v:.5g}" for v in d[k]) for k in ("original","transformed"))
                notes.append(f"{labels[i]}: {old} to {new} \u00c5 | orthogonal {d['orthogonal']:.4g}% | "
                             f"X {d['lateral'][0]:+.4g}%, Y {d['lateral'][1]:+.4g}% | "
                             f"rotation {d['rotation']:.4g}\u00b0 | shear {d['shear']:.4g}%")
            for i,r in enumerate(details["layer_reports"]):
                gaps = ", ".join(f"{v:g}" for v in r["spacings"][:8])
                notes.append(f"L{i+1} {numerics.MODES[r['mode']]}: {r['requested_nm']:g} to {r['actual_nm']:.7g} nm | "
                             f"{r['count']} slices, {r['minimum']:.5g} to {r['maximum']:.5g} \u00c5"
                             + (f" | plane gaps: {gaps} \u00c5" if gaps else ""))
            summary.set_text("\n".join(notes))
            text = f"Grid {details['grid']} | {details['slices']} slices | {details['working_memory_estimate_mb']:.1f} MiB"
            if details["contacts"]:
                pair = details["contacts"][junction.value]
                if pair:
                    text += (f" | {' / '.join(pair['symbols'])}: {pair['distance']:.4g} \u00c5"
                             f" | {pair['count']} short contacts")
                else:
                    text += " | No sites in contact range"
            bad = [str(i+1) for i,d in enumerate(details["interface_distances"]) if d is not None and d < .5]
            if bad:
                text += " | Overlapping sites at interface " + ", ".join(bad)
            status.set_text(text)
            valid = not bad
            apply_button.set_enabled(valid)
            control_button.set_enabled(valid and len(layers) >= 2)
        except Exception as exc:
            if dialog.value:
                status.set_text(str(exc))
                summary.set_text("")
                figure.style("visibility:hidden")
                grid.classes(add="no-preview")
        finally:
            running = False

    def commit(*, as_control=False):
        try:
            if ws.job or ws.exporting:
                raise ValueError("Calculation or export in progress.")
            if not valid or key() != last:
                raise ValueError("Wait for the updated geometry check.")
            spec = snapshot(for_control=as_control)
            if as_control:
                control_dialog(ws, spec, dialog)
                return
            ws.values = asdict(spec)
            ws.control_parent = None
            ws.build_controls()
            ws.mark_stale()
            dialog.close()
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    def change_policy(e):
        stack["policy"] = e.value
        stack.pop("match", None)
        reference.set_visibility(e.value == "reference")

    with inspector:
        ui.label("Interface inspector").classes("font-semibold")
        with ui.row().classes("w-full items-center gap-2"):
            junction = ui.select({0:"1"}, label="Interface", value=0, on_change=update_targets).props("dense outlined").classes("grow w-24")
            margin = ui.number("Depth each side", value=4., min=.1, max=50, step=.5).props('dense outlined suffix="\u00c5"').classes("grow w-36")
            colors = ui.select({"layer":"Layers","element":"Elements"}, label="Colors",value="layer").props("dense outlined").classes("grow w-28")
            cuts = ui.checkbox("Slice boundaries",value=True)
            periodic = ui.checkbox("Periodic neighbors",value=False)
        with ui.element("div").classes("w-full min-w-0"):
            ui.element("q-resize-observer").on("resize", resize_inspector, args=["width"])
            with ui.element("div").classes("saed-interface-grid") as grid:
                figure = ui.plotly({}).classes("saed-interface-plot").style("visibility:hidden")
                figure.on("wheel", js_handler=f"event => ({INTERFACE_WHEEL})(event, getElement({figure.id}))")
                with ui.column().classes("saed-interface-settings w-full gap-4"):
                    with ui.element("div").classes("grid grid-cols-2 w-full gap-2"):
                        target = ui.select({0:layer_name(0)}, value=0, label="Layers").props("dense outlined")
                        shift_direction = ui.select(list("XYZ"), value="X", label="Shift direction",
                                                    on_change=enable_arrows).props("dense outlined")
                    arrows = []
                    with ui.row().classes("saed-shift-buttons w-full justify-between flex-nowrap gap-2"):
                        # Both side views have +Z pointing down the screen.
                        for icon, tip, vertical, sign in (
                            ("arrow_upward", "Decrease Z", True, -1), ("arrow_downward", "Increase Z", True, 1),
                            ("arrow_back", "Decrease X or Y", False, -1), ("arrow_forward", "Increase X or Y", False, 1),
                        ):
                            tip += " by 0.1 \u00c5"
                            button = ui.button(icon=icon, on_click=lambda _, v=vertical, s=sign: nudge(v, s))
                            button.props(f'outline dense aria-label="{tip}"').tooltip(tip)
                            arrows.append((button, vertical))
                    enable_arrows()
                    with ui.element("div").classes("saed-shift-values w-full grid gap-1 text-sm"):
                        for name in ("", "X (\u00c5)", "Y (\u00c5)", "Z (\u00c5)"):
                            ui.label(name).classes("font-medium")
                        readouts = [[ui.label() for _ in range(4)] for _ in range(2)]
        status = ui.label().classes("text-sm text-warning saed-status")
        summary = ui.label().classes("text-xs whitespace-pre-line")
        with ui.expansion("Common cell candidates",icon="grid_on").classes("w-full"):
            choices = ui.column().classes("w-full gap-1").style("max-height:260px;overflow:auto")
        with ui.row().classes("w-full items-center gap-2"):
            ui.select({"balanced":"Balanced", "reference":"Fixed reference", "none":"No deformation"},
                      label="Deformation",value=stack["policy"],on_change=change_policy).props("outlined dense").classes("w-44")
            def change_reference(e):
                stack["reference"] = e.value
                stack.pop("match", None)

            reference = ui.select(dict(enumerate(b.layer_labels(stack))), value=stack["reference"], label="Reference",
                                  on_change=change_reference).props("dense outlined").classes("w-32")
            reference.set_visibility(stack["policy"] == "reference")
            permit = ui.checkbox("Allow cell adjustment", value=values["allow_transform"])
            tolerance = ui.number("Affine tolerance",value=values["max_transform_percent"],min=0,max=b.MAX_AFFINE_PERCENT,
                                  step=.1).props("dense outlined suffix=%").classes("w-36")
        with ui.row().classes("w-full items-center gap-2"):
            _field(stack,"contact","Contact limit (\u00c5)").style("width:165px").tooltip("Warn for shorter nearest contacts unless radii are enabled.")
            _field(stack,"radius_factor","Covalent radii factor").style("width:180px").tooltip(
                "Zero uses the fixed limit. Otherwise compare each nearest distance to this factor times the sum of covalent radii.")

    with footer:
        control_button = ui.button("Matched control", icon="science", on_click=lambda: commit(as_control=True))
        control_button.props("outline dense").classes("mr-auto").tooltip(
            "Select one layer of a valid multilayer stack to measure at its own and the total thickness.")
        control_button.disable()
        apply_button = ui.button("Apply stack", on_click=commit, icon="done").props("dense")
        apply_button.disable()
        ui.timer(.35, update_preview)
    draw_layers()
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
                width.set_label("Diameter (nm)" if e.value == "circle" else "Width (nm)")
                height.set_visibility(e.value == "rectangle")
            ui.select({"circle":"Circle", "rectangle":"Rectangle"}, value=a["shape"], label="Shape",
                      on_change=shape).props("outlined dense").classes("w-40")
            _tool("delete_outline", "Remove area", lambda: remove(i))
        with ui.element("div").classes("w-full grid grid-cols-2 md:grid-cols-5 gap-2"):
            _field(a, "x", "Center X (nm)").tooltip("From the center of the specimen")
            _field(a, "y", "Center Y (nm)").tooltip("From the center of the specimen")
            width = _field(a, "width", "Diameter (nm)" if a["shape"] == "circle" else "Width (nm)")
            height = _field(a, "height", "Height (nm)")
            height.set_visibility(a["shape"] == "rectangle")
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
            obs.validate_settings(b.SimulationSpec(apertures=areas, control=ws.values.get("control")))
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
    return 4096 + 16 * math.prod(obs.wave_shape(b.project_settings(meta["spec"]), meta["preflight"]["grid"]))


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
                choices = {}
                for i, frame in enumerate(frames):
                    label = frame.get("area", "")
                    if result[0]["spec"].get("control") or not label:
                        label = f"{frame['thickness_nm']:.8g} nm" + (f" / {label}" if label else "")
                    choices[i] = f"{i+1}: {label}"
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
