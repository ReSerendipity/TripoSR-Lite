"""Mesh records, the demo placeholder mesh, and OBJ / GLB export.

A demo mesh is always labelled as a placeholder. It is never presented as a
model result: the API carries `source: "demo"` and the export files embed the
same warning in their headers/names.
"""

from __future__ import annotations

import json
import struct
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import trimesh


DEMO_LABEL = "DEMO"
DEMO_NOTE = "程序生成的演示网格，不是 TripoSR 推理结果，也不代表任何真实输入。"
DEMO_NODE_NAME = "DEMO_NON_INFERENCE"
MODEL_NODE_NAME = "TRIPOSR_MESH"
MAX_PREVIEW_FACES = 20_000


class MeshExportError(Exception):
    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class MeshRecord:
    """Mesh metadata + optional in-memory geometry.

    ``mesh`` is a lazy property: after :class:`MeshStore` writes ``mesh.glb`` the
    heavy arrays are released and reloaded only for export or preview generation.
    """

    def __init__(
        self,
        id: str,
        mesh: trimesh.Trimesh | None = None,
        source: str = "model",
        label: str = "",
        note: str = "",
        created_at: str | None = None,
        job_id: str | None = None,
        path: Path | None = None,
        stats: dict | None = None,
    ):
        self.id = id
        self.source = source
        self.label = label
        self.note = note
        self.created_at = created_at or utc_now()
        self.job_id = job_id
        self.path = Path(path) if path is not None else None
        self._mesh = mesh
        self._stats = stats or (mesh_stats(mesh) if mesh is not None and len(mesh.vertices) else None)

    @property
    def mesh(self) -> trimesh.Trimesh:
        if self._mesh is None:
            if self.path is None:
                raise MeshExportError("MESH_EVICTED", "网格已释放且没有磁盘副本。")
            loaded = trimesh.load(str(self.path))
            if isinstance(loaded, trimesh.Scene):
                geometries = list(loaded.geometry.values())
                if not geometries:
                    raise MeshExportError("MESH_EVICTED", "磁盘网格为空，无法加载。")
                # 单几何直接返回，避免 Scene -> concatenate 丢掉 UV/material。
                loaded = geometries[0] if len(geometries) == 1 else trimesh.util.concatenate(geometries)
            self._mesh = loaded
        return self._mesh

    @mesh.setter
    def mesh(self, value: trimesh.Trimesh | None) -> None:
        self._mesh = value
        if value is not None:
            self._stats = mesh_stats(value)

    @property
    def stats(self) -> dict:
        if self._stats is None:
            self._stats = mesh_stats(self.mesh)
        return self._stats

    @property
    def is_demo(self) -> bool:
        return self.source == "demo"

    @property
    def node_name(self) -> str:
        return DEMO_NODE_NAME if self.is_demo else MODEL_NODE_NAME

    def release(self) -> None:
        """Drop the in-memory geometry, keeping stats and the GLB path."""
        if self._mesh is not None:
            self._stats = mesh_stats(self._mesh)
            self._mesh = None

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "label": self.label,
            "note": self.note,
            "demo": self.is_demo,
            "created_at": self.created_at,
            "job_id": self.job_id,
            "stats": self.stats,
        }


def build_demo_mesh() -> trimesh.Trimesh:
    """Deterministic placeholder: a lumpy icosphere with baked vertex colors."""
    base = trimesh.creation.icosphere(subdivisions=3, radius=1.0)
    directions = np.asarray(base.vertices, dtype=np.float64)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)

    x, y, z = directions[:, 0], directions[:, 1], directions[:, 2]
    radius = (
        0.46
        + 0.075 * np.sin(3.0 * x + 0.4) * np.cos(2.0 * y)
        + 0.045 * np.cos(4.0 * z + 0.9)
    )
    vertices = directions * radius[:, None]
    vertices[:, 1] += 0.04 * np.sin(2.0 * x)  # slight asymmetry so it reads as a placeholder

    z_min, z_max = vertices[:, 2].min(), vertices[:, 2].max()
    t = (vertices[:, 2] - z_min) / max(z_max - z_min, 1e-9)
    low = np.array([0.13, 0.62, 0.66])
    high = np.array([0.98, 0.62, 0.24])
    rgb = (low[None, :] * (1.0 - t[:, None]) + high[None, :] * t[:, None]) * 255.0
    colors = np.concatenate([rgb, np.full((len(vertices), 1), 255.0)], axis=1).astype(np.uint8)

    return trimesh.Trimesh(
        vertices=vertices,
        faces=np.asarray(base.faces, dtype=np.int64),
        vertex_colors=colors,
        process=False,
        metadata={"label": DEMO_LABEL, "note": DEMO_NOTE},
    )


