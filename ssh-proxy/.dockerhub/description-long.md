# GNS3 SSH Proxy - Network Automation Gateway

FastAPI-based proxy for SSH automation in GNS3 network labs with TFTP server and HTTP/HTTPS reverse proxy.

## 🚀 Features

### Access Control (0.6.0+)
- **GNS3 Login**: callers send a GNS3 access token (`Authorization: Bearer`), checked with GNS3; superadmins only by default
- **API Key Fallback**: `X-API-Key` = `PROXY_API_KEY` for proxies that cannot reach GNS3
- **Browser Login**: `/login` page for the web UI and device web UIs; nothing configured = everything refused

### Least Privilege (0.7.0+)
- **No Docker socket**: lab proxies are found through the GNS3 API
- **No `pid: host` on the proxy**: a small scanner container (user nobody, no capabilities, no network) finds GNS3's ubridge ports for traffic widgets
- **Commands as `runner`**: `/local/execute` runs commands as a non-root user without the proxy's secrets (`PROXY_EXEC_USER=root` = before 0.7.0)

### SSH Automation
- **Netmiko Integration**: 200+ device types (Cisco, Juniper, Arista, MikroTik, etc.)
- **Async Command Execution**: Non-blocking operations with job tracking
- **Dual Storage**: Continuous buffer (10MB) + command history with metadata
- **Session Management**: 4-hour TTL, health checks, automatic cleanup
- **Multi-Proxy Support**: Main proxy + lab-internal proxies for isolated networks

### TFTP Server
- **Read-Write Access**: Devices can upload/download files
- **Port**: 69/udp (standard TFTP)
- **Root Directory**: `/opt/gns3-ssh-proxy/tftp`
- **Use Cases**: Firmware updates, config backups, boot images

### HTTP/HTTPS Reverse Proxy
- **Nginx-Based**: Expose device web UIs externally
- **Self-Signed Certs**: HTTPS support for secure device connections
- **Single Entry Point**: Access multiple device ports through proxy port 8022
- **WebSocket Support**: Modern device management interfaces
- **URL Format**: `http://proxy:8022/http-proxy/{device_ip}:{port}/path`

### Network Diagnostics
- **Tools**: ping, traceroute, dig, nslookup, ss, netstat
- **Local Execution**: Run commands on proxy container
- **Automation**: Ansible-core for playbook execution

## 🔌 Ports

- **8022/tcp** - FastAPI management API
- **69/udp** - TFTP server
- **HTTP/HTTPS proxying** - Through port 8022 reverse proxy

## 📦 Quick Start

### Docker Compose

```yaml
services:
  gns3-ssh-proxy:
    image: chistokhinsv/gns3-ssh-proxy:{VERSION}
    container_name: gns3-ssh-proxy
    network_mode: host
    restart: unless-stopped
    volumes:
      - /opt/gns3-ssh-proxy:/opt/gns3-ssh-proxy
      - ubridge-ports:/run/gns3-proxy:ro
    environment:
      - CONTROLLER_HOST=localhost          # GNS3 server: checks callers' logins
      - CONTROLLER_PORT=80
      - CONTROLLER_USERNAME=admin
      - CONTROLLER_PASSWORD=your_password
      # - PROXY_API_KEY=<random key>     # only if the proxy cannot reach GNS3

  # Finds GNS3's ubridge ports for traffic widgets; needs the host's PIDs, nothing else
  gns3-ssh-proxy-ubridge:
    image: chistokhinsv/gns3-ssh-proxy:{VERSION}
    command: ["python", "-m", "server.ubridge_ports"]
    pid: host
    network_mode: none
    user: "65534:65534"
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    restart: unless-stopped
    volumes:
      - ubridge-ports:/run/gns3-proxy

volumes:
  ubridge-ports:
```

### Docker Run

```bash
docker run -d \
  --name gns3-ssh-proxy \
  --network host \
  --restart unless-stopped \
  -v /opt/gns3-ssh-proxy:/opt/gns3-ssh-proxy \
  -e CONTROLLER_HOST=localhost \
  -e CONTROLLER_PORT=80 \
  -e CONTROLLER_USERNAME=admin \
  -e CONTROLLER_PASSWORD=your_password \
  chistokhinsv/gns3-ssh-proxy:{VERSION}
```

## 🔧 API Endpoints

### Session Management
- `POST /ssh/configure` - Create/configure SSH session
- `GET /ssh/status/{node_name}` - Check session status
- `POST /ssh/cleanup` - Clean orphaned sessions

