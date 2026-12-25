"""SVG lengths, transforms and shape elements as Shapely geometry."""

import logging
import math
import re
from typing import List, Optional, Tuple

import numpy as np
from shapely import affinity
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiLineString,
    MultiPolygon,
    Point,
    Polygon,
    box,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid
from svgpathtools import Line, parse_path

from .svg_style import StyleResolver

logger = logging.getLogger(__name__)

# SVG number grammar: "10-5" and ".5.5" are two numbers each, as minifiers write them.
SVG_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


SHAPE_TAGS = ("rect", "circle", "ellipse", "polygon", "polyline", "path", "line")
_UNIT = re.compile(r"(px|pt|pc|mm|cm|in|em|ex|%)$", flags=re.IGNORECASE)
_HORIZONTAL = ("x", "x1", "x2", "cx", "fx", "rx", "width")
_VERTICAL = ("y", "y1", "y2", "cy", "fy", "ry", "height")


def parse_number(value) -> float:
    """The leading number of a length, ignoring its unit; 0 when there is none."""
    text = _UNIT.sub("", str(value or "").strip())
    try:
        return float(text)
    except ValueError:
        match = re.match(r"([+-]?\d*\.?\d+)", text)
        return float(match.group(1)) if match else 0.0


def parse_svg_length(value, name: str, viewport: Optional[Tuple[float, float]]) -> float:
    """A length in user units; percentages resolve against the viewport side `name` measures."""
    number = parse_number(value)
    if viewport is None or not str(value).strip().endswith("%"):
        return number
    width, height = viewport
    if name in _HORIZONTAL:
        return number / 100.0 * width
    if name in _VERTICAL:
        return number / 100.0 * height
    return number / 100.0 * math.hypot(width, height) / math.sqrt(2)


# Where expand_references records the size a nested viewport gives its content.
VIEWPORT_ATTRIBUTE = "data-diastasis-viewport"


def nearest_viewport(element, default: Optional[Tuple[float, float]]) -> Optional[Tuple[float, float]]:
    """The size percentages inside an element resolve against."""
    node = element.getparent()
    while node is not None:
        size = [float(value) for value in SVG_NUMBER.findall(node.get(VIEWPORT_ATTRIBUTE) or "")]
        if len(size) == 2:
            return size[0], size[1]
        node = node.getparent()
    return default


def parse_viewbox(element) -> Optional[Tuple[float, float, float, float]]:
    """(min-x, min-y, width, height), or None when absent or unusable."""
    numbers = [float(value) for value in SVG_NUMBER.findall(element.get("viewBox") or "")]
    if len(numbers) != 4 or not all(map(math.isfinite, numbers)):
        return None
    min_x, min_y, width, height = numbers
    return (min_x, min_y, width, height) if width > 0 and height > 0 else None


def matrix_to_affine(matrix: np.ndarray) -> List[float]:
    """A 3x3 matrix as the coefficient list shapely.affinity takes."""
    (a, b, x), (d, e, y) = matrix[0], matrix[1]
    return [float(value) for value in (a, b, d, e, x, y)]


def polygonal_part(geometry: Optional[BaseGeometry]) -> Optional[BaseGeometry]:
    """Reduce a geometry to its polygonal parts (drops stray lines/points)."""
    if geometry is None or isinstance(geometry, (Polygon, MultiPolygon)):
        return geometry
    if isinstance(geometry, GeometryCollection):
        polygons = [part for part in geometry.geoms if isinstance(part, (Polygon, MultiPolygon))]
        if polygons:
            return unary_union(polygons)
    return None


