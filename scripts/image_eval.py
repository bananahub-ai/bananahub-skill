"""Deterministic, local evaluation for generated image artifacts.

This module intentionally evaluates only properties that can be established
from pixels and the GenerationSpec. Semantic fidelity, exact rendered text,
and aesthetic scores are surfaced as manual review instead of optimistic
passes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    import model_registry
except ImportError:
    from scripts import model_registry

from PIL import Image, ImageChops, ImageOps, ImageStat, UnidentifiedImageError


EVAL_SCHEMA_VERSION = 1
PIXEL_CHANGE_TOLERANCE = 8
DEFAULT_MATTE_RESIDUE_LIMIT = 0.01
ASPECT_RATIO_RELATIVE_TOLERANCE = 0.005
NATIVE_PRESET_PIXEL_TOLERANCE = 0.20
MIN_TRANSPARENT_FRACTION = 0.005
MIN_EDGE_TRANSPARENT_FRACTION = 0.10


def evaluate_image(
    path: str | Path,
    spec: Mapping[str, Any] | str | Path,
    baseline_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate one image against a GenerationSpec and return JSON-safe data.

    ``spec`` may be an in-memory mapping or a JSON file. Relative baseline
    paths are resolved next to a spec file when one was provided, otherwise
    against the current working directory.
    """

    normalized_spec, spec_directory = _load_spec(spec)
    image_path = Path(path)
    result: dict[str, Any] = {
        "schema_version": EVAL_SCHEMA_VERSION,
        "status": "fail",
        "image": {"path": str(image_path), "decoded": False},
        "metrics": {},
        "hard_gates": [],
        "review_items": [],
        "aggregate": {},
    }
    gates: dict[str, dict[str, Any]] = {}

    try:
        decoded = _decode_image(image_path)
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        result["image"]["error"] = {
            "code": "IMAGE_DECODE_FAILED",
            "message": str(exc),
        }
        _add_gate(
            gates,
            "image_decodes",
            "fail",
            "The output could not be decoded as an image.",
            details={"error": str(exc)},
        )
        _add_contract_review_items(result, gates, normalized_spec)
        return _finish_result(result, gates)

    image = decoded["rgba"]
    width, height = image.size
    result["image"].update(
        {
            "decoded": True,
            "format": decoded["format"],
            "mode": decoded["mode"],
            "width": width,
            "height": height,
            "has_alpha_channel": decoded["has_alpha_channel"],
        }
    )
    _add_gate(gates, "image_decodes", "pass", "The output decoded successfully.")

    output = normalized_spec.get("output") or {}
    requirements = normalized_spec.get("capability_requirements") or {}
    delivery = requirements.get("delivery") or {} if isinstance(requirements, Mapping) else {}

    _evaluate_format(gates, result["metrics"], decoded["format"], output)
    _evaluate_dimensions(gates, result["metrics"], image.size, output)
    _evaluate_native_image_size(gates, result["metrics"], image.size, output)

    alpha_metrics = _alpha_metrics(image.getchannel("A"))
    result["metrics"]["alpha"] = alpha_metrics
    result["metrics"]["edge_alpha"] = _edge_alpha_metrics(image.getchannel("A"))

    background = str(output.get("background") or delivery.get("background") or "auto").lower()
    transparent_delivery = background == "transparent"
    opaque_delivery = background == "opaque"
    transparency_mode = str(
        output.get("transparency_mode") or delivery.get("transparency") or "auto"
    ).lower()

    if transparent_delivery:
        transparent_area_ok = alpha_metrics["transparent_fraction"] >= MIN_TRANSPARENT_FRACTION
        edge_transparency_ok = (
            result["metrics"]["edge_alpha"]["transparent_fraction"]
            >= MIN_EDGE_TRANSPARENT_FRACTION
        )
        _add_gate(
            gates,
            "alpha_present",
            "pass" if alpha_metrics["transparent_pixels"] > 0 else "fail",
            (
                "The output contains fully transparent pixels."
                if alpha_metrics["transparent_pixels"] > 0
                else "Transparent delivery was requested, but no pixel is fully transparent."
            ),
            details={"transparent_pixels": alpha_metrics["transparent_pixels"]},
        )
        _add_gate(
            gates,
            "transparent_area_sufficient",
            "pass" if transparent_area_ok else "fail",
            (
                "The transparent area is large enough to represent a background."
                if transparent_area_ok
                else "Too little of the image is fully transparent to verify background removal."
            ),
            details={
                "transparent_fraction": alpha_metrics["transparent_fraction"],
                "minimum": MIN_TRANSPARENT_FRACTION,
            },
        )
        _add_gate(
            gates,
            "transparent_background_reaches_edge",
            "pass" if edge_transparency_ok else "fail",
            (
                "Transparent pixels reach a meaningful part of the image edge."
                if edge_transparency_ok
                else "Transparency does not reach enough of the image edge to verify a removed background."
            ),
            details={
                "edge_transparent_fraction": result["metrics"]["edge_alpha"]["transparent_fraction"],
                "minimum": MIN_EDGE_TRANSPARENT_FRACTION,
            },
        )
        _add_gate(
            gates,
            "visible_content_present",
            "pass" if alpha_metrics["max"] > 0 else "fail",
            (
                "The output contains visible pixels."
                if alpha_metrics["max"] > 0
                else "The output is fully transparent and contains no visible content."
            ),
            details={"max_alpha": alpha_metrics["max"]},
        )
    elif opaque_delivery:
        _add_gate(
            gates,
            "opaque_delivery",
            "pass" if alpha_metrics["min"] == 255 else "fail",
            (
                "Every output pixel is fully opaque."
                if alpha_metrics["min"] == 255
                else "Opaque delivery was requested, but the output contains transparency."
            ),
            details={"min_alpha": alpha_metrics["min"]},
        )

    if transparent_delivery and transparency_mode == "derived-solid-key":
        _evaluate_derived_transparency(gates, result["metrics"], image, output)

    effective_baseline = _resolve_baseline_path(
        normalized_spec, baseline_path, spec_directory
    )
    approved_baseline = _approved_baseline_record(normalized_spec, spec_directory)
    if str(normalized_spec.get("task") or "").lower() == "edit" or effective_baseline:
        _evaluate_edit_delta(
            gates,
            result["metrics"],
            image,
            effective_baseline,
            normalized_spec,
            approved_baseline,
        )

    _add_contract_review_items(result, gates, normalized_spec)
    return _finish_result(result, gates)


