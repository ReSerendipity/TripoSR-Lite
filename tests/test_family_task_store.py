from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from triposr_lite.app import create_app
from triposr_lite.jobs import Job, JobManager, JobStatus
from triposr_lite.meshes import utc_now


def test_manager_mirrors_tasks_for_pagination(tmp_path):
    mesh_root = tmp_path / "meshes"
    mesh_root.mkdir()
    store = SimpleNamespace(root=mesh_root, records=lambda: [])
    manager = JobManager(adapter=None, store=store, demo_record=None)
    job = Job(
        id="tri-1",
        status=JobStatus.DONE,
        image={},
        created_at=utc_now(),
        updated_at=utc_now(),
        message="done",
        stage="done",
        progress=1.0,
    )
    manager._jobs[job.id] = job
    manager._mirror(job)
    page = manager.list_page(limit=1)
    assert page["total"] == 1
    assert page["items"][0]["task_id"] == "tri-1"
    assert page["items"][0]["status"] == "done"


def test_tasks_endpoint_contract(tmp_path):
    client = TestClient(create_app(store_root=tmp_path / "meshes", timeout_s=5))
    response = client.get("/api/tasks?offset=0&limit=1")
    assert response.status_code == 200
    payload = response.json()
    assert {"items", "total", "offset", "limit"} <= set(payload)

