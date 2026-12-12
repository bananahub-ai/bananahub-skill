---
name: bananahub
description: >
  Use for explicit /bananahub requests, image work that needs a named provider or model,
  verified file delivery, browsing example images and prompts, reusable templates, or capturing an approved edit
  (把调图流程存成模板). Supports OpenAI Images, Gemini / Nano Banana, and compatible endpoints.
  Leave ordinary unqualified image requests to the host's usual image tool.
---

# BananaHub

Use the user's words and assets. A clear request can go straight to the selected image tool. Skip the optimization question, style classification, template search, and setup interview. Ask only for information that changes the result and cannot be inferred, such as a missing source image.

## Choose the path

- `/bananahub <description>` or `generate` uses the supplied prompt. Preserve the language, quoted text, and stated constraints. `--raw` and `--direct` skip rewriting.
- `edit` uses the source image and any references. Identify what changes and what must stay. When the user approves a version, use that file as the next edit's source.
- `optimize` returns a prompt only. See [prompt examples](references/prompt-guide.md) when wording needs work.
- `templates`, `use`, `create-template`, `capture-workflow`, `save-workflow`, and `summarize-workflow` use the [local template guide](references/template-system.md). Only `discover` or an explicit remote search needs the [catalog guide](references/hub-discovery.md).

Handle these chat controls in the agent. Pass only supported commands and options to the Python CLI.

## Quick lookups

Use `python "{baseDir}/scripts/bananahub.py"` with one of the following commands only when needed. Local lookups need no credentials.

- `gallery [id]` or `gallery --template <name>` finds [sample images](references/templates/README.md). Show the chosen image and its recorded prompt. Reuse the composition or wording on the current route. The historical model and provider describe provenance only.
- `models --local --provider <provider>` lists registry entries. `models --model <id-or-alias>` gives one model's controls and sources. Include the selected provider for gateway-specific limits. `models --requires mask` filters known support.
- For an explicit registry update, follow [refresh instructions](references/capability-registry.md#updating-models). Keep ordinary lookups offline. Use bare `models` to query provider availability when requested.

## Host tools

Honor an explicit model, provider, or existing route choice. Otherwise use the available host image tool for a simple request. No API setup is needed for that path. Use only controls the host exposes, and verify the resulting file before claiming dimensions or transparency.

For `test-host-imagegen` or `test-codex-imagegen`, use the host tool once with “A yellow banana on a pale blue plate, square, no text.” Report the actual output or the limitation. A mode flag alone cannot verify the tool.

If generation is unavailable, explain what is missing. Provide the prompt when useful. Never imply an image was produced.

## Direct API and delivery

Use the CLI for a selected API or repeatable file checks. `{baseDir}` is this skill's directory. Use [setup](references/init-guide.md) only for `init` or a missing configuration.

```bash
python "{baseDir}/scripts/bananahub.py" generate "一只橘猫趴在键盘上打盹" -o cat.png
python "{baseDir}/scripts/bananahub.py" edit "只换成浅灰背景" -i product.png --must-keep "包装文字" -o revised.png
python "{baseDir}/scripts/bananahub.py" generate "A ceramic pin" --background transparent -o pin.png --dry-run
```

- `--dry-run` validates local inputs and the planned request. Check `max_provider_calls` before enabling retries or fallback. The default budget is one call. Never switch the user's provider implicitly.
- Consult the [capability guide](references/capability-registry.md) for masks, reference limits, exact sizes, or transparent PNGs. Treat compatible endpoints as unverified.
- Use `--exact-text`, `--must-keep`, or `--must-avoid` when those constraints matter. Use `--spec` for repeatable jobs. The CLI builds the internal spec itself for simple commands.
- Preserve existing files when a candidate fails. Report `review_required` and what still needs checking. With `--strict-acceptance`, inspect `review_files` before promotion. Do not claim that a human check passed automatically.
- `--save-prompt` and `--save-manifest` are optional. A spec saves a manifest unless `--no-manifest` is set. Keep credentials, private references, and personal data out of shared files. Confirm authorization before moving sensitive assets to another service.

Return the image or path and any material delivery issues. Include the actual model, transforms, or archive paths when useful to the user.
