"""
Layer order: making a stack of layers look like the artwork it came from.

The fewest layers rarely match the paint order, so some shapes end up above
others that used to cover them. Cutting away just those covered parts restores
the look without adding layers.
"""

from collections import defaultdict
from typing import Dict, List, Tuple

import networkx as nx

from .geometry_ops import safe_difference, safe_unary_union, sanitize_geometry
from .svg_clip import was_cut
from .svg_geometry import polygonal_part
from .svg_parser import Shape
from .transparency import is_translucent


def order_layers_by_paint(coloring: Dict[int, int]) -> Dict[int, int]:
    """
    Renumber layers so those painted earlier in the artwork come first, and
    are exported underneath. Which shapes share a layer does not change.
    """
    members: Dict[int, List[int]] = defaultdict(list)
    for shape_id, color in coloring.items():
        members[color].append(shape_id)
    ordered = sorted(members, key=lambda color: (sum(members[color]) / len(members[color]), color))
    position = {color: index for index, color in enumerate(ordered)}
    return {shape_id: position[color] for shape_id, color in coloring.items()}


def own_layer(coloring: Dict[int, int], shape_id: int) -> Dict[int, int]:
    """Give one shape its layer alone, moving what shared it, and all above, one up."""
    level = coloring[shape_id]
    return {
        other: color + 1 if other != shape_id and color >= level else color
        for other, color in coloring.items()
    }


def _covering(shape_id: int, coloring: Dict[int, int], graph: nx.Graph) -> List[int]:
    """Shapes that cover this one in the artwork but lie on a lower layer."""
    return [
        other
        for other in sorted(graph.neighbors(shape_id))
        if other > shape_id and coloring[other] < coloring[shape_id]
    ]


def covers_with_translucent(shapes: List[Shape], coloring: Dict[int, int], graph: nx.Graph) -> bool:
    """Whether trimming would cut something that is seen through a translucent shape."""
    if not any(is_translucent(shape) for shape in shapes):
        return False
    return any(
        is_translucent(shapes[other]) for node in graph.nodes() for other in _covering(node, coloring, graph)
    )


def trim_surfacing_parts(
    shapes: List[Shape], coloring: Dict[int, int], graph: nx.Graph
) -> Tuple[List[Shape], Dict[int, int], int]:
    """
    Cut from each shape the parts covered in the artwork by a shape whose
    layer now lies beneath it. Shapes with nothing left are dropped. Expects
    opaque shapes, ids in paint order and overlaps as graph edges.

    Returns (shapes, coloring, number of shapes trimmed or dropped).
    """
    result: List[Shape] = []
    layers: Dict[int, int] = {}
    changed = 0
    for shape_id, shape in enumerate(shapes):
        covering = [shapes[other].geometry for other in _covering(shape_id, coloring, graph)]
        geometry, markup = shape.geometry, (shape.d_attribute, shape.native_shape)
        if covering:
            changed += 1
            geometry = polygonal_part(safe_difference(shape.geometry, safe_unary_union(covering)))
            if geometry is None or geometry.is_empty:
                continue
            if was_cut(shape.geometry, geometry):
                geometry, markup = sanitize_geometry(geometry), (None, None)
            else:
                geometry = shape.geometry
        layers[len(result)] = coloring[shape_id]
        result.append(Shape(len(result), geometry, shape.metadata, *markup))

    used = {color: index for index, color in enumerate(sorted(set(layers.values())))}
    return result, {shape_id: used[color] for shape_id, color in layers.items()}, changed
