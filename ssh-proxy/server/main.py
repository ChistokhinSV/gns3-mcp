"""
SSH Proxy Service - FastAPI Application

Provides REST API for SSH automation using Netmiko with dual storage:
- Continuous buffer (real-time stream)
- Command history (per-command audit trail)

Port: 8022 (SSH-like mnemonic)
"""

__version__ = "0.7.0"

import asyncio
import base64
import html
import logging
import os
import pwd
import shlex
import signal
import subprocess
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, HTMLResponse, RedirectResponse, Response

from .models import (
    BridgeInfo,
    BufferResponse,
    CleanupRequest,
    CleanupResponse,
    CommandResponse,
    ConfigureSSHRequest,
    ConfigureSSHResponse,
    ErrorResponse,
    HistoryResponse,
    HTTPClientRequest,
    HTTPClientResponse,
    HTTPProxyDevice,
    HTTPProxyRequest,
    HTTPProxyResponse,
    Job,
    LocalExecuteRequest,
    LocalExecuteResponse,
    ReadBufferRequest,
    SendCommandRequest,
    SendConfigSetRequest,
    SessionStatusResponse,
    SSHConnectionError,
    TFTPFile,
    TFTPRequest,
    TFTPResponse,
    TopologyInfo,
    WidgetInfo,
    WidgetRequest,
    WidgetResponse,
)
from .auth import SESSION_SECONDS, AccessControl, Verdict, safe_next
from .session_manager import SSHSessionManager
from .gns3_api import GNS3Login
from .proxy_discovery import GNS3ProxyDiscovery
from .widget_manager import WidgetManager

# ============================================================================
# Logging Configuration
# ============================================================================

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s - %(name)s - %(message)s',
    datefmt='%H:%M:%S %d.%m.%Y'
)
logger = logging.getLogger(__name__)

# ============================================================================
# Application Lifecycle
# ============================================================================

session_manager: Optional[SSHSessionManager] = None
proxy_discovery: Optional[GNS3ProxyDiscovery] = None
gns3_http: Optional[httpx.AsyncClient] = None  # the proxy's own GNS3 calls (discovery)
widget_manager: Optional[WidgetManager] = None

# v0.6.0 (GM-136): who may call the proxy; see server/auth.py
access = AccessControl()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize and cleanup resources"""
    global session_manager, proxy_discovery, widget_manager, gns3_http

    logger.info("SSH Proxy Service starting...")
    logger.info(
        f"Access: GNS3 login checked at {access.gns3_host}:{access.gns3_port} "
        f"({'superadmins only' if access.require_superadmin else 'any active GNS3 user'}), "
        f"API key fallback {'on' if access.api_key_enabled else 'off'}"
    )
    session_manager = SSHSessionManager()

    # Lab proxy discovery through the GNS3 API (0.7.0, GM-139: no Docker socket)
    # Note: Use CONTROLLER_ prefix (GNS3 filters out GNS3_ variables)
    gns3_host = os.getenv("CONTROLLER_HOST", "localhost")
    gns3_port = int(os.getenv("CONTROLLER_PORT", "80"))
    gns3_user = os.getenv("CONTROLLER_USERNAME", "admin")
    gns3_pass = os.getenv("CONTROLLER_PASSWORD", "")

    if gns3_pass:
        gns3_url = f"http://{gns3_host}:{gns3_port}"
        gns3_http = httpx.AsyncClient(
            base_url=gns3_url, auth=GNS3Login(gns3_url, gns3_user, gns3_pass), timeout=10.0
        )
        proxy_discovery = GNS3ProxyDiscovery(gns3_http, gns3_host)
    else:
        logger.info("CONTROLLER_PASSWORD not set: lab proxy discovery off")

    # Initialize widget manager (v0.4.0)
    widget_manager = WidgetManager(
        gns3_host=gns3_host,
        gns3_port=gns3_port,
        gns3_username=gns3_user,
        gns3_password=gns3_pass,
        proxy_id=os.getenv("PROXY_ID", "main")
    )
    try:
        await widget_manager.initialize()
        logger.info("Widget manager initialized")
    except Exception as e:
        logger.warning(f"Widget manager init failed (non-fatal): {e}")

    logger.info(f"SSH Proxy Service ready on port {os.getenv('API_PORT', 8022)}")

    yield

    # Cleanup on shutdown
    logger.info("SSH Proxy Service shutting down...")

    # Shutdown widget manager first (deletes widgets from GNS3)
    if widget_manager:
        try:
            await widget_manager.shutdown()
        except Exception as e:
            logger.warning(f"Widget manager shutdown failed: {e}")

    if session_manager:
        # Close all sessions
        await session_manager.cleanup_sessions(keep_nodes=[], clean_all=True)
    if gns3_http:
        await gns3_http.aclose()
    logger.info("SSH Proxy Service stopped")


# ============================================================================
# FastAPI App
# ============================================================================

app = FastAPI(
    title="GNS3 SSH Proxy",
    description="SSH automation proxy for GNS3 network labs with Netmiko, TFTP, and HTTP reverse proxy",
    version=__version__,
    lifespan=lifespan
)

# Add CORS middleware to allow internal proxies to check main proxy availability.
# Without credentials (v0.6.0): with them, Starlette echoes any Origin back and other
# pages on the GNS3 host could read API answers with the browser login cookie.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allow all origins (internal proxies on various ports)
    allow_credentials=False,
    allow_methods=["GET"],  # Only need GET for /version check
    allow_headers=["*"],
)


# ============================================================================
# Access control (v0.6.0, GM-136)
# ============================================================================

def _denied(request: Request, verdict: Verdict) -> Response:
    """401/403/503 answer; a browser asking for a page goes to the login page instead"""
    wants_page = request.method == "GET" and "text/html" in request.headers.get("accept", "")
    if verdict.status == 401 and wants_page:
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    headers = {"WWW-Authenticate": "Bearer"} if verdict.status == 401 else None
    return JSONResponse({"detail": verdict.reason}, status_code=verdict.status, headers=headers)


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Every FastAPI path except the public ones needs a GNS3 login, the key or a session"""
    if request.url.path == "/_auth":  # nginx subrequest, checks the original path itself
        return await call_next(request)
    verdict = await access.check(request.url.path, request.headers, request.cookies)
    if not verdict.allowed:
        logger.info(f"[AUTH] {verdict.status} {request.method} {request.url.path}")
        return _denied(request, verdict)
    request.state.user = verdict.user
    return await call_next(request)


@app.get("/whoami")
async def whoami(request: Request):
    """Who the proxy took the caller for (gns3-mcp shows it in proxies:///status)"""
    return {"user": getattr(request.state, "user", ""), "version": app.version}


@app.get("/_auth", include_in_schema=False)
async def nginx_auth(request: Request):
    """nginx auth_request for what nginx serves itself (static UI, /http-proxy/ devices)

    nginx passes the original path in X-Original-URI and the caller's headers and
    cookies; 204 lets the request through, 401/403 stop it.
    """
    path = request.headers.get("x-original-uri", "/").split("?", 1)[0] or "/"
    verdict = await access.check(path, request.headers, request.cookies)
    if verdict.allowed:
        return Response(status_code=204)
    return Response(status_code=403 if verdict.status == 403 else 401)


def _login_page(target: str, error: str = "") -> str:
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>GNS3 SSH Proxy - login</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body {{ font-family: system-ui, sans-serif; background: #1e1e2e; color: #ddd; display: flex;
       justify-content: center; align-items: center; height: 100vh; margin: 0; }}
