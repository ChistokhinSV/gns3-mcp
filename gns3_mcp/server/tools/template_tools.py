"""Templates: list, get, create, update, delete, duplicate (GM-124)

Templates are found by exact name. GNS3 allows two templates with one name (a duplicate
keeps the original's name), which makes names useless for lookups, so create, rename and
duplicate refuse a name already taken. Delete only describes itself unless confirm=True.
"""

import json
from typing import TYPE_CHECKING, Any

from error_utils import template_not_found_error
from gns3v3 import GNS3AmbiguousNameError
from gns3v3.images import template_image_refs, templates_using_image, unused_images
from models import ErrorCode
from tools.project_tools import _error

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client


def _template_summary(template: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": template.get("name"),
        "template_id": template.get("template_id"),
        "template_type": template.get("template_type"),
        "category": template.get("category"),
        "compute_id": template.get("compute_id"),
        "builtin": template.get("builtin", False),
        "images": template_image_refs(template),
    }


async def _find(
    gns3: "AsyncGNS3Client", name: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """The template with this exact name: (template, None) or (None, error JSON)"""
    if not name:
        return None, _error(
            "name (the template's name) is required", code=ErrorCode.MISSING_PARAMETER.value
        )
    try:
        templates = await gns3.get_templates()
    except Exception as e:
        return None, _error("Failed to list templates", e, ErrorCode.GNS3_API_ERROR.value)
    matches = [t for t in templates if t.get("name") == name]
    if len(matches) > 1:
        return None, _error(
            f"{len(matches)} templates are named '{name}'",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='Rename one in the GNS3 GUI, or with template(action="update") after '
            "deleting the extra copy",
            template_ids=[t.get("template_id") for t in matches],
        )
    if not matches:
        return None, template_not_found_error(name, sorted(t.get("name", "") for t in templates))
    return matches[0], None


async def _name_taken(gns3: "AsyncGNS3Client", name: str) -> str | None:
    """An error JSON if a template already has this name"""
    try:
        taken = await gns3.find_template(name) is not None
    except GNS3AmbiguousNameError:
        taken = True
    except Exception as e:
        return _error("Failed to list templates", e, ErrorCode.GNS3_API_ERROR.value)
    if taken:
        return _error(
            f"Template '{name}' already exists",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Choose another name; template names must stay unique to be found",
        )
    return None


async def list_templates_impl(gns3: "AsyncGNS3Client", format: str = "table") -> str:
    try:
        templates = await gns3.get_templates()
    except Exception as e:
        return _error("Failed to list templates", e, ErrorCode.GNS3_API_ERROR.value)
    infos = sorted((_template_summary(t) for t in templates), key=lambda t: str(t["name"]).lower())
    if format == "json":
        return json.dumps(infos, indent=2)
    from tabulate import tabulate

    rows = [
        [t["name"], t["template_type"], t["category"], ", ".join(t["images"].values())]
        for t in infos
    ]
    return tabulate(rows, headers=["Name", "Type", "Category", "Images"], tablefmt="simple")


async def get_template_impl(gns3: "AsyncGNS3Client", name: str | None) -> str:
    template, error = await _find(gns3, name)
    return error or json.dumps(template, indent=2)


async def create_template_impl(
    gns3: "AsyncGNS3Client", name: str | None, properties: dict[str, Any] | None
) -> str:
    template = dict(properties or {})
    if name:
        template["name"] = name
    template.setdefault("compute_id", "local")
    if not template.get("name") or not template.get("template_type"):
        return _error(
            "name and properties.template_type are required for 'create'",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='template(action="create", name="Alpine", properties={"template_type": '
            '"qemu", "hda_disk_image": "alpine.qcow2", "ram": 256, "adapters": 1})',
        )
    taken = await _name_taken(gns3, template["name"])
    if taken:
        return taken
    try:
        created = await gns3.create_template(template)
    except Exception as e:
        return _error(
            f"Failed to create template '{template['name']}'",
            e,
            suggested="GNS3 names the setting it refused in details; image files must already "
            'be on the server (template(action="image_list"))',
        )
    unapplied = {k: v for k, v in template.items() if created.get(k) != v}
    result: dict[str, Any] = {
        "message": f"Template '{created.get('name')}' created",
        "template": _template_summary(created),
    }
    if unapplied:
        result["unapplied_properties"] = unapplied
    return json.dumps(result, indent=2)


async def update_template_impl(
    gns3: "AsyncGNS3Client",
    name: str | None,
    properties: dict[str, Any] | None,
    new_name: str | None = None,
) -> str:
    changes = dict(properties or {})
    if new_name:
        changes["name"] = new_name
    if not changes:
        return _error(
            "Nothing to change",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='Pass properties={"ram": 2048, ...} or new_name',
        )
    template, error = await _find(gns3, name)
    if error or template is None:
        return error or ""
    if "name" in changes and changes["name"] != template["name"]:
        taken = await _name_taken(gns3, changes["name"])
        if taken:
            return taken
    try:
        updated = await gns3.update_template(template["template_id"], changes)
    except Exception as e:
        return _error(f"Failed to update template '{name}'", e)
    unapplied = {k: v for k, v in changes.items() if updated.get(k) != v}
    result: dict[str, Any] = {
        "message": f"Template '{updated.get('name')}' updated; nodes made from it earlier "
        "keep their own settings",
        "template": _template_summary(updated),
        "changed": sorted(k for k in changes if k not in unapplied),
    }
    if unapplied:
        result["unapplied_properties"] = unapplied
    return json.dumps(result, indent=2)


async def duplicate_template_impl(
    gns3: "AsyncGNS3Client", name: str | None, new_name: str | None
) -> str:
    template, error = await _find(gns3, name)
    if error or template is None:
        return error or ""
    copy_name = new_name or f"{template['name']} copy"
    taken = await _name_taken(gns3, copy_name)
    if taken:
        return taken
    try:
        copy = await gns3.duplicate_template(template["template_id"], name=copy_name)
    except Exception as e:
        return _error(f"Failed to duplicate template '{name}'", e)
    return json.dumps(
        {
            "message": f"Template '{name}' copied to '{copy.get('name')}'",
            "template": _template_summary(copy),
        },
        indent=2,
    )


async def delete_template_impl(
    gns3: "AsyncGNS3Client",
    name: str | None,
    confirm: bool,
    options: dict[str, Any] | None = None,
) -> str:
    opts = dict(options or {})
    unknown = sorted(set(opts) - {"prune_images"})
    if unknown:
        return _error(
            f"Unknown delete options: {', '.join(unknown)}",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='Only {"prune_images": true}',
        )
    prune = bool(opts.get("prune_images", False))
    template, error = await _find(gns3, name)
    if error or template is None:
        return error or ""
    if template.get("builtin"):
        return _error(
            f"'{name}' is a built-in template; GNS3 does not delete those",
            code=ErrorCode.INVALID_PARAMETER.value,
        )
    if not confirm:
        preview: dict[str, Any] = {
            "dry_run": True,
            "template": _template_summary(template),
            "message": f"Template '{name}' would be deleted; nodes made from it stay. Nothing "
            "deleted. Repeat with confirm=True to delete it.",
        }
        if prune:
            try:
                images = await gns3.get_images()
                others = [
                    t
                    for t in await gns3.get_templates()
                    if t.get("template_id") != template["template_id"]
                ]
                own = [i for i in images if templates_using_image([template], i)]
                deleted = unused_images(own, others)
                preview["images_deleted"] = [i.get("filename") for i in deleted]
                preview["images_kept"] = [
                    i.get("filename") for i in own if i not in deleted
                ]  # another template still uses them
            except Exception as e:
                preview["images_deleted"] = f"unknown: {e}"
            preview["warning"] = (
                "prune_images deletes the template's images that no other template uses, "
                "even if nodes in projects still boot from them"
            )
        return json.dumps(preview, indent=2)
    try:
        await gns3.delete_template(template["template_id"], prune_images=prune)
    except Exception as e:
        return _error(f"Failed to delete template '{name}'", e)
    return json.dumps(
        {
            "message": f"Template '{name}' deleted"
            + (" with the images no other template used" if prune else ""),
            "template_id": template["template_id"],
        },
        indent=2,
    )
