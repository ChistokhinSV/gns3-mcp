#!/usr/bin/env python3
"""Console script entry point for gns3-mcp package

This module provides the command-line interface for running the GNS3 MCP server.
It loads environment variables from .env files and starts the server with the
specified transport mode (stdio, http, or sse).
"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# Settings that may come from the environment or .env files
CONFIG_ENV_VARS = (
    "GNS3_HOST",
    "GNS3_PORT",
    "GNS3_USER",
    "GNS3_PASSWORD",
    "GNS3_USE_HTTPS",
    "GNS3_VERIFY_SSL",
    "MCP_API_KEY",
)


def user_env_file() -> Path:
    """User-level .env shared by every client (plugin, uvx, pip install)"""
    return Path(os.getenv("GNS3_MCP_ENV_FILE") or Path.home() / ".gns3-mcp" / ".env")


# Claude plugin options, handed over as CLAUDE_PLUGIN_OPTION_<KEY> (userConfig gns3_host ->
# CLAUDE_PLUGIN_OPTION_GNS3_HOST): the only env names Anthropic's plugin directory accepts in a
# plugin's .mcp.json (GM-107). Older plugin versions pass GNS3_* directly; both work.
PLUGIN_OPTION_PREFIX = "CLAUDE_PLUGIN_OPTION_"
PLUGIN_OPTION_VARS = ("GNS3_HOST", "GNS3_PORT", "GNS3_USER", "GNS3_PASSWORD")


def load_config_env(env_file: Path | None = None) -> None:
    """Load settings: plugin options > process env > --env-file (or ./.env) > user-level .env.

    Empty values count as unset. The Claude plugin passes "" for options nobody
    filled in - Cowork never prompts for them - and the .env files must still
    be able to supply those settings. load_dotenv never overrides a set variable.
    """
    # A plugin option the user filled in wins over the inherited environment; an empty one
    # is dropped, so GNS3_* from the shell or the .env files still apply
    for key in PLUGIN_OPTION_VARS:
        value = os.environ.pop(PLUGIN_OPTION_PREFIX + key, "")
        if value:
            os.environ[key] = value

    for key in CONFIG_ENV_VARS:
        if os.environ.get(key) == "":
            del os.environ[key]

    if env_file:
        if not env_file.exists():
            print(f"Error: .env file not found: {env_file}", file=sys.stderr)
            sys.exit(1)
        load_dotenv(env_file)
    elif (Path.cwd() / ".env").exists():
        load_dotenv(Path.cwd() / ".env")

    if user_env_file().exists():
        load_dotenv(user_env_file())


def main():
    """Main entry point for gns3-mcp CLI

    Loads configuration from .env file and command-line arguments,
    then starts the MCP server with the specified transport mode.
    `gns3-mcp configure ...` registers the server with an AI agent instead (GM-102).
    """
    if len(sys.argv) > 1 and sys.argv[1] == "configure":
        from gns3_mcp.configure import main as configure_main

        configure_main(sys.argv[2:])
        return

    # Parse arguments first to get optional --env-file
    parser = argparse.ArgumentParser(
        description="GNS3 MCP Server - Network lab automation with AI agent integration",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Register with an AI agent (asks for the GNS3 settings): see `gns3-mcp configure --help`
  gns3-mcp configure claude

  # STDIO mode (default, for Claude Desktop/Code)
  gns3-mcp

  # HTTP mode (for network access)
  gns3-mcp --transport http --http-port 8100

  # Custom .env file
  gns3-mcp --env-file /path/to/.env

  # Override .env settings
  gns3-mcp --host 10.0.0.1 --port 443 --username user --password pass

Environment variables (process env > --env-file or ./.env > ~/.gns3-mcp/.env):
  GNS3_HOST          GNS3 server hostname/IP (default: localhost)
  GNS3_PORT          GNS3 server API port (default: 80)
  GNS3_USER          GNS3 username (default: admin)
  GNS3_PASSWORD      GNS3 password (required)
  MCP_API_KEY        API key for HTTP/SSE transport (required for http/sse)
  GNS3_MCP_ENV_FILE  User-level .env path (default: ~/.gns3-mcp/.env)
  GNS3_MCP_TRANSFER_DIR  Project archives and image uploads (default: ~/.gns3-mcp/transfers)
        """,
    )

    # GNS3 connection arguments
    parser.add_argument(
        "--host", help="GNS3 server hostname or IP address (default: from .env or 'localhost')"
    )
    parser.add_argument("--port", type=int, help="GNS3 server API port (default: from .env or 80)")
    parser.add_argument("--username", help="GNS3 username (default: from .env or 'admin')")
    parser.add_argument("--password", help="GNS3 password (default: from .env)")
    parser.add_argument(
        "--use-https",
        action="store_true",
        help="Use HTTPS for GNS3 connection (or set GNS3_USE_HTTPS=true in .env)",
    )
    parser.add_argument(
        "--verify-ssl",
        default=True,
        type=lambda x: str(x).lower() != "false",
        help="Verify GNS3 SSL certificate (default: true, set to 'false' for self-signed certs)",
    )

    # MCP transport mode arguments
    parser.add_argument(
        "--transport",
        choices=["stdio", "http", "sse"],
        default="stdio",
        help="MCP transport mode (default: stdio). stdio=process-based, http=Streamable HTTP, sse=legacy SSE",
    )
    parser.add_argument(
        "--http-host",
        default="127.0.0.1",
        help="HTTP server host for http/sse transport (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--http-port",
        type=int,
        default=8000,
        help="HTTP server port for http/sse transport (default: 8000)",
    )

    # Environment file argument
    parser.add_argument(
        "--env-file", type=Path, help="Path to .env file (default: .env in current directory)"
    )

    # Version argument
    parser.add_argument("--version", action="version", version=f"%(prog)s {_get_version()}")

    args = parser.parse_args()

    load_config_env(args.env_file)

    # Apply defaults from environment with fallback values
    if args.host is None:
        args.host = os.getenv("GNS3_HOST", "localhost")
    if args.port is None:
        args.port = int(os.getenv("GNS3_PORT", "80"))
    if args.username is None:
        args.username = os.getenv("GNS3_USER", "admin")
    if args.password is None:
        args.password = os.getenv("GNS3_PASSWORD", "")

    # Validate required parameters
    if not args.password:
        print(
            "Error: GNS3 password required - set GNS3_PASSWORD in the environment, "
            f"./.env or {user_env_file()} (or use --password)",
            file=sys.stderr,
        )
        sys.exit(1)

    # Import MCP server (after .env is loaded)
    try:
        from gns3_mcp.server.main import build_http_app, mcp
    except ImportError as e:
        print(f"Error: Failed to import MCP server: {e}", file=sys.stderr)
        print("\nThis usually means dependencies are not installed.", file=sys.stderr)
        print("Try: pip install gns3-mcp", file=sys.stderr)
        sys.exit(1)

    # Store args in server for lifespan access
    mcp._args = args
    mcp.get_args = lambda: args

    # Run server with selected transport mode
    if args.transport == "stdio":
        # Process-based communication (default for Claude Desktop/Code)
        mcp.run()

    elif args.transport == "http":
        # Streamable HTTP transport (recommended for network access)
        try:
            import uvicorn
        except ImportError:
            print("Error: uvicorn not installed (required for HTTP transport)", file=sys.stderr)
            print("Try: pip install 'gns3-mcp[http]'", file=sys.stderr)
            sys.exit(1)

        print(
            f"Starting MCP server with HTTP transport at http://{args.http_host}:{args.http_port}/mcp"
        )

        # Create ASGI app with API key auth + /health (GM-90: was unauthenticated)
        app = build_http_app("http")
        print("[INFO] API key authentication enabled (MCP_API_KEY required)")

        # Run with uvicorn
        uvicorn.run(app, host=args.http_host, port=args.http_port, log_level="info")

    elif args.transport == "sse":
        # Legacy SSE transport (deprecated, use HTTP instead)
        try:
            import uvicorn
        except ImportError:
            print("Error: uvicorn not installed (required for SSE transport)", file=sys.stderr)
            print("Try: pip install 'gns3-mcp[http]'", file=sys.stderr)
            sys.exit(1)

        print("WARNING: SSE transport is deprecated. Consider using --transport http instead.")
        print(
            f"Starting MCP server with SSE transport at http://{args.http_host}:{args.http_port}/sse"
        )

        # Create ASGI app for SSE transport (same auth as HTTP)
        app = build_http_app("sse")

        # Run with uvicorn
        uvicorn.run(app, host=args.http_host, port=args.http_port, log_level="info")


def _get_version() -> str:
    """Get package version from __init__.py"""
    try:
        from gns3_mcp import __version__

        return __version__
    except ImportError:
        return "unknown"


if __name__ == "__main__":
    main()
