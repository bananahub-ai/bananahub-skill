"""Shared provider HTTP and image helpers."""

import json
import mimetypes
import random
import time
from http import client as http_client
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib import error as urlerror, request as urlrequest
from uuid import uuid4


_RETRYABLE_HTTP_STATUSES = {408, 409, 425, 429}
_RESPONSE_METADATA_HEADERS = {
    "openai-processing-ms": "processing_ms",
    "x-ratelimit-limit-requests": "rate_limit_requests",
    "x-ratelimit-limit-tokens": "rate_limit_tokens",
    "x-ratelimit-remaining-requests": "rate_limit_remaining_requests",
    "x-ratelimit-remaining-tokens": "rate_limit_remaining_tokens",
    "x-ratelimit-reset-requests": "rate_limit_reset_requests",
    "x-ratelimit-reset-tokens": "rate_limit_reset_tokens",
}


class ProviderHTTPError(RuntimeError):
    """Structured provider error raised for a non-successful HTTP response."""

    def __init__(
        self,
        status_code,
        message,
        *,
        code=None,
        error_type=None,
        request_id=None,
        retry_after=None,
        moderation_details=None,
        retryable=None,
    ):
        self.status_code = int(status_code) if status_code is not None else None
        self.message = str(message)
        self.code = code
        self.error_code = code
        self.type = error_type
        self.error_type = error_type
        self.error = {"code": code, "type": error_type}
        self.request_id = request_id
        self.retry_after = retry_after
        self.moderation_details = moderation_details
        if retryable is None:
            retryable = (
                self.status_code in _RETRYABLE_HTTP_STATUSES
                or self.status_code is not None
                and 500 <= self.status_code <= 599
            )
        self.retryable = bool(retryable)
        super().__init__(f"HTTP {self.status_code}: {self.message}")

    def as_dict(self):
        """Return a JSON-serializable representation suitable for run manifests."""
        return {
            "status_code": self.status_code,
            "error": dict(self.error),
            "message": self.message,
            "request_id": self.request_id,
            "retry_after": self.retry_after,
            "moderation_details": self.moderation_details,
            "retryable": self.retryable,
        }


def join_endpoint(base_url, path):
    """Join a configured base URL with a relative API path."""
    return base_url.rstrip("/") + "/" + path.lstrip("/")


def extract_error_message_from_payload(payload, fallback):
    """Extract a concise error message from a JSON API error payload."""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code")
            if message:
                return str(message)
        if isinstance(error, str) and error.strip():
            return error.strip()
        message = payload.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return fallback


def _header_value(headers, name):
    if headers is None:
        return None
    try:
        value = headers.get(name)
    except (AttributeError, TypeError):
        value = None
    if value is not None:
        return str(value)
    try:
        for key, candidate in headers.items():
            if str(key).lower() == name.lower():
                return str(candidate)
    except (AttributeError, TypeError):
        pass
    return None


def _request_id(headers, payload=None):
    request_id = _header_value(headers, "x-request-id") or _header_value(headers, "request-id")
    if request_id:
        return request_id
    if isinstance(payload, dict):
        request_id = payload.get("request_id")
        if request_id:
            return str(request_id)
        error = payload.get("error")
        if isinstance(error, dict) and error.get("request_id"):
            return str(error["request_id"])
    return None


def _response_status(response):
    status = getattr(response, "status", None)
    if status is None:
        try:
            status = response.getcode()
        except (AttributeError, TypeError):
            return None
    try:
        return int(status)
    except (TypeError, ValueError):
        return status


def response_metadata(response):
    """Extract stable, non-sensitive transport metadata from a response."""
    headers = getattr(response, "headers", None)
    metadata = {
        "status_code": _response_status(response),
        "request_id": _request_id(headers),
        "retry_after": _header_value(headers, "retry-after"),
    }
    for header_name, metadata_name in _RESPONSE_METADATA_HEADERS.items():
        value = _header_value(headers, header_name)
        if value is not None:
            metadata[metadata_name] = value
    return metadata


