"""GM-115 calls: request shapes, streamed uploads and downloads"""

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import GNS3AmbiguousNameError, GNS3Client, GNS3NotFoundError, transfer

P = "/v3/projects/p-1"


def recorder(fake: FakeGNS3, method: str, path: str, status: int = 200, body: Any = None) -> None:
    """Answer `body` (or {} / 204) and keep the request in fake.requests (the fake does that)"""
    fake.routes[(method, path)] = (
        status,
        body if body is not None else ({} if status != 204 else None),
    )


def sent(fake: FakeGNS3) -> httpx.Request:
    return fake.requests[-1]


def sent_json(fake: FakeGNS3) -> Any:
    return json.loads(sent(fake).content)


class TestShapes:
    """Each wrapper calls the route GNS3 3.0.6 documents, with the body and query it expects"""

    async def test_projects(self, fake: FakeGNS3) -> None:
        recorder(fake, "GET", P, body={"project_id": "p-1"})
        recorder(fake, "PUT", P, body={"name": "new"})
        recorder(fake, "POST", "/v3/projects/load", 201, {"project_id": "p-2"})
        recorder(fake, "POST", f"{P}/duplicate", 201, {"project_id": "p-3"})
        recorder(fake, "GET", "/v3/pools", body=[])
        async with fake.client() as gns3:
            assert (await gns3.get_project("p-1"))["project_id"] == "p-1"

            await gns3.update_project("p-1", {"name": "new", "auto_close": False})
            put = [r for r in fake.requests if r.method == "PUT"][-1]
            assert json.loads(put.content) == {"name": "new", "auto_close": False}
            assert sent(fake).url.path == "/v3/pools"  # a rename renews the pool record (3.0)

            await gns3.load_project("/opt/gns3/projects/x/x.gns3")
            assert sent_json(fake) == {"path": "/opt/gns3/projects/x/x.gns3"}

            await gns3.duplicate_project(
                "p-1", "copy", reset_mac_addresses=True, options={"auto_open": True}
            )
            assert sent_json(fake) == {
                "name": "copy",
                "reset_mac_addresses": True,
                "auto_open": True,
            }

    async def test_one_node_one_link(self, fake: FakeGNS3) -> None:
        recorder(fake, "GET", f"{P}/nodes/n-1", body={"node_id": "n-1"})
        recorder(fake, "GET", f"{P}/links/l-1", body={"link_id": "l-1"})
        async with fake.client() as gns3:
            assert (await gns3.get_node("p-1", "n-1"))["node_id"] == "n-1"
            assert (await gns3.get_link("p-1", "l-1"))["link_id"] == "l-1"

    async def test_snapshots(self, fake: FakeGNS3) -> None:
        recorder(fake, "POST", f"{P}/snapshots", 201, {"snapshot_id": "s-1", "name": "before"})
        recorder(fake, "DELETE", f"{P}/snapshots/s-1", 204)
        recorder(fake, "POST", f"{P}/snapshots/s-1/restore", 201, {"project_id": "p-1"})
        recorder(fake, "GET", f"{P}/snapshots", body=[{"name": "a"}, {"name": "b"}, {"name": "b"}])
        async with fake.client() as gns3:
            assert (await gns3.create_snapshot("p-1", "before"))["snapshot_id"] == "s-1"
            assert sent_json(fake) == {"name": "before"}
            await gns3.delete_snapshot("p-1", "s-1")
            assert (await gns3.restore_snapshot("p-1", "s-1"))["project_id"] == "p-1"

            assert await gns3.find_snapshot("p-1", "a") == {"name": "a"}
            assert await gns3.find_snapshot("p-1", "c") is None
            with pytest.raises(GNS3AmbiguousNameError):
                await gns3.find_snapshot("p-1", "b")

    async def test_templates(self, fake: FakeGNS3) -> None:
        recorder(fake, "POST", "/v3/templates", 201, {"template_id": "t-1"})
        recorder(fake, "PUT", "/v3/templates/t-1", body={"template_id": "t-1"})
        recorder(fake, "DELETE", "/v3/templates/t-1", 204)
        recorder(fake, "POST", "/v3/templates/t-1/duplicate", 201, {"template_id": "t-2"})
        async with fake.client() as gns3:
            template = {"name": "R", "template_type": "vpcs", "compute_id": "local"}
            assert (await gns3.create_template(template))["template_id"] == "t-1"
            assert sent_json(fake) == template
            await gns3.update_template("t-1", {"name": "R2"})
            assert sent_json(fake) == {"name": "R2"}
            await gns3.delete_template("t-1", prune_images=True)
            assert sent(fake).url.params["prune_images"] == "true"
            assert (await gns3.duplicate_template("t-1"))["template_id"] == "t-2"

    async def test_images(self, fake: FakeGNS3) -> None:
        recorder(fake, "GET", "/v3/images", body=[{"filename": "a.qcow2"}])
        recorder(fake, "GET", "/v3/images/vendor/my disk.qcow2", body={"filename": "my disk.qcow2"})
        recorder(fake, "DELETE", "/v3/images/vendor/my disk.qcow2", 204)
        recorder(fake, "POST", "/v3/images/qemu/blank.qcow2", 201, {"filename": "blank.qcow2"})
        recorder(fake, "DELETE", "/v3/images/prune", 204)
        recorder(fake, "POST", "/v3/images/install", 204)
        async with fake.client() as gns3:
            await gns3.get_images("qemu")
            assert sent(fake).url.params["image_type"] == "qemu"
            await gns3.get_images()
            assert "image_type" not in sent(fake).url.params

            # a folder stays a path; other characters are quoted
            await gns3.get_image("vendor/my disk.qcow2")
            assert sent(fake).url.raw_path == b"/v3/images/vendor/my%20disk.qcow2"
            await gns3.delete_image("vendor/my disk.qcow2")

            await gns3.create_qemu_image("blank.qcow2", "qcow2", 1024, {"preallocation": "off"})
            assert sent_json(fake) == {"format": "qcow2", "size": 1024, "preallocation": "off"}
            await gns3.prune_images()
            await gns3.install_images()


