"""Users, groups, roles, ACL entries and resource pools: what GNS3 3.0 refuses or forgets

GNS3 v3 controls access with ACL entries (ACEs): a user or a group gets a role (a set of
privileges such as "Project.Audit") on a path such as "/projects/<project_id>". Paths form a
tree: an entry also applies below its path unless its propagate is False. A resource pool
groups projects so that one entry on "/pools/<pool_id>" covers all of them. The super admin
passes every check.

What GNS3 3.0.6 does that callers must know (found on a 3.0.6 server):

- An ACE whose ace_type has no matching id (a "user" entry without user_id, or with only a
  group_id) answers 500 "Database error". check_ace() refuses it before the request.
- GET /access/acl/endpoints lists users, groups and roles as "/users/<id>", "/groups/<id>"
  and "/roles/<id>", but POST /access/acl refuses those paths, and access checks use the
  request path "/access/users/<id>". acl_path() maps them; create_ace and
  get_acl_endpoints apply it.
- PUT /access/acl/{id} wants the whole entry and does not check the path: an unknown path is
  stored and matches nothing. ace_update() builds the whole entry from the current one.
- The same entry can be created twice. find_aces() looks before creating.
- Deleting a user, group, role or pool leaves the ACEs whose path names it.
  delete_aces_on() removes them; the client's delete_user, delete_group, delete_role and
  delete_pool call it. Entries OF a deleted user, group or role (user_id, group_id,
  role_id) do go with it.
- Updating a user with its own username or email answers 400 "already registered".
  user_changes() drops values that do not change.
- Removing a user who is not in the group, or a privilege the role does not have, answers
  500. The client checks first and raises GNS3Error.
- Adding a group member twice answers 400. Adding a privilege a role already has is
  accepted and changes nothing.
- A project can be in several pools, but removing it from one pool takes it out of all of
  them (GNS3 deletes the project's pool record). remove_pool_resource() puts it back into
  the others. A deleted project stays listed in its pools.
- Pools hold projects only: adding any other id answers 404 "Project ID ... doesn't exist".
- Built-in groups and roles cannot be renamed or deleted (403), but the privileges of
  built-in roles can be changed. The super admin cannot be deleted (403).
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .errors import GNS3Error, GNS3NotFoundError

if TYPE_CHECKING:
    from .client import AsyncGNS3Client

ACE_TYPES = ("user", "group")

# What PUT /access/acl/{id} wants: the whole entry, without the read-only fields
ACE_FIELDS = ("ace_type", "path", "propagate", "allowed", "user_id", "group_id", "role_id")

# Paths GNS3 lists for ACEs -> paths it accepts (and checks access against)
_LISTED_ACL_PATHS = (
    ("/users/", "/access/users/"),
    ("/groups/", "/access/groups/"),
    ("/roles/", "/access/roles/"),
)


def _quote(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


def acl_path(path: str) -> str:
    """The path GNS3 accepts for an ACE: "/users/<id>" -> "/access/users/<id>" (likewise
    groups and roles); other paths unchanged"""
    for listed, accepted in _LISTED_ACL_PATHS:
        if path.startswith(listed):
            return accepted + path[len(listed) :]
    return path


def is_under(path: str, base: str) -> bool:
    """True when `path` is `base` or below it ("/pools/p1/x" is under "/pools/p1")"""
    base = base.rstrip("/")
    return path == base or path.startswith(base + "/")


def check_ace(ace: dict[str, Any]) -> dict[str, Any]:
    """A copy of the ACE that GNS3 stores without a database error

    Needs ace_type "user" with user_id, or "group" with group_id, plus path and role_id
    (GNS3 3.0 answers 500 for a missing id). The other id is set to None; the path goes
    through acl_path(). Raises GNS3Error.
    """
    ace_type = ace.get("ace_type")
    if ace_type not in ACE_TYPES:
        raise GNS3Error(f"ace_type must be 'user' or 'group', not {ace_type!r}")
    own, other = ("user_id", "group_id") if ace_type == "user" else ("group_id", "user_id")
    if not ace.get(own):
        raise GNS3Error(
            f"an ACE of type {ace_type!r} needs {own} (GNS3 3.0 answers 500 without it)"
        )
    for key in ("path", "role_id"):
        if not ace.get(key):
            raise GNS3Error(f"an ACE needs {key}")
    checked = dict(ace)
    checked[other] = None
    checked["path"] = acl_path(str(ace["path"]))
    return checked


def ace_update(current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """The whole entry for PUT /access/acl/{id}: the current entry with `changes` applied,
    checked like a new one (switching ace_type clears the other id)"""
    merged = {key: current.get(key) for key in ACE_FIELDS}
    merged.update(changes)
    return check_ace(merged)


def ace_matches(
    ace: dict[str, Any],
    *,
    path: str | None = None,
    role_id: str | None = None,
    user_id: str | None = None,
    group_id: str | None = None,
) -> bool:
    """True when the entry has every value given (None = any)"""
    wanted = {"role_id": role_id, "user_id": user_id, "group_id": group_id}
    if path is not None and ace.get("path") != acl_path(path):
        return False
    return all(value is None or ace.get(key) == value for key, value in wanted.items())


async def find_aces(
    client: AsyncGNS3Client,
    *,
    path: str | None = None,
    role_id: str | None = None,
    user_id: str | None = None,
    group_id: str | None = None,
) -> list[dict[str, Any]]:
    """The ACEs with every value given; GNS3 stores identical entries twice, so look before
    creating one"""
    return [
        ace
        for ace in await client.get_acl()
        if ace_matches(ace, path=path, role_id=role_id, user_id=user_id, group_id=group_id)
    ]


async def delete_aces_on(client: AsyncGNS3Client, path: str) -> list[dict[str, Any]]:
    """Delete the ACEs on `path` and below it; returns the deleted entries

    GNS3 3.0.6 keeps them after the user, group, role or pool the path names is deleted.
    """
    removed = []
    for ace in await client.get_acl():
        if is_under(str(ace.get("path", "")), path):
            try:
                await client.delete_ace(ace["ace_id"])
            except GNS3NotFoundError:
                continue
            removed.append(ace)
    return removed


def user_changes(user: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """`changes` without a username or email equal to the user's own (GNS3 answers 400
    "already registered" for them)"""
    return {
        key: value
        for key, value in changes.items()
        if not (key in ("username", "email") and value is not None and value == user.get(key))
    }


def membership_changes(
    current: Iterable[str], wanted: Iterable[str]
) -> tuple[list[str], list[str]]:
    """(ids to add, ids to remove) to turn `current` into `wanted`, without repeats"""
    have = list(dict.fromkeys(current))
    want = list(dict.fromkeys(wanted))
    return [i for i in want if i not in have], [i for i in have if i not in want]


def resolve_privileges(privileges: list[dict[str, Any]], names_or_ids: Iterable[str]) -> list[str]:
    """Privilege ids for names ("Project.Audit") or ids; GNS3Error for an unknown one"""
    by_name = {p["name"]: p["privilege_id"] for p in privileges}
    ids = set(by_name.values())
    result = []
    for item in names_or_ids:
        if item in by_name:
            result.append(by_name[item])
        elif item in ids:
            result.append(item)
        else:
            raise GNS3Error(f"unknown privilege {item!r}; GNS3 has: {', '.join(sorted(by_name))}")
    return result


async def set_group_members(
    client: AsyncGNS3Client, group_id: str, user_ids: Iterable[str]
) -> dict[str, list[str]]:
    """Make the group's members exactly `user_ids`; returns {"added": [...], "removed":
    [...]} (user ids)"""
    current = [u["user_id"] for u in await client.get_group_members(group_id)]
    add, remove = membership_changes(current, user_ids)
    for user_id in add:
        await client.add_group_member(group_id, user_id)
    for user_id in remove:
        await client.call("DELETE", f"/access/groups/{_quote(group_id)}/members/{_quote(user_id)}")
    return {"added": add, "removed": remove}


async def set_role_privileges(
    client: AsyncGNS3Client, role_id: str, privileges: Iterable[str]
) -> dict[str, list[str]]:
    """Make the role's privileges exactly `privileges` (names or ids); returns {"added":
    [...], "removed": [...]} (names). GNS3 lets this change built-in roles too."""
    known = await client.get_privileges()
    names = {p["privilege_id"]: p["name"] for p in known}
    wanted = resolve_privileges(known, privileges)
    current = [p["privilege_id"] for p in await client.get_role_privileges(role_id)]
    add, remove = membership_changes(current, wanted)
    for privilege_id in add:
        await client.add_role_privilege(role_id, privilege_id)
    for privilege_id in remove:
        await client.call(
            "DELETE", f"/access/roles/{_quote(role_id)}/privileges/{_quote(privilege_id)}"
        )
    return {
        "added": [names.get(i, i) for i in add],
        "removed": [names.get(i, i) for i in remove],
    }


async def remove_pool_resource(
    client: AsyncGNS3Client, pool_id: str, resource_id: str
) -> list[str]:
    """Take a project out of one pool and leave it in the others; returns the ids of the
    pools it was put back into

    GNS3 3.0.6 deletes the project's pool record, which takes it out of every pool. A
    project deleted since it was added cannot go back (GNS3 answers 404): it is left out.
    """
    others = []
    for pool in await client.get_pools():
        other_id = pool["resource_pool_id"]
        if other_id == pool_id:
            continue
        resources = await client.get_pool_resources(other_id)
        if any(r.get("resource_id") == resource_id for r in resources):
            others.append(other_id)
    await client.call("DELETE", f"/pools/{_quote(pool_id)}/resources/{_quote(resource_id)}")
    restored = []
    for other_id in others:
        try:
            await client.add_pool_resource(other_id, resource_id)
        except GNS3NotFoundError:
            continue
        restored.append(other_id)
    return restored


async def set_pool_resources(
    client: AsyncGNS3Client, pool_id: str, project_ids: Iterable[str]
) -> dict[str, list[str]]:
    """Make the pool's projects exactly `project_ids`; returns {"added": [...], "removed":
    [...]} (project ids). Projects stay in their other pools."""
    current = [r["resource_id"] for r in await client.get_pool_resources(pool_id)]
    add, remove = membership_changes(current, project_ids)
    for project_id in add:
        await client.add_pool_resource(pool_id, project_id)
    for project_id in remove:
        await remove_pool_resource(client, pool_id, project_id)
    return {"added": add, "removed": remove}
