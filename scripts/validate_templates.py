#!/usr/bin/env python3
"""Validate compact recipes and legacy template metadata."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_TEMPLATE_ROOT = ROOT / "references" / "templates"
TEMPLATE_ROOTS = [BUNDLED_TEMPLATE_ROOT]
VALID_SCHEMA_VERSIONS = {1, 2, 3}
VALID_TYPES = {"prompt", "workflow"}
VALID_QUALITIES = {"best", "good", "ok", "untested"}
VALID_VERIFICATION_STATUSES = {"untested", "sampled", "verified"}
VALID_BACKGROUNDS = {"any", "opaque", "transparent"}
VALID_TRANSPARENCY = {"none", "native", "derived-solid-key", "either"}
CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9_-]*$")


class FrontmatterError(ValueError):
    """Raised when the supported YAML subset is malformed."""


def split_unquoted(value, delimiter=","):
    parts = []
    start = 0
    quote = None
    depth = 0
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote:
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif char == delimiter and depth == 0:
            parts.append(value[start:index].strip())
            start = index + 1
    parts.append(value[start:].strip())
    return parts


def strip_inline_comment(value):
    quote = None
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote:
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
        elif char == "#" and (index == 0 or value[index - 1].isspace()):
            return value[:index].rstrip()
    return value.rstrip()


def split_mapping_field(value):
    quote = None
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote:
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
        elif char == ":":
            key = value[:index].strip()
            if re.fullmatch(r"[A-Za-z_][\w-]*", key):
                return key, value[index + 1 :].strip()
            return None
    return None


def coerce(value):
    value = strip_inline_comment(value.strip())
    if not value:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        return value[1:-1]
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "~"}:
        return None
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    if re.fullmatch(r"-?(?:\d+\.\d*|\d*\.\d+)", value):
        return float(value)
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [] if not inner else [coerce(part) for part in split_unquoted(inner)]
    if value.startswith("{") and value.endswith("}"):
        inner = value[1:-1].strip()
        result = {}
        if not inner:
            return result
        for part in split_unquoted(inner):
            field = split_mapping_field(part)
            if not field:
                raise FrontmatterError(f"invalid inline mapping item: {part}")
            key, item_value = field
            result[key] = coerce(item_value)
        return result
    return value


def tokenize_yaml(raw):
    tokens = []
    for line_number, raw_line in enumerate(raw.splitlines(), start=1):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if "\t" in raw_line[: len(raw_line) - len(raw_line.lstrip())]:
            raise FrontmatterError(f"line {line_number}: tabs are not allowed for indentation")
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        tokens.append((indent, raw_line.strip(), line_number))
    return tokens


def parse_simple_yaml(raw):
    tokens = tokenize_yaml(raw)
    if not tokens:
        return {}

    def parse_node(index, indent):
        if tokens[index][0] != indent:
            raise FrontmatterError(
                f"line {tokens[index][2]}: unexpected indentation {tokens[index][0]}, expected {indent}"
            )
        if tokens[index][1].startswith("- "):
            return parse_list(index, indent)
        return parse_map(index, indent)

    def parse_map(index, indent):
        result = {}
        while index < len(tokens):
            current_indent, content, line_number = tokens[index]
            if current_indent < indent:
                break
            if current_indent > indent:
                raise FrontmatterError(f"line {line_number}: unexpected indentation")
            if content.startswith("- "):
                break
            field = split_mapping_field(content)
            if not field:
                raise FrontmatterError(f"line {line_number}: expected key: value")
            key, value = field
            if key in result:
                raise FrontmatterError(f"line {line_number}: duplicate key: {key}")
            index += 1
            if value:
                result[key] = coerce(value)
            elif index < len(tokens) and tokens[index][0] > indent:
                child_indent = tokens[index][0]
                result[key], index = parse_node(index, child_indent)
            else:
                result[key] = {}
        return result, index

    def parse_list(index, indent):
        result = []
        while index < len(tokens):
            current_indent, content, line_number = tokens[index]
            if current_indent < indent:
                break
            if current_indent != indent or not content.startswith("- "):
                break
            item_text = content[2:].strip()
            index += 1
            if not item_text:
                if index >= len(tokens) or tokens[index][0] <= indent:
                    result.append(None)
                else:
                    item, index = parse_node(index, tokens[index][0])
                    result.append(item)
                continue

            field = split_mapping_field(item_text)
            if not field:
                result.append(coerce(item_text))
                continue

            key, value = field
            item = {}
            if value:
                item[key] = coerce(value)
            elif index < len(tokens) and tokens[index][0] > indent:
                item[key], index = parse_node(index, tokens[index][0])
            else:
                item[key] = {}

            if index < len(tokens) and tokens[index][0] > indent:
                extra_indent = tokens[index][0]
                extra, index = parse_map(index, extra_indent)
                for extra_key, extra_value in extra.items():
                    if extra_key in item:
                        raise FrontmatterError(
                            f"line {line_number}: duplicate list item key: {extra_key}"
                        )
                    item[extra_key] = extra_value
            result.append(item)
        return result, index

    result, final_index = parse_node(0, tokens[0][0])
    if final_index != len(tokens):
        raise FrontmatterError(f"line {tokens[final_index][2]}: could not parse frontmatter")
    if not isinstance(result, dict):
        raise FrontmatterError("frontmatter root must be a mapping")
    return result


def parse_frontmatter(path):
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---", text)
    if not match:
        return None, text, None
    try:
        return parse_simple_yaml(match.group(1)), text, None
    except FrontmatterError as exc:
        return None, text, str(exc)


def load_registry():
    try:
        import model_registry
    except ImportError:
        from scripts import model_registry
    data = model_registry.load_registry()
    return data["providers"], data["models"]


def is_bundled(path):
    try:
        path.resolve().relative_to(BUNDLED_TEMPLATE_ROOT.resolve())
        return True
    except ValueError:
        return False


def validate_string_list(value, field_name, errors, allow_empty=False):
    if not isinstance(value, list):
        errors.append(f"{field_name} must be a list")
        return []
    if not value and not allow_empty:
        errors.append(f"{field_name} must contain at least one entry")
    seen = set()
    for item in value:
        if not isinstance(item, str) or not CAPABILITY_ID.fullmatch(item):
            errors.append(f"{field_name} has invalid entry: {item!r}")
            continue
        if item in seen:
            errors.append(f"{field_name} has duplicate entry: {item}")
        seen.add(item)
    return value


def validate_verification(model, model_id, errors, warnings, required):
    verification = model.get("verification")
    if not isinstance(verification, dict):
        if required:
            errors.append(f"model {model_id} missing verification mapping")
        return
    status = verification.get("status")
    if status not in VALID_VERIFICATION_STATUSES:
        errors.append(f"model {model_id} has invalid verification.status: {status}")
    tested_at = verification.get("tested_at")
    if tested_at is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(tested_at)):
        errors.append(f"model {model_id} verification.tested_at must use YYYY-MM-DD")
    sample_count = verification.get("sample_count")
    if sample_count is not None and (
        not isinstance(sample_count, int) or isinstance(sample_count, bool) or sample_count < 1
    ):
        errors.append(f"model {model_id} verification.sample_count must be a positive integer")
    eval_dataset = verification.get("eval_dataset")
    if eval_dataset is not None and (not isinstance(eval_dataset, str) or not eval_dataset.strip()):
        errors.append(f"model {model_id} verification.eval_dataset must be a non-empty string")
    if status in {"sampled", "verified"} and not any(
        verification.get(key) is not None for key in ("tested_at", "sample_count", "eval_dataset")
    ):
        warnings.append(
            f"model {model_id} is {status} without tested_at, sample_count, or eval_dataset evidence"
        )


def validate_model_entry(model, identifier_key, errors, warnings, require_v3):
    if not isinstance(model, dict):
        errors.append("model entry must be a mapping")
        return None
    model_id = model.get(identifier_key)
    if not model_id:
        errors.append(f"model entry missing {identifier_key}")
        return None
    quality = model.get("quality")
    if quality is not None and quality not in VALID_QUALITIES:
        errors.append(f"model {model_id} has invalid quality: {quality}")
    if require_v3 and "tested" in model:
        errors.append(f"model {model_id} uses legacy tested flag; use verification.status")
    validate_verification(model, model_id, errors, warnings, require_v3)
    return model_id


def validate_v3_contract(fm, body, template_type, errors):
    capability_requirements = fm.get("capability_requirements")
    if not isinstance(capability_requirements, dict):
        errors.append("missing capability_requirements mapping")
    else:
        required = validate_string_list(
            capability_requirements.get("required"),
            "capability_requirements.required",
            errors,
        )
        optional = validate_string_list(
            capability_requirements.get("optional"),
            "capability_requirements.optional",
            errors,
            allow_empty=True,
        )
        if isinstance(required, list) and isinstance(optional, list):
            overlap = sorted(set(required) & set(optional))
            if overlap:
                errors.append(
                    "capability_requirements required/optional overlap: " + ", ".join(overlap)
                )
        delivery = capability_requirements.get("delivery")
        if not isinstance(delivery, dict):
            errors.append("capability_requirements.delivery must be a mapping")
        else:
            background = delivery.get("background")
            transparency = delivery.get("transparency")
            if background not in VALID_BACKGROUNDS:
                errors.append(f"invalid delivery.background: {background}")
            if transparency not in VALID_TRANSPARENCY:
                errors.append(f"invalid delivery.transparency: {transparency}")
            if background == "opaque" and transparency not in {None, "none"}:
                errors.append("opaque delivery must use transparency: none")
            if background == "transparent" and transparency == "none":
                errors.append("transparent delivery cannot use transparency: none")

    acceptance = fm.get("acceptance")
    if not isinstance(acceptance, dict):
        errors.append("missing acceptance mapping")
        hard_gates = []
    else:
        hard_gates = validate_string_list(
            acceptance.get("hard_gates"), "acceptance.hard_gates", errors
        )
        validate_string_list(
            acceptance.get("scored_dimensions"), "acceptance.scored_dimensions", errors
        )

    if template_type == "workflow":
        for gate in ("approved_baseline_recorded", "allowed_delta_respected"):
            if gate not in hard_gates:
                errors.append(f"workflow acceptance.hard_gates missing: {gate}")
        if not re.search(r"\bapproved_baseline\b", body):
            errors.append("workflow body must explicitly define approved_baseline")
        if not re.search(r"\ballowed_delta\b", body):
            errors.append("workflow body must explicitly define allowed_delta")


def compact_recipe(fm):
    """Normalize the small author-facing format without guessing provider support."""
    name = fm.get("name")
    if not isinstance(name, str) or not CAPABILITY_ID.fullmatch(name):
        raise FrontmatterError("name must be a lowercase recipe ID")
    if not isinstance(fm.get("title"), str) or not fm["title"].strip():
        raise FrontmatterError("title is required")
    kind = fm.get("type", "prompt")
    source = fm.get("input", "text")
    if kind not in VALID_TYPES or source not in ("text", "image", "either"):
        raise FrontmatterError("expected type prompt/workflow and input text/image/either")
    aspect = fm.get("aspect", "source" if source == "image" else "1:1")
    if not re.fullmatch(r"[1-9]\d*:[1-9]\d*", str(aspect)) and not (source == "image" and aspect == "source"):
        raise FrontmatterError("expected a positive aspect ratio, or source for edits")
    background = fm.get("background", "any")
    if background not in VALID_BACKGROUNDS:
        raise FrontmatterError("invalid recipe background")
    checks = fm.get("review", [])
    errors = []
    validate_string_list(checks, "review", errors, allow_empty=True)
    if errors:
        raise FrontmatterError(", ".join(errors))
    return {"id": name, "type": kind, "aspect": aspect, "version": fm.get("version"),
            "category": fm["title"], "acceptance": {"hard_gates": checks},
            "capabilities": {"generation": source != "image", "edit": source != "text"},
            "capability_requirements": {"delivery": {"background": background}}}


def validate_template(path, providers, models):
    errors = []
    warnings = []
    fm, body, parse_error = parse_frontmatter(path)
    if parse_error:
        return [f"invalid frontmatter: {parse_error}"], warnings
    if fm is None:
        return ["missing frontmatter"], warnings

    if "name" in fm and "schema_version" not in fm:
        try:
            compact_recipe(fm)
            if not re.search(r"^## (?:Prompt|Steps)\s*$", body, re.MULTILINE):
                errors.append("recipe needs a Prompt or Steps section")
        except (FrontmatterError, TypeError) as exc:
            errors.append(str(exc))
        return errors, warnings

    bundled = is_bundled(path)
    schema_version = fm.get("schema_version", 1)
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        errors.append("schema_version must be an integer")
        schema_version = 1
    elif schema_version not in VALID_SCHEMA_VERSIONS:
        errors.append(f"unsupported schema_version: {schema_version}")
    if bundled and schema_version != 3:
        errors.append("bundled templates must use schema_version: 3")
    require_v3 = schema_version == 3

    required_fields = [
        "title",
        "title_en",
        "author",
        "version",
        "profile",
        "aspect",
        "tags",
        "difficulty",
    ]
    if require_v3:
        required_fields.append("id")
    for key in required_fields:
        if not fm.get(key):
            errors.append(f"missing required field: {key}")

    template_type = fm.get("type", "prompt")
    if template_type not in VALID_TYPES:
        errors.append(f"invalid type: {template_type}")

    tags = fm.get("tags")
    if not isinstance(tags, list) or len(tags) < 3:
        errors.append("tags must contain at least 3 entries")

    legacy_models = fm.get("models")
    provider_matrix = fm.get("providers")
    if not legacy_models and not provider_matrix:
        errors.append("missing models/providers compatibility metadata")
    if legacy_models:
        if not isinstance(legacy_models, list):
            errors.append("models must be a list")
        else:
            for model in legacy_models:
                model_id = validate_model_entry(
                    model, "name", errors, warnings, require_v3
                )
                if model_id and models and model_id not in models:
                    message = f"model not found in registry: {model_id}"
                    (errors if bundled and require_v3 else warnings).append(message)

    if provider_matrix:
        if not isinstance(provider_matrix, list):
            errors.append("providers must be a list")
        else:
            for provider in provider_matrix:
                provider_id = provider.get("id") if isinstance(provider, dict) else None
                if not provider_id:
                    errors.append("provider entry missing id")
                    continue
                if providers and provider_id not in providers:
                    message = f"provider not found in registry: {provider_id}"
                    (errors if bundled and require_v3 else warnings).append(message)
                model_entries = provider.get("models", [])
                if not isinstance(model_entries, list) or not model_entries:
                    errors.append(f"provider {provider_id} must list at least one model")
                    continue
                for model in model_entries:
                    model_id = validate_model_entry(
                        model, "id", errors, warnings, require_v3
                    )
                    if model_id and models and model_id not in models:
                        message = f"model not found in registry: {model_id}"
                        (errors if bundled and require_v3 else warnings).append(message)
    elif require_v3:
        errors.append("schema v3 templates require providers compatibility metadata")

    if require_v3:
        validate_v3_contract(fm, body, template_type, errors)

    samples = fm.get("samples", [])
    if samples and not isinstance(samples, list):
        errors.append("samples must be a list")
    elif isinstance(samples, list):
        for sample in samples:
            if not isinstance(sample, dict):
                errors.append("sample entry must be a mapping")
                continue
            sample_label = sample.get("file", "<unknown>")
            if sample.get("provider") and not sample.get("model"):
                errors.append(f"sample {sample_label} has provider but no model")
            if require_v3:
                for field in ("file", "provider", "model", "prompt_variant", "prompt"):
                    if not sample.get(field):
                        errors.append(f"sample {sample_label} missing {field}")
                if not sample.get("aspect") and not sample.get("size"):
                    errors.append(f"sample {sample_label} missing aspect or size")
            if sample.get("file"):
                sample_path = (path.parent / sample["file"]).resolve()
                try:
                    sample_path.relative_to(path.parent.resolve())
                except ValueError:
                    errors.append(f"sample path escapes template directory: {sample['file']}")
                    continue
                if not sample_path.exists():
                    warnings.append(f"sample file missing: {sample['file']}")

    if template_type == "prompt":
        required_sections = ["## Prompt Template"]
        if require_v3:
            required_sections.extend(["## Variables", "## Tips"])
    else:
        required_sections = ["## Steps"]
        if require_v3:
            required_sections = [
                "## Goal",
                "## When To Use",
                "## Inputs",
                "## Steps",
                "## Prompt Blocks",
                "## Success Checks",
            ]
    for section in required_sections:
        if section not in body:
            errors.append(f"{template_type} template missing {section} section")
    return errors, warnings


def iter_templates(paths):
    seen = set()
    for candidate in paths:
        path = candidate.expanduser()
        templates = []
        if path.is_file():
            templates = [path]
        elif (path / "template.md").is_file():
            templates = [path / "template.md"]
        elif path.exists():
            templates = sorted(path.glob("*/template.md"))
        for template in templates:
            resolved = template.resolve()
            if resolved not in seen:
                seen.add(resolved)
                yield template


def main():
    paths = [Path(arg) for arg in sys.argv[1:]] if len(sys.argv) > 1 else TEMPLATE_ROOTS
    providers, models = load_registry()
    failed = False
    checked = 0
    for template in iter_templates(paths):
        checked += 1
        errors, warnings = validate_template(template, providers, models)
        try:
            rel = template.resolve().relative_to(ROOT)
        except ValueError:
            rel = template
        for warning in warnings:
            print(f"WARN {rel}: {warning}")
        for error in errors:
            failed = True
            print(f"ERROR {rel}: {error}")
    print(f"checked {checked} template(s)")
    if checked == 0:
        print("ERROR no template.md files found")
        failed = True
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
