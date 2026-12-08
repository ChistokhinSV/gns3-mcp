"""gns3v3.images: which templates use an image, what prune would delete (GM-124)"""

import json

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import GNS3AmbiguousNameError
from gns3v3.images import (
    image_matches,
    template_image_refs,
    templates_using_image,
    unused_images,
)

# As GNS3 3.0.6 lists them: bare file names in templates, absolute paths on images
IMAGES = [
    {"filename": "vios.qcow2", "path": "/opt/gns3/images/QEMU/vios.qcow2", "image_type": "qemu"},
    {"filename": "empty8G.qcow2", "path": "/opt/gns3/images/QEMU/empty8G.qcow2"},
    {"filename": "disk.qcow2", "path": "/opt/gns3/images/QEMU/vendor/disk.qcow2"},
    {"filename": "disk.qcow2", "path": "/opt/gns3/images/QEMU/other/disk.qcow2"},
    {"filename": "c7200.image", "path": "/opt/gns3/images/IOS/c7200.image"},
    {"filename": "l2.bin", "path": "/opt/gns3/images/IOU/l2.bin"},
]
TEMPLATES = [
    {"name": "IOSv", "template_type": "qemu", "hda_disk_image": "vios.qcow2", "hdb_disk_image": ""},
    {"name": "Vendor", "template_type": "qemu", "hda_disk_image": "vendor/disk.qcow2"},
    {"name": "7200", "template_type": "dynamips", "image": "c7200.image"},
    {"name": "IOU", "template_type": "iou", "path": "l2.bin"},
    # a Docker image name is no file in the images folder, even if it matches one
    {"name": "web", "template_type": "docker", "image": "empty8G.qcow2"},
    {"name": "PC", "template_type": "vpcs"},
]


def test_template_image_refs_skips_empty_and_docker() -> None:
    assert template_image_refs(TEMPLATES[0]) == {"hda_disk_image": "vios.qcow2"}
    assert template_image_refs(TEMPLATES[4]) == {}
    assert template_image_refs(TEMPLATES[5]) == {}


@pytest.mark.parametrize(
    ("ref", "index", "expected"),
    [
        ("vios.qcow2", 0, True),
        ("/opt/gns3/images/QEMU/vios.qcow2", 0, True),
        ("vendor/disk.qcow2", 2, True),
        ("vendor\\disk.qcow2", 2, True),
        ("vendor/disk.qcow2", 3, False),
        ("dor/disk.qcow2", 2, False),  # a folder name, not a part of one
        ("", 0, False),
    ],
)
def test_image_matches(ref: str, index: int, expected: bool) -> None:
    assert image_matches(IMAGES[index], ref) is expected


def test_templates_using_image() -> None:
    assert [t["name"] for t in templates_using_image(TEMPLATES, IMAGES[0])] == ["IOSv"]
    assert [t["name"] for t in templates_using_image(TEMPLATES, IMAGES[2])] == ["Vendor"]
    assert templates_using_image(TEMPLATES, IMAGES[3]) == []


def test_unused_images() -> None:
    unused = unused_images(IMAGES, TEMPLATES)
    assert [i["path"] for i in unused] == [
        "/opt/gns3/images/QEMU/empty8G.qcow2",
        "/opt/gns3/images/QEMU/other/disk.qcow2",
    ]


class TestClient:
    async def test_find_image(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/images")] = (200, IMAGES)
        async with fake.client() as gns3:
            image = await gns3.find_image("vios.qcow2")
            assert image is not None and image["filename"] == "vios.qcow2"
            assert await gns3.find_image("none.qcow2") is None
            with pytest.raises(GNS3AmbiguousNameError):
                await gns3.find_image("disk.qcow2")
            other = await gns3.find_image("other/disk.qcow2")
            assert other is not None and other["path"].endswith("/other/disk.qcow2")

    async def test_usage_and_unused(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/images")] = (200, IMAGES)
        fake.routes[("GET", "/v3/templates")] = (200, TEMPLATES)
        async with fake.client() as gns3:
            users = await gns3.find_templates_using_image(IMAGES[4])
            assert [t["name"] for t in users] == ["7200"]
            assert len(await gns3.find_unused_images()) == 2
            await gns3.find_unused_images("qemu")
            assert fake.requests[-2].url.params["image_type"] == "qemu"

    async def test_duplicate_template_renames_copy(self, fake: FakeGNS3) -> None:
        fake.routes[("POST", "/v3/templates/t-1/duplicate")] = (
            201,
            {"template_id": "t-2", "name": "R"},
        )

        def rename(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"template_id": "t-2", **json.loads(request.content)})

        fake.routes[("PUT", "/v3/templates/t-2")] = rename
        async with fake.client() as gns3:
            copy = await gns3.duplicate_template("t-1", name="R copy")
            assert copy == {"template_id": "t-2", "name": "R copy"}
            # without a name, one call and the copy keeps the original's name
            count = len(fake.requests)
            assert (await gns3.duplicate_template("t-1"))["name"] == "R"
            assert len(fake.requests) == count + 1
