import pytest
from fake_gns3 import FakeGNS3


@pytest.fixture
def fake() -> FakeGNS3:
    return FakeGNS3()
