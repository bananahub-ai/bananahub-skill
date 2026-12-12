# Gemini / Nano Banana

Use `google-ai-studio` for the Gemini Developer API. `vertex-ai` and `gemini-compatible` have their own configurations. Read the [registry](../model-registry.json) for each route's allowed models and sizes.

Run `models --local --provider google-ai-studio` to see each model’s transport. `genai` uses `google-genai` and `generate_content`. `gemini-interactions` sends inline images over REST with `store: false`. This setting does not guarantee zero retention. Avoid mixing sensitive material with unrelated services.

- Use `--image-size` for model presets. Check `models --model <id>` for size limits before requesting large outputs. Omit OpenAI-specific flags such as `--quality` and `--n`.
- For Interactions models with mask support, `--mask` takes a binary PNG matching the EXIF-oriented base image. White selects the edit and black preserves the original. Check the source size against the documented budget. OpenAI masks use different conventions.
- `--background transparent` uses native alpha when `native_transparency` is true. See [delivery options](../capability-registry.md) for routes that need a solid matte.
