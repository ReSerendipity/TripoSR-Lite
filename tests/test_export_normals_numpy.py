"""Contract tests: OBJ export must not depend on scipy / trimesh sparse paths.

Regression for the CLI end-to-end hang: ``export_obj`` used to read
``mesh.vertex_normals``, which on large meshes triggers trimesh's optional
scipy sparse path (slow fallback, or ModuleNotFoundError when scipy is absent).
The export path now uses a NumPy-only implementation.
"""

from __future__ import annotations

import numpy as np
import pytest
import trimesh

from triposr_lite.meshes import MeshRecord, _vertex_normals_numpy, export_obj


def _triangle_mesh() -> trimesh.Trimesh:
    return trimesh.Trimesh(
        vertices=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]),
        faces=np.array([[0, 1, 2]]),
        process=False,
    )


def test_vertex_normals_numpy_matches_trimesh_on_small_mesh() -> None:
    mesh = _triangle_mesh()
    expected = np.asarray(mesh.vertex_normals, dtype=np.float64)
    actual = _vertex_normals_numpy(mesh)
    assert actual.shape == expected.shape == (3, 3)
    np.testing.assert_allclose(actual, expected, atol=1e-6)


def test_vertex_normals_numpy_empty_mesh() -> None:
    mesh = trimesh.Trimesh(vertices=np.zeros((0, 3)), faces=np.zeros((0, 3)), process=False)
    assert _vertex_normals_numpy(mesh).shape == (0, 3)


def test_export_obj_uses_numpy_normals_without_scipy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even if trimesh's vertex_normals raises, OBJ export must succeed."""
    mesh = _triangle_mesh()

    def _boom(_self: trimesh.Trimesh) -> np.ndarray:  # pragma: no cover - guard
        raise ModuleNotFoundError("No module named 'scipy'")

    monkeypatch.setattr(trimesh.Trimesh, "vertex_normals", property(_boom))
    record = MeshRecord(id="t1", mesh=mesh, source="demo", label="t", note="t")
    data = export_obj(record).decode("utf-8")
    assert "vn " in data
    assert data.count("\nvn ") == 3
