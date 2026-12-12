"""OpenAI Images API and OpenAI-compatible image adapter."""

import base64
import os

try:
    import model_registry
except ImportError:
    from scripts import model_registry

from .common import http_fetch_bytes, http_json_request, http_multipart_request, join_endpoint

DEFAULT_IMAGE_TIMEOUT_SECONDS = 900
DEFAULT_IMAGE_DOWNLOAD_TIMEOUT_SECONDS = 120
DEFAULT_IMAGE_DOWNLOAD_RETRIES = 2


def request_timeout(config=None, override=None, default=DEFAULT_IMAGE_TIMEOUT_SECONDS):
    if override is not None:
        try:
            return max(1, int(override))
        except (TypeError, ValueError):
            return default
    configured = (config or {}).get("BANANAHUB_IMAGE_TIMEOUT") or os.environ.get("BANANAHUB_IMAGE_TIMEOUT")
    if not configured:
        return default
    try:
        timeout = int(configured)
    except (TypeError, ValueError):
        return default
    return max(1, timeout)


def _image_options(model):
    entry = model_registry.model_entry(model) or {}
    caps = entry.get("capabilities", {})
    name = entry.get("capability_profile_model", model)
    return name, entry.get("family") == "gpt-image", caps


def auth_headers(config, provider_openai="openai", default_provider="google-ai-studio"):
    provider = config.get("BANANAHUB_PROVIDER", default_provider)
    api_key = config.get("OPENAI_API_KEY", "") if provider == provider_openai else config.get("OPENAI_API_KEY") or config.get("GEMINI_API_KEY", "")
    return {"Authorization": f"Bearer {api_key}"}


def headers(config, provider_openai="openai", default_provider="google-ai-studio"):
    return {**auth_headers(config, provider_openai=provider_openai, default_provider=default_provider), "Content-Type": "application/json"}


def provider_base_url(config):
    return config.get("OPENAI_BASE_URL") or config.get("GOOGLE_GEMINI_BASE_URL") or "https://api.openai.com/v1"


def build_generation_payload(
    model,
    prompt,
    aspect_ratio,
    native_image_size=None,
    openai_size=None,
    quality=None,
    background=None,
    output_format=None,
    output_compression=None,
    n=None,
    moderation=None,
    user=None,
    response_format=None,
    provider=None,
):
    is_openai_compatible = provider == "openai-compatible"
    name, gpt_image, caps = _image_options(model)
    payload = {
        "model": model,
        "prompt": prompt,
    }
    warnings = []
    if response_format and caps.get("response_format") is not False:
        payload["response_format"] = response_format
    elif response_format:
        warnings.append(f"`response_format` is omitted because {name} does not accept it.")

    if openai_size:
        payload["size"] = openai_size
    elif not native_image_size and gpt_image:
        aspect_size = {
            "1:1": "1024x1024",
            "3:2": "1536x1024",
            "2:3": "1024x1536",
            "auto": "auto",
        }.get(str(aspect_ratio or "auto").lower())
        if aspect_size:
            payload["size"] = aspect_size
    if quality:
        payload["quality"] = quality
    if background:
        payload["background"] = background
    if output_format:
        payload["output_format"] = output_format
    effective_output_format = output_format
    supports_compression = str(effective_output_format or "png").lower() in {"jpeg", "webp"}
    if output_compression is not None and (not gpt_image or supports_compression):
        payload["output_compression"] = output_compression
    elif output_compression is not None:
        warnings.append(f"`output_compression` is omitted for {name} unless output format is jpeg or webp.")
    if n is not None:
        payload["n"] = n
    if moderation:
        payload["moderation"] = moderation
    if user:
        payload["user"] = user

    if (
        is_openai_compatible
        and aspect_ratio
        and aspect_ratio != "1:1"
        and not openai_size
        and "size" not in payload
    ):
        warnings.append(
            "Aspect ratio is not injected into a generic OpenAI-compatible request; use --openai-size or endpoint-specific configuration."
        )

    if native_image_size:
        size_map = {
            "1K": "1024x1024",
            "2K": "2048x2048",
            "4K": "4096x4096",
        }
        if is_openai_compatible:
            warnings.append(
                f"`--image-size {native_image_size}` is not mapped for a generic OpenAI-compatible endpoint; use --openai-size."
            )
        elif aspect_ratio and aspect_ratio != "1:1":
            warnings.append(
                f"`--image-size {native_image_size}` is ignored for OpenAI generation when aspect ratio is not 1:1."
            )
        elif not openai_size:
            payload["size"] = size_map[native_image_size]

    return payload, warnings


