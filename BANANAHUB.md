# BananaHub design and maintenance

[User guide](README.md) · [简体中文](BANANAHUB.zh-CN.md)

## Scope

Preserve the wording of clear requests and minimize the time to a usable image. Focus on three recurring needs.

1. **Check the delivery plan.** Validate sizes, mask support, transparency, reference limits and call budgets before a request.
2. **Protect approved files.** Evaluate staged candidates. Expose unresolved checks and retain reviewable files separately in strict mode.
3. **Reuse successful work.** Carry forward the useful prompt, asset roles and acceptance criteria, leaving task-specific details as variables.

## Code map

| Concern | Entry points |
|---|---|
| Agent behavior and host tools | [SKILL.md](SKILL.md) and [local templates](references/template-system.md) |
| Profiles, execution and publication | [config_store.py](scripts/config_store.py) and [bananahub.py](scripts/bananahub.py) |
| Shared request structure | [generation_spec.py](scripts/generation_spec.py) and [template_contract.py](scripts/template_contract.py) |
| Model limits and request compilation | [Registry](references/model-registry.json), [validation](scripts/model_registry.py) and [compiler](scripts/execution_contract.py) |
| File checks, matte removal and archives | [image_eval.py](scripts/image_eval.py), [image_postprocess.py](scripts/image_postprocess.py) and [run_manifest.py](scripts/run_manifest.py) |

## Adding a rule

Start with a reproducible failure. Put provider limits in the registry and tests, project conventions in a template, and one-off requirements in the current request. Keep the shared skill path for practices with repeated benefits across tasks.

Review [primary sources](references/official-sources.md) when updating capabilities. Test preflight, outgoing requests and delivered files separately. Verify gateways independently. Make new models selectable first. Compare first-pass usability, latency and cost on [matched tasks](evals/README.md) before changing defaults. Hold the model constant when comparing prompt strategies.

The remote library, catalog site and installer have separate release cycles. This repository contains the local skill, Python runtime and starter templates. Check external catalog compatibility separately before release.