def _load_spec(
    spec: Mapping[str, Any] | str | Path,
) -> tuple[dict[str, Any], Path | None]:
    if isinstance(spec, Mapping):
        return dict(spec), None
    spec_path = Path(spec)
    try:
        payload = json.loads(spec_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid GenerationSpec JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("GenerationSpec root must be a JSON object")
    return payload, spec_path.resolve().parent


def _decode_image(path: Path) -> dict[str, Any]:
    with Image.open(path) as source:
        detected_format = _normalize_format(source.format)
        original_mode = source.mode
        has_alpha_channel = "A" in source.getbands() or "transparency" in source.info
        source.load()
        rgba = ImageOps.exif_transpose(source).convert("RGBA")
    return {
        "format": detected_format,
        "mode": original_mode,
        "has_alpha_channel": has_alpha_channel,
        "rgba": rgba,
    }


def _normalize_format(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().lower().lstrip(".")
    aliases = {"jpg": "jpeg", "jpe": "jpeg", "tif": "tiff"}
    return aliases.get(normalized, normalized)


def _evaluate_format(
    gates: dict[str, dict[str, Any]],
    metrics: dict[str, Any],
    actual_format: str | None,
    output: Mapping[str, Any],
) -> None:
    requested = _normalize_format(output.get("format"))
    if not requested or requested == "auto":
        metrics["format"] = {"actual": actual_format, "requested": None}
        return
    matches = actual_format == requested
    metrics["format"] = {
        "actual": actual_format,
        "requested": requested,
        "matches": matches,
    }
    _add_gate(
        gates,
        "format_matches",
        "pass" if matches else "fail",
        (
            f"Decoded format matches the requested {requested.upper()} format."
            if matches
            else f"Decoded format is {actual_format or 'unknown'}, not requested {requested}."
        ),
        details=metrics["format"],
    )


def _evaluate_dimensions(
    gates: dict[str, dict[str, Any]],
    metrics: dict[str, Any],
    actual_size: tuple[int, int],
    output: Mapping[str, Any],
) -> None:
    expected_size, size_source, invalid_size = _requested_exact_size(output)
    actual_width, actual_height = actual_size
    if expected_size:
        matches = actual_size == expected_size
        dimension_metrics = {
            "actual": [actual_width, actual_height],
            "expected": list(expected_size),
            "source": size_source,
            "matches": matches,
        }
        metrics["dimensions"] = dimension_metrics
        _add_gate(
            gates,
            "dimensions_match",
            "pass" if matches else "fail",
            (
                "Output dimensions match the requested final size."
                if matches
                else "Output dimensions do not match the requested final size."
            ),
            details=dimension_metrics,
        )
        return

    if invalid_size is not None:
        dimension_metrics = {
            "actual": [actual_width, actual_height],
            "requested_expression": invalid_size,
            "source": size_source,
            "matches": None,
        }
        metrics["dimensions"] = dimension_metrics
        _add_gate(
            gates,
            "dimensions_match",
            "manual_review",
            "The requested size expression is not machine-readable by the local evaluator.",
            machine_verifiable=False,
            details=dimension_metrics,
        )
        return

    aspect = output.get("aspect_ratio") or output.get("aspect")
    expected_ratio = _parse_aspect_ratio(aspect)
    if expected_ratio:
        actual_ratio = actual_width / actual_height
        relative_error = abs(actual_ratio - expected_ratio) / expected_ratio
        matches = relative_error <= ASPECT_RATIO_RELATIVE_TOLERANCE
        dimension_metrics = {
            "actual": [actual_width, actual_height],
            "requested_aspect_ratio": str(aspect),
            "actual_aspect_ratio": round(actual_ratio, 8),
            "relative_error": round(relative_error, 8),
            "tolerance": ASPECT_RATIO_RELATIVE_TOLERANCE,
            "matches": matches,
        }
        metrics["dimensions"] = dimension_metrics
        _add_gate(
            gates,
            "dimensions_match",
            "pass" if matches else "fail",
            (
                "Output aspect ratio matches the requested ratio."
                if matches
                else "Output aspect ratio does not match the requested ratio."
            ),
            details=dimension_metrics,
        )
    else:
        metrics["dimensions"] = {
            "actual": [actual_width, actual_height],
            "requested": None,
        }


def _requested_exact_size(
    output: Mapping[str, Any],
) -> tuple[tuple[int, int] | None, str | None, Any]:
    for key in ("post_resize", "exact_size", "size"):
        if key not in output or output.get(key) in (None, "", "auto"):
            continue
        value = output.get(key)
        parsed = _parse_size(value)
        return parsed, f"output.{key}", None if parsed else value
    width = output.get("width")
    height = output.get("height")
    if width is not None or height is not None:
        parsed = _parse_size({"width": width, "height": height})
        return parsed, "output.width/height", None if parsed else {"width": width, "height": height}
    return None, None, None


def _evaluate_native_image_size(
    gates: dict[str, dict[str, Any]],
    metrics: dict[str, Any],
    actual_size: tuple[int, int],
    output: Mapping[str, Any],
) -> None:
    preset = str(output.get("image_size") or "").strip().upper()
    if not preset:
        return
    if output.get("post_resize") not in (None, ""):
        _add_gate(
            gates,
            "native_image_size_matches",
            "manual_review",
            "The final artifact was resized, so its pixels cannot prove the provider-native preset.",
            machine_verifiable=False,
            details={
                "preset": preset,
                "post_resize": output.get("post_resize"),
                "actual": list(actual_size),
            },
        )
        return
    edges = model_registry.preset_edges()
    if preset not in edges:
        _add_gate(
            gates,
            "native_image_size_matches",
            "manual_review",
            "The native image-size preset is unknown to the local evaluator.",
            machine_verifiable=False,
            details={"preset": preset, "actual": list(actual_size)},
        )
        return
    expected_pixels = edges[preset] ** 2
    actual_pixels = actual_size[0] * actual_size[1]
    relative_error = abs(actual_pixels - expected_pixels) / expected_pixels
    matches = relative_error <= NATIVE_PRESET_PIXEL_TOLERANCE
    details = {
        "preset": preset,
        "actual": list(actual_size),
        "actual_pixels": actual_pixels,
        "expected_pixels": expected_pixels,
        "relative_error": round(relative_error, 8),
        "tolerance": NATIVE_PRESET_PIXEL_TOLERANCE,
    }
    metrics["native_image_size"] = details
    _add_gate(
        gates,
        "native_image_size_matches",
        "pass" if matches else "fail",
        (
            "Output pixel count matches the requested native image-size preset."
            if matches
            else "Output pixel count does not match the requested native image-size preset."
        ),
        details=details,
    )


def _parse_size(value: Any) -> tuple[int, int] | None:
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(\d+)\s*[xX*×]\s*(\d+)\s*", value)
        if not match:
            return None
        width, height = (int(match.group(1)), int(match.group(2)))
    elif isinstance(value, Mapping):
        width, height = value.get("width"), value.get("height")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) == 2:
        width, height = value
    else:
        return None
    if isinstance(width, bool) or isinstance(height, bool):
        return None
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        return None
    return width, height


def _parse_aspect_ratio(value: Any) -> float | None:
    if value in (None, "", "auto", "source"):
        return None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)\s*", str(value))
    if not match:
        return None
    numerator, denominator = float(match.group(1)), float(match.group(2))
    if numerator <= 0 or denominator <= 0:
        return None
    return numerator / denominator