class GeometryReader(StyleResolver):
    """Turns shape elements into polygons and lines in their own user space."""

    def __init__(self) -> None:
        super().__init__()
        self._viewport: Optional[Tuple[float, float]] = None

    def parse_dimension(self, dimension_str) -> float:
        """Parse a dimension string and convert to float, ignoring units."""
        return parse_number(dimension_str)

    def _length(self, element, name: str) -> float:
        """A length attribute in user units, resolving percentages against the viewport."""
        value = element.get(name, 0)
        is_relative = str(value).strip().endswith("%")
        viewport = nearest_viewport(element, self._viewport) if is_relative else self._viewport
        return parse_svg_length(value, name, viewport)

    # Points sampled per curved segment (Bezier/arc) when polygonizing paths.
    CURVE_SAMPLES = 16

    TRANSFORM_PATTERN = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)")

    def combined_transform(self, element) -> np.ndarray:
        """Compose the transform matrices of the element and all its ancestors."""
        matrices = []
        node = element
        while node is not None:
            transform_attr = node.get("transform") if hasattr(node, "get") else None
            if transform_attr:
                matrices.append(self.parse_transform(transform_attr))
            node = node.getparent()

        total = np.identity(3)
        # Ancestors apply first (outermost transform is leftmost).
        for matrix in reversed(matrices):
            total = total @ matrix
        return total

    def parse_transform(self, transform_str: str) -> np.ndarray:
        """Parse an SVG transform attribute into a 3x3 affine matrix."""
        matrix = np.identity(3)
        if not transform_str:
            return matrix
        for name, args_str in self.TRANSFORM_PATTERN.findall(transform_str):
            args = [float(value) for value in SVG_NUMBER.findall(args_str)]
            matrix = matrix @ self._transform_matrix(name, args)
        return matrix

    def _transform_matrix(self, name: str, args: List[float]) -> np.ndarray:
        try:
            if name == "matrix" and len(args) == 6:
                a, b, c, d, e, f = args
                return np.array([[a, c, e], [b, d, f], [0.0, 0.0, 1.0]])
            if name == "translate" and args:
                tx = args[0]
                ty = args[1] if len(args) > 1 else 0.0
                return np.array([[1.0, 0.0, tx], [0.0, 1.0, ty], [0.0, 0.0, 1.0]])
            if name == "scale" and args:
                sx = args[0]
                sy = args[1] if len(args) > 1 else sx
                return np.array([[sx, 0.0, 0.0], [0.0, sy, 0.0], [0.0, 0.0, 1.0]])
            if name == "rotate" and args:
                angle = math.radians(args[0])
                cos_a, sin_a = math.cos(angle), math.sin(angle)
                rotation = np.array([[cos_a, -sin_a, 0.0], [sin_a, cos_a, 0.0], [0.0, 0.0, 1.0]])
                if len(args) >= 3:
                    cx, cy = args[1], args[2]
                    to_origin = self._transform_matrix("translate", [-cx, -cy])
                    back = self._transform_matrix("translate", [cx, cy])
                    return back @ rotation @ to_origin
                return rotation
            if name == "skewX" and args:
                return np.array(
                    [[1.0, math.tan(math.radians(args[0])), 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
                )
            if name == "skewY" and args:
                return np.array(
                    [[1.0, 0.0, 0.0], [math.tan(math.radians(args[0])), 1.0, 0.0], [0.0, 0.0, 1.0]]
                )
        except (ValueError, IndexError):
            pass
        return np.identity(3)

    def apply_transform(self, geometry, matrix: np.ndarray) -> Tuple[Optional[BaseGeometry], bool]:
        """Apply a 3x3 affine matrix to a geometry. Returns (geometry, was_transformed)."""
        if np.allclose(matrix, np.identity(3)):
            return geometry, False
        try:
            return affinity.affine_transform(geometry, matrix_to_affine(matrix)), True
        except Exception as transform_error:
            logger.warning("Could not apply transform: %s", transform_error)
            return geometry, False

    def convert_to_polygon(self, element, fill_rule: Optional[str] = None) -> Optional[BaseGeometry]:
        """Converts an SVG element to a Shapely Polygon."""
        try:
            if element.tag.endswith("rect"):
                x = self._length(element, "x")
                y = self._length(element, "y")
                width = self._length(element, "width")
                height = self._length(element, "height")
                if width == 0 or height == 0:
                    return None
                rx, ry = self._rect_corner_radii(element, width, height)
                if rx > 0 and ry > 0:
                    return self._rounded_rect_polygon(x, y, width, height, rx, ry)
                return box(x, y, x + width, y + height)
            elif element.tag.endswith("circle"):
                cx = self._length(element, "cx")
                cy = self._length(element, "cy")
                r = self._length(element, "r")
                if r == 0:
                    return None
                return Point(cx, cy).buffer(r)
            elif element.tag.endswith("ellipse"):
                cx = self._length(element, "cx")
                cy = self._length(element, "cy")
                rx = self._length(element, "rx")
                ry = self._length(element, "ry")
                if rx == 0 or ry == 0:
                    return None
                # Correct approximation for ellipse: create a unit circle, scale it, then translate
                # Use affinity.scale for scaling with origin
                unit_circle = Point(0, 0).buffer(1)  # Create a unit circle centered at origin
                scaled_ellipse = affinity.scale(unit_circle, xfact=rx, yfact=ry, origin=(0, 0))
                # Translate to the correct center
                return affinity.translate(scaled_ellipse, xoff=cx, yoff=cy)
            elif element.tag.endswith("polygon") or element.tag.endswith("polyline"):
                # SVG fills a polyline as if it were closed, so both map to
                # the same polygon geometry.
                points = self._parse_points(element.get("points", ""))
                if points is None or len(points) < 3:
                    return None
                return Polygon(points)
            elif element.tag.endswith("path"):
                path_data = element.get("d", "")
                if not path_data.strip():
                    return None
                try:
                    return self.path_to_polygon(
                        path_data, fill_rule=fill_rule or self._element_fill_rule(element)
                    )
                except Exception as path_error:
                    logger.warning("Could not parse path data %.80r: %s", path_data, path_error)
                    return None
        except Exception as e:
            logger.warning("Could not convert element to polygon: %s", e)
        return None

    def _rect_corner_radii(self, element, width: float, height: float) -> Tuple[float, float]:
        """Resolve rect rx/ry per SVG rules: each defaults to the other, clamped to half-size."""
        rx_attr = element.get("rx")
        ry_attr = element.get("ry")
        rx = self._length(element, "rx") if rx_attr is not None else None
        ry = self._length(element, "ry") if ry_attr is not None else None
        # SVG treats a negative radius as unspecified ("auto").
        if rx is not None and rx < 0:
            rx = None
        if ry is not None and ry < 0:
            ry = None
        # Each radius falls back to the other when unspecified ("auto");
        # if neither is set the rect has square corners.
        if rx is None:
            if ry is None:
                return 0.0, 0.0
            rx = ry
        elif ry is None:
            ry = rx
        return max(0.0, min(rx, width / 2)), max(0.0, min(ry, height / 2))

    def _rounded_rect_polygon(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        rx: float,
        ry: float,
        corner_samples: int = 9,
    ) -> Polygon:
        """Build a rounded rectangle with sampled quarter-ellipse corners."""
        # Corner arc centers and their start angles, walking the outline in
        # one consistent direction (angles in the ellipse parameterization).
        corners = [
            (x + width - rx, y + height - ry, 0.0),  # bottom-right
            (x + rx, y + height - ry, 90.0),  # bottom-left
            (x + rx, y + ry, 180.0),  # top-left
            (x + width - rx, y + ry, 270.0),  # top-right
        ]
        coords = []
        for cx, cy, start_deg in corners:
            for step in range(corner_samples):
                angle = math.radians(start_deg + 90.0 * step / (corner_samples - 1))
                coords.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
        ring = Polygon(coords)
        if not ring.is_valid:
            ring = polygonal_part(make_valid(ring))
        return ring

    def _parse_points(self, points_str: str) -> Optional[List[Tuple[float, float]]]:
        """Parse a polygon/polyline points attribute into coordinate pairs."""
        if SVG_NUMBER.sub("", points_str).strip(" \t\r\n,"):
            logger.warning("Malformed points attribute: %.80r", points_str)
            return None
        numbers = [float(value) for value in SVG_NUMBER.findall(points_str)]
        if len(numbers) < 2 or len(numbers) % 2 != 0:
            return None
        return list(zip(numbers[0::2], numbers[1::2]))

    def path_to_polygon(self, path_data: str, fill_rule: str = "nonzero") -> Optional[BaseGeometry]:
        """
        Convert path data to geometry: curves are sampled (not collapsed to
        endpoints) and multiple subpaths are combined according to the fill
        rule, so compound paths with holes produce correct geometry.
        """
        path = parse_path(path_data)
        rings = []
        for subpath in path.continuous_subpaths():
            ring = self._subpath_to_ring(subpath)
            if ring is not None:
                rings.append(ring)

        if not rings:
            return None

        if fill_rule == "evenodd":
            geometry = rings[0][0]
            for ring, _ in rings[1:]:
                geometry = geometry.symmetric_difference(ring)
        else:
            geometry = self._combine_nonzero(rings)

        geometry = polygonal_part(geometry)
        if geometry is None or geometry.is_empty:
            return None
        return geometry

    def _combine_nonzero(self, rings: List[Tuple[BaseGeometry, float]]) -> BaseGeometry:
        """
        Approximate the nonzero fill rule using winding direction: subpaths
        winding like the dominant (largest) contour add area, opposite ones
        cut holes. Exact for the compound shapes design tools emit.
        """
        dominant_signed_area = max(rings, key=lambda item: abs(item[1]))[1]
        dominant_ccw = dominant_signed_area >= 0
        additive = [geom for geom, signed_area in rings if (signed_area >= 0) == dominant_ccw]
        subtractive = [geom for geom, signed_area in rings if (signed_area >= 0) != dominant_ccw]

        geometry = unary_union(additive)
        if subtractive:
            geometry = geometry.difference(unary_union(subtractive))
        return geometry

    def _subpath_to_ring(self, subpath) -> Optional[Tuple[BaseGeometry, float]]:
        """Sample one continuous subpath into (polygon, signed area of the raw ring)."""
        coords = self._subpath_coords(subpath)
        if len(coords) < 3:
            return None

        signed_area = self._signed_area(coords)
        ring = Polygon(coords)
        if not ring.is_valid:
            ring = polygonal_part(make_valid(ring))
        if ring is None or ring.is_empty or ring.area == 0:
            return None
        return ring, signed_area

    def _subpath_coords(self, subpath) -> List[Tuple[float, float]]:
        coords = [point for segment in subpath for point in self._sample_segment_points(segment)]
        return [*coords, (subpath.end.real, subpath.end.imag)]

    @staticmethod
    def _signed_area(coords: List[Tuple[float, float]]) -> float:
        """Shoelace signed area of a coordinate ring (sign encodes winding)."""
        area = 0.0
        count = len(coords)
        for i in range(count):
            x1, y1 = coords[i]
            x2, y2 = coords[(i + 1) % count]
            area += x1 * y2 - x2 * y1
        return area / 2.0

    def _sample_segment_points(self, segment) -> List[Tuple[float, float]]:
        """Return points along a segment, excluding its end point (the next segment provides it)."""
        if isinstance(segment, Line):
            return [(segment.start.real, segment.start.imag)]
        points = []
        for step in range(self.CURVE_SAMPLES):
            point = segment.point(step / self.CURVE_SAMPLES)
            points.append((point.real, point.imag))
        return points

    def _centerline(self, element) -> Optional[BaseGeometry]:
        """The line a stroke follows. Open paths stay open."""
        name = self._localname(element)
        if name == "line":
            return LineString(
                [
                    (self._length(element, "x1"), self._length(element, "y1")),
                    (self._length(element, "x2"), self._length(element, "y2")),
                ]
            )
        if name == "polyline":
            points = self._parse_points(element.get("points", ""))
            return LineString(points) if points and len(points) > 1 else None
        if name == "path":
            lines = [
                self._subpath_coords(subpath)
                for subpath in parse_path(element.get("d", "")).continuous_subpaths()
            ]
            return MultiLineString([coords for coords in lines if len(coords) > 1])
        polygon = self.convert_to_polygon(element)
        return polygon.boundary if polygon is not None else None