form {{ background: #2a2a3c; padding: 2rem; border-radius: 8px; width: 20rem; }}
h1 {{ font-size: 1.2rem; margin-top: 0; }}
label {{ display: block; margin: .8rem 0 .3rem; font-size: .9rem; }}
input {{ width: 100%; box-sizing: border-box; padding: .5rem; border-radius: 4px;
         border: 1px solid #555; background: #1e1e2e; color: #ddd; }}
button {{ margin-top: 1.2rem; width: 100%; padding: .6rem; border: 0; border-radius: 4px;
          background: #4a7dff; color: #fff; cursor: pointer; }}
.error {{ color: #ff7b7b; font-size: .9rem; }}
.hint {{ font-size: .8rem; color: #999; }}
</style></head>
<body><form method="post" action="/login">
<h1>GNS3 SSH Proxy</h1>
{error_html}
<input type="hidden" name="next" value="{html.escape(target, quote=True)}">
<label for="username">GNS3 user</label>
<input id="username" name="username" autocomplete="username" autofocus>
<label for="password">Password</label>
<input id="password" name="password" type="password" autocomplete="current-password">
<button type="submit">Log in</button>
<p class="hint">Uses your GNS3 login (superadmin). Leave the user empty to enter the
proxy's API key instead.</p>
</form></body></html>"""


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
async def login_page(request: Request):
    # nginx sends the original URI unencoded (`next=/http-proxy/10.1.1.1:80/a?b=1`),
    # so everything after "next=" is the target, '?' and '&' included.
    query = request.url.query
    target = query[len("next="):] if query.startswith("next=") else "/"
    if target.upper().startswith("%2F"):
        target = unquote(target)
    return HTMLResponse(_login_page(safe_next(target)))


@app.post("/login", include_in_schema=False)
async def login_submit(request: Request):
    form = parse_qs((await request.body()).decode("utf-8", "replace"))
    username = form.get("username", [""])[0].strip()
    password = form.get("password", [""])[0]
    target = safe_next(form.get("next", ["/"])[0])
    verdict = await access.login(username, password)
    if not verdict.allowed:
        logger.info(f"[AUTH] browser login refused ({verdict.status})")
        await asyncio.sleep(1)  # slows down password guessing
        return HTMLResponse(_login_page(target, verdict.reason), status_code=verdict.status)
    logger.info(f"[AUTH] browser login: {verdict.user}")
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        access.cookie_name,
        access.open_session(verdict.user),
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@app.get("/logout", include_in_schema=False)
async def logout(request: Request):
    access.close_session(request.cookies.get(access.cookie_name))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(access.cookie_name, path="/")
    return response


# ============================================================================
# Endpoints
# ============================================================================

@app.get("/health")
async def health_check():
    """
    Health check endpoint

    Returns service health status, name, version and how callers are checked (v0.6.0).
    """
    return {
        "status": "healthy",
        "service": "gns3-ssh-proxy",
        "version": app.version,
        "auth": access.summary(),
    }


@app.get("/version")
async def get_version():
    """
    Get service version

    Returns the SSH proxy service version number.
    Useful for tracking deployed versions and compatibility checking.

    Returns:
        Version information (version string and service name)
    """
    return {
        "version": app.version,
        "service": "gns3-ssh-proxy",
        "features": ["ssh_automation", "proxy_discovery"]
    }


@app.get("/api/proxy-mode")
async def get_proxy_mode():
    """
    Get proxy mode (main or internal)

    Detects if running inside a GNS3-managed container (internal proxy)
    or as standalone main proxy. GNS3 mounts /gns3/init.sh for containers
    it manages.

    For internal proxies, also returns the main proxy URL constructed from
    CONTROLLER_HOST environment variable.

    Returns:
        mode: "main" or "internal"
        main_proxy_url: URL to main proxy (only for internal mode)
    """
    # GNS3 mounts /gns3/init.sh for containers it manages
    is_gns3_container = os.path.exists("/gns3/init.sh")

    result = {"mode": "internal" if is_gns3_container else "main"}

    if is_gns3_container:
        # Return main proxy port as array of digits
        # GNS3's HTTP console proxy modifies port numbers in responses (e.g., "8022" -> "5016")
        # Encoding as [8, 0, 2, 2] bypasses this modification
        # Frontend uses browser's window.location.hostname (same host user accessed)
        result["main_proxy_port_digits"] = [8, 0, 2, 2]

    return result


@app.post("/ssh/configure", response_model=ConfigureSSHResponse)
async def configure_ssh(request: ConfigureSSHRequest):
    """
    Create or recreate SSH session

    If session exists for node_name, it will be dropped and recreated.
    This handles IP address changes when project changes.

    Workflow:
    1. Use console tools to configure SSH access first:
       - send_console('NodeName', 'configure terminal\\n')
       - send_console('NodeName', 'username admin privilege 15 secret password\\n')
       - send_console('NodeName', 'crypto key generate rsa modulus 2048\\n')
       - send_console('NodeName', 'ip ssh version 2\\n')
    2. Then call this endpoint to establish SSH session

    Returns:
        Session info if successful

    Raises:
        HTTPException 400: SSH connection failed (with detailed error)
    """
    try:
        session_id, error = await session_manager.create_session(
            node_name=request.node_name,
            device_config=request.device,
            persist=request.persist,
            force_recreate=request.force_recreate,
            session_timeout=request.session_timeout  # Per-session timeout (v0.27.0)
        )

        if error:
            # SSH connection failed
            raise HTTPException(
                status_code=400,
                detail=ErrorResponse(
                    error=error.error,
                    details=error.details,
                    ssh_connection_error=error
                ).model_dump()
            )

        # Success
        return ConfigureSSHResponse(
            session_id=session_id,
            node_name=request.node_name,
            connected=True,
            device_type=request.device.device_type,
            host=request.device.host,
            version=app.version
        )

    except Exception as e:
        logger.error(f"Error in configure_ssh: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Internal server error", details=str(e)).model_dump()
        )


@app.post("/ssh/send_command", response_model=CommandResponse)
async def send_command(request: SendCommandRequest):
    """
    Execute show command with adaptive async

    Creates Job immediately, polls for wait_timeout seconds.
    Returns output if completes, else returns job_id for polling.

    For long-running commands (e.g., 15-minute installations):
    - Set read_timeout=900 (or higher)
    - Set wait_timeout=0 to return job_id immediately
    - Poll GET /ssh/job/{job_id} for status

    Returns:
        CommandResponse with completed=True/False, job_id, output

    Raises:
        HTTPException 404: No session for node_name
    """
    if not session_manager.has_session(request.node_name):
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(
                error=f"No SSH session for {request.node_name}",
                details="Call POST /ssh/configure first"
            ).model_dump()
        )

    try:
        result = await session_manager.send_command_adaptive(
            node_name=request.node_name,
            command=request.command,
            wait_timeout=request.wait_timeout,
            expect_string=request.expect_string,
            read_timeout=request.read_timeout,
            strip_prompt=request.strip_prompt,
            strip_command=request.strip_command
        )

        return CommandResponse(**result)

    except Exception as e:
        logger.error(f"Error in send_command: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Command execution failed", details=str(e)).model_dump()
        )


@app.post("/ssh/send_config_set", response_model=CommandResponse)
async def send_config_set(request: SendConfigSetRequest):
    """
    Send configuration commands

    Creates Job immediately, uses adaptive async pattern.

    Returns:
        CommandResponse with job_id and output
    """
    if not session_manager.has_session(request.node_name):
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(
                error=f"No SSH session for {request.node_name}",
                details="Call POST /ssh/configure first"
            ).model_dump()
        )

    try:
        result = await session_manager.send_config_set_adaptive(
            node_name=request.node_name,
            config_commands=request.config_commands,
            wait_timeout=request.wait_timeout,
            exit_config_mode=request.exit_config_mode
        )

        return CommandResponse(**result)

    except Exception as e:
        logger.error(f"Error in send_config_set: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Config commands failed", details=str(e)).model_dump()
        )


@app.post("/ssh/read_buffer", response_model=BufferResponse)
async def read_buffer(request: ReadBufferRequest):
    """
    Read continuous buffer with optional grep filtering

    Modes:
    - diff: New output since last read (default)
    - last_page: Last ~25 lines
    - num_pages: Last N pages (~25 lines per page)
    - all: Entire buffer (WARNING: May be very large!)

    Grep Parameters (optional):
    - pattern: Regex pattern to filter output
    - case_insensitive: Ignore case (grep -i)
    - invert: Return non-matching lines (grep -v)
    - before/after/context: Context lines (grep -B/-A/-C)

    Returns:
        BufferResponse with output (filtered if pattern provided) and buffer_size
    """
    if not session_manager.has_session(request.node_name):
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(
                error=f"No SSH session for {request.node_name}",
                details="Call POST /ssh/configure first"
            ).model_dump()
        )

    # Validate pages parameter
    if request.pages != 1 and request.mode != "num_pages":
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(
                error="Invalid parameters",
                details="'pages' parameter can only be used with mode='num_pages'"
            ).model_dump()
        )

    try:
        output = session_manager.get_buffer(
            request.node_name,
            request.mode,
            request.pages,
            pattern=request.pattern,
            case_insensitive=request.case_insensitive,
            invert=request.invert,
            before=request.before,
            after=request.after,
            context=request.context
        )
        session_info = session_manager.get_session_info(request.node_name)

        return BufferResponse(
            output=output,
            buffer_size=len(session_info.buffer)
        )

    except Exception as e:
        logger.error(f"Error in read_buffer: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Buffer read failed", details=str(e)).model_dump()
        )


@app.get("/ssh/history/{node_name}", response_model=HistoryResponse)
async def get_history(
    node_name: str,
    limit: int = Query(default=50, ge=1, le=1000),
    search: Optional[str] = Query(default=None)
):
    """
    List command history in execution order

    Returns:
        HistoryResponse with job summaries

    Query Parameters:
    - limit: Max number of jobs to return (default: 50, max: 1000)
    - search: Filter by command text (case-insensitive)
    """
    if not session_manager.has_session(node_name):
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(
                error=f"No SSH session for {node_name}",
                details="Call POST /ssh/configure first"
            ).model_dump()
        )

    try:
        jobs = session_manager.get_history(node_name, limit, search)
        session_info = session_manager.get_session_info(node_name)

        return HistoryResponse(
            node_name=node_name,
            total_commands=len(session_info.jobs),
            jobs=jobs
        )

    except Exception as e:
        logger.error(f"Error in get_history: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="History retrieval failed", details=str(e)).model_dump()
        )


@app.get("/ssh/history/{node_name}/{job_id}", response_model=Job)
async def get_job_output(node_name: str, job_id: str):
    """
    Get specific command's full output

    Returns:
        Job with full output and metadata
    """
    if not session_manager.has_session(node_name):
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(
                error=f"No SSH session for {node_name}",
                details="Call POST /ssh/configure first"
            ).model_dump()
        )

    try:
        job = session_manager.get_job(node_name, job_id)

        if not job:
            raise HTTPException(
                status_code=404,
                detail=ErrorResponse(
                    error=f"Job {job_id} not found",
                    details=f"No job with ID {job_id} in session {node_name}"
                ).model_dump()
            )

        return job

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in get_job_output: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Job retrieval failed", details=str(e)).model_dump()
        )


@app.get("/ssh/status/{node_name}", response_model=SessionStatusResponse)
async def get_status(node_name: str):
    """
    Check SSH session status

    Returns:
        SessionStatusResponse with connection info
    """
    if not session_manager.has_session(node_name):
        # Return disconnected status
        return SessionStatusResponse(
            connected=False,
            node_name=node_name,
            session_id=None,
            device_type=None,
            host=None,
            buffer_size=0,
            total_commands=0,
            created_at=None,
            persist=False
        )

    try:
        session_info = session_manager.get_session_info(node_name)

        return SessionStatusResponse(
            connected=True,
            node_name=node_name,
            session_id=session_info.session_id,
            device_type=session_info.device_config.device_type,
            host=session_info.device_config.host,
            buffer_size=len(session_info.buffer),
            total_commands=len(session_info.jobs),
            created_at=session_info.created_at,
            persist=session_info.persist
        )

    except Exception as e:
        logger.error(f"Error in get_status: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Status check failed", details=str(e)).model_dump()
        )


@app.get("/ssh/job/{job_id}", response_model=Job)
async def get_job_status(job_id: str):
    """
    Check job status by job_id (for async polling)

    Searches all sessions for the job.

    Returns:
        Job with status and output
    """
    # Search all sessions for job
    for node_name, session_info in session_manager.sessions.items():
        job = next((j for j in session_info.jobs if j.job_id == job_id), None)
        if job:
            return job

    # Job not found
    raise HTTPException(
        status_code=404,
        detail=ErrorResponse(
            error=f"Job {job_id} not found",
            details="Job may have been cleaned up or doesn't exist"
        ).model_dump()
    )


@app.post("/ssh/cleanup", response_model=CleanupResponse)
async def cleanup_sessions(request: CleanupRequest):
    """
    Clean orphaned/all SSH sessions

    Useful when project changes (different IP addresses on same node names).

    Returns:
        CleanupResponse with cleaned and kept nodes
    """
    try:
        cleaned, kept = await session_manager.cleanup_sessions(
            keep_nodes=request.keep_nodes,
            clean_all=request.clean_all
        )

        return CleanupResponse(
            cleaned=cleaned,
            kept=kept
        )

    except Exception as e:
        logger.error(f"Error in cleanup_sessions: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Cleanup failed", details=str(e)).model_dump()
        )


# ============================================================================
# Proxy Discovery Endpoints
# ============================================================================

def process_running(name: str, proc: str = "/proc") -> bool:
    """Whether a process of this container runs `name` (the image has no pgrep)"""
    for entry in os.listdir(proc):
        if not entry.isdigit():
            continue
        try:
            args = Path(proc, entry, "cmdline").read_bytes().split(b"\x00")
        except OSError:
            continue
        if args and os.path.basename(args[0].decode(errors="replace")).startswith(name):
            return True
    return False


@app.get("/proxy/registry")
async def get_proxy_registry():
    """
    Get registry of all discovered lab proxies with TFTP and HTTP proxy status (v0.3.0)

    Lists the started gns3-ssh-proxy Docker nodes of opened GNS3 projects through the
    GNS3 API (0.7.0; needs CONTROLLER_PASSWORD). Includes TFTP server and HTTP reverse
    proxy information.

    Returns:
        JSON object with:
        - available: bool - GNS3 could be asked
        - proxies: list - Discovered lab proxies
        - count: int - Number of proxies found
        - tftp_enabled: bool - TFTP server status (v0.3.0)
        - tftp_port: int - TFTP server port (69)
        - tftp_root: str - TFTP directory path
        - http_proxy_enabled: bool - HTTP reverse proxy status (v0.3.0)
        - http_proxy_devices: list - Registered devices for reverse proxy

    Example response:
        {
            "available": true,
            "proxies": [
                {
                    "proxy_id": "7217fd86-302f-460b-b764-5b96c9310f67",
                    "hostname": "A-PROXY",
                    "project_id": "2de2a4cc-0418-4280-880b-e283051f7d9d",
                    "url": "http://192.168.1.20:5005",
                    "console_port": 5005,
                    "image": "chistokhinsv/gns3-ssh-proxy:latest",
                    "discovered_via": "gns3_api"
                }
            ],
            "count": 1,
            "tftp_enabled": true,
            "tftp_port": 69,
            "tftp_root": "/opt/gns3-ssh-proxy/tftp",
            "http_proxy_enabled": true,
            "http_proxy_devices": [...]
        }

    Notes:
        - A proxy without CONTROLLER_PASSWORD (usually a lab proxy) returns
          {"available": false, "proxies": [], "count": 0, "message": ...}
        - Proxy IDs are persistent GNS3 node UUIDs (survive container recreation)
    """
    if not proxy_discovery:
        return {
            "available": False,
            "proxies": [],
            "count": 0,
            "message": "Discovery needs the GNS3 login: set CONTROLLER_PASSWORD (and CONTROLLER_HOST/PORT/USERNAME)."
        }

    try:
        try:
            proxies = await proxy_discovery.discover_proxies()
        except httpx.HTTPError as e:
            logger.warning(f"Lab proxy discovery failed: {e}")
            return {
                "available": False,
                "proxies": [],
                "count": 0,
                "message": f"GNS3 API not usable for discovery: {e}",
            }

        # TFTP server and nginx reverse proxy status (v0.3.0)
        tftp_enabled = process_running("in.tftpd")
        http_proxy_enabled = process_running("nginx")

        return {
            "available": True,
            "proxies": [p.to_dict() for p in proxies],
            "count": len(proxies),
            "tftp_enabled": tftp_enabled,
            "tftp_port": 69,
            "tftp_root": str(TFTP_ROOT),
            "http_proxy_enabled": http_proxy_enabled,
            "http_proxy_devices": list(http_proxy_devices.values())
        }

    except Exception as e:
        logger.error(f"Error discovering proxies: {e}")
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse(error="Proxy discovery failed", details=str(e)).model_dump()
        )


# ============================================================================
# Local Execution (v0.2.2; as a non-root user since 0.7.0, GM-139)
# ============================================================================

# Variables commands keep; everything else (CONTROLLER_PASSWORD, PROXY_API_KEY, ...) is dropped
EXEC_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
EXEC_DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def exec_identity() -> tuple[dict, str, str]:
    """Popen kwargs for the user /local/execute commands run as, its name and HOME.

    PROXY_EXEC_USER (default `runner`, made in the image) has no capabilities and cannot
    read the proxy's own process: a caller cannot pick up CONTROLLER_PASSWORD or
    PROXY_API_KEY, sniff the host network (the main proxy uses it) or act as root.
    PROXY_EXEC_USER=root keeps the old behaviour. A proxy not started as root cannot
    switch and runs commands as itself.
    """
    name = os.getenv("PROXY_EXEC_USER", "runner").strip() or "root"
    if os.geteuid() != 0 or name == "root":
        me = pwd.getpwuid(os.geteuid())
        return {}, me.pw_name, me.pw_dir
    entry = pwd.getpwnam(name)  # KeyError: no such user in the image
    return {"user": entry.pw_uid, "group": entry.pw_gid, "extra_groups": []}, name, entry.pw_dir


def exec_env(user: str, home: str) -> dict[str, str]:
    """Environment for commands: locale, PATH and ANSIBLE_* only, no proxy secrets"""
    env = {k: v for k, v in os.environ.items() if k in EXEC_ENV_KEEP or k.startswith("ANSIBLE_")}
    env.setdefault("PATH", EXEC_DEFAULT_PATH)
    env.update(HOME=home, USER=user, LOGNAME=user, TERM="dumb")
    return env


def _run_command(command: str, shell: bool, cwd: str, timeout: int) -> tuple[int, str, str]:
    """Run one command in its own session; on timeout kill the whole session"""
    identity, user, home = exec_identity()
    args = command if shell else shlex.split(command)
    with subprocess.Popen(
        args,
        shell=shell,
        cwd=cwd,
        env=exec_env(user, home),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
        **identity,
    ) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # The shell's children too (ping, ansible workers), not only the shell
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise
        return proc.returncode, out, err


@app.post("/local/execute", response_model=LocalExecuteResponse)
async def local_execute(request: LocalExecuteRequest):
    """
    Execute command(s) locally on SSH proxy container

    Use for:
    - Ansible playbooks from /opt/gns3-ssh-proxy mount
    - Network diagnostics (ping, traceroute, dig)
    - Custom scripts and automation

    Commands execute in /opt/gns3-ssh-proxy by default, as the user PROXY_EXEC_USER
    (default `runner`, not root; 0.7.0) with only PATH, locale and ANSIBLE_* variables.

    Args:
        request: LocalExecuteRequest with command, timeout, working_dir

    Returns:
        LocalExecuteResponse with success, output, exit_code, execution_time

    Examples:
        # Single command
        POST /local/execute {"command": "ping -c 3 8.8.8.8"}

        # Multiple commands (list = shell script)
        POST /local/execute {"command": ["cd /opt/gns3-ssh-proxy", "ls -la"]}

        # Ansible playbook
        POST /local/execute {"command": "ansible-playbook /opt/gns3-ssh-proxy/backup.yml"}
    """
    start_time = time.time()

    try:
        # Handle list of commands - join with && for sequential execution
        if isinstance(request.command, list):
            command_str = " && ".join(request.command)
        else:
            command_str = request.command

        logger.info(f"[LOCAL] Executing: {command_str[:100]}...")

        # In a thread: a long command must not stop the proxy answering other calls
        returncode, stdout, stderr = await asyncio.to_thread(
            _run_command, command_str, request.shell, request.working_dir, request.timeout
        )

        execution_time = time.time() - start_time

        # Combine stdout and stderr
        output = stdout
        if stderr:
            output += "\n" + stderr

        success = (returncode == 0)
        error_msg = None if success else f"Command exited with code {returncode}"

        logger.info(f"[LOCAL] Completed in {execution_time:.2f}s, exit_code={returncode}")

        return LocalExecuteResponse(
            success=success,
            output=output.strip() if output else "",
            exit_code=returncode,
            execution_time=round(execution_time, 3),
            error=error_msg
        )

    except subprocess.TimeoutExpired:
        execution_time = time.time() - start_time
        logger.error(f"[LOCAL] Command timed out after {request.timeout}s")
        return LocalExecuteResponse(
            success=False,
            output="",
            exit_code=-1,
            execution_time=round(execution_time, 3),
            error=f"Command timed out after {request.timeout} seconds"
        )

    except Exception as e:
        execution_time = time.time() - start_time
        logger.error(f"[LOCAL] Command failed: {e}")
        return LocalExecuteResponse(
            success=False,
            output="",
            exit_code=-1,
            execution_time=round(execution_time, 3),
            error=f"Command execution failed: {str(e)}"
        )


# ============================================================================
# TFTP Management (v0.3.0)
# ============================================================================

TFTP_ROOT = Path(os.getenv("TFTP_ROOT", "/opt/gns3-ssh-proxy/tftp"))


def _tftp_path(filename: str) -> Path:
    """The file `filename` names inside TFTP_ROOT; anything outside it is refused (v0.6.0)

    Before 0.6.0 an absolute name or `..` reached any file of the container,
    including the mounted /opt/gns3-ssh-proxy of the GNS3 host.
    """
    if "\x00" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    name = Path(filename)
    root = TFTP_ROOT.resolve()
    path = (root / name).resolve()  # follows symlinks: a link out of the folder is refused too
    if name.is_absolute() or ".." in name.parts or path == root or not path.is_relative_to(root):
        raise HTTPException(
            status_code=400,
            detail=f"Filename must be a path inside the TFTP folder, without .. or a leading /: {filename}",
        )
    return path


@app.post("/tftp", response_model=TFTPResponse)
async def tftp_management(request: TFTPRequest):
    """
    Manage TFTP server files (CRUD-style with action parameter)

    TFTP server runs on port 69/udp with root directory /opt/gns3-ssh-proxy/tftp.
    Devices can upload/download firmware, configs, backups.

    Actions:
        - list: List files in TFTP directory
        - upload: Upload file to TFTP (content is base64 encoded)
        - download: Download file from TFTP (returns base64 encoded content)
        - delete: Delete file from TFTP
        - status: TFTP server status

    Args:
        request: TFTPRequest with action and optional filename/content

    Returns:
        TFTPResponse with success status, files list, or content

    Examples:
        # List files
        POST /tftp {"action": "list"}

        # Upload file
        POST /tftp {"action": "upload", "filename": "config.txt", "content": "Y29uZmlnIGRhdGE="}

        # Download file
        POST /tftp {"action": "download", "filename": "config.txt"}

        # Delete file
        POST /tftp {"action": "delete", "filename": "old-firmware.bin"}
    """
    try:
        if request.action == "list":
            # List files in TFTP directory
            if not TFTP_ROOT.exists():
                TFTP_ROOT.mkdir(parents=True, exist_ok=True)

            files = []
            for item in TFTP_ROOT.iterdir():
                stat = item.stat()
                files.append(TFTPFile(
                    filename=item.name,
                    size=stat.st_size,
                    modified=datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
                    is_dir=item.is_dir()
                ))

            return TFTPResponse(
                success=True,
                action="list",
                files=sorted(files, key=lambda f: f.filename)
            )

        elif request.action == "upload":
            if not request.filename or not request.content:
                raise HTTPException(status_code=400, detail="filename and content required for upload")

            # Decode base64 content and write to file
            try:
                file_data = base64.b64decode(request.content)
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid base64 content: {e}")

            file_path = _tftp_path(request.filename)
            file_path.write_bytes(file_data)

            return TFTPResponse(
                success=True,
                action="upload",
                message=f"Uploaded {request.filename} ({len(file_data)} bytes)"
            )

        elif request.action == "download":
            if not request.filename:
                raise HTTPException(status_code=400, detail="filename required for download")

            file_path = _tftp_path(request.filename)
            if not file_path.exists():
                raise HTTPException(status_code=404, detail=f"File not found: {request.filename}")

            # Read file and encode as base64
            file_data = file_path.read_bytes()
            content_b64 = base64.b64encode(file_data).decode('utf-8')

            return TFTPResponse(
                success=True,
                action="download",
                content=content_b64,
                message=f"Downloaded {request.filename} ({len(file_data)} bytes)"
            )

        elif request.action == "delete":
            if not request.filename:
                raise HTTPException(status_code=400, detail="filename required for delete")

            file_path = _tftp_path(request.filename)
            if not file_path.exists():
                raise HTTPException(status_code=404, detail=f"File not found: {request.filename}")

            file_path.unlink()

            return TFTPResponse(
                success=True,
                action="delete",
                message=f"Deleted {request.filename}"
            )

        elif request.action == "status":
            # Check TFTP server status
            try:
                running = process_running("in.tftpd")

                return TFTPResponse(
                    success=True,
                    action="status",
                    message=f"TFTP server: {'running' if running else 'stopped'}"
                )
            except Exception as e:
                return TFTPResponse(
                    success=False,
                    action="status",
                    error=f"Failed to check TFTP status: {e}"
                )

        else:
            raise HTTPException(status_code=400, detail=f"Unknown action: {request.action}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[TFTP] Error in {request.action}: {e}")
        return TFTPResponse(
            success=False,
            action=request.action,
            error=str(e)
        )


# ============================================================================
# HTTP Client (v0.3.0)
# ============================================================================

@app.post("/http-client", response_model=HTTPClientResponse)
async def http_client(request: HTTPClientRequest):
    """
    Make HTTP/HTTPS requests to lab devices (CRUD-style with action parameter)

    Useful for checking device APIs, health endpoints, retrieving data.
    **Reverse HTTP/HTTPS proxy available** at http://proxy:8022/http-proxy/
    for external device web UI access without SSH tunnel.

    Actions:
        - get: Make HTTP GET request to device URL
        - status: Check if URL is reachable

    Args:
        request: HTTPClientRequest with action, url, timeout, verify_ssl, headers

    Returns:
        HTTPClientResponse with status_code, content, headers, or reachability

    Examples:
        # GET request
        POST /http-client {"action": "get", "url": "http://10.1.1.1/api/health"}

        # Check reachability
        POST /http-client {"action": "status", "url": "https://10.1.1.1:443"}

        # Custom headers
        POST /http-client {
            "action": "get",
            "url": "http://10.1.1.1/api/data",
            "headers": {"Authorization": "Bearer token123"}
        }
    """
    try:
        if request.action == "get":
            async with httpx.AsyncClient(verify=request.verify_ssl, timeout=request.timeout) as client:
                response = await client.get(request.url, headers=request.headers or {})

                return HTTPClientResponse(
                    success=True,
                    action="get",
                    status_code=response.status_code,
                    content=response.text,
                    headers=dict(response.headers)
                )

        elif request.action == "status":
            try:
                async with httpx.AsyncClient(verify=request.verify_ssl, timeout=request.timeout) as client:
                    response = await client.head(request.url, headers=request.headers or {})
                    reachable = 200 <= response.status_code < 500  # 4xx counts as reachable

                    return HTTPClientResponse(
                        success=True,
                        action="status",
                        reachable=reachable,
                        status_code=response.status_code
                    )
            except Exception:
                return HTTPClientResponse(
                    success=True,
                    action="status",
                    reachable=False
                )

        else:
            raise HTTPException(status_code=400, detail=f"Unknown action: {request.action}")

    except HTTPException:
        raise
    except httpx.TimeoutException:
        return HTTPClientResponse(
            success=False,
            action=request.action,
            error=f"Request timed out after {request.timeout}s"
        )
    except Exception as e:
        logger.error(f"[HTTP-CLIENT] Error in {request.action}: {e}")
        return HTTPClientResponse(
            success=False,
            action=request.action,
            error=str(e)
        )


# ============================================================================
# HTTP Reverse Proxy (v0.3.0)
# ============================================================================

# Simple in-memory device registry (would be persistent in production)
http_proxy_devices: dict = {}

@app.post("/http-proxy", response_model=HTTPProxyResponse)
async def http_proxy_management(request: HTTPProxyRequest):
    """
    Manage HTTP/HTTPS reverse proxy (CRUD-style with action parameter)

    Nginx reverse proxy exposes device web UIs through SSH proxy port 8023.
    Access devices at: http://proxy-host:8023/http-proxy/{device_ip}:{port}/path

    Actions:
        - register: Register device for proxying
        - unregister: Remove device from proxy
        - list: List registered devices
        - reload: Reload nginx configuration (automatic on register/unregister)

    Args:
        request: HTTPProxyRequest with action and device details

    Returns:
        HTTPProxyResponse with devices list or operation status

    Examples:
        # Register device
        POST /http-proxy {
            "action": "register",
            "device_name": "Router1",
            "device_ip": "10.1.1.1",
            "device_port": 443
        }

        # List devices
        POST /http-proxy {"action": "list"}

        # Unregister device
        POST /http-proxy {"action": "unregister", "device_name": "Router1"}

        # Then access: http://192.168.1.20:8023/http-proxy/10.1.1.1:443/
    """
    try:
        if request.action == "register":
            if not all([request.device_name, request.device_ip, request.device_port]):
                raise HTTPException(
                    status_code=400,
                    detail="device_name, device_ip, and device_port required for register"
                )

            # Get proxy host from environment or use localhost
            proxy_host = os.getenv("CONTROLLER_HOST", "localhost")
            proxy_url = f"http://{proxy_host}:8023/http-proxy/{request.device_ip}:{request.device_port}/"

            http_proxy_devices[request.device_name] = {
                "device_name": request.device_name,
                "device_ip": request.device_ip,
                "device_port": request.device_port,
                "proxy_url": proxy_url
            }

            return HTTPProxyResponse(
                success=True,
                action="register",
                message=f"Registered {request.device_name} at {proxy_url}"
            )

        elif request.action == "unregister":
            if not request.device_name:
                raise HTTPException(status_code=400, detail="device_name required for unregister")

            if request.device_name in http_proxy_devices:
                del http_proxy_devices[request.device_name]
                return HTTPProxyResponse(
                    success=True,
                    action="unregister",
                    message=f"Unregistered {request.device_name}"
                )
            else:
                raise HTTPException(status_code=404, detail=f"Device not found: {request.device_name}")

        elif request.action == "list":
            devices = [HTTPProxyDevice(**d) for d in http_proxy_devices.values()]

            return HTTPProxyResponse(
                success=True,
                action="list",
                devices=devices
            )

        elif request.action == "reload":
            # Reload nginx configuration
            try:
                result = subprocess.run(
                    ["nginx", "-s", "reload"],
                    capture_output=True,
                    timeout=5
                )

                if result.returncode == 0:
                    return HTTPProxyResponse(
                        success=True,
                        action="reload",
                        message="Nginx configuration reloaded"
                    )
                else:
                    return HTTPProxyResponse(
                        success=False,
                        action="reload",
                        error=f"Nginx reload failed: {result.stderr.decode()}"
                    )
            except Exception as e:
                return HTTPProxyResponse(
                    success=False,
                    action="reload",
                    error=str(e)
                )

        else:
            raise HTTPException(status_code=400, detail=f"Unknown action: {request.action}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[HTTP-PROXY] Error in {request.action}: {e}")
        return HTTPProxyResponse(
            success=False,
            action=request.action,
            error=str(e)
        )


# ============================================================================
# Traffic Widget Endpoints (v0.4.0)
# ============================================================================

@app.post("/api/widgets", response_model=WidgetResponse)
async def manage_widgets(request: WidgetRequest):
    """
    Manage traffic graph widgets (CRUD-style with action parameter)

    Widgets display real-time traffic statistics as mini bar charts
    embedded in GNS3 topology via the Drawing API.

    Actions:
        - create: Create widget for a link (requires link_id, project_id)
        - update: Update widget parameters (requires widget_id, supports inverse, chart_type, x, y)
        - delete: Delete widget by ID (requires widget_id)
        - list: List all widgets managed by this proxy
        - refresh: Force immediate update of all widgets

    Args:
        request: WidgetRequest with action and parameters

    Returns:
        WidgetResponse with widget info or operation status

    Examples:
        # Create widget for a link
        POST /api/widgets {
            "action": "create",
            "link_id": "abc-123",
            "project_id": "def-456"
        }

        # Update widget (change chart type or direction)
        POST /api/widgets {
            "action": "update",
            "widget_id": "widget-uuid",
            "inverse": true,
            "chart_type": "timeseries"
        }

        # List widgets
        POST /api/widgets {"action": "list"}

        # Delete widget
        POST /api/widgets {"action": "delete", "widget_id": "widget-uuid"}

        # Force refresh
        POST /api/widgets {"action": "refresh"}
    """
    if not widget_manager:
        raise HTTPException(
            status_code=503,
            detail="Widget manager not initialized"
        )

    try:
        if request.action == "create":
            if not request.link_id or not request.project_id:
                raise HTTPException(
                    status_code=400,
                    detail="link_id and project_id required for create"
                )

            widget = await widget_manager.create_widget(
                link_id=request.link_id,
                project_id=request.project_id,
                x=request.x,
                y=request.y,
                inverse=request.inverse if request.inverse is not None else False,
                chart_type=request.chart_type if request.chart_type else "bar",
            )

            return WidgetResponse(
                success=True,
                action="create",
                widget=widget,
                message=f"Created widget for link {request.link_id}"
            )

        elif request.action == "update":
            if not request.widget_id:
                raise HTTPException(
                    status_code=400,
                    detail="widget_id required for update"
                )

            widget = await widget_manager.update_widget(
                widget_id=request.widget_id,
                inverse=request.inverse,  # None means "don't change"
                chart_type=request.chart_type,  # None means "don't change"
                x=request.x,
                y=request.y,
            )

            return WidgetResponse(
                success=True,
                action="update",
                widget=widget,
                message=f"Updated widget {request.widget_id}"
            )

        elif request.action == "delete":
            if not request.widget_id:
                raise HTTPException(
                    status_code=400,
                    detail="widget_id required for delete"
                )

            widget = await widget_manager.delete_widget(request.widget_id)

            return WidgetResponse(
                success=True,
                action="delete",
                widget=widget,
                message=f"Deleted widget {request.widget_id}"
            )

        elif request.action == "list":
            widgets = widget_manager.list_widgets()

            return WidgetResponse(
                success=True,
                action="list",
                widgets=widgets,
                message=f"Found {len(widgets)} widgets"
            )

        elif request.action == "refresh":
            count = await widget_manager.refresh_widgets()

            return WidgetResponse(
                success=True,
                action="refresh",
                message=f"Refreshed {count} widgets"
            )

        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown action: {request.action}"
            )

    except ValueError as e:
        return WidgetResponse(
            success=False,
            action=request.action,
            error=str(e)
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[WIDGET] Error in {request.action}: {e}")
        return WidgetResponse(
            success=False,
            action=request.action,
            error=str(e)
        )


@app.get("/api/widgets", response_model=WidgetResponse)
async def get_widgets():
    """
    List all traffic widgets

    Returns:
        WidgetResponse with list of widgets
    """
    if not widget_manager:
        raise HTTPException(
            status_code=503,
            detail="Widget manager not initialized"
        )

    widgets = widget_manager.list_widgets()

    return WidgetResponse(
        success=True,
        action="list",
        widgets=widgets,
        message=f"Found {len(widgets)} widgets"
    )


@app.get("/api/widgets/{widget_id}")
async def get_widget(widget_id: str):
    """
    Get specific widget details

    Returns:
        WidgetInfo for the requested widget
    """
    if not widget_manager:
        raise HTTPException(
            status_code=503,
            detail="Widget manager not initialized"
        )

    widgets = widget_manager.list_widgets()
    widget = next((w for w in widgets if w.widget_id == widget_id), None)

    if not widget:
        raise HTTPException(
            status_code=404,
            detail=f"Widget {widget_id} not found"
        )

    return widget


@app.get("/api/bridges")
async def list_bridges():
    """
    List available Linux bridges with traffic statistics

    Returns:
        List of BridgeInfo with stats and widget status
    """
    if not widget_manager:
        raise HTTPException(
            status_code=503,
            detail="Widget manager not initialized"
        )

    bridges = await widget_manager.list_bridges()

    return {
        "success": True,
        "bridges": [b.model_dump() for b in bridges],
        "count": len(bridges)
    }


@app.get("/api/topology/{project_id}", response_model=TopologyInfo)
async def get_topology(project_id: str):
    """
    Get project topology for web UI

    Returns nodes, links, and active widgets for rendering.

    Returns:
        TopologyInfo with nodes, links, and widgets
    """
    if not widget_manager:
        raise HTTPException(
            status_code=503,
            detail="Widget manager not initialized"
        )

    try:
        topology = await widget_manager.get_topology(project_id)
        return topology
    except Exception as e:
        logger.error(f"[TOPOLOGY] Error getting topology: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to get topology: {e}"
        )


@app.get("/api/projects")
async def get_projects():
    """
    List GNS3 projects for web UI

    Returns:
        List of projects with id, name, status
    """
    if not widget_manager:
        raise HTTPException(
            status_code=503,
            detail="Widget manager not initialized"
        )

    try:
        projects = await widget_manager.get_projects()
        return {
            "success": True,
            "projects": projects,
            "count": len(projects)
        }
    except Exception as e:
        logger.error(f"[PROJECTS] Error listing projects: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to list projects: {e}"
        )


# ============================================================================
# Web UI
# ============================================================================

# Embedded widgets UI HTML (avoids file path issues in container)
WIDGETS_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>GNS3 Traffic Widgets</title>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: #1a1a2e;
            color: #e0e0e0;
            padding: 20px;
            min-height: 100vh;
        }
        h1 { color: #00aaff; margin-bottom: 20px; font-size: 1.5rem; }
        h2 { color: #888; margin: 20px 0 10px; font-size: 1.1rem; }
        .container { max-width: 900px; margin: 0 auto; padding-bottom: 50px; }
        .project-selector {
            background: #252542;
            padding: 15px;
            border-radius: 8px;
            margin-bottom: 20px;
        }
        .project-selector select {
            width: 100%;
            padding: 10px;
            background: #1a1a2e;
            border: 1px solid #4a4a6a;
            color: #e0e0e0;
            border-radius: 4px;
            font-size: 14px;
        }
        .links-table {
            width: 100%;
            border-collapse: collapse;
            background: #252542;
            border-radius: 8px;
            overflow: hidden;
        }
        .links-table th {
            background: #1a1a2e;
            padding: 12px;
            text-align: left;
            color: #888;
            font-weight: 500;
        }
        .links-table td {
            padding: 10px 12px;
            border-top: 1px solid #3a3a5a;
        }
        .links-table tr:hover { background: #2a2a4a; }
        .link-nodes { font-size: 13px; }
        .node-name { color: #00ff88; font-weight: 500; }
        .port-info { color: #666; font-size: 11px; }
        .controls { display: flex; gap: 8px; align-items: center; }
        .inverse-toggle {
            display: flex;
            align-items: center;
            gap: 4px;
            cursor: pointer;
            font-size: 12px;
            color: #888;
        }
        .inverse-toggle input { width: 14px; height: 14px; cursor: pointer; }
        .inverse-toggle:hover { color: #ff8800; }
        .chart-select {
            padding: 4px 8px;
            background: #1a1a2e;
            border: 1px solid #4a4a6a;
            color: #e0e0e0;
            border-radius: 4px;
            font-size: 12px;
            cursor: pointer;
        }
        .chart-select:hover { border-color: #00aaff; }
        .btn {
            padding: 6px 12px;
            border: none;
            border-radius: 4px;
            cursor: pointer;
            font-size: 12px;
            font-weight: 500;
            transition: all 0.2s;
        }
        .btn-create { background: #00aaff; color: #fff; }
        .btn-create:hover { background: #0088cc; }
        .btn-create:disabled { background: #4a4a6a; cursor: not-allowed; }
        .btn-delete { background: #ff4444; color: #fff; padding: 4px 8px; }
        .btn-delete:hover { background: #cc3333; }
        .btn-update { background: #ff8800; color: #fff; padding: 4px 8px; }
        .btn-update:hover { background: #cc6600; }
        .has-widget {
            display: inline-block;
            width: 8px;
            height: 8px;
            background: #00ff88;
            border-radius: 50%;
            margin-right: 6px;
        }
        .widgets-list {
            background: #252542;
            border-radius: 8px;
            padding: 15px;
            margin-top: 20px;
        }
        .widget-item {
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 10px;
            border-bottom: 1px solid #3a3a5a;
        }
        .widget-item:last-child { border-bottom: none; }
        .widget-info { display: flex; gap: 15px; align-items: center; }
        .widget-link { color: #00ff88; font-weight: 500; }
        .widget-type { color: #00aaff; font-size: 12px; }
        .widget-inverse { color: #ff8800; font-size: 12px; }
        .status {
            position: fixed;
            bottom: 20px;
            right: 20px;
            padding: 12px 20px;
            border-radius: 6px;
            font-size: 13px;
            opacity: 0;
            transition: opacity 0.3s;
            z-index: 100;
        }
        .status.show { opacity: 1; }
        .status.success { background: #00aa44; color: #fff; }
        .status.error { background: #ff4444; color: #fff; }
        .loading { text-align: center; padding: 40px; color: #666; }
        .empty { text-align: center; padding: 30px; color: #666; font-style: italic; }
        .footer {
            position: fixed;
            bottom: 0;
            left: 0;
            right: 0;
            background: #151528;
            padding: 8px 20px;
            font-size: 11px;
            color: #555;
            border-top: 1px solid #2a2a4a;
        }
        .footer-version { color: #00aaff; }
    </style>
</head>
<body>
    <div class="container">
        <h1>Traffic Widget Manager</h1>
        <div class="project-selector">
            <select id="projectSelect" onchange="loadTopology()">
                <option value="">Select a project...</option>
            </select>
        </div>
        <h2>Available Links</h2>
        <div id="linksContainer"><div class="empty">Select a project to view links</div></div>
        <h2>Active Widgets</h2>
        <div id="widgetsContainer" class="widgets-list"><div class="empty">No active widgets</div></div>
    </div>
    <div id="status" class="status"></div>
    <div class="footer">GNS3 SSH Proxy <span id="version" class="footer-version">...</span></div>
    <script>
        // v0.6.0: browser login expired -> login page, then back here
        const _fetch = window.fetch.bind(window);
        window.fetch = async (...args) => {
            const resp = await _fetch(...args);
            if (resp.status === 401) {
                window.location.href = `/login?next=${window.location.pathname}`;
            }
            return resp;
        };
        const API_BASE = '';
        let currentProject = null;
        let topology = null;
        let widgets = [];

        async function loadProjects() {
            try {
                const resp = await fetch(`${API_BASE}/api/projects`);
                const data = await resp.json();
                const select = document.getElementById('projectSelect');
                select.innerHTML = '<option value="">Select a project...</option>';
                data.projects.sort((a, b) => {
                    if (a.status === 'opened' && b.status !== 'opened') return -1;
                    if (b.status === 'opened' && a.status !== 'opened') return 1;
                    return a.name.localeCompare(b.name);
                });
                data.projects.forEach(p => {
                    const opt = document.createElement('option');
                    opt.value = p.project_id;
                    opt.textContent = p.name + (p.status === 'opened' ? ' (open)' : '');
                    select.appendChild(opt);
                });
                const opened = data.projects.find(p => p.status === 'opened');
                if (opened) {
                    select.value = opened.project_id;
                    loadTopology();
                }
            } catch (err) {
                showStatus('Failed to load projects: ' + err.message, 'error');
            }
        }

        async function loadTopology() {
            const projectId = document.getElementById('projectSelect').value;
            if (!projectId) {
                document.getElementById('linksContainer').innerHTML = '<div class="empty">Select a project to view links</div>';
                return;
            }
            currentProject = projectId;
            document.getElementById('linksContainer').innerHTML = '<div class="loading">Loading...</div>';
            try {
                const [topoResp, widgetsResp] = await Promise.all([
                    fetch(`${API_BASE}/api/topology/${projectId}`),
                    fetch(`${API_BASE}/api/widgets`)
                ]);
                topology = await topoResp.json();
                const widgetsData = await widgetsResp.json();
                widgets = widgetsData.widgets || [];
                renderLinks();
                renderWidgets();
            } catch (err) {
                showStatus('Failed to load topology: ' + err.message, 'error');
            }
        }

        function getNodeName(nodeId) {
            const node = topology.nodes.find(n => n.node_id === nodeId);
            return node ? node.name : 'Unknown';
        }

        function getLinkWidget(linkId) {
            return widgets.find(w => w.link_id === linkId);
        }

        function renderLinks() {
            const container = document.getElementById('linksContainer');
            if (!topology.links || topology.links.length === 0) {
                container.innerHTML = '<div class="empty">No links in this project</div>';
                return;
            }
            let html = '<table class="links-table"><thead><tr><th>Link</th><th>Inverse</th><th>Type</th><th>Action</th></tr></thead><tbody>';
            topology.links.forEach(link => {
                const widget = getLinkWidget(link.link_id);
                const hasWidget = !!widget;
                const nodeA = link.nodes[0];
                const nodeB = link.nodes[1];
                const nameA = getNodeName(nodeA.node_id);
                const nameB = getNodeName(nodeB.node_id);
                html += `<tr data-link-id="${link.link_id}">
                    <td class="link-nodes">
                        ${hasWidget ? '<span class="has-widget"></span>' : ''}
                        <span class="node-name">${nameA}</span>
                        <span class="port-info">(${nodeA.adapter_number}/${nodeA.port_number})</span>
                        &rarr;
                        <span class="node-name">${nameB}</span>
                        <span class="port-info">(${nodeB.adapter_number}/${nodeB.port_number})</span>
                    </td>
                    <td>
                        <label class="inverse-toggle" title="Show from ${nameB}'s perspective">
                            <input type="checkbox" id="inv-${link.link_id}" ${widget?.inverse ? 'checked' : ''}>
                            <span>${nameB}</span>
                        </label>
                    </td>
                    <td>
                        <select class="chart-select" id="type-${link.link_id}">
                            <option value="bar" ${widget?.chart_type !== 'timeseries' ? 'selected' : ''}>Bar</option>
                            <option value="timeseries" ${widget?.chart_type === 'timeseries' ? 'selected' : ''}>Graph</option>
                        </select>
                    </td>
                    <td>
                        ${hasWidget ? `
                            <button class="btn btn-update" onclick="updateWidget('${widget.widget_id}', '${link.link_id}')">Update</button>
                            <button class="btn btn-delete" onclick="deleteWidget('${widget.widget_id}')">Delete</button>
                        ` : `
                            <button class="btn btn-create" onclick="createWidget('${link.link_id}')">Create</button>
                        `}
                    </td>
                </tr>`;
            });
            html += '</tbody></table>';
            container.innerHTML = html;
        }

        function renderWidgets() {
            const container = document.getElementById('widgetsContainer');
            const projectWidgets = widgets.filter(w => w.project_id === currentProject);
            if (projectWidgets.length === 0) {
                container.innerHTML = '<div class="empty">No active widgets in this project</div>';
                return;
            }
            let html = '';
            projectWidgets.forEach(w => {
                const link = topology.links.find(l => l.link_id === w.link_id);
                let linkDesc = w.link_id.substring(0, 8) + '...';
                if (link) {
                    const nameA = getNodeName(link.nodes[0].node_id);
                    const nameB = getNodeName(link.nodes[1].node_id);
                    linkDesc = `${nameA} - ${nameB}`;
                }
                html += `<div class="widget-item">
                    <div class="widget-info">
                        <span class="widget-link">${linkDesc}</span>
                        <span class="widget-type">${w.chart_type}</span>
                        ${w.inverse ? '<span class="widget-inverse">inverse</span>' : ''}
                    </div>
                    <div><button class="btn btn-delete" onclick="deleteWidget('${w.widget_id}')">Delete</button></div>
                </div>`;
            });
            container.innerHTML = html;
        }

        async function createWidget(linkId) {
            const inverse = document.getElementById(`inv-${linkId}`).checked;
            const chartType = document.getElementById(`type-${linkId}`).value;
            try {
                const resp = await fetch(`${API_BASE}/api/widgets`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: 'create', link_id: linkId, project_id: currentProject, inverse: inverse, chart_type: chartType })
                });
                const data = await resp.json();
                if (data.success) { showStatus('Widget created', 'success'); loadTopology(); }
                else { showStatus('Failed: ' + (data.error || 'Unknown error'), 'error'); }
            } catch (err) { showStatus('Error: ' + err.message, 'error'); }
        }

        async function updateWidget(widgetId, linkId) {
            const inverse = document.getElementById(`inv-${linkId}`).checked;
            const chartType = document.getElementById(`type-${linkId}`).value;
            try {
                const resp = await fetch(`${API_BASE}/api/widgets`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: 'update', widget_id: widgetId, inverse: inverse, chart_type: chartType })
                });
                const data = await resp.json();
                if (data.success) { showStatus('Widget updated', 'success'); loadTopology(); }
                else { showStatus('Failed: ' + (data.error || 'Unknown error'), 'error'); }
            } catch (err) { showStatus('Error: ' + err.message, 'error'); }
        }

        async function deleteWidget(widgetId) {
            if (!confirm('Delete this widget?')) return;
            try {
                const resp = await fetch(`${API_BASE}/api/widgets`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: 'delete', widget_id: widgetId })
                });
                const data = await resp.json();
                if (data.success) { showStatus('Widget deleted', 'success'); loadTopology(); }
                else { showStatus('Failed: ' + (data.error || 'Unknown error'), 'error'); }
            } catch (err) { showStatus('Error: ' + err.message, 'error'); }
        }

        function showStatus(message, type) {
            const el = document.getElementById('status');
            el.textContent = message;
            el.className = `status ${type} show`;
            setTimeout(() => el.classList.remove('show'), 3000);
        }

        async function loadVersion() {
            try {
                const resp = await fetch(`${API_BASE}/version`);
                const data = await resp.json();
                document.getElementById('version').textContent = 'v' + data.version;
            } catch (err) {
                document.getElementById('version').textContent = '?';
            }
        }

        loadVersion();
        loadProjects();
    </script>
</body>
</html>"""


@app.get("/widgets", response_class=HTMLResponse)
async def widgets_ui():
    """
    Traffic Widget Manager Web UI

    Access at: http://host:8022/widgets
    """
    return WIDGETS_HTML


# ============================================================================
# Main Entry Point
# ============================================================================

if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("API_PORT", 8022))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        log_level="info"
    )
