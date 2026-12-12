#!/usr/bin/env python3
import base64
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

spec = importlib.util.spec_from_file_location(
    "providers.openai_images", ROOT / "scripts" / "providers" / "openai_images.py"
)
openai_images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(openai_images)


def test_build_generation_payload_maps_image_size_and_options():
    payload, warnings = openai_images.build_generation_payload(
        "gpt-image-2",
        "a clean product photo",
        "1:1",
        native_image_size="2K",
        quality="high",
        background="transparent",
        output_format="png",
        output_compression=80,
    )

    assert warnings == [
        "`output_compression` is omitted for gpt-image-2 unless output format is jpeg or webp."
    ]
    assert payload == {
        "model": "gpt-image-2",
        "prompt": "a clean product photo",
        "size": "2048x2048",
        "quality": "high",
        "background": "transparent",
        "output_format": "png",
    }


def test_build_generation_payload_prefers_explicit_openai_size_for_compatible_gateway():
    payload, warnings = openai_images.build_generation_payload(
        "gpt-image-2",
        "wide banner",
        "16:9",
        native_image_size="4K",
        openai_size="1536x1024",
        provider="openai-compatible",
    )

    assert payload["size"] == "1536x1024"
    assert warnings == [
        "`--image-size 4K` is not mapped for a generic OpenAI-compatible endpoint; use --openai-size."
    ]
    assert "extra_body" not in payload


def test_build_generation_payload_maps_official_gpt_image_aspects():
    wide, wide_warnings = openai_images.build_generation_payload(
        "gpt-image-2",
        "wide composition",
        "3:2",
        provider="openai",
    )
    tall, tall_warnings = openai_images.build_generation_payload(
        "gpt-image-2",
        "tall composition",
        "2:3",
        provider="openai",
    )
    compatible, compatible_warnings = openai_images.build_generation_payload(
        "gpt-image-2",
        "proxied wide composition",
        "3:2",
        provider="openai-compatible",
    )
    generic, generic_warnings = openai_images.build_generation_payload(
        "vendor-image-model",
        "vendor-specific wide composition",
        "3:2",
        provider="openai-compatible",
    )

    assert wide["size"] == "1536x1024"
    assert tall["size"] == "1024x1536"
    assert compatible["size"] == "1536x1024"
    assert "size" not in generic
    assert wide_warnings == []
    assert tall_warnings == []
    assert compatible_warnings == []
    assert any("not injected" in warning for warning in generic_warnings)


def test_build_generation_payload_for_gpt_image_omits_response_format_and_keeps_n():
    payload, warnings = openai_images.build_generation_payload(
        "gpt-image-2",
        "a matched icon set",
        "1:1",
        openai_size="1024x1024",
        n=3,
        moderation="low",
        user="user-123",
        provider="openai",
    )

    assert warnings == []
    assert payload == {
        "model": "gpt-image-2",
        "prompt": "a matched icon set",
        "size": "1024x1024",
        "n": 3,
        "moderation": "low",
        "user": "user-123",
    }
    assert "response_format" not in payload
    assert "extra_body" not in payload


def test_build_generation_payload_enforces_gpt_image_2_response_and_compression_rules():
    payload, warnings = openai_images.build_generation_payload(
        "gpt-image-2-2026-06-30",
        "a product cutout",
        "1:1",
        output_format="jpeg",
        output_compression=72,
        response_format="b64_json",
        provider="openai",
    )

    assert payload["output_format"] == "jpeg"
    assert payload["output_compression"] == 72
    assert "response_format" not in payload
    assert warnings == ["`response_format` is omitted because gpt-image-2 does not accept it."]


def test_try_generate_posts_to_images_generations():
    calls = []
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "payload": payload,
                "timeout": timeout,
            }
        )
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error = openai_images.try_generate(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "gpt-image-2",
            "draw a precise icon",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            openai_size="1024x1024",
        )
    finally:
        openai_images.http_json_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["method"] == "POST"
    assert calls[0]["url"] == "https://api.openai.com/v1/images/generations"
    assert calls[0]["headers"]["Authorization"] == "Bearer test-key"
    assert calls[0]["payload"]["size"] == "1024x1024"
    assert "response_format" not in calls[0]["payload"]
    assert calls[0]["timeout"] == 900


