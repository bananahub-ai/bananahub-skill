#!/usr/bin/env python3
import argparse
import importlib.util
import json
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
module_spec = importlib.util.spec_from_file_location(
    "generation_spec", ROOT / "scripts" / "generation_spec.py"
)
generation_spec = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(generation_spec)


def build_args(**overrides):
    values = {
        "prompt": "Create a clean product cutout.",
        "provider": "openai",
        "model": "gpt-image-2",
        "target_use": "catalog",
        "privacy": "internal",
        "aspect": "1:1",
        "image_size": None,
        "openai_size": None,
        "quality": "high",
        "background": "transparent",
        "output_format": "png",
        "output_compression": None,
        "resize": None,
        "transparency_mode": "derived-solid-key",
        "matte_color": "#00FF00",
        "matte_tolerance": 24,
        "matte_feather": 1.0,
        "exact_text": [],
        "must_keep": ["product identity"],
        "must_avoid": ["shadow"],
        "allowed_delta": "remove the background only",
        "approved_baseline": "approved.png",
        "acceptance_gate": ["alpha_present", "subject_preserved"],
        "template_id": "background-replace-edit",
        "template_repo": "bananahub-ai/templates",
        "template_distribution": "remote",
        "template_source": "curated",
        "input": "approved.png",
        "ref": ["style.png"],
        "ref_role": ["style"],
        "mask": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_build_edit_spec_preserves_workflow_and_template_contract():
    spec = generation_spec.build_spec(
        build_args(), "edit", provider="openai", model="gpt-image-2"
    )

    assert spec["constraints"]["approved_baseline"] == "approved.png"
    assert spec["constraints"]["allowed_delta"] == "remove the background only"
    assert spec["references"] == [
        {"path": "approved.png", "role": "baseline"},
        {"path": "style.png", "role": "style"},
    ]
    assert spec["provenance"]["template"]["id"] == "background-replace-edit"
    assert spec["output"]["transparency_mode"] == "derived-solid-key"
    assert generation_spec.validate_spec(spec) == []


def test_transparent_delivery_rejects_lossy_format():
    args = build_args(output_format="jpeg")
    try:
        generation_spec.build_spec(args, "edit")
    except generation_spec.GenerationSpecError as error:
        assert "transparent delivery requires PNG output" in str(error)
    else:
        raise AssertionError("Expected transparent JPEG delivery to fail")


def test_hydrate_args_keeps_explicit_cli_values():
    args = build_args(prompt="CLI prompt", quality=None, input=None, ref=[])
    raw = {
        "task": "edit",
        "prompt": "spec prompt",
        "output": {"quality": "medium"},
        "references": [
            {"path": "base.png", "role": "baseline"},
            {"path": "identity.png", "role": "identity"},
        ],
    }
    generation_spec.hydrate_args(args, raw, "edit")

    assert args.prompt == "CLI prompt"
    assert args.quality == "medium"
    assert args.input == "base.png"
    assert args.ref == ["identity.png"]
    assert args.ref_role == ["identity"]


def test_rejects_unknown_schema_versions_and_invalid_nested_shapes():
    try:
        generation_spec.build_spec(
            build_args(),
            "edit",
            raw_spec={"schema_version": 99, "prompt": "future semantics"},
        )
    except generation_spec.GenerationSpecError as error:
        assert "schema_version 99" in str(error)
    else:
        raise AssertionError("Expected unsupported schema rejection")

    try:
        generation_spec.build_spec(
            build_args(),
            "edit",
            raw_spec={"schema_version": 1, "output": ["not", "an", "object"]},
        )
    except generation_spec.GenerationSpecError as error:
        assert "output must be an object" in str(error)
    else:
        raise AssertionError("Expected nested shape rejection")


def test_spec_relative_assets_resolve_from_the_spec_directory():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        spec_path = root / "job.json"
        spec_path.write_text(
            json.dumps({
                "schema_version": 1,
                "task": "edit",
                "prompt": "Change the background only.",
                "references": [{"path": "source.png", "role": "baseline"}],
                "constraints": {"approved_baseline": "approved.png"},
            }),
            encoding="utf-8",
        )
        loaded = generation_spec.load_spec(spec_path)

        assert loaded["references"][0]["path"] == str(root / "source.png")
        assert loaded["constraints"]["approved_baseline"] == str(root / "approved.png")


if __name__ == "__main__":
    test_build_edit_spec_preserves_workflow_and_template_contract()
    test_transparent_delivery_rejects_lossy_format()
    test_hydrate_args_keeps_explicit_cli_values()
    test_rejects_unknown_schema_versions_and_invalid_nested_shapes()
    test_spec_relative_assets_resolve_from_the_spec_directory()
    print("ok")
