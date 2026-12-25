"""What an element is painted with: a solid color or gradient, and its opacity."""

import logging
import re
from typing import Dict, NamedTuple, Optional, Tuple

import numpy as np
from shapely.geometry.base import BaseGeometry

from .color_utils import parse_alpha, parse_color, rgb_to_hex
from .svg_clip import url_reference
from .svg_geometry import GeometryReader
from .svg_gradient import Gradient, GradientReader, parse_opacity
from .svg_style import localname

logger = logging.getLogger(__name__)

NO_PAINT = ("none", "transparent")
_UNREADABLE_PATTERN = "#808080"


class Paint(NamedTuple):
    fill: str
    gradient: Optional[Gradient] = None
    opacity: Optional[float] = None  # None when opaque


class PaintReader:
    def __init__(self, reader: GeometryReader, ids: Dict, viewport: Tuple[float, float]) -> None:
        self._reader = reader
        self._ids = ids
        self._gradients = GradientReader(reader, ids, viewport)

    def paint(self, element, prop: str, area: BaseGeometry, to_canvas: np.ndarray) -> Optional[Paint]:
        """The fill or stroke of an element, or None when it shows nothing."""
        default = "#000000" if prop == "fill" else "none"
        color = (self._reader._resolved_color(element, prop) or default).strip()
        gradient = None
        if color.lower().startswith("url("):
            reference = url_reference(color)
            gradient = self._gradients.read(reference, area.bounds, to_canvas) if reference else None
            color = f"url(#{gradient.paint_id})" if gradient else self._substitute(reference, color)
        if color.lower() in NO_PAINT:
            return None

        opacity = self._opacity(element, prop) * parse_alpha(color)
        if opacity <= 0.0:
            return None
        rgb = parse_color(color)
        if parse_alpha(color) < 1.0 and rgb is not None:
            color = rgb_to_hex(rgb)  # the alpha moves into opacity
        return Paint(color, gradient, opacity if opacity < 1.0 else None)

    def _opacity(self, element, prop: str) -> float:
        """The element's paint opacity times the opacity of every group around it."""
        opacity = parse_opacity(self._reader._effective_paint(element, f"{prop}-opacity"))
        node = element
        while node is not None:
            if isinstance(node.tag, str):
                opacity *= parse_opacity(self._reader._own_paint(node, "opacity"))
            node = node.getparent()
        return opacity

    def _substitute(self, reference: Optional[str], value: str) -> str:
        """A solid color for a url() paint that cannot be drawn."""
        fallback = re.sub(r"^url\([^)]*\)", "", value, flags=re.IGNORECASE).strip()
        if fallback:
            return fallback
        server = self._ids.get(reference) if reference else None
        if server is None:
            return "none"  # what SVG prescribes for a missing paint server
        logger.warning("Replaced the <%s> #%s with a solid color", localname(server), reference)
        for node in server.iter():
            if isinstance(node.tag, str):
                for prop in ("stop-color", "fill", "stroke"):
                    color = self._reader._own_paint(node, prop)
                    rgb = parse_color(color)
                    if rgb is not None:
                        return rgb_to_hex(rgb)
        return _UNREADABLE_PATTERN
