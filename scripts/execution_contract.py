"""Compile a GenerationSpec into a provider request and delivery plan."""

from __future__ import annotations

from copy import deepcopy
from math import gcd
import re
from pathlib import Path
from uuid import uuid4

try:
    import model_registry
except ImportError:  # pragma: no cover
    from scripts import model_registry


ROUTABLE_CAPABILITIES = {
    "generate": "generate",
    "generation": "generate",
    "text_to_image": "generate",
    "edit": "edit",
    "image_edit": "edit",
    "mask": "mask",
    "mask_edit": "mask",
    "native_transparency": "native_transparency",
    "reference_image": "max_input_images",
}

MATTE_CANDIDATES = (
    ("#FF00FF", (255, 0, 255), ("magenta", "fuchsia", "pink", "洋红", "粉色")),
    ("#00FF00", (0, 255, 0), ("green", "lime", "绿色")),
    ("#00FFFF", (0, 255, 255), ("cyan", "teal", "青色", "蓝绿")),
    ("#0000FF", (0, 0, 255), ("blue", "蓝色")),
    ("#FF0000", (255, 0, 0), ("red", "红色")),
)


class ExecutionContractError(ValueError):
    """Raised when a requirement cannot be compiled into a safe request."""


def _normalized_options(options):
    if options is None:
        return {}
    if isinstance(options, dict):
        return deepcopy(options)
    return deepcopy(vars(options))


def _transparency_requirement(spec):
    requirements = spec.get("capability_requirements") or {}
    delivery = requirements.get("delivery") or {}
    return str(delivery.get("transparency") or "either").strip().lower()


def _transparent_requested(spec):
    output = spec.get("output") or {}
    if str(output.get("background") or "").lower() == "transparent":
        return True
    requirements = spec.get("capability_requirements") or {}
    delivery = requirements.get("delivery") or {}
    return str(delivery.get("background") or "").lower() == "transparent"


def _matte_prompt_suffix(matte_color):
    color = str(matte_color or "#00FF00").upper()
    return (
        "Delivery preparation: place the complete foreground subject on a perfectly "
        f"uniform, fully opaque solid matte background with exact color {color}. "
        "The matte must reach all four edges and every corner. Do not use the matte "
        "color anywhere in the foreground subject. Do not add background texture, "
        "gradient, scenery, glow, reflection, or cast shadow. Keep clean, high-contrast "
        "subject edges because the matte will be removed deterministically after generation."
    )


def _select_matte_color(spec, requested, tolerance=24):
    value = str(requested or "auto").strip()
    if value.lower() != "auto":
        return value.upper()

    baseline_path = next(
        (
            item.get("path")
            for item in spec.get("references") or []
            if isinstance(item, dict) and item.get("role") == "baseline" and item.get("path")
        ),
        None,
    )
    if baseline_path:
        try:
            from PIL import Image, ImageOps

            with Image.open(baseline_path) as source:
                source = ImageOps.exif_transpose(source).convert("RGBA")
                source.thumbnail((512, 512))
                pixels = [
                    (red, green, blue)
                    for red, green, blue, alpha in source.getdata()
                    if alpha >= 16
                ]
            if pixels:
                def candidate_score(candidate):
                    _, rgb, _ = candidate
                    distances = [
                        max(abs(pixel[index] - rgb[index]) for index in range(3))
                        for pixel in pixels
                    ]
                    minimum_distance = min(distances)
                    near_fraction = sum(distance <= tolerance for distance in distances) / len(distances)
                    mean_distance = sum(distances) / len(distances)
                    return minimum_distance, -near_fraction, mean_distance

                scored = [(candidate_score(candidate), candidate) for candidate in MATTE_CANDIDATES]
                safe = [item for item in scored if item[0][0] > tolerance]
                if safe:
                    return max(safe, key=lambda item: item[0])[1][0]
                raise ExecutionContractError(
                    "No built-in matte color is safely absent from the baseline; pass --matte-color explicitly."
                )
        except ExecutionContractError:
            raise
        except (ImportError, OSError, ValueError):
            pass

    prompt = str(spec.get("prompt") or "").lower()
    for color, _, keywords in MATTE_CANDIDATES:
        if not any(keyword in prompt for keyword in keywords):
            return color
    raise ExecutionContractError(
        "Every built-in matte color conflicts with the requested foreground; pass --matte-color explicitly."
    )


def _constraint_prompt_suffix(spec):
    constraints = spec.get("constraints") or {}
    clauses = []
    exact_text = constraints.get("exact_text") or []
    if exact_text:
        rendered = ", ".join(repr(str(item)) for item in exact_text)
        clauses.append(
            f"Render these visible strings exactly as written, with no spelling changes or extra text: {rendered}."
        )
    must_keep = constraints.get("must_keep") or []
    if must_keep:
        clauses.append("Keep unchanged: " + "; ".join(str(item) for item in must_keep) + ".")
    allowed_delta = constraints.get("allowed_delta")
    if allowed_delta:
        clauses.append(f"Apply only this allowed change: {allowed_delta}. Keep everything else unchanged.")
    must_avoid = constraints.get("must_avoid") or []
    if must_avoid:
        clauses.append("Do not include or introduce: " + "; ".join(str(item) for item in must_avoid) + ".")
    if constraints.get("approved_baseline"):
        clauses.append("Treat the approved baseline input as the source of truth for all locked details.")
    return " ".join(clauses) or None


