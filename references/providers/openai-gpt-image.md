# OpenAI Images

`openai` uses the Images API. Inspect the [registry](../model-registry.json) before changing model-specific options. Use `models --local --provider openai` to see the default and alternatives. `--quality` is checked per model. Omit `--input-fidelity` when the model reports `fixed_high`.

- `--aspect 4:3` resolves to `1280x960` on the official flexible-size route. Use `--openai-size` for exact native pixels. A generic gateway may require explicit sizes.
- For edits, `-i` is the base image. `--ref` adds references in order. For a mask use a same-size PNG whose transparent region marks the area to edit. Check unchanged regions after editing.
- For transparent PNG, inspect the resolved delivery mode. The registry flags preview support where applicable. A gateway may differ from the official API.

`chatgpt-compatible` expects chat completions containing an image reference. The ChatGPT app and the host's built-in tool have their own controls. Use the [host path](../../SKILL.md#host-tools) for the latter.
