"""FastAPI application for the TripoSR-Lite local workbench."""

from __future__ import annotations

import threading
import time
from urllib.parse import quote

from fastapi import Body, FastAPI, File, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import licensing, registry, settings
from .adapter import TripoSRAdapter
from .family_health import install_healthz
from .family_media import ranged_bytes_response
from .family_security import install_local_security
from .imaging import ImageValidationError, estimate_foreground, validate_image_bytes
from .jobs import JobManager
from .meshes import (
    DEMO_LABEL,
    DEMO_NOTE,
    MeshExportError,
    MeshRecord,
    build_demo_mesh,
    export_glb,
    export_obj,
    mesh_health,
    mesh_payload,
    mesh_preview_payload,
    mesh_texture_status,
    print_check,
    repair_mesh,
)
from .store import MeshStore
from .turntable import render_gif, render_mp4

PROBE_TTL_S = 8.0


def create_app(
    adapter: TripoSRAdapter | None = None,
    timeout_s: int | None = None,
    store_root=None,
) -> FastAPI:
    app = FastAPI(title=settings.APP_NAME, version=settings.VERSION, docs_url=None, redoc_url=None)
    install_local_security(app)
    install_healthz(app, settings.APP_NAME, settings.VERSION, model_state="see /api/health")

    adapter = adapter or TripoSRAdapter()
    store = MeshStore(store_root if store_root is not None else settings.results_dir() / "meshes")
    demo = MeshRecord(
        id="demo",
        mesh=build_demo_mesh(),
        source="demo",
        label=DEMO_LABEL,
        note=DEMO_NOTE,
    )
    store.put(demo)
    manager = JobManager(adapter, store, demo, timeout_s=timeout_s)

    app.state.adapter = adapter
    app.state.store = store
    app.state.demo = demo
    app.state.manager = manager
    app.state.probe_cache = {"at": 0.0, "result": None, "lock": threading.Lock()}
    try:
        license_product, license_matrix_version = licensing.load_product(settings.REPO_ROOT)
        license_store = licensing.LicenseStore(settings.results_dir().parent / "licenses")
    except (OSError, KeyError, ValueError):
        license_product, license_matrix_version, license_store = None, None, None
    app.state.license_product = license_product
    app.state.license_matrix_version = license_matrix_version
    app.state.license_store = license_store

    def current_probe():
        cache = app.state.probe_cache
        with cache["lock"]:
            if cache["result"] is not None and time.monotonic() - cache["at"] < PROBE_TTL_S:
                return cache["result"]
            result = adapter.probe()
            cache["result"] = result
            cache["at"] = time.monotonic()
            return result

    def job_payload(job):
        payload = {"job": job.as_dict(), "mesh": None}
        if job.mesh_id:
            record = store.get(job.mesh_id)
            if record is not None:
                payload["mesh"] = mesh_payload(record) if record.is_demo else mesh_preview_payload(record)
        return payload

    def error_response(status: int, code: str, message: str, detail: dict | None = None):
        return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "detail": detail or {}}})

    async def read_upload(file: UploadFile) -> bytes:
        limit = settings.max_image_bytes()
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise ImageValidationError(
                "IMAGE_TOO_LARGE",
                f"图片体积超过上限 {limit / 1048576:.0f} MB。",
                {"size_bytes": len(data), "limit_bytes": limit},
            )
        return data

    # ------------------------------------------------------------------ meta
    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "app": settings.APP_NAME,
            "version": settings.VERSION,
            "bind": f"{settings.DEFAULT_HOST}:{settings.DEFAULT_PORT}",
            "verification_status": registry.MODEL_CARD["verification_status"],
        }

    # ---------------------------------------------------------------- license
    @app.get("/api/license/status")
    def license_status():
        product = app.state.license_product
        store = app.state.license_store
        if product is None or store is None:
            return {"available": False, "reason": "LICENSES 未安装"}
        latest = store.latest(product["id"])
        return {
            "available": True,
            "product": product,
            "matrix_version": app.state.license_matrix_version,
            "needs_acceptance": store.needs_acceptance(product),
            "latest": licensing.acceptance_payload(latest),
        }

    @app.get("/api/license/history")
    def license_history():
        product = app.state.license_product
        store = app.state.license_store
        if product is None or store is None:
            return {"available": False, "history": []}
        return {"available": True, "history": [licensing.acceptance_payload(r) for r in store.history(product["id"])]}

    @app.post("/api/license/accept")
    def license_accept(payload: dict = Body(default={})):
        product = app.state.license_product
        store = app.state.license_store
        if product is None or store is None:
            return JSONResponse(status_code=503, content={"ok": False, "error": "LICENSES 未安装"})
        record = store.accept(product, user=str(payload.get("user") or "local"))
        return {"ok": True, "acceptance": licensing.acceptance_payload(record)}

    @app.get("/license", response_class=HTMLResponse)
    def license_page():
        product = app.state.license_product
        if product is None:
            return HTMLResponse("<h1>许可文件未安装</h1>", status_code=503)
        return HTMLResponse(
            "<!doctype html><meta charset='utf-8'><title>TripoSR-Lite 许可</title>"
            "<h1>TripoSR-Lite 许可</h1>"
            f"<p>许可版本 {product['license_version']} / EULA {product['eula_version']}</p>"
            "<p>完整许可文件见安装目录 LICENSES/。</p>"
        )

    @app.get("/api/model")
    def model_info():
        probe = current_probe()
        return {"probe": probe.as_dict(), "model": registry.public_card()}

    @app.get("/api/demo")
    def demo_mesh():
        return {
            "demo": True,
            "label": DEMO_LABEL,
            "note": DEMO_NOTE,
            "mesh": mesh_payload(demo),
        }

    # ------------------------------------------------------------------ inspect
    @app.post("/api/inspect")
    async def inspect(file: UploadFile = File(...)):
        try:
            data = await read_upload(file)
            info = validate_image_bytes(data, filename=file.filename, declared_mime=file.content_type)
            hint = estimate_foreground(data)
            return {"image": info.as_dict(), "foreground": hint}
        except ImageValidationError as exc:
            return error_response(400, exc.code, exc.message, exc.detail)

    # ------------------------------------------------------------------ jobs
    @app.post("/api/jobs")
    async def create_job(file: UploadFile = File(...)):
        try:
            data = await read_upload(file)
            info = validate_image_bytes(data, filename=file.filename, declared_mime=file.content_type)
        except ImageValidationError as exc:
            return error_response(400, exc.code, exc.message, exc.detail)

        job = manager.submit(info, data)
        payload = job_payload(job)
        payload["probe"] = current_probe().as_dict()
        return payload

    @app.post("/api/batch")
    async def create_batch(files: list[UploadFile] = File(...)):
        """TRI-06：批量提交，逐张校验；返回每个任务的 id/状态，不阻塞等待。"""
        if not files:
            return error_response(400, "EMPTY_BATCH", "至少上传一张图片。")
        if len(files) > 20:
            return error_response(413, "BATCH_TOO_LARGE", "单批最多 20 张图片。")
        jobs = []
        errors = []
        for file in files:
            try:
                data = await read_upload(file)
                info = validate_image_bytes(data, filename=file.filename, declared_mime=file.content_type)
            except ImageValidationError as exc:
                errors.append({"filename": file.filename, "error": exc.as_dict()})
                continue
            job = manager.submit(info, data)
            jobs.append(job.as_dict())
        return {"jobs": jobs, "accepted": len(jobs), "errors": errors}

    @app.get("/api/jobs/{job_id}/turntable")
    def job_turntable(
        job_id: str,
        format: str = Query(default="gif"),
        frames: int = Query(default=24, ge=6, le=72),
        size: int = Query(default=480, ge=128, le=1024),
    ):
        job = manager.get(job_id)
        if job is None:
            return error_response(404, "JOB_NOT_FOUND", f"任务 {job_id} 不存在。")
        if not job.mesh_id:
            return error_response(409, "MESH_NOT_AVAILABLE", f"任务状态 {job.status.value} 没有可导出网格。")
        record = store.get(job.mesh_id)
        if record is None:
            return error_response(410, "MESH_EVICTED", "网格已从内存中释放。")
        fmt = format.lower().strip()
        try:
            if fmt == "gif":
                data = render_gif(record.mesh, frames=frames, size=size)
                media = "image/gif"
                suffix = "gif"
            elif fmt == "mp4":
                data = render_mp4(record.mesh, frames=frames, size=size)
                media = "video/mp4"
                suffix = "mp4"
            else:
                return error_response(400, "INVALID_FORMAT", "转台只支持 gif / mp4。")
        except RuntimeError as exc:
            code = str(exc).split(":", 1)[0]
            return error_response(503 if code == "FFMPEG_MISSING" else 500, code, str(exc))
        filename = f"triposr_lite-{job.id}-turntable.{suffix}"
        return Response(
            content=data,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
                "X-TripoSR-Turntable": "true",
            },
        )

    @app.get("/api/tasks")
    def list_tasks(
        offset: int = 0,
        limit: int = 50,
        status: str | None = None,
        q: str | None = None,
    ):
        """FAM-02：统一任务列表，分页/状态/关键词筛选。"""
        if offset < 0 or limit <= 0:
            return error_response(400, "INVALID_PAGING", "offset 必须 >= 0 且 limit > 0")
        return manager.list_page(offset=offset, limit=limit, status=status, query=q)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = manager.get(job_id)
        if job is None:
            return error_response(404, "JOB_NOT_FOUND", f"任务 {job_id} 不存在。")
        return job_payload(job)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        job = manager.get(job_id)
        if job is None:
            return error_response(404, "JOB_NOT_FOUND", f"任务 {job_id} 不存在。")
        job = manager.cancel(job_id)
        return job_payload(job)

    @app.get("/api/jobs/{job_id}/mesh")
    def job_mesh(job_id: str):
        job = manager.get(job_id)
        if job is None:
            return error_response(404, "JOB_NOT_FOUND", f"任务 {job_id} 不存在。")
        if not job.mesh_id:
            return error_response(409, "MESH_NOT_AVAILABLE", f"任务 {job_id} 当前没有可预览网格（状态 {job.status.value}）。")
        record = store.get(job.mesh_id)
        if record is None:
            return error_response(410, "MESH_EVICTED", "网格已从内存中释放。")
        body = mesh_payload(record) if record.is_demo else mesh_preview_payload(record)
        return {"demo": record.is_demo, "label": record.label, "mesh": body}

    # ------------------------------------------------------------------ export
    @app.get("/api/jobs/{job_id}/export")
    def export_mesh(request: Request, job_id: str, format: str = Query(default="obj")):
        job = manager.get(job_id)
        if job is None:
            return error_response(404, "JOB_NOT_FOUND", f"任务 {job_id} 不存在。")
        if not job.mesh_id:
            return error_response(409, "MESH_NOT_AVAILABLE", f"任务状态 {job.status.value} 没有可导出网格。")
        record = store.get(job.mesh_id)
        if record is None:
            return error_response(410, "MESH_EVICTED", "网格已从内存中释放。")

        fmt = format.lower().strip()
        if fmt not in {"obj", "glb"}:
            return error_response(400, "INVALID_FORMAT", f"只支持 obj / glb，收到 {format}。")

        health = mesh_health(record.mesh)
        texture = mesh_texture_status(record.mesh)
        try:
            data = export_obj(record) if fmt == "obj" else export_glb(record)
        except MeshExportError as exc:
            return error_response(500, exc.code, exc.message, exc.detail)

        health_status = "error" if not health["ok"] else "warning" if health["warnings"] else "ok"
        warning_codes = ",".join(warning["code"] for warning in health["warnings"])
        stem = "triposr_lite-demo" if record.is_demo else f"triposr_lite-{job.id}"
        filename = f"{stem}.{fmt}"
        media = "text/plain; charset=utf-8" if fmt == "obj" else "model/gltf-binary"
        headers = {
            "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}",
            "X-TripoSR-Demo": "true" if record.is_demo else "false",
            "X-TripoSR-Source": record.source,
            "X-TripoSR-Mesh-Health": health_status,
            "X-TripoSR-Mesh-Warnings": warning_codes,
            "X-TripoSR-Texture": "true" if texture["texture_present"] else "false",
            "X-TripoSR-UV": "true" if texture["uv_present"] else "false",
        }
        return ranged_bytes_response(request, data, media_type=media, extra_headers=headers)

    @app.post("/api/jobs/{job_id}/repair")
    def repair_job_mesh(job_id: str):
        job = manager.get(job_id)
        if job is None:
            return error_response(404, "JOB_NOT_FOUND", f"任务 {job_id} 不存在。")
        if not job.mesh_id:
            return error_response(409, "MESH_NOT_AVAILABLE", f"任务状态 {job.status.value} 没有可修复网格。")
        record = store.get(job.mesh_id)
        if record is None:
            return error_response(410, "MESH_EVICTED", "网格已从内存中释放。")
        repaired, report = repair_mesh(record.mesh)
        return {
            "job_id": job.id,
            "report": report,
            "repaired": mesh_health(repaired),
        }

    @app.get("/api/jobs/{job_id}/print-check")
    def print_check_job(job_id: str, min_wall_mm: float = Query(default=0.8, gt=0.0, le=10.0)):
        job = manager.get(job_id)
        if job is None:
            return error_response(404, "JOB_NOT_FOUND", f"任务 {job_id} 不存在。")
        if not job.mesh_id:
            return error_response(409, "MESH_NOT_AVAILABLE", f"任务状态 {job.status.value} 没有可检查网格。")
        record = store.get(job.mesh_id)
        if record is None:
            return error_response(410, "MESH_EVICTED", "网格已从内存中释放。")
        return {"job_id": job.id, "print": print_check(record.mesh, min_wall_mm=min_wall_mm)}

    # ------------------------------------------------------------------ static UI
    @app.get("/")
    def index():
        return FileResponse(settings.WEB_DIR / "index.html", media_type="text/html; charset=utf-8")

    app.mount("/assets", StaticFiles(directory=settings.WEB_DIR), name="assets")
    return app


app = create_app()
