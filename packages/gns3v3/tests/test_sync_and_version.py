import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import GNS3Client, GNS3NotFoundError, ServerVersion


def sync_client(fake: FakeGNS3) -> GNS3Client:
    return GNS3Client(
        "gns3.test", 80, "admin", fake.password, transport=httpx.MockTransport(fake.handler)
    )


def test_sync_client_runs_calls_and_keeps_errors(fake: FakeGNS3):
    fake.routes[("GET", "/v3/projects")] = (200, [{"name": "lab"}])
    with sync_client(fake) as gns3:
        assert gns3.get_projects() == [{"name": "lab"}]
        fake.expire_tokens()
        assert gns3.get_projects() == [{"name": "lab"}]  # re-login works on the private loop
        with pytest.raises(GNS3NotFoundError):
            gns3.get_nodes("missing")
        assert gns3.token == "token-2"
    gns3.close()  # second close is harmless


async def test_sync_client_refuses_to_block_a_running_loop(fake: FakeGNS3):
    gns3 = sync_client(fake)
    with pytest.raises(RuntimeError, match="use AsyncGNS3Client"):
        gns3.get_projects()
    gns3._loop.close()


@pytest.mark.parametrize(
    ("text", "release", "pre"),
    [
        ("3.0.6", (3, 0, 6), ""),
        ("3.1.0a8", (3, 1, 0), "a8"),
        ("v3.1", (3, 1, 0), ""),
        ("3.0.6.dev1", (3, 0, 6), ".dev1"),
    ],
)
def test_server_version_parse(text, release, pre):
    version = ServerVersion.parse(text)
    assert (version.release, version.pre, str(version)) == (release, pre, text)


def test_server_version_compare_counts_prerelease_as_release():
    assert ServerVersion.parse("3.1.0a8").at_least(3, 1)
    assert not ServerVersion.parse("3.0.6").at_least(3, 1)
    with pytest.raises(ValueError):
        ServerVersion.parse("unknown")
