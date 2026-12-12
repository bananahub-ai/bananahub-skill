"""Machine-readable image model capabilities and request validation."""

from __future__ import annotations

import copy
import json
import re
import warnings
from datetime import date
from functools import lru_cache
from pathlib import Path
from urllib import request
from uuid import uuid4


REGISTRY_PATH = Path(__file__).resolve().parents[1] / "references" / "model-registry.json"
UNKNOWN = "unknown"
_SIZE_RE = re.compile(r"^(\d+)[xX](\d+)$")
_ADVANCED_CAPABILITIES = (
    "edit",
    "mask",
    "max_input_images",
    "recommended_max_input_images",
    "image_sizes",
    "aspect_ratios",
    "custom_size",
    "native_transparency",
    "formats",
    "quality",
    "compression",
    "response_format",
    "input_fidelity",
    "grounding",
    "stateful",
    "streaming",
    "reference_limits",
)


CACHE_PATH = Path.home() / ".config" / "bananahub" / "model-registry.json"
MAX_REGISTRY_BYTES = 1024 * 1024


def _revision(data):
    if not re.fullmatch(r"3\.\d+\.\d+", data["version"]):
        raise ValueError("invalid registry version")
    return date.fromisoformat(data["updated"]), tuple(map(int, data["version"].split(".")))


def _parse_registry(raw):
    """Expand profiles once, including multi-level profiles defined out of order."""
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema_version") != 3:
        raise ValueError("model registry must use schema_version 3")
    _revision(data)
    providers, models = data["providers"], data["models"]
    if not providers or not models or not isinstance(providers, dict) or not isinstance(models, dict):
        raise ValueError("model registry must contain provider and model mappings")
    if not data.get("preset_edges") or any(type(n) is not int or n <= 0 for n in data["preset_edges"].values()):
        raise ValueError("invalid preset_edges")
    expanded = set()
    aliases = {key.lower(): key for key in models}
    if len(aliases) != len(models) or any(not key or key.strip() != key for key in models):
        raise ValueError("ambiguous or empty model id")

    def expand(key, trail=()):
        if key in expanded:
            return models[key]
        if key in trail or key not in models:
            raise ValueError(f"missing or cyclic capability_profile: {key}")
        entry = models[key]
        if base := entry.get("capability_profile"):
            parent = expand(base, (*trail, key))
            for field in ("family", "provider", "providers", "transport"):
                if field in parent:
                    entry.setdefault(field, copy.deepcopy(parent[field]))
            entry["capabilities"] = {**copy.deepcopy(parent["capabilities"]), **entry.get("capabilities", {})}
        caps = entry.get("capabilities")
        if not isinstance(caps, dict) or not isinstance(entry.get("providers"), list) or not entry["providers"]:
            raise ValueError(f"missing capabilities or providers for {key}")
        if entry.get("provider") not in entry["providers"]:
            raise ValueError(f"invalid primary provider for {key}")
        if not isinstance(entry.get("aliases", []), list) or not isinstance(entry.get("lifecycle", {}), dict):
            raise ValueError(f"invalid aliases or lifecycle for {key}")
        for flag in ("generate", "edit", "mask", "native_transparency"):
            if not isinstance(caps.get(flag), bool) and caps.get(flag) != UNKNOWN:
                raise ValueError(f"invalid {flag} for {key}")
        for field in ("image_sizes", "aspect_ratios", "quality", "formats"):
            values = caps.get(field, UNKNOWN)
            if values == UNKNOWN:
                continue
            if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
                raise ValueError(f"invalid {field} for {key}")
            if field == "image_sizes":
                for size in values:
                    if size.endswith("K") and size not in data["preset_edges"]:
                        raise ValueError(f"unknown size preset {size} for {key}")
        for field in ("max_input_images", "recommended_max_input_images"):
            n = caps.get(field, UNKNOWN)
            if n != UNKNOWN and (type(n) is not int or n < 0):
                raise ValueError(f"invalid {field} for {key}")
        for field in ("custom_size", "compression"):
            rules = caps.get(field, UNKNOWN)
            if rules == UNKNOWN:
                continue
            if not isinstance(rules, dict) or not isinstance(rules.get("supported"), bool):
                raise ValueError(f"invalid {field} for {key}")
            if field == "custom_size" and rules["supported"]:
                limits = ("max_edge", "multiple_of", "min_pixels", "max_pixels")
                if (any(type(rules.get(k)) is not int or rules[k] <= 0 for k in limits)
                        or rules["min_pixels"] > rules["max_pixels"]
                        or type(rules.get("max_aspect_ratio")) not in (int, float) or rules["max_aspect_ratio"] < 1):
                    raise ValueError(f"invalid custom_size limits for {key}")
            if field == "compression" and rules["supported"]:
                low, high = rules.get("min", 0), rules.get("max", 100)
                if (type(low) is not int or type(high) is not int or low > high
                        or not isinstance(rules.get("formats"), list)
                        or not all(isinstance(f, str) for f in rules["formats"])):
                    raise ValueError(f"invalid compression limits for {key}")
        for provider in entry["providers"]:
            if provider not in providers or providers[provider]["family"] != entry["family"]:
                raise ValueError(f"invalid provider {provider} for {key}")
        if entry.get("transport") and (entry["transport"] != "gemini-interactions" or entry["providers"] != ["google-ai-studio"]):
            raise ValueError(f"unsupported transport override for {key}")
        for alias in entry.get("aliases", []):
            if not isinstance(alias, str) or not alias or alias.strip() != alias:
                raise ValueError(f"invalid alias for {key}")
            if aliases.setdefault(alias.lower(), key) != key:
                raise ValueError(f"ambiguous model alias {alias}")
        expanded.add(key)
        return entry

    for key in models:
        expand(key)
    for provider, entry in providers.items():
        for key in [entry["default_model"], *entry.get("fallback_models", [])]:
            candidate = models.get(key, {})
            if provider not in candidate.get("providers", []) or candidate.get("lifecycle", {}).get("status") == "retired":
                raise ValueError(f"invalid default or fallback {key} for {provider}")
    return data


