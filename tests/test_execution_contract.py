#!/usr/bin/env python3
import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
module_spec = importlib.util.spec_from_file_location(
    "execution_contract", ROOT / "scripts" / "execution_contract.py"
)
execution_contract = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(execution_contract)


def transparent_spec(mode="auto", requirement="either"):
    return {
        "prompt": "Create one isolated product cutout.",
        "output": {
            "background": "transparent",
            "format": "png",
            "transparency_mode": mode,
            "matte_color": "#00FF00",
            "matte_tolerance": 20,
            "matte_feather": 1.0,
        },
        "capability_requirements": {
            "required": ["generation"],
            "optional": [],
            "delivery": {"background": "transparent", "transparency": requirement},
        },
    }


def test_gpt_image_2_transparent_delivery_compiles_to_derived_pipeline():
    result = execution_contract.compile_request(
        transparent_spec("derived-solid-key"),
        provider="openai",
        model="gpt-image-2",
        command="generate",
        options={"background": "transparent", "output_format": "png"},
    )

    assert result["errors"] == []
    assert result["delivery"]["native_transparency"] is True
    assert result["delivery"]["transparency_mode"] == "derived-solid-key"
    assert result["provider_options"]["background"] is None
    assert result["provider_options"]["output_format"] == "png"
    assert "#00FF00" in result["prompt"]
    assert "removed deterministically" in result["prompt"]


def test_native_capability_uses_native_alpha_when_verified():
    result = execution_contract.compile_request(
        transparent_spec(),
        provider="openai",
        model="gpt-image-2.6-flare",
        command="generate",
        options={},
    )

    assert result["errors"] == []
    assert result["delivery"]["transparency_mode"] == "native"
    assert result["provider_options"]["background"] == "transparent"
    assert result["prompt"] == "Create one isolated product cutout."


def test_explicit_native_mode_fails_for_unknown_gateway():
    result = execution_contract.compile_request(
        transparent_spec(mode="native", requirement="native"),
        provider="openai-compatible",
        model="gpt-image-2",
        command="generate",
    )

    assert any("cannot satisfy verified native transparency" in error for error in result["errors"])


def test_unknown_compatible_gateway_defaults_to_derived_delivery():
    result = execution_contract.compile_request(
        transparent_spec(),
        provider="openai-compatible",
        model="vendor-image-model",
        command="generate",
        options={},
        allow_unknown_capabilities=True,
    )

    assert result["errors"] == []
    assert result["delivery"]["native_transparency"] == "unknown"
    assert result["delivery"]["transparency_mode"] == "derived-solid-key"
    assert result["warnings"]


def test_structured_constraints_compile_without_dropping_negative_requirements():
    spec = transparent_spec()
    spec["constraints"] = {
        "exact_text": ["Plan", "Ship"],
        "must_keep": ["the approved logo"],
        "must_avoid": ["watermarks", "extra labels"],
        "allowed_delta": "remove the background only",
        "approved_baseline": "approved.png",
    }
    result = execution_contract.compile_request(
        spec,
        provider="openai",
        model="gpt-image-2",
        command="generate",
    )

    assert result["errors"] == []
    assert "'Plan', 'Ship'" in result["prompt"]
    assert "Keep unchanged: the approved logo" in result["prompt"]
    assert "Do not include or introduce: watermarks; extra labels" in result["prompt"]
    assert "Apply only this allowed change" in result["prompt"]


def test_manual_capabilities_warn_and_unknown_required_capabilities_fail():
    manual_spec = transparent_spec()
    manual_spec["capability_requirements"]["required"] = [
        "generate",
        "exact_text_rendering",
    ]
    manual_spec["acceptance"] = {"hard_gates": ["exact_text_matches"]}
    manual = execution_contract.compile_request(
        manual_spec,
        provider="openai",
        model="gpt-image-2",
        command="generate",
    )
    assert manual["errors"] == []
    assert any("requires acceptance review" in warning for warning in manual["warnings"])

    missing_gate = transparent_spec()
    missing_gate["capability_requirements"]["required"] = ["exact_text_rendering"]
    missing = execution_contract.compile_request(
        missing_gate,
        provider="openai",
        model="gpt-image-2",
        command="generate",
    )
    assert any("requires acceptance hard gate" in error for error in missing["errors"])

    typo_spec = transparent_spec()
    typo_spec["capability_requirements"]["required"] = ["generatte"]
    typo = execution_contract.compile_request(
        typo_spec,
        provider="openai",
        model="gpt-image-2",
        command="generate",
    )
    assert typo["errors"] == ["unknown required capability `generatte`"]


def test_compatible_edit_requires_explicit_unknown_capability_override():
    spec = {
        "task": "edit",
        "prompt": "Change the background only.",
        "output": {"background": "opaque", "format": "png"},
        "capability_requirements": {"required": ["edit"], "optional": []},
    }
    blocked = execution_contract.compile_request(
        spec,
        provider="openai-compatible",
        model="gpt-image-2",
        command="edit",
        input_count=1,
    )
    assert any("--allow-unknown-capabilities" in error for error in blocked["errors"])

    allowed = execution_contract.compile_request(
        spec,
        provider="openai-compatible",
        model="gpt-image-2",
        command="edit",
        input_count=1,
        allow_unknown_capabilities=True,
    )
    assert allowed["errors"] == []
    assert any("explicit override" in warning for warning in allowed["warnings"])


def test_final_format_is_not_implicitly_forwarded_to_compatible_provider():
    spec = {
        "task": "generate",
        "prompt": "Create one icon.",
        "output": {"background": "auto", "format": "png", "aspect_ratio": "1:1"},
        "capability_requirements": {"required": [], "optional": []},
    }
    result = execution_contract.compile_request(
        spec,
        provider="openai-compatible",
        model="vendor-image-model",
        command="generate",
        options={},
    )

    assert result["errors"] == []
    assert "output_format" not in result["provider_options"]


def test_auto_matte_requires_explicit_color_when_every_candidate_conflicts():
    spec = transparent_spec("derived-solid-key")
    spec["output"]["matte_color"] = "auto"
    spec["prompt"] = "Use magenta, green, cyan, blue, and red brand swatches."
    result = execution_contract.compile_request(
        spec,
        provider="openai",
        model="gpt-image-2",
        command="generate",
    )

    assert any("pass --matte-color explicitly" in error for error in result["errors"])


if __name__ == "__main__":
    test_gpt_image_2_transparent_delivery_compiles_to_derived_pipeline()
    test_native_capability_uses_native_alpha_when_verified()
    test_explicit_native_mode_fails_for_unknown_gateway()
    test_unknown_compatible_gateway_defaults_to_derived_delivery()
    test_structured_constraints_compile_without_dropping_negative_requirements()
    test_manual_capabilities_warn_and_unknown_required_capabilities_fail()
    test_compatible_edit_requires_explicit_unknown_capability_override()
    test_final_format_is_not_implicitly_forwarded_to_compatible_provider()
    test_auto_matte_requires_explicit_color_when_every_candidate_conflicts()
    print("ok")
