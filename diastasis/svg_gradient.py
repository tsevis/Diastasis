"""Gradients, resolved into canvas coordinates so they survive cutting and regrouping."""

import hashlib
import logging
import math
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Dict, List, Optional, Tuple

import numpy as np

from .color_utils import parse_alpha, parse_color, rgb_to_hex
from .svg_geometry import GeometryReader, matrix_to_affine, parse_svg_length
from .svg_style import localname
from .svg_use import XLINK_HREF, reference_id

logger = logging.getLogger(__name__)

RGB = Tuple[int, int, int]
_COORDINATES = {
    "linearGradient": (("x1", "0%"), ("y1", "0%"), ("x2", "100%"), ("y2", "0%")),
    "radialGradient": (("cx", "50%"), ("cy", "50%"), ("r", "50%"), ("fx", ""), ("fy", ""), ("fr", "0%")),
}


@dataclass(frozen=True)
class Stop:
    offset: float
    rgb: RGB
    alpha: float = 1.0


@dataclass(frozen=True)
class Gradient:
    kind: str
    coordinates: Tuple[Tuple[str, float], ...]
    matrix: Tuple[float, ...]  # a b c d e f, as SVG writes it
    spread: str
    stops: Tuple[Stop, ...]

    @cached_property
    def paint_id(self) -> str:
        """Equal gradients share an id, so each is defined once per file."""
        return "paint-" + hashlib.sha256(repr(self).encode()).hexdigest()[:12]

    @property
    def is_translucent(self) -> bool:
        return any(stop.alpha < 1.0 for stop in self.stops)

    def average(self) -> RGB:
        count = len(self.stops)
        red, green, blue = (round(sum(stop.rgb[i] for stop in self.stops) / count) for i in range(3))
        return red, green, blue

    def with_stops(self, stops: List[Stop]) -> "Gradient":
        return replace(self, stops=tuple(stops))

    def markup(self) -> str:
        coordinates = " ".join(f'{name}="{value:.10g}"' for name, value in self.coordinates)
        matrix = " ".join(f"{value:.10g}" for value in self.matrix)
        stops = "".join(
            f'<stop offset="{stop.offset:.6g}" stop-color="{rgb_to_hex(stop.rgb)}"'
            + (f' stop-opacity="{stop.alpha:.6g}"' if stop.alpha < 1.0 else "")
            + "/>"
            for stop in self.stops
        )
        return (
            f'<{self.kind} id="{self.paint_id}" gradientUnits="userSpaceOnUse" {coordinates} '
            f'gradientTransform="matrix({matrix})" spreadMethod="{self.spread}">{stops}</{self.kind}>'
        )


class GradientReader:
    def __init__(self, reader: GeometryReader, ids: Dict, viewport: Tuple[float, float]) -> None:
        self._reader = reader
        self._ids = ids
        self._viewport = viewport
        self._known_stops: Dict = {}

    def read(self, gradient_id: str, bounds, to_canvas: np.ndarray) -> Optional[Gradient]:
        """
        The gradient as painted on a shape with these user-space bounds, or
        None when there is no such gradient or nothing to draw it on.
        """
        chain = self._template_chain(gradient_id)
        if not chain or bounds is None:
            return None
        kind = localname(chain[0])
        stops = next((stops for stops in map(self._stops_of, chain) if stops), None)
        if stops is None:
            return None

        in_box = (self._attribute(chain, "gradientUnits") or "objectBoundingBox") != "userSpaceOnUse"
        matrix = to_canvas
        if in_box:
            x0, y0, x1, y1 = bounds
            if x1 <= x0 or y1 <= y0:
                return None
            matrix = matrix @ np.array([[x1 - x0, 0.0, x0], [0.0, y1 - y0, y0], [0.0, 0.0, 1.0]])
        matrix = matrix @ self._reader.parse_transform(self._attribute(chain, "gradientTransform") or "")
        a, b, d, e, x, y = matrix_to_affine(matrix)
        values = {
            name: self._coordinate(self._attribute(chain, name) or default, name, in_box)
            for name, default in _COORDINATES[kind]
        }
        if kind == "radialGradient":
            values["fx"] = values["cx"] if self._attribute(chain, "fx") is None else values["fx"]
            values["fy"] = values["cy"] if self._attribute(chain, "fy") is None else values["fy"]
        if not all(map(math.isfinite, (*values.values(), a, b, d, e, x, y))):
            return None
        spread = self._attribute(chain, "spreadMethod") or "pad"
        return Gradient(
            kind=kind,
            coordinates=tuple(values.items()),
            matrix=(a, d, b, e, x, y),
            spread=spread if spread in ("pad", "reflect", "repeat") else "pad",
            stops=stops,
        )

    def _template_chain(self, gradient_id: str) -> List:
        """The gradient followed by the ones it inherits from through href."""
        chain: List = []
        current: Optional[str] = gradient_id
        while current is not None:
            element = self._ids.get(current)
            if element is None or localname(element) not in _COORDINATES or element in chain:
                break
            chain.append(element)
            current = reference_id(element.get("href") or element.get(XLINK_HREF))
        return chain

    @staticmethod
    def _attribute(chain: List, name: str) -> Optional[str]:
        return next((element.get(name) for element in chain if element.get(name) is not None), None)

    def _coordinate(self, value: str, name: str, in_box: bool) -> float:
        return parse_svg_length(value, name, (1.0, 1.0) if in_box else self._viewport)

    def _stops_of(self, gradient) -> Tuple[Stop, ...]:
        if gradient not in self._known_stops:
            self._known_stops[gradient] = tuple(self._stops(gradient))
        return self._known_stops[gradient]

    def _stops(self, gradient) -> List[Stop]:
        stops: List[Stop] = []
        for element in gradient:
            if localname(element) != "stop":
                continue
            color = self._reader._own_paint(element, "stop-color") or "#000000"
            if color.strip().lower() == "currentcolor":
                color = self._reader._effective_paint(element, "color") or "#000000"
            opacity = parse_opacity(self._reader._own_paint(element, "stop-opacity")) * parse_alpha(color)
            offset = parse_opacity(element.get("offset") or "0")
            floor = stops[-1].offset if stops else 0.0
            stops.append(Stop(max(offset, floor), parse_color(color) or (0, 0, 0), opacity))
        return stops


def parse_opacity(value: Optional[str]) -> float:
    """A number or percentage clamped to 0..1; anything unreadable is opaque."""
    text = (value or "").strip()
    try:
        number = float(text[:-1]) / 100.0 if text.endswith("%") else float(text)
    except ValueError:
        return 1.0
    return min(1.0, max(0.0, number)) if math.isfinite(number) else 1.0
