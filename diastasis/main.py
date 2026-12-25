from collections import defaultdict
from typing import Dict, List, NamedTuple
import networkx as nx
from rtree import index
from shapely.ops import unary_union
from .graph_solver import GraphSolver
from .svg_parser import SVGParser, Shape
from .geometry_engine import GeometryEngine
from .layer_order import (
    covers_with_translucent,
    order_layers_by_paint,
    own_layer,
    trim_surfacing_parts,
)
from .svg_clip import was_cut
from .transparency import flatten_transparency
from .trapping import number_plates_as_printed, trap_plates
from .geometry_ops import (
    safe_difference as _safe_difference,
    safe_unary_union as _safe_unary_union,  # noqa: F401
    sanitize_geometry as _sanitize_geometry,
)

# Color separation lives in color_separation; re-exported for API compatibility.
from .color_separation import (  # noqa: F401
    apply_plate_colors,
    merge_same_color_fragments,
    separate_by_color,
)

# Export helpers live in svg_export; re-exported here for API compatibility.
from .svg_export import (  # noqa: F401
    build_layered_svg_string,
    generate_crop_marks_svg,
    get_shape_fill,
    polygon_to_svg_path_d,
    save_layers_to_files,
    save_layers_to_separate_files,
    save_single_layer_file,
    write_layered_svg,
)


def build_flat_conflict_graph(shapes, geo_engine, touch_policy="any_touch"):
    """
    Build the flat-mode conflict graph where edges mean "cannot share layer".
    """
    graph = nx.Graph()
    graph.add_nodes_from((i, {"size": shape.geometry.area}) for i, shape in enumerate(shapes))

    for i, j in geo_engine.detect_contacts(shapes, touch_policy=touch_policy):
        # Unweighted adjacency is enough for flat separation.
        graph.add_edge(i, j, weight=1.0)

    return graph


def flat_layer_lower_bound(graph):
    """
    Return a proven lower bound for the required number of layers
    (largest clique in the conflict graph). Works for both modes.
    """
    return GraphSolver().clique_lower_bound(graph)


def flat_conflict_count(graph, coloring):
    """
    Count conflicting adjacency edges assigned to the same layer.
    """
    conflicts = 0
    for u, v in graph.edges():
        if coloring.get(u) == coloring.get(v):
            conflicts += 1
    return conflicts


def _subtract_covered_area(geometry, placed_geometries, placed_index):
    """
    Subtract only the placed geometries whose bounds intersect the target.
    Equivalent to subtracting the union of all placed geometries, but keeps
    each difference local instead of against one giant accumulated union.
    """
    candidate_ids = list(placed_index.intersection(geometry.bounds))
    if not candidate_ids:
        return geometry
    try:
        mask = unary_union([placed_geometries[i] for i in candidate_ids])
    except Exception:
        mask = None
        for i in candidate_ids:
            candidate = placed_geometries[i]
            if mask is None:
                mask = candidate
                continue
            try:
                mask = mask.union(candidate)
            except Exception:
                try:
                    mask = _sanitize_geometry(mask).union(_sanitize_geometry(candidate))
                except Exception:
                    # Skip an un-unionable geometry rather than crash the run.
                    continue
    return _safe_difference(geometry, mask)


def _exclusive_shape(shape, shape_id, before, geometry):
    """The shape reduced to `geometry`; one that lost nothing keeps its original markup and curves."""
    if not was_cut(before, geometry):
        return Shape(shape_id, shape.geometry, shape.metadata, shape.d_attribute, shape.native_shape)
    return Shape(id=shape_id, geometry=geometry, metadata=shape.metadata, d_attribute=None)


def clip_shapes_to_visible_boundaries(shapes):
    """
    Clip each shape to its visible area according to SVG paint order.
    Later elements are considered on top of earlier ones.
    """
    visible_by_index = {}
    occluder_geometries = []
    occluder_index = index.Index()

    # Traverse top-to-bottom (reverse source order).
    for idx in range(len(shapes) - 1, -1, -1):
        shape = shapes[idx]
        occluder = _sanitize_geometry(shape.geometry)
        if occluder is None or occluder.is_empty:
            continue
        geometry = _subtract_covered_area(occluder, occluder_geometries, occluder_index)

        if not geometry.is_empty:
            geometry = _sanitize_geometry(geometry)
            if not geometry.is_empty:
                visible_by_index[idx] = _exclusive_shape(shape, idx, occluder, geometry)

        if occluder is not None and not occluder.is_empty:
            occluder_index.insert(len(occluder_geometries), occluder.bounds)
            occluder_geometries.append(occluder)

    clipped_shapes = []
    for idx in range(len(shapes)):
        visible = visible_by_index.get(idx)
        if visible is not None:
            visible.id = len(clipped_shapes)
            clipped_shapes.append(visible)
    return clipped_shapes


