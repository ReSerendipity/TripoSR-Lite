"""TRI-03：UV/贴图状态必须显式暴露，不能用顶点色冒充贴图。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from triposr_lite.meshes import (
    DEMO_NOTE,
    MeshRecord,
    build_demo_mesh,
    export_glb,
    inspect_glb,
    mesh_texture_status,
)
from triposr_lite.store import MeshStore


def test_texture_status_and_glb_image_are_explicit(tmp_path: Path):
    from trimesh.visual import TextureVisuals

    mesh = build_demo_mesh()
    uv = np.zeros((len(mesh.vertices), 2), dtype=np.float64)
    mesh.visual = TextureVisuals(uv=uv, image=Image.new("RGB", (4, 4), (255, 0, 0)))
    status = mesh_texture_status(mesh)
    assert status == {
        "uv_present": True,
        "texture_present": True,
        "material_kind": "texture",
    }

    store = MeshStore(tmp_path / "meshes")
    record = MeshRecord(id="job-texture", mesh=mesh, source="model", label="TripoSR", note=DEMO_NOTE)
    store.put(record)
    info = inspect_glb(export_glb(record))
    assert info["image_count"] >= 1
    assert info["texture_count"] >= 1


def test_vertex_color_mesh_is_not_reported_as_textured():
    mesh = build_demo_mesh()
    status = mesh_texture_status(mesh)
    assert status["uv_present"] is False
    assert status["texture_present"] is False
