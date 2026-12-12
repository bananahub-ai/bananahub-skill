#!/usr/bin/env python3
import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
module_spec = importlib.util.spec_from_file_location(
    "run_manifest", ROOT / "scripts" / "run_manifest.py"
)
run_manifest = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(run_manifest)


def test_confidential_manifest_redacts_prompt_constraints_and_paths(tmp_path=None):
    if tmp_path is None:
        import tempfile

        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
    else:
        temporary = None
        root = tmp_path
    try:
        image = root / "secret-person.png"
        image.write_bytes(b"image")
        spec = {
            "schema_version": 1,
            "task": "edit",
            "prompt": "private prompt",
            "privacy_class": "biometric",
            "constraints": {
                "must_keep": ["face"],
                "allowed_delta": "background only",
                "approved_baseline": str(image),
            },
            "references": [{"path": str(image), "role": "baseline"}],
        }
        manifest = run_manifest.build_manifest(
            spec=spec,
            status="ok",
            route={},
            request={},
            input_assets=[run_manifest.asset_record(image, redact_path=True)],
            output_assets=[],
            started_at="2026-07-18T00:00:00Z",
            duration_ms=1,
        )

        persisted = manifest["generation_spec"]
        assert persisted["prompt"] == "[redacted]"
        assert persisted["constraints"]["must_keep"] == "[redacted]"
        assert persisted["references"][0]["path"] == "[redacted]"
        assert manifest["inputs"][0]["path"] == "[redacted]"
        assert manifest["generation_spec_hash"] == run_manifest.spec_hash(spec)
    finally:
        if temporary is not None:
            temporary.cleanup()


if __name__ == "__main__":
    test_confidential_manifest_redacts_prompt_constraints_and_paths()
    print("ok")
