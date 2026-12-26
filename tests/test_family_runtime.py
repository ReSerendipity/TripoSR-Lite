import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from family_runtime import load_manifest  # noqa: E402

RUNTIME_MANIFEST = ROOT / "runtimes" / "triposr" / "runtime.json"


@pytest.mark.skipif(not RUNTIME_MANIFEST.is_file(), reason="runtimes/ 运行期目录不入库")
def test_triposr_runtime_manifest_is_valid():
    manifest = load_manifest(RUNTIME_MANIFEST)
    assert manifest.engine == "triposr"
    assert manifest.project == "TripoSR-Lite"
    assert {item.id for item in manifest.weights} == {"model_ckpt", "model_config"}
    assert "glb_export" in manifest.capabilities
