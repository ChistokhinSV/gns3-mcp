# Changelog

## 0.9.0

Pool records that GNS3 3.0 leaves behind (GM-134). Tested against GNS3 3.0.6.

- GNS3 keeps one pool record per project (id, name; names unique). GNS3 3.0.6 keeps a record
  after a pool with the project in it is deleted (the project stays hidden from users whose
  Project.Audit is on `/projects`; no API lists the record), after the project is deleted
  (it stays listed in its pools), and keeps the old name after a rename. A name left in a
  record cannot join any pool again: GNS3 answers 500 "Database error"
- `delete_pool` takes the pool's projects out first (projects in other pools stay there),
  deletes the ACL entries on the pool before the pool (GNS3 3.1 refuses to delete a pool
  that ACL entries use) and returns the ids of the projects it held
- On GNS3 3.0: `delete_project` removes the project's pool record, and `update_project`
  with a new name renews it (the project leaves its pools for a moment and goes back)
- `add_pool_resource` repairs a pool record that a pool lists and that keeps the project's
  name taken (renewed, or deleted when its project is gone) and tries again; for a record
  no pool lists it raises `GNS3Error` naming `remove_pool_record`
- `remove_pool_resource` raises `GNS3Error` for a pool that does not hold the project
  (GNS3 answered 500 when the project is in another pool)
- New: `get_pool_records()` (project id -> `{"name", "pools"}`), `remove_pool_record(project_id)`
  (also a record no pool lists: a throwaway pool takes the project and lets it go, with a
  throwaway project of that id when the project is gone); `gns3v3.access`
  `add_pool_resource`, `delete_pool`, `forget_pool_record`, `renew_pool_record`
- `FEATURES["pool_records"]` (3.1): GNS3 3.1 deletes and renames pool records with the
  project and deletes them with the pool, so the 3.0 work-arounds are skipped there

## 0.8.0

Users, groups, roles, ACL entries, resource pools, appliances, symbols and controller routes
(GM-117). Tested against GNS3 3.0.6.

- Users: `get_users`, `get_user`, `create_user`, `update_user`, `delete_user`,
  `get_user_groups`, `get_current_user`, `update_current_user`. Groups: `get_groups`,
  `get_group`, `create_group`, `update_group`, `delete_group`, `get_group_members`,
  `add_group_member`, `remove_group_member`. Roles: `get_roles`, `get_role`, `create_role`,
  `update_role`, `delete_role`, `get_role_privileges`, `add_role_privilege`,
  `remove_role_privilege`, `get_privileges`. ACL: `get_acl`, `get_ace`, `create_ace`,
  `update_ace`, `delete_ace`, `get_acl_endpoints`. Pools: `get_pools`, `get_pool`,
  `create_pool`, `update_pool`, `delete_pool`, `get_pool_resources`, `add_pool_resource`,
  `remove_pool_resource`
- Appliances: `get_appliances(update=, symbol_theme=)`, `get_appliance`,
  `add_appliance_version`, `install_appliance(appliance_id, version)` (returns the template
  it made). Symbols: `get_symbols`, `get_default_symbols`, `get_symbol_dimensions`,
  `upload_symbol(name, data, overwrite=False)`. Controller: `check_version`,
  `get_statistics`, `get_iou_license`, `update_iou_license`, `reload_controller`,
  `shutdown_controller`
- Lookups (`gns3v3.find` and the client): `find_user` (by username), `find_group`,
  `find_role`, `find_privilege`, `find_pool`, `find_appliance`; `named`/`find_named` take
  `key=` for the name field
- `gns3v3.access`: `check_ace`, `acl_path`, `ace_update`, `ace_matches`, `find_aces`,
  `delete_aces_on`, `user_changes`, `membership_changes`, `resolve_privileges`,
  `set_group_members`, `set_role_privileges` (names or ids), `set_pool_resources`,
  `remove_pool_resource`; `set_*` return `{"added": [...], "removed": [...]}`
- GNS3 3.0.6 facts and what the client does about them: an ACE without the id its
  `ace_type` needs answers 500 "Database error" (refused first); `/access/acl/endpoints`
  lists `/users/<id>`, `/groups/<id>`, `/roles/<id>` but ACE create refuses them and access
  checks use `/access/users/<id>` (mapped); identical ACEs are stored twice; ACE update
  needs the whole entry and does not check the path (merged from the current entry);
  deleting a user, group, role or pool leaves the ACEs on its path (deleted too); a user
  update with its own username or email answers 400 (left out); removing a non-member or a
  privilege the role lacks answers 500 (checked first, `GNS3Error`); removing a project from
  one pool takes it out of all pools (put back into the others); a deleted project stays in
  its pools; built-in roles' privileges can be changed; `install_appliance` answers 204
  without the template; a version added with `add_appliance_version` is dropped by the next
  `get_appliances`; `upload_symbol` would replace a symbol silently (refused unless
  `overwrite=True`); `get_symbol_dimensions` answers 60 x 60 for an unknown symbol
