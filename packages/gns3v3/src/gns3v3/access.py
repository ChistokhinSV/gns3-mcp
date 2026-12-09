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
- GNS3 keeps one pool record per project (its id and name; the name is unique) and links
  it to each pool the project is in. Removing the project from one pool deletes the record,
  which takes it out of all of them: remove_pool_resource() puts it back into the others.
- GNS3 3.0 keeps a record that no pool needs (FEATURES "pool_records": 3.1 deletes or
  renames it with the project and the pool):
  - a deleted pool leaves the records of the projects that were only in it. Users whose
    Project.Audit is on "/projects" stop seeing such a project, and no API lists the record.
    delete_pool() takes the projects out first.
  - a deleted project stays listed in its pools. The client's delete_project removes it.
  - a renamed project keeps its old name in the record. The client's update_project
    renews the record.
  A record left behind keeps its name taken: adding another project with that name to any
  pool answers 500 "Database error". add_pool_resource() repairs a record that a pool lists
  and retries; remove_pool_record() removes one by project id.
- Removing a project from a pool that does not hold it answers 500 when the project is in
  another pool. remove_pool_resource() checks first and raises GNS3Error.
- Pools hold projects only: adding any other id answers 404 "Project ID ... doesn't exist".
- Built-in groups and roles cannot be renamed or deleted (403), but the privileges of
  built-in roles can be changed. The super admin cannot be deleted (403).
