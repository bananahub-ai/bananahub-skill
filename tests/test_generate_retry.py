#!/usr/bin/env python3
import argparse
import contextlib
import http.client
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "bananahub.py"
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("bananahub", MODULE_PATH)
bananahub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bananahub)


class FakeImage:
    width = 64
    height = 64


def build_generate_args(**overrides):
    values = {
        "prompt": "Create a cute robot sticker.",
        "config": None,
        "provider": None,
        "model": "gpt-image-2",
        "aspect": "1:1",
        "image_size": None,
        "resize": None,
        "size": None,
        "output": "/tmp/bananahub-retry-test.png",
        "save_prompt": False,
        "prompt_output": None,
        "no_fallback": True,
        "openai_size": None,
        "n": None,
        "quality": None,
        "background": None,
        "output_format": None,
        "output_compression": None,
        "moderation": None,
        "response_format": None,
        "timeout": None,
        "user": None,
        "template_id": None,
        "template_repo": None,
        "template_distribution": None,
        "template_source": None,
        "no_telemetry": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def run_generate_with_openai_attempts(attempts, args=None, archive_prompt=None):
    config = {
        "BANANAHUB_PROVIDER": bananahub.PROVIDER_OPENAI_COMPATIBLE,
        "BANANAHUB_TRANSPORT": bananahub.TRANSPORT_OPENAI_REST,
        "GEMINI_API_KEY": "test-key",
        "OPENAI_BASE_URL": "https://token.bigfish.space/v1",
    }
    runtime_support = {
        "provider": bananahub.PROVIDER_OPENAI_COMPATIBLE,
        "transport": bananahub.TRANSPORT_OPENAI_REST,
        "capabilities": {"generate": True},
    }
    calls = []

    def fake_openai_try_generate(*call_args, **call_kwargs):
        calls.append({"args": call_args, "kwargs": call_kwargs})
        outcome = attempts[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    originals = {
        "load_config": bananahub.load_config,
        "_runtime_support_status": bananahub._runtime_support_status,
        "_archive_prompt_for_command": bananahub._archive_prompt_for_command,
        "_openai_try_generate": bananahub._openai_try_generate,
        "_require_runtime_dependencies": bananahub._require_runtime_dependencies,
        "_save_png_bytes": bananahub._save_png_bytes,
        "_save_image_sequence_with_delivery": bananahub._save_image_sequence_with_delivery,
    }
    import time

    original_sleep = time.sleep
    bananahub.load_config = lambda config_file=None: dict(config)
    bananahub._runtime_support_status = lambda loaded_config: dict(runtime_support)
    bananahub._archive_prompt_for_command = (
        archive_prompt
        if archive_prompt is not None
        else lambda *call_args, **call_kwargs: None
    )
    bananahub._openai_try_generate = fake_openai_try_generate
    bananahub._require_runtime_dependencies = lambda runtime_support: None
    bananahub._save_png_bytes = lambda image_bytes, output_path, resize_dims=None: FakeImage()
    originals["_evaluate_saved_images"] = bananahub._evaluate_saved_images
    bananahub._evaluate_saved_images = lambda *a, **kw: {"status": "pass", "outputs": []}
    bananahub._save_image_sequence_with_delivery = (
        lambda image_items, output_path, **kwargs: (
            [{"path": output_path, "image": FakeImage()} for _ in image_items],
            [],
        )
    )
    time.sleep = lambda delay: None
    stdout = io.StringIO()
    exit_code = 0
    try:
        with contextlib.redirect_stdout(stdout):
            try:
                bananahub.cmd_generate(args or build_generate_args())
            except SystemExit as system_exit:
                exit_code = system_exit.code
    finally:
        bananahub.load_config = originals["load_config"]
        bananahub._runtime_support_status = originals["_runtime_support_status"]
        bananahub._archive_prompt_for_command = originals["_archive_prompt_for_command"]
        bananahub._openai_try_generate = originals["_openai_try_generate"]
        bananahub._require_runtime_dependencies = originals["_require_runtime_dependencies"]
        bananahub._save_png_bytes = originals["_save_png_bytes"]
        bananahub._evaluate_saved_images = originals["_evaluate_saved_images"]
        bananahub._save_image_sequence_with_delivery = originals[
            "_save_image_sequence_with_delivery"
        ]
        time.sleep = original_sleep

    output = stdout.getvalue().strip()
    payload = json.loads(output.splitlines()[-1]) if output else None
    return exit_code, payload, calls


def test_transient_network_error_retries_once_when_requested():
    exit_code, payload, calls = run_generate_with_openai_attempts(
        [
            RuntimeError("Network error: Remote end closed connection without response"),
            ([b"fake-png"], [], None),
        ], args=build_generate_args(retries=1),
    )

    assert exit_code == 0
    assert payload["status"] == "ok"
    assert payload["actual_model"] == "gpt-image-2"
    assert len(calls) == 2


def test_non_transient_auth_error_does_not_retry():
    exit_code, payload, calls = run_generate_with_openai_attempts(
        [RuntimeError("HTTP 401: invalid_api_key")]
    )

    assert exit_code == 1
    assert payload["status"] == "error"
    assert payload["error"] == "HTTP 401: invalid_api_key"
    assert len(calls) == 1
    assert payload["models_tried"] == [
        {
            "model": "gpt-image-2",
            "attempt": 1,
            "status": "failed",
            "phase": "provider",
            "error": "HTTP 401: invalid_api_key",
            "error_details": {"message": "HTTP 401: invalid_api_key"},
        }
    ]


def test_server_error_detection_includes_transient_network_markers():
    retryable_errors = [
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        RuntimeError("RemoteDisconnected: Remote end closed connection without response"),
        RuntimeError("Network error: Remote end closed connection without response"),
        RuntimeError("Connection reset by peer"),
        RuntimeError("Connection aborted during image generation"),
        TimeoutError("timed out"),
        RuntimeError("HTTP 429: rate_limit_exceeded"),
        RuntimeError("HTTP 503: overloaded"),
    ]
    non_retryable_errors = [
        RuntimeError("HTTP 401: invalid_api_key"),
        RuntimeError("HTTP 403: forbidden"),
        RuntimeError("Content policy violation"),
        RuntimeError("Safety blocked the prompt"),
    ]

    for retryable_error in retryable_errors:
        assert bananahub._is_server_error(retryable_error) is True
    for non_retryable_error in non_retryable_errors:
        assert bananahub._is_server_error(non_retryable_error) is False


def test_prompt_archive_records_the_actual_fallback_prompt():
    with tempfile.TemporaryDirectory() as directory:
        output_path = Path(directory) / "fallback.png"
        prompt_path = Path(directory) / "actual-prompt.md"
        args = build_generate_args(
            output=str(output_path),
            prompt_output=str(prompt_path),
            save_prompt=True,
            no_fallback=False,
            retries=0,
            quality_retries=0,
            background="transparent",
            output_format="png",
            transparency_mode="auto",
            matte_color="#00FF00",
            matte_tolerance=0,
            matte_feather=0,
            no_manifest=True,
        )
        calls = []
        archived = []

        def fake_generate(config, model, prompt, aspect, **kwargs):
            calls.append({"model": model, "prompt": prompt})
            if model == "gpt-image-2":
                raise RuntimeError("HTTP 503: overloaded")
            return [b"provider-image"], [], None, {"request_id": "fallback-request"}

        originals = {
            "load_config": bananahub.load_config,
            "_runtime_support_status": bananahub._runtime_support_status,
            "_openai_try_generate": bananahub._openai_try_generate,
            "_require_runtime_dependencies": bananahub._require_runtime_dependencies,
            "_archive_prompt_for_command": bananahub._archive_prompt_for_command,
            "_save_image_sequence_with_delivery": bananahub._save_image_sequence_with_delivery,
        }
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
        bananahub._archive_prompt_for_command = (
            lambda args, prompt, command, metadata=None: archived.append(
                {"prompt": prompt, "metadata": metadata}
            )
            or prompt_path
        )
        originals["_evaluate_saved_images"] = bananahub._evaluate_saved_images
        bananahub._evaluate_saved_images = lambda *a, **kw: {"status": "pass", "outputs": []}
        bananahub._save_image_sequence_with_delivery = (
            lambda image_items, output_path, **kwargs: (
                [{"path": output_path, "image": FakeImage()}],
                [],
            )
        )
        stdout = io.StringIO()
        exit_code = 0
        try:
            with contextlib.redirect_stdout(stdout):
                try:
                    bananahub.cmd_generate(args)
                except SystemExit as exc:
                    exit_code = exc.code
        finally:
            for name, value in originals.items():
                setattr(bananahub, name, value)

        payload = json.loads(stdout.getvalue().strip().splitlines()[-1])
        assert exit_code == 0
        assert [call["model"] for call in calls] == ["gpt-image-2", "gpt-image-2.6-flare"]
        assert len(archived) == 1
        assert archived[0]["metadata"]["actual_model"] == "gpt-image-2.6-flare"
        assert "Delivery preparation" not in archived[0]["prompt"]
        assert payload["prompt_file"] == str(prompt_path)


def test_provider_refusal_is_recorded_and_archives_the_attempted_prompt():
    with tempfile.TemporaryDirectory() as directory:
        prompt_path = Path(directory) / "refused-prompt.md"
        archived = []
        args = build_generate_args(
            save_prompt=True,
            prompt_output=str(prompt_path),
            retries=0,
            quality_retries=0,
            no_fallback=True,
        )

        def archive_prompt(args, prompt, command, metadata=None):
            archived.append({"prompt": prompt, "metadata": metadata})
            return prompt_path

        exit_code, payload, calls = run_generate_with_openai_attempts(
            [([], ["moderation blocked"], "No image generated by policy.", {"request_id": "req_blocked"})],
            args=args,
            archive_prompt=archive_prompt,
        )

        assert exit_code == 1
        assert len(calls) == 1
        assert len(archived) == 1
        assert archived[0]["prompt"] == "Create a cute robot sticker."
        assert payload["prompt_file"] == str(prompt_path)
        attempt = payload["models_tried"][0]
        assert attempt["status"] == "failed"
        assert attempt["error_details"]["response_metadata"]["request_id"] == "req_blocked"
        assert attempt["error_details"]["warnings"] == ["moderation blocked"]


if __name__ == "__main__":
    test_transient_network_error_retries_once_when_requested()
    test_non_transient_auth_error_does_not_retry()
    test_server_error_detection_includes_transient_network_markers()
    test_prompt_archive_records_the_actual_fallback_prompt()
    test_provider_refusal_is_recorded_and_archives_the_attempted_prompt()
    print("ok")
