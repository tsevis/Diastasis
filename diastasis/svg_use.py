"""
Rewrites <use> and nested <svg> as plain groups.

Once every reference is an ordinary <g>, paint inheritance, transforms and
clipping work for referenced content without any special case elsewhere.
"""

import logging
from copy import deepcopy
from typing import Dict, Optional, Tuple

from lxml import etree

from .svg_geometry import VIEWPORT_ATTRIBUTE, nearest_viewport, parse_svg_length, parse_viewbox
from .svg_style import StyleResolver, localname

logger = logging.getLogger(__name__)

XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_GROUP = "{http://www.w3.org/2000/svg}g"
_CLIP = "{http://www.w3.org/2000/svg}clipPath"
_RECT = "{http://www.w3.org/2000/svg}rect"
_PLACEMENT = ("href", XLINK_HREF, "x", "y", "width", "height", "transform", "viewBox", "preserveAspectRatio")

# Nested references multiply: ten levels of ten is 10^10 shapes from a tiny file.
MAX_CLONED_ELEMENTS = 200_000
MAX_REFERENCE_DEPTH = 32
# Deeper than any parsed file (libxml2 stops at 256), within Python's recursion limit.
MAX_TREE_DEPTH = 400


def reference_id(value: Optional[str]) -> Optional[str]:
    """The id in a local "#id" reference; None for external files."""
    text = (value or "").strip()
    return text[1:] if text.startswith("#") and len(text) > 1 else None


def element_ids(root) -> Dict[str, "etree._Element"]:
    """Map id -> element; the first occurrence wins, as in getElementById."""
    ids: Dict[str, etree._Element] = {}
    for element in root.iter():
        if isinstance(element.tag, str) and element.get("id"):
            ids.setdefault(element.get("id"), element)
    return ids


def viewport_transform(element, width: float, height: float) -> str:
    """The transform fitting an element's viewBox into a width x height viewport."""
    viewbox = parse_viewbox(element)
    if viewbox is None or width <= 0 or height <= 0:
        return ""
    min_x, min_y, box_width, box_height = viewbox
    scale_x, scale_y = width / box_width, height / box_height
    fit = (element.get("preserveAspectRatio") or "xMidYMid meet").split()
    if fit[0] == "none":
        return f"scale({scale_x!r} {scale_y!r}) translate({-min_x!r} {-min_y!r})"
    scale = max(scale_x, scale_y) if "slice" in fit else min(scale_x, scale_y)
    share_x = 0.0 if "xMin" in fit[0] else 1.0 if "xMax" in fit[0] else 0.5
    share_y = 0.0 if "YMin" in fit[0] else 1.0 if "YMax" in fit[0] else 0.5
    offset_x = (width - box_width * scale) * share_x
    offset_y = (height - box_height * scale) * share_y
    return f"translate({offset_x!r} {offset_y!r}) scale({scale!r}) translate({-min_x!r} {-min_y!r})"


