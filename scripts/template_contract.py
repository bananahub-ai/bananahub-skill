#!/usr/bin/env python3
"""Compile BananaHub templates into a GenerationSpec."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

try:
    import generation_spec
    import model_registry
    from validate_templates import parse_frontmatter, compact_recipe
except ImportError:  # pragma: no cover
    from scripts import generation_spec, model_registry
    from scripts.validate_templates import parse_frontmatter, compact_recipe


class TemplateContractError(ValueError):
    """Raised when a template cannot be compiled for the selected route."""


def _sha256_path(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _selected_model(metadata, provider, model):
    canonical = model_registry.canonicalize_model(model)
    provider_entry = next(
        (
            item
            for item in metadata.get("providers") or []
            if isinstance(item, dict) and item.get("id") == provider
        ),
        None,
    )
    if provider_entry is None:
        raise TemplateContractError(
            f"template `{metadata.get('id')}` does not declare provider `{provider}`"
        )
    model_entry = next(
        (
            item
            for item in provider_entry.get("models") or []
            if isinstance(item, dict)
            and model_registry.canonicalize_model(item.get("id")) == canonical
        ),
        None,
    )
    if model_entry is None:
        raise TemplateContractError(
            f"template `{metadata.get('id')}` does not declare model `{canonical}` for `{provider}`"
        )
    return canonical, model_entry


def _approved_record(value):
    if value in (None, "", {}):
        return None
    if isinstance(value, dict):
        record = {
            key: value[key]
            for key in ("id", "path", "sha256")
            if value.get(key) not in (None, "")
        }
    else:
        text = str(value).strip()
        if text.lower().startswith("sha256:"):
            record = {"sha256": text.split(":", 1)[1]}
        else:
            path = Path(text).expanduser()
            looks_like_path = path.exists() or path.suffix.lower() in {
                ".png",
                ".jpg",
                ".jpeg",
                ".webp",
                ".gif",
                ".tiff",
            }
            record = {"path": str(path.resolve(strict=False))} if looks_like_path else {"id": text}
    if record.get("path"):
        path = Path(record["path"]).expanduser().resolve(strict=False)
        record["path"] = str(path)
        if path.exists():
            actual_hash = _sha256_path(path)
            expected_hash = record.get("sha256")
            if expected_hash and str(expected_hash).lower() != actual_hash:
                raise TemplateContractError(
                    "approved baseline path does not match its declared SHA-256"
                )
            record["sha256"] = actual_hash
    return record


def compile_template_spec(
    metadata,
    *,
    prompt,
    task,
    provider=None,
    model=None,
    baseline=None,
    approved_baseline=None,
    allowed_delta=None,
    prompt_variant=None,
    privacy_class="internal",
    template_repo=None,
    template_distribution="bundled",
    template_source="curated",
):
    """Allow an unpinned recipe to follow the selected runtime profile."""
    compact = "name" in metadata and "schema_version" not in metadata
    if compact:
        try:
            metadata = compact_recipe(metadata)
        except (ValueError, TypeError) as exc:
            raise TemplateContractError(str(exc)) from exc
    elif metadata.get("schema_version") != 3:
        raise TemplateContractError("expected a compact recipe or schema_version 3")
    template_type = metadata.get("type")
    if template_type not in {"prompt", "workflow"}:
        raise TemplateContractError("template type must be prompt or workflow")
    capability_key = "generation" if task == "generate" else "edit"
    if not (metadata.get("capabilities") or {}).get(capability_key):
        raise TemplateContractError(
            f"template `{metadata.get('id')}` does not support task `{task}`"
        )
    if task == "edit" and not baseline:
        raise TemplateContractError("edit template compilation requires a baseline input")
    if template_type == "workflow" and allowed_delta and not approved_baseline:
        raise TemplateContractError(
            "workflow refinements require an approved_baseline when allowed_delta is set"
        )

    if compact:
        canonical_model = model_registry.canonicalize_model(model)
        model_entry = {}
        selected_variant = "base"
        if prompt_variant not in (None, "base"):
            raise TemplateContractError("compact recipes use a shared base prompt")
    else:
        if not provider or not model:
            raise TemplateContractError("v3 templates require an explicit provider and model")
        canonical_model, model_entry = _selected_model(metadata, provider, model)
        selected_variant = prompt_variant or model_entry.get("prompt_variant")
        declared_variants = set((metadata.get("prompt_variants") or {}).keys())
        if selected_variant not in declared_variants:
            raise TemplateContractError(
                f"prompt variant `{selected_variant}` is not declared by template `{metadata.get('id')}`"
            )

    requirements = deepcopy(metadata.get("capability_requirements") or {})
    if compact:
        requirements["required"] = [task]
    acceptance = deepcopy(metadata.get("acceptance") or {})
    if template_type == "workflow" and not approved_baseline and not allowed_delta:
        acceptance["hard_gates"] = [gate for gate in acceptance.get("hard_gates", [])
                                    if gate not in {"approved_baseline_recorded", "allowed_delta_respected"}]
    delivery = requirements.get("delivery") or {}
    background = {
        "any": "auto",
        "opaque": "opaque",
        "transparent": "transparent",
    }.get(delivery.get("background", "any"))
    transparency_mode = {
        "none": "auto",
        "either": "auto",
        "native": "native",
        "derived-solid-key": "derived-solid-key",
    }.get(delivery.get("transparency", "none"))
    if background is None or transparency_mode is None:
        raise TemplateContractError("template delivery metadata is invalid")

    approved = _approved_record(approved_baseline)
    references = []
    if task == "edit":
        references.append({"path": str(Path(baseline).resolve(strict=False)), "role": "baseline"})

    verification = deepcopy(model_entry.get("verification") or {})
    spec = {
        "schema_version": generation_spec.SCHEMA_VERSION,
        "task": task,
        "prompt": str(prompt).strip(),
        "target_use": metadata.get("category") or metadata.get("profile"),
        "privacy_class": privacy_class,
        "constraints": {
            "exact_text": [],
            "must_keep": [],
            "must_avoid": [],
            "approved_baseline": approved,
            "allowed_delta": allowed_delta,
        },
        "output": {
            "aspect_ratio": "source" if compact and task == "edit" else metadata.get("aspect") or ("source" if task == "edit" else "1:1"),
            "image_size": None,
            "exact_size": None,
            "quality": None,
            "background": background,
            "format": "png",
            "provider_format": None,
            "provider_compression": None,
            "compression": None,
            "count": 1,
            "post_resize": None,
            "transparency_mode": transparency_mode,
            "matte_color": "auto",
            "matte_tolerance": 24,
            "matte_feather": 1.0,
        },
        "references": references,
        "acceptance": acceptance,
        "capability_requirements": requirements,
        "provenance": {
            "template": {
                "id": metadata.get("id"),
                "version": metadata.get("version"),
                "schema_version": metadata.get("schema_version", "recipe"),
                "type": template_type,
                "repo": template_repo,
                "distribution": template_distribution,
                "source": template_source,
                "provider": provider,
                "model": canonical_model,
                "prompt_variant": selected_variant,
                "verification": verification,
            }
        },
        "route": {"provider": provider, "model": canonical_model},
    }
    errors = generation_spec.validate_spec(spec)
    if errors:
        raise TemplateContractError("; ".join(errors))
    return spec


def render_prompt(body, variables):
    """Interpolate literal values once. Never render steps, examples or commands."""
    match = re.search(r"^## Prompt[ \t]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    if not match:
        raise TemplateContractError("no Prompt section, pass --prompt instead")
    prompt = match[1].strip()
    slots = re.compile(r"{{\s*([a-zA-Z_][a-zA-Z_0-9]*)\s*}}")
    keys = set(slots.findall(prompt))
    missing = sorted(key for key in keys if not variables.get(key, "").strip())
    extra = sorted(set(variables) - keys)
    if missing or extra:
        raise TemplateContractError(f"prompt variables missing={missing}, unused={extra}")
    return slots.sub(lambda match: variables[match[1]], prompt)


def compile_template_file(path, *, variables=None, **kwargs):
    metadata, body, parse_error = parse_frontmatter(Path(path))
    if parse_error:
        raise TemplateContractError(f"invalid template frontmatter: {parse_error}")
    if metadata is None:
        raise TemplateContractError("template frontmatter is missing")
    if kwargs.get("prompt") is None:
        if "schema_version" in metadata:
            raise TemplateContractError("v3 templates require a rendered --prompt")
        kwargs["prompt"] = render_prompt(body, variables or {})
    elif variables:
        raise TemplateContractError("use either --prompt or --var")
    return compile_template_spec(metadata, **kwargs)


def _write_json_atomic(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)
    finally:
        if temporary.exists():
            temporary.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compile a BananaHub template into a GenerationSpec")
    parser.add_argument("--template", required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--prompt", help="Final rendered prompt")
    source.add_argument("--var", action="append", default=[], metavar="KEY=VALUE", help="Fill a compact Prompt slot")
    parser.add_argument("--task", required=True, choices=sorted(generation_spec.TASKS))
    parser.add_argument("--provider")
    parser.add_argument("--model")
    parser.add_argument("--input", dest="baseline")
    parser.add_argument("--approved-baseline")
    parser.add_argument("--allowed-delta")
    parser.add_argument("--prompt-variant")
    parser.add_argument("--privacy", default="internal", choices=sorted(generation_spec.PRIVACY_CLASSES))
    parser.add_argument("--template-repo")
    parser.add_argument("--template-distribution", default="bundled")
    parser.add_argument("--template-source", default="curated")
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        variables = {}
        for pair in args.var:
            key, separator, value = pair.partition("=")
            if not separator or not key or key in variables:
                raise TemplateContractError(f"expected a unique KEY=VALUE for --var ({key})")
            variables[key] = value
        spec = compile_template_file(
            args.template,
            variables=variables,
            prompt=args.prompt,
            task=args.task,
            provider=args.provider,
            model=args.model,
            baseline=args.baseline,
            approved_baseline=args.approved_baseline,
            allowed_delta=args.allowed_delta,
            prompt_variant=args.prompt_variant,
            privacy_class=args.privacy,
            template_repo=args.template_repo,
            template_distribution=args.template_distribution,
            template_source=args.template_source,
        )
    except TemplateContractError as exc:
        parser.error(str(exc))
    if args.output:
        _write_json_atomic(args.output, spec)
    else:
        print(json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