def test_try_generate_can_return_transport_and_response_metadata():
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")
    calls = []

    def fake_http_json_request(method, url, headers, payload=None, timeout=None, return_metadata=False):
        calls.append({"return_metadata": return_metadata})
        response = {
            "id": "img_response_123",
            "created": 1770000000,
            "usage": {"total_tokens": 321},
            "quality": "high",
            "size": "1024x1024",
            "data": [{"b64_json": encoded, "revised_prompt": "A precise icon."}],
        }
        return response, {"status_code": 200, "request_id": "req_123", "retry_after": None}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error, metadata = openai_images.try_generate(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "gpt-image-2",
            "draw a precise icon",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            return_metadata=True,
        )
    finally:
        openai_images.http_json_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls == [{"return_metadata": True}]
    assert metadata == {
        "status_code": 200,
        "request_id": "req_123",
        "retry_after": None,
        "id": "img_response_123",
        "created": 1770000000,
        "usage": {"total_tokens": 321},
        "quality": "high",
        "size": "1024x1024",
        "image_count": 1,
        "revised_prompts": ["A precise icon."],
    }


def test_url_download_failure_does_not_reissue_generation_and_keeps_response_metadata():
    generation_calls = []
    download_calls = []

    def fake_http_json_request(
        method,
        url,
        headers,
        payload=None,
        timeout=None,
        return_metadata=False,
    ):
        generation_calls.append(url)
        response = {
            "id": "img_response_url",
            "data": [{"url": "https://cdn.example.com/generated.png"}],
        }
        return response, {
            "status_code": 200,
            "request_id": "req_generation",
            "retry_after": None,
        }

    def fake_http_fetch_bytes(url, timeout=None, retries=0):
        download_calls.append(
            {"url": url, "timeout": timeout, "retries": retries}
        )
        raise RuntimeError("Network error: connection reset after retries")

    original_request = openai_images.http_json_request
    original_fetch = openai_images.http_fetch_bytes
    openai_images.http_json_request = fake_http_json_request
    openai_images.http_fetch_bytes = fake_http_fetch_bytes
    try:
        images, warnings, error, metadata = openai_images.try_generate(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "dall-e-3",
            "draw a precise icon",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            response_format="url",
            return_metadata=True,
        )
    finally:
        openai_images.http_json_request = original_request
        openai_images.http_fetch_bytes = original_fetch

    assert images == []
    assert warnings == []
    assert error == (
        "Image 1: generated image download failed after local retries: "
        "Network error: connection reset after retries"
    )
    assert generation_calls == ["https://api.openai.com/v1/images/generations"]
    assert download_calls == [
        {
            "url": "https://cdn.example.com/generated.png",
            "timeout": 120,
            "retries": 2,
        }
    ]
    assert metadata == {
        "status_code": 200,
        "request_id": "req_generation",
        "retry_after": None,
        "id": "img_response_url",
        "image_count": 1,
    }


def test_try_generate_allows_timeout_override():
    calls = []
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append({"timeout": timeout})
        return {"data": [{"b64_json": encoded}]}

    original_request = openai_images.http_json_request
    original_timeout = os.environ.get("BANANAHUB_IMAGE_TIMEOUT")
    openai_images.http_json_request = fake_http_json_request
    os.environ["BANANAHUB_IMAGE_TIMEOUT"] = "42"
    try:
        result, warnings, error = openai_images.try_generate(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "gpt-image-2",
            "draw a precise icon",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
        )
    finally:
        openai_images.http_json_request = original_request
        if original_timeout is None:
            os.environ.pop("BANANAHUB_IMAGE_TIMEOUT", None)
        else:
            os.environ["BANANAHUB_IMAGE_TIMEOUT"] = original_timeout

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["timeout"] == 42


