# GNS3 SSH Proxy Service

FastAPI service for SSH automation using Netmiko with TFTP server, HTTP reverse proxy, and multi-proxy architecture.

## Features

- **Access Control** (v0.6.0+): every call needs a GNS3 login (the token gns3-mcp already has), an API key, or a browser login; see [Access control](#access-control-v060)
- **Least privilege on the GNS3 host** (v0.7.0+): no Docker socket, no `pid: host` on the proxy, `/local/execute` commands run as `runner` without the proxy's secrets; see [Least privilege](#least-privilege-v070)
- **Traffic Widgets** (v0.4.0+):
  - Real-time traffic monitoring widgets embedded in GNS3 topology
  - Mini bar charts showing RX/TX rates via GNS3 Drawing API
  - ubridge TCP hypervisor integration for traffic statistics (v0.4.1)
  - ubridge ports found by the small `gns3-ssh-proxy-ubridge` container (v0.7.0+), or by the proxy's own `/proc` when it runs with `pid: host`
  - QEMU, NAT/cloud and VPCS links (VPCS v0.7.0+)
- **TFTP Server** (v0.3.0+):
  - Read-write TFTP server on port 69/udp
  - Root directory: `/opt/gns3-ssh-proxy/tftp`
  - Device firmware uploads/downloads, config file serving
  - RESTful API for file management (list, upload, download, delete)
- **HTTP/HTTPS Reverse Proxy** (v0.3.0+):
  - Access device web UIs through the API port (8022)
  - URL format: `http://proxy:8022/http-proxy/<device_ip>:<port>/`
  - Self-signed SSL certificates for HTTPS devices
  - No SSH tunnel needed for external web UI access
  - Dynamic device registration via REST API
- **HTTP Client Tool** (v0.3.0+):
  - Make HTTP/HTTPS GET requests to device APIs
  - Check device web interface reachability
  - Custom headers support for authentication
- **Dual Storage System**:
  - Continuous buffer (real-time stream of all output)
  - Command history (per-command audit trail with searchable jobs)
- **Proxy Discovery** (v0.2.0+):
  - Main proxy lists the lab proxies (started gns3-ssh-proxy Docker nodes of opened projects) through the GNS3 API (v0.7.0+; was the Docker socket)
  - Needs `CONTROLLER_PASSWORD` (with `CONTROLLER_HOST`/`PORT`/`USERNAME`) on the main proxy
- **Diagnostic Tools** (v0.2.1+):
  - Network diagnostics: ping, traceroute, ip, ss, netstat
  - DNS tools: dig, nslookup
  - HTTP client: curl
  - Automation: ansible-core, python3, bash
  - Shared directory: `/opt/gns3-ssh-proxy/` for scripts/playbooks exchange
- **Adaptive Async Execution**: Commands return immediately or poll based on execution time
- **Netmiko Integration**: Full support for 200+ network device types
- **Interactive Prompts**: Handle Y/N confirmations, password prompts, etc.
- **Long-Running Commands**: Support for 15+ minute installations with proper timeout handling
- **Error Detection**: Intelligent SSH connection error classification with helpful suggestions

## Architecture

```
MCP Server (main.py)          SSH Proxy (Multi-Service)    Network Devices
    |                              |                             |
    | HTTP API (port 8022)         | FastAPI + Supervisor        |
    |----------------------------->| - SSH automation (8022)     |
    |                              | - TFTP server (69/udp)      |
    |                              | - HTTP proxy (8022)         |
    |                              |                             |
    |                              | SSH connections (Netmiko)   |
    |                              |---------------------------->|
    |                              | TFTP transfers              |
    |                              |<===========================>|
    |                              | HTTP/HTTPS reverse proxy    |
    |<-----------------------------|<===========================>|
    | JSON responses               |                             |

Storage:
  - Buffer: Continuous stream (10MB max)
  - History: Job records with full output + metadata
  - TFTP: /opt/gns3-ssh-proxy/tftp (shared with devices)

Ports:
  - 8022/tcp: nginx: REST API, web UI, HTTP/HTTPS reverse proxy
  - 69/udp: TFTP server
```

## Quick Start

### 1. Build Docker Image

```bash
cd ssh-proxy
docker build -t chistokhinsv/gns3-ssh-proxy:0.7.0 .
```

### 2. Deploy with Docker Compose (Recommended)

#### Main Proxy on GNS3 Host:
```bash
# Create .env file with GNS3 credentials
cp .env.example .env
# Edit .env and set GNS3_PASSWORD

# Start the main proxy and its ubridge scanner (traffic widgets)
docker compose up -d
```

#### Or Use Docker Run:

**Lab Proxy (Inside GNS3):**
```bash
docker run -d \
  --name gns3-ssh-proxy \
  --network host \
  --restart unless-stopped \
  -v /opt/gns3-ssh-proxy:/opt/gns3-ssh-proxy \
  chistokhinsv/gns3-ssh-proxy:0.7.0
```

**Main Proxy (On GNS3 Host, with Discovery + TFTP + HTTP Proxy):**
```bash
docker run -d \
  --name gns3-ssh-proxy-main \
  --network host \
  --restart unless-stopped \
  -v /opt/gns3-ssh-proxy:/opt/gns3-ssh-proxy \
  -v gns3-proxy-ubridge:/run/gns3-proxy:ro \
  -e CONTROLLER_HOST=localhost \
  -e CONTROLLER_PORT=80 \
  -e CONTROLLER_USERNAME=admin \
  -e CONTROLLER_PASSWORD=yourpassword \
  chistokhinsv/gns3-ssh-proxy:0.7.0

# ubridge scanner for traffic widgets: the host's PIDs and nothing else
docker run -d \
  --name gns3-ssh-proxy-ubridge \
  --pid host --network none --user 65534:65534 --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --restart unless-stopped \
  -v gns3-proxy-ubridge:/run/gns3-proxy \
  chistokhinsv/gns3-ssh-proxy:0.7.0 python -m server.ubridge_ports

# Exposed ports:
#   8022/tcp - REST API, web UI, HTTP/HTTPS reverse proxy (nginx)
#   69/udp   - TFTP server
```

`CONTROLLER_HOST` / `CONTROLLER_PORT` also check callers' GNS3 logins. A proxy that cannot reach GNS3 needs `-e PROXY_API_KEY=<random key>` (see [Access control](#access-control-v060)).

### 3. Verify

```bash
# Check health (open; shows the access setup)
curl http://localhost:8022/health

# Everything else needs a login (v0.6.0+): a GNS3 token of a superadmin, or the proxy's key
TOKEN=$(curl -s -X POST http://localhost/v3/access/users/authenticate -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"..."}' | jq -r .access_token)
AUTH="Authorization: Bearer $TOKEN"   # or AUTH="X-API-Key: $PROXY_API_KEY"
curl -H "$AUTH" http://localhost:8022/whoami

# Test proxy discovery (main proxy only)
curl -H "$AUTH" http://localhost:8022/proxy/registry

# Test TFTP server
curl -X POST http://localhost:8022/tftp -H "$AUTH" -H "Content-Type: application/json" -d '{"action":"status"}'

# Test HTTP reverse proxy (browsers get the login page first)
curl -H "$AUTH" http://localhost:8022/http-proxy/10.1.1.1:80/
```

## Access control (v0.6.0+)

The proxy runs commands, reads and writes files and reaches every lab device, so it refuses callers without a login. Any one of these is enough:

| Credential | Sent as | Checked by | Accepted on |
|---|---|---|---|
| GNS3 access token | `Authorization: Bearer <token>` | GNS3 (`GET /v3/access/users/me` on `CONTROLLER_HOST:CONTROLLER_PORT`, cached 60 s); the user must be active and, by default, a superadmin | every path |
| Proxy API key | `X-API-Key: <PROXY_API_KEY>` | the proxy | every path |
| Browser session | HttpOnly cookie `gns3proxy_<id>` from `/login` (GNS3 username + password, or empty username + API key), 12 h | the proxy | web UI (`/`), `/widgets`, `/http-proxy/<host>:<port>/` only |

- gns3-mcp 0.65.0+ sends its own GNS3 token with every proxy call and logs in to GNS3 again once when the proxy answers 401; its `GNS3_PROXY_API_KEY`, if set, goes as `X-API-Key`. `query_resource("proxies:///status")` shows whether the proxy accepts that login.
- Open without a login: `/health` (shows the access setup, never the key), `/version`, `/login`, `/logout`.
- Nothing to check with (GNS3 not reachable and no `PROXY_API_KEY`): every call is refused, and the 503 names the missing setting.
- Answers: 401 = no or wrong credential, 403 = GNS3 user not active or not a superadmin, 503 = GNS3 not reachable. Browsers get the login page instead of a 401.
- `GET /whoami` says who the proxy took the caller for.
- Devices behind `/http-proxy/` never see the proxy's cookie, a Bearer token or `X-API-Key`; their own cookies and Basic auth pass through.
- Lab proxies (containers inside a GNS3 project) often cannot reach GNS3: give them `PROXY_API_KEY`, and gns3-mcp the same value as `GNS3_PROXY_API_KEY`.
- TFTP file names stay inside the TFTP root: absolute paths, `..` and symlinks that lead out are refused.

| Variable | Default | Description |
|---|---|---|
| `CONTROLLER_HOST` / `CONTROLLER_PORT` | `localhost` / `80` | GNS3 server that checks tokens and browser logins |
| `PROXY_API_KEY` | - | Key accepted as `X-API-Key` and on the login page (empty username) |
| `PROXY_REQUIRE_SUPERADMIN` | `true` | `false`: any active GNS3 user may use the proxy |
| `PROXY_ID` | hostname | Part of the browser cookie name (several proxies on one host keep separate logins) |

## Least privilege (v0.7.0+)

Before 0.7.0 the main proxy mounted `/var/run/docker.sock` and ran with `pid: host`, and `/local/execute` ran commands as root: any login was root on the GNS3 host. Now:

- **No Docker socket.** Lab proxies come from the GNS3 API with the proxy's `CONTROLLER_*` login. A compose file that still mounts the socket keeps working; remove the mount.
- **No `pid: host` on the proxy.** The `gns3-ssh-proxy-ubridge` container (same image, `python -m server.ubridge_ports`) reads the host's process list every 5 s and writes the ubridge ports to `/run/gns3-proxy/ubridge-ports.json` in a volume the proxy mounts read-only. It runs as nobody with no capabilities, no network and a read-only root, and runs nothing a caller sends. Without it, and without `pid: host`, traffic widgets find no links (the proxy logs how to fix it).
- **Commands as `runner`.** `/local/execute` runs commands as `runner` (uid 10001; `PROXY_EXEC_USER`, `root` = the old behaviour) in their own session (a timeout also kills their children), with only `PATH`, locale and `ANSIBLE_*` variables. They cannot read `CONTROLLER_PASSWORD` or `PROXY_API_KEY`, the proxy's process, its TLS key or its logs, and get no raw sockets except through `ping`. The entrypoint makes `/opt/gns3-ssh-proxy` group `runner`, mode 3775: commands can create files there but not replace other users' files.
- **What a login still gives.** The main proxy uses the host network, so commands reach every port the GNS3 VM listens on, including GNS3's ubridge and Dynamips hypervisors and Qemu monitors, which have no login. GNS3 also runs its Docker nodes privileged, so a GNS3 user who may add Docker nodes is root on the host anyway. Give proxy logins only to people you would make GNS3 superadmins.

## API Endpoints

### Access (v0.6.0+)
- **GET /login**, **POST /login** - Browser login page (GNS3 username + password, or empty username + API key)
- **GET /logout** - End the browser session
- **GET /whoami** - Who the proxy took the caller for (`user`, `version`)

### SSH Session Management
- **POST /ssh/configure** - Create/recreate SSH session
- **GET /ssh/status/{node_name}** - Check session status
- **POST /ssh/cleanup** - Clean orphaned/all sessions

### SSH Command Execution
- **POST /ssh/send_command** - Execute show command (adaptive async)
- **POST /ssh/send_config_set** - Send configuration commands

### SSH Data Retrieval
- **GET /ssh/buffer/{node_name}** - Read continuous buffer (diff/last_page/num_pages/all)
- **GET /ssh/history/{node_name}** - List command history
- **GET /ssh/history/{node_name}/{job_id}** - Get specific command output
- **GET /ssh/job/{job_id}** - Poll job status (async commands)

### TFTP Management (v0.3.0+)
- **POST /tftp** - CRUD-style TFTP operations
  - `action: "list"` - List all files in TFTP root
  - `action: "upload"` - Upload file (requires filename, content in base64)
  - `action: "download"` - Download file (requires filename, returns base64)
  - `action: "delete"` - Delete file (requires filename)
  - `action: "status"` - Check TFTP server status

### HTTP Client (v0.3.0+)
- **POST /http-client** - Make HTTP/HTTPS requests to devices
  - `action: "get"` - HTTP GET request (returns status, content, headers)
  - `action: "status"` - Check device reachability (HEAD request)
  - Supports custom headers and SSL verification options

### HTTP Reverse Proxy Management (v0.3.0+)
- **POST /http-proxy** - Manage HTTP/HTTPS reverse proxy
  - `action: "register"` - Register device for reverse proxy access
  - `action: "unregister"` - Remove device from proxy
  - `action: "list"` - List all registered devices
  - `action: "reload"` - Reload nginx configuration
- **Access device web UIs**: `http://proxy:8022/http-proxy/<device_ip>:<port>/`

### Proxy Discovery (v0.2.0+)
- **GET /proxy/registry** - Get registry of all discovered lab proxies
  - Started gns3-ssh-proxy Docker nodes of opened projects, from the GNS3 API (v0.7.0+)
  - Without `CONTROLLER_PASSWORD` (usually lab proxies), or when GNS3 refuses: `available: false` and a `message`
  - Includes TFTP and HTTP proxy status (v0.3.0+)

## Usage Example

### Via MCP Tools (Recommended)

```python
# 1. Use console to enable SSH
send_console('R1', 'configure terminal\n')
send_console('R1', 'username admin privilege 15 secret cisco123\n')
send_console('R1', 'crypto key generate rsa modulus 2048\n')
send_console('R1', 'ip ssh version 2\n')
send_console('R1', 'end\n')

# 2. Configure SSH session
configure_ssh('R1', {
    'device_type': 'cisco_ios',
    'host': '10.10.10.1',
    'username': 'admin',
    'password': 'cisco123'
})

# 3. Execute commands
ssh_send_command('R1', 'show version')

# 4. View history
ssh_get_history('R1', limit=10)
```

### Via Direct API

Proxy 0.6.0+: add `-H "Authorization: Bearer $TOKEN"` (GNS3 token) or `-H "X-API-Key: $PROXY_API_KEY"` to every call below.

```bash
# Configure session
curl -X POST http://localhost:8022/ssh/configure \
  -H "Content-Type: application/json" \
  -d '{
    "node_name": "R1",
    "device": {
      "device_type": "cisco_ios",
      "host": "10.10.10.1",
      "username": "admin",
      "password": "cisco123"
    },
    "persist": true
  }'

# Send command
curl -X POST http://localhost:8022/ssh/send_command \
  -H "Content-Type: application/json" \
  -d '{
    "node_name": "R1",
    "command": "show ip interface brief",
    "wait_timeout": 30
  }'

# Get history
curl http://localhost:8022/ssh/history/R1?limit=10
```

### TFTP Server Usage (v0.3.0+)

```bash
# List TFTP files
curl -X POST http://localhost:8022/tftp \
  -H "Content-Type: application/json" \
  -d '{"action": "list"}'

# Upload configuration file
curl -X POST http://localhost:8022/tftp \
  -H "Content-Type: application/json" \
  -d '{
    "action": "upload",
    "filename": "router-config.txt",
    "content": "aG9zdG5hbWUgUm91dGVyMQo="
  }'

# Download file
curl -X POST http://localhost:8022/tftp \
  -H "Content-Type: application/json" \
  -d '{"action": "download", "filename": "router-config.txt"}'

# Delete file
curl -X POST http://localhost:8022/tftp \
  -H "Content-Type: application/json" \
  -d '{"action": "delete", "filename": "old-config.txt"}'

# Check TFTP server status
curl -X POST http://localhost:8022/tftp \
  -H "Content-Type: application/json" \
  -d '{"action": "status"}'

# From device (Cisco IOS example)
Router# copy running-config tftp://10.1.1.254/backup-config.txt
Router# copy tftp://10.1.1.254/new-config.txt running-config
```

### HTTP Client Usage (v0.3.0+)

```bash
# Get device web interface
curl -X POST http://localhost:8022/http-client \
  -H "Content-Type: application/json" \
  -d '{
    "action": "get",
    "url": "http://10.1.1.1",
    "timeout": 10,
    "verify_ssl": false
  }'

# Check device HTTPS API reachability
curl -X POST http://localhost:8022/http-client \
  -H "Content-Type: application/json" \
  -d '{
    "action": "status",
    "url": "https://10.1.1.2:443"
  }'

# Get JSON API with custom headers
curl -X POST http://localhost:8022/http-client \
  -H "Content-Type: application/json" \
  -d '{
    "action": "get",
    "url": "http://10.1.1.3/api/v1/status",
    "headers": {
      "Authorization": "Bearer token123",
      "Accept": "application/json"
    }
  }'
```

### HTTP Reverse Proxy Usage (v0.3.0+)

```bash
# Register device for reverse proxy access
curl -X POST http://localhost:8022/http-proxy \
  -H "Content-Type: application/json" \
  -d '{
    "action": "register",
    "device_name": "R1-WebUI",
    "device_ip": "10.1.1.1",
    "device_port": 443
  }'

# List registered devices
curl -X POST http://localhost:8022/http-proxy \
  -H "Content-Type: application/json" \
  -d '{"action": "list"}'

# Access device web UI through reverse proxy
curl -H "$AUTH" http://localhost:8022/http-proxy/10.1.1.1:443/

# Or open in browser (replace localhost with GNS3 host IP if accessing remotely; login page first)
# http://192.168.1.20:8022/http-proxy/10.1.1.1:443/

# Unregister device
curl -X POST http://localhost:8022/http-proxy \
  -H "Content-Type: application/json" \
  -d '{"action": "unregister", "device_name": "R1-WebUI"}'
```

## Session Management (v0.1.6)

### 30-Minute Session TTL

Sessions automatically expire after 30 minutes of inactivity to prevent stale connections:

- **Activity Tracking**: `last_activity` timestamp updated on every operation
  - SSH command execution (`send_command`, `send_config_set`)
  - Buffer reads (`read_buffer`)
  - Session configuration (`configure_ssh` with reuse)

- **Automatic Expiry**: Sessions exceeding 30-minute TTL are detected and removed
  - Happens during next `configure_ssh()` call
  - New connection automatically created
  - No manual intervention required

- **Manual Override**: Use `force_recreate: true` to force new session creation
  ```json
  {
    "node_name": "R1",
    "device": {...},
    "force_recreate": true  // Forces new session even if one exists
  }
  ```

### Session Health Checks

Before reusing existing sessions, health checks detect stale/closed connections:

1. **TTL Check**: Verify session not expired (30min)
2. **Connection Check**: Test if SSH socket still alive
   - Uses Netmiko `is_alive()` if available (Netmiko 4.0+)
   - Falls back to lightweight empty command test
3. **Auto-Recreation**: Stale sessions automatically replaced with fresh connections

### Stale Session Recovery

If commands fail with "Socket is closed" errors:

1. **Auto-Cleanup**: Stale session immediately removed from manager
2. **Error Response**: Clear error message with suggested action
   ```json
   {
     "completed": false,
     "error": "SSH session closed...",
     "error_code": "SSH_DISCONNECTED",
     "suggested_action": "Session was stale. Reconnect with ssh_configure()..."
   }
   ```
3. **Reconnect**: Simply call `configure_ssh()` again to create fresh session

## Error Handling

SSH connection failures provide detailed error classification:

- **authentication_failed**: Wrong password → Suggests using console to configure SSH
- **connection_refused**: SSH not enabled → Provides SSH enabling commands
- **timeout**: Connection timeout → Suggests checking IP/connectivity
- **host_unreachable**: Network issue → Recommends verifying GNS3 project/node status

Example error response:
```json
{
  "error": "SSH authentication failed",
  "ssh_connection_error": {
    "error_type": "authentication_failed",
    "error": "SSH authentication failed",
    "details": "Permission denied (publickey,password)",
    "suggestion": "Use console tools to configure SSH access first:\n1. send_console..."
  }
}
```

## Environment Variables

See `.env.example` for configuration options:

- `API_PORT`: API port (default: 8022)
- `LOG_LEVEL`: Logging level (default: INFO)
- `MAX_BUFFER_SIZE`: Buffer size limit (default: 10MB)
- `TRIM_BUFFER_SIZE`: Buffer trim size (default: 5MB)
- `MAX_HISTORY_JOBS`: Max jobs per session (default: 1000)
- `CONTROLLER_HOST`, `CONTROLLER_PORT`, `PROXY_API_KEY`, `PROXY_REQUIRE_SUPERADMIN`, `PROXY_ID`: see [Access control](#access-control-v060)
- `CONTROLLER_USERNAME`, `CONTROLLER_PASSWORD`: the proxy's own GNS3 login (lab proxy discovery, traffic widgets)
- `PROXY_EXEC_USER`: user for `/local/execute` commands (default `runner`; `root` = before 0.7.0)
- `UBRIDGE_PORTS_FILE`: ubridge ports written by the scanner container (default `/run/gns3-proxy/ubridge-ports.json`)

## Diagnostic Tools (v0.2.1+)

The SSH proxy container includes diagnostic tools for network troubleshooting and automation:

### Network Diagnostics
- `ping` - Test network connectivity
- `traceroute` - Trace network path to destination
- `ip` - Advanced IP routing and interface management
- `ss` - Socket statistics
- `netstat` - Network statistics

### DNS Tools
- `dig` - DNS lookup utility
- `nslookup` - Query DNS servers

### HTTP Client
- `curl` - Transfer data with URLs (also used for healthchecks)

### Automation
- `ansible-core` - Network automation engine
- `python3` (3.13) - Python interpreter
- `bash` - Shell scripting

### Shared Directory

The `/opt/gns3-ssh-proxy/` directory is mounted from the host, allowing you to:
- Share ansible playbooks between host and container
- Exchange scripts and configuration files
- Store troubleshooting data persistently

**Example - Run ansible playbook from container:**
```bash
# On GNS3 host: place playbook in /opt/gns3-ssh-proxy/
sudo cp my-playbook.yml /opt/gns3-ssh-proxy/

# Inside container: run playbook
docker exec -it gns3-ssh-proxy-main bash
cd /opt/gns3-ssh-proxy
ansible-playbook my-playbook.yml -i inventory.ini
```

**Example - Network diagnostics:**
```bash
# Ping from container
docker exec gns3-ssh-proxy-main ping -c 3 10.10.10.1

# DNS lookup
docker exec gns3-ssh-proxy-main dig example.com

# Check interface configuration
docker exec gns3-ssh-proxy-main ip addr show
```

## Development

### Local Testing

```bash
# Install dependencies
pip install -r requirements.txt

# Run server
cd server
python main.py
```

### Testing with MCP

1. Ensure SSH proxy is running
2. Configure MCP server to use `SSH_PROXY_URL=http://localhost:8022`
3. Use MCP tools via Claude Desktop/Code

## Deployment

See [DEPLOYMENT.md](../DEPLOYMENT.md) for complete deployment instructions for GNS3 hosts.

## Version

Current version: **0.7.0** (Least privilege)

**v0.7.0 Changes:**
- **SECURITY**: no Docker socket (lab proxies come from the GNS3 API) and no `pid: host` on the main proxy (the `gns3-ssh-proxy-ubridge` container finds ubridge ports); see [Least privilege](#least-privilege-v070)
- **BREAKING**: `/local/execute` runs commands as `runner`, not root, without the proxy's environment; `PROXY_EXEC_USER=root` restores the old behaviour
- **FIXED**: the proxy's GNS3 token is renewed after GNS3 answers 401 (discovery and widgets stopped after the token expired); a running command no longer holds up other calls; a timeout kills the command's children too; TFTP/nginx status no longer always `stopped` (the image has no `pgrep`)
- **NEW**: traffic widgets for VPCS links

**v0.6.0 Changes:**
- **BREAKING**: every call except `/health`, `/version`, `/login`, `/logout` needs a login: GNS3 token (`Authorization: Bearer`, superadmins by default), `X-API-Key` (`PROXY_API_KEY`), or a browser login (web UI, widgets, `/http-proxy/` only). gns3-mcp 0.65.0+ sends its GNS3 token
- **NEW**: login page `/login`, `/logout`, `/whoami`; `/health` shows the access setup
- **FIXED**: TFTP file names can no longer leave the TFTP root (`..`, absolute paths, symlinks)
- **SECURITY**: devices behind `/http-proxy/` no longer receive the caller's credentials; CORS no longer sends cookies to other sites

**v0.2.2 Changes:**
- **NEW**: OpenSSH client (`ssh` command) for direct SSH access from aux console
- **NEW**: Can now SSH directly to devices from GNS3 auxiliary console
- **VERIFIED**: Netmiko 4.6.0+ included (Python SSH automation)
- **VERIFIED**: Paramiko 4.0.0 included (Python SSH library)
- **USE CASE**: Connect via GNS3 aux console, use `ssh`, `ping`, `traceroute` commands
- **NO BREAKING CHANGES**: Same API as v0.2.1

**v0.2.1 Changes:**
- **NEW**: Network diagnostic tools (ping, traceroute, ip, ss, netstat)
- **NEW**: DNS tools (dig, nslookup)
- **NEW**: HTTP client (curl) - fixes healthcheck functionality
- **NEW**: ansible-core for network automation playbooks
- **NEW**: Shared directory `/opt/gns3-ssh-proxy/` for exchanging scripts/configs with host
- **ENHANCED**: Docker image now suitable for interactive troubleshooting and automation
- **SIZE**: Image increased by ~100-150MB to ~500-550MB total

**v0.2.0 Changes:**
- **NEW**: Proxy Discovery - Automatic discovery of lab proxies via Docker API
- **NEW**: Main proxy can discover all lab proxies in GNS3 projects
- **REQUIRES**: `/var/run/docker.sock` mount on main proxy for discovery

**v0.1.6 Changes:**
- **NEW**: 30-minute session TTL with automatic expiry detection
- **NEW**: Session health checks detect stale/closed connections before reuse
- **NEW**: Auto-cleanup on "Socket is closed" errors
- **NEW**: Structured error responses with `error_code` and `suggested_action` fields

See [CLAUDE.md](../CLAUDE.md) for full version history and changelog.
