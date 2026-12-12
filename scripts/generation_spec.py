"""Structured execution contract for BananaHub image workflows."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path


SCHEMA_VERSION = 1
TASKS = {"generate", "edit"}
REFERENCE_ROLES = {
    "baseline",
    "identity",
    "product",
    "style",
    "structure",
    "layout",
    "reference",
    "mask",
}
BACKGROUND_MODES = {"auto", "opaque", "transparent"}
TRANSPARENCY_MODES = {"auto", "native", "derived-solid-key"}
PRIVACY_CLASSES = {"public", "internal", "confidential", "biometric"}


class GenerationSpecError(ValueError):
    """Raised when a GenerationSpec is incomplete or internally inconsistent."""


def _validate_raw_spec_shape(spec):
    version = spec.get("schema_version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise GenerationSpecError(
            f"Unsupported GenerationSpec schema_version {version}; expected {SCHEMA_VERSION}."
        )
    for field in (
        "route",
        "output",
        "constraints",
        "acceptance",
        "capability_requirements",
        "provenance",
    ):
        if field in spec and spec[field] is not None and not isinstance(spec[field], dict):
            raise GenerationSpecError(f"GenerationSpec {field} must be an object.")
    if "references" in spec and spec["references"] is not None and not isinstance(spec["references"], list):
        raise GenerationSpecError("GenerationSpec references must be a list.")


def load_spec(path):
    """Load a GenerationSpec JSON file."""
    spec_path = Path(path)
    if not spec_path.exists():
        raise GenerationSpecError(f"GenerationSpec not found: {spec_path}")
    try:
        data = json.loads(spec_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GenerationSpecError(f"Invalid GenerationSpec JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise GenerationSpecError("GenerationSpec root must be a JSON object.")
    _validate_raw_spec_shape(data)
    _resolve_relative_asset_paths(data, spec_path.resolve().parent)
    return data


def _resolve_relative_asset_paths(spec, base_directory):
    for reference in spec.get("references") or []:
        if not isinstance(reference, dict) or not reference.get("path"):
            continue
        path = Path(reference["path"]).expanduser()
        if not path.is_absolute():
            reference["path"] = str((base_directory / path).resolve(strict=False))

    constraints = spec.get("constraints") or {}
    approved = constraints.get("approved_baseline") if isinstance(constraints, dict) else None
    if isinstance(approved, dict) and approved.get("path"):
        path = Path(approved["path"]).expanduser()
        if not path.is_absolute():
            approved["path"] = str((base_directory / path).resolve(strict=False))
    elif isinstance(approved, str):
        path = Path(approved).expanduser()
        looks_like_path = (
            any(separator in approved for separator in ("/", "\\"))
            or path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".tiff"}
            or (base_directory / path).exists()
        )
        if looks_like_path and not path.is_absolute():
            constraints["approved_baseline"] = str(
                (base_directory / path).resolve(strict=False)
            )


def _set_if_missing(args, attr, value):
    if value in (None, "", [], {}):
        return
    if getattr(args, attr, None) in (None, "", [], {}):
        setattr(args, attr, value)


def hydrate_args(args, raw_spec, task):
    """Fill unset CLI arguments from a GenerationSpec without overriding CLI input."""
    if not raw_spec:
        return args
    _validate_raw_spec_shape(raw_spec)
    declared_task = raw_spec.get("task")
    if declared_task and declared_task != task:
        raise GenerationSpecError(
            f"GenerationSpec task is '{declared_task}', but command is '{task}'."
        )

    _set_if_missing(args, "prompt", raw_spec.get("prompt"))
    _set_if_missing(args, "target_use", raw_spec.get("target_use"))
    _set_if_missing(args, "privacy", raw_spec.get("privacy_class"))

    route = raw_spec.get("route") or {}
    if isinstance(route, dict):
        _set_if_missing(args, "provider", route.get("provider"))
        _set_if_missing(args, "model", route.get("model"))

    output = raw_spec.get("output") or {}
    if isinstance(output, dict):
        output_map = {
            "aspect_ratio": "aspect",
            "image_size": "image_size",
            "exact_size": "openai_size",
            "quality": "quality",
            "background": "background",
            "format": "output_format",
            "compression": "output_compression",

            "post_resize": "resize",
            "transparency_mode": "transparency_mode",
            "matte_color": "matte_color",
            "matte_tolerance": "matte_tolerance",
            "matte_feather": "matte_feather",
        }
        # One output is implicit on every route. Only a batch needs a native count.
        if output.get("count", 1) != 1:
            _set_if_missing(args, "n", output["count"])
        for spec_key, arg_key in output_map.items():
            _set_if_missing(args, arg_key, output.get(spec_key))

    constraints = raw_spec.get("constraints") or {}
    if isinstance(constraints, dict):
        for key in ("exact_text", "must_keep", "must_avoid"):
            _set_if_missing(args, key, constraints.get(key))
        _set_if_missing(args, "allowed_delta", constraints.get("allowed_delta"))
        _set_if_missing(args, "approved_baseline", constraints.get("approved_baseline"))

    acceptance = raw_spec.get("acceptance") or {}
    if isinstance(acceptance, dict):
        _set_if_missing(args, "acceptance_gate", acceptance.get("hard_gates"))

    references = raw_spec.get("references") or []
    if task == "edit" and isinstance(references, list):
        baseline = next(
            (item for item in references if isinstance(item, dict) and item.get("role") == "baseline"),
            None,
        )
        mask = next(
            (item for item in references if isinstance(item, dict) and item.get("role") == "mask"),
            None,
        )
        if baseline:
            _set_if_missing(args, "input", baseline.get("path"))
        if mask:
            _set_if_missing(args, "mask", mask.get("path"))
        if not getattr(args, "ref", None):
            refs = [
                item
                for item in references
                if isinstance(item, dict) and item.get("role") not in {"baseline", "mask"}
            ]
            if refs:
                args.ref = [item.get("path") for item in refs]
                args.ref_role = [item.get("role", "reference") for item in refs]
    return args


def _normalized_list(value):
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()]


def _reference(path, role):
    return {"path": str(path), "role": role}


def build_spec(args, task, provider=None, model=None, raw_spec=None):
    """Build the canonical GenerationSpec for one resolved CLI invocation."""
    if task not in TASKS:
        raise GenerationSpecError(f"Unsupported GenerationSpec task: {task}")
    if raw_spec:
        _validate_raw_spec_shape(raw_spec)
    spec = deepcopy(raw_spec or {})
    spec["schema_version"] = SCHEMA_VERSION
    spec["task"] = task
    spec["prompt"] = str(getattr(args, "prompt", None) or spec.get("prompt") or "").strip()
    spec["target_use"] = getattr(args, "target_use", None) or spec.get("target_use")
    spec["privacy_class"] = getattr(args, "privacy", None) or spec.get("privacy_class") or "internal"

    constraints = dict(spec.get("constraints") or {})
    constraints["exact_text"] = _normalized_list(
        getattr(args, "exact_text", None) or constraints.get("exact_text")
    )
    constraints["must_keep"] = _normalized_list(
        getattr(args, "must_keep", None) or constraints.get("must_keep")
    )
    constraints["must_avoid"] = _normalized_list(
        getattr(args, "must_avoid", None) or constraints.get("must_avoid")
    )
    constraints["allowed_delta"] = (
        getattr(args, "allowed_delta", None) or constraints.get("allowed_delta")
    )
    constraints["approved_baseline"] = (
        getattr(args, "approved_baseline", None) or constraints.get("approved_baseline")
    )
    spec["constraints"] = constraints

    output = dict(spec.get("output") or {})
    provider_format = None
    provider_compression = None
    if provider in {"openai", "openai-compatible"}:
        provider_format = (
            getattr(args, "_provider_output_format", None)
            or output.get("provider_format")
        )
        provider_compression = (
            getattr(args, "_provider_output_compression", None)
            if getattr(args, "_provider_output_compression", None) is not None
            else output.get("provider_compression")
        )
    default_aspect = (
        "source"
        if task == "edit"
        else "auto"
        if provider == "chatgpt-compatible" or getattr(args, "openai_size", None)
        else "1:1"
    )
    output.update({
        "aspect_ratio": (
            getattr(args, "aspect", None)
            or output.get("aspect_ratio")
            or default_aspect
        ),
        "image_size": getattr(args, "image_size", None) or output.get("image_size"),
        "exact_size": getattr(args, "openai_size", None) or output.get("exact_size"),
        "quality": getattr(args, "quality", None) or output.get("quality"),
        "background": getattr(args, "background", None) or output.get("background") or "auto",
        "format": getattr(args, "output_format", None) or output.get("format") or "png",
        "provider_format": provider_format,
        "provider_compression": provider_compression,
        "compression": (
            getattr(args, "output_compression", None)
            if getattr(args, "output_compression", None) is not None
            else output.get("compression")
        ),
        "count": (
            getattr(args, "n", None)
            if getattr(args, "n", None) is not None
            else output.get("count", 1)
        ),
        "post_resize": getattr(args, "resize", None) or output.get("post_resize"),
        "transparency_mode": (
            getattr(args, "transparency_mode", None)
            or output.get("transparency_mode")
            or "auto"
        ),
        "matte_color": getattr(args, "matte_color", None) or output.get("matte_color") or "auto",
        "matte_tolerance": (
            getattr(args, "matte_tolerance", None)
            if getattr(args, "matte_tolerance", None) is not None
            else output.get("matte_tolerance", 24)
        ),
        "matte_feather": (
            getattr(args, "matte_feather", None)
            if getattr(args, "matte_feather", None) is not None
            else output.get("matte_feather", 1.0)
        ),
    })
    spec["output"] = output

    references = []
    if task == "edit":
        if getattr(args, "input", None):
            references.append(_reference(args.input, "baseline"))
        ref_paths = list(getattr(args, "ref", None) or [])
        ref_roles = list(getattr(args, "ref_role", None) or [])
        for index, path in enumerate(ref_paths):
            role = ref_roles[index] if index < len(ref_roles) else "reference"
            references.append(_reference(path, role))
        if getattr(args, "mask", None):
            references.append(_reference(args.mask, "mask"))
    spec["references"] = references or list(spec.get("references") or [])

    acceptance = dict(spec.get("acceptance") or {})
    acceptance["hard_gates"] = _normalized_list(
        getattr(args, "acceptance_gate", None) or acceptance.get("hard_gates")
    )
    acceptance["scored_dimensions"] = _normalized_list(acceptance.get("scored_dimensions"))
    spec["acceptance"] = acceptance
    capability_requirements = dict(spec.get("capability_requirements") or {})
    capability_requirements["required"] = _normalized_list(
        capability_requirements.get("required")
    )
    capability_requirements["optional"] = _normalized_list(
        capability_requirements.get("optional")
    )
    spec["capability_requirements"] = capability_requirements

    provenance = dict(spec.get("provenance") or {})
    template = dict(provenance.get("template") or {})
    template.update({
        "id": getattr(args, "template_id", None) or template.get("id"),
        "repo": getattr(args, "template_repo", None) or template.get("repo"),
        "distribution": (
            getattr(args, "template_distribution", None) or template.get("distribution")
        ),
        "source": getattr(args, "template_source", None) or template.get("source"),
    })
    if any(value is not None for value in template.values()):
        provenance["template"] = template
    spec["provenance"] = provenance
    spec["route"] = {
        "provider": provider or getattr(args, "provider", None),
        "model": model or getattr(args, "model", None),
    }

    errors = validate_spec(spec)
    if errors:
        raise GenerationSpecError("; ".join(errors))
    return spec


def validate_spec(spec):
    """Return all validation errors for a normalized GenerationSpec."""
    errors = []
    if spec.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if spec.get("task") not in TASKS:
        errors.append("task must be generate or edit")
    if not str(spec.get("prompt") or "").strip():
        errors.append("prompt is required")
    if spec.get("privacy_class") not in PRIVACY_CLASSES:
        errors.append(f"privacy_class must be one of {sorted(PRIVACY_CLASSES)}")

    output = spec.get("output") or {}
    if output.get("background") not in BACKGROUND_MODES:
        errors.append(f"output.background must be one of {sorted(BACKGROUND_MODES)}")
    if output.get("transparency_mode") not in TRANSPARENCY_MODES:
        errors.append(
            f"output.transparency_mode must be one of {sorted(TRANSPARENCY_MODES)}"
        )
    if output.get("background") != "transparent" and output.get("transparency_mode") not in {"auto", None}:
        errors.append("transparency_mode is only valid when output.background is transparent")
    if output.get("background") == "transparent" and str(output.get("format", "png")).lower() != "png":
        errors.append("transparent delivery requires PNG output")
    for key in ("format", "provider_format"):
        value = output.get(key)
        if value not in (None, "") and str(value).lower() not in {"png", "jpeg", "jpg", "webp"}:
            errors.append(f"output.{key} must be png, jpeg, or webp")
    if output.get("provider_compression") is not None and not output.get("provider_format"):
        errors.append("output.provider_compression requires output.provider_format")
    count = output.get("count", 1)
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        errors.append("output.count must be a positive integer")

    requirements = spec.get("capability_requirements") or {}
    if not isinstance(requirements, dict):
        errors.append("capability_requirements must be an object")
    else:
        for key in ("required", "optional"):
            value = requirements.get(key, [])
            if not isinstance(value, list) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                errors.append(f"capability_requirements.{key} must be a string list")
        required = requirements.get("required", [])
        optional = requirements.get("optional", [])
        if isinstance(required, list) and isinstance(optional, list):
            overlap = sorted(set(required) & set(optional))
            if overlap:
                errors.append(
                    "capability_requirements required/optional overlap: " + ", ".join(overlap)
                )

    references = spec.get("references") or []
    for index, item in enumerate(references):
        if not isinstance(item, dict):
            errors.append(f"references[{index}] must be an object")
            continue
        if not item.get("path"):
            errors.append(f"references[{index}].path is required")
        if item.get("role") not in REFERENCE_ROLES:
            errors.append(
                f"references[{index}].role must be one of {sorted(REFERENCE_ROLES)}"
            )
    if spec.get("task") == "edit" and not any(
        isinstance(item, dict) and item.get("role") == "baseline" for item in references
    ):
        errors.append("edit specs require one baseline reference")
    return errors


def spec_hash(spec):
    """Return a stable SHA-256 hash for a GenerationSpec."""
    encoded = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