def _validate_update(raw, bundled):
    if len(raw) > MAX_REGISTRY_BYTES:
        raise ValueError("registry exceeds 1 MiB")
    data = _parse_registry(raw)
    # A data update can change defaults and models, never endpoint or gateway trust.
    def fixed_routes(registry):
        return {k: {n: v for n, v in p.items() if n not in {"default_model", "fallback_models", "sources"}}
                for k, p in registry["providers"].items()}
    if fixed_routes(data) != fixed_routes(bundled) or data.get("provider_aliases") != bundled.get("provider_aliases"):
        raise ValueError("provider changes require a runtime update")
    if _revision(data) < _revision(bundled):
        raise ValueError("registry is older than the bundled version")
    return data


@lru_cache(maxsize=1)
def active_registry():
    """Use a single consistent registry for this CLI invocation, without network I/O."""
    bundled = _parse_registry(REGISTRY_PATH.read_bytes())
    if CACHE_PATH.is_file():
        try:
            return _validate_update(CACHE_PATH.read_bytes(), bundled), "cache"
        except (ValueError, TypeError, AttributeError, KeyError, OSError, RecursionError) as exc:
            warnings.warn(f"Ignoring cached model registry ({exc})", RuntimeWarning)
    return bundled, "bundled"


def refresh_registry(source):
    """Explicit opt-in. Never send provider headers or mutate an installed skill."""
    if source.startswith("https://"):
        with request.urlopen(source, timeout=10) as response:
            if not response.geturl().startswith("https://"):
                raise ValueError("registry redirects must use HTTPS")
            raw = response.read(MAX_REGISTRY_BYTES + 1)
    elif "://" in source:
        raise ValueError("expected a local file or HTTPS URL")
    else:
        with Path(source).expanduser().open("rb") as stream:
            raw = stream.read(MAX_REGISTRY_BYTES + 1)
    data = _validate_update(raw, _parse_registry(REGISTRY_PATH.read_bytes()))
    if _revision(data) < _revision(active_registry()[0]):
        raise ValueError("registry is older than the current version")
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = CACHE_PATH.with_name(f".{CACHE_PATH.name}.{uuid4().hex}.tmp")
    try:
        temp.write_bytes(raw)
        temp.replace(CACHE_PATH)
    finally:
        temp.unlink(missing_ok=True)
    active_registry.cache_clear()
    return data


def load_registry(path=None) -> dict:
    """Return an independent copy for callers that need to modify the registry."""
    return _parse_registry(Path(path).read_bytes()) if path else copy.deepcopy(active_registry()[0])


def _registry(registry=None) -> dict:
    return registry if registry is not None else active_registry()[0]


def preset_edges():
    return _registry()["preset_edges"]