def _error_payload(exc):
    raw = exc.read()
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _provider_http_error(exc):
    payload = _error_payload(exc)
    fallback = f"{exc.code} {exc.reason}"
    message = extract_error_message_from_payload(payload, fallback)
    error_payload = payload.get("error") if isinstance(payload, dict) else None
    error_payload = error_payload if isinstance(error_payload, dict) else {}
    moderation_details = error_payload.get("moderation_details")
    if moderation_details is None and isinstance(payload, dict):
        moderation_details = payload.get("moderation_details")
    return ProviderHTTPError(
        exc.code,
        message,
        code=error_payload.get("code"),
        error_type=error_payload.get("type"),
        request_id=_request_id(exc.headers, payload),
        retry_after=_header_value(exc.headers, "retry-after"),
        moderation_details=moderation_details,
    )


def _retry_after_seconds(value):
    """Parse Retry-After seconds or an HTTP date, returning None when invalid."""
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        pass
    try:
        retry_at = parsedate_to_datetime(str(value))
    except (TypeError, ValueError, OverflowError):
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())


def _download_retry_delay(exc, retry_index, base_delay, max_delay):
    retry_after = _retry_after_seconds(getattr(exc, "retry_after", None))
    if retry_after is not None:
        return min(float(max_delay), retry_after)
    backoff_ceiling = min(float(max_delay), float(base_delay) * (2 ** retry_index))
    return random.uniform(0.0, max(0.0, backoff_ceiling))


def _network_error_message(exc):
    reason = exc.reason if isinstance(exc, urlerror.URLError) else exc
    return f"Network error: {reason}"


def http_json_request(method, url, headers=None, payload=None, timeout=60, return_metadata=False):
    """Send a JSON HTTP request and parse the JSON response."""
    body = None
    request_headers = dict(headers or {})
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")

    req = urlrequest.Request(url, data=body, headers=request_headers, method=method.upper())
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            response = json.loads(raw.decode("utf-8")) if raw else {}
            if return_metadata:
                return response, response_metadata(resp)
            return response
    except urlerror.HTTPError as exc:
        raise _provider_http_error(exc) from exc
    except urlerror.URLError as exc:
        raise RuntimeError(f"Network error: {exc.reason}") from exc


def http_fetch_bytes(
    url,
    headers=None,
    timeout=60,
    return_metadata=False,
    retries=0,
    retry_base_delay=0.5,
    retry_max_delay=30.0,
):
    """Fetch raw bytes, optionally retrying transient download failures in place."""
    try:
        retries = max(0, int(retries))
    except (TypeError, ValueError):
        retries = 0

    for attempt in range(retries + 1):
        req = urlrequest.Request(url, headers=headers or {}, method="GET")
        try:
            with urlrequest.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                if return_metadata:
                    return body, response_metadata(resp)
                return body
        except urlerror.HTTPError as exc:
            error = _provider_http_error(exc)
            if attempt >= retries or not error.retryable:
                raise error from exc
            time.sleep(
                _download_retry_delay(
                    error,
                    attempt,
                    retry_base_delay,
                    retry_max_delay,
                )
            )
        except (urlerror.URLError, http_client.HTTPException, OSError) as exc:
            if attempt >= retries:
                raise RuntimeError(_network_error_message(exc)) from exc
            time.sleep(
                _download_retry_delay(
                    exc,
                    attempt,
                    retry_base_delay,
                    retry_max_delay,
                )
            )


def http_multipart_request(
    method,
    url,
    headers=None,
    fields=None,
    files=None,
    timeout=120,
    return_metadata=False,
):
    """Send a multipart/form-data request and parse JSON response."""
    boundary = f"----bananahub-{uuid4().hex}"
    body = bytearray()

    for name, value in (fields or {}).items():
        if value is None:
            continue
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        body.extend(str(value).encode("utf-8"))
        body.extend(b"\r\n")

    for item in files or []:
        field_name = item["field"]
        path = Path(item["path"])
        filename = path.name
        content_type = item.get("content_type") or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
        )
        body.extend(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        body.extend(path.read_bytes())
        body.extend(b"\r\n")

    body.extend(f"--{boundary}--\r\n".encode("utf-8"))
    request_headers = dict(headers or {})
    request_headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    req = urlrequest.Request(url, data=bytes(body), headers=request_headers, method=method.upper())
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            response = json.loads(raw.decode("utf-8")) if raw else {}
            if return_metadata:
                return response, response_metadata(resp)
            return response
    except urlerror.HTTPError as exc:
        raise _provider_http_error(exc) from exc
    except urlerror.URLError as exc:
        raise RuntimeError(f"Network error: {exc.reason}") from exc
