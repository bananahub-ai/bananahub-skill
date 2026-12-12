# Authoring a template

Create `<name>/template.md`. A compact template needs a lowercase `name`, a `title`, and a `## Prompt` or `## Steps` section. Use the following pattern for a reusable edit.

```markdown
---
name: catalog-shadow
title: 商品接触阴影
input: image
review: [subject_identity_preserved]
---

## Prompt

给图中的 {{product}} 加一层自然的接触阴影。保持包装、颜色和原来的视角。
```

| Optional field | Meaning |
|---|---|
| `type` | `prompt` by default. Use `workflow` for a sequence of steps. |
| `input` | `text` for generation, `image` for edits, `either` for both. Defaults to `text`. |
| `aspect` | Quoted ratio such as `"4:3"`. Default `"1:1"`, or `source` for image-only edits. |
| `background` | `any` by default, `opaque` or `transparent` when required. |
| `review` | List of check IDs. Semantic checks need a reviewer. |
| `tags`, `version` | Discovery and revision information when useful. |
| `author`, `license` | Include both for bundled contributions. Document sample provenance in a sibling README. |

Use `{{variable_name}}` in `## Prompt` for literal substitution with `--var variable_name=value`. An optional `## Example` shows a filled-in version. Keep the model and sample history out of the template.

Leave `schema_version` unset for compact templates. Legacy `schema_version: 3` templates keep their declared providers, models, variants, and requirements. The runtime spec has its own version. Use the [compiler example](template-system.md) to convert either format.

Run `python scripts/validate_templates.py` for the starter pack. Pass a path such as `python scripts/validate_templates.py references/templates/info-diagram/template.md` to validate one file. For a new model, update [the registry](model-registry.json) once. Compact templates inherit route validation at execution time.
