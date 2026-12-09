# gns3v3

Python client for the [GNS3](https://www.gns3.com/) v3 REST API: projects, snapshots, nodes,
links, templates, images, appliances, drawings, symbols, computes, users, groups, roles, ACL
entries, resource pools, files and live notifications on a GNS3 3.0 or 3.1 server.

- async (`AsyncGNS3Client`, httpx) and blocking (`GNS3Client`) clients with the same methods
- JWT login on first use, and one new login when the server answers 401 (expired token)
- errors as exceptions that carry GNS3's own message (`GNS3NotFoundError`, `GNS3ConflictError`, ...)
- a version gate for GNS3 3.1 features (`supports()`, `require()`)
- GNS3 know-how as functions that return data: create a node with its settings applied and
  read back, wait for a node status, port names and link checks, lookups by name
- project export and import, image upload and file download streamed to and from disk, with
  progress
- link filters (delay, loss, corruption, BPF) checked before they are sent, and a link's live
  packet capture saved to a pcap file
- the controller's and a project's notification stream as events, reconnecting after a
  dropped or silent connection
- users, groups, roles, ACL entries and resource pools, with "exactly these members /
  privileges / projects" helpers and work-arounds for what GNS3 3.0 refuses or leaves behind
- typed (`py.typed`); one dependency: httpx

It is the client the [gns3-mcp](https://pypi.org/project/gns3-mcp/) server uses, published on
its own so other tools (Ansible modules, scripts) can use it too.

## Install

```bash
pip install gns3v3
```

Python 3.10 or newer.

## Usage

### Async

```python
import asyncio
from gns3v3 import AsyncGNS3Client

async def main() -> None:
    async with AsyncGNS3Client("192.0.2.10", 80, "admin", "lab-password") as gns3:
        for project in await gns3.get_projects():
            print(project["name"], project["status"])

        project = await gns3.create_project("demo")
        await gns3.open_project(project["project_id"])

asyncio.run(main())
```

### Blocking

`GNS3Client` takes the same arguments and has the same methods, without `await`. It runs
its own event loop, so do not use it inside async code (it raises `RuntimeError` there; use
`AsyncGNS3Client`).

```python
from gns3v3 import GNS3Client

with GNS3Client("192.0.2.10", 80, "admin", "lab-password") as gns3:
    project = next(p for p in gns3.get_projects() if p["name"] == "demo")
    for node in gns3.get_nodes(project["project_id"]):
        print(node["name"], node["status"], node["console"])
```

### Connection options

```python
AsyncGNS3Client(
    host="gns3.example.net",
    port=443,
    username="admin",
    password="lab-password",
    use_https=True,
    verify_ssl=True,      # False for a self-signed certificate
    timeout=30.0,         # seconds, per request
    token=None,           # reuse a JWT you already have; a 401 still logs in again
)
```

### Methods

| Area | Methods |
|---|---|
| Projects | `get_projects`, `get_project`, `create_project`, `update_project`, `open_project`, `close_project`, `delete_project`, `load_project`, `duplicate_project`, `export_project`, `import_project`, `get_project_file`, `write_project_file`, `download_project_file`, `get_project_stats`, `is_project_locked`, `lock_project`, `unlock_project` |
| Snapshots | `get_snapshots`, `create_snapshot`, `restore_snapshot`, `delete_snapshot`, `find_snapshot` |
| Nodes | `get_nodes`, `get_node`, `create_node_from_template`, `update_node`, `delete_node`, `start_node`, `stop_node`, `suspend_node`, `reload_node`, `start_all_nodes`, `stop_all_nodes`, `suspend_all_nodes`, `reload_all_nodes`, `duplicate_node`, `get_node_links`, `isolate_node`, `unisolate_node`, `reset_node_console`, `reset_all_consoles`, `get_node_file`, `write_node_file`, `create_node_disk_image`, `extend_node_disk_image`, `delete_node_disk_image`, `get_idlepc_proposals`, `get_auto_idlepc` |
| Links | `get_links`, `get_link`, `create_link`, `update_link`, `delete_link`, `get_available_link_filters`, `set_link_filters`, `suspend_link`, `resume_link`, `reset_link`, `recreate_link`, `get_link_iface` |
| Captures | `start_capture`, `stop_capture`, `download_capture` |
| Templates | `get_templates`, `get_template`, `create_template`, `update_template`, `delete_template`, `duplicate_template` |
| Images | `get_images`, `get_image`, `upload_image`, `create_qemu_image`, `delete_image`, `prune_images`, `install_images` |
| Drawings | `get_drawings`, `create_drawing`, `update_drawing`, `delete_drawing`, `get_symbol_raw` |
| Computes | `get_computes`, `get_compute`, `create_compute`, `update_compute`, `delete_compute`, `connect_compute`, `get_compute_docker_images`, `get_compute_virtualbox_vms`, `get_compute_vmware_vms`, `get_compute_auto_idlepc` |
| Appliances | `get_appliances`, `get_appliance`, `add_appliance_version`, `install_appliance`, `find_appliance` |
| Symbols | `get_symbols`, `get_default_symbols`, `get_symbol_dimensions`, `get_symbol_raw`, `upload_symbol` |
| Users and groups | `get_users`, `get_user`, `create_user`, `update_user`, `delete_user`, `get_user_groups`, `get_current_user`, `update_current_user`, `find_user`; `get_groups`, `get_group`, `create_group`, `update_group`, `delete_group`, `get_group_members`, `add_group_member`, `remove_group_member`, `set_group_members`, `find_group` |
| Roles | `get_roles`, `get_role`, `create_role`, `update_role`, `delete_role`, `get_role_privileges`, `add_role_privilege`, `remove_role_privilege`, `set_role_privileges`, `get_privileges`, `find_role`, `find_privilege` |
| ACL | `get_acl`, `get_ace`, `create_ace`, `update_ace`, `delete_ace`, `get_acl_endpoints`, `find_aces` |
| Resource pools | `get_pools`, `get_pool`, `create_pool`, `update_pool`, `delete_pool`, `get_pool_resources`, `add_pool_resource`, `remove_pool_resource`, `set_pool_resources`, `get_pool_records`, `remove_pool_record`, `find_pool` |
| Notifications | `notifications` (async only; see below) |
| Server | `get_version`, `server_version`, `supports`, `require`, `login`, `check_version`, `get_statistics`, `get_iou_license`, `update_iou_license`, `reload_controller`, `shutdown_controller` |
| Checked operations | `add_node`, `update_node_properties`, `wait_for_node_status`, `find_project`, `find_node`, `find_template`, `find_snapshot`, `find_compute`, `find_image`, `find_templates_using_image`, `find_unused_images`, `find_link`, `load_topology` (see below) |
| Files | `upload`, `download` (any endpoint that takes or returns a file; see below) |

Results are the JSON GNS3 returns (dicts and lists). For any endpoint without a method use
`call()`, `request()` (the `httpx.Response`) or `stream()` (async only); all three log in and
retry a 401 the same way:

```python
statistics = await gns3.call("GET", "/statistics")
await gns3.call("PUT", "/gns3vm", json={"enable": False})

async with gns3.stream("GET", f"/projects/{project_id}/files/project.gns3") as response:
    async for chunk in response.aiter_bytes():
        ...
```

Paths are relative to `/v3`.

### Files: export, import, images

Archives and images can be many GB, so they stream to and from disk in 1 MiB chunks and are
never held in memory. `progress(bytes_done, bytes_total)` is called after each chunk;
`bytes_total` is `None` when GNS3 sends no size (exports). A download goes to `<dest>.part` and
is renamed when complete, or removed on error. The default timeout,
`gns3v3.transfer.TRANSFER_TIMEOUT`, waits up to an hour for a read; pass `timeout=` to change it.

```python
# Portable archive of a project, and back as a new project
size = await gns3.export_project(project_id, "lab.gns3project", compression="zip",
                                 include_snapshots=True)
copy = await gns3.import_project("lab.gns3project", name="lab-copy")   # comes back closed
await gns3.open_project(copy["project_id"])

# A disk image from this machine; GNS3 tells its type from the content
def show(done: int, total: int | None) -> None:
    print(f"{done}/{total}")

image = await gns3.upload_image("vendor/router.qcow2", "router.qcow2", progress=show)
print(image["checksum"])

# Snapshots get new ids whenever GNS3 loads the project: use names
await gns3.create_snapshot(project_id, "before-change")
snapshot = await gns3.find_snapshot(project_id, "before-change")
await gns3.restore_snapshot(project_id, snapshot["snapshot_id"])
```

`upload(method, path, source)` and `download(method, path, dest)` do the same for endpoints
without a method.

### Nodes, links and lookups

GNS3 drops node settings it does not know without an error, its template endpoint ignores
everything but name and position, and links are addressed by adapter and port numbers. These
helpers deal with that and return data (no printing, no retries you did not ask for):

```python
# Create from a template; name, position and settings applied and read back
template = await gns3.find_template("Ubuntu Cloud Guest")
created = await gns3.add_node(
    project_id, template["template_id"], x=0, y=0, name="ops1",
    properties={"ram": 8192, "hda_disk_image": "ops1.qcow2", "adapter_type": "virtio-net-pci"},
)
print(created.node["node_id"], created.unapplied)   # {} when GNS3 took every setting

# Change settings later (node stopped); each goes top-level or under "properties"
update = await gns3.update_node_properties(project_id, node_id, {"cpus": 4, "console_type": "vnc"})

# Start and wait until GNS3 reports it (the device OS may need longer)
await gns3.start_node(project_id, node_id)
checks = await gns3.wait_for_node_status(project_id, node_id, "started")   # 0 = not yet

# Links by port name or (adapter, port); check a change before making it
topology = await gns3.load_topology(project_id)
a, b = topology.port("R1", "GigabitEthernet0/0"), topology.port("SW1", "Ethernet3")
if topology.find_link(a, b) is None:
    topology.check_connect(a, b)             # GNS3LinkError: unknown port, port in use (.link_id)
    await gns3.create_link(project_id, {"nodes": [a.api(), b.api()]})

# Several changes: check them all, in order, before sending any
old = topology.link_on_port(a.node_id, a.adapter, a.port)
c = topology.port("R2", "GigabitEthernet0/0")
topology.apply_disconnect(old["link_id"])   # frees R1's port for the next change
topology.apply_connect(a, c)                # a second connect on the same port would fail here
await gns3.delete_link(project_id, old["link_id"])
await gns3.create_link(project_id, {"nodes": [a.api(), c.api()]})
```

| Module | What it has |
|---|---|
| `gns3v3.nodes` | `add_node` (survives a slow first use of big templates: `CreatedNode.late`, `GNS3NodeCreateTimeout`, `GNS3NodePartiallyCreated`), `update_node_properties`, `wait_for_node_status`, `resolve_node_names` (`*`, `R*`, `R[123]`, JSON lists), `split_node_properties`, `find_unapplied_properties`, `switch_ports_mapping`, `NODE_UPDATE_TOP_LEVEL_FIELDS` |
| `gns3v3.links` | `Topology` (`port`, `ports`, `port_in_use`, `link_on_port`, `check_connect`, `check_disconnect`, `apply_connect` / `apply_disconnect` to check a list of changes in order, `is_planned`, `link_ports` (both ends of a link, named), `find_link`), `Port`, `link_spec`, `find_link`; filters: `check_link_filters`, `normalize_link_filters`, `set_link_filters`; `recreate_link`, `resume_link`, `unisolate_node` (GNS3 3.0 workarounds) |
| `gns3v3.find` | `find_project` (`GNS3AmbiguousNameError` when names repeat), `find_node`, `find_template`, `find_snapshot`, `find_compute`, `find_user` (by username), `find_group`, `find_role`, `find_privilege`, `find_pool`, `find_appliance` |
| `gns3v3.access` | `check_ace`, `acl_path`, `ace_update`, `ace_matches`, `find_aces`, `delete_aces_on`, `user_changes`, `membership_changes`, `resolve_privileges`, `set_group_members`, `set_role_privileges`, `set_pool_resources`, `add_pool_resource`, `remove_pool_resource`, `delete_pool`, `get_pool_records`, `forget_pool_record`, `renew_pool_record`, `remove_pool_record` (GNS3 3.0 work-arounds; see below) |
| `gns3v3.images` | `template_image_refs` (a template's image settings; Docker image names left out), `image_matches` (file name, relative or server path), `templates_using_image`, `unused_images` (what `prune_images` deletes; nodes may still use them), `find_image`, `find_templates_using_image`, `find_unused_images`, `TEMPLATE_IMAGE_FIELDS` |
| `gns3v3.projects` | `delete_failure_hint`: the fix command for "Permission denied" on project delete (GNS3 3.0.x) |
| `gns3v3.notifications` | `NotificationStream` (reconnecting, state: `connected`, `error`, `connections`, `last_ping`), `iter_notifications` (one connection), `parse_notification`, `notifications_path`, `NOTIFICATION_READ_TIMEOUT` |
| `gns3v3.capture` | `save_capture` (a live capture stream to a file, whole packets, until a duration, idle time or size limit), `SavedCapture`, `PcapCutter`, `CAPTURE_TIMEOUT` |
| `gns3v3.transfer` | `iter_source` (a file or bytes in chunks), `save_response` (a streamed answer to a file), `ProgressCallback`, `TRANSFER_TIMEOUT`, `CHUNK_SIZE` |

### Link filters and captures

Filters run on a link with at least one VPCS, Qemu, Docker, IOU, Dynamips, VMware,
VirtualBox, cloud or NAT end; switch-to-switch links have none. `set_link_filters` checks the
set against the link's available filters first and raises `GNS3LinkError` instead of sending
values GNS3 would store but not apply. `{}` removes them all.

```python
await gns3.set_link_filters(project_id, link_id, {
    "delay": [50, 5],          # latency ms, jitter ms
    "packet_loss": [10],       # percent
    "bpf": ["icmp"],           # drops what matches
})
link = await gns3.set_link_filters(project_id, link_id, {})
link_id = link["link_id"]      # new on GNS3 3.0, see below

# A capture needs a running node on the link; GNS3 streams it as long as it runs
await gns3.start_capture(project_id, link_id, "uplink.pcap")
saved = await gns3.download_capture(project_id, link_id, "uplink.pcap", duration=30, idle=5)
print(saved.packets, saved.ended)   # "duration", "idle", "max_bytes" or "capture_stopped"
await gns3.stop_capture(project_id, link_id)
```

The file holds whole packets only, so Wireshark opens it without a "cut short" warning.

GNS3 3.0 computes ignore an empty filter set: removed filters keep running, and a suspended
link without filters stays dead after GNS3 resumes it (fixed in 3.1). On 3.0,
`set_link_filters(..., {})`, `resume_link` and `unisolate_node` delete the link and create it
again between the same ports (`recreate_link`): it gets a new link_id, and a capture on it
ends. Avoid `reset_link` on 3.0.6: afterwards GNS3 no longer counts the link on its ports and
nodes until the project is opened again.

### Notifications

GNS3 streams what changes as it happens. The controller's stream has `project.*` (created,
opened, updated, closed, deleted), `compute.*`, `template.*` and some `log.warning`; a
project's stream has `node.*`, `link.*`, `drawing.*`, `snapshot.restored` and `log.*`. Node,
link and drawing changes come only on a project's stream.

```python
stream = gns3.notifications(project_id)      # None: the controller's
async for message in stream:                 # {"action": "node.updated", "event": {...}}
    if message["action"] == "node.updated":
        print(message["event"]["name"], message["event"]["status"])
```

GNS3 pings every 5 s on a quiet stream (left out unless `pings=True`; the latest is
`stream.last_ping`, the server's CPU, memory and disk use). A connection silent for 30 s
(`read_timeout`) counts as dropped: the stream connects again after 5 s, doubling up to 60 s.
Events sent in between are lost; GNS3 keeps no history. A missing project (404) or a failed
new login ends the loop with the error. Cancel the task that reads, or iterate inside
`contextlib.aclosing(stream.__aiter__())`, to close the connection at once. On GNS3 3.0.6
every compute event comes twice. GNS3 means to close a project (`auto_close` on) 5 s after
its last stream ends; for HTTP streams that wait is cancelled with the stream on 3.0.6, so
the project stays open.

### Computes

GNS3 lists only the computes added to it; the built-in `local` one is not listed, but
`"local"` works as a compute_id for the image and VM lists (the default). GNS3 3.0 needs a
password for a new compute (`create_compute` raises `GNS3UnsupportedError` without one) and
answers 500 for `get_compute("local")`. Passwords come back as `**********`.

```python
compute = await gns3.create_compute(
    {"protocol": "http", "host": "192.0.2.20", "port": 3080, "user": "gns3", "password": "pw"},
    connect=True,                            # fails now if the host does not answer
)
images = await gns3.get_compute_docker_images()          # [{"image": "alpine:3.20"}, ...]
idlepc = await gns3.get_compute_auto_idlepc("c7200", "c7200-adventerprisek9-mz.124-24.T5.image", 512)
```

`get_compute_auto_idlepc` makes and deletes a temporary project named `AUTOIDLEPC`, and first
deletes every project with that name.

### Users, groups, roles and ACL entries

GNS3 v3 grants access with ACL entries: a user or a group gets a role (a set of privileges
such as `Project.Audit`) on a path such as `/projects/<project_id>`; an entry also applies
below its path unless `propagate` is False. A resource pool groups projects so one entry on
`/pools/<pool_id>` covers them all.

```python
user = await gns3.create_user({"username": "student1", "password": "at-least-8-chars"})
group = await gns3.create_group("students")
await gns3.set_group_members(group["user_group_id"], [user["user_id"]])   # exactly these

role = await gns3.create_role("lab-user", "Use labs, change nothing else")
await gns3.set_role_privileges(role["role_id"], ["Project.Audit", "Node.Audit", "Node.Console"])

pool = await gns3.create_pool("week-1")
await gns3.set_pool_resources(pool["resource_pool_id"], [project_id])

if not await gns3.find_aces(path=f"/pools/{pool['resource_pool_id']}", group_id=group["user_group_id"]):
    await gns3.create_ace({
        "ace_type": "group", "group_id": group["user_group_id"],
        "role_id": role["role_id"], "path": f"/pools/{pool['resource_pool_id']}",
    })
```

What the client does about GNS3 3.0.6 (`gns3v3.access` has the details):

- `create_ace` refuses an entry without the id its `ace_type` needs (GNS3 answers 500), and
  maps the `/users/<id>`, `/groups/<id>` and `/roles/<id>` paths that
  `/access/acl/endpoints` lists to the `/access/...` paths GNS3 accepts;
  `get_acl_endpoints` returns them mapped. GNS3 stores identical entries twice: look first
  with `find_aces`
- `update_ace` sends the whole entry GNS3 wants (the current one with your changes); GNS3
  does not check the path on update
- `delete_user`, `delete_group`, `delete_role` and `delete_pool` also delete the ACL entries
  on the deleted object's path, which GNS3 keeps
- `update_user` leaves out a username or email equal to the user's own (GNS3 answers 400
  "already registered" for them)
- `remove_group_member` and `remove_role_privilege` raise `GNS3Error` for a user who is not a
  member or a privilege the role does not have (GNS3 answers 500)
- removing a project from one pool takes it out of every pool in GNS3;
  `remove_pool_resource` puts it back into the others, and raises `GNS3Error` for a pool
  that does not hold the project (GNS3 answers 500 when it is in another pool). Pools hold
  projects only
- GNS3 keeps one pool record per project, with the project's name, and names must be
  unique. GNS3 3.0 keeps a record nobody needs (`supports("pool_records")` is False): a
  deleted pool leaves the records of its projects (users whose Project.Audit is on
  `/projects` stop seeing those projects, and no API lists the records), a deleted project
  stays listed in its pools, and a renamed project keeps its old name in the record. A name
  left in a record cannot join any pool again (GNS3 answers 500 "Database error"). On 3.0
  the client works around it: `delete_pool` takes the projects out first (projects in other
  pools stay there), `delete_project` removes the project's record, a new name in
  `update_project` renews it, and `add_pool_resource` repairs a record a pool lists and
  tries again. For a record no pool lists, `add_pool_resource` raises `GNS3Error`:
  `remove_pool_record(project_id)` removes it with a throwaway pool (and a throwaway
  project with that id when the project is gone); the id is in the controller database
  (`gns3_controller.db`, table `resources`). `get_pool_records` lists the records pools hold
- built-in groups and roles cannot be renamed or deleted (403), but GNS3 lets you change the
  privileges of built-in roles; the super admin cannot be deleted

### Appliances, symbols and the controller

```python
appliance = await gns3.find_appliance("Open vSwitch")
template = await gns3.install_appliance(appliance["appliance_id"])   # the new template
template = await gns3.install_appliance(vmx_id, version="14.1R4.8")  # needs the images

symbol = await gns3.upload_symbol("my-router.svg", Path("my-router.svg").read_bytes())
await gns3.check_version("3.0.6")            # GNS3ConflictError if the server runs another
```

`install_appliance` answers with the template it made (GNS3 answers 204 and nothing else, so
templates are compared before and after). `add_appliance_version` lasts only until the next
`get_appliances()`, which re-reads the appliance files. `upload_symbol` refuses a name that
exists unless `overwrite=True` (GNS3 replaces it without asking); GNS3 3.0 cannot delete
symbols. `get_symbol_dimensions` answers 60 x 60 for a symbol GNS3 does not have.
`shutdown_controller` stops the GNS3 server (local servers only) and `reload_controller`
re-reads its settings and projects on disk.

### Errors

```python
from gns3v3 import GNS3ConflictError, GNS3Error, GNS3NotFoundError

try:
    await gns3.delete_node(project_id, node_id)
except GNS3NotFoundError:
    pass                                  # already gone
except GNS3ConflictError as exc:
    print(exc.detail)                     # GNS3's reason, e.g. the node must be stopped
```

| Exception | When |
|---|---|
| `GNS3Error` | base class of everything below |
| `GNS3APIError` | any HTTP error answer; `.status_code`, `.method`, `.path`, `.detail`, `.response` |
| `GNS3AuthError` | 401 after a new login (wrong user or password) |
| `GNS3PermissionError` | 403 |
| `GNS3NotFoundError` | 404 |
| `GNS3ConflictError` | 409 |
| `GNS3UnsupportedError` | `require()` on a server too old for the feature |
| `GNS3LinkError` | a link change that cannot work (checked before sending); `.reason`, `.link_id`, `.available_names`, ... |
| `GNS3NodeCreateTimeout` | `add_node`: GNS3 still busy and no single new node appeared; do not create again |
| `GNS3NodePartiallyCreated` | `add_node`: the node exists, but renaming/placing or its settings failed; `.node`, `.step` |
| `GNS3AmbiguousNameError` | a lookup by name found several objects |

`GNS3APIError` is also an `httpx.HTTPStatusError`, so code that catches httpx errors keeps
working. Connection errors and timeouts stay httpx exceptions (`httpx.ConnectError`,
`httpx.TimeoutException`); a timeout's message says which limit ran out.

### GNS3 3.1 features

GNS3 3.1 adds refresh tokens, API keys, batch node and link calls, project sharing and more.
Check the server before you use one:

```python
if await gns3.supports("nodes_batch"):
    ...
await gns3.require("api_keys")            # GNS3UnsupportedError on 3.0

version = await gns3.server_version()     # ServerVersion(major=3, minor=0, patch=6, ...)
version.at_least(3, 1)
```

`gns3v3.FEATURES` lists the feature names and the version each needs. A prerelease such as
3.1.0a8 counts as 3.1.

## Development

The package lives in the [gns3-mcp](https://github.com/ChistokhinSV/gns3-mcp) repository,
in `packages/gns3v3`.

```bash
pip install -e "packages/gns3v3" pytest pytest-asyncio
pytest packages/gns3v3/tests
mypy --strict packages/gns3v3/src/gns3v3
```

Tests run against an in-memory fake GNS3 server (`tests/fake_gns3.py`); no lab is needed.

## License

MIT