def _alpha_metrics(alpha: Image.Image) -> dict[str, Any]:
    histogram = alpha.histogram()
    total = alpha.width * alpha.height
    transparent = histogram[0]
    opaque = histogram[255]
    partial = total - transparent - opaque
    minimum, maximum = alpha.getextrema()
    effective_transparency = sum(
        count * (255 - level) for level, count in enumerate(histogram)
    ) / (255 * total)
    return {
        "min": minimum,
        "max": maximum,
        "transparent_pixels": transparent,
        "partially_transparent_pixels": partial,
        "opaque_pixels": opaque,
        "transparent_fraction": round(transparent / total, 8),
        "partially_transparent_fraction": round(partial / total, 8),
        "opaque_fraction": round(opaque / total, 8),
        "effective_transparency_fraction": round(effective_transparency, 8),
    }


def _edge_alpha_metrics(alpha: Image.Image) -> dict[str, Any]:
    width, height = alpha.size
    pixels = alpha.load()
    coordinates = [(x, 0) for x in range(width)]
    if height > 1:
        coordinates.extend((x, height - 1) for x in range(width))
    if height > 2:
        coordinates.extend((0, y) for y in range(1, height - 1))
        if width > 1:
            coordinates.extend((width - 1, y) for y in range(1, height - 1))
    values = [pixels[x, y] for x, y in coordinates]
    total = len(values)
    transparent = sum(value == 0 for value in values)
    opaque = sum(value == 255 for value in values)
    partial = total - transparent - opaque
    return {
        "sample_count": total,
        "min": min(values),
        "max": max(values),
        "mean": round(sum(values) / total, 4),
        "transparent_fraction": round(transparent / total, 8),
        "partially_transparent_fraction": round(partial / total, 8),
        "opaque_fraction": round(opaque / total, 8),
    }