def _canonicalize_provider(provider, registry: dict) -> str:
    if provider is None:
        raise KeyError("provider is required")
    normalized = str(provider).strip().lower()
    normalized = registry.get("provider_aliases", {}).get(normalized, normalized)
    if normalized not in registry["providers"]:
        raise KeyError(f"unknown provider: {provider}")
    return normalized


def canonicalize_model(model, registry=None):
    """Resolve aliases while preserving explicit snapshot IDs for requests and lineage."""

    if model is None:
        return None
    value = str(model).strip()
    if not value:
        return value
    data = _registry(registry)
    normalized = value.lower()
    canonical_by_case = {item.lower(): item for item in data["models"]}
    if normalized in canonical_by_case:
        return canonical_by_case[normalized]

    aliases = {}
    for model_id, entry in data["models"].items():
        for alias in entry.get("aliases", []):
            aliases[str(alias).lower()] = model_id
    if normalized in aliases:
        return aliases[normalized]

    return value


def _model_profile(model, registry):
    """Return (entry, registered profile id) for canonical or pinned snapshot IDs."""
    if model in registry["models"]:
        return registry["models"][model], model
    normalized = str(model or "").lower()
    for model_id, entry in sorted(registry["models"].items(), key=lambda item: -len(item[1].get("snapshot_prefix", ""))):
        prefix = str(entry.get("snapshot_prefix") or "").lower()
        if prefix and normalized.startswith(prefix) and len(normalized) > len(prefix):
            return entry, model_id
    return None, None


def provider_default_model(provider, registry=None) -> str:
    data = _registry(registry)
    provider_id = _canonicalize_provider(provider, data)
    return canonicalize_model(data["providers"][provider_id]["default_model"], data)


def model_entry(model, registry=None):
    data = _registry(registry)
    canonical = canonicalize_model(model, data)
    entry, profile_id = _model_profile(canonical, data)
    if entry is None:
        return None
    result = copy.deepcopy(entry)
    result["id"] = canonical
    if profile_id != canonical:
        result["capability_profile_model"] = profile_id
    return result


def _unknown_capabilities() -> dict:
    capabilities = {"generate": UNKNOWN}
    capabilities.update({name: UNKNOWN for name in _ADVANCED_CAPABILITIES})
    capabilities["verification"] = UNKNOWN
    return capabilities


def _resolved_capabilities(provider_id: str, entry, registry: dict) -> dict:
    capabilities = copy.deepcopy(entry.get("capabilities", {})) if entry else _unknown_capabilities()
    provider = registry["providers"][provider_id]
    for name, value in provider.get("capability_overrides", {}).items():
        capabilities[name] = copy.deepcopy(value)
    capabilities["verification"] = provider.get("capability_verification", UNKNOWN)
    return capabilities


def _normalized_options(options) -> dict:
    if options is None:
        return {}
    if not isinstance(options, dict):
        options = vars(options)
    return {str(key).strip().lower().replace("-", "_"): value for key, value in options.items()}


def _option(options: dict, *names):
    for name in names:
        if name in options and options[name] is not None:
            return options[name]
    return None


def _is_requested(value) -> bool:
    if value is None or value is False:
        return False
    return str(value).strip().lower() not in {"", "0", "false", "none", "off", "no"}


def _validate_custom_size(value: str, rules: dict, errors: list[str]) -> None:
    match = _SIZE_RE.match(value)
    if not match:
        errors.append(f"image size `{value}` must be `WIDTHxHEIGHT`")
        return
    width, height = (int(item) for item in match.groups())
    max_edge = int(rules["max_edge"])
    multiple = int(rules["multiple_of"])
    pixels = width * height
    if max(width, height) > max_edge:
        errors.append(f"image size `{value}` exceeds the maximum edge of {max_edge}px")
    if width % multiple or height % multiple:
        errors.append(f"image size `{value}` must use dimensions divisible by {multiple}")
    if min(width, height) == 0 or max(width, height) / min(width, height) > float(rules["max_aspect_ratio"]):
        errors.append(f"image size `{value}` exceeds the maximum {rules['max_aspect_ratio']}:1 aspect ratio")
    if pixels < int(rules["min_pixels"]) or pixels > int(rules["max_pixels"]):
        errors.append(
            f"image size `{value}` must contain {rules['min_pixels']}..{rules['max_pixels']} pixels"
        )


