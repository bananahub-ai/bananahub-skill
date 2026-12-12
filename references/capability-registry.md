# Image delivery and provider options

The [registry](model-registry.json) supplies model aliases, provider defaults, retirement dates and supported controls. [OpenAI](providers/openai-gpt-image.md) and [Gemini](providers/gemini.md) each have a short adapter guide. See [source links](official-sources.md) when updating them.

## Updating models

`models --local` reads the bundled [JSON](model-registry.json) or a valid user cache. `models --model <name>` resolves a single alias or snapshot. Add `--provider` to see the controls for a specific gateway. `models --requires mask --requires native_transparency` shows known support for both. Bare `models` uses the configured provider and reports whether its list came from a live response or fallback data.

To update independently of the skill, run one of these with a trusted snapshot. No source is contacted automatically. The HTTPS request uses no provider credentials.

```bash
python scripts/bananahub.py models --refresh ./model-registry.json
python scripts/bananahub.py models --refresh "https://example.org/path/to/model-registry.json"
```

Replace the example URL with the raw JSON from your release channel. A successful update atomically replaces `~/.config/bananahub/model-registry.json`. The CLI compares `updated` then `version`, rejects older revisions and retains the previous file if validation fails. To revert to the bundled snapshot, move the cached file aside. Saved provider credentials and explicit model choices stay in `config.json`.

### Adding a model

For a model with the same API and capabilities as an existing entry, add an entry under `models` and update the registry revision. This illustrative ID inherits providers, family, transport and capabilities. Override changed fields only. A nested capability such as `custom_size` is replaced as a unit. Aliases, snapshots, lifecycle and evidence belong to the new model.

```json
{
  "example-next": {
    "capability_profile": "gemini-nano-banana-3",
    "aliases": ["example-fast"],
    "capabilities": {"image_sizes": ["1K", "2K"], "mask": false}
  }
}
```

Check `models --model example-fast` and the planned `generate` or `edit --dry-run`. Only change provider defaults or fallback order deliberately. A new wire protocol, endpoint, authentication method or mask convention requires adapter code and tests. Historical gallery data has its own lifecycle.

## Before calling a provider

Use `--dry-run` for unfamiliar combinations. Inspect `resolved_model`, `transport`, `provider_options`, `delivery`, `warnings`, and `max_provider_calls`. A dry run checks files, options and configuration locally. Account access and image quality require an actual request. A compatible gateway can expose a familiar model ID while implementing different options. Required unknown features need explicit `--allow-unknown-capabilities` where supported.

`--aspect` describes the intended shape. `--image-size` is a native preset. `--openai-size` requests exact provider pixels. `--resize` resamples locally after generation. Use a matching shape to avoid stretching. An edit with a `source` aspect is evaluated against the original image.

## Transparency

`--background transparent` delivers PNG. `auto` requests native alpha for a known supported route. Other routes use a solid matte and local removal. Use `--transparency-mode native` to require verified native capability, or `--transparency-mode derived-solid-key` to request the latter explicitly. Key removal can damage similar foreground colors, soft hair, translucent objects, and shadows. Inspect the result.

For an existing flat matte, run `python scripts/bananahub.py transparent --input matte.png --matte-color "#00FF00" -o cutout.png`. This local operation needs no provider.

## After generation

The CLI stages the outputs, then checks requested properties such as file count, format, ratio, dimensions and transparency. A failed hard check prevents publication. Semantic requirements such as exact text, factual accuracy and subject identity can return `review_required`. Inspect those at the intended viewing size.

`--strict-acceptance` holds an unresolved candidate under a separate `.review-…` name. The JSON `review_files` field contains its path. After review, promote the chosen file yourself. Regular runs publish reviewable files and keep the status visible. An automatic check alone cannot certify visual quality.