def extract_images(
    response,
    download_timeout=DEFAULT_IMAGE_DOWNLOAD_TIMEOUT_SECONDS,
    download_retries=DEFAULT_IMAGE_DOWNLOAD_RETRIES,
):
    items = response.get("data") if isinstance(response, dict) else None
    if not isinstance(items, list) or not items:
        return [], "No image generated. The endpoint returned an empty response."

    images = []
    errors = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            errors.append(f"Image {index}: invalid payload item.")
            continue
        b64_json = item.get("b64_json")
        if b64_json:
            try:
                images.append(base64.b64decode(b64_json))
            except Exception as exc:
                errors.append(f"Image {index}: failed to decode image bytes: {exc}")
            continue
        image_url = item.get("url")
        if image_url:
            try:
                image_bytes = http_fetch_bytes(
                    image_url,
                    timeout=download_timeout,
                    retries=download_retries,
                )
                if not image_bytes:
                    raise RuntimeError("download returned an empty response")
                images.append(image_bytes)
            except Exception as exc:
                errors.append(
                    f"Image {index}: generated image download failed after local retries: {exc}"
                )
            continue
        errors.append(f"Image {index}: no image data found in response.")

    if images:
        return images, None
    return [], errors[0] if errors else "No image found in response."


def extract_image_bytes(response):
    images, error = extract_images(response)
    if error:
        return None, error
    return images[0], None


def extract_response_metadata(response, transport_metadata=None):
    """Keep response-level observability fields while excluding image payloads."""
    metadata = dict(transport_metadata or {})
    if not isinstance(response, dict):
        return metadata
    for key in ("id", "created", "usage", "background", "output_format", "quality", "size"):
        if key in response:
            metadata[key] = response[key]
    items = response.get("data")
    if isinstance(items, list):
        metadata["image_count"] = len(items)
        revised_prompts = [
            item.get("revised_prompt")
            for item in items
            if isinstance(item, dict) and item.get("revised_prompt")
        ]
        if revised_prompts:
            metadata["revised_prompts"] = revised_prompts
    return metadata


def list_models(config, resolve_endpoint, canonicalize_model, default_model, provider_openai="openai", default_provider="google-ai-studio"):
    endpoint_resolution = resolve_endpoint(provider_base_url(config))
    payload = http_json_request(
        "GET",
        join_endpoint(endpoint_resolution["resolved_base_url"], "models"),
        headers=headers(config, provider_openai=provider_openai, default_provider=default_provider),
    )
    entries = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []

    models = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        raw_model_id = str(item.get("id", "")).strip()
        if not raw_model_id:
            continue
        model_id = canonicalize_model(raw_model_id.removeprefix("models/"))
        models.append({
            "id": model_id,
            "display_name": model_id,
            "description": f"owned_by={item.get('owned_by', 'unknown')}",
            "default": model_id == default_model,
        })
        if raw_model_id != model_id:
            models[-1]["aliases"] = [raw_model_id]
    return models


def try_generate(
    config,
    model,
    prompt,
    aspect_ratio,
    resolve_endpoint,
    image_size=None,
    openai_size=None,
    quality=None,
    background=None,
    output_format=None,
    output_compression=None,
    n=None,
    moderation=None,
    user=None,
    response_format=None,
    timeout=None,
    provider_openai="openai",
    default_provider="google-ai-studio",
    return_metadata=False,
):
    provider = config.get("BANANAHUB_PROVIDER", default_provider)
    payload, warnings = build_generation_payload(
        model,
        prompt,
        aspect_ratio,
        native_image_size=image_size,
        openai_size=openai_size,
        quality=quality,
        background=background,
        output_format=output_format,
        output_compression=output_compression,
        n=n,
        moderation=moderation,
        user=user,
        response_format=response_format,
        provider=provider,
    )
    endpoint_resolution = resolve_endpoint(provider_base_url(config))
    warnings = endpoint_resolution["warnings"] + warnings
    request_kwargs = {
        "headers": headers(config, provider_openai=provider_openai, default_provider=default_provider),
        "payload": payload,
        "timeout": request_timeout(config, override=timeout),
    }
    endpoint = join_endpoint(endpoint_resolution["resolved_base_url"], "images/generations")
    if return_metadata:
        response, transport_metadata = http_json_request(
            "POST", endpoint, return_metadata=True, **request_kwargs
        )
    else:
        response = http_json_request("POST", endpoint, **request_kwargs)
        transport_metadata = None
    images, error = extract_images(response)
    if return_metadata:
        return images, warnings, error, extract_response_metadata(response, transport_metadata)
    return images, warnings, error


