#!/usr/bin/env python3
import argparse
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
module_spec = importlib.util.spec_from_file_location(
    "bananahub", ROOT / "scripts" / "bananahub.py"
)
bananahub = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(bananahub)


def encode_png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def matte_asset():
    image = Image.new("RGB", (32, 32), (0, 255, 0))
    ImageDraw.Draw(image).rectangle((8, 8, 23, 23), fill=(220, 30, 40))
    return encode_png(image)


def invalid_matte_asset():
    image = Image.new("RGB", (32, 32), (0, 255, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((16, 0, 31, 31), fill=(0, 0, 255))
    draw.rectangle((8, 8, 23, 23), fill=(220, 30, 40))
    return encode_png(image)


def test_save_preserves_provider_bytes_when_format_and_size_already_match():
    with tempfile.TemporaryDirectory() as directory:
        source = io.BytesIO()
        Image.new("RGB", (32, 32), (40, 90, 180)).save(
            source,
            format="JPEG",
            quality=92,
            subsampling=0,
        )
        provider_bytes = source.getvalue()
        output_path = Path(directory) / "result.jpg"

        image = bananahub._save_image_bytes(
            provider_bytes,
            output_path,
            output_format="jpeg",
            output_compression=92,
        )

        assert image.size == (32, 32)
        assert output_path.read_bytes() == provider_bytes


def command_args(command="generate", **overrides):
    values = {
        "prompt": "Create one isolated red product.",
        "config": None,
        "provider": None,
        "model": "gpt-image-2",
        "aspect": "1:1",
        "image_size": None,
        "resize": None,
        "size": None,
        "output": None,
        "save_prompt": False,
        "prompt_output": None,
        "no_fallback": True,
        "openai_size": None,
        "n": None,
        "quality": None,
        "background": "transparent",
        "output_format": "png",
        "output_compression": None,
        "moderation": None,
        "input_fidelity": None,
        "response_format": None,
        "timeout": None,
        "user": None,
        "template_id": None,
        "template_repo": None,
        "template_distribution": None,
        "template_source": None,
        "no_telemetry": True,
        "dry_run": False,
        "retries": 0,
        "quality_retries": 0,
        "spec": None,
        "target_use": "test",
        "privacy": "internal",
        "exact_text": None,
        "must_keep": None,
        "must_avoid": None,
        "approved_baseline": None,
        "allowed_delta": None,
        "acceptance_gate": None,
        "transparency_mode": "derived-solid-key",
        "matte_color": "#00FF00",
        "matte_tolerance": 0,
        "matte_feather": 0,
        "manifest": None,
        "no_manifest": False,
        "save_manifest": True,
        "strict_acceptance": False,
        "input": None,
        "mask": None,
        "ref": [],
        "ref_role": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def capture_command(callable_, args):
    output = io.StringIO()
    exit_code = 0
    with contextlib.redirect_stdout(output):
        try:
            callable_(args)
        except SystemExit as exc:
            exit_code = exc.code
    payload = json.loads(output.getvalue().strip().splitlines()[-1])
    return exit_code, payload


def test_gpt_image_2_delivers_transparency_through_postprocess_and_manifest():
    with tempfile.TemporaryDirectory() as directory:
        output_path = Path(directory) / "cutout.png"
        args = command_args(output=str(output_path))
        calls = []

        def fake_generate(*call_args, **kwargs):
            calls.append({"prompt": call_args[2], "kwargs": kwargs})
            return [matte_asset()], [], None, {"request_id": "req_test", "usage": {"total_tokens": 5}}

        originals = (
            bananahub.load_config,
            bananahub._runtime_support_status,
            bananahub._openai_try_generate,
            bananahub._require_runtime_dependencies,
        )
        bananahub.load_config = lambda config_file=None: {
            "BANANAHUB_PROVIDER": bananahub.PROVIDER_OPENAI,
            "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_OPENAI_REST,
            "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
            "OPENAI_API_KEY": "test-key",
        }
        bananahub._runtime_support_status = lambda config: {
            "provider": bananahub.PROVIDER_OPENAI,
            "transport": bananahub.TRANSPORT_OPENAI_REST,
            "capabilities": {"generate": True},
        }
        bananahub._openai_try_generate = fake_generate
        bananahub._require_runtime_dependencies = lambda runtime_support: None
        try:
            exit_code, payload = capture_command(bananahub.cmd_generate, args)
        finally:
            (
                bananahub.load_config,
                bananahub._runtime_support_status,
                bananahub._openai_try_generate,
                bananahub._require_runtime_dependencies,
            ) = originals

        assert exit_code == 0
        assert payload["status"] == "ok"
        assert payload["delivery"]["transparency_mode"] == "derived-solid-key"
        assert payload["acceptance"]["status"] == "pass"
        assert calls[0]["kwargs"]["background"] is None
        assert calls[0]["kwargs"]["output_format"] == "png"
        assert "#00FF00" in calls[0]["prompt"]
        assert Path(payload["manifest"]).exists()
        with Image.open(output_path) as image:
            assert image.mode == "RGBA"
            assert image.getpixel((0, 0))[3] == 0
            assert image.getpixel((16, 16))[3] == 255
        manifest = json.loads(Path(payload["manifest"]).read_text(encoding="utf-8"))
        assert manifest["status"] == "ok"
        assert manifest["response_metadata"]["request_id"] == "req_test"
        assert manifest["evaluation"]["status"] == "pass"


def test_delivery_failure_retries_generation_and_preserves_attempt_diagnostics():
    with tempfile.TemporaryDirectory() as directory:
        output_path = Path(directory) / "cutout.png"
        output_path.write_bytes(b"existing-output")
        args = command_args(output=str(output_path), retries=0, quality_retries=1)
        responses = [invalid_matte_asset(), matte_asset()]
        calls = []

        def fake_generate(*call_args, **kwargs):
            calls.append(kwargs)
            return [responses[len(calls) - 1]], [], None, {"request_id": f"req_{len(calls)}"}

        originals = (
            bananahub.load_config,
            bananahub._runtime_support_status,
            bananahub._openai_try_generate,
            bananahub._require_runtime_dependencies,
        )
        bananahub.load_config = lambda config_file=None: {
            "BANANAHUB_PROVIDER": bananahub.PROVIDER_OPENAI,
            "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_OPENAI_REST,
            "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
            "OPENAI_API_KEY": "test-key",
        }
        bananahub._runtime_support_status = lambda config: {
            "provider": bananahub.PROVIDER_OPENAI,
            "transport": bananahub.TRANSPORT_OPENAI_REST,
            "capabilities": {"generate": True},
        }
        bananahub._openai_try_generate = fake_generate
        bananahub._require_runtime_dependencies = lambda runtime_support: None
        try:
            exit_code, payload = capture_command(bananahub.cmd_generate, args)
        finally:
            (
                bananahub.load_config,
                bananahub._runtime_support_status,
                bananahub._openai_try_generate,
                bananahub._require_runtime_dependencies,
            ) = originals

        assert exit_code == 0
        assert len(calls) == 2
        assert payload["models_tried"][0]["phase"] == "quality"
        assert payload["models_tried"][0]["status"] == "retrying"
        assert payload["models_tried"][0]["error_details"]["metrics"]
        assert payload["models_tried"][1]["status"] == "succeeded"
        with Image.open(output_path) as delivered:
            assert delivered.getpixel((0, 0))[3] == 0


def test_delivery_failure_without_retry_keeps_existing_output():
    with tempfile.TemporaryDirectory() as directory:
        output_path = Path(directory) / "cutout.png"
        original_bytes = b"existing-output"
        output_path.write_bytes(original_bytes)
        args = command_args(output=str(output_path), retries=0, quality_retries=0)
        originals = (
            bananahub.load_config,
            bananahub._runtime_support_status,
            bananahub._openai_try_generate,
            bananahub._require_runtime_dependencies,
        )
        bananahub.load_config = lambda config_file=None: {
            "BANANAHUB_PROVIDER": bananahub.PROVIDER_OPENAI,
            "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_OPENAI_REST,
            "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
            "OPENAI_API_KEY": "test-key",
        }
        bananahub._runtime_support_status = lambda config: {
            "provider": bananahub.PROVIDER_OPENAI,
            "transport": bananahub.TRANSPORT_OPENAI_REST,
            "capabilities": {"generate": True},
        }
        bananahub._openai_try_generate = lambda *a, **k: (
            [invalid_matte_asset()],
            [],
            None,
            {"request_id": "req_failed_delivery"},
        )
        bananahub._require_runtime_dependencies = lambda runtime_support: None
        try:
            exit_code, payload = capture_command(bananahub.cmd_generate, args)
        finally:
            (
                bananahub.load_config,
                bananahub._runtime_support_status,
                bananahub._openai_try_generate,
                bananahub._require_runtime_dependencies,
            ) = originals

        assert exit_code == 1
        assert payload["models_tried"][0]["phase"] == "quality"
        assert output_path.read_bytes() == original_bytes


def test_retired_model_fails_before_provider_call():
    args = command_args(model="gpt-image-1.5", transparency_mode="native")
    called = []
    originals = (
        bananahub.load_config,
        bananahub._runtime_support_status,
        bananahub._openai_try_generate,
    )
    bananahub.load_config = lambda config_file=None: {
        "BANANAHUB_PROVIDER": bananahub.PROVIDER_OPENAI,
        "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_OPENAI_REST,
        "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
        "OPENAI_API_KEY": "test-key",
    }
    bananahub._runtime_support_status = lambda config: {
        "provider": bananahub.PROVIDER_OPENAI,
        "transport": bananahub.TRANSPORT_OPENAI_REST,
        "capabilities": {"generate": True},
    }
    bananahub._openai_try_generate = lambda *a, **k: called.append(True)
    try:
        exit_code, payload = capture_command(bananahub.cmd_generate, args)
    finally:
        (
            bananahub.load_config,
            bananahub._runtime_support_status,
            bananahub._openai_try_generate,
        ) = originals

    assert exit_code == 1
    assert payload["error_type"] == "capability_validation"
    assert "retired" in payload["error"]
    assert called == []


def test_implicit_default_routes_to_verified_native_model_when_contract_requires_it():
    args = command_args(model=None, transparency_mode="native", dry_run=True, no_fallback=False)
    originals = (
        bananahub.load_config,
        bananahub._runtime_support_status,
    )
    bananahub.load_config = lambda config_file=None: {
        "BANANAHUB_PROVIDER": bananahub.PROVIDER_OPENAI,
        "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_OPENAI_REST,
        "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
        "OPENAI_API_KEY": "test-key",
    }
    bananahub._runtime_support_status = lambda config: {
        "provider": bananahub.PROVIDER_OPENAI,
        "transport": bananahub.TRANSPORT_OPENAI_REST,
        "capabilities": {"generate": True},
    }
    try:
        exit_code, payload = capture_command(bananahub.cmd_generate, args)
    finally:
        (
            bananahub.load_config,
            bananahub._runtime_support_status,
        ) = originals

    assert exit_code == 0
    assert payload["resolved_model"] == "gpt-image-2"
    assert payload["capability_routed_from"] is None
    assert payload["delivery"]["transparency_mode"] == "native"


def test_gemini_edit_with_reference_does_not_exit_during_reference_loading():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        input_path = root / "input.png"
        ref_path = root / "ref.png"
        output_path = root / "edited.png"
        image_bytes = matte_asset()
        input_path.write_bytes(image_bytes)
        ref_path.write_bytes(image_bytes)
        args = command_args(
            command="edit",
            prompt="Keep the subject and make one subtle edit.",
            model="gemini-3.1-flash-image",
            input=str(input_path),
            ref=[str(ref_path)],
            ref_role=["style"],
            output=str(output_path),
            background="opaque",
            transparency_mode="auto",
            matte_color=None,
            no_manifest=True,
        )

        class InlineData:
            data = image_bytes

        class Part:
            inline_data = InlineData()

        originals = (
            bananahub.load_config,
            bananahub._runtime_support_status,
            bananahub.get_client,
            bananahub._try_edit,
            bananahub._require_runtime_dependencies,
        )
        bananahub.load_config = lambda config_file=None: {
            "BANANAHUB_PROVIDER": bananahub.PROVIDER_GOOGLE_AI_STUDIO,
            "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_GENAI,
            "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
            "GEMINI_API_KEY": "test-key",
        }
        bananahub._runtime_support_status = lambda config: {
            "provider": bananahub.PROVIDER_GOOGLE_AI_STUDIO,
            "transport": bananahub.TRANSPORT_GENAI,
            "capabilities": {"edit": True},
        }
        bananahub.get_client = lambda config: object()
        bananahub._try_edit = lambda *a, **k: (
            Part(),
            [],
            None,
            {"response_id": "gemini-edit-response", "usage_metadata": {"total_token_count": 7}},
        )
        bananahub._require_runtime_dependencies = lambda runtime_support: None
        try:
            exit_code, payload = capture_command(bananahub.cmd_edit, args)
        finally:
            (
                bananahub.load_config,
                bananahub._runtime_support_status,
                bananahub.get_client,
                bananahub._try_edit,
                bananahub._require_runtime_dependencies,
            ) = originals

        assert exit_code == 0
        assert payload["status"] == "ok"
        assert payload["total_images"] == 2
        assert payload["ref_images"] == [str(ref_path)]
        assert payload["response_metadata"]["response_id"] == "gemini-edit-response"
        assert output_path.exists()


def test_gemini_final_jpeg_is_local_delivery_not_a_provider_option():
    with tempfile.TemporaryDirectory() as directory:
        output_path = Path(directory) / "result.jpg"
        args = command_args(
            model="gemini-3.1-flash-image",
            output=str(output_path),
            output_format="jpeg",
            output_compression=91,
            background="opaque",
            transparency_mode="auto",
            matte_color=None,
            dry_run=True,
        )
        originals = (
            bananahub.load_config,
            bananahub._runtime_support_status,
        )
        bananahub.load_config = lambda config_file=None: {
            "BANANAHUB_PROVIDER": bananahub.PROVIDER_GOOGLE_AI_STUDIO,
            "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_GENAI,
            "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
            "GEMINI_API_KEY": "test-key",
        }
        bananahub._runtime_support_status = lambda config: {
            "provider": bananahub.PROVIDER_GOOGLE_AI_STUDIO,
            "transport": bananahub.TRANSPORT_GENAI,
            "capabilities": {"generate": True},
        }
        try:
            exit_code, payload = capture_command(bananahub.cmd_generate, args)
        finally:
            (
                bananahub.load_config,
                bananahub._runtime_support_status,
            ) = originals

        assert exit_code == 0
        assert payload["generation_spec"]["output"]["format"] == "jpeg"
        assert payload["generation_spec"]["output"]["provider_format"] is None
        assert payload["provider_options"]["output_format"] is None
        assert payload["provider_options"]["output_compression"] is None


def test_quality_gate_retry_does_not_publish_failed_candidate():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        output_path = root / "cutout.png"
        second_output_path = root / "cutout_2.png"
        original_bytes = b"existing-artifact-must-survive-first-candidate"
        output_path.write_bytes(original_bytes)
        args = command_args(
            output=str(output_path),
            n=2,
            retries=0,
            quality_retries=1,
            no_manifest=False,
        )
        calls = []

        def fake_generate(*call_args, **kwargs):
            calls.append({"prompt": call_args[2], "kwargs": kwargs})
            if len(calls) == 1:
                return [matte_asset()], [], None, {"request_id": "req-first"}
            assert output_path.read_bytes() == original_bytes
            return [matte_asset(), matte_asset()], [], None, {"request_id": "req-second"}

        originals = (
            bananahub.load_config,
            bananahub._runtime_support_status,
            bananahub._openai_try_generate,
            bananahub._require_runtime_dependencies,
        )
        bananahub.load_config = lambda config_file=None: {
            "BANANAHUB_PROVIDER": bananahub.PROVIDER_OPENAI,
            "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_OPENAI_REST,
            "BANANAHUB_AUTH_MODE": bananahub.AUTH_MODE_API_KEY,
            "OPENAI_API_KEY": "test-key",
        }
        bananahub._runtime_support_status = lambda config: {
            "provider": bananahub.PROVIDER_OPENAI,
            "transport": bananahub.TRANSPORT_OPENAI_REST,
            "capabilities": {"generate": True},
        }
        bananahub._openai_try_generate = fake_generate
        bananahub._require_runtime_dependencies = lambda runtime_support: None
        try:
            exit_code, payload = capture_command(bananahub.cmd_generate, args)
        finally:
            (
                bananahub.load_config,
                bananahub._runtime_support_status,
                bananahub._openai_try_generate,
                bananahub._require_runtime_dependencies,
            ) = originals

        assert exit_code == 0
        assert len(calls) == 2
        assert output_path.exists()
        assert second_output_path.exists()
        assert payload["generated_images"] == 2
        assert payload["models_tried"][0]["phase"] == "quality"
        assert payload["models_tried"][0]["status"] == "retrying"
        manifest = json.loads(Path(payload["manifest"]).read_text(encoding="utf-8"))
        assert manifest["response_metadata"]["request_id"] == "req-second"
        assert manifest["retry"]["network_retries_per_model"] == 0
        assert manifest["retry"]["quality_retries_per_model"] == 1


def test_same_format_bytes_are_preserved_without_resize():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = io.BytesIO()
        Image.new("RGB", (19, 13), (23, 67, 149)).save(
            source, format="JPEG", quality=83, subsampling=0
        )
        source_bytes = source.getvalue()
        output_path = root / "preserved.jpg"

        bananahub._save_image_bytes(
            source_bytes,
            output_path,
            output_format="jpeg",
            output_compression=20,
        )

        assert output_path.read_bytes() == source_bytes


def test_multi_image_publish_rolls_back_when_second_replace_fails():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        staged_one = root / ".candidate-1.stage.png"
        staged_two = root / ".candidate-2.stage.png"
        final_one = root / "result.png"
        final_two = root / "result_2.png"
        staged_one.write_bytes(b"new-one")
        staged_two.write_bytes(b"new-two")
        final_one.write_bytes(b"old-one")
        final_two.write_bytes(b"old-two")
        saved = [
            {"path": staged_one, "_final_path": final_one, "image": object()},
            {"path": staged_two, "_final_path": final_two, "image": object()},
        ]

        original_replace = Path.replace
        injected = {"raised": False}

        def failing_second_replace(path, target):
            if (
                Path(path) == staged_two
                and Path(target) == final_two
                and not injected["raised"]
            ):
                injected["raised"] = True
                raise OSError("injected second publish failure")
            return original_replace(path, target)

        Path.replace = failing_second_replace
        try:
            try:
                bananahub._publish_saved_images(saved)
            except OSError as exc:
                assert "second publish failure" in str(exc)
            else:
                raise AssertionError("second publish failure was not propagated")
        finally:
            Path.replace = original_replace

        assert final_one.read_bytes() == b"old-one"
        assert final_two.read_bytes() == b"old-two"
        assert not list(root.glob("*.bananahub-backup"))


def test_transparent_subcommand_removes_known_matte():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        input_path = root / "matte.png"
        output_path = root / "transparent.png"
        input_path.write_bytes(matte_asset())
        args = argparse.Namespace(
            input=str(input_path),
            output=str(output_path),
            matte_color="#00FF00",
            matte_tolerance=0,
            matte_feather=0,
        )

        exit_code, payload = capture_command(bananahub.cmd_transparent, args)

        assert exit_code == 0
        assert payload["status"] == "ok"
        assert payload["delivery"] == "derived-solid-key"
        with Image.open(output_path) as image:
            assert image.getpixel((0, 0))[3] == 0


if __name__ == "__main__":
    test_save_preserves_provider_bytes_when_format_and_size_already_match()
    test_delivery_failure_retries_generation_and_preserves_attempt_diagnostics()
    test_delivery_failure_without_retry_keeps_existing_output()
    test_gpt_image_2_delivers_transparency_through_postprocess_and_manifest()
    test_retired_model_fails_before_provider_call()
    test_implicit_default_routes_to_verified_native_model_when_contract_requires_it()
    test_gemini_edit_with_reference_does_not_exit_during_reference_loading()
    test_gemini_final_jpeg_is_local_delivery_not_a_provider_option()
    test_quality_gate_retry_does_not_publish_failed_candidate()
    test_same_format_bytes_are_preserved_without_resize()
    test_multi_image_publish_rolls_back_when_second_replace_fails()
    test_transparent_subcommand_removes_known_matte()
    print("ok")