def _evaluate_derived_transparency(
    gates: dict[str, dict[str, Any]],
    metrics: dict[str, Any],
    image: Image.Image,
    output: Mapping[str, Any],
) -> None:
    alpha = image.getchannel("A")
    alpha_metrics = metrics["alpha"]
    fully_transparent_present = alpha_metrics["transparent_pixels"] > 0
    _add_gate(
        gates,
        "fully_transparent_background_present",
        "pass" if fully_transparent_present else "fail",
        (
            "Derived delivery contains fully transparent background pixels."
            if fully_transparent_present
            else "Derived delivery has no fully transparent background pixels."
        ),
        details={"transparent_pixels": alpha_metrics["transparent_pixels"]},
    )

    try:
        matte = _parse_color(output.get("matte_color") or "#00FF00")
        tolerance = _bounded_number(output.get("matte_tolerance", 24), 0, 255)
        limit = _matte_residue_limit(output)
    except ValueError as exc:
        metrics["matte_residue"] = {"error": str(exc)}
        _add_gate(
            gates,
            "matte_residue_within_limit",
            "fail",
            "Matte residue could not be evaluated because its configuration is invalid.",
            details={"error": str(exc)},
        )
        return

    rgb = image.convert("RGB")
    solid = Image.new("RGB", image.size, matte)
    differences = ImageChops.difference(rgb, solid).split()
    distance = ImageChops.lighter(
        differences[0], ImageChops.lighter(differences[1], differences[2])
    )
    near_matte = distance.point([255 if value <= tolerance else 0 for value in range(256)])
    visible = alpha.point([0 if value == 0 else 255 for value in range(256)])
    partial = alpha.point([255 if 0 < value < 255 else 0 for value in range(256)])
    visible_near_matte = ImageChops.multiply(near_matte, visible)
    partial_near_matte = ImageChops.multiply(near_matte, partial)

    total = image.width * image.height
    visible_count = total - alpha.histogram()[0]
    partial_count = sum(alpha.histogram()[1:255])
    visible_matte_count = visible_near_matte.histogram()[255]
    partial_matte_count = partial_near_matte.histogram()[255]
    visible_fraction = visible_matte_count / visible_count if visible_count else 0.0
    partial_fraction = partial_matte_count / partial_count if partial_count else 0.0
    residue_metrics = {
        "matte_rgb": list(matte),
        "tolerance": tolerance,
        "visible_pixels": visible_count,
        "visible_near_matte_pixels": visible_matte_count,
        "visible_near_matte_fraction": round(visible_fraction, 8),
        "partial_alpha_pixels": partial_count,
        "partial_alpha_near_matte_pixels": partial_matte_count,
        "partial_alpha_near_matte_fraction": round(partial_fraction, 8),
        "max_visible_fraction": limit,
    }
    metrics["matte_residue"] = residue_metrics
    passes = visible_fraction <= limit
    _add_gate(
        gates,
        "matte_residue_within_limit",
        "pass" if passes else "fail",
        (
            "Visible pixels near the key color are within the configured residue limit."
            if passes
            else "Visible key-color residue exceeds the configured limit."
        ),
        details=residue_metrics,
    )


