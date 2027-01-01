"""FAM-09：TripoSR 许可状态/接受/历史契约。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from triposr_lite.app import create_app
from triposr_lite.licensing import LicenseStore


def _client(tmp_path):
    app = create_app(store_root=tmp_path / "meshes")
    app.state.license_store = LicenseStore(tmp_path / "licenses")
    return TestClient(app, base_url="http://127.0.0.1"), app


def test_license_status_requires_first_acceptance(tmp_path):
    client, app = _client(tmp_path)
    with client:
        status = client.get("/api/license/status").json()
        assert status["available"] is True
        assert status["product"]["id"] == "triposr-lite"
        assert status["needs_acceptance"] is True


def test_accept_and_history_are_queryable(tmp_path):
    client, app = _client(tmp_path)
    with client:
        accepted = client.post("/api/license/accept", json={"user": "tester"})
        assert accepted.status_code == 200
        assert accepted.json()["acceptance"]["user"] == "tester"

        status = client.get("/api/license/status").json()
        assert status["needs_acceptance"] is False
        assert status["latest"]["user"] == "tester"

        history = client.get("/api/license/history").json()
        assert len(history["history"]) == 1