def _echo_upload(fake: FakeGNS3, path: str, status: int = 201) -> list[bytes]:
    """Route that keeps every body it receives and answers with its size"""
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(
            status, json={"size": len(request.content), "query": dict(request.url.params)}
        )

    fake.routes[("POST", path)] = handler
    return bodies


class TestUploads:
    async def test_file_is_sent_in_chunks_with_progress(
        self, fake: FakeGNS3, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        image = tmp_path / "disk.qcow2"
        image.write_bytes(b"0123456789")
        bodies = _echo_upload(fake, "/v3/images/upload/disk.qcow2")
        calls: list[tuple[int, int | None]] = []
        chunks: list[bytes] = []
        real_iter = transfer.iter_source

        async def spy(source: Any, progress: Any = None, chunk_size: int = 4) -> Any:
            async for chunk in real_iter(source, progress, chunk_size):
                chunks.append(chunk)
                yield chunk

        monkeypatch.setattr(transfer, "iter_source", spy)
        async with fake.client() as gns3:
            answer = await gns3.upload_image(
                "disk.qcow2",
                image,
                install_appliances=True,
                progress=lambda d, t: calls.append((d, t)),
            )

        assert bodies == [b"0123456789"]
        assert chunks == [b"0123", b"4567", b"89"]  # never the whole file at once
        assert calls == [(0, 10), (4, 10), (8, 10), (10, 10)]
        assert answer["query"] == {"install_appliances": "true"}
        assert sent(fake).headers["Content-Type"] == "application/octet-stream"

    async def test_body_is_sent_again_after_a_401(self, fake: FakeGNS3, tmp_path: Path) -> None:
        archive = tmp_path / "lab.gns3project"
        archive.write_bytes(b"PK-archive")
        bodies = _echo_upload(fake, f"{P}/import")
        async with fake.client() as gns3:
            await gns3.get_version()  # no login yet
            await gns3.login()
            fake.expire_tokens()
            project = await gns3.import_project(archive, project_id="p-1", name="copy")

        assert bodies == [b"PK-archive"]  # the 401 answer came before the route; one full body
        assert project["query"] == {"name": "copy"}
        assert fake.logins == 2
        auth_retry = [r for r in fake.requests if r.url.path == f"{P}/import"]
        assert [len(r.content) for r in auth_retry] == [10, 10]  # sent whole both times

    async def test_import_makes_a_new_project_id(
        self, fake: FakeGNS3, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        new_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
        monkeypatch.setattr(uuid, "uuid4", lambda: new_id)
        _echo_upload(fake, f"/v3/projects/{new_id}/import")
        async with fake.client() as gns3:
            project = await gns3.import_project(b"archive-bytes")
        assert project == {"size": 13, "query": {}}


class TestDownloads:
    async def test_export_streams_to_the_file(self, fake: FakeGNS3, tmp_path: Path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert dict(request.url.params) == {
                "include_snapshots": "false",
                "include_images": "true",
                "reset_mac_addresses": "false",
                "keep_compute_ids": "false",
                "compression": "zip",
                "compression_level": "6",
            }
            # streamed without a size, like GNS3's StreamingResponse
            return httpx.Response(200, stream=httpx.ByteStream(b"zip-bytes" * 3))

        fake.routes[("GET", f"{P}/export")] = handler
        dest = tmp_path / "lab.gns3project"
        calls: list[tuple[int, int | None]] = []
        async with fake.client() as gns3:
            size = await gns3.export_project(
                "p-1",
                dest,
                include_images=True,
                compression="zip",
                compression_level=6,
                progress=lambda d, t: calls.append((d, t)),
            )
        assert size == 27 and dest.read_bytes() == b"zip-bytes" * 3
        assert calls[0] == (0, None) and calls[-1] == (27, None)
        assert not (tmp_path / "lab.gns3project.part").exists()

    async def test_failed_download_leaves_no_file(self, fake: FakeGNS3, tmp_path: Path) -> None:
        dest = tmp_path / "missing.bin"
        async with fake.client() as gns3:
            with pytest.raises(GNS3NotFoundError):
                await gns3.download_project_file("p-1", "nope/file.bin", dest)
        assert list(tmp_path.iterdir()) == []

    async def test_project_file_with_known_size(self, fake: FakeGNS3, tmp_path: Path) -> None:
        fake.routes[("GET", f"{P}/files/project-files/qemu/n1/hda.qcow2")] = lambda r: (
            httpx.Response(200, content=b"q" * 5)
        )
        calls: list[tuple[int, int | None]] = []
        async with fake.client() as gns3:
            size = await gns3.download_project_file(
                "p-1",
                "project-files/qemu/n1/hda.qcow2",
                tmp_path / "hda.qcow2",
                progress=lambda d, t: calls.append((d, t)),
            )
        assert size == 5 and calls[-1] == (5, 5)


def test_sync_client_has_the_transfer_calls(fake: FakeGNS3, tmp_path: Path) -> None:
    fake.routes[("GET", f"{P}/export")] = lambda r: httpx.Response(200, content=b"archive")
    _echo_upload(fake, f"{P}/import")
    with GNS3Client(
        "gns3.test", 80, "admin", fake.password, transport=httpx.MockTransport(fake.handler)
    ) as gns3:
        assert gns3.export_project("p-1", tmp_path / "a.zip") == 7
        assert gns3.import_project(tmp_path / "a.zip", project_id="p-1") == {"size": 7, "query": {}}