### Command Execution
- `POST /ssh/send_command` - Execute show command
- `POST /ssh/send_config_set` - Send configuration
- `POST /local/execute` - Execute command on proxy container

### TFTP Management
- `POST /tftp` (action: list, upload, download, delete, status)
- Manage files in TFTP directory
- Full read-write access for devices

### HTTP Reverse Proxy
- `POST /http-proxy` (action: register, unregister, list, reload)
- Dynamic device registration
- Nginx configuration management

### Data Retrieval
- `GET /ssh/buffer/{node_name}` - Read continuous buffer
- `GET /ssh/history/{node_name}` - Command history
- `GET /proxy/registry` - Discover lab proxies

### Health, Access & Discovery
- `GET /health` - Health check endpoint (open; shows the access setup)
- `GET /whoami` - Who the proxy took the caller for
- `GET|POST /login`, `GET /logout` - Browser login
- `GET /version` - Service version
- `GET /proxy/registry` - Multi-proxy discovery

## 🐍 Python Client Example

```python
import httpx

# Proxy 0.6.0+: a GNS3 access token (superadmin) or the proxy's API key
auth = {"Authorization": f"Bearer {gns3_token}"}  # or {"X-API-Key": proxy_api_key}

# Configure SSH session
response = httpx.post("http://192.168.1.20:8022/ssh/configure", headers=auth, json={
    "node_name": "Router1",
    "device_dict": {
        "device_type": "cisco_ios",
        "host": "10.1.0.1",
        "username": "admin",
        "password": "cisco123"
    }
})

# Execute command
response = httpx.post("http://192.168.1.20:8022/ssh/send_command", headers=auth, json={
    "node_name": "Router1",
    "command": "show version"
})
print(response.json()["output"])

# Access device web UI through reverse proxy
ui_response = httpx.get("http://192.168.1.20:8022/http-proxy/10.1.0.1:80/", headers=auth)
```

## 🔐 Security Notes

- Every call needs a GNS3 login, the API key or a browser login (0.6.0+); devices behind the reverse proxy never see them
- No Docker socket and no `pid: host` on the proxy (0.7.0+); commands run as `runner` and cannot read the proxy's secrets
- The proxy uses the host network: commands reach every port the GNS3 host listens on. Give logins only to people you would make GNS3 superadmins
- SSH credentials stored in session memory only
- No persistent credential storage
- Self-signed certs for HTTPS proxy (lab use)
- Network mode: host (requires GNS3 host access)

## 📊 Multi-Proxy Architecture

```
┌──────────────┐
│  MCP Server  │
└──────┬───────┘
       │
┌──────▼────────────┐
│   Main Proxy      │ (GNS3 Host)
│   192.168.1.20    │
└──────┬────────────┘
       │
  ┌────▼────┐   ┌─────────┐
  │ Lab     │   │  Lab    │
  │ Proxy 1 │   │ Proxy 2 │
  │ 10.1.0  │   │ 10.2.0  │
  └────┬────┘   └────┬────┘
       │             │
  ┌────▼────┐   ┌───▼─────┐
  │ Devices │   │ Devices │
  └─────────┘   └─────────┘
```

## 🧪 Testing

```bash
# Health check
curl http://localhost:8022/health

# Version check
curl http://localhost:8022/version

# Everything else needs a login (0.6.0+)
AUTH="X-API-Key: $PROXY_API_KEY"   # or "Authorization: Bearer <GNS3 token>"
curl -H "$AUTH" http://localhost:8022/whoami

# TFTP file list
curl -X POST http://localhost:8022/tftp -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"action": "list"}'

# HTTP reverse proxy device list
curl -X POST http://localhost:8022/http-proxy -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"action": "list"}'
```

## 📚 Documentation

- [GitHub Repository](https://github.com/ChistokhinSV/gns3-mcp)
- [SSH Proxy README](https://github.com/ChistokhinSV/gns3-mcp/tree/master/ssh-proxy)
- [API Documentation](https://github.com/ChistokhinSV/gns3-mcp/tree/master/ssh-proxy#api-endpoints)

## 🏷️ Version

**{VERSION}** - Auto-updated by GitHub Actions

## 📝 License

MIT License - See [LICENSE](https://github.com/ChistokhinSV/gns3-mcp/blob/master/LICENSE) for details

## 🤝 Contributing

Contributions welcome! Please read the contributing guidelines before submitting PRs.

## 🐛 Issues & Support

Report issues at: https://github.com/ChistokhinSV/gns3-mcp/issues