def mesh_stats(mesh: trimesh.Trimesh) -> dict:
    bounds = np.asarray(mesh.bounds, dtype=np.float64)
    extents = np.asarray(mesh.extents, dtype=np.float64)
    stats = {
        "vertices": int(len(mesh.vertices)),
        "faces": int(len(mesh.faces)),
        "bounds": [[round(float(v), 6) for v in row] for row in bounds],
        "extents": [round(float(v), 6) for v in extents],
        "watertight": bool(mesh.is_watertight),
        "colors": str(getattr(mesh.visual, "kind", "none")),
    }
    if stats["watertight"]:
        stats["volume"] = round(float(mesh.volume), 6)
    return stats


def mesh_health(mesh: trimesh.Trimesh) -> dict:
    """Return advisory, JSON-safe checks without changing geometry or export policy."""
    vertices = np.asarray(mesh.vertices)
    faces = np.asarray(mesh.faces)
    vertex_count = int(len(vertices))
    face_count = int(len(faces))
    warnings: list[dict[str, str]] = []

    def warn(code: str, message: str) -> None:
        warnings.append({"code": code, "message": message})

    vertices_finite = bool(np.isfinite(vertices).all())
    if not vertices_finite:
        warn("NON_FINITE_VERTICES", "网格顶点包含 NaN 或无穷值。")

    face_indices_valid = bool(
        faces.ndim == 2
        and faces.shape[1] == 3
        and np.issubdtype(faces.dtype, np.integer)
        and np.all((faces >= 0) & (faces < vertex_count))
    )
    if not face_indices_valid:
        warn("INVALID_FACE_INDICES", "网格面的索引形状或范围无效。")

    if vertex_count == 0 or face_count == 0:
        warn("EMPTY_MESH", "网格没有顶点或面，无法形成可预览/导出的几何。")

    normals_available = False
    normals_finite = False
    try:
        if vertices.ndim != 2 or vertices.shape[1] != 3 or not face_indices_valid:
            raise ValueError("mesh geometry cannot be used to compute normals")
        points = np.asarray(vertices, dtype=np.float64)
        triangles = points[faces]
        # Keep this health check independent of trimesh's optional sparse dependency.
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            face_normals = np.cross(
                triangles[:, 1] - triangles[:, 0],
                triangles[:, 2] - triangles[:, 0],
            )
            normals = np.zeros((vertex_count, 3), dtype=np.float64)
            for corner in range(3):
                np.add.at(normals, faces[:, corner], face_normals)
            lengths = np.linalg.norm(normals, axis=1)
            np.divide(normals, lengths[:, None], out=normals, where=lengths[:, None] > 0)
        normals_available = True
        normals_finite = bool(np.isfinite(normals).all())
    except Exception:  # noqa: BLE001 - optional NumPy normal calculation becomes advisory
        warn("NORMALS_MISSING", "无法获得可用的顶点法线。")
    if normals_available and not normals_finite:
        warn("NORMALS_NON_FINITE", "顶点法线包含 NaN 或无穷值。")

    uv_present = False
    try:
        raw_uv = getattr(mesh.visual, "uv", None)
    except Exception:  # noqa: BLE001 - only this optional property read becomes advisory
        warn("UV_INVALID", "无法读取 UV 属性；缺少 UV 不会阻止现有 OBJ/GLB 导出。")
    else:
        if raw_uv is None:
            warn("UV_MISSING", "网格缺少 UV；缺少 UV 不会阻止现有 OBJ/GLB 导出。")
        else:
            uv_present = True
            try:
                uv = np.asarray(raw_uv)
                uv_valid = bool(
                    uv.shape == (vertex_count, 2)
                    and np.issubdtype(uv.dtype, np.number)
                    and np.isfinite(uv).all()
                )
            except (TypeError, ValueError):
                uv_valid = False
            if not uv_valid:
                warn("UV_INVALID", "UV 的形状或数值无效；UV 问题不会阻止现有 OBJ/GLB 导出。")

    ok = vertex_count > 0 and face_count > 0 and vertices_finite and face_indices_valid
    return {
        "vertices": vertex_count,
        "faces": face_count,
        "normals_available": normals_available,
        "normals_finite": normals_finite,
        "uv_present": uv_present,
        "watertight": bool(mesh.is_watertight),
        "volume_positive": bool(getattr(mesh, "is_volume", False)),
        "ok": ok,
        "warnings": warnings,
    }