def _parse_color(value: Any) -> tuple[int, int, int]:
    if isinstance(value, str):
        text = value.strip().lstrip("#")
        if len(text) == 3:
            text = "".join(character * 2 for character in text)
        if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
            raise ValueError("matte_color must be #RGB or #RRGGBB")
        return tuple(int(text[index : index + 2], 16) for index in (0, 2, 4))  # type: ignore[return-value]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) == 3:
        channels = tuple(value)
        if all(isinstance(channel, int) and not isinstance(channel, bool) and 0 <= channel <= 255 for channel in channels):
            return channels  # type: ignore[return-value]
    raise ValueError("matte_color must be #RGB, #RRGGBB, or three integer channels")


def _bounded_number(value: Any, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("matte_tolerance must be numeric")
    result = float(value)
    if not minimum <= result <= maximum:
        raise ValueError(f"matte_tolerance must be between {minimum} and {maximum}")
    return result


def _matte_residue_limit(output: Mapping[str, Any]) -> float:
    value = output.get("matte_residue_max_fraction", DEFAULT_MATTE_RESIDUE_LIMIT)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("matte_residue_max_fraction must be numeric")
    result = float(value)
    if not 0 <= result <= 1:
        raise ValueError("matte_residue_max_fraction must be between 0 and 1")
    return result


def _resolve_baseline_path(
    spec: Mapping[str, Any],
    explicit_path: str | Path | None,
    spec_directory: Path | None,
) -> Path | None:
    candidate: str | Path | None = explicit_path
    if candidate is None:
        for reference in spec.get("references") or []:
            if isinstance(reference, Mapping) and reference.get("role") == "baseline":
                candidate = reference.get("path")
                break
    if candidate is None:
        constraints = spec.get("constraints") or {}
        if isinstance(constraints, Mapping):
            approved = _approved_baseline_record(spec, spec_directory)
            if approved:
                candidate = approved.get("path")
    if candidate in (None, ""):
        return None
    resolved = Path(candidate)
    if not resolved.is_absolute() and spec_directory is not None:
        resolved = spec_directory / resolved
    return resolved


def _approved_baseline_record(
    spec: Mapping[str, Any], spec_directory: Path | None
) -> dict[str, Any] | None:
    constraints = spec.get("constraints") or {}
    value = constraints.get("approved_baseline") if isinstance(constraints, Mapping) else None
    if value in (None, "", {}):
        return None
    if isinstance(value, Mapping):
        record = {
            key: value.get(key)
            for key in ("id", "sha256", "path")
            if value.get(key) not in (None, "")
        }
        if not record:
            return {"id": str(dict(value))}
    else:
        text = str(value).strip()
        if text.lower().startswith("sha256:"):
            return {"sha256": text.split(":", 1)[1]}
        candidate = Path(text)
        resolved_candidate = (
            spec_directory / candidate
            if not candidate.is_absolute() and spec_directory is not None
            else candidate
        )
        looks_like_path = (
            resolved_candidate.exists()
            or any(separator in text for separator in ("/", "\\"))
            or candidate.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".tiff"}
        )
        record = {"path": resolved_candidate} if looks_like_path else {"id": text}
    if record.get("path") is not None:
        resolved = Path(record["path"])
        if not resolved.is_absolute() and spec_directory is not None:
            resolved = spec_directory / resolved
        record["path"] = resolved
    return record


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _evaluate_edit_delta(
    gates: dict[str, dict[str, Any]],
    metrics: dict[str, Any],
    image: Image.Image,
    baseline_path: Path | None,
    spec: Mapping[str, Any],
    approved_baseline: Mapping[str, Any] | None,
) -> None:
    acceptance = spec.get("acceptance") or {}
    requested_gates = acceptance.get("hard_gates") or [] if isinstance(acceptance, Mapping) else []
    if isinstance(requested_gates, str):
        requested_gates = [requested_gates]
    approval_required = "approved_baseline_recorded" in requested_gates
    if approved_baseline is not None:
        approved_path = approved_baseline.get("path")
        if approved_path is not None:
            approved_path = Path(approved_path)
        expected_hash = approved_baseline.get("sha256")
        details: dict[str, Any] = {}
        if approved_path is not None:
            details["baseline_path"] = str(approved_path)
        if approved_baseline.get("id") is not None:
            details["baseline_id"] = str(approved_baseline["id"])
        if expected_hash is not None:
            details["sha256"] = str(expected_hash)
        try:
            if approved_path is not None:
                _decode_image(approved_path)
                approved_path_hash = _sha256_path(approved_path).lower()
                details["approved_path_sha256"] = approved_path_hash
                if expected_hash and approved_path_hash != str(expected_hash).lower():
                    raise ValueError("approved baseline SHA-256 does not match the recorded hash")
                expected_hash = approved_path_hash

            if expected_hash:
                if baseline_path is None:
                    raise ValueError("actual edit baseline is missing, so the approved hash cannot be verified")
                actual_hash = _sha256_path(baseline_path).lower()
                details["actual_baseline_sha256"] = actual_hash
                if actual_hash != str(expected_hash).lower():
                    raise ValueError("actual edit baseline does not match the approved baseline hash")
        except (OSError, UnidentifiedImageError, ValueError) as exc:
            details["error"] = str(exc)
            _add_gate(
                gates,
                "approved_baseline_recorded",
                "fail",
                "The actual edit input could not be linked to the recorded approved baseline.",
                details=details,
            )
        else:
            if expected_hash:
                details["sha256"] = str(expected_hash)
                _add_gate(
                    gates,
                    "approved_baseline_recorded",
                    "pass",
                    "The actual edit input matches the approved baseline hash.",
                    details=details,
                )
            else:
                _add_gate(
                    gates,
                    "approved_baseline_recorded",
                    "manual_review",
                    "The approved baseline has only an external identifier and cannot be linked to the edit input locally.",
                    machine_verifiable=False,
                    details=details,
                )
    elif approval_required:
        _add_gate(
            gates,
            "approved_baseline_recorded",
            "fail",
            "This workflow requires an explicit constraints.approved_baseline value.",
        )

    if baseline_path is None:
        metrics["edit_delta"] = {"computed": False, "reason": "baseline_not_provided"}
        _add_gate(
            gates,
            "edit_baseline_available",
            "fail",
            "Edit evaluation requires a decodable approved baseline.",
        )
        return
    try:
        baseline_decoded = _decode_image(baseline_path)
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        metrics["edit_delta"] = {
            "computed": False,
            "baseline_path": str(baseline_path),
            "reason": "baseline_decode_failed",
            "error": str(exc),
        }
        _add_gate(
            gates,
            "edit_baseline_available",
            "fail",
            "The approved edit baseline could not be decoded.",
            details={"baseline_path": str(baseline_path), "error": str(exc)},
        )
        return

    baseline = baseline_decoded["rgba"]
    output = spec.get("output") or {}
    if output.get("aspect_ratio") == "source" and not _requested_exact_size(output)[0]:
        _evaluate_dimensions(gates, metrics, image.size, {"aspect_ratio": f"{baseline.width}:{baseline.height}"})
    _add_gate(
        gates,
        "edit_baseline_available",
        "pass",
        "The approved edit baseline decoded successfully.",
        details={"baseline_path": str(baseline_path)},
    )
    if baseline.size != image.size:
        delta_metrics = {
            "computed": False,
            "baseline_path": str(baseline_path),
            "baseline_size": list(baseline.size),
            "output_size": list(image.size),
            "reason": "dimension_mismatch",
        }
        metrics["edit_delta"] = delta_metrics
        _add_gate(
            gates,
            "edit_delta_computed",
            "manual_review",
            "Pixel delta cannot be compared directly because baseline and output dimensions differ.",
            machine_verifiable=False,
            details=delta_metrics,
        )
        return

    difference = ImageChops.difference(image, baseline)
    channels = difference.split()
    max_difference = channels[0]
    for channel in channels[1:]:
        max_difference = ImageChops.lighter(max_difference, channel)
    exact_mask = max_difference.point([0] + [255] * 255)
    changed_mask = max_difference.point(
        [255 if value > PIXEL_CHANGE_TOLERANCE else 0 for value in range(256)]
    )
    total = image.width * image.height
    exact_changed = exact_mask.histogram()[255]
    changed = changed_mask.histogram()[255]
    bbox = changed_mask.getbbox()
    channel_means = ImageStat.Stat(difference).mean
    delta_metrics = {
        "computed": True,
        "baseline_path": str(baseline_path),
        "pixel_tolerance": PIXEL_CHANGE_TOLERANCE,
        "exact_changed_pixels": exact_changed,
        "exact_changed_fraction": round(exact_changed / total, 8),
        "changed_pixels": changed,
        "changed_fraction": round(changed / total, 8),
        "changed_bbox": list(bbox) if bbox else None,
        "mean_absolute_channel_delta": [round(value, 6) for value in channel_means],
    }
    metrics["edit_delta"] = delta_metrics
    _add_gate(
        gates,
        "edit_delta_computed",
        "pass",
        "Pixel change ratio was computed against the approved baseline.",
        details=delta_metrics,
    )

    limit = _edit_delta_limit(spec)
    if limit is not None:
        passes = delta_metrics["changed_fraction"] <= limit
        details = {
            "changed_fraction": delta_metrics["changed_fraction"],
            "max_changed_fraction": limit,
        }
        _add_gate(
            gates,
            "edit_change_fraction_within_limit",
            "pass" if passes else "fail",
            (
                "Pixel change fraction is within the declared numeric limit."
                if passes
                else "Pixel change fraction exceeds the declared numeric limit."
            ),
            details=details,
        )