def test_try_generate_prefers_call_timeout_over_env():
    calls = []
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append({"timeout": timeout})
        return {"data": [{"b64_json": encoded}]}

    original_request = openai_images.http_json_request
    original_timeout = os.environ.get("BANANAHUB_IMAGE_TIMEOUT")
    openai_images.http_json_request = fake_http_json_request
    os.environ["BANANAHUB_IMAGE_TIMEOUT"] = "42"
    try:
        result, warnings, error = openai_images.try_generate(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "gpt-image-2",
            "draw a precise icon",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            timeout=77,
        )
    finally:
        openai_images.http_json_request = original_request
        if original_timeout is None:
            os.environ.pop("BANANAHUB_IMAGE_TIMEOUT", None)
        else:
            os.environ["BANANAHUB_IMAGE_TIMEOUT"] = original_timeout

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["timeout"] == 77


def test_try_generate_openai_compatible_uses_gateway_safe_defaults():
    calls = []
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "payload": payload,
                "timeout": timeout,
            }
        )
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error = openai_images.try_generate(
            {
                "BANANAHUB_PROVIDER": "openai-compatible",
                "GEMINI_API_KEY": "test-key",
                "OPENAI_BASE_URL": "https://token.bigfish.space/v1",
            },
            "gpt-image-2",
            "Create a tiny cute robot sticker on a plain white background.",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
        )
    finally:
        openai_images.http_json_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["url"] == "https://token.bigfish.space/v1/images/generations"
    assert calls[0]["headers"]["Authorization"] == "Bearer test-key"
    assert calls[0]["payload"] == {
        "model": "gpt-image-2",
        "prompt": "Create a tiny cute robot sticker on a plain white background.",
        "size": "1024x1024",
    }
    assert "response_format" not in calls[0]["payload"]


def test_try_generate_openai_compatible_prefers_openai_api_key_when_available():
    calls = []
    encoded = base64.b64encode(b"fake-png").decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append({"headers": headers})
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error = openai_images.try_generate(
            {
                "BANANAHUB_PROVIDER": "openai-compatible",
                "OPENAI_API_KEY": "openai-compatible-key",
                "GEMINI_API_KEY": "gemini-key",
                "OPENAI_BASE_URL": "https://token.bigfish.space/v1",
            },
            "gpt-image-2",
            "Create a tiny cute robot sticker on a plain white background.",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
        )
    finally:
        openai_images.http_json_request = original

    assert result == [b"fake-png"]
    assert warnings == []
    assert error is None
    assert calls[0]["headers"]["Authorization"] == "Bearer openai-compatible-key"


def test_try_generate_openai_compatible_preserves_explicit_size():
    calls = []
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append({"payload": payload})
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error = openai_images.try_generate(
            {
                "BANANAHUB_PROVIDER": "openai-compatible",
                "GEMINI_API_KEY": "test-key",
                "OPENAI_BASE_URL": "https://token.bigfish.space/v1",
            },
            "gpt-image-2",
            "Create a tiny cute robot sticker on a plain white background.",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            openai_size="1024x1024",
        )
    finally:
        openai_images.http_json_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["payload"]["size"] == "1024x1024"
    assert "quality" not in calls[0]["payload"]
    assert "output_format" not in calls[0]["payload"]
    assert "response_format" not in calls[0]["payload"]


def test_try_generate_openai_compatible_preserves_explicit_quality_and_format():
    calls = []
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append({"payload": payload})
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error = openai_images.try_generate(
            {
                "BANANAHUB_PROVIDER": "openai-compatible",
                "GEMINI_API_KEY": "test-key",
                "OPENAI_BASE_URL": "https://token.bigfish.space/v1",
            },
            "gpt-image-2",
            "Create a tiny cute robot sticker on a plain white background.",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            quality="high",
            output_format="webp",
        )
    finally:
        openai_images.http_json_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["payload"]["size"] == "1024x1024"
    assert calls[0]["payload"]["quality"] == "high"
    assert calls[0]["payload"]["output_format"] == "webp"
    assert "response_format" not in calls[0]["payload"]


