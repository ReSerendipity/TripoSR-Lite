from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from family_runtime import load_manifest  # noqa: E402


def test_triposr_runtime_manifest_is_valid():
    manifest = load_manifest(ROOT / "runtimes" / "triposr" / "runtime.json")
    assert manifest.engine == "triposr"
    assert manifest.project == "TripoSR-Lite"
    assert {item.id for item in manifest.weights} == {"model_ckpt", "model_config"}
    assert "glb_export" in manifest.capabilities
