"""Gemini image provider adapter."""

from enum import Enum


_SENSITIVE_METADATA_KEYS = {
    "api_key",
    "authorization",
    "content",
    "contents",
    "data",
    "inline_data",
    "prompt",
    "text",
}


def _field(value, name, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _json_safe_metadata(value):
    """Convert SDK metadata models to JSON-safe values without content payloads."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Enum):
        return _json_safe_metadata(value.value)
    if isinstance(value, bytes):
        return "[binary omitted]"
    if isinstance(value, (list, tuple, set)):
        return [_json_safe_metadata(item) for item in value]

    mapping = None
    if isinstance(value, dict):
        mapping = value
    elif callable(getattr(value, "model_dump", None)):
        try:
            mapping = value.model_dump(mode="json", exclude_none=True)
        except TypeError:
            try:
                mapping = value.model_dump(exclude_none=True)
            except Exception:
                mapping = None
        except Exception:
            mapping = None
    if mapping is None and callable(getattr(value, "to_json_dict", None)):
        try:
            mapping = value.to_json_dict()
        except Exception:
            mapping = None
    if mapping is None and hasattr(value, "__dict__"):
        try:
            mapping = vars(value)
        except TypeError:
            mapping = None

    if isinstance(mapping, dict):
        result = {}
        for key, item in mapping.items():
            key_text = str(key)
            if key_text.startswith("_") or key_text.lower() in _SENSITIVE_METADATA_KEYS:
                continue
            result[key_text] = _json_safe_metadata(item)
        return result

    enum_value = getattr(value, "value", None)
    if enum_value is not None and enum_value is not value:
        return _json_safe_metadata(enum_value)
    enum_name = getattr(value, "name", None)
    if isinstance(enum_name, str):
        return enum_name
    return str(value)


def extract_response_metadata(response):
    """Extract stable Gemini observability metadata without generated content."""
    metadata = {}
    response_id = _field(response, "response_id")
    if response_id is not None:
        metadata["response_id"] = _json_safe_metadata(response_id)

    candidates = _field(response, "candidates") or []
    first_candidate = candidates[0] if candidates else None
    if first_candidate is not None:
        finish_reason = _field(first_candidate, "finish_reason")
        if finish_reason is not None:
            metadata["finish_reason"] = _json_safe_metadata(finish_reason)
        safety_ratings = _field(first_candidate, "safety_ratings")
        if safety_ratings is not None:
            metadata["safety_ratings"] = _json_safe_metadata(safety_ratings)

    usage_metadata = _field(response, "usage_metadata")
    if usage_metadata is not None:
        metadata["usage_metadata"] = _json_safe_metadata(usage_metadata)
    return metadata


def try_generate(
    client,
    types_module,
    model,
    prompt,
    aspect_ratio,
    image_size=None,
    return_metadata=False,
):
    """Attempt Gemini image generation with a single model."""
    image_config_kwargs = {"aspect_ratio": aspect_ratio}
    if image_size:
        image_config_kwargs["image_size"] = image_size

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types_module.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types_module.ImageConfig(**image_config_kwargs),
        ),
    )
    metadata = extract_response_metadata(response)
    candidates = _field(response, "candidates") or []
    first_candidate = candidates[0] if candidates else None
    content = _field(first_candidate, "content") if first_candidate is not None else None
    parts = _field(content, "parts") or []

    if not parts:
        result = (
            None,
            "No image generated. The model may have refused the prompt due to content policy.",
        )
        return (*result, metadata) if return_metadata else result

    for part in parts:
        inline_data = getattr(part, "inline_data", None)
        mime_type = _field(inline_data, "mime_type", "")
        if inline_data and str(mime_type).startswith("image/"):
            result = (part, None)
            return (*result, metadata) if return_metadata else result

    text_parts = [_field(part, "text") for part in parts if _field(part, "text")]
    error_msg = "No image in response."
    if text_parts:
        error_msg += f" Model said: {' '.join(text_parts)}"
    result = (None, error_msg)
    return (*result, metadata) if return_metadata else result


def try_edit(
    client,
    types_module,
    model,
    prompt,
    input_images,
    image_size=None,
    return_metadata=False,
):
    """Attempt Gemini image editing with a single model."""
    contents = [prompt] + input_images
    image_config = types_module.ImageConfig(image_size=image_size) if image_size else None
    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types_module.GenerateContentConfig(
            response_modalities=["TEXT", "IMAGE"],
            image_config=image_config,
        ),
    )
    metadata = extract_response_metadata(response)
    candidates = _field(response, "candidates") or []
    first_candidate = candidates[0] if candidates else None
    content = _field(first_candidate, "content") if first_candidate is not None else None
    parts = _field(content, "parts") or []

    if not parts:
        result = (
            None,
            [],
            "No response generated. The model may have refused the prompt due to content policy.",
        )
        return (*result, metadata) if return_metadata else result

    image_part = None
    text_parts = []
    for part in parts:
        inline_data = getattr(part, "inline_data", None)
        mime_type = _field(inline_data, "mime_type", "")
        if inline_data and str(mime_type).startswith("image/"):
            image_part = part
        elif _field(part, "text"):
            text_parts.append(_field(part, "text"))

    if not image_part:
        error_msg = "No image in response."
        if text_parts:
            error_msg += f" Model said: {' '.join(text_parts)}"
        result = (None, text_parts, error_msg)
        return (*result, metadata) if return_metadata else result

    result = (image_part, text_parts, None)
    return (*result, metadata) if return_metadata else result


def validate_mask(source, mask):
    from PIL import Image, ImageOps

    with Image.open(source) as base, Image.open(mask) as selection:
        width, height = ImageOps.exif_transpose(base).size
        if selection.format != "PNG" or selection.size != (width, height):
            raise ValueError("The selected model requires a PNG mask matching the oriented base image size")
        if selection.convert("L").getextrema()[1] <= 127:
            raise ValueError("The selected model requires white pixels in the editable region")
        if ((width + 31) // 32) * ((height + 31) // 32) > 4096:
            raise ValueError("Masked edits exceed the 2K base image budget")
        if min(width, height) < 512 or max(width, height) > 8 * min(width, height):
            raise ValueError("Masked edits require a base of at least 512x512 and at most 8:1")


def interaction(config, model, prompt, options, inputs, mask=None):
    """Use a pinned Interactions revision so transport retries stay under CLI control."""
    import base64
    from PIL import Image
    from .common import http_json_request

    def image_part(path, role=None):
        with Image.open(path) as image:
            mime = Image.MIME[image.format]
        part = {"type": "image", "mime_type": mime, "data": base64.b64encode(path.read_bytes()).decode("ascii")}
        if role:
            part["annotations"] = [{"type": "image_metadata", "reference_type": role}]
        return part

    if mask:
        contents = [image_part(inputs[0], "base_image"), image_part(mask, "mask")]
        contents.extend(image_part(path) for path in inputs[1:])
    else:
        contents = [image_part(path) for path in inputs]
    contents.append({"type": "text", "text": prompt})
    output = {"type": "image", "mime_type": "image/png"}
    for key in ("aspect_ratio", "image_size"):
        if options.get(key) not in (None, "auto", "source"):
            output[key] = options[key]
    if options.get("background") == "transparent":
        output["background"] = options["background"]
    response, metadata = http_json_request(
        "POST", "https://generativelanguage.googleapis.com/v1beta/interactions",
        headers={"x-goog-api-key": config["GEMINI_API_KEY"], "Api-Revision": "2026-05-20"},
        payload={"model": model, "input": contents, "response_modalities": ["image"],
                 "response_format": output, "store": False},
        timeout=300, return_metadata=True,
    )
    for key in ("id", "usage", "status"):
        if key in response:
            metadata[key] = _json_safe_metadata(response[key])
    parts = [part for step in response.get("steps", []) if step.get("type") == "model_output"
             for part in step.get("content", [])]
    images = [base64.b64decode(part["data"], validate=True) for part in parts
              if part.get("type") == "image" and part.get("data")]
    texts = [part["text"] for part in parts if part.get("type") == "text" and part.get("text")]
    error = None
    if not images or response.get("status") in {"failed", "cancelled", "incomplete"}:
        reason = response.get("error") or response.get("status") or "missing image"
        error = f"Gemini Interactions returned no usable image ({reason})"
    return images, [], error, metadata, texts
