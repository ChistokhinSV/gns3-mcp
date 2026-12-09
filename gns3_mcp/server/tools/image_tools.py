"""Disk images on the GNS3 server: list, upload, create, delete, prune (GM-124)

Images are named by file name, or by the path relative to the images folder when two folders
hold the same file name. Uploads come from a file on the gns3-mcp machine (see
tools.local_files). Delete and prune only describe what they would do unless confirm=True;
prune deletes every image no template names, including images that nodes still boot from.
"""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gns3v3 import GNS3AmbiguousNameError, GNS3UnsupportedError
from gns3v3.images import templates_using_image, unused_images
from models import ErrorCode
from tools.local_files import LocalPathError, ProgressReporter, resolve_local_path
from tools.project_tools import _error

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client

IMAGE_TYPES = ("qemu", "ios", "iou")
# vpc, vdi and raw need GNS3 3.1 (gns3v3 refuses them on 3.0); vmdk never works (GM-130)
QEMU_DISK_FORMATS = ("qcow2", "qcow", "vpc", "vdi", "raw")


def _mib(size: Any) -> float | None:
    try:
        return round(int(size) / 1_048_576, 1)
    except (TypeError, ValueError):
        return None


def _image_info(image: dict[str, Any], templates: list[dict[str, Any]] | None = None) -> dict:
    info = {
        "filename": image.get("filename"),
        "image_type": image.get("image_type"),
        "size_mib": _mib(image.get("image_size")),
        "path": image.get("path"),
        "checksum": image.get("checksum"),
    }
    if templates is not None:
        info["templates"] = [t.get("name") for t in templates_using_image(templates, image)]
    return info


