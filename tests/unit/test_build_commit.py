"""The running build names itself: version and commit on /health.

After a deploy nothing told which build was running. The image build now passes the
commit as BUILD_COMMIT, and the health endpoint returns it with the version, so a deploy
check can compare the running commit with the one that was requested.
"""

import pytest

from src.core.config import load_settings
from src.core.version import get_build_commit, get_version


@pytest.fixture
def build_commit(monkeypatch, request):
    """The settings as a process sees them with BUILD_COMMIT set to the param, or unset for None."""
    if request.param is None:
        monkeypatch.delenv("BUILD_COMMIT", raising=False)
    else:
        monkeypatch.setenv("BUILD_COMMIT", request.param)
    load_settings()
    return request.param


@pytest.mark.parametrize(
    "build_commit, expected",
    [("a19aa5250", "a19aa5250"), (None, "unknown"), ("", "unknown")],
    indirect=["build_commit"],
)
def test_the_build_commit_is_the_one_the_image_build_set(build_commit, expected):
    assert get_build_commit() == expected


@pytest.mark.parametrize("build_commit", ["a19aa5250"], indirect=True)
def test_health_names_the_version_and_the_commit(build_commit):
    from starlette.testclient import TestClient

    from src.app import app

    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "mcp",
        "version": get_version(),
        "commit": "a19aa5250",
    }
