import logging
import math
import re
from typing import Dict, List, Optional, Tuple

import numpy as np
from lxml import etree
from shapely import affinity
from shapely.geometry.base import BaseGeometry

from .svg_clip import ClipResolver
from .svg_geometry import SHAPE_TAGS, GeometryReader, parse_viewbox
from .svg_paint import NO_PAINT, Paint, PaintReader
from .svg_use import element_ids, expand_references

logger = logging.getLogger(__name__)

DEFAULT_CANVAS = (800.0, 600.0)


class Shape:
    def __init__(self, id, geometry, metadata, d_attribute=None, native_shape=None):
        self.id = id
        self.geometry = geometry
        self.metadata = metadata
        self.d_attribute = d_attribute  # Store d_attribute if provided
        # Original element tag/attrs for lossless export, valid only while
        # the geometry is untouched (pipelines that alter geometry drop it).
        self.native_shape = native_shape


class SVGParser(GeometryReader):
    def __init__(self, include_strokes: bool = False):
        # When set, each shape's geometry becomes its painted footprint:
        # the fill area grown by half the (inherited) stroke width.
        super().__init__()
        self.include_strokes = include_strokes

    def load_svg(self, filepath: str) -> Tuple[List[Shape], float, float]:
        """Loads an SVG file and extracts shapes and dimensions."""
        tree = etree.parse(filepath)
        root = tree.getroot()
        shapes = self.extract_shapes(root)
        width, height = self.get_svg_dimensions(root)
        return shapes, width, height

    def get_svg_dimensions(self, root) -> Tuple[float, float]:
        """Get the canvas size in the shapes' coordinate system."""
        # Shape coordinates live in the viewBox coordinate system when one is
        # declared (width/height may carry physical units like mm), so the
        # viewBox must win for the canvas to match the analyzed geometry.
        viewbox = parse_viewbox(root)
        if viewbox is not None:
            return viewbox[2], viewbox[3]

        # A percentage is relative to the page the file is embedded in, which
        # is unknown here, so it falls back to the default like a missing size.
        width, height = (
            0.0
            if str(root.get(name, "0")).strip().endswith("%")
            else self.parse_dimension(root.get(name, "0"))
            for name in ("width", "height")
        )
        return width or DEFAULT_CANVAS[0], height or DEFAULT_CANVAS[1]

    # Content inside these containers is not rendered directly; it only
    # appears where a <use> references it.
    NON_RENDERED_CONTAINERS = {"defs", "symbol", "clipPath", "mask", "pattern", "marker"}

    # Attributes captured for lossless native re-emission per element kind.
    NATIVE_ATTRS = {
        "rect": ("x", "y", "width", "height", "rx", "ry"),
        "circle": ("cx", "cy", "r"),
        "ellipse": ("cx", "cy", "rx", "ry"),
        "polygon": ("points",),
        "polyline": ("points",),
    }

    def extract_shapes(self, root) -> List[Shape]:
        """Extracts shapes in paint (document) order, with references expanded."""
        viewport = self.get_svg_dimensions(root)
        root = expand_references(root, viewport)
        self.load_styles(root)
        self._viewport = viewport
        ids = element_ids(root)
        self._clips = ClipResolver(self, ids)
        self._paints = PaintReader(self, ids, viewport)
        viewbox = parse_viewbox(root)
        # The canvas is always exported from 0,0, so the artwork moves with it.
        offset = (-viewbox[0], -viewbox[1]) if viewbox else (0.0, 0.0)

        shapes: List[Shape] = []
        for element in root.iter(*(f"{{*}}{name}" for name in SHAPE_TAGS)):
            if self._is_rendered(element) and not self._is_hidden(element):
                shape = self._element_to_shape(element, len(shapes), offset)
                if shape is not None:
                    shapes.append(shape)
        return shapes

    def _element_to_shape(
        self, element, shape_id: int, canvas_offset: Tuple[float, float]
    ) -> Optional[Shape]:
        """Convert one element to a Shape in canvas space, or None if it paints nothing."""
        matrix = self.combined_transform(element)
        outline = self._painted_outline(element, canvas_offset, matrix)
        if outline is None:
            return None
        polygon, paint, stroked = outline

        polygon, transformed = self.apply_transform(polygon, matrix)
        if polygon is None or polygon.is_empty:
            return None
        if not all(map(math.isfinite, polygon.bounds)):
            logger.warning("Skipped a <%s> with non-finite coordinates", self._localname(element))
            return None
        polygon, clipped = self._clips.clip(element, polygon)
        if polygon is None:
            return None
        metadata = {**self.preserve_metadata(element), **paint._asdict()}
        moved = any(canvas_offset)
        if moved:
            # Original markup stays usable: export moves it by the same offset.
            polygon = affinity.translate(polygon, *canvas_offset)
            metadata["canvas-offset"] = canvas_offset

        localname = self._localname(element)
        d_attr = None
        native_shape = None
        # Original markup stays valid for export only while the geometry is
        # untouched, so exported elements always match the analyzed geometry.
        # A moved element would drag its canvas-space gradient along with it.
        if not (transformed or stroked or clipped or (moved and paint.gradient)):
            if localname == "path":
                d_attr = element.get("d", "")
            else:
                native_shape = self._native_shape(element, localname)
        return Shape(
            id=shape_id,
            geometry=polygon,
            metadata=metadata,
            d_attribute=d_attr,
            native_shape=native_shape,
        )

    def _painted_outline(
        self, element, canvas_offset: Tuple[float, float], matrix: np.ndarray
    ) -> Optional[Tuple[BaseGeometry, Paint, bool]]:
        """The area an element paints in its user space, its paint, and whether a stroke shaped it."""
        area = self.convert_to_polygon(element)
        to_canvas = self._transform_matrix("translate", list(canvas_offset)) @ matrix
        fill = self._paints.paint(element, "fill", area, to_canvas) if area is not None else None
        if area is not None and fill is not None:
            if self.include_strokes:
                # SVG paints the stroke in user space before transforms apply,
                # so the footprint must be grown before the transform.
                area, stroked = self._apply_stroke_footprint(area, element)
                return area, fill, stroked
            return area, fill, False

        # Nothing to fill: what is painted, if anything, is the stroke itself.
        outline = self._stroke_outline(element)
        if outline is None:
            return None
        stroke = self._paints.paint(element, "stroke", area if area is not None else outline, to_canvas)
        return (outline, stroke, True) if stroke is not None else None

    def _apply_stroke_footprint(self, geometry, element) -> Tuple[BaseGeometry, bool]:
        """
        Grow a geometry by half its effective stroke width so the analyzed
        area matches the painted footprint. Returns (geometry, was_grown).
        Round joins are a close approximation of SVG's default miter joins;
        acute corners may extend slightly further when actually rendered.
        """
        stroke_width = self._visible_stroke_width(element)
        if stroke_width <= 0:
            return geometry, False

        try:
            return geometry.buffer(stroke_width / 2.0), True
        except Exception as buffer_error:
            logger.warning("Could not grow stroke footprint: %s", buffer_error)
            return geometry, False

    def _visible_stroke_width(self, element) -> float:
        """The stroke width that is actually painted; 0 when there is no stroke."""
        stroke = self._effective_paint(element, "stroke")
        if not stroke or stroke.strip().lower() in NO_PAINT:
            return 0.0
        width_value = self._effective_paint(element, "stroke-width")
        width = self.parse_dimension(width_value) if width_value is not None else 1.0
        return width if math.isfinite(width) else 0.0

    def _stroke_outline(self, element) -> Optional[BaseGeometry]:
        """The area a stroke paints, for elements that have no filled area."""
        width = self._visible_stroke_width(element)
        if width <= 0:
            return None
        try:
            centerline = self._centerline(element)
            if centerline is None or centerline.is_empty:
                return None
            cap = (self._effective_paint(element, "stroke-linecap") or "").strip()
            join = (self._effective_paint(element, "stroke-linejoin") or "").strip()
            return centerline.buffer(
                width / 2.0,
                cap_style=cap if cap in ("round", "square") else "flat",
                join_style=join if join in ("round", "bevel") else "mitre",
                mitre_limit=4.0,  # SVG's default
            )
        except Exception as error:
            logger.warning("Could not outline the stroke of a <%s>: %s", self._localname(element), error)
            return None

    def _is_hidden(self, element) -> bool:
        """display:none on the element itself, or visibility resolving to hidden."""
        if (self._own_paint(element, "display") or "").strip().lower() == "none":
            return True
        visibility = self._effective_paint(element, "visibility") or ""
        return visibility.strip().lower() in ("hidden", "collapse")

    def _is_rendered(self, element) -> bool:
        """False inside defs/symbol/clipPath/mask/pattern/marker or a display:none container."""
        if (self._own_paint(element, "display") or "").strip().lower() == "none":
            return False
        node = element.getparent()
        while node is not None:
            if isinstance(node.tag, str):
                if self._localname(node) in self.NON_RENDERED_CONTAINERS:
                    return False
                if (self._own_paint(node, "display") or "").strip().lower() == "none":
                    return False
            node = node.getparent()
        return True

    # Plain unitless numbers and point lists: the only attribute values the
    # analyzer interprets identically to an SVG renderer.
    _PLAIN_NUMBER = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")

    _PLAIN_POINTS = re.compile(r"^[\s,0-9eE+.\-]+$")

    def _native_shape(self, element, localname: str) -> Optional[Dict]:
        """Capture original tag/attrs for lossless export of basic shapes."""
        attr_names = self.NATIVE_ATTRS.get(localname)
        if not attr_names:
            return None
        attrs = {name: element.get(name) for name in attr_names if element.get(name) is not None}
        # Unit-suffixed values (10mm, 50%) are analyzed as bare numbers, so
        # re-emitting them verbatim would not match the analyzed geometry.
        for name, value in attrs.items():
            pattern = self._PLAIN_POINTS if name == "points" else self._PLAIN_NUMBER
            if not pattern.match(value.strip()):
                return None
        tag = "polygon" if localname == "polyline" else localname
        return {"tag": tag, "attrs": attrs}

    def preserve_metadata(self, element) -> Dict:
        """Preserves relevant metadata, resolving inherited paint properties."""
        return {
            "style": element.get("style"),
            "transform": element.get("transform"),
            "id": element.get("id"),
            "fill": self._resolved_color(element, "fill") or "#000000",  # SVG's initial value
            "fill-rule": self._effective_paint(element, "fill-rule"),
            "stroke": self._resolved_color(element, "stroke"),
            "stroke-width": self._effective_paint(element, "stroke-width"),
        }
