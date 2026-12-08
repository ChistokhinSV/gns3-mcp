"""GM-126: drawing SVG and names, node setting diffs, computes, create_project(project_id)"""

import json

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import GNS3AmbiguousNameError
from gns3v3.drawings import (
    drawing_name,
    ellipse_svg,
    line_svg,
    rectangle_svg,
    set_drawing_name,
    text_svg,
)
from gns3v3.nodes import changed_properties, node_property

P = "/v3/projects/p-1"


class TestBuilders:
    def test_text_size_follows_font(self) -> None:
        svg = text_svg("R1 <core>", font_size=10)
        assert svg.startswith('<svg width="81" height="24">')
        assert ">R1 &lt;core&gt;</text>" in svg

    def test_attribute_values_are_escaped(self) -> None:
        svg = rectangle_svg(10, 10, fill='red" onload="x')
        assert 'fill="red&quot; onload=&quot;x"' in svg

    def test_line_going_left_starts_on_the_far_side(self) -> None:
        svg = line_svg(-100, 0, stroke_width=2)
        assert 'x1="101"' in svg and 'x2="1"' in svg
        assert 'width="102"' in svg

    def test_ellipse_box_is_twice_the_radii(self) -> None:
        assert '<svg height="40" width="100">' in ellipse_svg(50, 20)


class TestNames:
    def test_set_then_read(self) -> None:
        svg = set_drawing_name(text_svg("hi"), 'core "A" & B')
        assert svg.startswith('<svg data-name="core &quot;A&quot; &amp; B" width=')
        assert drawing_name(svg) == 'core "A" & B'

    def test_replace_and_remove(self) -> None:
        svg = set_drawing_name(set_drawing_name(rectangle_svg(5, 5), "old"), "new")
        assert drawing_name(svg) == "new" and svg.count("data-name") == 1
        assert drawing_name(set_drawing_name(svg, None)) is None

    def test_only_the_root_element_counts(self) -> None:
        svg = '<svg width="1"><g data-name="inner"/></svg>'
        assert drawing_name(svg) is None

    def test_single_quotes_and_gt_in_values(self) -> None:
        assert drawing_name("<svg title='a>b' data-name='x'><text/></svg>") == "x"

    def test_not_svg(self) -> None:
        assert drawing_name("plain text") is None
        with pytest.raises(ValueError):
            set_drawing_name("plain text", "x")


async def test_find_drawing(fake: FakeGNS3) -> None:
    drawings = [
        {"drawing_id": "d1", "svg": set_drawing_name(text_svg("a"), "lbl")},
        {"drawing_id": "d2", "svg": text_svg("b")},
    ]
    fake.routes[("GET", f"{P}/drawings")] = (200, drawings)
    async with fake.client() as gns3:
        found = await gns3.find_drawing("p-1", "lbl")
        assert found is not None and found["drawing_id"] == "d1"
        assert await gns3.find_drawing("p-1", "other") is None
        fake.routes[("GET", f"{P}/drawings")] = (
            200,
            drawings + [dict(drawings[0], drawing_id="d3")],
        )
        with pytest.raises(GNS3AmbiguousNameError):
            await gns3.find_drawing("p-1", "lbl")


class TestNodeSettings:
    NODE = {
        "node_type": "qemu",
        "console_type": "telnet",
        "x": 10,
        "properties": {"ram": 1024, "adapters": 2},
    }

    def test_read_where_gns3_keeps_it(self) -> None:
        assert node_property(self.NODE, "console_type") == "telnet"
        assert node_property(self.NODE, "ram") == 1024
        assert node_property(self.NODE, "missing", "dflt") == "dflt"

    def test_iou_adapters(self) -> None:
        iou = {"node_type": "iou", "properties": {"ethernet_adapters": 4}}
        assert node_property(iou, "adapters") == 4
        assert changed_properties(iou, {"adapters": 4}) == {}

    def test_only_differences(self) -> None:
        wanted = {"ram": 1024, "adapters": 4, "console_type": "telnet", "x": 20}
        assert changed_properties(self.NODE, wanted) == {"adapters": 4, "x": 20}

    def test_unknown_setting_counts_as_changed(self) -> None:
        assert changed_properties(self.NODE, {"nonsense": None}) == {"nonsense": None}


async def test_get_computes(fake: FakeGNS3) -> None:
    fake.routes[("GET", "/v3/computes")] = (200, [{"compute_id": "local", "connected": True}])
    async with fake.client() as gns3:
        assert (await gns3.get_computes())[0]["compute_id"] == "local"


async def test_create_project_with_id(fake: FakeGNS3) -> None:
    fake.routes[("POST", "/v3/projects")] = (201, {"project_id": "u-1", "name": "lab"})
    async with fake.client() as gns3:
        await gns3.create_project("lab", project_id="u-1")
        assert json.loads(fake.requests[-1].content) == {"name": "lab", "project_id": "u-1"}
        await gns3.create_project("lab")
        assert json.loads(fake.requests[-1].content) == {"name": "lab"}


async def test_node_files_binary_and_quoted(fake: FakeGNS3, tmp_path) -> None:
    path = f"{P}/nodes/n-1/files/etc/my file.conf"  # the fake matches decoded paths
    fake.routes[("POST", path)] = (201, None)
    fake.routes[("GET", path)] = lambda r: httpx.Response(200, content=b"\x00\x01data")
    async with fake.client() as gns3:
        await gns3.write_node_file("p-1", "n-1", "etc/my file.conf", b"\x00\x01data")
        assert fake.requests[-1].headers["Content-Type"] == "application/octet-stream"
        assert fake.requests[-1].url.raw_path.endswith(b"/etc/my%20file.conf")
        await gns3.write_node_file("p-1", "n-1", "etc/my file.conf", "text")
        assert fake.requests[-1].headers["Content-Type"] == "text/plain"
        written = await gns3.download_node_file("p-1", "n-1", "etc/my file.conf", tmp_path / "f")
        assert written == 6 and (tmp_path / "f").read_bytes() == b"\x00\x01data"
