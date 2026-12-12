#!/usr/bin/env python3
import importlib.util
import io
import json
import sys
from pathlib import Path
from urllib import error as urlerror

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

spec = importlib.util.spec_from_file_location("providers.common", ROOT / "scripts" / "providers" / "common.py")
common = importlib.util.module_from_spec(spec)
spec.loader.exec_module(common)


class FakeResponse:
    def __init__(self, body=None, status=200, headers=None):
        self.body = body if body is not None else json.dumps({"ok": True}).encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self.body


def test_multipart_request_does_not_force_accept_header(tmp_path=None):
    if tmp_path is None:
        import tempfile

        tmp_dir = tempfile.TemporaryDirectory()
        file_path = Path(tmp_dir.name) / "input.png"
    else:
        tmp_dir = None
        file_path = tmp_path / "input.png"
    file_path.write_bytes(b"fake")
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["headers"] = dict(req.header_items())
        captured["timeout"] = timeout
        return FakeResponse()

    original = common.urlrequest.urlopen
    common.urlrequest.urlopen = fake_urlopen
    try:
        result = common.http_multipart_request(
            "POST",
            "https://example.com/upload",
            headers={"Authorization": "Bearer test"},
            fields={"model": "gpt-image-2"},
            files=[{"field": "image", "path": file_path}],
            timeout=900,
        )
    finally:
        common.urlrequest.urlopen = original
        if tmp_dir is not None:
            tmp_dir.cleanup()

    assert result == {"ok": True}
    assert captured["timeout"] == 900
    assert "Accept" not in captured["headers"]
    assert captured["headers"]["Authorization"] == "Bearer test"
    assert captured["headers"]["Content-type"].startswith("multipart/form-data; boundary=")


def test_success_helpers_return_metadata_only_when_requested(tmp_path=None):
    if tmp_path is None:
        import tempfile

        tmp_dir = tempfile.TemporaryDirectory()
        file_path = Path(tmp_dir.name) / "input.png"
    else:
        tmp_dir = None
        file_path = tmp_path / "input.png"
    file_path.write_bytes(b"fake")
    responses = [
        FakeResponse(
            headers={
                "X-Request-Id": "req_json",
                "OpenAI-Processing-Ms": "123",
                "X-RateLimit-Remaining-Requests": "9",
            }
        ),
        FakeResponse(body=b"image-bytes", headers={"x-request-id": "req_fetch"}),
        FakeResponse(headers={"Request-Id": "req_multipart", "Retry-After": "2"}),
    ]

    def fake_urlopen(req, timeout=None):
        return responses.pop(0)

    original = common.urlrequest.urlopen
    common.urlrequest.urlopen = fake_urlopen
    try:
        json_payload, json_metadata = common.http_json_request(
            "GET", "https://example.com/data", return_metadata=True
        )
        image_bytes, fetch_metadata = common.http_fetch_bytes(
            "https://example.com/image.png", return_metadata=True
        )
        multipart_payload, multipart_metadata = common.http_multipart_request(
            "POST",
            "https://example.com/upload",
            fields={"model": "gpt-image-2"},
            files=[{"field": "image", "path": file_path}],
            return_metadata=True,
        )
    finally:
        common.urlrequest.urlopen = original
        if tmp_dir is not None:
            tmp_dir.cleanup()

    assert json_payload == {"ok": True}
    assert json_metadata == {
        "status_code": 200,
        "request_id": "req_json",
        "retry_after": None,
        "processing_ms": "123",
        "rate_limit_remaining_requests": "9",
    }
    assert image_bytes == b"image-bytes"
    assert fetch_metadata == {
        "status_code": 200,
        "request_id": "req_fetch",
        "retry_after": None,
    }
    assert multipart_payload == {"ok": True}
    assert multipart_metadata == {
        "status_code": 200,
        "request_id": "req_multipart",
        "retry_after": "2",
    }


def test_http_error_preserves_provider_fields_and_retry_metadata():
    payload = {
        "error": {
            "message": "Rate limit reached for images.",
            "type": "requests",
            "code": "rate_limit_exceeded",
            "moderation_details": {"sexual": {"blocked": False}},
        }
    }

    def fake_urlopen(req, timeout=None):
        raise urlerror.HTTPError(
            req.full_url,
            429,
            "Too Many Requests",
            {"X-Request-Id": "req_error", "Retry-After": "3.5"},
            io.BytesIO(json.dumps(payload).encode("utf-8")),
        )

    original = common.urlrequest.urlopen
    common.urlrequest.urlopen = fake_urlopen
    try:
        try:
            common.http_json_request("POST", "https://example.com/images", payload={"prompt": "x"})
            raise AssertionError("expected ProviderHTTPError")
        except common.ProviderHTTPError as exc:
            error = exc
    finally:
        common.urlrequest.urlopen = original

    assert isinstance(error, RuntimeError)
    assert str(error) == "HTTP 429: Rate limit reached for images."
    assert error.status_code == 429
    assert error.code == error.error_code == "rate_limit_exceeded"
    assert error.type == error.error_type == "requests"
    assert error.error == {"code": "rate_limit_exceeded", "type": "requests"}
    assert error.message == "Rate limit reached for images."
    assert error.request_id == "req_error"
    assert error.retry_after == "3.5"
    assert error.moderation_details == {"sexual": {"blocked": False}}
    assert error.retryable is True
    assert error.as_dict() == {
        "status_code": 429,
        "error": {"code": "rate_limit_exceeded", "type": "requests"},
        "message": "Rate limit reached for images.",
        "request_id": "req_error",
        "retry_after": "3.5",
        "moderation_details": {"sexual": {"blocked": False}},
        "retryable": True,
    }


