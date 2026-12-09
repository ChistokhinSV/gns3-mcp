"""GM-116 part 1: link filters, suspend, capture, node and whole-project actions"""

import asyncio
import json
import struct
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import (
    GNS3APIError,
    GNS3Client,
    GNS3ConflictError,
    GNS3Error,
    GNS3LinkError,
    GNS3UnsupportedError,
    capture,
)
from gns3v3.links import check_link_filters, normalize_link_filters

P = "/v3/projects/p-1"
L = f"{P}/links/l-1"
N = f"{P}/nodes/n-1"

# GET .../available_filters as GNS3 3.0.6 answers it for a VPCS link (descriptions left out)
AVAILABLE = [
    {
        "type": "frequency_drop",
        "parameters": [{"name": "Frequency", "minimum": -1, "maximum": 32767, "type": "int"}],
    },
    {
        "type": "packet_loss",
        "parameters": [
            {"name": "Chance", "minimum": 0, "maximum": 100, "type": "int", "unit": "%"}
        ],
    },
    {
        "type": "delay",
        "parameters": [
            {"name": "Latency", "minimum": 0, "maximum": 32767, "unit": "ms", "type": "int"},
            {"name": "Jitter (-/+)", "minimum": 0, "maximum": 32767, "unit": "ms", "type": "int"},
        ],
    },
    {
        "type": "corrupt",
        "parameters": [
            {"name": "Chance", "minimum": 0, "maximum": 100, "unit": "%", "type": "int"}
        ],
    },
    {"type": "bpf", "parameters": [{"name": "Filters", "type": "text"}]},
]


def answer(fake: FakeGNS3, method: str, path: str, status: int = 200, body: Any = None) -> None:
    fake.routes[(method, path)] = (status, body if body is not None or status == 204 else {})


def last(fake: FakeGNS3) -> httpx.Request:
    return fake.requests[-1]


def last_json(fake: FakeGNS3) -> Any:
    return json.loads(last(fake).content)


def read_timeout(request: httpx.Request) -> Any:
    return request.extensions["timeout"]["read"]