def _validate_size(value, capabilities: dict, errors: list[str], warnings: list[str]) -> None:
    normalized = str(value).strip()
    available = capabilities.get("image_sizes", UNKNOWN)
    if available == UNKNOWN:
        warnings.append("image_sizes capability is unknown for this compatible endpoint; the request may be attempted")
        return
    canonical_values = {str(item).upper(): str(item) for item in available}
    if normalized.upper() in canonical_values and normalized.lower() != "custom":
        return
    if normalized.lower() == "custom":
        errors.append("custom image size must specify concrete `WIDTHxHEIGHT` dimensions")
        return
    custom = capabilities.get("custom_size") or {}
    if isinstance(custom, dict) and custom.get("supported") and _SIZE_RE.match(normalized):
        _validate_custom_size(normalized, custom, errors)
        return
    errors.append(f"image size `{normalized}` is not supported; expected one of: {', '.join(available)}")


def _validate_request(provider, model, command, options, input_count, has_mask, registry) -> dict:
    errors = []
    warnings = []
    try:
        provider_id = _canonicalize_provider(provider, registry)
    except KeyError as exc:
        return {"errors": [str(exc)], "warnings": [], "capabilities": {}}

    requested_model = model or provider_default_model(provider_id, registry)
    canonical = canonicalize_model(requested_model, registry)
    entry, profile_id = _model_profile(canonical, registry)
    provider_info = registry["providers"][provider_id]
    compatible = provider_info.get("capability_verification") == UNKNOWN

    if entry is None:
        if not compatible:
            return {
                "errors": [f"model `{requested_model}` is not registered for official provider `{provider_id}`"],
                "warnings": [],
                "capabilities": {},
            }
        warnings.append(f"model `{requested_model}` is not registered; compatible-endpoint capabilities are unknown")
    elif provider_id not in entry.get("providers", [entry.get("provider")]):
        if compatible:
            warnings.append(f"model `{canonical}` is not verified for compatible provider `{provider_id}`")
        else:
            errors.append(f"model `{canonical}` is not available through provider `{provider_id}`")

    capabilities = _resolved_capabilities(provider_id, entry, registry)
    lifecycle = entry.get("lifecycle", {}) if entry else {}
    status = lifecycle.get("status")
    if status == "retired" and not compatible:
        message = f"model `{canonical}` retired on {lifecycle.get('retirement', 'an unspecified date')}"
        errors.append(message + (f"; use `{lifecycle['replacement']}`" if lifecycle.get("replacement") else ""))
    if status in {"deprecated", "legacy"}:
        replacement = lifecycle.get("replacement")
        retirement = lifecycle.get("retirement")
        detail = f"model `{canonical}` is {status}"
        if retirement:
            detail += f" and retires on {retirement}"
        if replacement:
            detail += f"; use `{replacement}`"
        warnings.append(detail)

    command_id = str(command or "").strip().lower()
    if command_id not in {"generate", "edit"}:
        errors.append("command must be `generate` or `edit`")
    else:
        support = capabilities.get(command_id, UNKNOWN)
        if support is False:
            errors.append(f"model `{canonical}` does not support `{command_id}`")
        elif support == UNKNOWN:
            warnings.append(f"`{command_id}` support is unknown for this compatible endpoint; the request may be attempted")

    if has_mask:
        if command_id != "edit":
            errors.append("masks are only valid for edit requests")
        mask_support = capabilities.get("mask", UNKNOWN)
        if mask_support is False:
            errors.append(f"model `{canonical}` does not support native mask edits")
        elif mask_support == UNKNOWN:
            warnings.append("mask support is unknown for this compatible endpoint; the request may be attempted")

    try:
        count = int(input_count)
    except (TypeError, ValueError):
        count = -1
    if count < 0:
        errors.append("input_count must be a non-negative integer")
    elif count:
        maximum = capabilities.get("max_input_images", UNKNOWN)
        if maximum == UNKNOWN:
            warnings.append("input image limits are unknown for this compatible endpoint; the request may be attempted")
        elif count > int(maximum):
            errors.append(f"{count} input images exceed the model limit of {maximum}")
        recommended = capabilities.get("recommended_max_input_images", maximum)
        if isinstance(recommended, int) and count > recommended and (maximum == UNKNOWN or count <= maximum):
            warnings.append(f"{count} input images exceed the recommended limit of {recommended}")

    normalized_options = _normalized_options(options)
    image_size = _option(normalized_options, "image_size", "native_image_size")
    openai_size = _option(normalized_options, "openai_size")
    if image_size is not None:
        _validate_size(image_size, capabilities, errors, warnings)
    if openai_size is not None and str(openai_size) != str(image_size):
        _validate_size(openai_size, capabilities, errors, warnings)

    aspect = _option(normalized_options, "aspect", "aspect_ratio")
    if aspect is not None:
        supported = capabilities.get("aspect_ratios", UNKNOWN)
        if supported == UNKNOWN:
            warnings.append("aspect ratio support is unknown for this compatible endpoint; the request may be attempted")
        elif str(aspect).lower() not in {str(item).lower() for item in supported}:
            if not (openai_size and _SIZE_RE.fullmatch(str(openai_size)) and provider_id == "openai"
                    and re.fullmatch(r"[1-9]\d*:[1-9]\d*", str(aspect))):
                errors.append(f"aspect ratio `{aspect}` is not supported")
    if openai_size is not None and aspect not in (None, "", "auto"):
        size_match = _SIZE_RE.match(str(openai_size).strip())
        aspect_match = re.match(r"^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$", str(aspect).strip())
        if size_match and aspect_match and int(size_match[2]) and float(aspect_match[1]) and float(aspect_match[2]):
            width, height = (int(item) for item in size_match.groups())
            numerator, denominator = (float(item) for item in aspect_match.groups())
            expected_ratio = numerator / denominator
            if abs(width / height - expected_ratio) / expected_ratio > 0.01:
                errors.append(
                    f"openai_size `{openai_size}` conflicts with aspect ratio `{aspect}`"
                )

    background = _option(normalized_options, "background")
    if str(background or "").strip().lower() == "transparent":
        native = capabilities.get("native_transparency", UNKNOWN)
        if native is True and capabilities.get("transparency_preview"):
            warnings.append("Native transparency is in preview for this model. Use derived-solid-key if unavailable.")
        if native is False:
            errors.append(
                f"model `{canonical}` has no native transparent output; generate a solid-color background and remove it in deterministic post-processing"
            )
        elif native == UNKNOWN:
            warnings.append("native transparency is unknown for this compatible endpoint; derived post-processing remains available")

    output_format = _option(normalized_options, "output_format", "format")
    normalized_format = str(output_format or "").strip().lower()
    if normalized_format == "jpg":
        normalized_format = "jpeg"
    if output_format is not None:
        formats = capabilities.get("formats", UNKNOWN)
        if formats == UNKNOWN:
            warnings.append("output format support is unknown for this compatible endpoint; the request may be attempted")
        elif normalized_format not in {str(item).lower() for item in formats}:
            errors.append(f"output format `{output_format}` is not supported")

    quality = _option(normalized_options, "quality")
    if quality is not None:
        supported = capabilities.get("quality", UNKNOWN)
        if supported == UNKNOWN:
            warnings.append("quality presets are unknown for this compatible endpoint; the request may be attempted")
        elif str(quality).lower() not in {str(item).lower() for item in supported}:
            errors.append(f"quality `{quality}` is not supported")

    compression_value = _option(normalized_options, "output_compression", "compression")
    if compression_value is not None:
        compression = capabilities.get("compression", UNKNOWN)
        if compression == UNKNOWN:
            warnings.append("compression support is unknown for this compatible endpoint; the request may be attempted")
        elif not compression.get("supported"):
            errors.append(f"model `{canonical}` does not support native output compression")
        else:
            compression_formats = {str(item).lower() for item in compression.get("formats", [])}
            if normalized_format not in compression_formats:
                errors.append(f"output compression requires one of: {', '.join(compression.get('formats', []))}")
            try:
                compression_number = int(compression_value)
            except (TypeError, ValueError):
                errors.append("output compression must be an integer")
            else:
                if compression_number < int(compression.get("min", 0)) or compression_number > int(compression.get("max", 100)):
                    errors.append(
                        f"output compression must be between {compression.get('min', 0)} and {compression.get('max', 100)}"
                    )

    response_format = _option(normalized_options, "response_format")
    if response_format is not None:
        support = capabilities.get("response_format", UNKNOWN)
        if support is False:
            errors.append(f"model `{canonical}` does not accept `response_format`")
        elif support == UNKNOWN:
            warnings.append("response_format support is unknown for this compatible endpoint; the request may be attempted")

    fidelity = _option(normalized_options, "input_fidelity")
    if fidelity is not None:
        supported = capabilities.get("input_fidelity", UNKNOWN)
        normalized_fidelity = str(fidelity).strip().lower()
        if supported == UNKNOWN:
            warnings.append("input fidelity controls are unknown for this compatible endpoint; the request may be attempted")
        elif supported == "fixed_high":
            if normalized_fidelity != "high":
                errors.append("input fidelity is fixed at `high` for this model")
            else:
                warnings.append("input fidelity is already fixed at `high`; the explicit option is unnecessary")
        elif isinstance(supported, list) and normalized_fidelity not in {str(item).lower() for item in supported}:
            errors.append(f"input fidelity `{fidelity}` is not supported")

    grounding = _option(normalized_options, "grounding")
    if _is_requested(grounding):
        support = capabilities.get("grounding", UNKNOWN)
        if support is False:
            errors.append(f"model `{canonical}` does not support grounding")
        elif support == UNKNOWN:
            warnings.append("grounding support is unknown for this compatible endpoint; the request may be attempted")
        elif isinstance(support, dict):
            grounding_id = str(grounding).strip().lower()
            if grounding is True:
                grounding_id = "google_search"
            if grounding_id in {"search", "web", "web_search"}:
                grounding_id = "google_search"
            if not support.get(grounding_id, False):
                errors.append(f"grounding mode `{grounding}` is not supported")

    for option_name, capability_name in (("stateful", "stateful"), ("stream", "streaming"), ("streaming", "streaming")):
        value = _option(normalized_options, option_name)
        if not _is_requested(value):
            continue
        support = capabilities.get(capability_name, UNKNOWN)
        if support is False:
            errors.append(f"model `{canonical}` does not support `{capability_name}`")
        elif support == UNKNOWN:
            warnings.append(f"{capability_name} support is unknown for this compatible endpoint; the request may be attempted")

    return {"errors": errors, "warnings": list(dict.fromkeys(warnings)), "capabilities": capabilities}


