"""CSS cascade and inheritance: what value a property has on an SVG element."""

import re
from typing import Dict, Optional, Sequence, Tuple

from .svg_css import CssRule, Declaration, cascade, parse_css, parse_declaration


def localname(element) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


class StyleResolver:
    """Resolves properties for one document; load_styles() must run first."""

    def __init__(self) -> None:
        self._css_rules: Sequence[CssRule] = ()
        self._css_ids: frozenset = frozenset()
        self._css_cache: Dict[Tuple, Dict[str, Declaration]] = {}

    def load_styles(self, root) -> None:
        self._css_rules = parse_css("\n".join("".join(style.itertext()) for style in root.iter("{*}style")))
        self._css_ids = frozenset(rule.element_id for rule in self._css_rules if rule.element_id)
        self._css_cache = {}

    _localname = staticmethod(localname)

    def _style_property(self, style: Optional[str], prop: str) -> Optional[str]:
        """Read one property value out of an inline style attribute."""
        if not style:
            return None
        match = re.search(rf"(?:^|;)\s*{prop}\s*:\s*([^;]+)", style, flags=re.IGNORECASE)
        return match.group(1).strip() if match else None

    def _css_declarations(self, element) -> Dict[str, Declaration]:
        """Stylesheet declarations for an element, shared by all with the same tag, id and class."""
        element_id = element.get("id")
        key = (
            self._localname(element),
            element_id if element_id in self._css_ids else None,
            element.get("class") or "",
        )
        if key not in self._css_cache:
            self._css_cache[key] = cascade(self._css_rules, key[0], key[1], key[2].split())
        return self._css_cache[key]

    def _own_paint(self, element, prop: str) -> Optional[str]:
        """
        The element's own value for a paint property. Per the CSS cascade,
        the inline style overrides the stylesheet, which overrides the
        presentation attribute.
        """
        inline = parse_declaration(self._style_property(element.get("style"), prop) or "")
        sheet = self._css_declarations(element).get(prop) if self._css_rules else None
        if sheet and sheet.value and (not inline.value or (sheet.important and not inline.important)):
            value = sheet.value
        else:
            value = inline.value or element.get(prop)
        if value and value.strip().lower() == "inherit":
            return None
        return value

    def _effective_paint(self, element, prop: str) -> Optional[str]:
        """
        Resolve a paint property with SVG inheritance: the element's own
        value wins, otherwise the nearest ancestor that sets it.
        """
        node = element
        while node is not None:
            if isinstance(node.tag, str):
                value = self._own_paint(node, prop)
                if value is not None:
                    return value
            node = node.getparent()
        return None

    def _resolved_color(self, element, prop: str) -> Optional[str]:
        """A paint value with currentColor replaced by the inherited color property."""
        value = self._effective_paint(element, prop)
        if value and value.strip().lower() == "currentcolor":
            return self._effective_paint(element, "color") or "#000000"
        return value

    def _element_fill_rule(self, element) -> str:
        """The element's effective fill-rule; SVG defaults to nonzero."""
        rule = self._effective_paint(element, "fill-rule")
        return "evenodd" if rule and rule.strip().lower() == "evenodd" else "nonzero"
