"""/metrics and /api/metrics accept the token as X-Metrics-Token or Authorization: Bearer (Prometheus)."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["EVAL_DB"] = str(Path(tempfile.mkdtemp()) / "traces.db")

import pytest                                                    # noqa: E402
from fastapi.testclient import TestClient                        # noqa: E402

TOKEN = "unit-test-token-123"


@pytest.fixture(scope="module")
def client():
    from evals.offline import load_backend
    load_backend("mock")
    import app as app_module
    return TestClient(app_module.app)


@pytest.mark.parametrize("path", ["/metrics", "/api/metrics"])
def test_token_required_and_accepted_both_ways(client, monkeypatch, path):
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-Metrics-Token": "wrong"}).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get(path, headers={"X-Metrics-Token": TOKEN}).status_code == 200
    assert client.get(path, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


@pytest.mark.parametrize("path", ["/metrics", "/api/metrics"])
def test_open_when_token_unset(client, monkeypatch, path):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert client.get(path).status_code == 200


def test_non_bearer_scheme_is_rejected(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    assert client.get("/metrics", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401