def validate_request(provider, model, command, options, input_count=0, has_mask=False) -> dict:
    """Validate a provider-native request without blocking unknown gateway features."""

    return _validate_request(provider, model, command, options, input_count, has_mask, _registry())


def fallback_candidates(
    provider,
    model=None,
    command=None,
    options=None,
    input_count=0,
    has_mask=False,
    registry=None,
) -> list[str]:
    """Return ordered, capability-compatible fallbacks for the selected provider."""

    data = _registry(registry)
    provider_id = _canonicalize_provider(provider, data)
    current = canonicalize_model(model or provider_default_model(provider_id, data), data)
    _, current_profile_id = _model_profile(current, data)
    candidates = []
    for candidate in data["providers"][provider_id].get("fallback_models", []):
        canonical = canonicalize_model(candidate, data)
        if canonical == current or canonical == current_profile_id or canonical in candidates:
            continue
        if command is not None:
            validation = _validate_request(
                provider_id,
                canonical,
                command,
                options,
                input_count,
                has_mask,
                data,
            )
            if validation["errors"]:
                continue
        candidates.append(canonical)
    return candidates


def transport(provider, model, registry=None):
    """Determine the executable adapter, retaining gateway-specific protocols."""
    data = _registry(registry)
    provider = _canonicalize_provider(provider, data)
    entry, _ = _model_profile(canonicalize_model(model, data), data)
    if entry and provider in entry['providers'] and entry.get('transport'):
        return entry['transport']
    return 'genai' if data['providers'][provider]['family'] == 'gemini-image' else 'openai-rest'


