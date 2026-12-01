"""DEMO mesh + OBJ/GLB export structure and round-trips."""

import io
import json
import struct

import numpy as np
import pytest
import trimesh

from triposr_lite.meshes import (
    DEMO_NODE_NAME,
    MeshExportError,
    MeshRecord,
    build_demo_mesh,
    export_glb,
    export_obj,
    inspect_glb,
    mesh_health,
    mesh_payload,
    mesh_stats,
)


def _record(source: str = "demo", mesh=None) -> MeshRecord:
    return MeshRecord(
        id="demo" if source == "demo" else "job-test",
        mesh=mesh if mesh is not None else build_demo_mesh(),
        source=source,
        label="DEMO" if source == "demo" else "TripoSR",
        note="demo note" if source == "demo" else "上游 TripoSR 真实推理输出（本机执行）。",
    )


def test_demo_mesh_is_deterministic():
    first = build_demo_mesh()
    second = build_demo_mesh()
    assert len(first.vertices) == 642
    assert len(first.faces) == 1280
    assert np.allclose(first.vertices, second.vertices)
    assert first.vertex_normals.shape == first.vertices.shape
    assert first.visual.kind == "vertex"


def test_demo_mesh_health_is_json_safe_and_warns_only_about_uv():
    health = mesh_health(build_demo_mesh())

    assert health["vertices"] == 642
    assert health["faces"] == 1280
    assert health["normals_available"] is True
    assert health["normals_finite"] is True
    assert health["uv_present"] is False
    assert health["ok"] is True  # Missing UV is advisory, not a structural error.
    assert [warning["code"] for warning in health["warnings"]] == ["UV_MISSING"]
    json.dumps(health)


def test_mesh_health_accepts_valid_uv():
    mesh = trimesh.Trimesh(
        vertices=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        faces=[[0, 1, 2]],
        process=False,
    )
    mesh.visual = trimesh.visual.TextureVisuals(
        uv=np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]], dtype=np.float32),
    )

    health = mesh_health(mesh)

    assert health["uv_present"] is True
    assert health["ok"] is True
    assert "UV_MISSING" not in {warning["code"] for warning in health["warnings"]}
    assert "UV_INVALID" not in {warning["code"] for warning in health["warnings"]}


def test_mesh_health_flags_non_finite_vertices_as_structural_error():
    mesh = trimesh.Trimesh(
        vertices=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [np.nan, 1.0, 0.0]],
        faces=[[0, 1, 2]],
        process=False,
    )

    health = mesh_health(mesh)

    assert health["ok"] is False
    assert "NON_FINITE_VERTICES" in {warning["code"] for warning in health["warnings"]}


def test_mesh_health_flags_empty_mesh_and_invalid_face_indices():
    empty_health = mesh_health(trimesh.Trimesh())
    assert empty_health["ok"] is False
    assert "EMPTY_MESH" in {warning["code"] for warning in empty_health["warnings"]}

    mesh = trimesh.Trimesh(
        vertices=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        faces=[[0, 1, 2]],
        process=False,
    )
    mesh.faces = np.array([[0, 1, 3]])
    invalid_health = mesh_health(mesh)
    assert invalid_health["ok"] is False
    assert "INVALID_FACE_INDICES" in {warning["code"] for warning in invalid_health["warnings"]}


def test_mesh_health_flags_invalid_uv_without_rejecting_mesh():
    mesh = trimesh.Trimesh(
        vertices=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        faces=[[0, 1, 2]],
        process=False,
    )
    mesh.visual = trimesh.visual.TextureVisuals(uv=np.zeros((2, 2), dtype=np.float32))

    health = mesh_health(mesh)

    assert health["uv_present"] is True
    assert health["ok"] is True
    assert "UV_INVALID" in {warning["code"] for warning in health["warnings"]}