class TestProjectAndNodeActions:
    async def test_project_status_and_lock(self, fake: FakeGNS3) -> None:
        answer(
            fake, "GET", f"{P}/stats", body={"nodes": 2, "links": 1, "drawings": 0, "snapshots": 0}
        )
        answer(fake, "GET", f"{P}/locked", body=False)
        answer(fake, "POST", f"{P}/lock", 204)
        answer(fake, "POST", f"{P}/unlock", 204)
        async with fake.client() as gns3:
            assert (await gns3.get_project_stats("p-1"))["nodes"] == 2
            assert await gns3.is_project_locked("p-1") is False
            await gns3.lock_project("p-1")
            await gns3.unlock_project("p-1")
            assert last(fake).url.path == f"{P}/unlock"

    @pytest.mark.parametrize("action", ["start", "stop", "suspend", "reload"])
    async def test_all_nodes(self, fake: FakeGNS3, action: str) -> None:
        answer(fake, "POST", f"{P}/nodes/{action}", 204)
        async with fake.client() as gns3:
            await getattr(gns3, f"{action}_all_nodes")("p-1")
            assert read_timeout(last(fake)) == 600.0  # GNS3 answers when every node is done
            await getattr(gns3, f"{action}_all_nodes")("p-1", timeout=None)
            assert read_timeout(last(fake)) is None

    async def test_consoles(self, fake: FakeGNS3) -> None:
        answer(fake, "POST", f"{P}/nodes/console/reset", 204)
        answer(fake, "POST", f"{N}/console/reset", 204)
        async with fake.client() as gns3:
            await gns3.reset_all_consoles("p-1")
            await gns3.reset_node_console("p-1", "n-1")
            assert last(fake).url.path == f"{N}/console/reset"

    async def test_duplicate_node_renames_the_copy(self, fake: FakeGNS3) -> None:
        answer(fake, "POST", f"{N}/duplicate", 201, {"node_id": "n-2", "name": "PC2"})
        answer(fake, "PUT", f"{P}/nodes/n-2", body={"node_id": "n-2", "name": "probe"})
        async with fake.client() as gns3:
            copy = await gns3.duplicate_node("p-1", "n-1", 100, -50)
            assert copy["name"] == "PC2"
            assert last_json(fake) == {"x": 100, "y": -50, "z": 0}
            assert len(fake.requests) == 2  # login + duplicate: no rename asked

            copy = await gns3.duplicate_node("p-1", "n-1", 100, -50, name="probe")
            assert copy["name"] == "probe"
            assert last_json(fake) == {"name": "probe"}

    async def test_isolate_and_links(self) -> None:
        fake = FakeGNS3(version="3.1.0")
        answer(fake, "POST", f"{N}/isolate", 204)
        answer(fake, "POST", f"{N}/unisolate", 204)
        answer(fake, "GET", f"{N}/links", body=[{"link_id": "l-1"}])
        async with fake.client() as gns3:
            await gns3.isolate_node("p-1", "n-1")
            links = await gns3.unisolate_node("p-1", "n-1")  # 3.1: GNS3's own unisolate
            assert [x["link_id"] for x in links] == ["l-1"]
            assert fake.requests[-2].url.path == f"{N}/unisolate"

    async def test_unisolate_on_gns3_3_0_recreates_links_without_filters(
        self, fake: FakeGNS3
    ) -> None:
        """GNS3 3.0 resumes by sending the link's filters; an empty set never arrives"""
        ends = [{"node_id": "n-1", "adapter_number": 0, "port_number": 0}]
        plain = {"link_id": "l-1", "suspend": True, "filters": {}, "nodes": ends}
        filtered = {"link_id": "l-3", "suspend": True, "filters": {"delay": [5]}, "nodes": ends}
        running = {"link_id": "l-4", "suspend": False, "filters": {}, "nodes": ends}
        answer(fake, "GET", f"{N}/links", body=[plain, filtered, running])
        answer(fake, "GET", L, body=plain)
        answer(fake, "GET", f"{P}/links/l-3", body=filtered)
        answer(fake, "DELETE", L, 204)
        answer(fake, "POST", f"{P}/links", 201, {"link_id": "l-2"})
        answer(fake, "PUT", f"{P}/links/l-3", body={"link_id": "l-3", "suspend": False})
        async with fake.client() as gns3:
            await gns3.unisolate_node("p-1", "n-1")
        calls = [(r.method, r.url.path) for r in fake.requests if "/links" in r.url.path]
        assert calls == [
            ("GET", f"{N}/links"),
            ("GET", L),
            ("DELETE", L),
            ("POST", f"{P}/links"),  # created again, not suspended
            ("GET", f"{P}/links/l-3"),
            ("PUT", f"{P}/links/l-3"),  # has filters: GNS3's resume works
            ("GET", f"{N}/links"),
        ]
        create = next(r for r in fake.requests if r.method == "POST" and r.url.path == f"{P}/links")
        assert json.loads(create.content) == {"nodes": ends}

    async def test_node_disk_images(self, fake: FakeGNS3) -> None:
        disk = f"{N}/qemu/disk_image/data disk.qcow2"  # the fake sees the decoded path
        for method in ("POST", "PUT", "DELETE"):
            answer(fake, method, disk, 204)
        async with fake.client() as gns3:
            await gns3.create_node_disk_image(
                "p-1", "n-1", "data disk.qcow2", "qcow2", 1024, {"preallocation": "metadata"}
            )
            assert last_json(fake) == {"format": "qcow2", "size": 1024, "preallocation": "metadata"}
            assert last(fake).url.raw_path.endswith(b"/data%20disk.qcow2")
            await gns3.extend_node_disk_image("p-1", "n-1", "data disk.qcow2", 512)
            assert last_json(fake) == {"extend": 512}
            await gns3.delete_node_disk_image("p-1", "n-1", "data disk.qcow2")
            assert last(fake).method == "DELETE"

    async def test_idlepc(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", f"{N}/dynamips/idlepc_proposals", body=["0x60606f80", "0x6060a8ac"])
        answer(fake, "GET", f"{N}/dynamips/auto_idlepc", body={"idlepc": "0x60606f80"})
        async with fake.client() as gns3:
            assert await gns3.get_idlepc_proposals("p-1", "n-1") == ["0x60606f80", "0x6060a8ac"]
            assert read_timeout(last(fake)) == 300.0
            assert await gns3.get_auto_idlepc("p-1", "n-1") == "0x60606f80"


class TestLinkFilters:
    def test_normalize_like_gns3(self) -> None:
        # GNS3 keeps text as text ("100" stays "100"; check_link_filters converts it)
        assert normalize_link_filters(
            {"delay": ["100", 5.0], "bpf": " icmp\n", "packet_loss": [0], "corrupt": []}
        ) == {"delay": ["100", 5], "bpf": ["icmp"]}

    def test_check_types_values_and_off(self) -> None:
        wanted = check_link_filters(
            {"delay": [100], "packet_loss": "5", "bpf": ["  tcp port 22 "], "corrupt": 0},
            AVAILABLE,
        )
        # delay without jitter is fine; "5" becomes 5; corrupt 0 = off, left out
        assert wanted == {"delay": [100], "packet_loss": [5], "bpf": ["tcp port 22"]}
        assert check_link_filters({}, []) == {}
        assert check_link_filters({"delay": [0, 0]}, []) == {}  # off: nothing to support

    @pytest.mark.parametrize(
        ("filters", "reason", "text"),
        [
            ({"jitter": [5]}, GNS3LinkError.UNKNOWN_FILTER, "Available: bpf, corrupt"),
            ({"delay": [1, 2, 3]}, GNS3LinkError.BAD_FILTER_VALUE, "takes 2 value(s)"),
            ({"packet_loss": [101]}, GNS3LinkError.BAD_FILTER_VALUE, "0..100 %, got 101"),
            ({"delay": ["fast"]}, GNS3LinkError.BAD_FILTER_VALUE, "whole number"),
            ({"delay": [True]}, GNS3LinkError.BAD_FILTER_VALUE, "whole number"),
            ({"delay": [1.5]}, GNS3LinkError.BAD_FILTER_VALUE, "whole number"),
            ({"bpf": [5]}, GNS3LinkError.BAD_FILTER_VALUE, "must be text"),
        ],
    )
    def test_check_refuses(self, filters: dict[str, Any], reason: str, text: str) -> None:
        with pytest.raises(GNS3LinkError) as raised:
            check_link_filters(filters, AVAILABLE, "l-1")
        assert raised.value.reason == reason
        assert text in str(raised.value)
        assert raised.value.link_id == "l-1"
        assert raised.value.identifier == next(iter(filters))
        assert "delay" in raised.value.available_names

    def test_link_that_cannot_filter(self) -> None:
        with pytest.raises(GNS3LinkError) as raised:
            check_link_filters({"delay": [100]}, [], "l-1")
        assert raised.value.reason == GNS3LinkError.FILTERS_NOT_SUPPORTED

    async def test_set_link_filters(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", f"{L}/available_filters", body=AVAILABLE)
        answer(fake, "PUT", L, body={"link_id": "l-1", "filters": {"delay": [100, 10]}})
        async with fake.client() as gns3:
            link = await gns3.set_link_filters("p-1", "l-1", {"delay": ["100", 10], "corrupt": 0})
            assert link["filters"] == {"delay": [100, 10]}
            assert last_json(fake) == {"filters": {"delay": [100, 10]}}
            assert fake.requests[-2].url.path == f"{L}/available_filters"

            with pytest.raises(GNS3LinkError):
                await gns3.set_link_filters("p-1", "l-1", {"packet_loss": [500]})
            assert last(fake).method == "GET"  # refused before the PUT

    async def test_clear_recreates_the_link_on_gns3_3_0(self, fake: FakeGNS3) -> None:
        """3.0 computes ignore an empty set and a link reset breaks the controller's state"""
        ends = [
            {"node_id": "n-1", "adapter_number": 0, "port_number": 0, "label": {"text": "e0"}},
            {"node_id": "n-2", "adapter_number": 1, "port_number": 0, "label": {"text": "e1"}},
        ]
        link = {
            "link_id": "l-1",
            "nodes": [{**end, "port_name": "x"} for end in ends],
            "filters": {"bpf": ["icmp"]},
            "suspend": True,
            "link_style": {"color": "#ff0000"},
            "capturing": True,
        }
        answer(fake, "GET", L, body=link)
        answer(fake, "POST", f"{L}/capture/stop", 204)
        answer(fake, "DELETE", L, 204)
        answer(fake, "POST", f"{P}/links", 201, {"link_id": "l-2", "filters": {}})
        async with fake.client() as gns3:
            new = await gns3.set_link_filters("p-1", "l-1", {}, check=False)
        assert new["link_id"] == "l-2"
        calls = [
            (r.method, r.url.path) for r in fake.requests if r.url.path.startswith(f"{P}/links")
        ]
        assert calls == [
            ("GET", L),
            ("POST", f"{L}/capture/stop"),
            ("DELETE", L),
            ("POST", f"{P}/links"),
        ]
        assert last_json(fake) == {
            "nodes": ends,
            "suspend": True,
            "link_style": {"color": "#ff0000"},
        }

    @pytest.mark.parametrize(("version", "filters"), [("3.0.6", {}), ("3.1.0", {"delay": [10]})])
    async def test_clear_in_place(self, version: str, filters: dict[str, Any]) -> None:
        fake = FakeGNS3(version=version)
        answer(fake, "GET", L, body={"link_id": "l-1", "filters": filters})
        answer(fake, "PUT", L, body={"link_id": "l-1", "filters": {}})
        async with fake.client() as gns3:
            link = await gns3.set_link_filters("p-1", "l-1", {"delay": [0]}, check=False)
        assert link["filters"] == {}
        assert [r.method for r in fake.requests if r.url.path.startswith(L)] == ["GET", "PUT"]

    async def test_suspend_reset_iface(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", L, body={"link_id": "l-1", "suspend": True, "filters": {"delay": [5]}})
        answer(fake, "PUT", L, body={"link_id": "l-1"})
        answer(fake, "POST", f"{L}/reset", body={"link_id": "l-1"})
        answer(fake, "GET", f"{L}/iface", body={"type": "ethernet", "interface": "eth0"})
        async with fake.client() as gns3:
            await gns3.suspend_link("p-1", "l-1")
            assert last_json(fake) == {"suspend": True}
            await gns3.resume_link("p-1", "l-1")
            assert last_json(fake) == {"suspend": False}
            await gns3.update_link("p-1", "l-1", {"link_style": {"color": "#ff0000"}})
            assert last_json(fake) == {"link_style": {"color": "#ff0000"}}
            assert (await gns3.reset_link("p-1", "l-1"))["link_id"] == "l-1"
            assert (await gns3.get_link_iface("p-1", "l-1"))["interface"] == "eth0"


class TestQemuImageCreate:
    """POST /images/qemu: GNS3 3.0 lists only qcow and vmdk headers, and races its watcher"""

    async def test_formats_gns3_3_0_cannot_list_are_refused_before_sending(
        self, fake: FakeGNS3
    ) -> None:
        async with fake.client() as gns3:
            for fmt in ("vpc", "vdi", "raw"):
                with pytest.raises(GNS3UnsupportedError):
                    await gns3.create_qemu_image(f"blank.{fmt}", fmt, 8)
            with pytest.raises(GNS3Error, match="vdmk"):
                await gns3.create_qemu_image("blank.vmdk", "vmdk", 8)
        assert not [r for r in fake.requests if r.url.path.startswith("/v3/images")]

    async def test_gns3_3_1_takes_them(self) -> None:
        fake = FakeGNS3(version="3.1.0")
        answer(fake, "POST", "/v3/images/qemu/blank.vdi", 201, {"filename": "blank.vdi"})
        async with fake.client() as gns3:
            assert (await gns3.create_qemu_image("blank.vdi", "vdi", 8))["filename"] == "blank.vdi"

    async def test_500_for_an_image_gns3_created_reads_it_back(self, fake: FakeGNS3) -> None:
        answer(fake, "POST", "/v3/images/qemu/blank.qcow", 500, {"message": "Database error"})
        answer(fake, "GET", "/v3/images/blank.qcow", body={"filename": "blank.qcow"})
        async with fake.client() as gns3:
            assert (await gns3.create_qemu_image("blank.qcow", "qcow", 8))[
                "filename"
            ] == "blank.qcow"

    async def test_500_without_an_image_is_raised(self, fake: FakeGNS3) -> None:
        answer(fake, "POST", "/v3/images/qemu/blank.qcow2", 500, {"message": "boom"})
        answer(fake, "GET", "/v3/images/blank.qcow2", 404, {"message": "not found"})
        async with fake.client() as gns3:
            with pytest.raises(GNS3APIError) as caught:
                await gns3.create_qemu_image("blank.qcow2", "qcow2", 8)
        assert caught.value.status_code == 500


def pcap_header() -> bytes:
    return struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)


def packet(payload: bytes, ts: int = 1) -> bytes:
    return struct.pack("<IIII", ts, 0, len(payload), len(payload)) + payload


def stream_route(chunks: list[bytes], then_wait: float | None = None, every: float = 0) -> Any:
    """A capture stream: the chunks, then (then_wait) silence instead of the end"""

    async def body() -> AsyncIterator[bytes]:
        for chunk in chunks:
            if every:
                await asyncio.sleep(every)
            yield chunk
        if then_wait is not None:
            await asyncio.sleep(then_wait)

    return lambda request: httpx.Response(200, content=body())


class TestCapture:
    async def test_start_stop(self, fake: FakeGNS3) -> None:
        answer(fake, "POST", f"{L}/capture/start", 201, {"capturing": True})
        answer(fake, "POST", f"{L}/capture/stop", 204)
        async with fake.client() as gns3:
            await gns3.start_capture("p-1", "l-1")
            assert last_json(fake) == {"data_link_type": "DLT_EN10MB"}
            await gns3.start_capture("p-1", "l-1", "r1-sw1.pcap", "DLT_C_HDLC")
            assert last_json(fake) == {
                "data_link_type": "DLT_C_HDLC",
                "capture_file_name": "r1-sw1.pcap",
            }
            await gns3.stop_capture("p-1", "l-1")

    def test_cutter_splits_at_packets(self) -> None:
        data = pcap_header() + packet(b"a" * 60) + packet(b"b" * 70) + packet(b"c" * 10)[:20]
        cutter = capture.PcapCutter()
        pieces = [piece for i in range(0, len(data), 7) for piece in cutter.feed(data[i : i + 7])]
        assert pieces == [pcap_header(), packet(b"a" * 60), packet(b"b" * 70)]
        assert cutter.packets == 2
        assert cutter.pending == 20

    def test_cutter_passes_other_formats_on(self) -> None:
        cutter = capture.PcapCutter()
        assert cutter.feed(b"\x0a\x0d") == []  # not enough to tell
        assert cutter.feed(b"\x0d\x0arest") == [b"\x0a\x0d\x0d\x0arest"]  # pcapng
        assert cutter.raw
        assert cutter.feed(b"more") == [b"more"]

    async def test_saves_whole_packets_until_the_capture_stops(
        self, fake: FakeGNS3, tmp_path: Path
    ) -> None:
        data = pcap_header() + packet(b"x" * 100) + packet(b"y" * 40)[:30]
        fake.routes[("GET", f"{L}/capture/stream")] = stream_route([data[:50], data[50:]])
        async with fake.client() as gns3:
            saved = await gns3.download_capture("p-1", "l-1", tmp_path / "c.pcap")
        assert saved.ended == capture.CAPTURE_STOPPED
        assert saved.packets == 1
        assert (tmp_path / "c.pcap").read_bytes() == pcap_header() + packet(b"x" * 100)
        assert saved.bytes == 24 + 116
        assert not (tmp_path / "c.pcap.part").exists()

    async def test_idle_ends_when_caught_up(self, fake: FakeGNS3, tmp_path: Path) -> None:
        chunks = [pcap_header() + packet(b"a" * 10)]
        fake.routes[("GET", f"{L}/capture/stream")] = stream_route(chunks, then_wait=30)
        async with fake.client() as gns3:
            saved = await gns3.download_capture("p-1", "l-1", tmp_path / "c.pcap", idle=0.2)
        assert (saved.ended, saved.packets) == (capture.IDLE, 1)

    async def test_duration(self, fake: FakeGNS3, tmp_path: Path) -> None:
        chunks = [pcap_header()] + [packet(b"p" * 20)] * 200
        fake.routes[("GET", f"{L}/capture/stream")] = stream_route(chunks, every=0.02)
        async with fake.client() as gns3:
            saved = await gns3.download_capture(
                "p-1", "l-1", tmp_path / "c.pcap", duration=0.3, idle=5
            )
        assert saved.ended == capture.DURATION
        assert 0 < (saved.packets or 0) < 200
        assert saved.bytes == 24 + 36 * (saved.packets or 0)

    async def test_max_bytes_never_cuts_a_packet(self, fake: FakeGNS3, tmp_path: Path) -> None:
        chunks = [pcap_header() + packet(b"a" * 50) * 5]
        fake.routes[("GET", f"{L}/capture/stream")] = stream_route(chunks, then_wait=30)
        async with fake.client() as gns3:
            saved = await gns3.download_capture(
                "p-1", "l-1", tmp_path / "c.pcap", max_bytes=24 + 66 * 2 + 10
            )
        assert (saved.ended, saved.packets, saved.bytes) == (capture.MAX_BYTES, 2, 24 + 66 * 2)

    async def test_not_capturing(self, fake: FakeGNS3, tmp_path: Path) -> None:
        answer(
            fake,
            "GET",
            f"{L}/capture/stream",
            409,
            {"message": "This link has no active packet capture"},
        )
        async with fake.client() as gns3:
            with pytest.raises(GNS3ConflictError, match="no active packet capture"):
                await gns3.download_capture("p-1", "l-1", tmp_path / "c.pcap")
        assert list(tmp_path.iterdir()) == []


def test_blocking_client_has_the_new_methods() -> None:
    for name in (
        "download_capture",
        "set_link_filters",
        "recreate_link",
        "resume_link",
        "unisolate_node",
        "start_all_nodes",
        "duplicate_node",
        "is_project_locked",
        "create_node_disk_image",
    ):
        assert callable(getattr(GNS3Client, name))