def test_try_generate_returns_multiple_images():
    calls = []
    images = [b"first", b"second"]
    encoded = [base64.b64encode(item).decode("ascii") for item in images]

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append({"payload": payload})
        return {"data": [{"b64_json": encoded[0]}, {"b64_json": encoded[1]}]}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error = openai_images.try_generate(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "gpt-image-2",
            "draw two variants",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            n=2,
        )
    finally:
        openai_images.http_json_request = original

    assert result == images
    assert warnings == []
    assert error is None
    assert calls[0]["payload"]["n"] == 2


def test_try_generate_preserves_explicit_response_format():
    calls = []
    image_bytes = b"fake-png"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_json_request(method, url, headers, payload=None, timeout=None):
        calls.append({"payload": payload})
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_json_request
    openai_images.http_json_request = fake_http_json_request
    try:
        result, warnings, error = openai_images.try_generate(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "dall-e-3",
            "draw a precise icon",
            "1:1",
            openai_images.resolve_openai_endpoint_for_test,
            response_format="b64_json",
        )
    finally:
        openai_images.http_json_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["payload"]["response_format"] == "b64_json"


def test_try_edit_posts_multipart_with_mask_and_refs():
    calls = []
    image_bytes = b"edited"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_multipart_request(method, url, headers, fields, files, timeout=None):
        calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "fields": fields,
                "files": files,
                "timeout": timeout,
            }
        )
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_multipart_request
    openai_images.http_multipart_request = fake_http_multipart_request
    try:
        result, warnings, error = openai_images.try_edit(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "gpt-image-2",
            "replace background",
            "input.png",
            openai_images.resolve_openai_endpoint_for_test,
            ref_paths=["ref.png"],
            mask_path="mask.png",
            size="1024x1024",
            quality="high",
            output_format="webp",
            output_compression=70,
            n=2,
            moderation="low",
            user="user-123",
        )
    finally:
        openai_images.http_multipart_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["url"] == "https://api.openai.com/v1/images/edits"
    assert calls[0]["fields"] == {
        "model": "gpt-image-2",
        "prompt": "replace background",
        "size": "1024x1024",
        "quality": "high",
        "output_format": "webp",
        "output_compression": 70,
        "n": 2,
        "moderation": "low",
        "user": "user-123",
    }
    assert calls[0]["files"] == [
        {"field": "image[]", "path": "input.png"},
        {"field": "image[]", "path": "ref.png"},
        {"field": "mask", "path": "mask.png"},
    ]
    assert calls[0]["timeout"] == 900


def test_try_edit_enforces_gpt_image_2_fixed_options_and_returns_metadata():
    image_bytes = b"edited"
    encoded = base64.b64encode(image_bytes).decode("ascii")
    calls = []

    def fake_http_multipart_request(
        method,
        url,
        headers,
        fields,
        files,
        timeout=None,
        return_metadata=False,
    ):
        calls.append({"fields": fields, "return_metadata": return_metadata})
        response = {
            "created": 1770000001,
            "usage": {"total_tokens": 456},
            "output_format": "png",
            "data": [{"b64_json": encoded}],
        }
        return response, {"status_code": 200, "request_id": "req_edit", "retry_after": None}

    original = openai_images.http_multipart_request
    openai_images.http_multipart_request = fake_http_multipart_request
    try:
        result, warnings, error, metadata = openai_images.try_edit(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "gpt-image-2",
            "remove the background",
            "input.png",
            openai_images.resolve_openai_endpoint_for_test,
            output_format="png",
            output_compression=80,
            input_fidelity="low",
            response_format="b64_json",
            return_metadata=True,
        )
    finally:
        openai_images.http_multipart_request = original

    assert result == [image_bytes]
    assert error is None
    assert warnings == [
        "`response_format` is omitted because gpt-image-2 does not accept it.",
        "`input_fidelity` is omitted for gpt-image-2 because the OpenAI API handles image inputs at high fidelity automatically.",
        "`output_compression` is omitted for gpt-image-2 unless output format is jpeg or webp.",
    ]
    assert calls == [
        {
            "fields": {
                "model": "gpt-image-2",
                "prompt": "remove the background",
                "output_format": "png",
            },
            "return_metadata": True,
        }
    ]
    assert metadata == {
        "status_code": 200,
        "request_id": "req_edit",
        "retry_after": None,
        "created": 1770000001,
        "usage": {"total_tokens": 456},
        "output_format": "png",
        "image_count": 1,
    }


