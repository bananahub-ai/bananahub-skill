# Direct API setup

Host image tools run in the agent. Use `/bananahub test-host-imagegen` to test one. A host-only workflow does not require the Python provider CLI or a saved API key.

For direct API use, keep a working profile. From the skill root, install Pillow and inspect the current configuration. Gemini SDK routes also use `google-genai`.

```bash
python -m pip install pillow
python scripts/bananahub.py check-mode --pretty
python scripts/bananahub.py config doctor --json
```

`init --wizard` provides interactive setup in a terminal. `config quickset` saves a named profile in `~/.config/bananahub/config.json`. Pass the key through standard input from a trusted secret source. Avoid putting keys in shell history, messages, or project files. Choose one command for the intended provider.

```bash
python scripts/bananahub.py config quickset --provider openai --profile gpt --default-profile --api-key-stdin
python scripts/bananahub.py config quickset --provider google-ai-studio --profile nano --default-profile --api-key-stdin
python scripts/bananahub.py config quickset --provider vertex-ai --auth-mode adc --project PROJECT_ID --location global --profile vertex --default-profile
```

For temporary use set `BANANAHUB_PROVIDER` plus `OPENAI_API_KEY` for OpenAI or `GEMINI_API_KEY` for Google AI Studio. Existing profiles take precedence. Environment variables fill gaps unless `BANANAHUB_ENV_OVERRIDE=1` is set. Check `config show` to diagnose which values won.

For `openai-compatible` and `gemini-compatible`, configure the intended gateway with `--base-url` and its own key. `chatgpt-compatible` is a separate chat-completions gateway. Avoid sending credentials or private assets to unintended endpoints. A successful configuration check does not prove a model is enabled on the account.

Use `generate "test" --dry-run` to inspect request options without sending a prompt. Remove `--dry-run` only when ready to make an API call.
