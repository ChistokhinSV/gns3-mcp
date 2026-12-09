"""GNS3 server versions and the features each one has

`AsyncGNS3Client.supports(feature)` checks a name from FEATURES against the server's
`GET /v3/version`, so code can use GNS3 3.1 endpoints where they exist and fall back on 3.0.
Pre-releases count as their release: 3.1.0a8 has the 3.1 features.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Feature name -> first GNS3 (major, minor) that has it. Names follow the GNS3 3.1 route
# groups (taken from gns3-server v3.1.0a8; recheck when 3.1.0 is final).
FEATURES: dict[str, tuple[int, int]] = {
    "refresh_token": (3, 1),  # POST /access/users/refresh, /logout
    "api_keys": (3, 1),  # /access/api-keys, `gns3_<id>_<secret>` as the bearer token
    "nodes_batch": (3, 1),  # POST /projects/{id}/nodes/batch
    "links_batch": (3, 1),  # POST /projects/{id}/links/batch
    "link_port_auto": (3, 1),  # link ends by port_name or port="auto"
    "node_file_listing": (3, 1),  # GET /projects/{id}/nodes/{id}/files, DELETE a file
    "startup_configurations": (3, 1),  # /projects/{id}/startup-configurations...
    "project_sharing": (3, 1),  # /projects/{id}/share, /shares
    "project_distribution": (3, 1),  # /projects/{id}/distribute, /distributions
    "project_discard": (3, 1),  # /projects/{id}/discard, /restore, /unfreeze
    "snapshot_description": (3, 1),  # PUT /projects/{id}/snapshots/{id}
    # Emptying a link's filters reaches the compute (3.0 computes keep the old filters)
    "link_filters_clear": (3, 1),
    # Blank Qemu images in vpc, vdi or raw format (POST /images/qemu); 3.0 lists only images
    # with a qcow or vmdk header: it creates the file, answers 500 and leaves it unlisted
    "qemu_image_formats": (3, 1),
    # A compute without a password (POST /computes); 3.0 answers 500 and stores nothing
    "compute_without_password": (3, 1),
    # A project's pool record goes with the project and the pool, and follows a rename; 3.0
    # keeps it (a deleted project stays in its pools, a deleted pool leaves records no API
    # lists, a renamed project keeps its old name taken): see gns3v3.access
    "pool_records": (3, 1),
}

_VERSION_RE = re.compile(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?(.*?)\s*$")


@dataclass(frozen=True)
class ServerVersion:
    """A parsed GNS3 version such as 3.0.6 or 3.1.0a8"""

    major: int
    minor: int
    patch: int = 0
    pre: str = ""  # pre-release / dev suffix, e.g. "a8", ".dev1"
    raw: str = ""

    @classmethod
    def parse(cls, text: str) -> ServerVersion:
        match = _VERSION_RE.match(text or "")
        if not match:
            raise ValueError(f"not a GNS3 version: {text!r}")
        major, minor, patch, pre = match.groups()
        return cls(int(major), int(minor), int(patch or 0), pre or "", text.strip())

    @property
    def release(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def at_least(self, major: int, minor: int = 0, patch: int = 0) -> bool:
        """True if this release is major.minor.patch or newer (pre-releases count as released)"""
        return self.release >= (major, minor, patch)

    def __str__(self) -> str:
        return self.raw or f"{self.major}.{self.minor}.{self.patch}{self.pre}"


def required_version(feature: str) -> tuple[int, int]:
    """The (major, minor) a feature needs; ValueError for an unknown name"""
    try:
        return FEATURES[feature]
    except KeyError:
        known = ", ".join(sorted(FEATURES))
        raise ValueError(f"unknown GNS3 feature {feature!r}; known: {known}") from None
