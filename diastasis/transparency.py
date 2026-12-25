"""
Transparency flattening: replaces translucent shapes with solid ones.

Plates and exclusive pieces hold one solid ink per area, so a translucent
shape is split along the shapes beneath it and each part takes the mixed
color. Where nothing lies beneath, it mixes with white paper.
"""

from collections import defaultdict
from typing import Dict, List, NamedTuple, Optional, Union

from rtree import index
from shapely.geometry.base import BaseGeometry

from .color_utils import parse_color, rgb_to_hex
from .geometry_ops import safe_difference, safe_unary_union, sanitize_geometry
from .svg_clip import was_cut
from .svg_geometry import polygonal_part
from .svg_gradient import RGB, Gradient, Stop
from .svg_parser import Shape

PAPER: RGB = (255, 255, 255)
Ink = Union[RGB, Gradient]


def shape_opacity(shape: Shape) -> float:
    opacity = (shape.metadata or {}).get("opacity")
    return 1.0 if opacity is None else opacity


def is_translucent(shape: Shape) -> bool:
    gradient = (shape.metadata or {}).get("gradient")
    return shape_opacity(shape) < 1.0 or (gradient is not None and gradient.is_translucent)


def _ink(shape: Shape) -> Ink:
    metadata = shape.metadata or {}
    return metadata.get("gradient") or parse_color(metadata.get("fill")) or PAPER


def _mix(top: RGB, bottom: RGB, alpha: float) -> RGB:
    red, green, blue = (round(t * alpha + b * (1.0 - alpha)) for t, b in zip(top, bottom))
    return red, green, blue


def blend(top: Ink, bottom: Ink, alpha: float) -> Ink:
    """`top` at `alpha` over an opaque `bottom`. Two gradients mix through the lower one's average."""
    if isinstance(top, Gradient):
        under = bottom.average() if isinstance(bottom, Gradient) else bottom
        return top.with_stops(
            [Stop(stop.offset, _mix(stop.rgb, under, stop.alpha * alpha)) for stop in top.stops]
        )
    if isinstance(bottom, Gradient):
        return bottom.with_stops([Stop(stop.offset, _mix(top, stop.rgb, alpha)) for stop in bottom.stops])
    return _mix(top, bottom, alpha)


def _painted(shape: Shape, shape_id: int, geometry: BaseGeometry, ink: Optional[Ink]) -> Shape:
    """The shape as one part of itself; no ink leaves its paint alone."""
    whole = geometry is shape.geometry or not was_cut(shape.geometry, geometry)
    metadata = shape.metadata
    if ink is not None:
        is_gradient = isinstance(ink, Gradient)
        metadata = {
            **(shape.metadata or {}),
            "fill": f"url(#{ink.paint_id})" if isinstance(ink, Gradient) else rgb_to_hex(ink),
            "gradient": ink if is_gradient else None,
            "opacity": None,
        }
    return Shape(
        id=shape_id,
        geometry=geometry,
        metadata=metadata,
        d_attribute=shape.d_attribute if whole else None,
        native_shape=shape.native_shape if whole else None,
    )


class _Part(NamedTuple):
    shape: Shape
    geometry: Optional[BaseGeometry]  # None once something covers all of it
    ink: Optional[Ink]  # None for shapes that were opaque already


class _Flattener:
    """Parts in paint order. Mixed ones never overlap; opaque shapes stay whole."""

    def __init__(self) -> None:
        self._parts: List[_Part] = []
        self._index = index.Index()

    def add(self, shape: Shape, geometry: BaseGeometry, ink: Optional[Ink]) -> None:
        self._index.insert(len(self._parts), geometry.bounds)
        self._parts.append(_Part(shape, geometry, ink))

    def add_translucent(self, shape: Shape, geometry: BaseGeometry) -> None:
        top, alpha = _ink(shape), shape_opacity(shape)
        remaining = geometry
        by_ink: Dict[Ink, List[BaseGeometry]] = defaultdict(list)
        # Topmost first: only what is visible beneath the shape tints it.
        for part_id in sorted(self._index.intersection(geometry.bounds), reverse=True):
            shape_below, lower, ink = self._parts[part_id]
            if lower is None:
                continue
            overlap = polygonal_part(remaining.intersection(sanitize_geometry(lower)))
            if overlap is None or overlap.area <= 0:
                continue
            by_ink[blend(top, ink or _ink(shape_below), alpha)].append(overlap)
            if ink is not None:
                # The mix now carries this area, so the part beneath gives it up.
                # Without this a stack of n shapes splits into ever more pieces.
                rest = polygonal_part(safe_difference(lower, overlap))
                gone = rest is None or rest.is_empty
                self._parts[part_id] = _Part(shape_below, None if gone else rest, ink)
            remaining = polygonal_part(safe_difference(remaining, lower))
            if remaining is None or remaining.is_empty:
                break
        if remaining is not None and not remaining.is_empty:
            by_ink[blend(top, PAPER, alpha)].append(remaining)
        for ink, pieces in by_ink.items():
            merged = polygonal_part(safe_unary_union(pieces))
            if merged is not None and not merged.is_empty:
                self.add(shape, merged, ink)

    def shapes(self) -> List[Shape]:
        result: List[Shape] = []
        for part in self._parts:
            if part.geometry is not None:
                result.append(_painted(part.shape, len(result), part.geometry, part.ink))
        return result


def flatten_transparency(shapes: List[Shape]) -> List[Shape]:
    """
    Return shapes in paint order with every translucent one replaced by opaque
    parts that sit on top of what they tint. Opaque shapes are not cut.
    """
    if not any(is_translucent(shape) for shape in shapes):
        return shapes

    flattener = _Flattener()
    for shape in shapes:
        geometry = sanitize_geometry(shape.geometry)
        if geometry is None or geometry.is_empty:
            continue
        if is_translucent(shape):
            flattener.add_translucent(shape, geometry)
        else:
            flattener.add(shape, shape.geometry, None)
    return flattener.shapes()