def _edit_delta_limit(spec: Mapping[str, Any]) -> float | None:
    acceptance = spec.get("acceptance") or {}
    thresholds = acceptance.get("thresholds") or {} if isinstance(acceptance, Mapping) else {}
    constraints = spec.get("constraints") or {}
    candidates = []
    if isinstance(thresholds, Mapping):
        candidates.append(thresholds.get("max_changed_fraction"))
    if isinstance(constraints, Mapping):
        candidates.append(constraints.get("max_changed_fraction"))
    for value in candidates:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
            return float(value)
    return None


def _add_contract_review_items(
    result: dict[str, Any],
    gates: dict[str, dict[str, Any]],
    spec: Mapping[str, Any],
) -> None:
    constraints = spec.get("constraints") or {}
    exact_text = constraints.get("exact_text") if isinstance(constraints, Mapping) else None
    if exact_text:
        expected = list(exact_text) if isinstance(exact_text, list) else [str(exact_text)]
        _add_gate(
            gates,
            "exact_text_matches",
            "manual_review",
            "Exact rendered text requires OCR or human comparison and was not machine-verified.",
            source="constraints.exact_text",
            machine_verifiable=False,
            details={"expected_text": expected},
        )
    for field, message in (
        ("must_keep", "Compare the output with the requested elements that must remain unchanged."),
        ("must_avoid", "Check that the output excludes the forbidden elements."),
    ):
        if isinstance(constraints, Mapping) and constraints.get(field):
            _add_gate(gates, field, "manual_review", message,
                      source=f"constraints.{field}", machine_verifiable=False)
    allowed_delta = constraints.get("allowed_delta") if isinstance(constraints, Mapping) else None
    if allowed_delta:
        _add_gate(
            gates,
            "allowed_delta_respected",
            "manual_review",
            "Pixel change ratio is available, but the semantic scope of the allowed edit requires review.",
            source="constraints.allowed_delta",
            machine_verifiable=False,
            details={"allowed_delta": str(allowed_delta)},
        )

    acceptance = spec.get("acceptance") or {}
    requested_gates = acceptance.get("hard_gates") or [] if isinstance(acceptance, Mapping) else []
    if isinstance(requested_gates, str):
        requested_gates = [requested_gates]
    for gate_id in requested_gates:
        normalized_id = str(gate_id).strip()
        if not normalized_id or normalized_id in gates:
            continue
        _add_gate(
            gates,
            normalized_id,
            "manual_review",
            "This semantic acceptance gate cannot be proven by deterministic pixel checks.",
            source="acceptance.hard_gates",
            machine_verifiable=False,
        )

    scored_dimensions = acceptance.get("scored_dimensions") or [] if isinstance(acceptance, Mapping) else []
    if isinstance(scored_dimensions, str):
        scored_dimensions = [scored_dimensions]
    for dimension in scored_dimensions:
        dimension_id = str(dimension).strip()
        if not dimension_id:
            continue
        result["review_items"].append(
            {
                "id": dimension_id,
                "kind": "scored_dimension",
                "status": "manual_review",
                "message": "This scored dimension requires a human or model-based image evaluator.",
            }
        )


