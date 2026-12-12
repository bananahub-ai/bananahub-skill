#!/usr/bin/env python3
import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "model_registry.py"
spec = importlib.util.spec_from_file_location("model_registry", MODULE_PATH)
model_registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model_registry)


def test_schema_aliases_defaults_and_removed_legacy_fallback():
    registry = model_registry.load_registry()
    assert registry["schema_version"] == 3
    assert model_registry._revision(registry)[1][0] == 3
    assert model_registry.provider_default_model("google") == "gemini-3.1-flash-image"
    assert model_registry.provider_default_model("gemini-compatible") == "gemini-3.1-flash-image"
    assert model_registry.provider_default_model("vertex") == "gemini-3.1-flash-image"
    assert model_registry.provider_default_model("openai") == "gpt-image-2"
    assert model_registry.canonicalize_model("gemini-3.1-flash-image-preview") == "gemini-3.1-flash-image"
    assert model_registry.canonicalize_model("gemini-3-pro-image-preview") == "gemini-3-pro-image"
    snapshot = "gpt-image-2-2026-06-30"
    assert model_registry.canonicalize_model(snapshot) == snapshot
    assert model_registry.model_entry(snapshot)["capability_profile_model"] == "gpt-image-2"
    assert model_registry.validate_request("openai", snapshot, "generate", {})["errors"] == []
    assert "gemini-2.0-flash-preview-image-generation" not in registry["models"]
    assert all(
        "gemini-2.0" not in candidate
        for provider in registry["providers"].values()
        for candidate in provider.get("fallback_models", [])
    )


def test_google_models_have_per_model_reference_and_size_limits():
    lite = model_registry.model_entry("gemini-3.1-flash-lite-image")
    flash = model_registry.model_entry("gemini-3.1-flash-image")
    pro = model_registry.model_entry("gemini-3-pro-image")
    legacy = model_registry.model_entry("gemini-2.5-flash-image")

    assert lite["capabilities"]["image_sizes"] == ["1K"]
    assert lite["capabilities"]["max_input_images"] == 14
    assert lite["capabilities"]["reference_limits"]["high_fidelity_objects"] == 14
    assert len(lite["capabilities"]["aspect_ratios"]) == 14
    assert flash["capabilities"]["image_sizes"] == ["0.5K", "1K", "2K", "4K"]
    assert len(flash["capabilities"]["aspect_ratios"]) == 14
    assert flash["capabilities"]["reference_limits"]["high_fidelity_objects"] == 10
    assert flash["capabilities"]["reference_limits"]["characters"] == 4
    assert pro["capabilities"]["image_sizes"] == ["1K", "2K", "4K"]
    assert pro["capabilities"]["reference_limits"]["style_images"] == 3
    assert legacy["capabilities"]["max_input_images"] == 3
    assert legacy["lifecycle"]["retirement"] == "2027-03-15"
    assert all(entry["sources"] for entry in (lite, flash, pro, legacy))


def test_google_request_validation_respects_model_specific_limits():
    valid_flash = model_registry.validate_request(
        "google-ai-studio",
        "gemini-3.1-flash-image",
        "edit",
        {"image_size": "4K", "aspect_ratio": "16:9", "grounding": "image_search"},
        input_count=14,
    )
    assert valid_flash["errors"] == []

    invalid_lite = model_registry.validate_request(
        "google-ai-studio",
        "gemini-3.1-flash-lite-image",
        "edit",
        {"image_size": "2K", "grounding": "google_search"},
        input_count=15,
    )
    assert any("model limit of 14" in error for error in invalid_lite["errors"])
    assert any("image size `2K`" in error for error in invalid_lite["errors"])
    assert any("grounding mode" in error for error in invalid_lite["errors"])

    invalid_legacy = model_registry.validate_request(
        "google-ai-studio",
        "gemini-2.5-flash-image",
        "edit",
        {"image_size": "2K"},
        input_count=4,
    )
    assert len(invalid_legacy["errors"]) == 2
    assert any("legacy" in warning for warning in invalid_legacy["warnings"])


