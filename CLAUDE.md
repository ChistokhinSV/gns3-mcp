# GNS3 MCP Server - Project Instructions

Project-specific instructions for working with the GNS3 MCP server codebase.

## Project Overview

MCP server providing programmatic access to GNS3 network simulation labs. Includes:
- Desktop extension (.mcpb) for Claude Desktop
- Agent skill with GNS3 procedural knowledge
- Console management for device interaction
- GNS3 v3 API client with JWT authentication

## Current Version: v0.65.0 (MCP Server) / v0.9.0 (gns3v3) / v0.7.0 (SSH Proxy)

**Latest Release:** v0.65.0 - SSH proxy login: MCP sends its GNS3 token (GM-136)
**SSH Proxy:** v0.7.0 - Least privilege: no docker.sock / pid host (GNS3 API discovery, ubridge scanner container), commands as `runner`

### Recent Changes (v0.26.0 - v0.65.0)

**SSH Proxy 0.7.0** - least privilege on the GNS3 host (GM-139, proxy only, no MCP release). Discovery = GNS3 API (`server/proxy_discovery.py` `GNS3ProxyDiscovery`: opened projects -> nodes, docker + `chistokhinsv/gns3-ssh-proxy` in properties.image + started + console; url `http://<CONTROLLER_HOST>:<console>`, MCP swaps localhost; no CONTROLLER_PASSWORD or GNS3 error -> `available: false` + message, HTTP 200). `server/gns3_api.py` `GNS3Login(httpx.Auth)`: login on first use, again once on 401 (discovery + widget_manager client; was a 24 h token never renewed). ubridge ports: `server/ubridge_ports.py` (scan /proc for `ubridge -H host:port`, atomic JSON `{ports, updated}`, read() None when missing/older than 60 s); compose service `gns3-ssh-proxy-ubridge` (pid host, user 65534, cap_drop ALL, network none, read_only, no-new-privileges) writes `/run/gns3-proxy/ubridge-ports.json` every 5 s into volume `ubridge-ports` (proxy mounts it ro; image dir owned 65534 so a new volume copies it); widget_manager reads the file (`UBRIDGE_PORTS_FILE`), else own /proc (pid host). Main proxy: no docker.sock, no pid host. `/local/execute`: `_run_command` in `asyncio.to_thread`, Popen as `PROXY_EXEC_USER` (default `runner` uid/gid 10001 made in the Dockerfile; `root` = old; non-root proxy cannot switch), env = PATH/LANG/LC_*/TZ/ANSIBLE_* + HOME/USER/LOGNAME/TERM, start_new_session + killpg on timeout, shell=False -> shlex.split. Dockerfile: ping setuid (VM ping_group_range `1 0`), /var/log/supervisor 700; entrypoint: /opt/gns3-ssh-proxy group runner mode 3775. `process_running()` replaces pgrep (not in the image: TFTP/nginx status were always stopped). Widgets: `VPCS-<node_id>` bridge candidate. Lab facts: ubridge listens on 0.0.0.0:<port 3xxxx-4xxxx>; GNS3 Docker nodes run Privileged + CapAdd ALL (a GNS3 user who may add Docker nodes is root on the host). Tests: `ssh-proxy/tests/test_least_privilege.py` (pytest in the image: 86 total) + nginx_check 20/20 (version read from main.py). Lab: side-by-side 0.7.0 on VM port 18022 in host network with the sidecar 17/17 (discovery of a lab proxy node, runner, no secrets, no socket, own PID ns, ping, widgets on a VPCS link); sidecar: uid 65534, CapEff 0, kill host pid 1 denied, no network, ro root

**v0.65.0** - SSH proxy 0.6.0 access control (GM-136). Proxy (`ssh-proxy/server/auth.py` `AccessControl`): any one of Bearer GNS3 token (checked via GNS3 `GET /v3/access/users/me` on CONTROLLER_HOST/PORT, sha256-keyed cache 60 s, rejects 10 s; active + superadmin unless `PROXY_REQUIRE_SUPERADMIN=false`), `X-API-Key` = `PROXY_API_KEY` (hmac.compare_digest), cookie `gns3proxy_<PROXY_ID|hostname>` (HttpOnly, SameSite=lax, 12 h, in-memory ids) from `/login` (GNS3 user+password, or empty user + key) valid only on browser paths (`/`, `/widgets`, `/http-proxy/`; API paths with cookie only = 401). Public: /health (+`auth` summary, no key), /version, /login, /logout, /api/proxy-mode, /favicon.ico, /nginx-health. Nothing configured = 503 everything. FastAPI middleware for its paths; nginx `auth_request /_auth` (X-Original-URI $request_uri) for static UI + `/http-proxy/`, `error_page 401 = @login` -> 302 /login?next=; nginx maps strip `gns3proxy_*` cookies, Bearer and X-API-Key before devices (Basic + own cookies pass). CORS `allow_credentials=False`. `GET /whoami`. `_tftp_path` confines TFTP names (resolve + is_relative_to; abs, `..`, root, NUL, symlink out refused). Tests `ssh-proxy/tests` (66 pytest in the image + `nginx_check.sh` 20 checks in a container, see its README). MCP: `gns3_mcp/server/proxy_http.py` `ProxyAuth(httpx.Auth)` + `proxy_client(timeout, **kw)`: Bearer token only for GNS3 host / SSH_PROXY_URL host / client base_url host, `GNS3_PROXY_API_KEY` -> X-API-Key, 401 -> `renew_access_token(rejected)` once + resend; `bind_gns3(getter)` in app lifespan; `GNS3Client.access_token()` / `renew_access_token()`. All 24 proxy httpx clients use it (AST guard in `tests/unit/test_proxy_auth.py`). `proxies:///status` adds `auth` + `login`. Old proxies ignore the headers. Lab: side-by-side 0.6.0 on VM port 18022 16/16 (browser login, forged token, tftp traversal, token renewal); new MCP vs 0.5.12 main proxy OK. Main proxy on the VM: host network, CONTROLLER_HOST=localhost, no config change needed; docker.sock + `pid: host` stay (follow-up)

