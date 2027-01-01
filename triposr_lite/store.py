"""Mesh store: in-memory index with an optional on-disk ``mesh.glb`` + meta.

TRI-01：任务完成后只保留路径与统计，重数组由 GLB 懒加载；进程重启后可再次
预览/导出。``root=None`` 时退化为纯内存（单测用）。
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

from .meshes import MeshRecord, export_glb


class MeshStore:
    def __init__(self, root: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._items: dict[str, MeshRecord] = {}
        self.root = Path(root) if root is not None else None
        if self.root is not None:
            self.root.mkdir(parents=True, exist_ok=True)
            self._restore()

    # ------------------------------------------------------------------ disk
    def _mesh_path(self, mesh_id: str) -> Path:
        assert self.root is not None
        return self.root / mesh_id / "mesh.glb"

    def _meta_path(self, mesh_id: str) -> Path:
        assert self.root is not None
        return self.root / mesh_id / "meta.json"

    def _restore(self) -> None:
        if self.root is None:
            return
        for meta_path in sorted(self.root.glob("*/meta.json")):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                mesh_id = str(meta["id"])
                glb = meta_path.parent / "mesh.glb"
                if not glb.is_file():
                    continue
                record = MeshRecord(
                    id=mesh_id,
                    mesh=None,
                    source=str(meta.get("source") or "model"),
                    label=str(meta.get("label") or ""),
                    note=str(meta.get("note") or ""),
                    created_at=meta.get("created_at"),
                    job_id=meta.get("job_id"),
                    path=glb,
                    stats=meta.get("stats"),
                )
                self._items[mesh_id] = record
            except (OSError, ValueError, TypeError, KeyError):
                continue

    def _persist(self, record: MeshRecord) -> None:
        if self.root is None or record._mesh is None:  # noqa: SLF001 - disk store owns persistence
            return
        directory = self.root / record.id
        directory.mkdir(parents=True, exist_ok=True)
        glb = directory / "mesh.glb"
        data = export_glb(record)
        tmp = directory / f".mesh.{uuid.uuid4().hex}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, glb)
        record.path = glb
        record.release()
        meta = record.as_dict()
        meta["bytes"] = glb.stat().st_size
        meta["glb"] = "mesh.glb"
        meta_tmp = directory / f".meta.{uuid.uuid4().hex}.tmp"
        meta_tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(meta_tmp, directory / "meta.json")

    # ------------------------------------------------------------------ API
    def put(self, record: MeshRecord) -> MeshRecord:
        if self.root is not None and not record.is_demo:
            self._persist(record)
        with self._lock:
            self._items[record.id] = record
        return record

    def get(self, mesh_id: str) -> MeshRecord | None:
        with self._lock:
            record = self._items.get(mesh_id)
            if record is not None:
                return record
            if self.root is None:
                return None
            meta_path = self._meta_path(mesh_id)
            glb = self._mesh_path(mesh_id)
            if not meta_path.is_file() or not glb.is_file():
                return None
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            record = MeshRecord(
                id=mesh_id,
                mesh=None,
                source=str(meta.get("source") or "model"),
                label=str(meta.get("label") or ""),
                note=str(meta.get("note") or ""),
                created_at=meta.get("created_at"),
                job_id=meta.get("job_id"),
                path=glb,
                stats=meta.get("stats"),
            )
            self._items[mesh_id] = record
            return record

    def records(self) -> list[MeshRecord]:
        with self._lock:
            return list(self._items.values())

    def drop(self, mesh_id: str) -> None:
        with self._lock:
            self._items.pop(mesh_id, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
