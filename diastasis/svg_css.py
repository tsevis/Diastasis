"""
The part of CSS that design tools write into SVG <style> blocks.

Illustrator, Inkscape and Figma put paint in rules keyed by a tag, a class or
an id (`.cls-1{fill:#f00}`). Those simple selectors are matched here, with
their specificity. Combinators, pseudo-classes and at-rules are not: they are
skipped and logged, never half-applied.
"""

import logging
import re
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_SIMPLE_SELECTOR = re.compile(r"^(?P<tag>\*|[A-Za-z][\w-]*)?(?P<rest>(?:[.#][\w-]+)*)$")
_IMPORTANT = re.compile(r"!\s*important\s*$", flags=re.IGNORECASE)


class Declaration(NamedTuple):
    value: str
    important: bool


class CssRule(NamedTuple):
    tag: Optional[str]
    element_id: Optional[str]
    classes: Tuple[str, ...]
    declarations: Dict[str, Declaration]

    @property
    def specificity(self) -> Tuple[int, int, int]:
        return (int(self.element_id is not None), len(self.classes), int(self.tag is not None))

    def matches(self, tag: str, element_id: Optional[str], classes: Sequence[str]) -> bool:
        return (
            (self.tag is None or self.tag == tag)
            and (self.element_id is None or self.element_id == element_id)
            and all(name in classes for name in self.classes)
        )


def parse_declaration(value: str) -> Declaration:
    text = value.strip()
    match = _IMPORTANT.search(text)
    return Declaration(text[: match.start()].strip(), True) if match else Declaration(text, False)


def _strip_comments(css: str) -> str:
    """Remove comments; an unclosed one runs to the end, as in CSS."""
    kept = []
    position = 0
    while (start := css.find("/*", position)) != -1:
        kept.append(css[position:start])
        end = css.find("*/", start + 2)
        if end == -1:
            return "".join(kept)
        position = end + 2
    return "".join([*kept, css[position:]])


def _blocks(css: str) -> List[Tuple[str, str]]:
    """Split into top-level (prelude, body) pairs, keeping nested blocks whole."""
    blocks = []
    depth = start = body_start = 0
    prelude = ""
    for position, char in enumerate(css):
        if char == "{":
            if depth == 0:
                prelude, body_start = css[start:position], position + 1
            depth += 1
        elif char == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                blocks.append((prelude.strip(), css[body_start:position]))
                start = position + 1
        elif char == ";" and depth == 0:  # @import ...; / @charset ...;
            start = position + 1
    return blocks


def _declarations(body: str) -> Dict[str, Declaration]:
    pairs = (part.split(":", 1) for part in body.split(";") if ":" in part)
    return {name.strip().lower(): parse_declaration(value) for name, value in pairs}


def _parse_selector(selector: str, declarations: Dict[str, Declaration]) -> Optional[CssRule]:
    match = _SIMPLE_SELECTOR.match(selector)
    if not selector or not match:
        return None
    parts = re.findall(r"[.#][\w-]+", match.group("rest"))
    ids = [part[1:] for part in parts if part[0] == "#"]
    if len(ids) > 1:
        return None
    tag = match.group("tag")
    return CssRule(
        tag=None if tag == "*" else tag,
        element_id=ids[0] if ids else None,
        classes=tuple(part[1:] for part in parts if part[0] == "."),
        declarations=declarations,
    )


def parse_css(css: str) -> List[CssRule]:
    """Parse a stylesheet into rules ordered weakest first."""
    rules: List[CssRule] = []
    for prelude, body in _blocks(_strip_comments(css).replace("<!--", "").replace("-->", "")):
        if prelude.startswith("@"):
            logger.warning("Skipped CSS at-rule: %s", prelude[:80])
            continue
        declarations = _declarations(body)
        for selector in (part.strip() for part in prelude.split(",")):
            rule = _parse_selector(selector, declarations)
            if rule is None:
                logger.warning("Skipped unsupported CSS selector: %s", selector[:80])
            else:
                rules.append(rule)
    return sorted(rules, key=lambda rule: rule.specificity)  # stable: later rules win ties


def cascade(
    rules: Sequence[CssRule], tag: str, element_id: Optional[str], classes: Sequence[str]
) -> Dict[str, Declaration]:
    """The winning declaration for each property the stylesheet sets on an element."""
    winners: Dict[str, Declaration] = {}
    for rule in rules:  # weakest first
        if not rule.matches(tag, element_id, classes):
            continue
        for name, declaration in rule.declarations.items():
            if declaration.important or name not in winners or not winners[name].important:
                winners[name] = declaration
    return winners