def test_http_error_uses_payload_request_id_and_marks_client_error_non_retryable():
    payload = {
        "request_id": "req_from_body",
        "error": {"message": "Invalid API key", "type": "invalid_request_error", "code": "invalid_api_key"},
    }

    def fake_urlopen(req, timeout=None):
        raise urlerror.HTTPError(
            req.full_url,
            401,
            "Unauthorized",
            {},
            io.BytesIO(json.dumps(payload).encode("utf-8")),
        )

    original = common.urlrequest.urlopen
    common.urlrequest.urlopen = fake_urlopen
    try:
        try:
            common.http_fetch_bytes("https://example.com/image.png")
            raise AssertionError("expected ProviderHTTPError")
        except common.ProviderHTTPError as exc:
            error = exc
    finally:
        common.urlrequest.urlopen = original

    assert error.request_id == "req_from_body"
    assert error.retryable is False
    assert error.status_code == 401
    assert error.code == "invalid_api_key"


def test_fetch_retries_server_error_using_retry_after():
    calls = []
    sleeps = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise urlerror.HTTPError(
                req.full_url,
                503,
                "Service Unavailable",
                {"Retry-After": "1.25", "X-Request-Id": "req_download_failed"},
                io.BytesIO(b""),
            )
        return FakeResponse(
            body=b"downloaded-image",
            headers={"X-Request-Id": "req_download_ok"},
        )

    original_urlopen = common.urlrequest.urlopen
    original_sleep = common.time.sleep
    common.urlrequest.urlopen = fake_urlopen
    common.time.sleep = sleeps.append
    try:
        body, metadata = common.http_fetch_bytes(
            "https://example.com/generated.png",
            retries=2,
            return_metadata=True,
        )
    finally:
        common.urlrequest.urlopen = original_urlopen
        common.time.sleep = original_sleep

    assert body == b"downloaded-image"
    assert calls == [
        "https://example.com/generated.png",
        "https://example.com/generated.png",
    ]
    assert sleeps == [1.25]
    assert metadata["request_id"] == "req_download_ok"


def test_fetch_retries_network_error_with_backoff():
    calls = []
    sleeps = []
    jitter_calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise urlerror.URLError("connection reset")
        return FakeResponse(body=b"downloaded-image")

    def fake_uniform(lower, upper):
        jitter_calls.append((lower, upper))
        return upper / 2

    original_urlopen = common.urlrequest.urlopen
    original_sleep = common.time.sleep
    original_uniform = common.random.uniform
    common.urlrequest.urlopen = fake_urlopen
    common.time.sleep = sleeps.append
    common.random.uniform = fake_uniform
    try:
        body = common.http_fetch_bytes(
            "https://example.com/generated.png",
            retries=1,
            retry_base_delay=0.5,
        )
    finally:
        common.urlrequest.urlopen = original_urlopen
        common.time.sleep = original_sleep
        common.random.uniform = original_uniform

    assert body == b"downloaded-image"
    assert len(calls) == 2
    assert jitter_calls == [(0.0, 0.5)]
    assert sleeps == [0.25]


def test_fetch_does_not_retry_permanent_http_error():
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        raise urlerror.HTTPError(
            req.full_url,
            404,
            "Not Found",
            {},
            io.BytesIO(b""),
        )

    original_urlopen = common.urlrequest.urlopen
    common.urlrequest.urlopen = fake_urlopen
    try:
        try:
            common.http_fetch_bytes(
                "https://example.com/missing.png",
                retries=3,
            )
            raise AssertionError("expected ProviderHTTPError")
        except common.ProviderHTTPError as exc:
            error = exc
    finally:
        common.urlrequest.urlopen = original_urlopen

    assert error.status_code == 404
    assert len(calls) == 1


if __name__ == "__main__":
    test_multipart_request_does_not_force_accept_header()
    test_success_helpers_return_metadata_only_when_requested()
    test_http_error_preserves_provider_fields_and_retry_metadata()
    test_http_error_uses_payload_request_id_and_marks_client_error_non_retryable()
    test_fetch_retries_server_error_using_retry_after()
    test_fetch_retries_network_error_with_backoff()
    test_fetch_does_not_retry_permanent_http_error()
    print("ok")