def _reference_prompt_suffix(spec):
    if str(spec.get("task") or "").lower() != "edit":
        return None
    references = [item for item in spec.get("references") or [] if isinstance(item, dict)]
    image_references = [item for item in references if item.get("role") != "mask"]
    if len(image_references) < 2:
        return None
    clauses = []
    for index, reference in enumerate(image_references, 1):
        role = str(reference.get("role") or "reference").replace("_", " ")
        if role == "baseline":
            clauses.append(
                f"Input image {index} is the baseline and source of truth for unchanged details."
            )
        else:
            clauses.append(f"Input image {index} is a {role} reference; use it only for that role.")
    return " ".join(clauses)


def resolve_delivery_plan(spec, provider, model, capabilities):
    """Resolve native vs deterministic derived transparency delivery."""
    output = spec.get("output") or {}
    requested = _transparent_requested(spec)
    plan = {
        "requested_background": "transparent" if requested else output.get("background", "auto"),
        "transparency_mode": "none",
        "native_transparency": capabilities.get("native_transparency", model_registry.UNKNOWN),
        "provider_background": None,
        "provider_output_format": output.get("provider_format"),
        "postprocess": None,
        "prompt_suffix": None,
    }
    if not requested:
        explicit_background = str(output.get("background") or "").lower()
        if explicit_background not in {"", "auto"}:
            plan["provider_background"] = explicit_background
        return plan

    requested_mode = str(output.get("transparency_mode") or "auto").strip().lower()
    requirement = _transparency_requirement(spec)
    if requested_mode == "auto" and requirement in {"native", "derived-solid-key"}:
        requested_mode = requirement
    if requested_mode == "auto":
        requested_mode = (
            "native" if capabilities.get("native_transparency") is True else "derived-solid-key"
        )

    if requested_mode == "native":
        if capabilities.get("native_transparency") is not True:
            state = capabilities.get("native_transparency", model_registry.UNKNOWN)
            raise ExecutionContractError(
                f"model `{model}` cannot satisfy verified native transparency (capability={state})"
            )
        plan.update({
            "transparency_mode": "native",
            "provider_background": "transparent",
            "provider_output_format": "png",
        })
        return plan

    if requested_mode != "derived-solid-key":
        raise ExecutionContractError(f"unsupported transparency mode: {requested_mode}")
    if requirement == "native":
        raise ExecutionContractError(
            "template/workflow requires native transparency but the resolved delivery plan is derived-solid-key"
        )

    matte_color = _select_matte_color(
        spec,
        output.get("matte_color"),
        tolerance=output.get("matte_tolerance", 24),
    )
    plan.update({
        "transparency_mode": "derived-solid-key",
        "provider_background": None,
        "provider_output_format": "png",
        "postprocess": {
            "operation": "remove-solid-background",
            "matte_color": matte_color,
            "tolerance": output.get("matte_tolerance", 24),
            "feather": output.get("matte_feather", 1.0),
        },
        "prompt_suffix": _matte_prompt_suffix(matte_color),
    })
    return plan


def _validate_required_capabilities(spec, capabilities, allow_unknown=False):
    errors = []
    warnings = []
    requirements = spec.get("capability_requirements") or {}
    registry = model_registry.load_registry()
    manual_capabilities = set(registry.get("manual_capabilities", []))
    manual_gates = registry.get("manual_capability_gates", {})
    acceptance = spec.get("acceptance") or {}
    hard_gates = set(acceptance.get("hard_gates") or [])
    for requirement in requirements.get("required") or []:
        capability = ROUTABLE_CAPABILITIES.get(requirement)
        if not capability:
            if requirement in manual_capabilities:
                required_gate = manual_gates.get(requirement)
                if required_gate and required_gate not in hard_gates:
                    errors.append(
                        f"required manual capability `{requirement}` requires acceptance hard gate `{required_gate}`"
                    )
                else:
                    warnings.append(
                        f"required capability `{requirement}` requires acceptance review and is not provider-verified"
                    )
            else:
                errors.append(f"unknown required capability `{requirement}`")
            continue
        support = capabilities.get(capability, model_registry.UNKNOWN)
        if support is False:
            errors.append(f"required capability `{requirement}` is not supported")
        elif support == model_registry.UNKNOWN:
            message = f"required capability `{requirement}` is unverified on this endpoint"
            if allow_unknown:
                warnings.append(message + "; proceeding by explicit override")
            else:
                errors.append(message + "; pass --allow-unknown-capabilities to attempt it")
    return errors, warnings