class _Expander:
    def __init__(self, root, viewport: Tuple[float, float]) -> None:
        self._styles = StyleResolver()
        self._styles.load_styles(root)
        self._ids = element_ids(root)
        self._viewport = viewport
        self._cloned = 0
        self._clips = 0

    def expand(self, node, chain: Tuple[str, ...] = (), depth: int = 0) -> None:
        if depth >= MAX_TREE_DEPTH:
            logger.warning("Skipped content nested more than %d levels deep", MAX_TREE_DEPTH)
            del node[:]
            return
        for child in list(node):
            name = localname(child)
            if name == "use":
                target_id = reference_id(child.get("href") or child.get(XLINK_HREF))
                group = self._instantiate(child, target_id, chain)
                if group is None:
                    node.remove(child)
                else:
                    node.replace(child, group)
                    self.expand(group, (*chain, target_id or ""), depth + 1)
            elif name == "svg":
                # A copy, so a <use> of this element still finds its content.
                group = self._as_group(deepcopy(child), child, viewport=self._viewport_at(child))
                node.replace(child, group)
                self.expand(group, chain, depth + 1)
            else:
                self.expand(child, chain, depth + 1)

    def _instantiate(self, use, target_id: Optional[str], chain: Tuple[str, ...]):
        target = self._ids.get(target_id) if target_id else None
        if target is None:
            logger.warning("Skipped a <use> whose target is not in the file")
            return None
        if target_id in chain or len(chain) >= MAX_REFERENCE_DEPTH or target in use.iterancestors():
            logger.warning("Skipped a circular or too deeply nested <use> of #%s", target_id)
            return None
        if self._cloned > MAX_CLONED_ELEMENTS:
            return None
        self._cloned += sum(1 for _ in target.iter())
        if self._cloned > MAX_CLONED_ELEMENTS:
            logger.warning("Skipped <use> of #%s: the file expands to too many shapes", target_id)
            return None

        clone = deepcopy(target)
        clone.tail = None
        if localname(target) in ("symbol", "svg"):
            clone = self._as_group(clone, use, viewport=self._viewport_at(use), inside_use=True)
        group = etree.Element(_GROUP)
        for name, value in use.attrib.items():
            if name not in _PLACEMENT:
                group.set(name, value)
        x, y = (self._length(use, name) for name in ("x", "y"))
        group.set("transform", f"{use.get('transform') or ''} translate({x!r} {y!r})".strip())
        group.append(clone)
        return group

    def _as_group(self, element, sized_by, viewport: Tuple[float, float], inside_use: bool = False):
        """
        An <svg> or <symbol> as nested <g>s doing the work of its viewport:
        its own attributes, then position and clipping, then the viewBox fit.
        """
        width, height = (
            parse_svg_length(source.get(name), name, viewport)
            if (source := self._sized(name, sized_by, element)) is not None
            else full
            for name, full in zip(("width", "height"), viewport)
        )
        x, y = (
            (0.0, 0.0)
            if inside_use
            else (parse_svg_length(element.get(name, 0), name, viewport) for name in ("x", "y"))
        )
        outer = etree.Element(_GROUP)
        for name, value in element.attrib.items():
            if name not in _PLACEMENT:
                outer.set(name, value)
        outer.set("transform", element.get("transform") or "")

        frame = etree.SubElement(outer, _GROUP)
        frame.set("transform", f"translate({x!r} {y!r})")
        overflow = (self._styles._own_paint(element, "overflow") or "hidden").strip().lower()
        if overflow not in ("visible", "auto"):
            frame.set("clip-path", f"url(#{self._add_clip(outer, width, height)})")

        content = etree.SubElement(frame, _GROUP)
        content.set("transform", viewport_transform(element, width, height))
        viewbox = parse_viewbox(element)
        inner_width, inner_height = viewbox[2:] if viewbox else (width, height)
        content.set(VIEWPORT_ATTRIBUTE, f"{inner_width!r} {inner_height!r}")
        for child in list(element):
            content.append(child)
        return outer

    def _add_clip(self, parent, width: float, height: float) -> str:
        """Define a clipPath for a viewport of this size; returns its id."""
        while (clip_id := f"diastasis-viewport-{self._clips}") in self._ids:
            self._clips += 1
        self._clips += 1
        clip = etree.SubElement(parent, _CLIP, id=clip_id)
        etree.SubElement(clip, _RECT, width=repr(max(0.0, width)), height=repr(max(0.0, height)))
        return clip_id

    def _viewport_at(self, element) -> Tuple[float, float]:
        return nearest_viewport(element, None) or self._viewport

    @staticmethod
    def _sized(name: str, *elements):
        return next((element for element in elements if element.get(name) is not None), None)

    def _length(self, element, name: str) -> float:
        return parse_svg_length(element.get(name, 0), name, self._viewport_at(element))


def expand_references(root, viewport: Tuple[float, float]):
    """Return root with references expanded; the input tree is not modified."""
    nested = any(element is not root for element in root.iter("{*}svg"))
    if not nested and next(root.iter("{*}use"), None) is None:
        return root
    expanded = deepcopy(root)
    _Expander(expanded, viewport).expand(expanded)
    return expanded