async def _find(
    gns3: "AsyncGNS3Client", image: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    if not image:
        return None, _error(
            "image (the image's file name) is required", code=ErrorCode.MISSING_PARAMETER.value
        )
    try:
        found = await gns3.find_image(image)
    except GNS3AmbiguousNameError as e:
        return None, _error(
            str(e),
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Give the path relative to the images folder (vendor/disk.qcow2)",
            paths=[m.get("path") for m in e.matches],
        )
    except Exception as e:
        return None, _error("Failed to list images", e, ErrorCode.GNS3_API_ERROR.value)
    if found is None:
        return None, _error(
            f"Image '{image}' not found on the GNS3 server",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='List them with template(action="image_list")',
        )
    return found, None


async def list_images_impl(
    gns3: "AsyncGNS3Client", image_type: str | None = None, format: str = "table"
) -> str:
    if image_type and image_type not in IMAGE_TYPES:
        return _error(
            f"image_type must be one of {', '.join(IMAGE_TYPES)}",
            code=ErrorCode.INVALID_PARAMETER.value,
        )
    try:
        images = await gns3.get_images(image_type)
        templates = await gns3.get_templates()
    except Exception as e:
        return _error("Failed to list images", e, ErrorCode.GNS3_API_ERROR.value)
    infos = sorted(
        (_image_info(i, templates) for i in images), key=lambda i: str(i["filename"]).lower()
    )
    if format == "json":
        return json.dumps(infos, indent=2)
    from tabulate import tabulate

    rows = [
        [i["filename"], i["image_type"], i["size_mib"], ", ".join(i["templates"])] for i in infos
    ]
    return tabulate(rows, headers=["Image", "Type", "MiB", "Templates"], tablefmt="simple")


async def upload_image_impl(
    gns3: "AsyncGNS3Client",
    file: str | None,
    image: str | None = None,
    options: dict[str, Any] | None = None,
    ctx: Any = None,
) -> str:
    opts = dict(options or {})
    unknown = sorted(set(opts) - {"install_appliances"})
    if unknown:
        return _error(
            f"Unknown upload options: {', '.join(unknown)}",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='Only {"install_appliances": true}',
        )
    try:
        source = resolve_local_path(file)
    except LocalPathError as e:
        return _error(str(e), code=ErrorCode.INVALID_PARAMETER.value)
    if not source.is_file():
        return _error(
            f"{source} is not a file",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Give the path of the image on the gns3-mcp machine",
        )
    target = (image or source.name).replace("\\", "/").lstrip("/")
    try:
        existing = await gns3.find_image(target)
    except GNS3AmbiguousNameError:
        existing = {"filename": target}
    except Exception as e:
        return _error("Failed to list images", e, ErrorCode.GNS3_API_ERROR.value)
    if existing:
        # GNS3 3.0.6 answers 500 when an upload replaces an image
        return _error(
            f"Image '{target}' is already on the GNS3 server",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='Upload under another name, or delete it first (template(action="image_delete"))',
        )
    reporter = ProgressReporter(ctx, f"Uploading {source.name}")
    try:
        uploaded = await gns3.upload_image(
            target,
            source,
            install_appliances=bool(opts.get("install_appliances", False)),
            progress=reporter,
        )
    except Exception as e:
        return _error(
            f"Failed to upload {source.name}",
            e,
            suggested="GNS3 refuses raw disk images unless its config allows them; check its "
            "free space",
            file=str(source),
        )
    finally:
        await reporter.flush()
    return json.dumps(
        {
            "message": f"Uploaded {source.name} as '{target}'",
            "size_bytes": Path(source).stat().st_size,
            "image": _image_info(uploaded or {"filename": target}),
        },
        indent=2,
    )


async def create_image_impl(
    gns3: "AsyncGNS3Client",
    image: str | None,
    size_mb: int | None,
    options: dict[str, Any] | None = None,
) -> str:
    """A new empty Qemu disk (qemu-img on the GNS3 server)"""
    opts = dict(options or {})
    disk_format = str(opts.pop("format", "qcow2"))
    if not image or not size_mb or size_mb <= 0:
        return _error(
            "image (new file name) and size_mb are required for 'image_create'",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='template(action="image_create", image="empty60G.qcow2", size_mb=61440)',
        )
    if disk_format == "vmdk":
        return _error(
            "GNS3 cannot create vmdk disks: it asks qemu-img for the format 'vdmk', which "
            "qemu-img rejects",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="use qcow2 (default), or convert the disk with qemu-img afterwards",
        )
    if disk_format not in QEMU_DISK_FORMATS:
        return _error(
            f"format must be one of {', '.join(QEMU_DISK_FORMATS)}",
            code=ErrorCode.INVALID_PARAMETER.value,
        )
    try:
        if await gns3.find_image(image):
            return _error(f"Image '{image}' already exists", code="INVALID_PARAMETER")
    except GNS3AmbiguousNameError:
        return _error(f"Images named '{image}' already exist", code="INVALID_PARAMETER")
    except Exception as e:
        return _error("Failed to list images", e, ErrorCode.GNS3_API_ERROR.value)
    try:
        created = await gns3.create_qemu_image(image, disk_format, int(size_mb), opts or None)
    except GNS3UnsupportedError as e:
        return _error(
            f"GNS3 {e.server_version} can create only qcow2 and qcow disks here",
            code=ErrorCode.INVALID_PARAMETER.value,
            details="GNS3 3.0 lists only images with a qcow or vmdk header: it would create a "
            f"{disk_format} file and then leave it out of the image list (GNS3 3.1 takes vpc, "
            "vdi and raw)",
            suggested="use qcow2 (default)",
        )
    except Exception as e:
        return _error(f"Failed to create image '{image}'", e)
    return json.dumps(
        {
            "message": f"Created empty {disk_format} disk '{image}' ({size_mb} MB)",
            "image": _image_info(created or {"filename": image}),
        },
        indent=2,
    )


async def delete_image_impl(gns3: "AsyncGNS3Client", image: str | None, confirm: bool) -> str:
    found, error = await _find(gns3, image)
    if error or found is None:
        return error or ""
    try:
        users = await gns3.find_templates_using_image(found)
    except Exception as e:
        return _error("Failed to list templates", e, ErrorCode.GNS3_API_ERROR.value)
    if users:
        return _error(
            f"Templates use image '{image}'",
            code=ErrorCode.INVALID_PARAMETER.value,
            details="Templates: " + ", ".join(str(t.get("name")) for t in users),
            suggested="GNS3 refuses to delete an image a template uses: change or delete "
            "those templates first",
        )
    if not confirm:
        return json.dumps(
            {
                "dry_run": True,
                "image": _image_info(found),
                "message": f"Image '{image}' would be deleted from the GNS3 server; nothing "
                "deleted. Nodes that boot from it would no longer start. Repeat with "
                "confirm=True to delete it.",
            },
            indent=2,
        )
    try:
        await gns3.delete_image(_api_path(found))
    except Exception as e:
        return _error(f"Failed to delete image '{image}'", e)
    return json.dumps({"message": f"Image '{image}' deleted"}, indent=2)


def _api_path(image: dict[str, Any]) -> str:
    """The name the image endpoints take: the path below the type folder, else the file name"""
    path = str(image.get("path") or "").replace("\\", "/")
    for folder in ("/QEMU/", "/IOS/", "/IOU/"):
        if folder in path:
            return path.split(folder, 1)[1]
    return str(image.get("filename"))


async def prune_images_impl(gns3: "AsyncGNS3Client", confirm: bool) -> str:
    try:
        images = await gns3.get_images()
        templates = await gns3.get_templates()
    except Exception as e:
        return _error("Failed to list images", e, ErrorCode.GNS3_API_ERROR.value)
    unused = unused_images(images, templates)
    total = _mib(sum(int(i.get("image_size") or 0) for i in unused))
    listing = [_image_info(i) for i in unused]
    if not confirm:
        return json.dumps(
            {
                "dry_run": True,
                "images_deleted": [i["filename"] for i in listing],
                "count": len(listing),
                "size_mib": total,
                "message": "GNS3 would delete every image above: no template names them. "
                "Nothing deleted. Repeat with confirm=True to delete them.",
                "warning": "Nodes keep their own image settings: a node made from a deleted "
                "template, or given another disk, can boot from an image listed here and "
                "would no longer start. Check your projects first.",
            },
            indent=2,
        )
    try:
        await gns3.prune_images()
        remaining = {i.get("path") for i in await gns3.get_images()}
    except Exception as e:
        return _error("Failed to prune images", e)
    deleted = [i for i in listing if i["path"] not in remaining]
    return json.dumps(
        {
            "message": f"Pruned {len(deleted)} images",
            "images_deleted": [i["filename"] for i in deleted],
            "size_mib": _mib(
                sum(int(i.get("image_size") or 0) for i in unused if i.get("path") not in remaining)
            ),
        },
        indent=2,
    )
