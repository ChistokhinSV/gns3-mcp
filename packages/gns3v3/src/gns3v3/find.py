"""Look up projects, nodes and templates by name (exact and case-sensitive, as GNS3 shows them)

Idempotent tools (Ansible modules) ask "does it exist?" before creating; these return the
object or None. GNS3 keeps node names unique within a project and template names unique, but
allows several projects with one name: find_project then raises GNS3AmbiguousNameError
instead of guessing. Links: gns3v3.links.find_link.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .errors import GNS3AmbiguousNameError

if TYPE_CHECKING:
    from .client import AsyncGNS3Client


def named(items: Iterable[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """Every item whose "name" is exactly `name`"""
    return [item for item in items if item.get("name") == name]


def find_named(
    items: Iterable[dict[str, Any]], name: str, kind: str = "object"
) -> dict[str, Any] | None:
    """The one item named `name`, None if there is none

    Raises GNS3AmbiguousNameError when several items have the name; `kind` names them in the
    message ("project", "node", ...).
    """
    matches = named(items, name)
    if len(matches) > 1:
        raise GNS3AmbiguousNameError(kind, name, matches)
    return matches[0] if matches else None


async def find_project(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The project with this name (opened or closed), or None"""
    return find_named(await client.get_projects(), name, "project")


async def find_node(client: AsyncGNS3Client, project_id: str, name: str) -> dict[str, Any] | None:
    """The node with this name, or None

    Ask for an opened project. GNS3 3.0.6 still lists the nodes of a project closed since it
    was opened, but do not count on the nodes of a closed project.
    """
    return find_named(await client.get_nodes(project_id), name, "node")


async def find_template(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The template with this name, or None"""
    return find_named(await client.get_templates(), name, "template")


async def find_snapshot(
    client: AsyncGNS3Client, project_id: str, name: str
) -> dict[str, Any] | None:
    """The project's snapshot with this name, or None

    GNS3 allows several snapshots with one name (GNS3AmbiguousNameError then).
    """
    return find_named(await client.get_snapshots(project_id), name, "snapshot")


async def find_compute(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The compute with this name, or None

    GNS3 lists only the computes added to it (GET /computes); the built-in "local" compute
    is not among them, so it is never found by name.
    """
    return find_named(await client.get_computes(), name, "compute")