def _fill_boundary_loops(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """不依赖 networkx 的简单边界环补洞；复杂非流形网格保持原样。"""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if faces.size == 0:
        return mesh
    raw_edges = np.concatenate(
        [faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=0
    )
    sorted_edges = np.sort(raw_edges, axis=1)
    unique, counts = np.unique(sorted_edges, axis=0, return_counts=True)
    boundary = [tuple(int(v) for v in edge) for edge, count in zip(unique, counts) if count == 1]
    if not boundary:
        return mesh
    adjacency: dict[int, list[int]] = {}
    for left, right in boundary:
        adjacency.setdefault(left, []).append(right)
        adjacency.setdefault(right, []).append(left)
    remaining = {tuple(sorted(edge)) for edge in boundary}
    loops: list[list[int]] = []
    while remaining:
        start_edge = next(iter(remaining))
        start, current = start_edge
        loop = [start]
        previous = None
        progressed = False
        while True:
            loop.append(current)
            candidates = [node for node in adjacency.get(current, []) if node != previous]
            if not candidates:
                break
            nxt = candidates[0]
            edge = tuple(sorted((current, nxt)))
            if edge in remaining:
                remaining.discard(edge)
                progressed = True
            previous, current = current, nxt
            if current == start:
                loop.append(current)
                break
            if len(loop) > len(boundary) + 2:
                break
        if not progressed:
            # 非流形/孤立边界：丢弃该起点，避免在无法闭合的边上死循环。
            remaining.discard(start_edge)
        if len(loop) >= 4 and loop[-1] == start and len(set(loop[:-1])) >= 3:
            loops.append(loop[:-1])
    if not loops:
        return mesh
    vertices = np.asarray(mesh.vertices, dtype=np.float64).tolist()
    new_faces = [list(map(int, face)) for face in faces]
    for loop in loops:
        points = np.asarray([vertices[index] for index in loop], dtype=np.float64)
        center = points.mean(axis=0)
        center_index = len(vertices)
        vertices.append(center.tolist())
        for left, right in zip(loop, loop[1:] + loop[:1]):
            new_faces.append([int(left), int(right), center_index])
    repaired = trimesh.Trimesh(
        vertices=np.asarray(vertices, dtype=np.float64),
        faces=np.asarray(new_faces, dtype=np.int64),
        process=False,
    )
    try:
        repaired.fix_normals()
    except Exception:  # noqa: BLE001 - keep geometric repair even if normals are unavailable
        pass
    return repaired


def repair_mesh(mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, dict]:
    """TRI-07：只做可验证的轻量修复，并返回修复前后健康对比。"""
    before_mesh = mesh.copy()
    before = mesh_health(before_mesh)
    repaired = mesh.copy()
    actions: list[str] = []
    try:
        repaired.merge_vertices()
        actions.append("merge_vertices")
    except Exception:  # noqa: BLE001 - optional cleanup
        pass
    try:
        repaired.remove_duplicate_faces()
        actions.append("remove_duplicate_faces")
    except Exception:  # noqa: BLE001 - optional cleanup
        pass
    try:
        repaired.remove_degenerate_faces()
        actions.append("remove_degenerate_faces")
    except Exception:  # noqa: BLE001 - optional cleanup
        pass
    try:
        repaired.remove_unreferenced_vertices()
        actions.append("remove_unreferenced_vertices")
    except Exception:  # noqa: BLE001 - optional cleanup
        pass
    try:
        repaired.fill_holes()
        actions.append("fill_holes")
    except Exception:  # noqa: BLE001 - networkx may be absent
        repaired = _fill_boundary_loops(repaired)
        actions.append("fill_boundary_loops")
    if not repaired.is_watertight:
        repaired = _fill_boundary_loops(repaired)
        if "fill_boundary_loops" not in actions:
            actions.append("fill_boundary_loops")
    try:
        repaired.fix_normals()
        actions.append("fix_normals")
    except Exception:  # noqa: BLE001 - optional cleanup
        pass
    after = mesh_health(repaired)
    return repaired, {
        "actions": actions,
        "before": before,
        "after": after,
        "changed": {
            "vertices": int(len(repaired.vertices) - len(before_mesh.vertices)),
            "faces": int(len(repaired.faces) - len(before_mesh.faces)),
            "watertight": bool(after["ok"] and repaired.is_watertight),
        },
    }


def print_check(
    mesh: trimesh.Trimesh,
    *,
    bed_mm: tuple[float, float, float] = (220.0, 220.0, 250.0),
    min_wall_mm: float = 0.8,
) -> dict:
    """TRI-07：3D 打印预检；壁厚是外廓下界提示，不冒充切片器的真实壁厚分析。"""
    health = mesh_health(mesh)
    extents = [float(v) for v in mesh.extents]
    largest = max(extents) or 1.0
    scale = min(1.0, min(bed_mm) / largest)
    checks = [
        {
            "code": "WATERTIGHT",
            "ok": bool(mesh.is_watertight),
            "message": "网格封闭，可切片。" if mesh.is_watertight else "网格有孔洞，切片前应修复。",
        },
        {
            "code": "POSITIVE_VOLUME",
            "ok": bool(getattr(mesh, "is_volume", False)),
            "message": "体积为正。" if getattr(mesh, "is_volume", False) else "体积非正或法线方向不一致。",
        },
        {
            "code": "MIN_EXTENT",
            "ok": min(extents) >= min_wall_mm,
            "message": f"最小外廓 {min(extents):.3f} mm；小于 {min_wall_mm:.2f} mm 可能无法稳定打印。",
        },
        {
            "code": "BED_FIT",
            "ok": scale >= 1.0,
            "message": (
                f"原始尺寸 {extents[0]:.1f}×{extents[1]:.1f}×{extents[2]:.1f} mm，可放入 "
                f"{bed_mm[0]:.0f}×{bed_mm[1]:.0f}×{bed_mm[2]:.0f} mm 热床。"
                if scale >= 1.0
                else f"超出热床，需按 {scale:.3f} 缩放后再切片。"
            ),
        },
    ]
    return {
        "ok": all(item["ok"] for item in checks),
        "checks": checks,
        "health": health,
        "dimensions_mm": [round(value, 3) for value in extents],
        "suggested_scale": round(scale, 4),
        "bed_mm": list(bed_mm),
        "min_wall_mm": min_wall_mm,
        "note": "壁厚为外廓下界提示；最终以切片器/打印机的实际路径为准。",
    }


def _vertex_normals_numpy(mesh: trimesh.Trimesh) -> np.ndarray:
    """Area-weighted vertex normals without scipy/trimesh sparse paths.

    Mirrors ``trimesh.Trimesh.vertex_normals`` semantics (angle-weighted by
    default in trimesh, but a simple sum of face normals is sufficient for OBJ
    export) while staying dependency-free and fast on large meshes.
    """
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    normals = np.zeros_like(vertices)
    if faces.size == 0:
        return normals
    triangles = vertices[faces]
    face_normals = np.cross(
        triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
    )
    for corner in range(3):
        np.add.at(normals, faces[:, corner], face_normals)
    lengths = np.linalg.norm(normals, axis=1)
    np.divide(normals, lengths[:, None], out=normals, where=lengths[:, None] > 0)
    return normals


def vertex_colors(mesh: trimesh.Trimesh) -> np.ndarray | None:
    try:
        kind = getattr(mesh.visual, "kind", None)
        if kind == "vertex":
            colors = np.asarray(mesh.visual.vertex_colors)
            if colors.ndim == 2 and colors.shape[0] == len(mesh.vertices) and colors.shape[1] >= 3:
                rgb = colors[:, :3].astype(np.float64)
                if rgb.max() > 1.0:
                    rgb = rgb / 255.0
                return rgb
    except Exception:  # noqa: BLE001 - colour metadata is optional
        return None
    return None


def mesh_texture_status(mesh: trimesh.Trimesh) -> dict:
    """TRI-03：明确 UV/贴图是否存在；没有就返回 false，不拿顶点色冒充贴图。"""
    uv = getattr(getattr(mesh, "visual", None), "uv", None)
    uv_present = uv is not None
    material = getattr(getattr(mesh, "visual", None), "material", None)
    image = getattr(material, "image", None) or getattr(material, "baseColorTexture", None)
    material_kind = str(getattr(getattr(mesh, "visual", None), "kind", "none"))
    return {
        "uv_present": bool(uv_present),
        "texture_present": image is not None,
        "material_kind": material_kind,
    }


def mesh_payload(record: MeshRecord) -> dict:
    mesh = record.mesh
    positions = np.asarray(mesh.vertices, dtype=np.float32).reshape(-1).round(6)
    indices = np.asarray(mesh.faces, dtype=np.int64).reshape(-1).astype(np.uint32)
    colors = vertex_colors(mesh)
    payload = record.as_dict()
    payload.update(
        {
            "positions": positions.tolist(),
            "indices": indices.tolist(),
            "colors": colors.reshape(-1).round(4).tolist() if colors is not None else [],
            "texture": mesh_texture_status(mesh),
            "health": mesh_health(mesh),
        }
    )
    return payload


def _simplify_for_preview(mesh: trimesh.Trimesh, ratio: float = 0.5, max_faces: int = MAX_PREVIEW_FACES) -> tuple[trimesh.Trimesh, str]:
    """Return a smaller mesh and the method actually used (never pretends full geometry)."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(faces) <= 1:
        return mesh, "none"
    target = max(1, min(int(len(faces) * ratio), max_faces))
    if target >= len(faces):
        return mesh, "none"
    try:
        simplified = mesh.simplify_quadric_decimation(face_count=target)
        if simplified is not None and len(simplified.faces) > 0:
            return simplified, "quadric"
    except Exception:  # noqa: BLE001 - optional open3d/quadric backend
        pass
    # Dependency-free fallback: keep every other triangle, then reindex vertices.
    subset = trimesh.Trimesh(
        vertices=np.asarray(mesh.vertices, dtype=np.float64).copy(),
        faces=faces[: target * 2 : 2][:target],
        process=False,
    )
    subset.remove_unreferenced_vertices()
    return subset, "face-subsample"


def mesh_preview_payload(record: MeshRecord, ratio: float = 0.5) -> dict:
    """TRI-02: JSON preview is capped at 50% / 20k faces, with explicit LOD metadata."""
    full = record.mesh
    preview, method = _simplify_for_preview(full, ratio=ratio)
    positions = np.asarray(preview.vertices, dtype=np.float32).reshape(-1).round(6)
    indices = np.asarray(preview.faces, dtype=np.int64).reshape(-1).astype(np.uint32)
    colors = vertex_colors(preview)
    payload = record.as_dict()
    payload.update(
        {
            "positions": positions.tolist(),
            "indices": indices.tolist(),
            "colors": colors.reshape(-1).round(4).tolist() if colors is not None else [],
            "texture": mesh_texture_status(preview),
            "health": mesh_health(preview),
            "lod": {
                "method": method,
                "requested_ratio": ratio,
                "source_vertices": int(len(full.vertices)),
                "source_faces": int(len(full.faces)),
                "preview_vertices": int(len(preview.vertices)),
                "preview_faces": int(len(preview.faces)),
                "max_faces": MAX_PREVIEW_FACES,
                "full_geometry_available": record.path is not None,
            },
        }
    )
    return payload


def _safe_name(record: MeshRecord) -> str:
    stem = "triposr_lite-demo" if record.is_demo else f"triposr_lite-{record.id}"
    return stem.replace(" ", "_")


def export_obj(record: MeshRecord, generated_at: str | None = None) -> bytes:
    mesh = record.mesh
    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise MeshExportError("EMPTY_MESH", "网格为空，无法导出 OBJ。")

    colors = vertex_colors(mesh)
    # ``trimesh.Trimesh.vertex_normals`` optionally relies on scipy's sparse
    # matrices and can become extremely slow (or raise when scipy is absent)
    # on large meshes. Compute area-weighted vertex normals with NumPy instead:
    # same result, no optional dependency, bounded cost.
    normals = _vertex_normals_numpy(mesh)
    timestamp = generated_at or utc_now()

    header = [
        "# TripoSR-Lite OBJ export",
        f"# generated_at: {timestamp}",
        f"# source: {record.source}",
        f"# label: {record.label}",
        f"# note: {record.note}",
        f"# vertices: {len(mesh.vertices)} faces: {len(mesh.faces)}",
        "# units: arbitrary (TripoSR canonical space, Y-up)",
        f"o {record.node_name}",
    ]
    lines = header

    for index, vertex in enumerate(np.asarray(mesh.vertices, dtype=np.float64)):
        if colors is not None:
            rgb = colors[index]
            lines.append(
                "v {:.6f} {:.6f} {:.6f} {:.4f} {:.4f} {:.4f}".format(
                    float(vertex[0]), float(vertex[1]), float(vertex[2]),
                    float(rgb[0]), float(rgb[1]), float(rgb[2]),
                )
            )
        else:
            lines.append(
                "v {:.6f} {:.6f} {:.6f}".format(float(vertex[0]), float(vertex[1]), float(vertex[2]))
            )

    for normal in normals:
        lines.append("vn {:.6f} {:.6f} {:.6f}".format(float(normal[0]), float(normal[1]), float(normal[2])))

    for face in np.asarray(mesh.faces, dtype=np.int64):
        a, b, c = int(face[0]) + 1, int(face[1]) + 1, int(face[2]) + 1
        lines.append(f"f {a}//{a} {b}//{b} {c}//{c}")

    return ("\n".join(lines) + "\n").encode("utf-8")


def export_glb(record: MeshRecord) -> bytes:
    mesh = record.mesh
    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise MeshExportError("EMPTY_MESH", "网格为空，无法导出 GLB。")

    texture = mesh_texture_status(mesh)
    colors = vertex_colors(mesh)
    if texture["texture_present"] and texture["uv_present"]:
        # 保留 UV + material，让 GLB 真正携带贴图；不把贴图降级成顶点色。
        geometry = trimesh.Trimesh(
            vertices=np.asarray(mesh.vertices, dtype=np.float64),
            faces=np.asarray(mesh.faces, dtype=np.int64),
            visual=mesh.visual,
            process=False,
        )
    else:
        geometry = trimesh.Trimesh(
            vertices=np.asarray(mesh.vertices, dtype=np.float64),
            faces=np.asarray(mesh.faces, dtype=np.int64),
            vertex_colors=(colors * 255.0).astype(np.uint8) if colors is not None else None,
            process=False,
        )
    scene = trimesh.Scene()
    scene.add_geometry(geometry, node_name=record.node_name, geom_name=record.node_name)

    try:
        data = scene.export(file_type="glb")
    except Exception as exc:  # noqa: BLE001 - surface the exporter failure honestly
        raise MeshExportError("GLB_EXPORT_FAILED", f"GLB 导出失败：{exc}") from exc
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not data or data[:4] != b"glTF":
        raise MeshExportError("GLB_EXPORT_FAILED", "GLB 导出结果缺少 glTF 文件头。", {"bytes": len(data or b"")})
    return bytes(data)


def inspect_glb(data: bytes) -> dict:
    """Parse the GLB container; used by tests and the export self-check."""
    if len(data) < 20 or data[:4] != b"glTF":
        raise MeshExportError("GLB_INVALID", "缺少 glTF magic。")
    version, declared = struct.unpack("<II", data[4:12])
    if version != 2:
        raise MeshExportError("GLB_INVALID", f"GLB 版本应为 2，实际 {version}。")
    if declared != len(data):
        raise MeshExportError(
            "GLB_INVALID",
            f"GLB 声明长度 {declared} 与实测 {len(data)} 不一致。",
        )

    json_length, json_type = struct.unpack("<II", data[12:20])
    if json_type != 0x4E4F534A:
        raise MeshExportError("GLB_INVALID", "首个 chunk 不是 JSON。")
    document = json.loads(data[20 : 20 + json_length].decode("utf-8"))

    offset = 20 + json_length
    bin_chunk = None
    if offset + 8 <= len(data):
        bin_length, bin_type = struct.unpack("<II", data[offset : offset + 8])
        if bin_type == 0x004E4942:
            bin_chunk = data[offset + 8 : offset + 8 + bin_length]

    node_names = [node.get("name") for node in document.get("nodes", [])]
    mesh_names = [mesh.get("name") for mesh in document.get("meshes", [])]
    return {
        "version": version,
        "length": declared,
        "asset": document.get("asset", {}),
        "node_names": node_names,
        "mesh_names": mesh_names,
        "has_bin_chunk": bin_chunk is not None,
        "mesh_count": len(document.get("meshes", [])),
        "accessor_count": len(document.get("accessors", [])),
        "image_count": len(document.get("images", [])),
        "texture_count": len(document.get("textures", [])),
    }


def load_obj_vertices(data: bytes) -> int:
    """Count `v` lines in an OBJ payload (test helper, no external deps)."""
    text = data.decode("utf-8")
    return sum(1 for line in text.splitlines() if line.startswith("v "))