def compile_request(
    spec,
    *,
    provider,
    model,
    command,
    options=None,
    input_count=0,
    has_mask=False,
    allow_unknown_capabilities=False,
):
    """Compile one spec and return effective prompt/options, validation, and delivery."""
    base_validation = model_registry.validate_request(
        provider,
        model,
        command,
        {},
        input_count=input_count,
        has_mask=has_mask,
    )
    if base_validation["errors"]:
        return {
            "errors": base_validation["errors"],
            "warnings": base_validation["warnings"],
            "capabilities": base_validation["capabilities"],
        }

    try:
        delivery = resolve_delivery_plan(
            spec, provider, model, base_validation["capabilities"]
        )
    except ExecutionContractError as exc:
        return {
            "errors": [str(exc)],
            "warnings": base_validation["warnings"],
            "capabilities": base_validation["capabilities"],
        }

    effective_options = _normalized_options(options)
    effective_options["background"] = delivery["provider_background"]
    if delivery["provider_output_format"]:
        effective_options["output_format"] = delivery["provider_output_format"]

    if provider == "openai" and not effective_options.get("openai_size"):
        aspect = str(effective_options.get("aspect_ratio") or "auto")
        caps = base_validation["capabilities"]
        if (caps.get("custom_size") and aspect not in caps.get("aspect_ratios", [])
                and re.fullmatch(r"[1-9]\d{0,4}:[1-9]\d{0,4}", aspect)):
            # Preserve the requested aspect for artifact evaluation. The Images API takes pixels.
            width, height = map(int, aspect.split(":"))
            unit = gcd(width, height)
            width, height = width // unit, height // unit
            step = caps["custom_size"]["multiple_of"]
            scale = max(1, round((1280 * 960 / (width * height)) ** 0.5 / step)) * step
            effective_options["openai_size"] = f"{width * scale}x{height * scale}"

    if provider == "openai-compatible":
        native_size = effective_options.get("image_size") or effective_options.get("native_image_size")
        if native_size:
            return {
                "errors": [
                    "--image-size cannot be compiled safely for a generic OpenAI-compatible endpoint; use --openai-size"
                ],
                "warnings": base_validation["warnings"],
                "capabilities": base_validation["capabilities"],
            }
        aspect = str(effective_options.get("aspect_ratio") or "1:1").lower()
        if aspect not in {"auto", "1:1", "3:2", "2:3"} and not effective_options.get("openai_size"):
            return {
                "errors": [
                    f"aspect ratio `{aspect}` has no generic OpenAI Images size mapping; pass --openai-size"
                ],
                "warnings": base_validation["warnings"],
                "capabilities": base_validation["capabilities"],
            }

    validation = model_registry.validate_request(
        provider,
        model,
        command,
        effective_options,
        input_count=input_count,
        has_mask=has_mask,
    )
    requirement_errors, requirement_warnings = _validate_required_capabilities(
        spec,
        validation["capabilities"],
        allow_unknown=allow_unknown_capabilities,
    )
    if (
        command == "edit"
        and validation["capabilities"].get("edit") == model_registry.UNKNOWN
        and not allow_unknown_capabilities
    ):
        validation["errors"].append(
            "edit support is unverified on this endpoint; pass --allow-unknown-capabilities to attempt it"
        )
    if (
        has_mask
        and validation["capabilities"].get("mask") == model_registry.UNKNOWN
        and not allow_unknown_capabilities
    ):
        validation["errors"].append(
            "mask support is unverified on this endpoint; pass --allow-unknown-capabilities to attempt it"
        )
    validation["errors"].extend(requirement_errors)
    validation["warnings"] = list(
        dict.fromkeys(
            base_validation["warnings"]
            + validation["warnings"]
            + requirement_warnings
        )
    )

    prompt = str(spec.get("prompt") or "").strip()
    constraint_suffix = _constraint_prompt_suffix(spec)
    if constraint_suffix:
        prompt = prompt + "\n\n" + constraint_suffix
    reference_suffix = _reference_prompt_suffix(spec)
    if reference_suffix:
        prompt = prompt + "\n\n" + reference_suffix
    if delivery.get("prompt_suffix"):
        prompt = prompt + "\n\n" + delivery["prompt_suffix"]
    return {
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "capabilities": validation["capabilities"],
        "prompt": prompt,
        "provider_options": effective_options,
        "delivery": delivery,
    }


def apply_delivery_postprocess(path, delivery):
    """Apply a compiled delivery transform atomically and return diagnostics."""
    try:
        from image_postprocess import remove_solid_background
    except ImportError:  # pragma: no cover
        from scripts.image_postprocess import remove_solid_background

    operation = (delivery or {}).get("postprocess")
    if not operation:
        return None
    if operation.get("operation") != "remove-solid-background":
        raise ExecutionContractError(
            f"unsupported postprocess operation: {operation.get('operation')}"
        )

    output_path = Path(path)
    result = remove_solid_background(
        output_path.read_bytes(),
        tolerance=operation.get("tolerance", 24),
        feather=operation.get("feather", 1.0),
        matte_color=operation.get("matte_color"),
    )
    temporary = output_path.with_name(output_path.name + f".{uuid4().hex}.tmp")
    temporary.write_bytes(result.png_bytes)
    temporary.replace(output_path)
    return {
        "operation": operation["operation"],
        "metrics": result.metrics,
        "warnings": result.warnings,
    }
