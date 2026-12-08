"""Projects: why a project delete fails and how to fix it on the GNS3 server"""

from __future__ import annotations

from dataclasses import dataclass

# Deleting a project fails with "[Errno 13] Permission denied" on GNS3 3.0.x / 2.2.x when
# - a deleted node's folder was left at mode 0200 (its deletion raced a checksum write;
#   gns3-server PR #2876), or
# - Docker containers left root-owned files in their node folders (issue #2764, PR #2874).
# Both are fixed in GNS3 3.1. The API has no way to repair files, so the hint says what to run
# on the server: give everything back to the project folder's owner, then add the owner's
# missing permissions. `chown -R` does not follow symbolic links (coreutils forces -P), so
# container links that point at absolute paths cannot reach files outside the project.
PERMISSION_DENIED_MARKERS = ("permission denied", "errno 13")


@dataclass(frozen=True)
class DeleteFailureHint:
    """What to do about a failed project delete

    fix_command: shell command for the GNS3 server; advice: what happened and what to do.
    """

    fix_command: str
    advice: str


def delete_failure_hint(detail: str, project_path: str | None = None) -> DeleteFailureHint | None:
    """A hint for a project delete that failed with `detail` (GNS3's message), or None

    Recognises the "Permission denied" failures of GNS3 3.0.x and 2.2.x. project_path is the
    project's "path" field; without it the command has a placeholder.
    """
    if not any(marker in detail.lower() for marker in PERMISSION_DENIED_MARKERS):
        return None
    target = f"'{project_path}'" if project_path else "<project directory from details>"
    fix = f"sudo chown -Rh --reference={target} {target} && sudo chmod -R u+rwX {target}"
    advice = (
        "GNS3 cannot remove something inside the project folder. GNS3 3.0.x and 2.2.x leave "
        "a deleted node's folder at mode 0200 (gns3-server PR #2876), and Docker nodes leave "
        "root-owned files (PR #2874); both are fixed in GNS3 3.1. On the GNS3 server run "
        f"`{fix}` to give everything back to the project folder's owner, then delete the "
        "project again. GNS3 stops at the first such file: files before it may already be "
        "gone, and the project stays listed until a delete succeeds."
    )
    return DeleteFailureHint(fix_command=fix, advice=advice)