def make_shapes_area_disjoint(shapes, priority_order="source"):
    """
    Flatten shapes so each area is owned by one shape only.
    For "source", follow SVG stacking (top-most elements first).
    """
    indexed_shapes = list(enumerate(shapes))
    if priority_order == "largest_first":
        ordered_shapes = [
            shape
            for _, shape in sorted(
                indexed_shapes,
                key=lambda item: ((item[1].geometry.area if item[1].geometry else 0), item[0]),
                reverse=True,
            )
        ]
    elif priority_order == "smallest_first":
        ordered_shapes = [
            shape
            for _, shape in sorted(
                indexed_shapes,
                key=lambda item: ((item[1].geometry.area if item[1].geometry else 0), -item[0]),
            )
        ]
    else:
        # SVG paints later elements on top, so process in reverse source order.
        ordered_shapes = [shape for _, shape in reversed(indexed_shapes)]

    disjoint_shapes = []
    placed_geometries = []
    placed_index = index.Index()

    for shape in ordered_shapes:
        geometry = _sanitize_geometry(shape.geometry)
        if geometry is None or geometry.is_empty:
            continue

        before = geometry
        geometry = _subtract_covered_area(geometry, placed_geometries, placed_index)
        if geometry.is_empty:
            continue

        geometry = _sanitize_geometry(geometry)
        if geometry.is_empty:
            continue

        disjoint_shapes.append(_exclusive_shape(shape, len(disjoint_shapes), before, geometry))

        placed_index.insert(len(placed_geometries), geometry.bounds)
        placed_geometries.append(geometry)

    return disjoint_shapes


def simplify_shapes_for_performance(
    shapes,
    svg_width,
    svg_height,
    tolerance_ratio=0.0005,
):
    """
    Reduce geometry complexity for very large files on weaker systems.
    Uses topology-preserving simplify with a tolerance relative to canvas size.
    """
    base_size = max(float(svg_width or 0), float(svg_height or 0), 1.0)
    tolerance = max(0.01, base_size * float(tolerance_ratio))

    simplified = []
    for shape in shapes:
        geometry = _sanitize_geometry(shape.geometry)
        if geometry is None or geometry.is_empty:
            continue
        try:
            geometry = geometry.simplify(tolerance, preserve_topology=True)
        except Exception:
            pass
        geometry = _sanitize_geometry(geometry)
        if geometry is None or geometry.is_empty:
            continue
        simplified.append(
            Shape(
                id=len(simplified),
                geometry=geometry,
                metadata=shape.metadata,
                d_attribute=None,
            )
        )

    return simplified, tolerance


def estimate_processing_complexity(svg_filepath):
    """
    Return a lightweight complexity estimate for UI/UX guidance.
    """
    parser = SVGParser()
    shapes, _, _ = parser.load_svg(svg_filepath)
    shape_count = len(shapes)
    if shape_count <= 1:
        return {
            "shape_count": shape_count,
            "candidate_pairs": 0,
            "all_pairs": 0,
            "density": 0.0,
            "complexity_label": "Low",
            "eta_seconds": 0.2,
        }

    geo_engine = GeometryEngine(use_spatial_index=True)
    candidate_pairs = geo_engine.count_candidate_pairs(shapes)

    all_pairs = (shape_count * (shape_count - 1)) // 2
    density = (candidate_pairs / all_pairs) if all_pairs else 0.0

    # Heuristic processing time model, tuned for interactive guidance only:
    # parsing scales with shapes, overlap tests and solving with pairs.
    eta_seconds = 0.15 + (shape_count * 0.0009) + (candidate_pairs * 0.00004)

    if shape_count > 2000 or candidate_pairs > 400000:
        label = "Very High"
    elif shape_count > 1200 or candidate_pairs > 150000:
        label = "High"
    elif shape_count > 500 or candidate_pairs > 30000:
        label = "Medium"
    else:
        label = "Low"

    return {
        "shape_count": shape_count,
        "candidate_pairs": candidate_pairs,
        "all_pairs": all_pairs,
        "density": density,
        "complexity_label": label,
        "eta_seconds": eta_seconds,
    }