def _add_gate(
    gates: dict[str, dict[str, Any]],
    gate_id: str,
    status: str,
    message: str,
    *,
    source: str = "local_evaluator",
    machine_verifiable: bool = True,
    details: Mapping[str, Any] | None = None,
) -> None:
    if gate_id in gates:
        return
    gate: dict[str, Any] = {
        "id": gate_id,
        "status": status,
        "source": source,
        "machine_verifiable": machine_verifiable,
        "message": message,
    }
    if details is not None:
        gate["details"] = dict(details)
    gates[gate_id] = gate


def _finish_result(
    result: dict[str, Any], gates: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    result["hard_gates"] = list(gates.values())
    counts = {"pass": 0, "fail": 0, "manual_review": 0}
    for gate in result["hard_gates"]:
        counts[gate["status"]] += 1
    review_item_count = len(result["review_items"])
    if counts["fail"]:
        status = "fail"
    elif counts["manual_review"]:
        status = "review_required"
    else:
        status = "pass"
    result["status"] = status
    result["aggregate"] = {
        "status": status,
        "hard_gate_counts": counts,
        "review_item_count": review_item_count,
    }
    return result


def _main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate an image against a GenerationSpec")
    parser.add_argument("image", help="Generated image path")
    parser.add_argument("spec", help="GenerationSpec JSON path")
    parser.add_argument("--baseline", help="Approved baseline path for edit delta evaluation")
    parser.add_argument("--compact", action="store_true", help="Emit compact JSON")
    args = parser.parse_args()
    result = evaluate_image(args.image, args.spec, args.baseline)
    print(json.dumps(result, ensure_ascii=False, indent=None if args.compact else 2))
    return {"pass": 0, "fail": 1, "review_required": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(_main())
