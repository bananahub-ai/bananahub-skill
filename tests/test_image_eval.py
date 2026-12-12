#!/usr/bin/env python3
import importlib.util
import hashlib
import json
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
module_spec = importlib.util.spec_from_file_location(
    "image_eval", ROOT / "scripts" / "image_eval.py"
)
image_eval = importlib.util.module_from_spec(module_spec)
sys.modules[module_spec.name] = image_eval
module_spec.loader.exec_module(image_eval)


def gate(result, gate_id):
    return next(item for item in result["hard_gates"] if item["id"] == gate_id)


def save(image, path, format="PNG"):
    image.save(path, format=format)


def test_opaque_png_passes_format_dimensions_and_alpha_contract():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "output.png"
        save(Image.new("RGB", (40, 30), "white"), path)
        spec = {
            "task": "generate",
            "output": {
                "format": "png",
                "exact_size": "40x30",
                "background": "opaque",
            },
        }

        result = image_eval.evaluate_image(path, spec)

        assert result["status"] == "pass"
        assert result["aggregate"]["status"] == "pass"
        assert gate(result, "image_decodes")["status"] == "pass"
        assert gate(result, "format_matches")["status"] == "pass"
        assert gate(result, "dimensions_match")["status"] == "pass"
        assert gate(result, "opaque_delivery")["status"] == "pass"
        json.dumps(result)


def test_derived_transparency_ignores_hidden_matte_and_reports_edge_alpha():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "cutout.png"
        image = Image.new("RGBA", (32, 32), (0, 255, 0, 0))
        ImageDraw.Draw(image).rectangle((8, 8, 23, 23), fill=(220, 20, 40, 255))
        save(image, path)
        spec = {
            "task": "generate",
            "output": {
                "format": "png",
                "background": "transparent",
                "transparency_mode": "derived-solid-key",
                "matte_color": "#00FF00",
                "matte_tolerance": 12,
            },
        }

        result = image_eval.evaluate_image(path, spec)

        assert result["status"] == "pass"
        assert gate(result, "alpha_present")["status"] == "pass"
        assert gate(result, "visible_content_present")["status"] == "pass"
        assert gate(result, "fully_transparent_background_present")["status"] == "pass"
        assert gate(result, "matte_residue_within_limit")["status"] == "pass"
        assert result["metrics"]["matte_residue"]["visible_near_matte_pixels"] == 0
        assert result["metrics"]["edge_alpha"]["transparent_fraction"] == 1.0


def test_transparent_delivery_rejects_fully_opaque_and_fully_transparent_images():
    spec = {
        "task": "generate",
        "output": {"format": "png", "background": "transparent", "transparency_mode": "native"},
    }
    with tempfile.TemporaryDirectory() as directory:
        opaque_path = Path(directory) / "opaque.png"
        empty_path = Path(directory) / "empty.png"
        save(Image.new("RGBA", (8, 8), (10, 20, 30, 255)), opaque_path)
        save(Image.new("RGBA", (8, 8), (10, 20, 30, 0)), empty_path)

        opaque_result = image_eval.evaluate_image(opaque_path, spec)
        empty_result = image_eval.evaluate_image(empty_path, spec)

        assert opaque_result["status"] == "fail"
        assert gate(opaque_result, "alpha_present")["status"] == "fail"
        assert empty_result["status"] == "fail"
        assert gate(empty_result, "alpha_present")["status"] == "pass"
        assert gate(empty_result, "visible_content_present")["status"] == "fail"