"""

from __future__ import annotations

import urllib.parse
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .errors import GNS3APIError, GNS3Error, GNS3NotFoundError, GNS3PermissionError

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


def _id(value: str) -> str:
    """An id as GNS3 lists it (a lowercase UUID with dashes); text that is no UUID unchanged"""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return str(value)


def _without(pool_ids: Iterable[str], pool_id: str) -> list[str]:
    return [p for p in pool_ids if _id(p) != _id(pool_id)]


def _pools_of(records: dict[str, dict[str, Any]], project_id: str) -> list[str]:
    record = records.get(_id(project_id))
    return list(record["pools"]) if record else []


async def get_pool_records(client: AsyncGNS3Client) -> dict[str, dict[str, Any]]:
    """GNS3's pool record of every project that a pool lists, by project id:
    {"name": the name GNS3 stored, "pools": [pool ids]}

    GNS3 3.0 stores the name when the project joins its first pool and keeps it through
    renames. A record that no pool lists (left by a deleted pool) is not here: no API lists it.
    """
    records: dict[str, dict[str, Any]] = {}
    for pool in await client.get_pools():
        pool_id = pool["resource_pool_id"]
        for resource in await client.get_pool_resources(pool_id):
            record = records.setdefault(
                _id(resource["resource_id"]), {"name": resource.get("name"), "pools": []}
            )
            record["pools"].append(pool_id)
    return records


async def _put(client: AsyncGNS3Client, pool_id: str, project_id: str) -> None:
    await client.call("PUT", f"/pools/{_quote(pool_id)}/resources/{_quote(project_id)}")


async def _drop(client: AsyncGNS3Client, pool_id: str, project_id: str) -> None:
    """DELETE the project from one pool: GNS3 deletes its pool record, which takes it out of
    every pool"""
    await client.call("DELETE", f"/pools/{_quote(pool_id)}/resources/{_quote(project_id)}")


async def _put_back(
    client: AsyncGNS3Client, project_id: str, pool_ids: list[str], *, repair: bool
) -> list[str]:
    """Add the project to `pool_ids` again; returns the pools it went into (a deleted project
    goes into none: GNS3 answers 404)"""
    restored = []
    for index, pool_id in enumerate(pool_ids):
        try:
            if repair:
                await add_pool_resource(client, pool_id, project_id)
            else:
                await _put(client, pool_id, project_id)
        except GNS3NotFoundError:
            continue
        except GNS3APIError as e:
            if e.status_code < 500:
                raise
            raise GNS3Error(
                f"project {project_id} could not go back into pools "
                f"{', '.join(pool_ids[index:])}: GNS3 keeps another pool record with its "
                "name (see add_pool_resource)"
            ) from e
        restored.append(pool_id)
    return restored


async def add_pool_resource(client: AsyncGNS3Client, pool_id: str, project_id: str) -> None:
    """Add a project to a pool, repairing the pool record that keeps its name taken

    GNS3 answers 500 "Database error" when another pool record has the project's name: the
    record of a project renamed or deleted since it joined a pool (GNS3 3.0). A record that a
    pool lists is renewed (its project exists) or deleted (it does not), and the add is tried
    again. A record that no pool lists cannot be found: GNS3Error says how to remove it.
    """
    try:
        await _put(client, pool_id, project_id)
        return
    except GNS3APIError as e:
        if e.status_code < 500 or "database error" not in (e.detail or "").lower():
            raise
        error = e
    name = (await client.get_project(project_id)).get("name")
    stale = [
        (other_id, record)
        for other_id, record in (await get_pool_records(client)).items()
        if record["name"] == name and other_id != _id(project_id)
    ]
    if not stale:
        raise GNS3Error(
            f"GNS3 cannot add project {project_id} ({name!r}) to pool {pool_id}: it keeps a "
            f"pool record named {name!r} that no pool lists, left by a pool deleted while "
            "another project of that name was in it (GNS3 3.0). Find that project id in the "
            "controller database (gns3_controller.db, table resources) and pass it to "
            "remove_pool_record()"
        ) from error
    for other_id, record in stale:
        await _drop(client, record["pools"][0], other_id)
        await _put_back(client, other_id, record["pools"], repair=False)
    await _put(client, pool_id, project_id)


async def remove_pool_resource(
    client: AsyncGNS3Client, pool_id: str, resource_id: str
) -> list[str]:
    """Take a project out of one pool and leave it in the others; returns the ids of the
    pools it was put back into

    GNS3 deletes the project's pool record, which takes it out of every pool. A project
    deleted since it was added cannot go back (GNS3 answers 404): it is left out. A project
    the pool does not hold raises GNS3Error (GNS3 answers 500 when it is in another pool).
    """
    pools = _pools_of(await get_pool_records(client), resource_id)
    if not any(_id(p) == _id(pool_id) for p in pools):
        raise GNS3Error(f"project {resource_id} is not in pool {pool_id}")
    await _drop(client, pool_id, resource_id)
    return await _put_back(client, resource_id, _without(pools, pool_id), repair=True)


async def set_pool_resources(
    client: AsyncGNS3Client, pool_id: str, project_ids: Iterable[str]
) -> dict[str, list[str]]:
    """Make the pool's projects exactly `project_ids`; returns {"added": [...], "removed":
    [...]} (project ids). Projects stay in their other pools."""
    current = [r["resource_id"] for r in await client.get_pool_resources(pool_id)]
    add, remove = membership_changes(current, project_ids)
    for project_id in add:
        await add_pool_resource(client, pool_id, project_id)
    for project_id in remove:
        await remove_pool_resource(client, pool_id, project_id)
    return {"added": add, "removed": remove}


async def delete_pool(client: AsyncGNS3Client, pool_id: str) -> list[str]:
    """Delete a pool without leaving pool records behind; returns the ids of the projects
    that were in it

    GNS3 3.0 deletes the pool but keeps the record of each project that was only in it; GNS3
    3.1 deletes the record of every project in it, which takes them out of their other pools
    too. So the projects come out first, and projects in other pools stay there. The ACEs on
    the pool's path go before the pool: GNS3 3.1 refuses to delete a pool that ACEs use.
    """
    records = await get_pool_records(client)
    held = [
        project_id
        for project_id, record in records.items()
        if any(_id(p) == _id(pool_id) for p in record["pools"])
    ]
    keeps_shared = not await client.supports("pool_records")
    for project_id in held:
        others = _without(records[project_id]["pools"], pool_id)
        if others and keeps_shared:
            continue  # GNS3 3.0 keeps the record: the other pools still hold it
        await _drop(client, pool_id, project_id)
        await _put_back(client, project_id, others, repair=True)
    await delete_aces_on(client, f"/pools/{pool_id}")
    await client.call("DELETE", f"/pools/{_quote(pool_id)}")
    return held


async def forget_pool_record(client: AsyncGNS3Client, project_id: str) -> list[str]:
    """Remove the pool record of a deleted project; returns the pools that still listed it

    GNS3 3.0 keeps a deleted project in its pools, and its name taken for pools. The client's
    delete_project calls this. Without Pool.Audit and Pool.Modify nothing changes.
    """
    try:
        pools = _pools_of(await get_pool_records(client), project_id)
        if pools:
            await _drop(client, pools[0], project_id)
    except GNS3PermissionError:
        return []
    return pools


async def renew_pool_record(
    client: AsyncGNS3Client, project_id: str, name: str | None = None
) -> list[str]:
    """Give a renamed project a pool record with its current name; returns the pools it is in

    GNS3 3.0 keeps the name the project had when it joined its first pool, so that name stays
    taken for pools. The project leaves its pools for a moment and goes back into all of
    them. The client's update_project calls this. name: the project's current name (read
    when not given). Without Pool.Audit and Pool.Modify nothing changes.
    """
    try:
        record = (await get_pool_records(client)).get(_id(project_id))
        if not record:
            return []
        if name is None:
            name = (await client.get_project(project_id)).get("name")
        pools = list(record["pools"])
        if record["name"] == name:
            return pools
        await _drop(client, pools[0], project_id)
    except GNS3PermissionError:
        return []
    await _put_back(client, project_id, pools, repair=True)
    return pools


async def remove_pool_record(client: AsyncGNS3Client, project_id: str) -> list[str]:
    """Remove GNS3's pool record of a project id, whatever is left of the project; returns
    the pools that listed it (an existing project leaves all of them)

    For the record a deleted pool leaves (GNS3 3.0): no API lists it, so it goes blind. A
    throwaway pool takes the project (GNS3 reuses the record) and lets it go (GNS3 deletes
    the record). A deleted project is created again with the same id and a throwaway name
    for that, and deleted again. For an id without a record these steps change nothing.
    """
    pools = _pools_of(await get_pool_records(client), project_id)
    if pools:
        await _drop(client, pools[0], project_id)
        return pools
    tag = f"gns3v3-pool-record-{uuid.uuid4().hex[:8]}"
    created = False
    try:
        await client.get_project(project_id)
    except GNS3NotFoundError:
        await client.create_project(tag, project_id=project_id)
        created = True
    try:
        pool_id = (await client.create_pool(tag))["resource_pool_id"]
        try:
            await _put(client, pool_id, project_id)
            await _drop(client, pool_id, project_id)
        finally:
            await client.call("DELETE", f"/pools/{_quote(pool_id)}")
    finally:
        if created:
            await client.request("DELETE", f"/projects/{_quote(project_id)}")
    return []