def build_edit_fields(
    model,
    prompt,
    size=None,
    quality=None,
    background=None,
    output_format=None,
    output_compression=None,
    n=None,
    moderation=None,
    input_fidelity=None,
    user=None,
    response_format=None,
):
    name, gpt_image, caps = _image_options(model)
    fields = {
        "model": model,
        "prompt": prompt,
    }
    if response_format and caps.get("response_format") is not False:
        fields["response_format"] = response_format
    if size:
        fields["size"] = size
    if quality:
        fields["quality"] = quality
    if background:
        fields["background"] = background
    if output_format:
        fields["output_format"] = output_format
    supports_compression = str(output_format or "png").lower() in {"jpeg", "webp"}
    if output_compression is not None and (not gpt_image or supports_compression):
        fields["output_compression"] = output_compression
    if n is not None:
        fields["n"] = n
    if moderation:
        fields["moderation"] = moderation
    if input_fidelity and caps.get("input_fidelity") != "fixed_high":
        fields["input_fidelity"] = input_fidelity
    if user:
        fields["user"] = user
    return fields


def build_edit_files(input_path, ref_paths=None, mask_path=None):
    image_paths = [input_path, *(ref_paths or [])]
    image_field = "image[]" if len(image_paths) > 1 else "image"
    files = [{"field": image_field, "path": path} for path in image_paths]
    if mask_path:
        files.append({"field": "mask", "path": mask_path})
    return files


def try_edit(
    config,
    model,
    prompt,
    input_path,
    resolve_endpoint,
    ref_paths=None,
    mask_path=None,
    size=None,
    quality=None,
    background=None,
    output_format=None,
    output_compression=None,
    n=None,
    moderation=None,
    input_fidelity=None,
    user=None,
    response_format=None,
    timeout=None,
    provider_openai="openai",
    default_provider="google-ai-studio",
    return_metadata=False,
):
    endpoint_resolution = resolve_endpoint(provider_base_url(config))
    warnings = list(endpoint_resolution["warnings"])
    name, gpt_image, caps = _image_options(model)
    if response_format and caps.get("response_format") is False:
        warnings.append(f"`response_format` is omitted because {name} does not accept it.")
    if input_fidelity and caps.get("input_fidelity") == "fixed_high":
        warnings.append(f"`input_fidelity` is omitted for {name} because the OpenAI API handles image inputs at high fidelity automatically.")
        input_fidelity = None
    if (
        output_compression is not None
        and gpt_image
        and str(output_format or "png").lower() not in {"jpeg", "webp"}
    ):
        warnings.append(f"`output_compression` is omitted for {name} unless output format is jpeg or webp.")
    fields = build_edit_fields(
        model,
        prompt,
        size=size,
        quality=quality,
        background=background,
        output_format=output_format,
        output_compression=output_compression,
        n=n,
        moderation=moderation,
        input_fidelity=input_fidelity,
        user=user,
        response_format=response_format,
    )
    files = build_edit_files(input_path, ref_paths=ref_paths, mask_path=mask_path)
    request_kwargs = {
        "headers": auth_headers(config, provider_openai=provider_openai, default_provider=default_provider),
        "fields": fields,
        "files": files,
        "timeout": request_timeout(config, override=timeout),
    }
    endpoint = join_endpoint(endpoint_resolution["resolved_base_url"], "images/edits")
    if return_metadata:
        response, transport_metadata = http_multipart_request(
            "POST", endpoint, return_metadata=True, **request_kwargs
        )
    else:
        response = http_multipart_request("POST", endpoint, **request_kwargs)
        transport_metadata = None
    images, error = extract_images(response)
    if return_metadata:
        return images, warnings, error, extract_response_metadata(response, transport_metadata)
    return images, warnings, error