def test_gpt_image_2_custom_size_rules():
    valid = model_registry.validate_request(
        "openai", "gpt-image-2", "generate", {"openai_size": "3840x2160"}
    )
    assert valid["errors"] == []
    assert valid["capabilities"]["max_input_images"] == 16
    assert valid["capabilities"]["input_fidelity"] == "fixed_high"

    too_large = model_registry.validate_request(
        "openai", "gpt-image-2", "generate", {"openai_size": "4096x2048"}
    )
    assert any("maximum edge" in error for error in too_large["errors"])

    bad_multiple = model_registry.validate_request(
        "openai", "gpt-image-2", "generate", {"openai_size": "1000x1000"}
    )
    assert any("divisible by 16" in error for error in bad_multiple["errors"])

    too_few_pixels = model_registry.validate_request(
        "openai", "gpt-image-2", "generate", {"openai_size": "512x1024"}
    )
    assert any("655360..8294400" in error for error in too_few_pixels["errors"])


def test_gpt_image_2_native_transparency_format_and_compression_rules():
    transparent = model_registry.validate_request(
        "openai", "gpt-image-2", "generate", {"background": "transparent"}
    )
    assert transparent["capabilities"]["native_transparency"] is True
    assert not transparent["errors"] and "preview" in transparent["warnings"][0]

    valid_compression = model_registry.validate_request(
        "openai",
        "gpt-image-2",
        "generate",
        {"output_format": "jpeg", "output_compression": 80},
    )
    assert valid_compression["errors"] == []

    invalid_compression = model_registry.validate_request(
        "openai",
        "gpt-image-2",
        "generate",
        {"output_format": "png", "output_compression": 80},
    )
    assert any("requires one of: jpeg, webp" in error for error in invalid_compression["errors"])

    invalid_legacy_options = model_registry.validate_request(
        "openai",
        "gpt-image-2",
        "edit",
        {"response_format": "b64_json", "input_fidelity": "low"},
        input_count=1,
    )
    assert any("does not accept `response_format`" in error for error in invalid_legacy_options["errors"])
    assert any("fixed at `high`" in error for error in invalid_legacy_options["errors"])


def test_retired_official_model_has_actionable_error():
    entry = model_registry.model_entry("gpt-image-1.5")
    assert entry["lifecycle"] == {
        "status": "retired",
        "deprecated": "2026-06-02",
        "replacement": "gpt-image-2.6-flare",
        "retirement": "2026-12-01",
    }
    result = model_registry.validate_request("openai", "gpt-image-1.5", "generate", {})
    assert any("retired" in error and "gpt-image-2.6-flare" in error for error in result["errors"])


def test_compatible_gateway_advanced_capabilities_are_unknown_but_attemptable():
    result = model_registry.validate_request(
        "openai-compatible",
        "gpt-image-2",
        "edit",
        {
            "background": "transparent",
            "output_format": "avif",
            "quality": "ultra",
            "response_format": "url",
        },
        input_count=99,
        has_mask=True,
    )
    assert result["errors"] == []
    assert result["capabilities"]["verification"] == "unknown"
    assert result["capabilities"]["native_transparency"] == "unknown"
    assert result["capabilities"]["max_input_images"] == "unknown"
    assert result["capabilities"]["formats"] == "unknown"
    assert result["capabilities"]["custom_size"] == "unknown"
    assert result["capabilities"]["reference_limits"] == "unknown"
    assert result["warnings"]


def test_fallback_candidates_filter_by_request_capabilities():
    candidates = model_registry.fallback_candidates(
        "google-ai-studio",
        "gemini-3.1-flash-image",
        command="edit",
        options={"image_size": "2K"},
        input_count=4,
    )
    assert candidates == ["gemini-3-pro-image"]

    assert model_registry.fallback_candidates(
        "google-ai-studio",
        "gemini-3.1-flash-image",
        command="edit",
        options={},
        input_count=1,
        has_mask=True,
    ) == []

    assert model_registry.fallback_candidates(
        "openai",
        "gpt-image-2",
        command="generate",
        options={"background": "transparent"},
    ) == ["gpt-image-2.6-flare"]


if __name__ == "__main__":
    for name, value in sorted(globals().items()):
        if name.startswith("test_") and callable(value):
            value()
    print("ok")
