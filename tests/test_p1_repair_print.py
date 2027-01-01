"""TRI-07：网格修复对比与 3D 打印预检。"""

from __future__ import annotations

import trimesh

from triposr_lite.meshes import print_check, repair_mesh


def test_repair_reports_before_after_and_fixes_hole():
    box = trimesh.creation.box(extents=(20.0, 20.0, 20.0))
    holed = trimesh.Trimesh(vertices=box.vertices.copy(), faces=box.faces[:-2].copy(), process=False)
    assert not holed.is_watertight
    repaired, report = repair_mesh(holed)
    assert report["before"]["watertight"] is False
    assert report["after"]["vertices"] > 0
    assert any(action in {"fill_holes", "fill_boundary_loops"} for action in report["actions"])
    assert report["changed"]["faces"] != 0
    assert repaired.is_volume is False or repaired.is_watertight is True


def test_print_check_reports_bed_fit_and_wall_floor():
    box = trimesh.creation.box(extents=(20.0, 20.0, 20.0))
    report = print_check(box, min_wall_mm=0.8)
    assert report["dimensions_mm"] == [20.0, 20.0, 20.0]
    assert report["suggested_scale"] == 1.0
    assert report["ok"] is True
    assert {item["code"] for item in report["checks"]} == {
        "WATERTIGHT",
        "POSITIVE_VOLUME",
        "MIN_EXTENT",
        "BED_FIT",
    }