def catalog(provider=None, model=None, requires=(), registry=None):
    """Compact discovery by default. Only expand one model when asked."""
    data = _registry(registry)
    canonical = canonicalize_model(model, data)
    provider = _canonicalize_provider(provider, data) if provider else None
    entries = [(canonical, model_entry(canonical, data))] if model else data['models'].items()
    results = []
    for key, entry in entries:
        if not entry:
            raise ValueError(f'Unknown model {model}')
        lifecycle = entry.get('lifecycle', {})
        if lifecycle.get('status') == 'retired' and not model:
            continue
        route = provider or entry.get('provider') or entry['providers'][0]
        if route not in entry['providers']:
            continue
        caps = _resolved_capabilities(route, entry, data)
        if any(caps.get(feature) is not True for feature in requires):
            continue
        row = {'id': key, 'provider': route, 'default': key == data['providers'][route]['default_model'],
               'transport': transport(route, key, data), 'status': lifecycle.get('status', 'active')}
        if model:
            row.update(aliases=entry.get('aliases', []), providers=entry['providers'], capabilities=caps,
                       lifecycle=lifecycle, sources=entry.get('sources', data['providers'][route].get('sources', [])))
        else:
            row.update({name: caps.get(name, UNKNOWN) for name in ('edit', 'mask', 'native_transparency')})
        results.append(row)
    if model and not results:
        raise ValueError(f'No matching registry route for {model}')
    return results