def build_flat_coloring(
    shapes, geo_engine, algorithm="minimum_layers", num_layers=None, touch_policy="any_touch"
):
    """
    Build layers by coloring the touch/intersection graph.
    Adjacent (touching/intersecting) shapes are forced into different layers.
    """
    graph = build_flat_conflict_graph(shapes, geo_engine, touch_policy=touch_policy)
    return build_flat_coloring_from_graph(graph, algorithm=algorithm, num_layers=num_layers)


def build_flat_coloring_from_graph(graph, algorithm="minimum_layers", num_layers=None, lower_bound=None):
    solver = GraphSolver()
    return solver.solve_coloring(
        graph, algorithm=algorithm, use_optimizer=False, num_layers=num_layers, lower_bound=lower_bound
    )


def drop_sliver_fragments(shapes, canvas_area, min_area_ratio):
    """
    Drop fragments smaller than min_area_ratio of the canvas area.
    Returns (kept_shapes, dropped_count). Sub-visible slivers left over
    from flattening otherwise inflate conflicts and layer counts.
    """
    if min_area_ratio <= 0 or canvas_area <= 0:
        return shapes, 0

    threshold = canvas_area * min_area_ratio
    kept = []
    for shape in shapes:
        if shape.geometry is None or shape.geometry.area < threshold:
            continue
        kept.append(
            Shape(
                id=len(kept),
                geometry=shape.geometry,
                metadata=shape.metadata,
                d_attribute=shape.d_attribute,
                native_shape=shape.native_shape,
            )
        )
    return kept, len(shapes) - len(kept)


def _layer_breakdown_summary(
    shapes: List[Shape],
    coloring: Dict[int, int],
    canvas_area: float,
    row_label: str = "Color",
) -> str:
    """Tiny-fragment count and per-layer area share, shared by all modes."""
    layer_counts: Dict[int, int] = defaultdict(int)
    for color_id in coloring.values():
        layer_counts[color_id] += 1

    total_area = sum((shape.geometry.area if shape.geometry else 0.0) for shape in shapes)
    tiny_threshold = canvas_area * 0.0002 if canvas_area > 0 else 0.01
    tiny_count = sum(
        1 for shape in shapes if shape.geometry is not None and shape.geometry.area < tiny_threshold
    )

    text = f"Tiny fragments (<{tiny_threshold:.3f} area): {tiny_count}\n"
    text += "Layer area share:\n"
    for color_id in sorted(layer_counts):
        text += f"{row_label} {color_id}: {layer_counts[color_id]} shapes\n"
        if total_area > 0:
            layer_area = sum(
                shapes[sid].geometry.area
                for sid in coloring
                if coloring[sid] == color_id and shapes[sid].geometry is not None
            )
            text += f"  Area share: {(layer_area / total_area) * 100:.1f}%\n"
    return text


class _OverlaidSolution(NamedTuple):
    graph: nx.Graph
    coloring: Dict[int, int]
    overlaps: List
    lower_bound: int
    background_separated: bool
    rest_lower_bound: int


def _solve_overlaid(
    shapes, geo_engine, algorithm, use_optimizer, num_layers, areas_needed
) -> _OverlaidSolution:
    """Assign overlapping shapes to different layers, with the largest shape on a layer of its own."""
    if areas_needed:
        overlaps = geo_engine.detect_overlaps(shapes)
    else:
        overlaps = [(i, j, 1.0) for i, j in geo_engine.detect_overlap_pairs(shapes)]
    solver = GraphSolver()
    graph = solver.build_overlap_graph(shapes, overlaps)
    lower_bound = flat_layer_lower_bound(graph)
    coloring = solver.solve_coloring(
        graph,
        algorithm=algorithm,
        use_optimizer=use_optimizer,
        num_layers=num_layers,
        lower_bound=lower_bound,
    )

    background = max(range(len(shapes)), key=lambda i: shapes[i].geometry.area)
    shared = any(
        color == coloring[background] for shape_id, color in coloring.items() if shape_id != background
    )
    rest_lower_bound = 0
    if shared and algorithm == "stacking_order":
        coloring = own_layer(coloring, background)
    elif shared:
        coloring, rest_lower_bound = _separate_background(
            solver, graph, coloring, background, algorithm, use_optimizer
        )
    if algorithm != "stacking_order":
        coloring = order_layers_by_paint(coloring)
    return _OverlaidSolution(graph, coloring, overlaps, lower_bound, shared, rest_lower_bound)


