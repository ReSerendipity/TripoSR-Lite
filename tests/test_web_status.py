from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "triposr_lite" / "web" / "index.html"
CSS = ROOT / "triposr_lite" / "web" / "styles.css"


def test_status_legend_explains_both_states_without_conflation():
    html = INDEX.read_text(encoding="utf-8")
    assert "验证状态说明（两者不是同一件事）" in html
    assert "MODEL_TESTED" in html
    assert "CODE_READY_MODEL_UNTESTED" in html
    assert "不能把 DEMO 网格当作推理结果" in html
    assert "只代表所标注的分辨率" in html


def test_status_legend_has_layout_styles():
    css = CSS.read_text(encoding="utf-8")
    assert ".verification-grid" in css
    assert ".verification-item" in css
