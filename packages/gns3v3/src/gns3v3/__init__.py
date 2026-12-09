"""gns3v3 - client for the GNS3 v3 REST API

AsyncGNS3Client for async code, GNS3Client for synchronous code (Ansible modules, scripts).
GNS3 knowledge beyond single endpoints lives in submodules: gns3v3.nodes (name patterns,
where node settings go, checked create, waiting for a status), gns3v3.links (port names,
port usage, checking link changes, link filters), gns3v3.find (lookup by name),
gns3v3.drawings (SVG shapes and text, drawings by name), gns3v3.images (which templates use
an image, what prune deletes), gns3v3.projects, gns3v3.transfer (streamed uploads and
downloads with progress), gns3v3.capture (a link's live packet capture saved to a file,
whole packets only), gns3v3.notifications (the controller's or a project's event stream,
reconnecting), gns3v3.access (users, groups, roles, ACL entries and resource pools: checks
and work-arounds for GNS3 3.0).
"""

from .capture import SavedCapture
from .client import AsyncGNS3Client, ExplainTimeouts, timeout_message
from .errors import (
    GNS3AmbiguousNameError,
    GNS3APIError,
    GNS3AuthError,
    GNS3ConflictError,
    GNS3Error,
    GNS3LinkError,
    GNS3NodeCreateTimeout,
    GNS3NodePartiallyCreated,
    GNS3NotFoundError,
    GNS3PermissionError,
    GNS3UnsupportedError,
)
from .links import Port, Topology
from .nodes import CreatedNode, NodeUpdate
from .notifications import NotificationStream
from .projects import DeleteFailureHint
from .sync import GNS3Client
from .version import FEATURES, ServerVersion

__version__ = "0.9.0"

__all__ = [
    "FEATURES",
    "AsyncGNS3Client",
    "CreatedNode",
    "DeleteFailureHint",
    "ExplainTimeouts",
    "GNS3APIError",
    "GNS3AmbiguousNameError",
    "GNS3AuthError",
    "GNS3Client",
    "GNS3ConflictError",
    "GNS3Error",
    "GNS3LinkError",
    "GNS3NodeCreateTimeout",
    "GNS3NodePartiallyCreated",
    "GNS3NotFoundError",
    "GNS3PermissionError",
    "GNS3UnsupportedError",
    "NodeUpdate",
    "NotificationStream",
    "Port",
    "SavedCapture",
    "ServerVersion",
    "Topology",
    "__version__",
    "timeout_message",
]
