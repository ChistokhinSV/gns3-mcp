"""Project, snapshot, template and image actions (GM-124)

A small in-memory GNS3 stands in for the client; the find_* lookups run the real gns3v3 code
on its data. The actions were checked against GNS3 3.0.6 in a throwaway project.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from gns3v3 import GNS3UnsupportedError
from gns3v3 import find as gfind
from gns3v3 import images as gimages
from tools import local_files
from tools.image_tools import (
    _api_path,
    create_image_impl,
    delete_image_impl,
    prune_images_impl,
    upload_image_impl,
)
from tools.local_files import LocalPathError, ProgressReporter, resolve_local_path
from tools.project_tools import (
    duplicate_project_impl,
    export_project_impl,
    import_project_impl,
    resolve_project,
    update_project_impl,
)
from tools.snapshot_tools import (
    create_snapshot_impl,
    delete_snapshot_impl,
    restore_snapshot_impl,
)
from tools.template_tools import (
    create_template_impl,
    delete_template_impl,
    duplicate_template_impl,
)


class FakeGNS3:
    """What the actions call, with state; records every change in `calls`"""

    def __init__(self) -> None:
        self.projects = [
            {"project_id": "p-1", "name": "Lab", "status": "opened", "auto_close": True},
            {"project_id": "p-2", "name": "Other", "status": "closed"},
        ]
        self.snapshots = [{"snapshot_id": "s-1", "name": "base", "created_at": 1765000000}]
        self.templates = [
            {"template_id": "t-1", "name": "IOSv", "template_type": "qemu",
             "hda_disk_image": "vios.qcow2", "hdb_disk_image": "shared.qcow2"},
            {"template_id": "t-2", "name": "Other VM", "template_type": "qemu",
             "hda_disk_image": "shared.qcow2"},
            {"template_id": "t-3", "name": "Switch", "template_type": "ethernet_switch",
             "builtin": True},
        ]  # fmt: skip
        self.images = [
            {"filename": "vios.qcow2", "path": "/opt/gns3/images/QEMU/vios.qcow2",
             "image_size": 2 * 1_048_576},
            {"filename": "shared.qcow2", "path": "/opt/gns3/images/QEMU/shared.qcow2",
             "image_size": 1_048_576},
            {"filename": "empty8G.qcow2", "path": "/opt/gns3/images/QEMU/vendor/empty8G.qcow2",
             "image_size": 4 * 1_048_576},
        ]  # fmt: skip
        self.calls: list[tuple[Any, ...]] = []

    # lookups: the library's own code on this data
    async def get_projects(self):
        return self.projects

    async def get_project(self, project_id):
        return next(p for p in self.projects if p["project_id"] == project_id)

    async def find_project(self, name):
        return await gfind.find_project(self, name)

    async def get_snapshots(self, project_id):
        return self.snapshots

    async def find_snapshot(self, project_id, name):
        return await gfind.find_snapshot(self, project_id, name)

    async def get_templates(self):
        return self.templates

    async def find_template(self, name):
        return await gfind.find_template(self, name)

    async def get_images(self, image_type=None):
        return self.images

    async def find_image(self, name):
        return await gimages.find_image(self, name)

    async def find_templates_using_image(self, image):
        return await gimages.find_templates_using_image(self, image)

    # changes
    async def update_project(self, project_id, changes):
        self.calls.append(("update_project", project_id, changes))
        project = dict(await self.get_project(project_id))
        project.update({k: v for k, v in changes.items() if k != "zoom"})  # zoom "ignored"
        return project

    async def duplicate_project(self, project_id, name, reset_mac_addresses=False, options=None):
        self.calls.append(("duplicate_project", project_id, name, reset_mac_addresses, options))
        return {"project_id": "p-9", "name": name, "status": "closed"}

    async def export_project(self, project_id, dest, progress=None, **options):
        self.calls.append(("export_project", project_id, Path(dest), options))
        Path(dest).write_bytes(b"archive")
        if progress:
            progress(7, None)
        return 7

    async def import_project(self, source, name=None, progress=None):
        self.calls.append(("import_project", Path(source), name))
        return {"project_id": "p-7", "name": name or "From archive", "status": "closed"}

    async def open_project(self, project_id):
        self.calls.append(("open_project", project_id))
        return {"project_id": project_id, "name": "From archive", "status": "opened"}

    async def create_snapshot(self, project_id, name):
        self.calls.append(("create_snapshot", project_id, name))
        return {"snapshot_id": "s-2", "name": name, "created_at": 1765000100}

    async def delete_snapshot(self, project_id, snapshot_id):
        self.calls.append(("delete_snapshot", project_id, snapshot_id))

    async def restore_snapshot(self, project_id, snapshot_id):
        self.calls.append(("restore_snapshot", project_id, snapshot_id))
        return {"project_id": project_id, "status": "opened"}

    async def create_template(self, template):
        self.calls.append(("create_template", template))
        return {"template_id": "t-9", **template}

    async def duplicate_template(self, template_id, name=None):
        self.calls.append(("duplicate_template", template_id, name))
        return {"template_id": "t-8", "name": name, "template_type": "qemu"}

    async def delete_template(self, template_id, prune_images=False):
        self.calls.append(("delete_template", template_id, prune_images))

    async def upload_image(self, image_path, source, install_appliances=False, progress=None):
        self.calls.append(("upload_image", image_path, Path(source), install_appliances))
        return {"filename": Path(image_path).name, "image_size": 3}

    async def create_qemu_image(self, image_path, format, size, options=None):
        self.calls.append(("create_qemu_image", image_path, format, size, options))
        return {"filename": image_path}

    async def delete_image(self, image_path):
        self.calls.append(("delete_image", image_path))

    async def prune_images(self):
        self.calls.append(("prune_images",))
        used = {"vios.qcow2", "shared.qcow2"}
        self.images = [i for i in self.images if i["filename"] in used]


def changes(gns3: FakeGNS3) -> list[str]:
    return [call[0] for call in gns3.calls]


@pytest.fixture
def gns3() -> FakeGNS3:
    return FakeGNS3()


@pytest.fixture
def transfers(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv(local_files.TRANSFER_DIR_ENV, str(tmp_path / "transfers"))
    local_files.confine_to_transfer_dir(False)
    yield (tmp_path / "transfers").resolve()
    local_files.confine_to_transfer_dir(False)


# ---- local files --------------------------------------------------------------------------


def test_relative_paths_go_to_the_transfer_dir(transfers):
    assert resolve_local_path("a/b.gns3project") == transfers / "a" / "b.gns3project"
    assert resolve_local_path(None, "Lab.gns3project") == transfers / "Lab.gns3project"
    with pytest.raises(LocalPathError):
        resolve_local_path("")


def test_network_transports_stay_in_the_transfer_dir(transfers, tmp_path):
    outside = tmp_path / "elsewhere.qcow2"
    assert resolve_local_path(str(outside)) == outside.resolve()  # stdio: any path
    local_files.confine_to_transfer_dir()
    for path in (str(outside), "../escape.qcow2"):
        with pytest.raises(LocalPathError, match="outside the transfer directory"):
            resolve_local_path(path)
    assert resolve_local_path(str(transfers / "in.qcow2")) == transfers / "in.qcow2"


def test_safe_file_name():
    assert local_files.safe_file_name('Lab: v2/"a"?') == "Lab_ v2_a_"
    assert local_files.safe_file_name("...") == "project"


async def test_progress_is_throttled():
    sent: list[tuple[int, int | None]] = []

    class Ctx:
        async def report_progress(self, progress, total=None, message=None):
            sent.append((progress, total))

    reporter = ProgressReporter(Ctx(), "Uploading", interval=60)
    for done in (0, 1, 2, 10):  # 10 = total: the last one always goes out
        reporter(done, 10)
    await reporter.flush()
    assert sent == [(0, 10), (10, 10)]
    ProgressReporter(None, "x")(1, 2)  # no context: nothing to do


# ---- projects ----------------------------------------------------------------------------


async def test_resolve_project_by_name_or_current(gns3):
    assert (await resolve_project(gns3, "Other", "p-1"))[0]["project_id"] == "p-2"
    assert (await resolve_project(gns3, None, "p-1"))[0]["name"] == "Lab"
    project, error = await resolve_project(gns3, None, None)
    assert project is None and json.loads(error)["error_code"] == "PROJECT_NOT_FOUND"
    gns3.projects.append({"project_id": "p-3", "name": "Lab"})
    project, error = await resolve_project(gns3, "Lab", None)
    assert project is None and "p-3" in error


async def test_update_reports_unapplied_and_refuses_taken_name(gns3):
    result = json.loads(
        await update_project_impl(gns3, None, "p-1", {"auto_close": False, "zoom": 50})
    )
    assert result["changed"] == ["auto_close"]
    assert result["unapplied_properties"] == {"zoom": 50}

    error = json.loads(await update_project_impl(gns3, None, "p-1", None, new_name="Other"))
    assert error["error_code"] == "INVALID_PARAMETER"
    assert changes(gns3) == ["update_project"]


async def test_duplicate_needs_a_free_new_name(gns3):
    assert "new_name is required" in await duplicate_project_impl(gns3, "Lab", None, None)
    assert "already exists" in await duplicate_project_impl(gns3, "Lab", None, "Other")
    result = json.loads(
        await duplicate_project_impl(gns3, "Lab", None, "Lab v2", {"reset_mac_addresses": True})
    )
    assert result["project"]["name"] == "Lab v2"
    assert gns3.calls == [("duplicate_project", "p-1", "Lab v2", True, {})]


async def test_export_default_file_overwrite_and_options(gns3, transfers):
    result = json.loads(
        await export_project_impl(gns3, None, "p-1", None, {"include_snapshots": True})
    )
    assert result["file"] == str(transfers / "Lab.gns3project")
    assert result["size_bytes"] == 7
    assert gns3.calls[-1][3] == {"include_snapshots": True}

    error = json.loads(await export_project_impl(gns3, None, "p-1", None))
    assert "already exists" in error["error"]
    again = json.loads(await export_project_impl(gns3, None, "p-1", None, {"overwrite": True}))
    assert again["options"] == {}  # overwrite is ours, not sent to GNS3

    bad = json.loads(await export_project_impl(gns3, None, "p-1", None, {"images": True}))
    assert bad["error_code"] == "INVALID_PARAMETER"
    assert changes(gns3) == ["export_project", "export_project"]


async def test_import_opens_the_new_project(gns3, transfers):
    transfers.mkdir(parents=True)
    (transfers / "lab.gns3project").write_bytes(b"zip")
    result, project_id = await import_project_impl(gns3, "lab.gns3project", "Lab copy")
    assert project_id == "p-7"
    assert json.loads(result)["project"]["status"] == "opened"
    assert changes(gns3) == ["import_project", "open_project"]

    _, project_id = await import_project_impl(gns3, "lab.gns3project", "Other")
    assert project_id == ""  # name taken
    result, project_id = await import_project_impl(gns3, "missing.gns3project")
    assert project_id == "" and "is not a file" in result


# ---- snapshots ---------------------------------------------------------------------------


async def test_snapshot_delete_and_restore_are_dry_runs_by_default(gns3):
    lab = gns3.projects[0]
    for impl in (delete_snapshot_impl, restore_snapshot_impl):
        preview = json.loads(await impl(gns3, lab, "base", False))
        assert preview["dry_run"] is True and preview["snapshot"]["snapshot_id"] == "s-1"
    assert gns3.calls == []

    await restore_snapshot_impl(gns3, lab, "base", True)
    await delete_snapshot_impl(gns3, lab, "base", True)
    assert gns3.calls == [
        ("restore_snapshot", "p-1", "s-1"),
        ("delete_snapshot", "p-1", "s-1"),
    ]
    missing = json.loads(await restore_snapshot_impl(gns3, lab, "nope", True))
    assert missing["error_code"] == "SNAPSHOT_NOT_FOUND"


async def test_snapshot_names_stay_unique(gns3):
    lab = gns3.projects[0]
    assert "already exists" in await create_snapshot_impl(gns3, lab, "base")
    created = json.loads(await create_snapshot_impl(gns3, lab, "before-ospf"))
    assert created["snapshot"]["name"] == "before-ospf"


# ---- templates ---------------------------------------------------------------------------


async def test_template_names_stay_unique(gns3):
    taken = await create_template_impl(gns3, "IOSv", {"template_type": "qemu"})
    assert "already exists" in taken
    missing = json.loads(await create_template_impl(gns3, "New", {}))
    assert missing["error_code"] == "MISSING_PARAMETER"
    created = json.loads(await create_template_impl(gns3, "New", {"template_type": "vpcs"}))
    assert gns3.calls[-1] == (
        "create_template",
        {"template_type": "vpcs", "name": "New", "compute_id": "local"},
    )
    assert created["template"]["name"] == "New"

    copy = json.loads(await duplicate_template_impl(gns3, "IOSv", None))
    assert copy["template"]["name"] == "IOSv copy"
    assert gns3.calls[-1] == ("duplicate_template", "t-1", "IOSv copy")


async def test_template_delete_preview_names_the_images_prune_takes(gns3):
    preview = json.loads(await delete_template_impl(gns3, "IOSv", False, {"prune_images": True}))
    assert preview["dry_run"] is True
    assert preview["images_deleted"] == ["vios.qcow2"]
    assert preview["images_kept"] == ["shared.qcow2"]  # Other VM still uses it
    assert gns3.calls == []

    builtin = await delete_template_impl(gns3, "Switch", True)
    assert "built-in" in builtin
    await delete_template_impl(gns3, "IOSv", True, {"prune_images": True})
    assert gns3.calls == [("delete_template", "t-1", True)]


# ---- images ------------------------------------------------------------------------------


async def test_upload_refuses_an_image_already_there(gns3, transfers):
    transfers.mkdir(parents=True)
    (transfers / "vios.qcow2").write_bytes(b"abc")
    assert "already on the GNS3 server" in await upload_image_impl(gns3, "vios.qcow2")
    result = json.loads(
        await upload_image_impl(gns3, "vios.qcow2", "vendor/new.qcow2", {"install_appliances": 1})
    )
    assert result["size_bytes"] == 3
    assert gns3.calls == [("upload_image", "vendor/new.qcow2", transfers / "vios.qcow2", True)]


async def test_image_delete_refused_while_a_template_uses_it(gns3):
    used = json.loads(await delete_image_impl(gns3, "shared.qcow2", True))
    assert "IOSv" in used["details"] and "Other VM" in used["details"]
    preview = json.loads(await delete_image_impl(gns3, "empty8G.qcow2", False))
    assert preview["dry_run"] is True
    await delete_image_impl(gns3, "empty8G.qcow2", True)
    assert gns3.calls == [("delete_image", "vendor/empty8G.qcow2")]


async def test_prune_dry_run_then_report(gns3):
    preview = json.loads(await prune_images_impl(gns3, False))
    assert preview["images_deleted"] == ["empty8G.qcow2"] and preview["size_mib"] == 4.0
    assert "Nodes keep their own image settings" in preview["warning"]
    assert gns3.calls == []
    done = json.loads(await prune_images_impl(gns3, True))
    assert done["images_deleted"] == ["empty8G.qcow2"]


async def test_image_create_formats(gns3):
    await create_image_impl(gns3, "disk.vdi", 1024, {"format": "vdi"})
    assert gns3.calls[-1] == ("create_qemu_image", "disk.vdi", "vdi", 1024, None)
    calls = len(gns3.calls)
    vmdk = json.loads(await create_image_impl(gns3, "disk.vmdk", 1024, {"format": "vmdk"}))
    assert vmdk["error_code"] == "INVALID_PARAMETER" and "vdmk" in vmdk["error"]
    bad = json.loads(await create_image_impl(gns3, "disk.img", 1024, {"format": "vhdx"}))
    assert bad["error_code"] == "INVALID_PARAMETER"
    assert len(gns3.calls) == calls  # refused before asking GNS3
    assert "already exists" in await create_image_impl(gns3, "vios.qcow2", 10)


async def test_image_create_format_gns3_3_0_cannot_list(gns3, monkeypatch):
    async def unsupported(*args, **kwargs):
        raise GNS3UnsupportedError("qemu_image_formats", "3.0.6", "3.1")

    monkeypatch.setattr(gns3, "create_qemu_image", unsupported)
    result = json.loads(await create_image_impl(gns3, "disk.vpc", 1024, {"format": "vpc"}))
    assert result["error_code"] == "INVALID_PARAMETER"
    assert result["error"] == "GNS3 3.0.6 can create only qcow2 and qcow disks here"
    assert "3.1 takes vpc" in result["details"]


def test_api_path_keeps_subfolders():
    assert _api_path({"path": "/opt/gns3/images/QEMU/vendor/x.qcow2"}) == "vendor/x.qcow2"
    assert _api_path({"path": "/srv/other/x.qcow2", "filename": "x.qcow2"}) == "x.qcow2"