def test_try_edit_single_image_uses_plain_image_field_without_response_format_by_default():
    calls = []
    image_bytes = b"edited"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_multipart_request(method, url, headers, fields, files, timeout=None):
        calls.append({"fields": fields, "files": files})
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_multipart_request
    openai_images.http_multipart_request = fake_http_multipart_request
    try:
        result, warnings, error = openai_images.try_edit(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "dall-e-2",
            "replace background",
            "input.png",
            openai_images.resolve_openai_endpoint_for_test,
        )
    finally:
        openai_images.http_multipart_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert "response_format" not in calls[0]["fields"]
    assert calls[0]["files"] == [{"field": "image", "path": "input.png"}]


def test_try_edit_preserves_explicit_response_format():
    calls = []
    image_bytes = b"edited"
    encoded = base64.b64encode(image_bytes).decode("ascii")

    def fake_http_multipart_request(method, url, headers, fields, files, timeout=None):
        calls.append({"fields": fields, "files": files})
        return {"data": [{"b64_json": encoded}]}

    original = openai_images.http_multipart_request
    openai_images.http_multipart_request = fake_http_multipart_request
    try:
        result, warnings, error = openai_images.try_edit(
            {"BANANAHUB_PROVIDER": "openai", "OPENAI_API_KEY": "test-key"},
            "dall-e-2",
            "replace background",
            "input.png",
            openai_images.resolve_openai_endpoint_for_test,
            response_format="b64_json",
        )
    finally:
        openai_images.http_multipart_request = original

    assert result == [image_bytes]
    assert warnings == []
    assert error is None
    assert calls[0]["fields"]["response_format"] == "b64_json"


def resolve_openai_endpoint_for_test(base_url):
    return {"configured_base_url": base_url, "resolved_base_url": base_url, "warnings": []}


openai_images.resolve_openai_endpoint_for_test = resolve_openai_endpoint_for_test


if __name__ == "__main__":
    test_build_generation_payload_maps_image_size_and_options()
    test_build_generation_payload_prefers_explicit_openai_size_for_compatible_gateway()
    test_build_generation_payload_maps_official_gpt_image_aspects()
    test_build_generation_payload_for_gpt_image_omits_response_format_and_keeps_n()
    test_build_generation_payload_enforces_gpt_image_2_response_and_compression_rules()
    test_try_generate_posts_to_images_generations()
    test_try_generate_can_return_transport_and_response_metadata()
    test_url_download_failure_does_not_reissue_generation_and_keeps_response_metadata()
    test_try_generate_allows_timeout_override()
    test_try_generate_prefers_call_timeout_over_env()
    test_try_generate_openai_compatible_uses_gateway_safe_defaults()
    test_try_generate_openai_compatible_prefers_openai_api_key_when_available()
    test_try_generate_openai_compatible_preserves_explicit_size()
    test_try_generate_openai_compatible_preserves_explicit_quality_and_format()
    test_try_generate_returns_multiple_images()
    test_try_generate_preserves_explicit_response_format()
    test_try_edit_posts_multipart_with_mask_and_refs()
    test_try_edit_enforces_gpt_image_2_fixed_options_and_returns_metadata()
    test_try_edit_single_image_uses_plain_image_field_without_response_format_by_default()
    test_try_edit_preserves_explicit_response_format()
    print("ok")
