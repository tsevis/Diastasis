"""Clipping paths as geometry: what is left of a shape after every clip-path above it."""

import logging
import re
from typing import Dict, Optional, Tuple

import numpy as np
from shapely import affinity
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from .geometry_ops import safe_unary_union, sanitize_geometry
from .svg_geometry import SHAPE_TAGS, GeometryReader, matrix_to_affine, polygonal_part
from .svg_style import localname

logger = logging.getLogger(__name__)

_URL = re.compile(r"""^url\(\s*['"]?#([^'")]+)['"]?\s*\)""", flags=re.IGNORECASE)
_AREA_TOLERANCE = 1e-9


def url_reference(value: Optional[str]) -> Optional[str]:
    """The id in a url(#id) value."""
    match = _URL.match((value or "").strip())
    return match.group(1) if match else None


def was_cut(before: BaseGeometry, after: BaseGeometry) -> bool:
    """Whether a boolean operation removed anything beyond rounding noise."""
    return after.area < before.area * (1.0 - _AREA_TOLERANCE)


def _transformed(region: BaseGeometry, matrix: np.ndarray) -> BaseGeometry:
    """The region moved by a matrix; empty when the numbers overflow."""
    if region.is_empty:
        return region
    moved = affinity.affine_transform(region, matrix_to_affine(matrix)) if np.isfinite(matrix).all() else None
    if moved is None or not np.isfinite(moved.bounds).all():
        logger.warning("Ignored a clipping path with non-finite coordinates")
        return Polygon()
    return moved


class ClipResolver:
    def __init__(self, reader: GeometryReader, ids: Dict) -> None:
        self._reader = reader
        self._ids = ids
        self._regions: Dict = {}
        self._user_space_regions: Dict = {}

    def clip(self, element, geometry: BaseGeometry) -> Tuple[Optional[BaseGeometry], bool]:
        """Apply the clip-path of the element and its ancestors to canvas-space geometry."""
        original = geometry
        node = element
        while node is not None:
            region = self._region(node)
            if region is not None:
                clipped = polygonal_part(geometry.intersection(region))
                if clipped is None or clipped.is_empty:
                    return None, True
                geometry = clipped
            node = node.getparent()
        return (geometry, True) if was_cut(original, geometry) else (original, False)

    def _region(self, node) -> Optional[BaseGeometry]:
        """The clip region of one node in canvas space, or None when it does not clip."""
        if not isinstance(node.tag, str):
            return None
        reference = url_reference(self._reader._own_paint(node, "clip-path"))
        definition = self._ids.get(reference) if reference else None
        if definition is None or localname(definition) != "clipPath":
            return None
        if node not in self._regions:
            region = self._definition_region(definition, node, ())
            self._regions[node] = _transformed(region, self._reader.combined_transform(node))
        return self._regions[node]

    def _definition_region(self, definition, node, chain: Tuple) -> BaseGeometry:
        in_box = definition.get("clipPathUnits") == "objectBoundingBox"
        if not in_box and definition in self._user_space_regions:
            return self._user_space_regions[definition]
        region = self._painted_area(definition, "clip-rule")
        matrix = self._reader.parse_transform(definition.get("transform") or "")
        if in_box:
            bounds = self._bounds(node)
            if bounds is not None:
                x0, y0, x1, y1 = bounds
                matrix = np.array([[x1 - x0, 0.0, x0], [0.0, y1 - y0, y0], [0.0, 0.0, 1.0]]) @ matrix
        region = _transformed(region, matrix)

        reference = url_reference(self._reader._own_paint(definition, "clip-path"))
        nested = self._ids.get(reference) if reference else None
        if nested is not None and nested is not definition and nested not in chain:
            region = region.intersection(self._definition_region(nested, node, (*chain, definition)))
        region = sanitize_geometry(region) or region
        if not in_box and not chain:
            self._user_space_regions[definition] = region
        return region

    def _bounds(self, node) -> Optional[Tuple[float, float, float, float]]:
        area = self._painted_area(node, "fill-rule")
        return None if area.is_empty else area.bounds

    def _painted_area(self, container, rule_property: str) -> BaseGeometry:
        """Union of the shapes in a container (or the shape itself), in its user space."""
        parts = []
        for element in container.iter(*(f"{{*}}{name}" for name in SHAPE_TAGS)):
            if (self._reader._own_paint(element, "display") or "").strip().lower() == "none":
                continue
            rule = self._reader._effective_paint(element, rule_property) or "nonzero"
            polygon = self._reader.convert_to_polygon(element, fill_rule=rule.strip().lower())
            if polygon is None:
                continue
            matrix = np.identity(3)
            node = element
            while node is not container and node is not None:
                matrix = self._reader.parse_transform(node.get("transform") or "") @ matrix
                node = node.getparent()
            parts.append(sanitize_geometry(_transformed(polygon, matrix)))
        union = safe_unary_union([part for part in parts if part is not None])
        return union if union is not None else safe_unary_union([])
