#!/usr/bin/env python3
import importlib.util
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
module_spec = importlib.util.spec_from_file_location(
    "template_contract", ROOT / "scripts" / "template_contract.py"
)
template_contract = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(template_contract)


def template_path(template_id):
    return ROOT / "references" / "templates" / template_id / "template.md"


def test_bundled_recipes_compile():
    cases = [
        ("article-one-page-summary", "generate", "openai", "gpt-image-2"),
        ("background-replace-edit", "edit", "openai", "gpt-image-2"),
        ("info-diagram", "generate", "openai", "gpt-image-2"),
        ("product-white-bg", "generate", "openai", "gpt-image-2"),
        ("repo-explainer-diagram", "generate", "openai", "gpt-image-2"),
    ]
    with tempfile.TemporaryDirectory() as directory:
        baseline = Path(directory) / "approved.png"
        baseline.write_bytes(b"approved-baseline")
        for template_id, task, provider, model in cases:
            spec = template_contract.compile_template_file(
                template_path(template_id),
                prompt=f"Rendered prompt for {template_id}",
                task=task,
                provider=provider,
                model=model,
                baseline=baseline if task == "edit" else None,
                approved_baseline=baseline if task == "edit" else None,
                template_repo="bananahub-ai/bananahub-skill",
            )
            template = spec["provenance"]["template"]
            assert template["id"] == template_id
            assert template["schema_version"] == "recipe"
            assert template["prompt_variant"] == "base"
            assert spec["capability_requirements"]["required"]
            assert spec["acceptance"]["hard_gates"]
            assert spec["route"] == {"provider": provider, "model": model}


def test_workflow_refinement_requires_and_hashes_approved_baseline():
    with tempfile.TemporaryDirectory() as directory:
        baseline = Path(directory) / "accepted.png"
        baseline.write_bytes(b"accepted-workflow-artifact")
        metadata, _, error = template_contract.parse_frontmatter(
            template_path("article-one-page-summary")
        )
        assert error is None

        try:
            template_contract.compile_template_spec(
                metadata,
                prompt="Refine only the spacing.",
                task="generate",
                provider="openai",
                model="gpt-image-2",
                allowed_delta="adjust spacing only",
            )
        except template_contract.TemplateContractError as exc:
            assert "approved_baseline" in str(exc)
        else:
            raise AssertionError("workflow refinement compiled without an approved baseline")

        compiled = template_contract.compile_template_spec(
            metadata,
            prompt="Refine only the spacing.",
            task="generate",
            provider="openai",
            model="gpt-image-2",
            approved_baseline=baseline,
            allowed_delta="adjust spacing only",
        )
        approved = compiled["constraints"]["approved_baseline"]
        assert approved["path"] == str(baseline.resolve())
        assert len(approved["sha256"]) == 64
        assert compiled["constraints"]["allowed_delta"] == "adjust spacing only"


def test_recipe_allows_configured_gateways():
    spec = template_contract.compile_template_file(template_path("info-diagram"),
        prompt="Diagram", task="generate", provider="openai-compatible", model="vendor-image")
    assert spec["route"]["model"] == "vendor-image"


def test_unsupported_template_route_is_rejected():
    # A legacy route matrix remains an explicit allowlist when present.
    metadata = {"schema_version": 3, "type": "prompt", "id": "legacy",
                "capabilities": {"generation": True}, "prompt_variants": {"gpt-image": "prompt"},
                "providers": [{"id": "openai", "models": [{"id": "gpt-image-2", "prompt_variant": "gpt-image"}]}]}
    spec = template_contract.compile_template_spec(metadata, prompt="Diagram", task="generate",
                                                   provider="openai", model="gpt-image-2")
    assert spec["provenance"]["template"]["prompt_variant"] == "gpt-image"
    try:
        template_contract.compile_template_spec(
            metadata,
            prompt="Create a diagram.",
            task="generate",
            provider="openai-compatible",
            model="gpt-image-2",
        )
    except template_contract.TemplateContractError as exc:
        assert "does not declare provider" in str(exc)
    else:
        raise AssertionError("unsupported compatible route was accepted")


if __name__ == "__main__":
    test_bundled_recipes_compile()
    test_workflow_refinement_requires_and_hashes_approved_baseline()
    test_unsupported_template_route_is_rejected()
    print("ok")
