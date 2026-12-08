"""Which templates use which disk images

GNS3 links an image to the templates that name it in an image setting, and `prune_images`
deletes every image with no such template. The API does not show that link, so these
functions rebuild it from the templates' image settings. Templates name an image by file
name ("disk.qcow2") or by a path relative to the images folder ("vendor/disk.qcow2"); an
image as `get_images` lists it has `filename` and an absolute server `path`.

Nodes keep their own copy of the image settings: a node made from a deleted template, or one
whose disk was changed on the node, can use an image that no template names. Pruning deletes
that image anyway, and the node no longer starts.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .errors import GNS3AmbiguousNameError

if TYPE_CHECKING:
    from .client import AsyncGNS3Client

# Template settings that name an image GNS3 keeps in its images folder, by template_type.
# Docker's `image` is a Docker image name, not a file, so docker templates are left out.
TEMPLATE_IMAGE_FIELDS: dict[str, tuple[str, ...]] = {
    "qemu": (
        "hda_disk_image",
        "hdb_disk_image",
        "hdc_disk_image",
        "hdd_disk_image",
        "cdrom_image",
        "bios_image",
        "kernel_image",
        "initrd",
    ),
    "dynamips": ("image",),
    "iou": ("path",),
}


def template_image_refs(template: dict[str, Any]) -> dict[str, str]:
    """The template's image settings that are set: {setting: image name}"""
    fields = TEMPLATE_IMAGE_FIELDS.get(str(template.get("template_type")), ())
    return {field: str(template[field]) for field in fields if template.get(field)}


def image_matches(image: dict[str, Any], ref: str) -> bool:
    """Whether `ref` (a template setting, or a name a user gave) names this image

    Matches the file name, the full server path, or a path relative to the images folder.
    """
    ref = ref.replace("\\", "/").strip()
    if not ref:
        return False
    filename = str(image.get("filename") or "")
    path = str(image.get("path") or "").replace("\\", "/")
    if ref in (filename, path):
        return True
    return "/" in ref and path.endswith("/" + ref.lstrip("/"))


def templates_using_image(
    templates: Iterable[dict[str, Any]], image: dict[str, Any]
) -> list[dict[str, Any]]:
    """The templates with an image setting naming this image"""
    return [
        template
        for template in templates
        if any(image_matches(image, ref) for ref in template_image_refs(template).values())
    ]


def unused_images(
    images: Iterable[dict[str, Any]], templates: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The images no template names: what `prune_images` would delete

    GNS3 decides from its own records of which template uses which image; this reading of the
    templates' settings matches it for templates made or changed through the API or the GUI.
    """
    refs = [ref for template in templates for ref in template_image_refs(template).values()]
    return [image for image in images if not any(image_matches(image, ref) for ref in refs)]


async def find_image(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The image named `name` (file name, relative path or server path), or None

    Two folders can hold images with one file name: GNS3AmbiguousNameError then; give the
    relative path ("vendor/disk.qcow2") instead.
    """
    matches = [image for image in await client.get_images() if image_matches(image, name)]
    if len(matches) > 1:
        raise GNS3AmbiguousNameError("image", name, matches)
    return matches[0] if matches else None


async def find_templates_using_image(
    client: AsyncGNS3Client, image: dict[str, Any]
) -> list[dict[str, Any]]:
    """The templates that name this image (GNS3 refuses to delete an image they use)"""
    return templates_using_image(await client.get_templates(), image)


async def find_unused_images(
    client: AsyncGNS3Client, image_type: str | None = None
) -> list[dict[str, Any]]:
    """The images on the server that no template names; image_type: "qemu", "ios", "iou"

    These are what `prune_images` deletes. Nodes in projects may still use some of them.
    """
    images = await client.get_images(image_type)
    return unused_images(images, await client.get_templates())
