"""TRI-06：转台 GIF 是真实可播放的多帧投影，不是静态占位图。"""

from __future__ import annotations

from triposr_lite.meshes import build_demo_mesh
from triposr_lite.turntable import render_gif


def test_turntable_gif_has_multiple_frames():
    data = render_gif(build_demo_mesh(), frames=8, size=160)
    assert data[:6] in (b"GIF87a", b"GIF89a")
    assert len(data) > 1000
    # GIF 的 NETSCAPE2.0 循环块和多个图像描述符说明不是单帧静态图。
    assert b"NETSCAPE2.0" in data
    assert data.count(b"\x21\xf9\x04") >= 8