**v0.64.2** - gns3v3 0.9.0 (GM-134). GNS3 keeps one pool record per project (`resources` table: id, name UNIQUE) linked to its pools; DELETE from one pool deletes it (out of all pools). GNS3 3.0.6 keeps a record after its pool is deleted (project hidden from `/projects`-level Project.Audit users; no API lists it), after its project is deleted (still listed in pools), and the old name after a rename; a name left in a record -> PUT pool resource 500 "Database error"; DELETE from a pool not holding the project but another pool does = 500. 3.1 (v3.1.0a8, gns3-server #3133) deletes/renames records with project and pool (pool delete drops records of ALL its projects, also from other pools) and refuses pool delete while ACEs use it (400). gns3v3: FEATURES `pool_records` (3.1); `access.get_pool_records` (id -> {name, pools}), `add_pool_resource` (500 -> repair listed stale record: renew or drop, retry; unlisted -> GNS3Error naming remove_pool_record), `remove_pool_resource` (GNS3Error when the pool lacks it), `delete_pool` (projects out first, shared ones kept on 3.0, ACEs before pool, returns held ids), `forget_pool_record` (client delete_project, 3.0), `renew_pool_record` (client update_project with name, 3.0), `remove_pool_record` (listed -> DELETE; unlisted -> throwaway pool, + throwaway project with that id if gone). 403 on pools -> skipped. FakePools in tests = stateful 3.0/3.1 model (FakeGNS3.fallback). Lab 21/21; the 4 gm117-* orphans removed via remove_pool_record (lab `resources` table empty). Root floor `gns3v3>=0.9.0`

**v0.64.1** - gns3v3 0.8.0 (GM-117, library only, no MCP actions). Client: users (`get_users/get_user/create_user/update_user/delete_user/get_user_groups/get_current_user/update_current_user`), groups (`get_groups/.../get_group_members/add_group_member/remove_group_member`), roles (`.../get_role_privileges/add_role_privilege/remove_role_privilege`, `get_privileges`), ACL (`get_acl/get_ace/create_ace/update_ace/delete_ace/get_acl_endpoints`), pools (`get_pools/.../get_pool_resources/add_pool_resource/remove_pool_resource`), appliances (`get_appliances(update=, symbol_theme=)`, `get_appliance`, `add_appliance_version`, `install_appliance` -> new template via before/after diff), symbols (`get_symbols`, `get_default_symbols`, `get_symbol_dimensions`, `upload_symbol(overwrite=False)`), controller (`check_version`, `get_statistics`, `get_iou_license`, `update_iou_license` merged, `reload_controller`, `shutdown_controller`), find_user (username)/group/role/privilege/pool/appliance (`find_named(key=)`). `gns3v3.access` = GNS3 3.0.6 work-arounds: ACE without its user/group id = 500 -> `check_ace`; endpoints list `/users|/groups|/roles/<id>` but create refuses them, access checks use `/access/...` -> `acl_path` (create + get_acl_endpoints); duplicate ACEs stored -> `find_aces`; ACE PUT needs whole entry, path unchecked -> `ace_update`; delete user/group/role/pool leaves ACEs on its path -> `delete_aces_on` in the client deletes; user update with own username/email = 400 -> `user_changes`; remove non-member / unassigned privilege = 500 -> checked, `GNS3Error`; project removed from one pool leaves all -> `remove_pool_resource` puts it back; `set_group_members/set_role_privileges/set_pool_resources` -> {added, removed}. Other facts: built-in roles' privileges changeable (groups/roles rename/delete 403), add privilege twice OK, add member twice 400, pools hold projects only (404), deleted project stays in pools, add_appliance_version in memory until next `get_appliances`, install missing image 404 (custom version) / 409 (built-in), upload_symbol replaces silently in GNS3, dimensions of unknown symbol 60x60, `shutdown` 403 unless local server. Never on the shared lab: update_current_user (lab admin), reload/shutdown, get_appliances(update=True), IOU license writes. Tests `packages/gns3v3/tests/test_access_and_controller.py`; lab 47/47 (symbol file removed via ssh). Root floor `gns3v3>=0.8.0`

**v0.64.0** - GM-131: MCP actions for the gns3v3 0.6.0/0.7.0 endpoints. New tool `compute` (17 tools; smoke EXPECTED_TOOLS 17; `tools/compute_tools.py`): list (table + note that `local` is not listed), get (password stripped), create (host/port required, protocol http, name kept unique, `options.connect`; `GNS3UnsupportedError` -> "3.0 cannot add a compute without a password"), update (`unapplied_properties`, password never compared or echoed), delete (dry run + nodes of OPENED projects on it), connect, docker_images/virtualbox_vms/vmware_vms (default compute `local`; `local` refused for get/update/delete: GNS3 3.0.6 answers 500). `link` one-link actions (`tools/link_control_tools.py`): link = `link_id` or `node_a`+`node_b` (`Topology.links_between`, new in gns3v3 0.7.0, folded in while unpublished; several -> INVALID_PARAMETER with each link's ends); get (ends with port names + `available_filters` type->params), filters (whole set; `GNS3LinkError` -> INVALID_PARAMETER + available_filters), suspend, resume, capture_start (409 -> start a node), capture_stop, capture_save (pcap in the transfer dir, default name = capture_file_name, refuses overwrite unless options.overwrite; limits duration/idle/max_bytes, idle default 2 s when no duration; 0 packets -> warning). Results of filters {} / resume / unisolate say `recreated` + `previous_link_id` (3.0 work-around = NEW link_id). `node` (`tools/node_action_tools.py`): duplicate (stopped; default x+100; 409 on running -> NODE_RUNNING; GNS3 3.0.6 "image ... is missing" while a slot names a `disk_create` disk -> hint: clear slot, duplicate, set on both), isolate, unisolate (recreated ids matched by ends), console_reset (name/pattern/`*`), disk_create/extend/delete (Qemu only, file name without path, qcow2/qcow/vpc/vdi/raw, vmdk refused; delete dry run warns about an attached slot), idlepc, idlepc_auto (saves the value via `update_node_properties`). `project` (`tools/project_state_tools.py`): stats, lock, unlock, start_nodes (no confirm), stop/suspend/reload_nodes (dry run listing the nodes that would change), read back -> `not_<status>` (stateless types skipped; suspend never lists). Left out: `reset_link` (unbinds the link on 3.0), compute auto idle-PC (deletes AUTOIDLEPC projects). Tests `tests/unit/test_link_node_compute_actions.py`

**v0.63.4** - gns3v3 0.7.0 (GM-116 part 2). `gns3v3.notifications.NotificationStream` (`client.notifications(project_id)`, async only): stream via `client.stream` (re-login on 401), read timeout 30 s (GNS3 pings every 5 s), reconnect 5 s doubling to 60 s, 404/failed login end with the error; pings dropped unless `pings=True` (`last_ping`), state `connected/error/connections/last_event_at`; break leaves the generator open until finalized (cancel task or `contextlib.aclosing`). MCP `NotificationManager.subscribe(client, project_id)` buffers it (no own httpx client/token any more), waits up to 3 s for the first ping, status `reconnects` + `server_usage`; tool docstring/instructions list real events (controller: project.*, compute.*, template.*, log.warning; node/link/drawing only on project stream). Computes: `get_compute`, `create_compute(connect=)`, `update/delete/connect_compute`, `get_compute_docker_images/virtualbox_vms/vmware_vms` (default "local"), `get_compute_auto_idlepc` (deletes every project named AUTOIDLEPC), `find_compute`. GNS3 3.0.6 facts: `local` not listed, `GET /computes/local` = 500 (UUID lookup); compute without password = 500 not stored -> FEATURES `compute_without_password` (3.1) + `GNS3UnsupportedError`; password reads `**********`; compute events come twice; HTTP project stream end never auto-closes the project (GNS3's 5 s wait is in the generator `finally`, cancelled; WebSocket does close). Tests `packages/gns3v3/tests/test_computes_and_notifications.py`, `tests/unit/test_notification_manager.py`; lab check 21/21

**v0.63.3** - GM-130 + gns3v3 0.6.0 (GM-116 part 1, library only, no new MCP actions). GM-130: GNS3 3.0.6 `POST /images/qemu` lists only qcow/qcow2/vmdk headers: vpc/vdi/raw are created, answered 500 and left on disk unlisted (undeletable via API); vmdk = "vdmk", rejected by qemu-img; qcow races GNS3's image folder watcher (500 "Database error", image listed). gns3v3 `create_qemu_image`: GNS3Error for vmdk/vdmk, `require("qemu_image_formats")` (3.1) for vpc/vdi/raw, 5xx -> `get_image` read back. MCP `QEMU_DISK_FORMATS` qcow2/qcow/vpc/vdi/raw, vmdk refused up front, `GNS3UnsupportedError` worded. Root floor `gns3v3>=0.6.0`. gns3v3 0.6.0: project stats/lock, `*_all_nodes` (600 s), console resets, `duplicate_node` (stopped node; PC2 -> PC3), node links, isolate/unisolate, Qemu node disks, idle-PC (300 s), `update_link`, filters (`check_link_filters`, `normalize_link_filters`, reasons `filters_not_supported`/`unknown_filter`/`bad_filter_value`), suspend/resume, reset, iface, captures (`gns3v3.capture`: `download_capture` -> `SavedCapture`, whole pcap packets, stops on duration/idle/max_bytes/capture end). GNS3 3.0 bugs worked around (FEATURES `link_filters_clear`): an empty filter set never reaches the compute (removed filters keep running; resume of a link without filters leaves it dead) -> `set_link_filters({})`, `resume_link`, `unisolate_node` call `recreate_link` (delete + create, NEW link_id). GNS3 `reset_link` drops the link from its ports/nodes in the controller until project reopen: avoid. The session's `gns3` MCP is `uvx gns3-mcp@latest` (PyPI), not the service: new MCP code is tried end-to-end only after release

**v0.63.2** - GM-128: `query_resource` never passed `format` on, so `node list`/`project list` (both route through `tools/resource_tools.py` -> `query_resource`) and table resources answered tables for `format="json"`. `ResourceManager.get_resource(uri, format)` passes `format` to handlers whose signature has it (`inspect.signature`; `?format=` in the URI wins via `setdefault`, dropped for handlers without it); `format_table(data, columns, format)` in project_resources + session_resources returns `json.dumps(data)` for json (all fields of the summaries; `[]` when empty). Handlers with format: list_projects, list_nodes, list_templates, list_console_sessions, list_ssh_sessions, get_proxy_registry, list_proxy_sessions. links:// and drawings:// are JSON only: `link`/`drawing` `format` described as not used. `tools/project_tools.list_projects_impl` is unused (main.py imports `resource_tools.list_projects`). Guards `tests/unit/test_resource_format.py` (incl. AST: every `format_table(` call passes `format=`)

**v0.63.1** - GM-129: Anthropic directory review of `skill-plugin` (gns3-lab-guide) found (1) display name naming the GNS3 brand without the maker -> displayNames `GNS3 Lab Guide (Unofficial)` / `GNS3 Lab (Unofficial)` (+ READMEs, GLOBAL_SKILL_INSTALLATION.md); (2) text setting up a server the plugin does not declare (`uvx gns3-mcp configure claude`, install page) -> SKILL.md "If the gns3 tools are missing" names the GNS3 Lab (Unofficial) plugin (`gns3-lab`) instead (reconnect with `/mcp` kept); skill-plugin README/description without server setup or the gns3-lab install command; (3) icon must be at `.claude-plugin/icon.png` -> `sync_skill_plugin.SHARED` mapping copies `plugin/assets/icon.png` there (plugin/ keeps `assets/icon.png`: README raw URLs and Pages use it). Guard `test_packaging::test_skill_plugin_passes_the_directory_review` (`SERVER_SETUP_TEXT` patterns: uvx, pip install, npx, claude mcp add, gns3-mcp configure, plugin install gns3-lab). Version bumped because the directory needs a new version

**v0.63.0** - GM-124: MCP actions for the GM-115 library calls. `project` += `get`, `update` (properties / new_name; read-back -> `unapplied_properties`; GNS3 3.0.6 IGNORES unknown ProjectUpdate keys, no 422), `duplicate` (new_name required, copy not opened), `export` (file on the MCP host, default `<transfer>/<safe name>.gns3project`, refuses overwrite unless `options.overwrite`; other options = library kwargs), `import` (opens + becomes current), `load` (server path; worked on the lab), `snapshot_list/create/delete/restore` (by name; delete/restore dry run unless confirm; restore re-opens project with VMs stopped). Target = `name` else current (`project_tools.resolve_project`). New tool `template` (16 tools; smoke test EXPECTED_TOOLS 16): `list/get/create/update/delete(options.prune_images)/duplicate(new_name default '<name> copy')` + `image_list` (templates using each) / `image_upload` (refuses existing name: GNS3 500) / `image_create` (vmdk sent as GNS3's 'vdmk') / `image_delete` (refused while a template names it) / `image_prune` (dry run lists unused + warns nodes may still boot from them; never confirm on the shared lab: 19 images/11.9 GB unused there). Template names kept unique (create/rename/duplicate refuse taken). `tools/local_files.py`: `GNS3_MCP_TRANSFER_DIR` (default `~/.gns3-mcp/transfers`), relative -> inside it; `build_http_app()` calls `confine_to_transfer_dir()` (HTTP/SSE: only inside); `ProgressReporter` = library progress -> `ctx.report_progress` (throttled 2 s). gns3v3 0.5.0: `gns3v3.images` (`TEMPLATE_IMAGE_FIELDS` qemu disks/cdrom/bios/kernel/initrd, dynamips `image`, iou `path`, docker excluded; `image_matches` filename / server path / relative path; `templates_using_image`, `unused_images`, `find_image` ambiguous -> `GNS3AmbiguousNameError`), `duplicate_template(name=)`. Root floor `gns3v3>=0.5.0`. Pre-existing: `node list format=json` returns a table (GM-128)

**v0.62.4** - PyPI README fix (GM-125) + gns3v3 0.4.0 (GM-126, for collection chistokhinsv.gns3v3 = GM-118, own repo). PyPI renders README with no base URL: relative img/links 404'd; now absolute (`raw.githubusercontent.com/.../master/` for images, `github.com/.../blob/master/` for links); `test_packaging::test_pypi_readme_has_no_relative_urls` covers README.md + packages/gns3v3/README.md. gns3v3 0.4.0: `gns3v3.drawings` (`rectangle_svg`/`ellipse_svg`/`line_svg`/`text_svg`, html-escaped attrs; name = `data-name` attr on root `<svg>`: `drawing_name`/`set_drawing_name`/`named_drawings`/`find_drawing` -> `GNS3AmbiguousNameError`; GNS3 3.0.6 keeps SVG as sent, GUI edit drops it), `nodes.node_property(node, key)` (top-level vs `properties`, IOU adapters -> ethernet_adapters), `nodes.changed_properties(node, props)`, client `get_computes`, `create_project(project_id=)`, `find_drawing`, `download_node_file`, `write_node_file(bytes)` (octet-stream), `_quote_path` on project/node file paths. MCP `export_tools.create_*_svg` delegate to `gns3v3.drawings`. Root floor `gns3v3>=0.4.0`. GNS3 3.0.6 facts found by the collection's lab tests: open/close answer 204 (read project back), locked node/drawing delete = 409 (unlock first), image upload over an existing name = 500 (delete first), project file write into a missing folder = 404 (new project has no folders, not even `project-files/`), Ethernet switch always `started`

**v0.62.3** - `link batch` disconnect entry names the cable (GM-122) + gns3v3 0.3.0 (GM-115; 0.2.2 never published, folded in): `Topology.link_ports(link)` -> `Port` per end (name from the node's port list, else GNS3 label, else `adapter<a>/port<p>`; unknown node left out). `set_connection_impl` reads the link `plan_disconnect` removed (`removed_links`) and fills `node_*`, `adapter_*`, `port_*`, `port_*_name` (were null). gns3v3 0.3.0 = P1 endpoints for idempotent Ansible modules (MCP tools don't use them yet; MCP actions = GM-124, after collection GM-118): `get_project`/`update_project`/`load_project`/`duplicate_project`, `export_project(dest, include_*, compression, compression_level)` -> file, `import_project(source, name, project_id)` (new uuid4 path; answers `closed`), `download_project_file`, snapshots `create`/`delete`/`restore` + `find_snapshot` (ids CHANGE on every project load: restore, close/open -> use names), `get_node`, `get_link`, templates `create`/`update`/`delete(prune_images)`/`duplicate` (copy keeps the name), images `get_images(image_type)`/`get_image` (metadata; 3.0 has no image download)/`upload_image(install_appliances)`/`create_qemu_image(format, size MB)`/`delete_image`/`prune_images`/`install_images` (last two act on the whole server: never against the shared lab). `gns3v3.transfer`: `iter_source` (1 MiB chunks via to_thread), `save_response` (`<dest>.part` + rename, removed on error), `ProgressCallback(done, total|None)`, `TRANSFER_TIMEOUT` (read 1 h); generic `upload()`/`download()`; `request(content=callable)` = body factory per attempt (401 retry resends a stream). Paths with `/` or spaces via `_quote_path`. Lab round-trip (export->import none/zip, 32 MiB upload) passed on 3.0.6. Root floor `gns3v3>=0.3.0`

**v0.62.2** - `link batch` validates ops in order (GM-121, gns3v3 0.2.1): `Topology.apply_connect(a, b)` / `apply_disconnect(link_id)` check one change against the state earlier ones left, then record it (`links`, `link_ids`, `port_usage`; planned links `planned-N` + `"planned": True`, `is_planned`; `removed_links`). `LinkValidator.plan_connect` / `plan_disconnect` = validate + record, with MCP wording for a port taken / link removed earlier in the batch. disconnect + connect on one port now validates and runs in one batch; duplicate connect on one port and duplicate disconnect are refused before any change (were: execution failure after partial changes). Root floor `gns3v3>=0.2.1`

**v0.62.1** - gns3v3 0.2.0 (GM-114): GNS3 logic moved out of the tools into data-returning library code. `gns3v3.nodes` (name patterns, `NODE_UPDATE_TOP_LEVEL_FIELDS`, property split + unapplied detection, `add_node` = create from template + name/position + follow-up PUT + late-node recovery, `update_node_properties`, `wait_for_node_status`), `gns3v3.links` (`Topology`: ports by name/number, port-in-use, `check_connect`/`check_disconnect`, `find_link` either direction), `gns3v3.find` (project/node/template by name, `GNS3AmbiguousNameError`), `gns3v3.projects.delete_failure_hint`. New errors `GNS3LinkError(reason)`, `GNS3NodeCreateTimeout`, `GNS3NodePartiallyCreated(step)` (original error as `__cause__`). Client methods `add_node`, `update_node_properties`, `wait_for_node_status`, `find_*`, `load_topology`. MCP keeps the wording only: `LinkValidator(Topology)` rewords errors, `create_node_impl` maps the exceptions to the old responses. Restart now checks status at 0/5/10/15 s (was 5/10/15)

**v0.62.0** - `packages/gns3v3` = PyPI `gns3v3` 0.1.0 (GM-113; epic GM-112: library GM-113..117 + 3.1 support GM-120, collection `chistokhinsv.gns3v3` GM-118): `AsyncGNS3Client` (one `request()` path, login on first use, one re-login on 401; `call`/`stream`), blocking `GNS3Client` (private event loop, methods generated from the async class, refuses a running loop), errors `GNS3APIError(GNS3Error, httpx.HTTPStatusError)` + 401/403/404/409 subclasses with GNS3's `detail`, version gate `FEATURES`/`ServerVersion`/`supports`/`require` (3.1 features, prereleases count). `gns3_mcp/server/gns3_client.py` = subclass keeping is_connected/connection_error, `authenticate()` retry loop, RuntimeError texts (unavailable, links), README semantics. Root dep `gns3v3>=0.1.0` + `[tool.uv.sources]` path (editable; not a uv workspace), requirements `-e ./packages/gns3v3`, Dockerfile installs the local copy, `prepare_mcpb.py` copies `gns3v3/` into the bundle and swaps the dep for httpx (bundle needs no PyPI gns3v3). Release workflow builds + `twine upload --skip-existing` gns3v3 before gns3-mcp. Bump gns3v3 by hand (pyproject + `__init__` + its CHANGELOG + root floor); test_packaging checks they agree

**v0.61.2** - `fastapi` dropped from deps/requirements.txt/Dockerfile (GM-119): not imported by `gns3_mcp`; FastMCP 2.13.0.2 (floor) and 4.x (fastmcp-slim) don't require it, 3.x/4.x mention it only in a docstring; HTTP app = starlette (via `mcp`) + uvicorn. Installs also lose annotated-doc. `NOT_IMPORTED` in test_packaging is now empty

**v0.61.1** - `docker` dropped from `[project] dependencies`, requirements.txt, Dockerfile (GM-111): only `ssh-proxy/server/docker_discovery.py` imports it and ssh-proxy has its own requirements.txt; MCP's `proxies://` asks the proxy over HTTP. Installs also lose requests/urllib3/charset-normalizer; root uv.lock re-locked. `test_packaging::test_runtime_dependencies_are_imported` (AST scan of `gns3_mcp/`, function-level imports count): every runtime dep must be imported or listed in `NOT_IMPORTED` with a reason (`fastapi` - not imported, FastMCP 3 serves HTTP via starlette from `mcp`)

**v0.61.0** - Updates (GM-110): `configure` asks last "update automatically?" (default yes) -> agent configs run `uvx gns3-mcp@latest` (needs internet at each start: no start offline, ~2 s vs 0.4 s), else pin `gns3-mcp@<ver>` + print `uvx gns3-mcp@latest configure <agent> --yes`; `--auto-update/--no-auto-update`, choice saved as `GNS3_MCP_AUTO_UPDATE` in `~/.gns3-mcp/.env`. Docs/rules use `uvx gns3-mcp@latest configure` (plain `uvx gns3-mcp` reuses uvx's first cached version). `server/update_check.py`: `gns3_connection check` adds `version` + `update_available` from PyPI JSON, `wait_for(shield(task), 0.3)` (slow answer fills the 6 h cache), reused SSL context (OS store + certifi, built in a thread), `GNS3_MCP_UPDATE_CHECK=false` off. Also (was 0.60.1, unreleased): Console reopens a dropped telnet connection in place (GM-108): `ConsoleManager._is_alive()` (writer closing / reader EOF or exception / reader task done) checked before reuse and before every write, because telnetlib3 4.x drops writes to a closed connection silently and `drain()` raises only after a reset. `_reopen()` keeps session_id, buffer, read_position, read-first state; `send()` reopens at most once and resends only if the write raised. Batch results get `warnings` from `pop_notice_by_node()`. `read` falls back to the captured buffer when reopen fails; sends to a stopped node = `NODE_STOPPED`. `sessions://console/` fixed (used a nonexistent `.connected`). `disconnect()` always drops the session. GM-109: `app.refresh_current_project()` (keep-alive, `gns3_connection` retry/reconnect) picks the first opened project only when none is selected; a selected project is never replaced (closed one stays selected; `validate_current_project` reports it). `check` shows `current_project`

**v0.60.0** - `skill-plugin/` = second plugin `gns3-lab-guide` (GM-107): skill + icon only, version = package (`just bump` + check_version). Directory refused `plugin/`: local MCP server and non-Markdown/JSON/YAML/image files only from Verified orgs. `scripts/sync_skill_plugin.py` copies `skills/` + `assets/icon.png` from `plugin/` (`--check`); test_packaging enforces sync, allowed file types, no server, version. SKILL.md got "If the gns3 tools are missing" (reconnect `/mcp` or `uvx gns3-mcp configure claude`). Also listed in our marketplace (install line; README says install one of the two, else the skill loads twice)

**v0.59.4** - `plugin/.mcp.json` env = `CLAUDE_PLUGIN_OPTION_GNS3_*` (GM-107; test_packaging enforces `CLAUDE_PLUGIN_OPTION_<KEY>` for every `${user_config.KEY}`). MCPB manifest keeps `GNS3_*`

**v0.59.3** - `cli.load_config_env` maps `CLAUDE_PLUGIN_OPTION_GNS3_{HOST,PORT,USER,PASSWORD}` -> `GNS3_*` (non-empty wins over inherited env, empty dropped) (GM-107). Plugin `.mcp.json` switches to those names in 0.59.4, after CI locked the plugin to 0.59.3 (two-step so the plugin never passes names its locked server ignores)

**v0.59.2** - Plugin = uv project (GM-107): `plugin/pyproject.toml` (Python >=3.12,<3.14, `gns3-mcp==X`, `package = false`) + `plugin/uv.lock` (87 pkgs, 168 KiB < 256 KiB directory limit), `.mcp.json` `uv run --locked --project ${CLAUDE_PLUGIN_ROOT} gns3-mcp`. Directory refuses PyPI versions as pins. Release workflow job `plugin-lock` (after build-windows) runs `scripts/update_plugin_lock.py X --wait 600` and pushes `chore(plugin): lock gns3-mcp X` to master; `just bump` skips the plugin; check_version allows plugin <= package. First plugin start (~30 s install) can hit Claude Code's 30 s MCP timeout once

**v0.59.1** - Plugin directory prep (GM-107): `plugin/.mcp.json` pins `uvx gns3-mcp==X` (bump/check scripts + test_packaging); plugin README "What it runs and contacts" + not-affiliated-with-GNS3 note; desktop app install = `claude plugin install gns3-lab --marketplace ChistokhinSV/gns3-mcp` in a terminal (desktop `/plugin ...` only opens the browser, which lists added marketplaces + Anthropic directory)

**v0.59.0** - `configure` picker `99. manual` / `configure manual` (GM-105): `MANUAL` pseudo-agent saves settings like any agent, then prints `manual_guide(env, settings_done=...)` with step 1 done; `--instructions` unchanged (print-only). `project delete` "Permission denied" (GM-104): GNS3 3.0.x bugs (0200 node folders, PR #2876; root-owned Docker files, PR #2874; both fixed in 3.1) explained, `context.fix_command` = `chown -Rh --reference` + `chmod -R u+rwX` on the project dir (`_delete_error` in project_tools.py)

**v0.58.1** - `configure.run()` catches KeyboardInterrupt/EOFError (GM-103): "Cancelled; nothing was written." or the files already written, exit 130; Windows late KeyboardInterrupt after EOFError absorbed (`_absorb_late_interrupt`); `_write_text` removes its tmp file in `finally`

**v0.58.0** - `gns3_mcp/configure.py` (GM-102): `gns3-mcp configure <agent>` (dispatched from cli.py) for 10 agents; settings in `~/.gns3-mcp/.env`, one `gns3` entry per agent MCP file (managed keys only, one-time `*.gns3-mcp-backup`, JSONC read but never rewritten when it has comments), rules file/marked block, `--project/--dry-run/--yes/--instructions`. Agent paths table = `AGENTS` (checked 2026-11-14 + Ansible Studio's tested table). `site/` (index.html + install.md for agents) deployed by `.github/workflows/pages.yml` to https://chistokhinsv.github.io/gns3-mcp; `site/icon.png` copied by the workflow (gitignored). README: install first

**v0.57.0** - `project(action="delete", name=, confirm=)` (GM-101): exact name only, dry run (id/status/path/node_count) unless `confirm=True`, clears current project if deleted. `node delete` resolves names like `set` (GM-100): pattern without `confirm=True` = dry run returning `matched_nodes`; JSON array deletes at once (unknown names skipped); batch result per node. Exact-name node delete unchanged. Rule: destructive bulk/irreversible actions take `confirm`, default is a dry run

**v0.56.6** - `node create` survives slow first use of big-image templates: 180 s timeout, then polls for the late node and names/places it; `TIMEOUT` error says do not re-create (GM-98). httpx timeouts get a message (`_ExplainTimeouts` transport in gns3_client.py). `query_resource` routes `topology_report` + `diagrams://` (GM-99); `ResourceManager.ROUTES` is the one routing table, `test_resource_uris.py` ties it to `@mcp.resource` and to URIs in client texts

**v0.56.5** - `project_docs` update returns `previous_length` + `stored_length` (read back after write) and a warning on mismatch (GM-96)

**v0.56.4** - icon (gecko climbing a network graph, feet are nodes): source `plugin/assets/icon.svg`, `python scripts/render_icon.py` writes `plugin/assets/icon.png` (1024) and `mcp-server/icon.png` (512); both committed

**v0.56.3** - instructions.md now in the PyPI wheel (`[tool.setuptools.package-data]`, GM-94); non-.py runtime files must be listed there (test + CI wheel check)

**v0.56.2** - Client texts use current tools (GM-93): instructions.md rewritten (128 lines), prompts and error hints fixed; `tests/unit/test_client_texts.py` fails on any call to a removed tool name in client-facing text

**v0.56.1** - published 0.56.0 + Dockerfile/smoke-test release fixes

**v0.56.0** - Claude plugin + MCPB uv runtime (GM-91, GM-92)
- `plugin/` = Claude plugin `gns3-lab` (Claude Code + Cowork): uv project (`plugin/pyproject.toml` + `uv.lock`, started with `uv run --locked --project ${CLAUDE_PLUGIN_ROOT} gns3-mcp`; was `uvx gns3-mcp@<ver>` before 0.59.2) + new `gns3-lab-automation` skill; repo is a marketplace (`.claude-plugin/marketplace.json`)
- Old `skill/` removed (pre-v0.47 tool names); skill now at `plugin/skills/gns3-lab-automation/`
- MCPB manifest 0.4 `uv` type: no uv.exe/bootstrap, deps from generated `mcp-server/pyproject.toml`; CLI 2.1.2; password via env; platforms darwin/win32
- Config chain: process env > --env-file/./.env > ~/.gns3-mcp/.env (`GNS3_MCP_ENV_FILE`); empty values = unset
- `GNS3_USER` now beats OS `USER` (macOS/Linux)

**v0.55.0** - Node properties that stick + batch fixes (GM-86..89)
- `node create` applies `properties` + explicit hw params via follow-up PUT (template endpoint drops them); read-back reports `unapplied_properties`
- `node set`: new `hda_disk_image`, `hdb_disk_image`, `cdrom_image`, `options`; `properties` passthrough; warns on dropped values; GNS3 error reasons surfaced
- Fixed silently dropped `console_type` (QEMU etc.) and switch `ports`
- `project close` 204 handled; `link batch` switch port names; `console` wait-only `send_and_wait` in batch
- GNS3 v3 NodeUpdate top-level fields are listed in `NODE_UPDATE_TOP_LEVEL_FIELDS` (`gns3v3.nodes`, was node_tools.py); everything else is nested under `properties`
- GM-90: `build_http_app()` in main.py is the ONLY way to build the HTTP/SSE app (cli.py + main.py); `MCP_API_KEY` required, `GET /health` open; endpoint `/mcp`

**v0.54.0** - GNS3 notification stream support
- **New `notification` tool**: Subscribe to `/v3/notifications` real-time event stream
- Actions: subscribe (controller/project-level), read (diff/all/last + filter), unsubscribe, status
- Event types: node/link/drawing CRUD, log.error/warning/info, compute.*, template.*, ping
- Background stream reader with auto-reconnect, buffer management (5000 max)
- **Tool count**: 13 tools (up from 12)

**v0.48.0** - List action integration in CRUD tools
- **Removed**: `list_projects()`, `list_nodes()`, `get_topology()` convenience wrappers (3 tools removed)
- **Added**: `list` action to `project()`, `node()`, `link()`, `drawing()` CRUD tools
- **Consistent Pattern**: All CRUD tools now have `list` action with `project_id` and `format` parameters
- **Tool Count**: 12 tools (down from 15 in v0.47.0) - 20% reduction
- **search_tools()**: Updated TOOL_REGISTRY with new actions

**SSH Proxy v0.3.0** - Multi-Service Architecture (TFTP, HTTP reverse proxy, HTTP client)
- **TFTP Server**: tftpd-hpa on port 69/udp, read-write access, `/opt/gns3-ssh-proxy/tftp` root
- **HTTP Reverse Proxy**: nginx on port 8023, URL: `http://proxy:8023/http-proxy/<ip>:<port>/`
- **HTTP Client**: RESTful endpoint for making HTTP/HTTPS requests to device APIs
- **MCP Tools**: Added `tftp` and `http_client` CRUD-style tools (14 tools total now)
- **Supervisor**: Runs FastAPI, TFTP, and nginx in single container
- **GitHub Actions**: Manual workflow for Docker build/push with automated Docker Hub description updates
- **Documentation**: Updated ssh-proxy/README.md with features, architecture, API endpoints, usage examples

**v0.47.0** - **BREAKING**: Aggressive tool consolidation (32 → 15 tools, 53% reduction)
- **Core CRUD Tools**: 7 consolidated tools with `action` parameters
  - `gns3_connection()`, `project()`, `node()`, `link()`, `drawing()`, `project_docs()`, `snapshot()`
- **Batch-Only Console/SSH**: Removed 8 individual tools, batch operations only
  - `console(operations=[...])` and `ssh(operations=[...])` with two-phase validation
- **Tool Discovery**: `search_tools()` with category/capability/resource filtering
- **Wildcard Bulk Operations**: Node operations support `"*"`, `"Router*"`, JSON arrays with parallel execution
- **No Backward Compatibility**: Breaking changes, all individual tools replaced
- **Prompts Updated**: All 5 workflow prompts use new CRUD-style APIs
- **Tests Pass**: Fixed `Literal` import error, all 202 tests pass
**v0.46.0** - Resource query tools for Claude Desktop compatibility (DEPRECATED in v0.48.0)
- **4 New Tools**: `query_resource()`, `list_projects()`, `list_nodes()`, `get_topology()`
- **Claude Desktop Support**: All 25+ resources now accessible via tools
- **Convenience Shortcuts**: 3 high-use operations (projects, nodes, topology) - removed in v0.48.0
- **Universal Query**: `query_resource()` remains for advanced use cases
- **Note**: v0.48.0 integrated list functionality into CRUD tools, removing the 3 convenience wrappers
**v0.40.0** - Wildcard bulk operations, topology report resource, structured exceptions
- **Bulk Node Operations**: Wildcard patterns (`"*"`, `"Router*"`), JSON arrays, parallel execution
- **Topology Report**: Single-resource overview of nodes/links/statistics (replaces 3+ tool calls)
- **Structured Exceptions**: GNS3Error hierarchy with error codes and suggestions
- **Performance**: 5-10× faster bulk operations, backward compatible
- **Enhanced set_node_properties**: Supports `"*"` for all nodes, `"Router*"` for pattern matching
**v0.39.0** - Phase 1: Server instructions (170-line AI guidance) + progress notifications (node start + SSH)
- Server instructions loaded automatically, guide AI on GNS3-specific behaviors
- Progress notifications for node start (12 steps, 5s polling) and SSH commands (wait_timeout > 10s)
- Enhanced parameter descriptions with validation hints (alternative to completions)
- Note: Argument completions not available (FastMCP Python limitation, TypeScript only)
**v0.30.0** - **BREAKING**: Table mode output, URIs instead of IDs, proxy type field
**v0.29.1** - Dual access patterns for sessions (path-based + query-param)
**v0.29.0** - **BREAKING**: Resource URI scheme changes, complete metadata, linting infrastructure
**v0.28.0** - Local execution on SSH proxy container (ssh_command with node_name="@")
**v0.27.0** - Configurable SSH session timeouts
**v0.26.0** - Multi-proxy support for isolated network access

### Current State
- **17 Tools**: CRUD-style consolidation (v0.54.0: notification; v0.63.0: template; v0.64.0: compute)
  - 12 CRUD tools with integrated `list` action or CRUD operations:
    - Core: gns3_connection, project (+ snapshots, export/import, project-wide node actions), template (+ images), compute, node, link (+ filters, captures), drawing, project_docs, node_file, notification
    - SSH Proxy (v0.3.0): tftp, http_client
  - Batch-only console/SSH operations
  - Tool discovery with `search_tools()`
  - 3 additional tools (query_resource, export_topology_diagram)
- **25 Resources**: Text table output, topology_report (v0.40.0), URIs, complete metadata
- **5 Prompts**: Guided workflows for SSH setup, topology discovery, troubleshooting, lab setup, node setup
  - All prompts updated with CRUD-style examples (v0.47.0)
- **Code Quality**: Ruff, Mypy, Black linting with pre-commit hooks
- **Project Memory**: Per-project README for IP schemes, credentials, architecture notes
- **Table Output**: All list resources use tabulate library with "simple" style (no borders)
- **Exception Handling**: Structured exception hierarchy with error codes (v0.40.0)

For complete version history and detailed release notes, see [CHANGELOG.md](CHANGELOG.md).

## Code Quality Standards

### Linting Tools
- **Ruff**: Fast Python linter (replaces flake8, isort, pyupgrade) - 10-100x faster
- **Mypy**: Static type checker - catches type errors before runtime
- **Black**: Opinionated code formatter - consistent style across codebase
- **Pre-commit**: Automated quality checks on every commit

### Running Linters Manually

```bash
# Check all issues (no changes)
ruff check mcp-server/server/

# Auto-fix safe issues
ruff check --fix mcp-server/server/

# Format code (modifies files)
black mcp-server/server/

# Type check (reports issues)
mypy mcp-server/server/
```

### Pre-commit Hooks

Automatically run on every commit (configured in `.pre-commit-config.yaml`):
1. **Ruff linter** - checks code quality, auto-fixes safe issues
2. **Ruff formatter** - formats code consistently
3. **Black formatter** - additional formatting
4. **Mypy type checker** - static type analysis
5. **Update lib dependencies** - cleans and reinstalls lib/ when requirements.txt changes
6. **Build extension** - rebuilds .mcpb if server code, manifest.json, or requirements.txt changed

Install hooks:
```bash
pre-commit install
```

Test hooks without committing:
```bash
# Run on all files
pre-commit run --all-files

# Run on staged files only
pre-commit run
```

### Configuration Files

All linting configuration centralized in [pyproject.toml](pyproject.toml):

**Key Settings:**
- Line length: 100 characters
- Target: Python 3.9+
- Excludes: `mcp-server/lib/` (vendored dependencies)
- Type checking: Lenient (can be tightened incrementally)

**Ignored Rules:**
- `E501` - Line too long (Black handles this)
- `B008` - Function calls in defaults (FastMCP decorator pattern)
- `UP006/UP007` - Allow `Optional`, `List` for clarity (Python 3.9+ style also supported)

### Code Style Guidelines

**Type Hints:**
- Use type hints for all public functions
- Can use either `List`/`Dict` or `list`/`dict` (both accepted)
- Prefer `Optional[T]` over `T | None` for clarity

**Imports:**
- Automatically sorted by Ruff
- Unused imports automatically removed
- `__init__.py` files can have unused imports (F401 ignored)

**Docstrings:**
- All public functions have docstrings
- Current style: Mixed (Google + reStructuredText)
- Include: purpose, args, returns, examples

**Error Handling:**
- Use structured error responses (`ErrorResponse` model)
- Log errors with appropriate levels
- Don't expose sensitive data in errors

## Version Management

**CRITICAL**: Update extension version every time a change is made.

- **Bugfix**: Increment patch version (0.1.1 → 0.1.2)
- **New feature**: Increment minor version (0.1.2 → 0.2.0)
- **Breaking change**: Increment major version (0.2.0 → 1.0.0)

**Version Synchronization:**
- Server code and desktop extension (.mcpb) must have the **same version**
- Desktop extension is **automatically rebuilt** by git pre-commit hook
- If versions mismatch, Claude Desktop may use outdated code

**Steps to update version:**
1. Edit `mcp-server/manifest.json` - update `"version"` field
2. Commit your changes - pre-commit hook automatically rebuilds .mcpb
3. Verify version in build output: `gns3-mcp@X.Y.Z`
4. Reinstall in Claude Desktop (double-click .mcpb)

**Pre-commit Hook:**
- Located at `.git/hooks/pre-commit` (and `.bat` for Windows)
- Automatically detects changes to `mcp-server/server/` or `manifest.json`
- Rebuilds desktop extension and adds to commit
- Aborts commit if build fails

## File Structure

```
008. GNS3 MCP/
├── gns3_mcp/                    # Package source (PyPI gns3-mcp)
├── packages/gns3v3/             # PyPI gns3v3: GNS3 v3 API client (src/gns3v3, tests/, own README/CHANGELOG)
│   ├── cli.py                   # `gns3-mcp` entry point, env/.env loading
│   └── server/                  # main.py (17 tools, build_http_app), gns3_client.py, tools/, ...
├── mcp-server/                  # MCPB bundle (Claude Desktop)
│   ├── manifest.json            # manifest 0.4, server.type "uv"
│   ├── gns3_mcp_server.py       # bundle entry point
│   ├── .mcpbignore
│   └── (generated) gns3_mcp/, pyproject.toml, mcp-server.mcpb
├── plugin/                      # Claude plugin (Claude Code + Cowork)
│   ├── .claude-plugin/plugin.json
│   ├── .mcp.json                # uv run --locked --project ${CLAUDE_PLUGIN_ROOT} gns3-mcp, userConfig env
│   └── skills/gns3-lab-automation/   # SKILL.md + references/devices.md
├── skill-plugin/                # gns3-lab-guide: skill only, for Anthropic's directory (synced from plugin/)
├── .claude-plugin/marketplace.json  # repo is a plugin marketplace (gns3-lab + gns3-lab-guide)
├── scripts/                     # bump/check version, prepare_mcpb.py, smoke_test_mcpb.py
├── tests/
│   ├── test_mcp_console.py      # Console manager tests
│   ├── interactive_console_test.py
│   └── list_nodes_helper.py     # Node discovery helper
├── .env                         # GNS3 credentials (gitignored)
├── .mcp.json                    # MCP server config (Claude Code)
├── requirements.txt             # Python dependencies
├── MIGRATION_v0.3.md           # [v0.3.0] Migration guide
├── REFACTORING_STATUS_v0.3.md  # [v0.3.0] Refactoring documentation
└── README.md                    # User documentation
```

## Development Workflow

### Quick Start (v0.43.0 Just-Based Workflow)

```bash
# Install dependencies and set up environment
just install

# Run all quality checks (dev mode with auto-fixes)
just check

# Build desktop extension for local testing
just build

# Full release pipeline (strict mode, no auto-fixes)
just release
```

### 1. Making Code Changes

**Before editing server code:**
```bash
# Read the current implementation
cat gns3_mcp/server/main.py
cat gns3_mcp/server/gns3_client.py
cat gns3_mcp/server/console_manager.py

# [v0.3.0] Architecture files
cat gns3_mcp/server/models.py           # Pydantic data models
cat gns3_mcp/server/link_validator.py   # Two-phase validation
cat gns3_mcp/server/cache.py            # TTL-based caching
```

**After editing:**
1. Run quality checks: `just check` (auto-fixes issues, runs tests)
2. Update version if needed:
   - Edit `gns3_mcp/__init__.py` (single source of truth)
   - Edit `pyproject.toml`
   - Edit `mcp-server/manifest.json`
   - Run `just version-check` to verify consistency
3. Update CHANGELOG.md with changes
4. Commit changes - pre-commit hook runs fast checks (3-5s)
5. Build and test: `just build` then double-click .mcpb

### 2. Quality Checks & Testing

**Just Commands (v0.43.0):**

```bash
# Development mode (auto-fixes, non-blocking mypy)
just check          # All checks: lint, format, type-check, test, version, changelog
just lint           # Ruff linting with auto-fix
just format         # Code formatting (Ruff + Black)
just type-check     # Mypy type checking (non-blocking in dev mode)
just test           # Run unit tests with coverage

# CI mode (strict, no auto-fixes)
just ci             # All checks in strict mode

# Validation
just version-check  # Verify version consistency across 3 files
just changelog-check # Verify changelog has current version entry
```

**Manual Testing:**

```bash
# Test specific components
python tests/list_nodes_helper.py
python tests/interactive_console_test.py --port <PORT>
python tests/test_mcp_console.py --port <PORT>

# Manual MCP server test
just dev-server     # Start HTTP server locally
```

**Test device:** AlpineLinuxTest-1 (port 5014)
- Fast boot, simple login
- Good for automated testing
- See `tests/ALPINE_SETUP_GUIDE.md`

### 3. Building & Packaging

**Build desktop extension locally:**

```bash
just build          # Builds .mcpb in mcp-server/ directory
# Output: mcp-server/mcp-server.mcpb (~19MB)
```

**Validate manifest:**
```bash
npx @anthropic-ai/mcpb validate mcp-server/manifest.json
```

**Full release pipeline:**
```bash
just release        # Runs: version-check, changelog-check, ci, build
```

### 4. Installation

#### Claude Desktop

**To install/update in Claude Desktop:**
1. Close Claude Desktop completely
2. Double-click `mcp-server.mcpb`
3. Restart Claude Desktop
4. Check logs: `C:\Users\mail4\AppData\Roaming\Claude\logs\mcp-server-GNS3 Lab Controller.log`

#### Claude Code

**Project-scoped installation (recommended):**

Configuration files:
- `.mcp.json` - MCP server configuration (committed to git)
- `.env` - Credentials (gitignored)
- `mcp-server/start_mcp.py` - Wrapper script that loads .env

The wrapper script automatically:
1. Loads environment variables from `.env`
2. Adds `mcp-server/lib` and `mcp-server/server` to Python path
3. Starts the MCP server with credentials from environment

**Verify installation:**
```bash
claude mcp get gns3-mcp
# Should show: Status: ✓ Connected
```

**Important:** MCP tools load at conversation start. After configuring the server, start a new conversation to access the tools.

**Global installation (optional):**
```powershell
claude mcp add --transport stdio gns3-mcp --scope user -- `
  python "C:\HOME\1. Scripts\008. GNS3 MCP\mcp-server\start_mcp.py"
```

**Key differences:**
- Claude Desktop: `.mcpb` package (user-wide), manual credential config
- Claude Code: `.mcp.json` + wrapper script (project-scoped), auto-loads .env
- Both use same Python server code

## Common Tasks

### Add New MCP Tool

1. Edit `mcp-server/server/main.py`
2. Add function decorated with `@mcp.tool()`:
   ```python
   @mcp.tool()
   async def new_tool(ctx: Context, param: str) -> str:
       """Tool description"""
       # Implementation
       return "result"
   ```
3. Update version in manifest.json
4. Test with `mcp dev`
5. Package and install

### Modify GNS3 API Client

1. Endpoints go in `packages/gns3v3/src/gns3v3/client.py` (`AsyncGNS3Client`; the sync client picks new public coroutines up by itself). MCP-only behaviour (connection status, error texts) stays in `gns3_mcp/server/gns3_client.py`
2. Refer to https://apiv3.gns3.net/ (or the server's `/openapi.json`) for API endpoints; 3.1-only endpoints get a `FEATURES` entry and `require()`
3. Every call goes through `request()` (auth + 401 retry); return parsed JSON via `call()`
4. Tests: `packages/gns3v3/tests` (FakeGNS3, no lab); `mypy --strict packages/gns3v3/src/gns3v3` must stay clean
5. A library change that gns3-mcp needs = bump gns3v3 (pyproject, `__init__`, CHANGELOG) and the root `gns3v3>=` floor
6. GNS3 knowledge (what GNS3 drops, ports, waits, lookups) goes in the gns3v3 submodules (`nodes`, `links`, `find`, `projects`) as functions taking the client first + a delegate method on `AsyncGNS3Client`; they return data and raise `GNS3Error` subclasses. MCP tools only word results and errors

### Update Console Manager

1. Edit `mcp-server/server/console_manager.py`
2. Use telnetlib3 for connections
3. Keep background reader async task pattern
4. Test with `tests/test_mcp_console.py`
5. Verify buffer management and timeouts

### Update Agent Skill / Claude Plugin

The skill lives in the plugin (v0.56.0): `plugin/skills/gns3-lab-automation/SKILL.md`, device notes in `references/devices.md`.
1. Use only current tool calls (`node(action=...)`, `link(action="batch")`, `console(operations=[...])`, ...)
2. Keep SKILL.md short; put detail in `references/` and mention each file from SKILL.md
3. Edit the skill in `plugin/` only, then `python scripts/sync_skill_plugin.py` (copies it to `skill-plugin/`); `just validate-plugin` checks the sync and validates both plugins and the marketplace
4. `just bump ...` does NOT touch the plugin: after the PyPI publish, the `plugin-lock` job of the release workflow runs `scripts/update_plugin_lock.py X` (plugin.json + plugin/pyproject.toml version, `uv lock`) and pushes a `chore(plugin): lock gns3-mcp X` commit. Anthropic's directory accepts no PyPI version as a pin (GM-107). Never `uv run` at the repo root; `uv lock --directory plugin` is safe
5. Plugin = local stdio server (Claude Code + Cowork on the user's machine, not chat). Cowork does not prompt for `userConfig`; all options default to "" and the server falls back to env / `./.env` / `~/.gns3-mcp/.env`

### MCPB Bundle (Claude Desktop)

Manifest 0.4, `server.type: "uv"`: Claude Desktop installs deps from `mcp-server/pyproject.toml` (generated by `scripts/prepare_mcpb.py` from the root pyproject). No uv.exe or bootstrap in the bundle. Credentials reach the server via `mcp_config.env`, never args.
- `just build` = prepare + `mcpb validate` + `mcpb pack` (CLI version `MCPB_CLI` in justfile, also pinned in CI)
- `python scripts/smoke_test_mcpb.py` runs the packed bundle like Desktop does (`uv run --directory`) and checks initialize + 17 tools

### Regenerate Activity Diagrams

**Location**: `mcp-server/docs/diagrams/`

When modifying `.puml` files, manually regenerate SVG files:

```bash
# Regenerate all diagrams
java -jar plantuml.jar -tsvg mcp-server/docs/diagrams/*.puml

# Regenerate specific diagram
java -jar plantuml.jar -tsvg mcp-server/docs/diagrams/ssh_setup_workflow.puml
```

**Note**: SVG generation is NOT automatic on commit (removed from pre-commit hook due to Windows incompatibility). Always regenerate and commit SVG files when updating .puml sources.

## Dependency Management

**Python dependencies** (requirements.txt):
- `mcp>=1.2.1` - MCP protocol
- `httpx>=0.28.1` - HTTP client
- `telnetlib3>=2.0.4` - Telnet client
- `pydantic>=2.0.0` - Type-safe data models [v0.3.0]
- `python-dotenv>=1.1.1` - Environment variables

**Bundled dependencies** (mcp-server/lib/):
- Automatically bundled during packaging
- Do NOT commit lib/ folder to git
- Generated by: `pip install --target=lib -r requirements.txt`

**Update dependencies:**
```bash
# Update requirements.txt with new versions
pip install <package>==<version>

# Rebuild lib folder (if needed)
cd mcp-server
pip install --target=lib mcp httpx telnetlib3 pydantic python-dotenv
```

## Environment Variables

**Development** (.env file):
```
USER=admin
PASSWORD=<your-gns3-password>
GNS3_HOST=192.168.1.20
GNS3_PORT=80
```

**Production** (Claude Desktop):
- Configured via extension manifest
- User provides in Claude Desktop settings
- See manifest.json `user_config` section

## Troubleshooting

### Extension Won't Load in Claude Desktop

1. Check logs: `C:\Users\mail4\AppData\Roaming\Claude\logs\`
2. Validate manifest: `npx @anthropic-ai/mcpb validate manifest.json`
3. Verify PYTHONPATH in manifest includes lib/ and server/
4. Check Python dependencies are bundled in lib/

### Console Connection Fails

1. Test direct telnet: `python tests/interactive_console_test.py --port <PORT>`
2. Verify node is started in GNS3
3. Check console type is `telnet` (not vnc, spice, etc.)
4. Wait 5-10 seconds after node start before connecting
5. Review console_manager.py logs

### Authentication Fails

1. Verify credentials in .env
2. Test with curl:
   ```bash
   curl -X POST http://192.168.1.20/v3/access/users/authenticate \
     -H "Content-Type: application/json" \
     -d '{"username":"admin","password":"YOUR_PASSWORD"}'
   ```
3. Check GNS3 server is running
4. Verify GNS3 v3 API is enabled

### ModuleNotFoundError

1. Check lib/ folder exists and contains dependencies
2. Verify PYTHONPATH in manifest.json
3. Repackage extension: `npx @anthropic-ai/mcpb pack`
4. Use semicolon (;) separator on Windows, not colon (:)

## Code Conventions

### Logging

Use Python logging module with timestamp format:
```python
import logging

logger = logging.getLogger(__name__)
# Format: [HH:MM:SS DD.MM.YYYY] message
```

### Error Handling

- Always catch and log exceptions
- Return descriptive error messages to user
- Don't expose sensitive data in errors
- Use try/except in all async functions

### Async Patterns

- Use `async def` for I/O operations
- Use `await` for async calls
- Use `asyncio.create_task()` for background tasks
- Clean up tasks on disconnect

### Type Hints

Use type hints for function parameters and returns:
```python
async def connect(self, host: str, port: int) -> str:
    """Type hints help with IDE support"""
    pass
```

## Git Workflow

### Commit Messages

Follow conventional commits format:
```
feat: add new console filtering tool
fix: resolve telnet timeout issue
docs: update testing guide
test: add console reconnection tests
```

### Files to Commit

**Always commit:**
- Source code (server/*.py)
- manifest.json
- requirements.txt
- Documentation (*.md)
- Tests (tests/*.py)

**Never commit:**
- .env (contains passwords)
- lib/ folder (generated)
- *.mcpb files (generated)
- __pycache__/
- *.pyc

### Before Committing

1. Run tests
2. Update version if needed
3. Update documentation if needed
4. Stage only relevant files
5. Write descriptive commit message

## Testing Checklist

Before considering a change complete:

- [ ] Code changes tested locally
- [ ] Unit tests pass (`python tests/test_mcp_console.py`)
- [ ] Version updated in manifest.json
- [ ] Extension repackaged: `npx @anthropic-ai/mcpb pack`
- [ ] Version in build output matches manifest
- [ ] Extension reinstalled in Claude Desktop
- [ ] Integration test passes (manual test in Claude Desktop)
- [ ] No errors in Claude Desktop logs
- [ ] Documentation updated if needed
- [ ] Changes committed to git

## Performance Considerations

### Console Buffer Management

- Default: 10MB per session
- Trim at 5MB when exceeded
- Adjust `MAX_BUFFER_SIZE` in console_manager.py if needed

### Session Timeouts

- Default: 30 minutes (1800 seconds)
- Cleanup task runs periodically
- Adjust `SESSION_TIMEOUT` if needed

### Concurrent Connections

- Multiple console sessions supported
- Each session has independent buffer
- Background reader tasks run concurrently
- Test with multiple devices if adding concurrency features

## Security Notes

- Never log passwords or tokens
- GNS3 password stored in .env (gitignored)
- JWT tokens not logged
- Console output may contain sensitive info (sanitize if needed)
- Use `sensitive: true` for password fields in manifest

## API Reference

### GNS3 v3 API Endpoints

See https://apiv3.gns3.net/ for the full API (the server also serves `/openapi.json`).

Key endpoints:
- POST `/v3/access/users/authenticate` - Get JWT token
- GET `/v3/projects` - List projects
- GET `/v3/projects/{id}/nodes` - List nodes
- POST `/v3/projects/{id}/nodes/{node_id}/start` - Start node
- POST `/v3/projects/{id}/nodes/{node_id}/stop` - Stop node

### Console Ports

- Extracted from node data: `node["console"]`
- Console type: `node["console_type"]` (telnet, vnc, spice+agent, none)
- Only telnet consoles supported currently

## Resource URI Patterns

MCP resources use semantic URI schemes for different resource types:

### URI Scheme Categories

**Project-centric resources:**
- `projects://` - List all projects
- `projects://{id}` - Project details
- `projects://{id}/readme` - Project README/notes
- `projects://{id}/sessions/console/` - Console sessions in project
- `projects://{id}/sessions/ssh/` - SSH sessions in project

**Object-centric resources:**
- `nodes://{project_id}/` - Nodes in project
- `nodes://{project_id}/{node_id}` - Node details
- `nodes://{project_id}/{node_id}/template` - Node template usage
- `links://{project_id}/` - Links in project
- `drawings://{project_id}/` - Drawings in project

**Template resources (static, not project-scoped):**
- `templates://` - List all templates
- `templates://{template_id}` - Template details

**Session resources (dual access patterns):**
- `sessions://console/` - All console sessions
- `sessions://console/?project_id={id}` - Console sessions filtered by project (query param)
- `sessions://console/{node_name}` - Console session for specific node
- `sessions://ssh/` - All SSH sessions
- `sessions://ssh/?project_id={id}` - SSH sessions filtered by project (query param)
- `sessions://ssh/{node_name}` - SSH session for specific node
- `sessions://ssh/{node_name}/history` - SSH command history
- `sessions://ssh/{node_name}/buffer` - SSH continuous buffer

**Proxy resources:**
- `proxies:///status` - Main proxy status (THREE slashes)
- `proxies://` - Proxy registry
- `proxies://sessions` - All proxy sessions
- `proxies://project/{project_id}` - Proxies for specific project
- `proxies://{proxy_id}` - Specific proxy details

### Dual Access Patterns for Sessions

Session resources support both path-based and query-parameter-based access:

**Path-based (project-centric):**
```
projects://{project_id}/sessions/console/
projects://{project_id}/sessions/ssh/
```
Returns sessions for nodes in the specified project.

**Query-parameter-based (filtered):**
```
sessions://console/?project_id={id}
sessions://ssh/?project_id={id}
```
Returns same results as path-based, but using query parameter filtering.

**Unfiltered access:**
```
sessions://console/
sessions://ssh/
```
Returns all sessions across all projects.

**Implementation notes:**
- ResourceManager.parse_uri() handles query parameter extraction
- Session handlers accept optional `project_id` parameter
- Implementation filters by project when parameter provided
- All three access methods return same data structure

## Resources

- MCP Docs: https://modelcontextprotocol.io/
- GNS3 Docs: https://docs.gns3.com/
- FastMCP: https://github.com/anthropics/fastmcp
- telnetlib3: https://telnetlib3.readthedocs.io/

## Quick Reference

```bash
# Common commands
cd "C:\HOME\1. Scripts\008. GNS3 MCP"

# List nodes
python tests/list_nodes_helper.py

# Test console
python tests/test_mcp_console.py --port 5014

# Package extension
cd mcp-server && npx @anthropic-ai/mcpb pack

# View logs
notepad "C:\Users\mail4\AppData\Roaming\Claude\logs\mcp-server-GNS3 Lab Controller.log"

# Git status
git status

# Commit
git add . && git commit -m "feat: description"
```
- use https://apiv3.gns3.net/ as a source of documentation for GNS3 v3 api
- rebuild desktop extensions after finishing modifications of the tools and skills
- remember to restart chat when need to update mcp server
- keep version history in CLAUDE.md
- Remember that you need to update the version and set the 'latest' tag to the container
- just bump [major|minor|patch] command that automatically updates all version files from a single source. Remember to update versions according to their importance


To restart MCP server (http mode) use .\server.cmd restart (or dev-reinstall if needed), then use /mcp reconnect gns3-mcp to restart in the claude code.
