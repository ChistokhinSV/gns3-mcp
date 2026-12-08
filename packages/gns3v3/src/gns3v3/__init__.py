"""gns3v3 - client for the GNS3 v3 REST API

AsyncGNS3Client for async code, GNS3Client for synchronous code (Ansible modules, scripts).
"""

from .client import AsyncGNS3Client, ExplainTimeouts, timeout_message
from .errors import (
    GNS3APIError,
    GNS3AuthError,
    GNS3ConflictError,
    GNS3Error,
    GNS3NotFoundError,
    GNS3PermissionError,
    GNS3UnsupportedError,
)
from .sync import GNS3Client
from .version import FEATURES, ServerVersion

__version__ = "0.1.0"

__all__ = [
    "FEATURES",
    "AsyncGNS3Client",
    "ExplainTimeouts",
    "GNS3APIError",
    "GNS3AuthError",
    "GNS3Client",
    "GNS3ConflictError",
    "GNS3Error",
    "GNS3NotFoundError",
    "GNS3PermissionError",
    "GNS3UnsupportedError",
    "ServerVersion",
    "__version__",
    "timeout_message",
]
