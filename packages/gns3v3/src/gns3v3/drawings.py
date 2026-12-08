"""SVG for GNS3 drawings, and drawings found by name

A GNS3 drawing is an SVG document placed at (x, y, z) on the project canvas. GNS3 gives
drawings no name; tools that must find a drawing again (Ansible modules) store one in a
`data-name` attribute of the root <svg> element. GNS3 3.0 keeps the SVG exactly as sent;
editing the drawing in the GNS3 GUI rewrites the SVG and drops the name.

The builders return the SVG that the GNS3 GUI understands for its shape and text items.
"""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING, Any

from .errors import GNS3AmbiguousNameError

if TYPE_CHECKING:
    from .client import AsyncGNS3Client

NAME_ATTRIBUTE = "data-name"

# The root <svg ...> start tag; attribute values may contain ">"
_ROOT_TAG = re.compile(r"<svg\b((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.IGNORECASE)
_NAME = re.compile(r"\s+data-name\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE)


def _attr(value: object) -> str:
    """A value escaped for a double-quoted XML attribute"""
    return html.escape(str(value), quote=True)


def rectangle_svg(
    width: int,
    height: int,
    fill: str = "#ffffff",
    border: str = "#000000",
    border_width: int = 2,
) -> str:
    """A rectangle width x height, its top-left corner at the drawing's (x, y)"""
    return f"""<svg height="{height}" width="{width}">
  <rect fill="{_attr(fill)}" fill-opacity="1.0" height="{height}" width="{width}"
        stroke="{_attr(border)}" stroke-width="{border_width}" />
</svg>"""


def ellipse_svg(
    rx: int,
    ry: int,
    fill: str = "#ffffff",
    border: str = "#000000",
    border_width: int = 2,
) -> str:
    """An ellipse with radii rx, ry; its centre is at (x + rx, y + ry) of the drawing"""
    width = rx * 2
    height = ry * 2
    return f"""<svg height="{height}" width="{width}">
  <ellipse cx="{rx}" cy="{ry}" fill="{_attr(fill)}" fill-opacity="1.0"
           rx="{rx}" ry="{ry}" stroke="{_attr(border)}" stroke-width="{border_width}" />
</svg>"""


def line_svg(dx: int, dy: int, stroke: str = "#000000", stroke_width: int = 2) -> str:
    """A line from the drawing's (x, y) to (x + dx, y + dy); dx and dy may be negative"""
    width = abs(dx) + stroke_width
    height = abs(dy) + stroke_width
    # SVG coordinates start at 0: a line going left or up starts at the far side
    x1 = stroke_width // 2 if dx >= 0 else abs(dx) + stroke_width // 2
    y1 = stroke_width // 2 if dy >= 0 else abs(dy) + stroke_width // 2
    return f"""<svg height="{height}" width="{width}">
  <line stroke="{_attr(stroke)}" stroke-width="{stroke_width}" stroke-linecap="round"
        x1="{x1}" y1="{y1}" x2="{x1 + dx}" y2="{y1 + dy}" />
</svg>"""


def text_svg(
    text: str,
    font_size: int = 10,
    font_weight: str = "normal",
    font_family: str = "TypeWriter",
    color: str = "#000000",
) -> str:
    """A text label in one line

    The size matches what GNS3 computes for its TypeWriter monospace font: about
    0.9 x font_size per character wide and 2.4 x font_size high.
    """
    width = int(len(text) * font_size * 0.9)
    height = int(font_size * 2.4)
    body = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        f'<svg width="{width}" height="{height}"><text font-family="{_attr(font_family)}" '
        f'font-size="{font_size}" font-weight="{_attr(font_weight)}" fill="{_attr(color)}" '
        f'fill-opacity="1.0">{body}</text></svg>'
    )


def drawing_name(svg: str) -> str | None:
    """The name stored in the SVG's root element, or None"""
    root = _ROOT_TAG.search(svg or "")
    if root is None:
        return None
    match = _NAME.search(root.group(1))
    if match is None:
        return None
    value = match.group(1) if match.group(1) is not None else match.group(2)
    return html.unescape(value)


def set_drawing_name(svg: str, name: str | None) -> str:
    """The SVG with `name` stored in its root element (None removes the name)

    Raises ValueError when the text has no <svg> element.
    """
    root = _ROOT_TAG.search(svg)
    if root is None:
        raise ValueError("not an SVG document: no <svg> element")
    attributes = _NAME.sub("", root.group(1))
    if name is not None:
        attributes = f' {NAME_ATTRIBUTE}="{_attr(name)}"' + attributes
    return svg[: root.start()] + f"<svg{attributes}>" + svg[root.end() :]


def named_drawings(drawings: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """Drawings whose SVG carries this name"""
    return [d for d in drawings if drawing_name(str(d.get("svg", ""))) == name]


async def find_drawing(
    client: AsyncGNS3Client, project_id: str, name: str
) -> dict[str, Any] | None:
    """The project's drawing with this name, or None (GNS3AmbiguousNameError if several)"""
    matches = named_drawings(await client.get_drawings(project_id), name)
    if len(matches) > 1:
        raise GNS3AmbiguousNameError("drawing", name, matches)
    return matches[0] if matches else None