- FakeGNS3 (tests): only `GET /v3/version` is built in, so `POST /v3/version` can be routed

## 0.7.0

Computes and the notification streams (GM-116, part 2). Tested against GNS3 3.0.6.

- Computes: `get_compute`, `create_compute(compute, connect=False)`, `update_compute`,
  `delete_compute`, `connect_compute` (409 with GNS3's reason when the host does not answer),
  `get_compute_docker_images`, `get_compute_virtualbox_vms`, `get_compute_vmware_vms`
  (compute_id defaults to `"local"`; 409 when VirtualBox or VMware is not installed there),
  `get_compute_auto_idlepc(platform, image, ram)` (300 s read timeout; GNS3 deletes every
  project named `AUTOIDLEPC`), `find_compute` (in `gns3v3.find` too). `get_computes` moved
  to the computes section
- GNS3 3.0 facts: the built-in `local` compute is not listed and `GET /computes/local`
  answers 500 (GNS3 looks it up as a UUID); a new compute without a password answers 500 and
  is not stored, so `create_compute` raises `GNS3UnsupportedError` there (FEATURES
  `compute_without_password`, 3.1); the compute id comes from GNS3, an id in use answers 400;
  passwords read back as `**********`
- `gns3v3.notifications`: `NotificationStream` (also `client.notifications(project_id)`,
  async only) yields the controller's or a project's events as dicts, without GNS3's 5 s
  pings unless `pings=True` (`last_ping` keeps the latest: the server's CPU, memory and disk
  use). Reads with a 30 s timeout (`NOTIFICATION_READ_TIMEOUT`) instead of waiting forever,
  so a dead connection is noticed; it connects again after 5 s, doubling up to 60 s
  (`reconnect=False` ends instead). 404 (missing project) and a failed new login end the
  loop with the error. State for other tasks: `connected`, `error`, `connections`,
  `last_event_at`. `iter_notifications` is one connection; `parse_notification` skips blank
  and broken lines
- `Topology.links_between(node_a, node_b)`: every link between two nodes given by name,
  either direction, on any ports (`GNS3LinkError` NODE_NOT_FOUND for an unknown name)
- Seen on GNS3 3.0.6: the controller stream has `project.*`, `compute.*`, `template.*` and
  some `log.warning`; node, link and drawing events only come on a project's stream; every
  compute event comes twice; ending an HTTP project stream does not close the project, even
  with `auto_close` on: GNS3's close-after-5-s runs in the stream's cleanup and is cancelled
  with it (the web UI's WebSocket stream does close it)

## 0.6.0

Link filters, packet capture, bulk node actions and more node and project endpoints (GM-116,
part 1). Tested against GNS3 3.0.6.

- Link filters: `get_available_link_filters`, `set_link_filters(filters, check=True)`.
  `gns3v3.links.check_link_filters` checks a set against the link's available filters (types,
  value count, integer ranges with units) and raises `GNS3LinkError` with the new reasons
  `filters_not_supported`, `unknown_filter`, `bad_filter_value`; `normalize_link_filters`
  gives the form GNS3 stores (a filter whose first value is 0 or "" is off). BPF drops the
  packets that match
- Links: `update_link`, `suspend_link`, `resume_link`, `reset_link`, `recreate_link`,
  `get_link_iface` (Cloud/NAT links; 409 for others)
- GNS3 3.0 workarounds (FEATURES `link_filters_clear`, 3.1): 3.0 computes ignore an empty
  filter set, so removed filters keep running, also after the nodes restart; and GNS3 resumes a
  link by sending its filters, so a link without filters stays dead after suspend or isolate.
  On 3.0, `set_link_filters(..., {})`, `resume_link` and `unisolate_node` therefore delete the
  link and create it again (`recreate_link`: same ports, suspension, style and labels; new
  link_id; a capture on it ends). GNS3's own `reset_link` does not help: after it the
  controller no longer counts the link on its ports and nodes until the project is opened
  again (ports look free, `get_node_links` skips it, a node stop no longer ends its capture)
- Packet capture: `start_capture(capture_file_name, data_link_type)`, `stop_capture`,
  `download_capture(dest, duration=, idle=, max_bytes=, progress=)` -> `SavedCapture(path,
  bytes, packets, ended)`. GNS3 streams a running capture without end, so `gns3v3.capture`
  stops at the first limit reached (`ended`: `capture_stopped`, `duration`, `idle`,
  `max_bytes`) and writes whole pcap packets only, through `<dest>.part`. A capture needs a
  running node on the link, ends when an end node stops or reloads, and its file stays empty
  until the first packet
- Nodes: `start_all_nodes`, `stop_all_nodes` (switches keep running), `suspend_all_nodes`,
  `reload_all_nodes` (starts stopped nodes too), 600 s read timeout; `reset_all_consoles`,
  `reset_node_console`; `duplicate_node(x, y, z=0, name=None)` (node stopped; GNS3 names the
  copy PC2 -> PC3, gives it a new console port and copies its files); `get_node_links`,
  `isolate_node`, `unisolate_node` (returns the node's links)
- Qemu node disks: `create_node_disk_image(disk_name, format, size)` (MB),
  `extend_node_disk_image(extend)` (MB), `delete_node_disk_image`. GNS3 3.0.6 and 3.1 cannot
  make vmdk: they send qemu-img the format "vdmk" (node route 409, images route 500); raw,
  qcow2, vdi and vpc work
- Dynamips idle-PC: `get_idlepc_proposals` (`"0x60630d30 [69]"`: set the hex part),
  `get_auto_idlepc`, 300 s read timeout (about 20 s on the lab)
- Projects: `get_project_stats` (nodes, links, drawings, snapshots), `is_project_locked`,
  `lock_project`, `unlock_project`

## 0.5.0

Helpers for the gns3-mcp template and image actions (GM-124). Tested against GNS3 3.0.6.

- `gns3v3.images`: GNS3 does not show which template uses which image, so this module reads
  it from the templates' image settings (`TEMPLATE_IMAGE_FIELDS`: Qemu disks, CD-ROM, BIOS,
  kernel, initrd; Dynamips `image`; IOU `path`; Docker image names are not files and are left
  out). `template_image_refs`, `image_matches` (file name, path relative to the images
  folder, or server path), `templates_using_image`, `unused_images` (what `prune_images`
  deletes; nodes keep their own image settings and may still use them), `find_image`
  (`GNS3AmbiguousNameError` when two folders hold the file name), `find_templates_using_image`,
  `find_unused_images`; client methods of the same names
- `duplicate_template(template_id, name=...)` renames the copy (GNS3 gives it the original's
  name)

## 0.4.0

Helpers for the Ansible collection chistokhinsv.gns3v3 (GM-126). Tested against GNS3 3.0.6.

- `gns3v3.drawings`: SVG builders `rectangle_svg`, `ellipse_svg`, `line_svg` (end point as an
  offset, may be negative), `text_svg` (size as GNS3 computes it for TypeWriter); attribute
  values are XML-escaped. A drawing name lives in a `data-name` attribute of the root `<svg>`:
  `drawing_name(svg)`, `set_drawing_name(svg, name)` (None removes it), `named_drawings`,
  `find_drawing(client, project_id, name)` (`GNS3AmbiguousNameError` if several). GNS3 keeps
  the SVG as sent; a GUI edit rewrites it and drops the name
- `gns3v3.nodes.node_property(node, key)`: a setting read where GNS3 keeps it (top-level
  NodeUpdate field or under `properties`; IOU `adapters` as `ethernet_adapters`)
- `gns3v3.nodes.changed_properties(node, properties)`: the settings whose value differs, i.e.
  what an idempotent update must send
- Client: `get_computes()`, `find_drawing()`, `create_project(project_id=...)`,
  `download_node_file()` (binary-safe, to a file); `write_node_file` takes bytes too (sent as
  application/octet-stream)
- Project and node file paths are URL-quoted like image paths (spaces, `#`, `?` in names)

## 0.3.0

Endpoints for tools that check before they change (Ansible modules), and streamed file
transfers (GM-115). Tested against GNS3 3.0.6.

- Projects: `get_project`, `update_project` (PUT, only the keys given), `load_project` (a
  `.gns3` file on the server), `duplicate_project`, `export_project` (portable archive to a
  file; `include_snapshots`, `include_images`, `reset_mac_addresses`, `keep_compute_ids`,
  `compression`, `compression_level`), `import_project` (from a file or bytes; new UUID unless
  `project_id` is given; the project comes back closed), `download_project_file` (any file of the
  project folder to disk)
- Snapshots: `create_snapshot`, `delete_snapshot`, `restore_snapshot`, `find_snapshot` (by
  exact name). GNS3 gives snapshots new ids each time it loads the project (restore, close and
  open): look them up by name
- Nodes and links: `get_node`, `get_link`
- Templates: `create_template`, `update_template`, `delete_template` (`prune_images`),
  `duplicate_template` (the copy keeps the name)
- Images: `get_images` (`image_type`), `get_image`, `upload_image` (`install_appliances`),
  `create_qemu_image`, `delete_image`, `prune_images`, `install_images`
- `upload()` and `download()`: any endpoint that takes or returns a file. Files stream in 1 MiB
  chunks, never read whole; `progress(bytes_done, bytes_total)` after each chunk (total `None`
  when GNS3 sends no size); a download goes to `<dest>.part` and is renamed when complete, or
  removed on error; after a 401 the upload is sent again with the new token. Default timeout
  `gns3v3.transfer.TRANSFER_TIMEOUT` (read 1 h, write 5 min)
- `request()` takes a callable as `content` (called once per attempt) for bodies that can be
  sent only once
- `Topology.link_ports(link)`: both ends of a link as `Port`s (node name, adapter and port
  numbers, port name), in GNS3's order. The port name comes from the node's port list, else
  GNS3's label on that end, else `adapter<a>/port<p>`; an end whose node is not in the node list
  is left out. Use it on a link `apply_disconnect` returns to say which cable it removes (GM-122).
  (Planned as 0.2.2, never published.)

## 0.2.1

Check a list of link changes in order (GM-121).

- `Topology.apply_connect(a, b)` and `Topology.apply_disconnect(link_id)`: check one change
  against the links and ports the changes before it left, then record it. A disconnect frees
  its ports for a later connect; a second connect on a port taken earlier raises
  `GNS3LinkError` `PORT_IN_USE` with the planned link's id. Nothing is sent to GNS3.
- Planned links have ids `planned-1`, `planned-2`, ... and `"planned": True`
  (`Topology.is_planned`); removed ones are in `Topology.removed_links`, and removing one again
  raises `LINK_NOT_FOUND` ("already removed by a planned disconnect").

## 0.2.0

GNS3 knowledge from the gns3-mcp tools, as functions that return data (GM-114).

- `gns3v3.nodes`: name patterns (`match_node_pattern`, `resolve_node_names`), where node
  settings go (`NODE_UPDATE_TOP_LEVEL_FIELDS`, `split_node_properties`, `node_update_payload`)
  and which ones GNS3 ignored (`find_unapplied_properties`), `switch_ports_mapping`,
  `update_node_properties` (`NodeUpdate`), `wait_for_node_status`, and `add_node`: create from a
  template, then name, place and configure the node, and find it by polling when GNS3 answers
  too late (`CreatedNode`, `GNS3NodeCreateTimeout`, `GNS3NodePartiallyCreated`)
- `gns3v3.links`: `Topology` (port names and numbers, ports in use, `check_connect`,
  `check_disconnect`, `find_link`), `Port`, `link_spec`, `GNS3LinkError` with a `reason`
- `gns3v3.find`: `find_project`, `find_node`, `find_template` by exact name
  (`GNS3AmbiguousNameError` for duplicate project names)
- `gns3v3.projects`: `delete_failure_hint` for the "Permission denied" bugs of GNS3 3.0.x
- client methods for the above, so the blocking `GNS3Client` has them too: `add_node`,
  `update_node_properties`, `wait_for_node_status`, `find_project`, `find_node`,
  `find_template`, `find_link`, `load_topology`

## 0.1.0

First release: the GNS3 API client of gns3-mcp 0.61, published on its own.

- `AsyncGNS3Client` (httpx) and blocking `GNS3Client` with the same methods
- JWT login on first use; one new login and retry when the server answers 401
- `request()`, `call()` and `stream()` for any `/v3` endpoint
- exceptions with GNS3's message: `GNS3APIError` (also an `httpx.HTTPStatusError`),
  `GNS3AuthError`, `GNS3PermissionError`, `GNS3NotFoundError`, `GNS3ConflictError`
- version gate for GNS3 3.1 features: `server_version()`, `supports()`, `require()`,
  `FEATURES`, `GNS3UnsupportedError`
- timeouts say which limit ran out (`ExplainTimeouts`)