def test_mesh_health_turns_optional_attribute_failures_into_warnings(monkeypatch):
    mesh = trimesh.Trimesh(
        vertices=[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        faces=[[0, 1, 2]],
        process=False,
    )
    mesh.visual = trimesh.visual.TextureVisuals(uv=np.zeros((3, 2), dtype=np.float32))

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("optional attribute unavailable")

    monkeypatch.setattr(np, "cross", unavailable)
    monkeypatch.setattr(trimesh.visual.TextureVisuals, "uv", property(unavailable))

    health = mesh_health(mesh)

    assert health["normals_available"] is False
    assert health["uv_present"] is False
    assert health["ok"] is True
    codes = {warning["code"] for warning in health["warnings"]}
    assert {"NORMALS_MISSING", "UV_INVALID"} <= codes


def test_payload_flags_demo_and_matches_buffers():
    record = _record()
    payload = mesh_payload(record)
    stats = mesh_stats(record.mesh)

    assert payload["demo"] is True
    assert payload["label"] == "DEMO"
    assert payload["source"] == "demo"
    assert payload["stats"]["vertices"] == 642
    assert payload["stats"]["faces"] == 1280
    assert len(payload["positions"]) == 3 * 642
    assert len(payload["indices"]) == 3 * 1280
    assert len(payload["colors"]) == 3 * 642
    assert all(0.0 <= value <= 1.0 for value in payload["colors"])
    assert stats["watertight"] is True
    assert payload["health"] == mesh_health(record.mesh)


def test_obj_export_has_headers_and_valid_indices():
    record = _record()
    data = export_obj(record, generated_at="2026-11-24T00:00:00+00:00")
    text = data.decode("utf-8")
    lines = text.splitlines()

    assert lines[0] == "# TripoSR-Lite OBJ export"
    assert "# source: demo" in text
    assert "# note: demo note" in text
    assert "# vertices: 642 faces: 1280" in text
    assert f"o {DEMO_NODE_NAME}" in text
    assert "NOT" in text or "demo" in text.lower()

    vertex_lines = [line for line in lines if line.startswith("v ")]
    normal_lines = [line for line in lines if line.startswith("vn ")]
    face_lines = [line for line in lines if line.startswith("f ")]
    assert len(vertex_lines) == 642
    assert len(normal_lines) == 642
    assert len(face_lines) == 1280

    for line in vertex_lines:
        parts = line.split()
        assert len(parts) == 7  # v + xyz + rgb
        assert all(0.0 <= float(value) <= 1.0 for value in parts[4:])

    for line in face_lines:
        parts = line.split()[1:]
        assert len(parts) == 3
        for token in parts:
            index = int(token.split("//")[0])
            assert 1 <= index <= 642
            assert token.split("//")[1] == token.split("//")[0]


def test_obj_round_trips_through_trimesh():
    data = export_obj(_record())
    loaded = trimesh.load(io.BytesIO(data), file_type="obj", process=False)
    assert isinstance(loaded, trimesh.Trimesh)
    assert len(loaded.vertices) == 642
    assert len(loaded.faces) == 1280


def test_glb_container_and_json_chunk_are_valid():
    data = export_glb(_record())
    info = inspect_glb(data)

    assert data[:4] == b"glTF"
    assert info["version"] == 2
    assert info["length"] == len(data)
    assert info["has_bin_chunk"] is True
    assert info["mesh_count"] == 1
    assert DEMO_NODE_NAME in info["node_names"]
    assert DEMO_NODE_NAME in info["mesh_names"]
    assert info["asset"]["version"] == "2.0"


def test_glb_round_trips_and_keeps_vertex_colours():
    data = export_glb(_record())
    scene = trimesh.load(io.BytesIO(data), file_type="glb")
    assert len(scene.geometry) == 1
    geometry = next(iter(scene.geometry.values()))
    assert len(geometry.vertices) == 642
    assert len(geometry.faces) == 1280
    assert geometry.visual.kind == "vertex"


def test_model_record_gets_non_demo_node_name():
    record = _record(source="model")
    data = export_glb(record)
    assert "TRIPOSR_MESH" in inspect_glb(data)["node_names"]
    assert inspect_glb(data)["node_names"] != [DEMO_NODE_NAME]


def test_model_obj_export_marks_source_model_and_no_demo():
    data = export_obj(_record(source="model"))
    text = data.decode("utf-8")

    assert text.splitlines()[0] == "# TripoSR-Lite OBJ export"
    assert "# source: model" in text
    assert "# label: TripoSR" in text
    assert "DEMO" not in text.upper()
    assert "o TRIPOSR_MESH" in text
    assert "# vertices: 642 faces: 1280" in text


def test_empty_mesh_export_is_rejected():
    empty = trimesh.Trimesh()
    with pytest.raises(MeshExportError) as obj_exc:
        export_obj(MeshRecord(id="x", mesh=empty, source="model", label="x", note="x"))
    assert obj_exc.value.code == "EMPTY_MESH"

    with pytest.raises(MeshExportError) as glb_exc:
        export_glb(MeshRecord(id="x", mesh=empty, source="model", label="x", note="x"))
    assert glb_exc.value.code == "EMPTY_MESH"


def test_inspect_glb_rejects_bad_magic():
    with pytest.raises(MeshExportError) as exc:
        inspect_glb(b"not-a-glb-file-at-all")
    assert exc.value.code == "GLB_INVALID"

    broken = bytearray(export_glb(_record()))
    struct.pack_into("<I", broken, 8, len(broken) + 4)
    with pytest.raises(MeshExportError) as exc:
        inspect_glb(bytes(broken))
    assert "声明长度" in exc.value.message
