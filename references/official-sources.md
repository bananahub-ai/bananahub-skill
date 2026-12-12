# Sources for maintainers

Registry review date 2026-12-12. Recheck the selected endpoint and account before changing defaults. A documented model, a passing mock, and a successful live run provide different evidence.

| Change | Primary source |
|---|---|
| ChatGPT tools, references and editing | [Images in ChatGPT](https://help.openai.com/en/articles/11084440-images-in-chatgpt) |
| OpenAI prompts and model selection | [Image prompting](https://developers.openai.com/api/docs/guides/image-prompting) |
| OpenAI request limits and delivery | [Image generation](https://developers.openai.com/api/docs/guides/image-generation), [generate](https://developers.openai.com/api/reference/resources/images/methods/generate), [edit](https://developers.openai.com/api/reference/resources/images/methods/edit) |
| Gemini prompt examples, resolutions, transparency and hard masks | [Image generation](https://ai.google.dev/gemini-api/docs/image-generation) |
| Interactions request and response fields | [Interactions reference](https://ai.google.dev/api/interactions-api) |
| Model retirement and replacement | [OpenAI](https://developers.openai.com/api/docs/deprecations), [Google](https://ai.google.dev/gemini-api/docs/deprecations) |

Keep limits in [model-registry.json](model-registry.json). Add a request-level regression for a new control, including invalid combinations. Use the [evaluation set](../evals/README.md) before making a new model or prompting strategy the default.