def test_visible_key_color_residue_fails_derived_delivery():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "residue.png"
        image = Image.new("RGBA", (20, 20), (0, 255, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((5, 5, 14, 14), fill=(180, 30, 40, 255))
        draw.rectangle((5, 5, 7, 14), fill=(0, 250, 0, 128))
        save(image, path)
        spec = {
            "output": {
                "format": "png",
                "background": "transparent",
                "transparency_mode": "derived-solid-key",
                "matte_color": "#00FF00",
                "matte_tolerance": 10,
            }
        }

        result = image_eval.evaluate_image(path, spec)

        assert result["status"] == "fail"
        assert gate(result, "matte_residue_within_limit")["status"] == "fail"
        assert result["metrics"]["matte_residue"]["partial_alpha_near_matte_fraction"] > 0


def test_semantic_and_exact_text_gates_require_manual_review():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "diagram.png"
        save(Image.new("RGB", (16, 16), "white"), path)
        spec = {
            "output": {"format": "png", "background": "opaque"},
            "constraints": {"exact_text": ["Revenue +25%"]},
            "acceptance": {
                "hard_gates": ["exact_text_matches", "facts_source_grounded"],
                "scored_dimensions": ["information_hierarchy"],
            },
        }

        result = image_eval.evaluate_image(path, spec)

        assert result["status"] == "review_required"
        assert gate(result, "exact_text_matches")["status"] == "manual_review"
        assert gate(result, "facts_source_grounded")["status"] == "manual_review"
        assert not gate(result, "exact_text_matches")["machine_verifiable"]
        assert result["review_items"][0]["status"] == "manual_review"


def test_edit_delta_is_deterministic_but_allowed_delta_remains_manual():
    with tempfile.TemporaryDirectory() as directory:
        baseline_path = Path(directory) / "baseline.png"
        output_path = Path(directory) / "output.png"
        baseline = Image.new("RGB", (10, 10), "white")
        output = baseline.copy()
        output.putpixel((4, 5), (0, 0, 0))
        save(baseline, baseline_path)
        save(output, output_path)
        spec = {
            "task": "edit",
            "output": {"format": "png", "exact_size": "10x10", "background": "opaque"},
            "constraints": {
                "approved_baseline": str(baseline_path),
                "allowed_delta": "change the badge color only",
            },
            "acceptance": {
                "hard_gates": ["approved_baseline_recorded", "allowed_delta_respected"],
                "thresholds": {"max_changed_fraction": 0.02},
            },
        }

        result = image_eval.evaluate_image(output_path, spec)

        assert result["status"] == "review_required"
        assert result["metrics"]["edit_delta"]["changed_fraction"] == 0.01
        assert result["metrics"]["edit_delta"]["changed_bbox"] == [4, 5, 5, 6]
        assert gate(result, "edit_baseline_available")["status"] == "pass"
        assert gate(result, "edit_change_fraction_within_limit")["status"] == "pass"
        assert gate(result, "allowed_delta_respected")["status"] == "manual_review"
        assert gate(result, "approved_baseline_recorded")["status"] == "pass"


def test_decode_format_and_size_failures_are_structured():
    with tempfile.TemporaryDirectory() as directory:
        jpeg_path = Path(directory) / "wrong-extension.png"
        corrupt_path = Path(directory) / "corrupt.png"
        save(Image.new("RGB", (12, 8), "white"), jpeg_path, format="JPEG")
        corrupt_path.write_bytes(b"not an image")
        spec = {"output": {"format": "png", "exact_size": "8x8"}}

        mismatch = image_eval.evaluate_image(jpeg_path, spec)
        corrupt = image_eval.evaluate_image(corrupt_path, spec)

        assert mismatch["status"] == "fail"
        assert gate(mismatch, "format_matches")["status"] == "fail"
        assert gate(mismatch, "dimensions_match")["status"] == "fail"
        assert corrupt["status"] == "fail"
        assert corrupt["image"]["error"]["code"] == "IMAGE_DECODE_FAILED"
        assert gate(corrupt, "image_decodes")["status"] == "fail"


def test_source_input_is_not_misreported_as_an_approved_workflow_baseline():
    with tempfile.TemporaryDirectory() as directory:
        baseline_path = Path(directory) / "source.png"
        output_path = Path(directory) / "output.png"
        save(Image.new("RGB", (8, 8), "white"), baseline_path)
        save(Image.new("RGB", (8, 8), "black"), output_path)

        ordinary = image_eval.evaluate_image(
            output_path,
            {
                "task": "edit",
                "output": {"format": "png", "background": "opaque"},
                "references": [{"path": str(baseline_path), "role": "baseline"}],
            },
            baseline_path=baseline_path,
        )
        assert not any(
            item["id"] == "approved_baseline_recorded" for item in ordinary["hard_gates"]
        )

        workflow = image_eval.evaluate_image(
            output_path,
            {
                "task": "edit",
                "output": {"format": "png", "background": "opaque"},
                "references": [{"path": str(baseline_path), "role": "baseline"}],
                "acceptance": {"hard_gates": ["approved_baseline_recorded"]},
            },
            baseline_path=baseline_path,
        )
        assert workflow["status"] == "fail"
        assert gate(workflow, "approved_baseline_recorded")["status"] == "fail"

        identified = image_eval.evaluate_image(
            output_path,
            {
                "task": "edit",
                "output": {"format": "png", "background": "opaque"},
                "constraints": {"approved_baseline": "run_approved_42"},
                "acceptance": {"hard_gates": ["approved_baseline_recorded"]},
            },
            baseline_path=baseline_path,
        )
        assert identified["status"] == "review_required"
        assert gate(identified, "approved_baseline_recorded")["status"] == "manual_review"
        assert gate(identified, "approved_baseline_recorded")["details"]["baseline_id"] == "run_approved_42"


def test_approved_baseline_hash_must_match_the_actual_edit_input():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        approved_path = root / "approved.png"
        draft_path = root / "draft.png"
        output_path = root / "output.png"
        save(Image.new("RGB", (8, 8), "white"), approved_path)
        save(Image.new("RGB", (8, 8), "gray"), draft_path)
        save(Image.new("RGB", (8, 8), "black"), output_path)
        approved_hash = hashlib.sha256(approved_path.read_bytes()).hexdigest()

        hash_only = image_eval.evaluate_image(
            output_path,
            {
                "task": "edit",
                "output": {"format": "png", "background": "opaque"},
                "constraints": {"approved_baseline": f"sha256:{approved_hash}"},
                "acceptance": {"hard_gates": ["approved_baseline_recorded"]},
            },
            baseline_path=approved_path,
        )
        assert gate(hash_only, "approved_baseline_recorded")["status"] == "pass"

        mismatched_hash = image_eval.evaluate_image(
            output_path,
            {
                "task": "edit",
                "output": {"format": "png", "background": "opaque"},
                "constraints": {"approved_baseline": {"path": str(approved_path)}},
                "acceptance": {"hard_gates": ["approved_baseline_recorded"]},
            },
            baseline_path=draft_path,
        )
        assert mismatched_hash["status"] == "fail"
        mismatch_gate = gate(mismatched_hash, "approved_baseline_recorded")
        assert mismatch_gate["status"] == "fail"
        assert "does not match" in mismatch_gate["details"]["error"]


def test_native_image_size_preset_validates_pixel_budget():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "one-k.png"
        save(Image.new("RGB", (1024, 1024), "white"), path)

        matching = image_eval.evaluate_image(
            path,
            {"output": {"format": "png", "image_size": "1K", "background": "opaque"}},
        )
        mismatched = image_eval.evaluate_image(
            path,
            {"output": {"format": "png", "image_size": "4K", "background": "opaque"}},
        )

        assert gate(matching, "native_image_size_matches")["status"] == "pass"
        assert mismatched["status"] == "fail"
        assert gate(mismatched, "native_image_size_matches")["status"] == "fail"


if __name__ == "__main__":
    test_opaque_png_passes_format_dimensions_and_alpha_contract()
    test_derived_transparency_ignores_hidden_matte_and_reports_edge_alpha()
    test_transparent_delivery_rejects_fully_opaque_and_fully_transparent_images()
    test_visible_key_color_residue_fails_derived_delivery()
    test_semantic_and_exact_text_gates_require_manual_review()
    test_edit_delta_is_deterministic_but_allowed_delta_remains_manual()
    test_decode_format_and_size_failures_are_structured()
    test_source_input_is_not_misreported_as_an_approved_workflow_baseline()
    test_approved_baseline_hash_must_match_the_actual_edit_input()
    test_native_image_size_preset_validates_pixel_budget()
    print("ok")
