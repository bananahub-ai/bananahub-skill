# BananaHub

[简体中文](README.zh-CN.md) · [Starter templates](references/templates/README.md) · [Design and maintenance](BANANAHUB.md)

Use BananaHub to generate or edit an image with a selected model, check the delivered file, and reuse a workflow that worked. Everyday image requests can stay with your agent’s usual image tool.

## In an agent session

```bash
npx skills add https://github.com/bananahub-ai/bananahub-skill --skill bananahub
```

Try any of these in a client that supports skills.

```text
/bananahub An orange cat asleep on a keyboard
/bananahub edit Change only the backdrop to pale gray --input product.png
/bananahub optimize Coffee shop hero image with room for a title on the left
/bananahub use info-diagram Show the draft, review and release steps
/bananahub capture-workflow Turn the approved catalog edit into a template
```

Clear prompts go straight to the selected tool in their original language. `optimize` returns only a prompt. `templates` lists local options. `discover` searches the remote catalog. `/bananahub test-host-imagegen` runs one actual host generation. A built-in host tool needs no BananaHub API key.

## From a terminal

Run from the repository root. The CLI needs Pillow. Gemini SDK routes also use `google-genai`. Keep your existing configuration or follow [direct API setup](references/init-guide.md).

```bash
python -m pip install pillow
python scripts/bananahub.py config doctor --json
python scripts/bananahub.py generate "Ceramic cup, space on the right" --aspect 4:3 -o cup.png --dry-run
```

`--dry-run` checks local configuration, inputs and options. It prints the planned request and `max_provider_calls`. Remove it to send the request. The first two examples below make API calls. The third removes a flat matte locally.

```bash
python scripts/bananahub.py generate "A leaf enamel pin" --background transparent -o pin.png
python scripts/bananahub.py edit "Make the case blue" -i case.png --must-keep "seams and logo" --strict-acceptance -o blue.png
python scripts/bananahub.py transparent -i matte.png --matte-color "#00FF00" -o cutout.png
```

Choose `--provider` and `--model` to override a route for one command. See [OpenAI Images](references/providers/openai-gpt-image.md) and [Gemini / Vertex AI](references/providers/gemini.md) for transport-specific controls.

## Browse images and model capabilities

Open the [gallery](references/templates/README.md) and click an image for its recorded prompt, later rewrites and reuse tips. These commands work offline without credentials.

```bash
python scripts/bananahub.py gallery --template product-white-bg
python scripts/bananahub.py gallery headphones
python scripts/bananahub.py models --local --provider google-ai-studio
python scripts/bananahub.py models --requires native_transparency --requires mask
python scripts/bananahub.py models --model nano-banana-3
```

The gallery keeps historical IDs. Use your current route to reuse a prompt or fill [template variables](references/template-system.md) with `--var "product=ceramic cup"`. A new model on an existing protocol usually takes a single [registry](references/model-registry.json) edit. Installed skills can [refresh model data](references/capability-registry.md#updating-models) from a trusted JSON file or HTTPS URL. Bare `models` queries the configured provider.

## Delivery and migration

- One provider attempt by default. `--retries N` allows retries on transient errors. `--quality-retries N` allows more generations on recoverable delivery failures. `--fallback` permits another model on the same provider and transport. Extra attempts can incur charges.
- Simple calls save only the image by default. Use `--save-prompt` for the actual prompt or `--save-manifest` for a local run record. `--spec` writes `<output>.bananahub.json` on delivery unless `--no-manifest` is set. Review prompts and paths before sharing.
- Failed hard checks such as output count, format, dimensions or transparency leave existing files intact. The CLI reports `rejected` and exits 2. Request or execution errors exit 1.
- Exact text, identity and factual correctness can require human review. `review_required` normally publishes the file and exits 0. With `--strict-acceptance`, the CLI holds candidates separately in `review_files`, leaves the target untouched and exits 2. Check the JSON `status` in automation.
- Template telemetry is off by default. `BANANAHUB_TELEMETRY=1` opts in. `BANANAHUB_DISABLE_TELEMETRY=1` takes precedence.

## Reuse and evaluation

A [compact template](references/template-format-spec.md) needs a name, title, and prompt or steps. Legacy v3 templates still work. The [workflow guide](references/template-system.md) shows how to compile a rendered prompt into a reusable `--spec`. A first draft needs no approved baseline.

```bash
python scripts/validate_templates.py
uv run --with pytest --with pillow python -m pytest -q
```

Use the [36-case evaluation set](evals/README.md) to compare raw, legacy and current prompts. Offline tests cover execution and file delivery. Visual quality requires a separate review of generated outputs.

Code and docs use [MIT](LICENSE). Bundled template content uses [CC BY 4.0](references/templates/LICENSE) unless stated otherwise. See [Contributing](CONTRIBUTING.md).