def _separate_background(solver, graph, coloring, background, algorithm, use_optimizer):
    """
    Give the background its own layer. Re-coloring the rest without it is
    never worse than bumping only the background, and often saves a layer.
    """
    bumped = {**coloring, background: max(coloring.values()) + 1}
    # A real copy: networkx filters a subgraph view on every lookup.
    rest_graph = graph.subgraph(node for node in graph.nodes() if node != background).copy()
    rest_lower_bound = flat_layer_lower_bound(rest_graph)
    if algorithm == "force_k":
        return bumped, rest_lower_bound
    rest = solver.solve_coloring(
        rest_graph, algorithm=algorithm, use_optimizer=use_optimizer, lower_bound=rest_lower_bound
    )
    recolored = {**rest, background: max(rest.values(), default=-1) + 1}
    fewer = len(set(recolored.values())) < len(set(bumped.values()))
    return (recolored if fewer else bumped), rest_lower_bound


def run_diastasis(
    svg_filepath,
    algorithm="minimum_layers",
    use_optimizer=False,
    num_layers=None,
    mode="overlaid",
    flat_algorithm="minimum_layers",
    flat_num_layers=None,
    flat_touch_policy="any_touch",
    flat_priority_order="source",
    clip_visible_boundaries=False,
    performance_mode=False,
    performance_shape_threshold=1200,
    include_strokes=False,
    min_fragment_ratio=0.0,
    color_tolerance=0.0,
    unify_plate_colors=False,
    merge_fragments=False,
    trap_width=0.0,
    trap_order="luminance",
    overprint=False,
    keep_appearance=True,
):
    """
    Separate one SVG file. Returns (shapes, layers, summary, width, height),
    or (None, None, reason) when there is nothing to separate.

    overprint (color mode): print whole shapes on every plate instead of only
    the parts that are visible in the artwork.

    keep_appearance (overlaid mode): where fewer layers reverse two overlapping
    shapes, trim the covered part so the stack still looks like the artwork.
    The stacking_order algorithm never reverses any, at the cost of more layers.
    """
    if trap_width < 0:
        return None, None, "Trap width must not be negative."
    if trap_width > 0 and mode != "color":
        return None, None, "Trapping needs color separation mode (one plate per ink)."

    parser = SVGParser(include_strokes=include_strokes)
    shapes, svg_width, svg_height = parser.load_svg(svg_filepath)

    if not shapes:
        return None, None, "No shapes found in SVG."

    original_shape_count = len(shapes)
    used_performance_mode = False
    performance_tolerance = 0.0
    if performance_mode and original_shape_count >= performance_shape_threshold:
        shapes, performance_tolerance = simplify_shapes_for_performance(
            shapes,
            svg_width,
            svg_height,
        )
        used_performance_mode = True
        if not shapes:
            return None, None, "No shapes remain after performance simplification."

    knock_out = mode == "color" and not overprint
    trims = mode not in ("flat", "color") and keep_appearance and algorithm != "stacking_order"
    if mode == "flat" or clip_visible_boundaries or knock_out:
        # One area, one ink: translucent shapes are mixed into solid colors first.
        shapes = flatten_transparency(shapes)

    if clip_visible_boundaries or knock_out:
        shapes = clip_shapes_to_visible_boundaries(shapes)
        if not shapes:
            return None, None, "No visible shapes remain after visibility clipping."

    geo_engine = GeometryEngine(use_spatial_index=True)
    canvas_area = float(svg_width or 0) * float(svg_height or 0)

    if mode == "color":
        coloring, representatives, unresolved_count = separate_by_color(shapes, tolerance=color_tolerance)
        if unify_plate_colors:
            shapes = apply_plate_colors(shapes, coloring, representatives)

        grouped_coloring = defaultdict(list)
        for shape_id, plate_id in coloring.items():
            grouped_coloring[plate_id].append(shape_id)

        # Consolidate before reporting so plate counts match the output files.
        merged_note = ""
        if merge_fragments:
            before = len(shapes)
            shapes, grouped_coloring, _ = merge_same_color_fragments(shapes, grouped_coloring)
            coloring = {sid: pid for pid, sids in grouped_coloring.items() for sid in sids}
            merged_note = f"Same-color fragments merged: {before} -> {len(shapes)} shapes\n"

        trap_note = ""
        if trap_width > 0:
            # Exported in printing order, so each spread lies under the ink above it.
            grouped_coloring, representatives = number_plates_as_printed(
                grouped_coloring, representatives, trap_order
            )
            coloring = {sid: pid for pid, sids in grouped_coloring.items() for sid in sids}
            untrapped = shapes
            shapes = trap_plates(shapes, grouped_coloring, representatives, trap_width, order=trap_order)
            trapped = sum(
                1 for before_shape, after_shape in zip(untrapped, shapes) if before_shape is not after_shape
            )
            trap_note = (
                f"Trapping: {trapped} shapes spread {trap_width:g} units under the plates printed after them "
                f"({trap_order} order)\n"
            )

        num_plates = len(grouped_coloring)
        summary = f"Processing complete (Color Separation). {num_plates} color plates.\n"
        summary += f"Visible boundary clipping: {'Enabled' if clip_visible_boundaries else 'Disabled'}\n"
        summary += f"Performance mode: {'Enabled' if performance_mode else 'Disabled'}\n"
        summary += f"Overprint: {'Enabled' if overprint else 'Disabled (plates hold only visible areas)'}\n"
        if include_strokes:
            summary += "Stroke-aware footprints: Enabled\n"
        if used_performance_mode:
            summary += (
                f"Performance simplification applied: {original_shape_count} -> {len(shapes)} shapes "
                f"(tolerance: {performance_tolerance:.3f})\n"
            )
        if color_tolerance > 0:
            summary += f"Color merge tolerance: {color_tolerance:.1f} (RGB distance)\n"
        if unify_plate_colors:
            summary += "Plate colors unified to representative ink.\n"
        if unresolved_count:
            summary += f"Shapes with no resolvable fill: {unresolved_count} (grouped as one plate)\n"
        summary += merged_note
        summary += trap_note

        summary += "\nPlate inks:\n"
        plate_counts: Dict[int, int] = defaultdict(int)
        for plate_id in coloring.values():
            plate_counts[plate_id] += 1
        for plate_id in sorted(representatives):
            ink = representatives[plate_id] if representatives[plate_id] is not None else "(no fill)"
            summary += f"  Plate {plate_id}: {ink} — {plate_counts[plate_id]} shapes\n"
        summary += "\n"
        summary += _layer_breakdown_summary(shapes, coloring, canvas_area, row_label="Plate")

        return shapes, grouped_coloring, summary, svg_width, svg_height

    if mode == "flat":
        # Enforce area exclusivity across all output layers.
        if not clip_visible_boundaries:
            shapes = make_shapes_area_disjoint(shapes, priority_order=flat_priority_order)
            if not shapes:
                return None, None, "No visible shapes remain after flat exclusivity flattening."

        shapes, dropped_slivers = drop_sliver_fragments(shapes, canvas_area, min_fragment_ratio)
        if not shapes:
            return None, None, "No shapes remain after sliver cleanup."

        graph = build_flat_conflict_graph(shapes, geo_engine, touch_policy=flat_touch_policy)
        lower_bound = flat_layer_lower_bound(graph)

        coloring = build_flat_coloring_from_graph(
            graph,
            algorithm=flat_algorithm,
            num_layers=flat_num_layers,
            lower_bound=lower_bound,
        )
    else:

        def solve(candidates):
            return _solve_overlaid(
                candidates,
                geo_engine,
                algorithm=algorithm,
                use_optimizer=use_optimizer,
                num_layers=num_layers,
                # Areas only matter to force_k; weaker systems skip them.
                areas_needed=algorithm == "force_k" or not used_performance_mode,
            )

        solution = solve(shapes)
        if trims and covers_with_translucent(shapes, solution.coloring, solution.graph):
            # Trimming would cut away what shows through, so mix the colors first.
            shapes = flatten_transparency(shapes)
            solution = solve(shapes)
        graph, coloring, overlaps = solution.graph, solution.coloring, solution.overlaps
        lower_bound, background_separated = solution.lower_bound, solution.background_separated
        trimmed_count = 0
        if trims:
            shapes, coloring, trimmed_count = trim_surfacing_parts(shapes, coloring, graph)

    num_colors = len(set(coloring.values()))
    mode_label = "Flat Complexity" if mode == "flat" else "Overlaid Complexity"
    summary = f"Processing complete ({mode_label}). Used {num_colors} layers.\n"
    summary += f"Visible boundary clipping: {'Enabled' if clip_visible_boundaries else 'Disabled'}\n"
    summary += f"Performance mode: {'Enabled' if performance_mode else 'Disabled'}\n"
    if include_strokes:
        summary += "Stroke-aware footprints: Enabled\n"
    if used_performance_mode:
        summary += (
            f"Performance simplification applied: {original_shape_count} -> {len(shapes)} shapes "
            f"(tolerance: {performance_tolerance:.3f})\n"
        )
    if mode == "flat":
        policy_label = "No edge/corner touching" if flat_touch_policy == "any_touch" else "Corners allowed"
        summary += f"Flat policy: {policy_label}\nFlat algorithm: {flat_algorithm}\n"
        priority_label = {
            "source": "Source order",
            "largest_first": "Largest first",
            "smallest_first": "Smallest first",
        }.get(flat_priority_order, "Source order")
        summary += f"Flat overlap priority: {priority_label}\n"
        if min_fragment_ratio > 0:
            summary += f"Sliver fragments dropped: {dropped_slivers} (< {min_fragment_ratio:.4%} of canvas)\n"
        summary += f"Flat minimum proven required layers: {lower_bound}\n"
        if num_colors == lower_bound:
            summary += "Layer count is provably optimal.\n"
        if flat_algorithm == "force_k" and flat_num_layers is not None:
            conflicts = flat_conflict_count(graph, coloring)
            summary += (
                f"Flat force_k target: {flat_num_layers}\nFlat conflict pairs introduced: {conflicts}\n"
            )
    else:
        if algorithm == "stacking_order":
            summary += "Stacking order: kept, with whole shapes and the fewest layers that allow it.\n"
        elif trims:
            summary += f"Shapes trimmed so the stack looks like the artwork: {trimmed_count}\n"
        if background_separated and algorithm != "stacking_order":
            # A dedicated background layer needs chi(rest) + 1 layers, so the
            # sound bound is max(clique(G), clique(G without background) + 1).
            constrained_bound = max(lower_bound, solution.rest_lower_bound + 1)
            summary += f"Minimum proven required layers (dedicated background): {constrained_bound}\n"
            if num_colors == lower_bound:
                summary += "Layer count is provably optimal.\n"
            elif num_colors == constrained_bound:
                summary += "Layer count is provably optimal given a dedicated background layer.\n"
        else:
            summary += f"Minimum proven required layers: {lower_bound}\n"
            if num_colors == lower_bound:
                summary += "Layer count is provably optimal.\n"
    summary += "\n"
    color_counts = defaultdict(int)
    for color_id in coloring.values():
        color_counts[color_id] += 1

    total_area = sum((shape.geometry.area if shape.geometry else 0.0) for shape in shapes)
    tiny_threshold = canvas_area * 0.0002 if canvas_area > 0 else 0.01
    tiny_count = sum(
        1 for shape in shapes if shape.geometry is not None and shape.geometry.area < tiny_threshold
    )

    if mode == "flat":
        overlap_metric = graph.number_of_edges()
        summary += f"Flat conflict graph edges: {overlap_metric}\n"
    else:
        overlap_metric = len(overlaps)
        summary += f"Overlaid overlap pairs detected: {overlap_metric}\n"

    summary += f"Tiny fragments (<{tiny_threshold:.3f} area): {tiny_count}\n"
    summary += "Layer area share:\n"

    for color_id in sorted(color_counts.keys()):
        count = color_counts[color_id]
        summary += f"Color {color_id}: {count} shapes\n"
        if total_area > 0:
            layer_area = sum(
                shapes[sid].geometry.area
                for sid in coloring.keys()
                if coloring[sid] == color_id and shapes[sid].geometry is not None
            )
            summary += f"  Area share: {(layer_area / total_area) * 100:.1f}%\n"

    # Invert coloring to group shapes by color_id for saving
    grouped_coloring = defaultdict(list)
    for shape_id, color_id in coloring.items():
        grouped_coloring[color_id].append(shape_id)

    if merge_fragments:
        shapes, grouped_coloring, before = merge_same_color_fragments(shapes, grouped_coloring)
        summary += f"Same-color fragments merged: {before} -> {len(shapes)} shapes\n"

    return shapes, grouped_coloring, summary, svg_width, svg_height  # Updated return values
