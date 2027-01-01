"""TRI-06：转台多视角渲染（GIF / 可选 MP4）。

这是基于网格的确定性正交投影，不调用 GPU，也不冒充 TripoSR 推理画面。
"""

from __future__ import annotations

import io
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import trimesh

from .meshes import vertex_colors


def _normalized(mesh: trimesh.Trimesh) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    center = (vertices.min(axis=0) + vertices.max(axis=0)) / 2.0
    vertices = vertices - center
    extent = float(np.max(np.abs(vertices))) or 1.0
    vertices = vertices / extent * 0.86
    colors = vertex_colors(mesh)
    if colors is None:
        z = vertices[:, 2]
        t = (z - z.min()) / max(float(z.max() - z.min()), 1e-9)
        colors = np.stack(
            [0.15 + 0.75 * t, 0.55 + 0.25 * (1 - t), 0.62 + 0.2 * (1 - t)], axis=1
        )
    return vertices, faces, np.clip(colors, 0.0, 1.0)


def _frame(vertices: np.ndarray, faces: np.ndarray, colors: np.ndarray, yaw: float, size: int) -> Image.Image:
    image = Image.new("RGB", (size, size), (250, 249, 246))
    draw = ImageDraw.Draw(image)
    cos_y, sin_y = math.cos(yaw), math.sin(yaw)
    rotated = vertices.copy()
    rotated[:, 0] = vertices[:, 0] * cos_y + vertices[:, 2] * sin_y
    rotated[:, 2] = -vertices[:, 0] * sin_y + vertices[:, 2] * cos_y
    scale = size * 0.46
    screen = np.empty((len(rotated), 2), dtype=np.float64)
    screen[:, 0] = size / 2 + rotated[:, 0] * scale
    screen[:, 1] = size / 2 - rotated[:, 1] * scale
    order = np.argsort(rotated[faces].mean(axis=1)[:, 2])
    for face_index in order:
        face = faces[face_index]
        color = tuple(int(round(v * 255)) for v in colors[face].mean(axis=0))
        points = [(float(screen[i, 0]), float(screen[i, 1])) for i in face]
        draw.polygon(points, fill=color, outline=(35, 38, 42))
    return image


def render_gif(mesh: trimesh.Trimesh, frames: int = 24, size: int = 480) -> bytes:
    frames = max(6, min(int(frames), 72))
    size = max(128, min(int(size), 1024))
    vertices, faces, colors = _normalized(mesh)
    images = [
        _frame(vertices, faces, colors, 2 * math.pi * index / frames, size).convert(
            "P", palette=Image.Palette.ADAPTIVE
        )
        for index in range(frames)
    ]
    out = io.BytesIO()
    images[0].save(
        out,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=90,
        loop=0,
        optimize=False,
    )
    return out.getvalue()


def render_mp4(mesh: trimesh.Trimesh, frames: int = 24, size: int = 480) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFMPEG_MISSING")
    frames = max(6, min(int(frames), 72))
    size = max(128, min(int(size), 1024))
    vertices, faces, colors = _normalized(mesh)
    with tempfile.TemporaryDirectory(prefix="triposr-turntable-") as tmp:
        root = Path(tmp)
        for index in range(frames):
            image = _frame(vertices, faces, colors, 2 * math.pi * index / frames, size)
            image.save(root / f"frame-{index:04d}.png")
        target = root / "turntable.mp4"
        completed = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-framerate",
                "12",
                "-i",
                str(root / "frame-%04d.png"),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(target),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if completed.returncode != 0 or not target.is_file():
            raise RuntimeError(f"FFMPEG_FAILED: {completed.stderr[-500:]}")
        return target.read_bytes()
