"""Look up projects, nodes, templates and other GNS3 objects by name (exact and case-sensitive,
as GNS3 shows them)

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


def named(items: Iterable[dict[str, Any]], name: str, key: str = "name") -> list[dict[str, Any]]:
    """Every item whose `key` ("name", or "username" for users) is exactly `name`"""
    return [item for item in items if item.get(key) == name]


def find_named(
    items: Iterable[dict[str, Any]], name: str, kind: str = "object", key: str = "name"
) -> dict[str, Any] | None:
    """The one item named `name`, None if there is none

    Raises GNS3AmbiguousNameError when several items have the name; `kind` names them in the
    message ("project", "node", ...). `key` is the field holding the name.
    """
    matches = named(items, name, key)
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


async def find_user(client: AsyncGNS3Client, username: str) -> dict[str, Any] | None:
    """The user with this username, or None (GNS3 keeps usernames unique)"""
    return find_named(await client.get_users(), username, "user", key="username")


async def find_group(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The user group with this name, or None (GNS3 keeps group names unique)"""
    return find_named(await client.get_groups(), name, "group")


async def find_role(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The role with this name, or None (GNS3 keeps role names unique)"""
    return find_named(await client.get_roles(), name, "role")


async def find_privilege(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The privilege with this name ("Project.Audit"), or None"""
    return find_named(await client.get_privileges(), name, "privilege")


async def find_pool(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The resource pool with this name, or None (GNS3 keeps pool names unique)"""
    return find_named(await client.get_pools(), name, "pool")


async def find_appliance(client: AsyncGNS3Client, name: str) -> dict[str, Any] | None:
    """The appliance with this name ("Open vSwitch"), or None"""
    return find_named(await client.get_appliances(), name, "appliance")
