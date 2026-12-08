# Changelog

## 0.2.2

- `Topology.link_ports(link)`: both ends of a link as `Port`s (node name, adapter and port
  numbers, port name), in GNS3's order. The port name comes from the node's port list, else
  GNS3's label on that end, else `adapter<a>/port<p>`; an end whose node is not in the node list
  is left out. Use it on a link `apply_disconnect` returns to say which cable it removes (GM-122).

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
