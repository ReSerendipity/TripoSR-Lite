"""TRI-01/02：mesh.glb 落盘、重启恢复与 50% LOD 预览。"""

from __future__ import annotations

import time
from pathlib import Path

from triposr_lite.adapter import InferenceResult, ProbeResult
from triposr_lite.imaging import ImageInfo
from triposr_lite.jobs import JobManager, JobStatus
from triposr_lite.meshes import (
    DEMO_NOTE,
    MeshRecord,
    build_demo_mesh,
    export_glb,
    export_obj,
    inspect_glb,
    load_obj_vertices,
    mesh_preview_payload,
)
from triposr_lite.store import MeshStore


class ReadyAdapter:
    def probe(self) -> ProbeResult:
        return ProbeResult(state="READY", details={"weights_dir": "fake"})


def _demo() -> MeshRecord:
    return MeshRecord(id="demo", mesh=build_demo_mesh(), source="demo", label="DEMO", note=DEMO_NOTE)


def _image() -> ImageInfo:
    return ImageInfo(
        filename="test.png",
        declared_mime="image/png",
        width=256,
        height=256,
        format="PNG",
        mode="RGB",
        size_bytes=100,
        has_alpha=False,
    )


def test_mesh_is_written_to_glb_and_reloads_after_restart(tmp_path: Path):
    root = tmp_path / "meshes"
    store = MeshStore(root)
    record = MeshRecord(id="job-abc", mesh=build_demo_mesh(), source="model", label="TripoSR", note="n", job_id="abc")
    store.put(record)
    assert record.path is not None and record.path.is_file()
    assert record.path.name == "mesh.glb"
    assert record._mesh is None, "落盘后必须释放内存网格"
    assert record.stats["vertices"] == 642

    revived = MeshStore(root)
    loaded = revived.get("job-abc")
    assert loaded is not None and loaded.path is not None
    assert loaded._mesh is None
    data = export_glb(loaded)
    info = inspect_glb(data)
    assert info["version"] == 2 and info["mesh_count"] == 1
    assert load_obj_vertices(export_obj(loaded)) == 642


def test_preview_payload_is_half_lod_and_export_stays_full(tmp_path: Path):
    root = tmp_path / "meshes"
    store = MeshStore(root)
    mesh = build_demo_mesh()
    record = MeshRecord(id="job-lod", mesh=mesh, source="model", label="TripoSR", note="n", job_id="lod")
    store.put(record)
    payload = mesh_preview_payload(record)
    lod = payload["lod"]
    assert lod["method"] in {"quadric", "face-subsample"}
    assert lod["preview_faces"] <= max(1, lod["source_faces"] // 2)
    assert len(payload["indices"]) == 3 * lod["preview_faces"]
    assert load_obj_vertices(export_obj(record)) == len(mesh.vertices), "导出必须是完整几何"


def test_done_job_restores_from_disk_for_export(tmp_path: Path):
    root = tmp_path / "meshes"
    store = MeshStore(root)

    def generator(**kwargs):
        return InferenceResult(mesh=build_demo_mesh(), device="cpu", timings={}, mc_resolution=256)

    demo = _demo()
    store.put(demo)
    manager = JobManager(ReadyAdapter(), store, demo, timeout_s=5, generator=generator)
    job = manager.submit(_image(), b"fake")
    deadline = time.time() + 5
    while time.time() < deadline and not job.status.terminal:
        time.sleep(0.02)
    assert job.status == JobStatus.DONE
    assert (root / f"job-{job.id}" / "mesh.glb").is_file()

    revived_store = MeshStore(root)
    revived_manager = JobManager(ReadyAdapter(), revived_store, _demo(), timeout_s=5)
    restored = revived_manager.get(job.id)
    assert restored is not None and restored.status == JobStatus.DONE
    assert restored.mesh_id == f"job-{job.id}"
    assert export_glb(revived_store.get(restored.mesh_id)).startswith(b"glTF")
