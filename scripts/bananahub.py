#!/usr/bin/env python3
"""BananaHub - provider-backed image generation CLI tool."""

import argparse
import getpass
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib import error as urlerror, request as urlrequest
from urllib.parse import urlsplit
from uuid import uuid4

try:
    from providers import chatgpt_compatible as chatgpt_provider
    import config_store
    import gallery
    from providers import gemini as gemini_provider
    from providers import openai_images as openai_provider
    import execution_contract
    import generation_spec
    import model_registry
    import run_manifest
    import runtime_config as runtime_cfg
    from providers.common import (
        extract_error_message_from_payload as provider_extract_error_message_from_payload,
        http_fetch_bytes as provider_http_fetch_bytes,
        http_json_request as provider_http_json_request,
        http_multipart_request as provider_http_multipart_request,
        join_endpoint as provider_join_endpoint,
    )
except ImportError:  # pragma: no cover - supports direct import from tests with explicit module path
    from scripts.providers import chatgpt_compatible as chatgpt_provider
    from scripts import config_store, gallery
    from scripts.providers import gemini as gemini_provider
    from scripts.providers import openai_images as openai_provider
    from scripts import execution_contract
    from scripts import generation_spec
    from scripts import model_registry
    from scripts import run_manifest
    from scripts import runtime_config as runtime_cfg
    from scripts.providers.common import (
        extract_error_message_from_payload as provider_extract_error_message_from_payload,
        http_fetch_bytes as provider_http_fetch_bytes,
        http_json_request as provider_http_json_request,
        http_multipart_request as provider_http_multipart_request,
        join_endpoint as provider_join_endpoint,
    )


def load_dotenv(env_path):
    """Parse a .env file into a dict."""
    config = {}
    if not env_path.exists():
        return config
    for line in env_path.read_text().strip().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            config[key.strip()] = value.strip()
    return config


SKILL_CONFIG_DIR = runtime_cfg.SKILL_CONFIG_DIR
SKILL_CONFIG_PATH = runtime_cfg.SKILL_CONFIG_PATH
TELEMETRY_STATE_PATH = runtime_cfg.TELEMETRY_STATE_PATH
HUB_API_BASE = os.environ.get("BANANAHUB_HUB_API", "https://worker.bananahub.ai/api")
DEFAULT_TEMPLATE_REPO = "bananahub-ai/bananahub-skill"
DEFAULT_PROMPT_ARCHIVE_DIR = "bananahub-prompts"
SKILL_LAYER_COMMANDS = {
    "optimize": {
        "description": "Optimize or translate the prompt without calling a provider.",
        "reference": "references/prompt-guide.md",
    },
    "templates": {
        "description": "List or inspect bundled and installed templates.",
        "reference": "references/template-system.md",
    },
    "use": {
        "description": "Apply a prompt template or activate a workflow template.",
        "reference": "references/template-system.md",
    },
    "discover": {
        "description": "Search BananaHub catalogs for reusable templates.",
        "reference": "references/hub-discovery.md",
    },
    "create-template": {
        "description": "Guide creation of a prompt or workflow template.",
        "reference": "references/template-system.md",
    },
    "capture-workflow": {
        "description": "Summarize the current image iteration conversation into a reusable workflow template draft.",
        "reference": "references/template-system.md#capture-workflow",
    },
    "save-workflow": {
        "description": "Summarize the current image iteration conversation into a reusable workflow template draft.",
        "reference": "references/template-system.md#capture-workflow",
    },
    "summarize-workflow": {
        "description": "Summarize the current image iteration conversation into a reusable workflow template draft.",
        "reference": "references/template-system.md#capture-workflow",
    },
    "test-host-imagegen": {
        "description": "Verify whether the current agent host exposes a native image generation tool.",
        "reference": "SKILL.md#host-tools",
    },
    "test-codex-imagegen": {
        "description": "Verify whether Codex exposes its built-in image generation tool.",
        "reference": "SKILL.md#host-tools",
    },
}


def _handle_skill_layer_command(argv):
    """Return a machine-readable explanation for commands owned by the agent skill."""
    if not argv:
        return False
    command = argv[0]
    meta = SKILL_LAYER_COMMANDS.get(command)
    if not meta:
        return False
    print(json.dumps({
        "status": "skill_layer_command",
        "command": command,
        "description": meta["description"],
        "reference": meta["reference"],
        "message": (
            f"`{command}` is handled by the /bananahub agent skill before provider execution. "
            f"Use `/bananahub {command} ...` in an agent session, or use `generate`, `edit`, "
            "`transparent`, `models`, `check-mode`, `init`, or `config` with this runtime script."
        ),
        "runtime_commands": ["generate", "edit", "transparent", "models", "check-mode", "init", "config"],
        "agent_actions": [
            f"Read {meta['reference']}.",
            "Resolve templates/prompts locally when possible.",
            (
                "For capture-workflow/save-workflow/summarize-workflow, inspect the current conversation, "
                "identify accepted outputs, useful prompts, failed attempts, locked invariants, allowed deltas, "
                "provider/model choices, and draft a type: workflow template. Ask before writing files."
            ) if command in {"capture-workflow", "save-workflow", "summarize-workflow"} else (
                "For test-host-imagegen/test-codex-imagegen, call the host/Codex image generation tool "
                "with the validation prompt from SKILL.md, save or report the generated file path, then "
                "use BANANAHUB_HOST_IMAGEGEN=1 or check-mode --host-imagegen to mark host-native mode."
            ) if command in {"test-host-imagegen", "test-codex-imagegen"} else (
                "Only call scripts/bananahub.py generate or edit after the prompt and provider options are ready."
            ),
        ],
    }, ensure_ascii=False, indent=2))
    return True


VALID_TEMPLATE_DISTRIBUTIONS = {"bundled", "remote"}
VALID_CATALOG_SOURCES = {"curated", "discovered"}
VALID_TELEMETRY_EVENTS = {"selected", "generate_success", "edit_success"}

PROVIDER_GOOGLE_AI_STUDIO = runtime_cfg.PROVIDER_GOOGLE_AI_STUDIO
PROVIDER_GEMINI_COMPATIBLE = runtime_cfg.PROVIDER_GEMINI_COMPATIBLE
PROVIDER_VERTEX_AI = runtime_cfg.PROVIDER_VERTEX_AI
PROVIDER_OPENAI = runtime_cfg.PROVIDER_OPENAI
PROVIDER_OPENAI_COMPATIBLE = runtime_cfg.PROVIDER_OPENAI_COMPATIBLE
PROVIDER_CHATGPT_COMPATIBLE = runtime_cfg.PROVIDER_CHATGPT_COMPATIBLE
SUPPORTED_PROVIDERS = runtime_cfg.SUPPORTED_PROVIDERS
SUPPORTED_RUNTIME_PROVIDERS = runtime_cfg.SUPPORTED_RUNTIME_PROVIDERS
DEFAULT_PROVIDER = runtime_cfg.DEFAULT_PROVIDER
DEFAULT_LOCATION = runtime_cfg.DEFAULT_LOCATION

TRANSPORT_GENAI = runtime_cfg.TRANSPORT_GENAI
TRANSPORT_GEMINI_REST = runtime_cfg.TRANSPORT_GEMINI_REST
TRANSPORT_OPENAI_REST = runtime_cfg.TRANSPORT_OPENAI_REST
SUPPORTED_TRANSPORTS = runtime_cfg.SUPPORTED_TRANSPORTS

AUTH_MODE_API_KEY = runtime_cfg.AUTH_MODE_API_KEY
AUTH_MODE_ADC = runtime_cfg.AUTH_MODE_ADC
SUPPORTED_AUTH_MODES = runtime_cfg.SUPPORTED_AUTH_MODES

PROVIDER_ALIASES = runtime_cfg.PROVIDER_ALIASES
TRANSPORT_ALIASES = runtime_cfg.TRANSPORT_ALIASES
AUTH_MODE_ALIASES = runtime_cfg.AUTH_MODE_ALIASES
DEFAULT_TRANSPORT_BY_PROVIDER = runtime_cfg.DEFAULT_TRANSPORT_BY_PROVIDER
CONFIG_KEY_MAP = runtime_cfg.CONFIG_KEY_MAP
ENV_KEY_ALIASES = runtime_cfg.ENV_KEY_ALIASES

def _mask_secret(value):
    """Return a masked representation for API keys."""
    return runtime_cfg.mask_secret(value)


def _normalize_base_url(value):
    """Normalize a custom base URL for provider endpoints."""
    return runtime_cfg.normalize_base_url(value)

def _split_trailing_api_version(base_url, default_api_version="v1beta"):
    """Split a trailing API version suffix from a base URL when present."""
    return runtime_cfg.split_trailing_api_version(base_url, default_api_version=default_api_version)

def _resolve_genai_endpoint(base_url):
    """Resolve a Gemini-style endpoint into base_url + api_version parts."""
    return runtime_cfg.resolve_genai_endpoint(base_url)

def _resolve_openai_endpoint(base_url):
    """Resolve an OpenAI-compatible endpoint into the URL used by runtime calls."""
    return runtime_cfg.resolve_openai_endpoint(base_url)

def _normalize_provider(value):
    """Normalize provider ids accepted by BananaHub config."""
    return runtime_cfg.normalize_provider(value)

def _normalize_transport(value):
    """Normalize transport ids accepted by BananaHub config."""
    return runtime_cfg.normalize_transport(value)

def _normalize_auth_mode(value):
    """Normalize auth-mode values accepted by BananaHub config."""
    return runtime_cfg.normalize_auth_mode(value)

def _normalize_model(value):
    """Normalize optional default model ids."""
    if value is None:
        return None

    normalized = str(value).strip()
    if not normalized:
        return None
    return _canonicalize_model(normalized)


def _is_truthy(value):
    """Return True for common truthy env/config values."""
    return runtime_cfg.is_truthy(value)


def _active_api_key(config, runtime_support=None):
    """Return the key used by the currently selected provider, plus config key metadata."""
    support = runtime_support or _runtime_support_status(config)
    if support["auth_mode"] != AUTH_MODE_API_KEY:
        return None, None, "not_required"

    provider = support["provider"]
    if provider == PROVIDER_CHATGPT_COMPATIBLE:
        return config.get("BANANAHUB_CHATGPT_API_KEY", ""), "BANANAHUB_CHATGPT_API_KEY", "chatgpt"
    if provider == PROVIDER_OPENAI:
        return config.get("OPENAI_API_KEY", ""), "OPENAI_API_KEY", "openai"
    if provider == PROVIDER_OPENAI_COMPATIBLE and config.get("OPENAI_API_KEY"):
        return config.get("OPENAI_API_KEY", ""), "OPENAI_API_KEY", "openai-compatible"
    if provider == PROVIDER_OPENAI_COMPATIBLE:
        if config.get("GEMINI_API_KEY"):
            return config.get("GEMINI_API_KEY", ""), "GEMINI_API_KEY", "openai-compatible"
        return "", "OPENAI_API_KEY", "openai-compatible"
    return config.get("GEMINI_API_KEY", ""), "GEMINI_API_KEY", "gemini"


def _host_imagegen_available(args=None):
    """Return whether the caller tells BananaHub that host-native image generation exists."""
    if args and getattr(args, "host_imagegen", False):
        return True
    return _is_truthy(os.environ.get("BANANAHUB_HOST_IMAGEGEN", ""))

def _normalize_config_value(env_key, value):
    """Normalize raw config values based on the canonical internal key."""
    return config_store.normalize_config_value(env_key, value, _canonicalize_model)

def _read_json_file(path, required=False):
    """Read a JSON file and return a dict."""
    return config_store.read_json_file(path, required=required)

def _write_json_file(path, data):
    """Write JSON with stable formatting."""
    return config_store.write_json_file(path, data)

def _normalize_template_repo(value):
    """Normalize template repo values."""
    normalized = str(value or "").strip()
    if not normalized or "/" not in normalized:
        return DEFAULT_TEMPLATE_REPO
    return normalized


def _normalize_template_distribution(value):
    """Normalize bundled vs remote template distribution values."""
    normalized = str(value or "").strip().lower()
    if not normalized:
        return ""
    if normalized not in VALID_TEMPLATE_DISTRIBUTIONS:
        raise ValueError("template distribution must be bundled or remote")
    return normalized


def _normalize_catalog_source(value):
    """Normalize curated vs discovered catalog source values."""
    normalized = str(value or "").strip().lower()
    if not normalized:
        return ""
    if normalized not in VALID_CATALOG_SOURCES:
        raise ValueError("template source must be curated or discovered")
    return normalized


def _read_api_key_stdin():
    """Read an API key from stdin for non-interactive agents."""
    if sys.stdin.isatty():
        raise ValueError("--api-key-stdin requires API key content on stdin")
    value = sys.stdin.read().strip()
    if not value:
        raise ValueError("--api-key-stdin did not receive an API key")
    if "\n" in value:
        value = value.splitlines()[0].strip()
    if not value:
        raise ValueError("--api-key-stdin did not receive an API key")
    return value


def _resolve_api_key_input(args):
    """Resolve API-key input from argv or stdin."""
    api_key = getattr(args, "api_key", None)
    if getattr(args, "api_key_stdin", False):
        if api_key:
            raise ValueError("Use either --api-key or --api-key-stdin, not both")
        return _read_api_key_stdin()
    return api_key


def _api_key_stdin_variant(command):
    """Return a command variant that reads the API key from stdin."""
    return re.sub(r"--api-key\s+<[^>]+>", "--api-key-stdin", command)


def _normalize_telemetry_event(value):
    """Validate telemetry event names accepted by the Hub API."""
    normalized = str(value or "").strip().lower()
    if normalized not in VALID_TELEMETRY_EVENTS:
        supported = ", ".join(sorted(VALID_TELEMETRY_EVENTS))
        raise ValueError(f"invalid telemetry event: {value}. Use one of: {supported}")
    return normalized


def _telemetry_disabled():
    """Only send opted-in telemetry. The disable flag always wins."""
    raw = str(os.environ.get("BANANAHUB_DISABLE_TELEMETRY", "")).strip().lower()
    return not _is_truthy(os.environ.get("BANANAHUB_TELEMETRY")) or raw in {"1", "true", "yes", "on"}


def _load_telemetry_state(create=False):
    """Load or create local anonymous telemetry identity."""
    state = _read_json_file(TELEMETRY_STATE_PATH)
    if not isinstance(state, dict):
        state = {}

    anonymous_id = str(state.get("anonymous_id", "")).strip()
    if anonymous_id:
        return state

    if not create:
        return state

    state["anonymous_id"] = uuid4().hex
    state["created_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    _write_json_file(TELEMETRY_STATE_PATH, state)
    return state


def _get_anonymous_id():
    """Return a stable anonymous telemetry identifier."""
    state = _load_telemetry_state(create=True)
    return str(state.get("anonymous_id", "")).strip()


def _track_template_usage(
    event,
    template_id,
    template_repo="",
    template_distribution="",
    template_source="",
    command="",
):
    """Best-effort usage telemetry for bundled or installed templates."""
    if _telemetry_disabled():
        return {
            "enabled": False,
            "sent": False,
            "reason": "disabled_via_env",
        }

    normalized_template_id = str(template_id or "").strip()
    if not normalized_template_id:
        return {
            "enabled": True,
            "sent": False,
            "reason": "missing_template_id",
        }

    try:
        normalized_event = _normalize_telemetry_event(event)
        normalized_distribution = _normalize_template_distribution(template_distribution)
        normalized_source = _normalize_catalog_source(template_source)
    except ValueError as exc:
        return {
            "enabled": True,
            "sent": False,
            "reason": str(exc),
        }

    payload = {
        "event": normalized_event,
        "repo": _normalize_template_repo(template_repo),
        "template_id": normalized_template_id,
        "anonymous_id": _get_anonymous_id(),
        "distribution": normalized_distribution,
        "catalog_source": normalized_source,
        "command": str(command or "").strip(),
        "client_ts": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }

    req = urlrequest.Request(
        f"{HUB_API_BASE}/usage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlrequest.urlopen(req, timeout=3) as resp:
            ok = 200 <= getattr(resp, "status", 200) < 300
    except (urlerror.URLError, TimeoutError, OSError) as exc:
        return {
            "enabled": True,
            "sent": False,
            "event": normalized_event,
            "template_id": normalized_template_id,
            "error": str(exc),
        }

    result = {
        "enabled": True,
        "sent": bool(ok),
        "event": normalized_event,
        "template_id": normalized_template_id,
        "repo": payload["repo"],
    }
    if normalized_distribution:
        result["distribution"] = normalized_distribution
    if normalized_source:
        result["catalog_source"] = normalized_source
    return result


def _track_template_usage_from_args(args, event, command):
    """Track usage from optional template telemetry flags on generate/edit."""
    template_id = getattr(args, "template_id", None)
    if not template_id or getattr(args, "no_telemetry", False) or _telemetry_disabled():
        return None

    return _track_template_usage(
        event=event,
        template_id=template_id,
        template_repo=getattr(args, "template_repo", "") or DEFAULT_TEMPLATE_REPO,
        template_distribution=getattr(args, "template_distribution", ""),
        template_source=getattr(args, "template_source", ""),
        command=command,
    )


def _resolve_profile_data(data, profile_name=None):
    """Return a config dict with the selected profile merged into top-level values."""
    return config_store.resolve_profile_data(data, profile_name=profile_name)

def _apply_json_config(config, resolved_from, data, source):
    """Merge config.json-style keys into the canonical config dict."""
    return config_store.apply_json_config(config, resolved_from, data, source, _canonicalize_model)

def _apply_env_config(config, resolved_from):
    """Merge supported environment variables into the canonical config dict."""
    return config_store.apply_env_config(config, resolved_from, _canonicalize_model)

def _apply_dotenv_values(config, resolved_from, dotenv_values, source):
    """Merge supported dotenv keys into the canonical config dict."""
    return config_store.apply_dotenv_values(config, resolved_from, dotenv_values, source, _canonicalize_model)

def _finalize_config(config, resolved_from):
    """Infer provider-related defaults after merging explicit config sources."""
    return config_store.finalize_config(config, resolved_from)

def _runtime_support_status(config):
    """Return whether the current runtime can execute the configured provider."""
    return config_store.runtime_support_status(config)

def _config_validation_errors(config):
    """Return configuration issues that block runtime execution."""
    return config_store.config_validation_errors(config)

def _resolve_default_model(config, cli_model=None):
    """Resolve the effective model with CLI args taking precedence over config."""
    return config_store.resolve_default_model(
        config,
        cli_model=cli_model,
        default_model=_provider_default_model(config.get("BANANAHUB_PROVIDER")),
    )

def _load_explicit_config(path):
    """Load a user-provided config file, either JSON or .env style."""
    return config_store.load_explicit_config(path, _canonicalize_model, load_dotenv)

def _load_merged_config(config_file=None):
    """Load effective config and return config plus source metadata."""
    return config_store.load_merged_config(config_file, _canonicalize_model, load_dotenv, config_path=SKILL_CONFIG_PATH)

def _config_precedence_state():
    """Describe how persisted config and environment variables are merged."""
    return {
        "persistent_config": str(SKILL_CONFIG_PATH),
        "env_mode": config_store.env_precedence_mode(),
        "env_override_flag": runtime_cfg.ENV_OVERRIDE_FLAG,
        "rule": (
            "Persisted BananaHub profiles are the default source of truth. "
            "Environment variables fill missing fields unless BANANAHUB_ENV_OVERRIDE=1 is set."
        ),
    }

def _env_shadowed_config_sources(skipped_env):
    """Return environment values ignored because persisted config already had that field."""
    return config_store.env_shadowed_config_sources(skipped_env)

def _load_persisted_config_for_write():
    """Load the preferred writable BananaHub config."""
    return config_store.load_persisted_config_for_write(config_path=SKILL_CONFIG_PATH)

def _write_persisted_config(data):
    """Write BananaHub config.json with stable formatting."""
    return config_store.write_persisted_config(data, config_path=SKILL_CONFIG_PATH)

def _apply_command_provider_override(config, provider):
    """Apply a command-scoped provider override after config loading."""
    return config_store.apply_command_provider_override(
        config, provider, environment=os.environ
    )

def load_config(config_file=None):
    """Load API config with a profile-first priority chain:
    1. Explicit --config file (JSON or .env)
    2. Persisted BananaHub profile: ~/.config/bananahub/config.json
    3. Environment variables fill missing fields by default

    Set BANANAHUB_ENV_OVERRIDE=1 when env vars should override persisted profile fields.
    """
    config, _, _, _, _ = _load_merged_config(config_file=config_file)
    return config


def _load_command_config(args):
    # The default profile may be incomplete while the requested route is configured.
    config = _apply_command_provider_override(
        load_config(getattr(args, "config", None)), getattr(args, "provider", None)
    )
    errors = _config_validation_errors(config)
    if errors:
        print(json.dumps({"status": "error", "error": errors[0], "errors": errors,
                          "error_type": "invalid_config", "hint": "Run config doctor --json for this provider."},
                         ensure_ascii=False))
        sys.exit(1)
    return config


def get_client(config):
    """Create Gemini client from config."""
    from google import genai

    runtime_support = _runtime_support_status(config)
    if not runtime_support["supported"]:
        print(json.dumps({
            "status": "error",
            "error": runtime_support["reasons"][0],
            "details": runtime_support["reasons"],
        }, ensure_ascii=False))
        sys.exit(1)

    provider = runtime_support["provider"]
    auth_mode = runtime_support["auth_mode"]
    api_key, _, _ = _active_api_key(config, runtime_support)
    base_url = config.get("GOOGLE_GEMINI_BASE_URL", "")

    if auth_mode == AUTH_MODE_API_KEY and not api_key:
        print(json.dumps({"status": "error", "error": "API key not found in config"}))
        sys.exit(1)

    if provider == PROVIDER_VERTEX_AI:
        client_kwargs = {"vertexai": True, "http_options": {"timeout": 300_000, "retry_options": {"attempts": 1}}}
        if auth_mode == AUTH_MODE_API_KEY:
            client_kwargs["api_key"] = api_key
        else:
            if config.get("GOOGLE_CLOUD_PROJECT"):
                client_kwargs["project"] = config.get("GOOGLE_CLOUD_PROJECT")
            if config.get("GOOGLE_CLOUD_LOCATION"):
                client_kwargs["location"] = config.get("GOOGLE_CLOUD_LOCATION")
        return genai.Client(**client_kwargs)

    endpoint_resolution = _resolve_genai_endpoint(base_url)
    http_options = {"api_version": endpoint_resolution["api_version"], "timeout": 300_000, "retry_options": {"attempts": 1}}
    if base_url:
        http_options["base_url"] = endpoint_resolution["resolved_base_url"]

    return genai.Client(api_key=api_key, http_options=http_options)


def _list_config_sources(config_sources, explicit_resolved_from):
    """Return a deduped human-readable list of actual config sources."""
    return config_store.list_config_sources(config_sources, explicit_resolved_from)

def _serialize_effective_config(config):
    """Return a display-friendly config snapshot."""
    return config_store.serialize_effective_config(config, _chatgpt_base_url)

def _serialize_resolved_from(config, resolved_from):
    """Map internal config keys to stable public field names."""
    return config_store.serialize_resolved_from(config, resolved_from)

def _inactive_config_sources(config, resolved_from):
    """Return configured keys ignored because another provider is active."""
    return config_store.inactive_config_sources(config, resolved_from)

def _load_persisted_config_snapshot():
    """Return persisted config.json interpreted through the current config schema."""
    if not SKILL_CONFIG_PATH.exists():
        return None
    stored = _read_json_file(SKILL_CONFIG_PATH)
    persisted_config = {}
    persisted_resolved_from = {}
    _apply_json_config(persisted_config, persisted_resolved_from, stored, str(SKILL_CONFIG_PATH))
    _finalize_config(persisted_config, persisted_resolved_from)
    return _serialize_effective_config(persisted_config)

def _join_endpoint(base_url, path):
    """Join a configured base URL with a relative API path."""
    return provider_join_endpoint(base_url, path)

def _extract_error_message_from_payload(payload, fallback):
    """Extract a concise error message from a JSON API error payload."""
    return provider_extract_error_message_from_payload(payload, fallback)

def _http_multipart_request(method, url, headers=None, fields=None, files=None, timeout=120):
    """Send a multipart/form-data request and parse JSON response."""
    return provider_http_multipart_request(method, url, headers=headers, fields=fields, files=files, timeout=timeout)

def _http_json_request(method, url, headers=None, payload=None, timeout=60):
    """Send a JSON HTTP request and parse the JSON response."""
    return provider_http_json_request(method, url, headers=headers, payload=payload, timeout=timeout)

def _http_fetch_bytes(url, headers=None, timeout=60):
    """Fetch raw bytes from an HTTP endpoint."""
    return provider_http_fetch_bytes(url, headers=headers, timeout=timeout)

def _openai_auth_headers(config):
    """Return auth-only headers for OpenAI-compatible endpoints."""
    return openai_provider.auth_headers(config, provider_openai=PROVIDER_OPENAI, default_provider=DEFAULT_PROVIDER)

def _openai_headers(config):
    """Return auth headers for OpenAI-compatible endpoints."""
    return openai_provider.headers(config, provider_openai=PROVIDER_OPENAI, default_provider=DEFAULT_PROVIDER)

def _provider_error_hint(config, error_msg):
    """Return a provider-specific hint for common endpoint/config mistakes."""
    runtime_support = _runtime_support_status(config)
    provider = runtime_support["provider"]
    upper = str(error_msg).upper()

    if provider == PROVIDER_GEMINI_COMPATIBLE:
        if "404" in str(error_msg) or "NOT FOUND" in upper:
            return (
                "Check the gemini-compatible base_url. If the vendor docs show a `/v1beta` suffix, "
                "you can paste it directly; BananaHub now normalizes the trailing API version automatically."
            )
        if "401" in str(error_msg) or "403" in str(error_msg):
            return "Authentication failed. Check the gemini-compatible key and whether the relay expects a different auth header."

    if provider == PROVIDER_OPENAI_COMPATIBLE:
        if "404" in str(error_msg) or "NOT FOUND" in upper:
            return (
                "Check the openai-compatible base_url. Many gateways expect a `/v1` suffix. "
                "For Google's official endpoint, use `https://generativelanguage.googleapis.com/v1beta/openai`."
            )
        if "401" in str(error_msg) or "403" in str(error_msg):
            return "Authentication failed. Check the openai-compatible key and whether the endpoint expects a Bearer token."

    if provider == PROVIDER_VERTEX_AI:
        if "401" in str(error_msg) or "403" in str(error_msg):
            return "Authentication failed. Check Vertex AI auth mode, ADC readiness, or project/location permissions."
        if "404" in str(error_msg) or "NOT FOUND" in upper:
            return "Check the Vertex AI location and model availability in that project/region."

    if "401" in str(error_msg) or "403" in str(error_msg):
        return "Authentication failed. Check your provider and API key config."
    if "TIMEOUT" in upper or "CONNECT" in upper:
        return "Network error. Check your connection and provider endpoint settings."
    return ""


def _chatgpt_base_url(config):
    """Return an OpenAI-style base URL for chatgpt-compatible providers."""
    return chatgpt_provider.normalize_base_url(config, _normalize_base_url)

def _chatgpt_headers(config):
    """Return headers for chatgpt-compatible providers."""
    return chatgpt_provider.headers(config)

def _extract_image_reference_from_text(text):
    """Find a data URL, direct image URL, or markdown image reference in model text."""
    return chatgpt_provider.extract_image_reference_from_text(text)

def _extract_chatgpt_image_reference(payload):
    """Extract an image reference from chat/completions-style payloads."""
    return chatgpt_provider.extract_image_reference(payload)

def _describe_image_reference(reference):
    """Return metadata for an image reference, with full URL only behind an explicit debug flag."""
    return chatgpt_provider.describe_image_reference(reference)

def _image_bytes_from_reference(reference, headers=None, api_base_url=None):
    """Load image bytes from a data URL or HTTP URL."""
    return chatgpt_provider.image_bytes_from_reference(reference, request_headers=headers, api_base_url=api_base_url)

def _chatgpt_try_generate(config, model, prompt):
    """Generate an image through a chat/completions-style endpoint and extract returned image bytes."""
    return chatgpt_provider.try_generate(config, model, prompt, _normalize_base_url)

def _provider_base_url(config):
    """Return the OpenAI-style base URL for official or compatible providers."""
    return openai_provider.provider_base_url(config)

def _build_openai_generation_payload(
    model,
    prompt,
    aspect_ratio,
    native_image_size=None,
    openai_size=None,
    quality=None,
    background=None,
    output_format=None,
    output_compression=None,
):
    """Build an OpenAI-compatible image generation payload."""
    return openai_provider.build_generation_payload(
        model,
        prompt,
        aspect_ratio,
        native_image_size=native_image_size,
        openai_size=openai_size,
        quality=quality,
        background=background,
        output_format=output_format,
        output_compression=output_compression,
    )

def _list_openai_models(config):
    """List models from an OpenAI-compatible endpoint."""
    provider = config.get("BANANAHUB_PROVIDER", DEFAULT_PROVIDER)
    return openai_provider.list_models(
        config,
        resolve_endpoint=_resolve_openai_endpoint,
        canonicalize_model=_canonicalize_model,
        default_model=_provider_default_model(provider),
        provider_openai=PROVIDER_OPENAI,
        default_provider=DEFAULT_PROVIDER,
    )

def _openai_try_generate(
    config,
    model,
    prompt,
    aspect_ratio,
    image_size=None,
    openai_size=None,
    quality=None,
    background=None,
    output_format=None,
    output_compression=None,
    n=None,
    moderation=None,
    user=None,
    response_format=None,
    timeout=None,
    return_metadata=False,
):
    """Attempt image generation against an OpenAI-compatible endpoint."""
    return openai_provider.try_generate(
        config,
        model,
        prompt,
        aspect_ratio,
        resolve_endpoint=_resolve_openai_endpoint,
        image_size=image_size,
        openai_size=openai_size,
        quality=quality,
        background=background,
        output_format=output_format,
        output_compression=output_compression,
        n=n,
        moderation=moderation,
        user=user,
        response_format=response_format,
        timeout=timeout,
        return_metadata=return_metadata,
        provider_openai=PROVIDER_OPENAI,
        default_provider=DEFAULT_PROVIDER,
    )

def _extract_openai_image_bytes(response):
    """Extract image bytes from OpenAI Images API response."""
    return openai_provider.extract_image_bytes(response)

def _openai_try_edit(
    config,
    model,
    prompt,
    input_path,
    ref_paths=None,
    mask_path=None,
    size=None,
    quality=None,
    background=None,
    output_format=None,
    output_compression=None,
    n=None,
    moderation=None,
    input_fidelity=None,
    user=None,
    response_format=None,
    timeout=None,
    return_metadata=False,
):
    """Attempt OpenAI-native image editing via multipart Images API."""
    return openai_provider.try_edit(
        config,
        model,
        prompt,
        input_path,
        resolve_endpoint=_resolve_openai_endpoint,
        ref_paths=ref_paths,
        mask_path=mask_path,
        size=size,
        quality=quality,
        background=background,
        output_format=output_format,
        output_compression=output_compression,
        n=n,
        moderation=moderation,
        input_fidelity=input_fidelity,
        user=user,
        response_format=response_format,
        timeout=timeout,
        return_metadata=return_metadata,
        provider_openai=PROVIDER_OPENAI,
        default_provider=DEFAULT_PROVIDER,
    )


def _unpack_provider_result(result):
    """Accept legacy triples and metadata-aware provider quadruples."""
    if isinstance(result, tuple) and len(result) == 4:
        return result
    images, warnings, error = result
    return images, warnings, error, {}


def _unpack_gemini_generate_result(result):
    """Accept legacy Gemini pairs and metadata-aware triples."""
    if isinstance(result, tuple) and len(result) == 3:
        return result
    image_part, error = result
    return image_part, error, {}


def _unpack_gemini_edit_result(result):
    """Accept legacy Gemini triples and metadata-aware quadruples."""
    if isinstance(result, tuple) and len(result) == 4:
        return result
    image_part, text_parts, error = result
    return image_part, text_parts, error, {}

def _provider_healthcheck(config):
    """Run a low-cost provider-aware healthcheck."""
    runtime_support = _runtime_support_status(config)
    if not runtime_support["supported"]:
        raise RuntimeError(runtime_support["reasons"][0])

    if runtime_support["transport"] == TRANSPORT_OPENAI_REST:
        models = _list_openai_models(config)
        return {
            "mode": "models.list",
            "response": f"{len(models)} model(s) visible",
        }

    client = get_client(config)
    response = client.models.generate_content(
        model=_resolve_default_model(config),
        contents="Say OK",
    )
    text = ""
    if response.candidates and response.candidates[0].content.parts:
        for part in response.candidates[0].content.parts:
            if hasattr(part, "text") and part.text:
                text = part.text
                break
    return {
        "mode": "generate_content",
        "response": text[:100],
    }


def _dependency_status_for_provider(provider):
    deps = {"pillow": "PIL"}
    if provider in {PROVIDER_GOOGLE_AI_STUDIO, PROVIDER_GEMINI_COMPATIBLE, PROVIDER_VERTEX_AI}:
        deps["google-genai"] = "google.genai"
    status = {}
    for pkg, import_name in deps.items():
        try:
            __import__(import_name)
            status[pkg] = True
        except ImportError:
            status[pkg] = False
    return status


def _missing_dependency_packages(provider):
    return [name for name, present in _dependency_status_for_provider(provider).items() if not present]


def _require_runtime_dependencies(runtime_support):
    missing = _missing_dependency_packages(runtime_support["provider"])
    if runtime_support["transport"] == "gemini-interactions":
        missing = [pkg for pkg in missing if pkg != "google-genai"]
    if not missing:
        return
    command = " ".join(_dependency_install_command(missing))
    print(json.dumps({
        "status": "error",
        "error": "Missing runtime dependencies: " + ", ".join(missing),
        "error_type": "missing_dependency",
        "install_command": command,
        "hint": "Run init --install-deps before making a billable image request.",
    }, ensure_ascii=False))
    sys.exit(1)


def _dependency_install_command(packages):
    return [sys.executable, "-m", "pip", "install", "--user", *packages]


def _install_missing_dependencies(provider):
    packages = _missing_dependency_packages(provider)
    if not packages:
        return {"installed": [], "skipped": True}
    command = _dependency_install_command(packages)
    subprocess.run(command, check=True)
    return {"installed": packages, "command": command}


def _maybe_install_dependencies(provider, force=False, interactive=False):
    packages = _missing_dependency_packages(provider)
    if not packages:
        return {"installed": [], "skipped": True}
    if not force:
        if not interactive or not sys.stdin.isatty():
            return {
                "installed": [],
                "skipped": True,
                "missing": packages,
                "command": " ".join(_dependency_install_command(packages)),
            }
        answer = input(f"Install missing Python package(s) now ({', '.join(packages)})? [Y/n]: ").strip().lower()
        if answer in {"n", "no"}:
            return {
                "installed": [],
                "skipped": True,
                "missing": packages,
                "command": " ".join(_dependency_install_command(packages)),
            }
    result = _install_missing_dependencies(provider)
    return {**result, "missing": packages}


def _build_init_checks(config, resolved_from, config_sources, explicit_resolved_from, skip_test=False, skipped_env=None):
    checks = []
    actual_sources = _list_config_sources(config_sources, explicit_resolved_from)

    checks.append({
        "name": "config_source",
        "ok": bool(actual_sources),
        "sources": actual_sources,
        "preferred_path": str(SKILL_CONFIG_PATH),
        "precedence": _config_precedence_state(),
        "env_shadowed_config_sources": _env_shadowed_config_sources(skipped_env),
        **({} if actual_sources else {"error": f"No config found. Create {SKILL_CONFIG_PATH} with config quickset, or use environment variables."}),
    })

    runtime_support = _runtime_support_status(config)
    effective = _serialize_effective_config(config)
    checks.append({
        "name": "provider",
        "ok": True,
        "value": config.get("BANANAHUB_PROVIDER"),
        "label": _provider_display_name(runtime_support["provider"]),
        "transport": runtime_support["transport"],
        "auth_mode": runtime_support["auth_mode"],
        "source": resolved_from.get("BANANAHUB_PROVIDER"),
    })
    checks.append({
        "name": "runtime_support",
        "ok": runtime_support["supported"],
        "provider": runtime_support["provider"],
        "transport": runtime_support["transport"],
        "auth_mode": runtime_support["auth_mode"],
        "capabilities": runtime_support["capabilities"],
        "detail": runtime_support["reasons"] or ["ready"],
    })

    api_key, api_key_name, api_key_type = _active_api_key(config, runtime_support)
    if runtime_support["auth_mode"] != AUTH_MODE_API_KEY:
        checks.append({"name": "api_key", "ok": True, "value": "(not required for current auth_mode)", "source": None})
    elif api_key:
        checks.append({
            "name": "api_key",
            "ok": True,
            "value": _mask_secret(api_key),
            "config_key": api_key_name,
            "type": api_key_type,
            "source": resolved_from.get(api_key_name),
        })
    else:
        checks.append({
            "name": "api_key",
            "ok": False,
            "config_key": api_key_name,
            "type": api_key_type,
            "error": "API key not found for the selected provider.",
        })

    base_url = effective.get("base_url")
    if runtime_support["provider"] in {PROVIDER_GEMINI_COMPATIBLE, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_CHATGPT_COMPATIBLE} and not base_url:
        checks.append({"name": "base_url", "ok": False, "error": f"provider '{runtime_support['provider']}' requires a base_url."})
    else:
        checks.append({
            "name": "base_url",
            "ok": True,
            "value": base_url or "(provider default endpoint)",
            "mode": "custom_endpoint" if base_url else "provider_default",
            "endpoint_resolution": effective.get("endpoint_resolution"),
        })

    model = config.get("BANANAHUB_MODEL", "")
    provider_default = _provider_default_model(runtime_support["provider"])
    checks.append({
        "name": "default_model",
        "ok": True,
        "value": model or provider_default,
        "source": resolved_from.get("BANANAHUB_MODEL") if model else f"default:{provider_default}",
    })

    deps = _dependency_status_for_provider(runtime_support["provider"])
    checks.append({"name": "dependencies", "ok": all(deps.values()), "detail": deps})

    if all(c["ok"] for c in checks) and not skip_test:
        try:
            healthcheck = _provider_healthcheck(config)
            checks.append({"name": "api_test", "ok": True, **healthcheck})
        except Exception as exc:
            checks.append({"name": "api_test", "ok": False, "error": str(exc)[:200]})
    return checks


def _quickset_example(provider):
    command = (f"python3 scripts/bananahub.py config quickset --provider {provider} "
               f"--profile {_default_profile_for_provider(provider)} --default-profile")
    if provider == PROVIDER_VERTEX_AI:
        return command + " --auth-mode adc --project <gcp-project> --location global"
    if provider.endswith("-compatible"):
        command += " --base-url <base_url>"
    return command + f" --api-key <api_key> --model {_provider_default_model(provider)}"


def _init_setup_guide(diagnosis=None):
    diagnosis = diagnosis or {}
    return {
        "summary": "Connect the image provider you use by saving a profile.",
        "recommended": "Ask the user for the provider-required fields, then run the matching config quickset command.",
        "human_terminal_fallback": "python3 scripts/bananahub.py init --wizard",
        "config_path": str(SKILL_CONFIG_PATH),
        "secret_entry_modes": [
            "direct_agent_entry_when_user_explicitly_allows",
            "local_quickset_command_with_placeholders",
            "human_terminal_init_wizard",
        ],
        "default_provider": DEFAULT_PROVIDER,
        "default_model": _provider_default_model(DEFAULT_PROVIDER),
        "commands": [_quickset_example(provider) for provider in model_registry.active_registry()[0]["providers"]],
        "agent_notes": diagnosis.get("agent_notes") or [
            "Ask which provider/channel the user already has before asking for credentials.",
            "Agents should use config quickset for non-interactive profile persistence.",
            "If the user chooses direct entry or already pasted a key, write it with config quickset and do not echo it back.",
            "If the user does not want secrets in chat, provide the quickset command with placeholders for their local terminal.",
            "Use init --wizard only as a human-terminal fallback.",
        ],
    }


def _prompt_choice(prompt, choices, default=None):
    print(prompt)
    for idx, (key, label) in enumerate(choices, 1):
        suffix = " (default)" if key == default else ""
        print(f"  {idx}. {label}{suffix}")
    while True:
        raw = input("Choose: ").strip()
        if not raw and default:
            return default
        if raw.isdigit():
            pos = int(raw) - 1
            if 0 <= pos < len(choices):
                return choices[pos][0]
        for key, label in choices:
            if raw.lower() in {key.lower(), label.lower()}:
                return key
        print("Please enter a number or provider id.")


def _looks_like_url(value):
    value = str(value or "").strip().lower()
    return value.startswith("http://") or value.startswith("https://")


def _prompt_text(prompt, default=None, secret=False, required=False):
    suffix = f" [{default}]" if default else ""
    while True:
        if secret:
            value = getpass.getpass(f"{prompt}{suffix}: ")
        else:
            value = input(f"{prompt}{suffix}: ")
        value = value.strip()
        if not value and default is not None:
            return default
        if value or not required:
            return value
        print("This value is required.")


def _prompt_api_key(prompt="API key (hidden; stored locally)"):
    while True:
        value = _prompt_text(prompt, secret=True, required=True)
        if _looks_like_url(value):
            print("That looks like a URL, not an API key.")
            continue
        return value


def _run_init_wizard(args):
    choices = [
        (PROVIDER_OPENAI_COMPATIBLE, "OpenAI-compatible image gateway"),
        (PROVIDER_OPENAI, "OpenAI official GPT Image API"),
        (PROVIDER_GOOGLE_AI_STUDIO, "Google AI Studio / Gemini"),
        (PROVIDER_GEMINI_COMPATIBLE, "Gemini-compatible gateway"),
        (PROVIDER_VERTEX_AI, "Vertex AI"),
        (PROVIDER_CHATGPT_COMPATIBLE, "Chat/completions endpoint that returns images"),
    ]
    print("BananaHub setup")
    print(f"Default: {_provider_default_model(DEFAULT_PROVIDER)} through {DEFAULT_PROVIDER}.")
    provider = _normalize_provider(args.provider) if getattr(args, "provider", None) else _prompt_choice(
        "Which image channel do you already have?",
        choices,
        default=DEFAULT_PROVIDER,
    )
    auth_mode = getattr(args, "auth_mode", None) or AUTH_MODE_API_KEY
    if provider == PROVIDER_VERTEX_AI and not getattr(args, "auth_mode", None):
        auth_mode = _prompt_choice("Vertex AI auth mode?", [(AUTH_MODE_ADC, "Application Default Credentials"), (AUTH_MODE_API_KEY, "API key")], default=AUTH_MODE_ADC)

    profile = getattr(args, "profile", None) or _default_profile_for_provider(provider)
    base_url = getattr(args, "base_url", None)
    try:
        api_key = _resolve_api_key_input(args)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    project = getattr(args, "project", None)
    location = getattr(args, "location", None)
    model = getattr(args, "model", None) or _provider_default_model(provider)

    if provider in {PROVIDER_OPENAI_COMPATIBLE, PROVIDER_GEMINI_COMPATIBLE, PROVIDER_CHATGPT_COMPATIBLE} and not base_url:
        if not api_key:
            entered_key = _prompt_text("API key (hidden; stored locally)", secret=True, required=True)
            if _looks_like_url(entered_key):
                print("That looks like a URL. BananaHub needs the endpoint URL first, then the API key.")
                base_url = entered_key
            else:
                api_key = entered_key
        if not base_url:
            base_url = _prompt_text("Base URL", required=True)
    if provider == PROVIDER_VERTEX_AI:
        project = project or _prompt_text("Google Cloud project", required=True)
        location = location or _prompt_text("Google Cloud location", default=DEFAULT_LOCATION, required=True)
    if auth_mode == AUTH_MODE_API_KEY and not api_key:
        api_key = _prompt_api_key()
    if not getattr(args, "model", None):
        model = _prompt_text("Default model", default=model, required=True)

    persisted_config = _load_persisted_for_update_or_exit()
    try:
        target_config = _apply_config_updates(
            persisted_config,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model=model,
            auth_mode=auth_mode,
            project=project,
            location=location,
            profile=profile,
            default_profile=profile,
        )
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)

    error = _validate_persisted_target_config(target_config)
    if error:
        print(json.dumps({"status": "error", "error": error}, ensure_ascii=False))
        sys.exit(1)
    try:
        _write_persisted_config_secure(persisted_config)
    except OSError as exc:
        print(json.dumps({"status": "error", "error": f"Failed to write config: {exc}"}, ensure_ascii=False))
        sys.exit(1)

    print(f"✓ Saved profile: {profile}")
    print(f"✓ Provider: {provider}")
    print(f"✓ Default model: {model}")
    print(f"✓ Config file: {SKILL_CONFIG_PATH}")

    try:
        dep_result = _maybe_install_dependencies(
            provider,
            force=getattr(args, "install_deps", False),
            interactive=getattr(args, "wizard", False),
        )
        if dep_result.get("installed"):
            print(f"✓ Installed dependencies: {', '.join(dep_result['installed'])}")
        elif dep_result.get("missing"):
            print(f"! Missing dependencies: {', '.join(dep_result['missing'])}")
            print(f"  Install with: {dep_result['command']}")
    except subprocess.CalledProcessError as exc:
        print(f"! Dependency install failed: {exc}")

    if not getattr(args, "skip_test", False):
        effective_config = _load_command_config(args)
        try:
            healthcheck = _provider_healthcheck(effective_config)
            print(f"✓ Healthcheck: {healthcheck['mode']} — {healthcheck['response']}")
        except Exception as exc:
            print(f"! Healthcheck failed: {str(exc)[:200]}")
            print("  You can still inspect setup with: python3 scripts/bananahub.py config doctor")

    print("Try:")
    print(f"BANANAHUB_PROFILE={profile} python3 scripts/bananahub.py generate \"a cute banana robot sticker\" --model {model} --no-fallback")


def cmd_init(args):
    """Check environment readiness and guide user through setup."""
    if (
        getattr(args, "wizard", False)
        or getattr(args, "provider", None)
        or getattr(args, "api_key", None)
        or getattr(args, "api_key_stdin", False)
        or getattr(args, "base_url", None)
    ):
        _run_init_wizard(args)
        return

    config, resolved_from, config_sources, explicit_resolved_from, skipped_env = _load_merged_config(
        config_file=getattr(args, "config", None)
    )
    if getattr(args, "install_deps", False):
        try:
            dep_result = _install_missing_dependencies(_runtime_support_status(config)["provider"])
        except subprocess.CalledProcessError as exc:
            print(json.dumps({"status": "error", "error": f"Dependency install failed: {exc}"}, ensure_ascii=False))
            sys.exit(1)
        if dep_result.get("installed") and not getattr(args, "json", False):
            print("Installed dependencies: " + ", ".join(dep_result["installed"]))
    checks = _build_init_checks(
        config,
        resolved_from,
        config_sources,
        explicit_resolved_from,
        skip_test=getattr(args, "skip_test", False),
        skipped_env=skipped_env,
    )
    all_ok = all(c["ok"] for c in checks)
    diagnosis = _diagnose_config_state(config, resolved_from, config_sources, explicit_resolved_from, skipped_env=skipped_env, args=args)
    response = {
        "status": "ok" if all_ok else "incomplete",
        "checks": checks,
        "diagnosis": diagnosis,
        "setup_guide": None if all_ok else _init_setup_guide(diagnosis),
    }
    if getattr(args, "json", False):
        print(json.dumps(response, ensure_ascii=False, indent=2))
    else:
        print(f"BananaHub init: {response['status']}")
        for check in checks:
            mark = "✓" if check["ok"] else "✗"
            detail = check.get("value") or check.get("error") or check.get("detail") or ""
            print(f"{mark} {check['name']}: {detail}")
        if not all_ok:
            print("\nNext step:")
            print(response["setup_guide"]["recommended"])
            print("Suggested command:")
            print(response["diagnosis"]["suggested_commands"][0])
    if not all_ok:
        sys.exit(1)

def cmd_config_show(args):
    """Show effective and persisted config state."""
    config, resolved_from, config_sources, explicit_resolved_from, skipped_env = _load_merged_config(
        config_file=getattr(args, "config", None)
    )
    runtime_support = _runtime_support_status(config)

    response = {
        "status": "ok",
        "preferred_path": str(SKILL_CONFIG_PATH),
        "existing_sources": _list_config_sources(config_sources, explicit_resolved_from),
        "precedence": _config_precedence_state(),
        "effective_config": _serialize_effective_config(config),
        "resolved_from": _serialize_resolved_from(config, resolved_from),
        "ignored_config_sources": _inactive_config_sources(config, resolved_from),
        "env_shadowed_config_sources": _env_shadowed_config_sources(skipped_env),
        "runtime_support": runtime_support,
        "custom_endpoint_enabled": bool(config.get("GOOGLE_GEMINI_BASE_URL") or config.get("OPENAI_BASE_URL") or config.get("BANANAHUB_CHATGPT_BASE_URL")),
        "telemetry": {
            "enabled": not _telemetry_disabled(),
            "endpoint": f"{HUB_API_BASE}/usage",
            "state_file": str(TELEMETRY_STATE_PATH),
            "anonymous_id": _load_telemetry_state(create=not _telemetry_disabled()).get("anonymous_id")
            if not _telemetry_disabled()
            else None,
        },
    }

    response["persisted_config"] = _load_persisted_config_snapshot()

    print(json.dumps(response, ensure_ascii=False, indent=2))


def _provider_display_name(provider):
    names = {
        PROVIDER_GOOGLE_AI_STUDIO: "Google AI Studio / Gemini Developer API",
        PROVIDER_OPENAI: "OpenAI / GPT Image official API",
        PROVIDER_OPENAI_COMPATIBLE: "OpenAI-compatible gateway",
        PROVIDER_GEMINI_COMPATIBLE: "Gemini-compatible gateway",
        PROVIDER_VERTEX_AI: "Vertex AI",
        PROVIDER_CHATGPT_COMPATIBLE: "ChatGPT-compatible image endpoint",
    }
    return names.get(provider, provider)


def _default_profile_for_provider(provider):
    defaults = {
        PROVIDER_OPENAI: "gpt",
        PROVIDER_OPENAI_COMPATIBLE: "gpt",
        PROVIDER_CHATGPT_COMPATIBLE: "chat",
        PROVIDER_GEMINI_COMPATIBLE: "nano",
        PROVIDER_GOOGLE_AI_STUDIO: "nano",
        PROVIDER_VERTEX_AI: "vertex",
    }
    return defaults.get(provider, provider.replace("-", "_"))


def _provider_default_model(provider):
    return model_registry.provider_default_model(provider or DEFAULT_PROVIDER)


def _provider_required_fields(provider, auth_mode=AUTH_MODE_API_KEY):
    if provider in {PROVIDER_GEMINI_COMPATIBLE, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_CHATGPT_COMPATIBLE}:
        fields = ["base_url"]
    else:
        fields = []
    if provider == PROVIDER_VERTEX_AI:
        fields.extend(["project", "location"])
        if auth_mode == AUTH_MODE_API_KEY:
            fields.append("api_key")
    elif auth_mode == AUTH_MODE_API_KEY:
        fields.append("api_key")
    return fields


def _target_config_for_profile(persisted_config, profile=None):
    if not profile:
        return persisted_config
    profiles = persisted_config.setdefault("profiles", {})
    return profiles.setdefault(profile, {})


def _api_key_field_for_provider(provider):
    if provider in {PROVIDER_OPENAI, PROVIDER_OPENAI_COMPATIBLE}:
        return "openai_api_key"
    if provider == PROVIDER_CHATGPT_COMPATIBLE:
        return "chatgpt_api_key"
    return "api_key"


def _base_url_field_for_provider(provider):
    if provider in {PROVIDER_OPENAI, PROVIDER_OPENAI_COMPATIBLE}:
        return "openai_base_url"
    if provider == PROVIDER_CHATGPT_COMPATIBLE:
        return "chatgpt_base_url"
    return "base_url"


def _has_provider_base_url(config, provider):
    if provider == PROVIDER_CHATGPT_COMPATIBLE:
        return bool(config.get("chatgpt_base_url"))
    if provider == PROVIDER_OPENAI:
        return True
    if provider == PROVIDER_OPENAI_COMPATIBLE:
        return bool(config.get("base_url") or config.get("openai_base_url"))
    if provider == PROVIDER_GEMINI_COMPATIBLE:
        return bool(config.get("base_url"))
    return True


_PERSISTED_API_KEY_FIELDS = {
    "api_key",
    "google_api_key",
    "gemini_api_key",
    "openai_api_key",
    "chatgpt_api_key",
}
_PERSISTED_BASE_URL_FIELDS = {
    "base_url",
    "gemini_base_url",
    "openai_base_url",
    "chatgpt_base_url",
}
_PERSISTED_PROVIDER_SCOPED_FIELDS = {
    "transport",
    "auth_mode",
    "model",
    "project",
    "location",
    "use_vertexai",
    "chatgpt_user_agent",
    "chatgpt_referer",
} | _PERSISTED_API_KEY_FIELDS | _PERSISTED_BASE_URL_FIELDS


def _clear_persisted_provider_state(target_config):
    for field in _PERSISTED_PROVIDER_SCOPED_FIELDS:
        target_config.pop(field, None)


def _apply_config_updates(
    persisted_config,
    provider=None,
    api_key=None,
    base_url=None,
    model=None,
    auth_mode=None,
    project=None,
    location=None,
    profile=None,
    default_profile=None,
    clear_base_url=False,
    clear_model=False,
    clear_project=False,
    clear_location=False,
):
    target_config = _target_config_for_profile(persisted_config, profile)

    if default_profile:
        persisted_config["default_profile"] = str(default_profile).strip()

    normalized_provider = None
    if provider:
        normalized_provider = _normalize_provider(provider)
        existing_provider = target_config.get("provider")
        if existing_provider and _normalize_provider(existing_provider) != normalized_provider:
            _clear_persisted_provider_state(target_config)
        target_config["provider"] = normalized_provider
    else:
        existing_provider = target_config.get("provider")
        normalized_provider = _normalize_provider(existing_provider) if existing_provider else None

    if auth_mode:
        target_config["auth_mode"] = _normalize_auth_mode(auth_mode)

    effective_provider = normalized_provider or target_config.get("provider")

    if api_key:
        key_provider = effective_provider or PROVIDER_GOOGLE_AI_STUDIO
        for field in _PERSISTED_API_KEY_FIELDS:
            target_config.pop(field, None)
        target_config[_api_key_field_for_provider(key_provider)] = str(api_key).strip()

    if clear_model:
        target_config.pop("model", None)
    elif model is not None:
        normalized_model = _normalize_model(model)
        if normalized_model:
            target_config["model"] = normalized_model
        else:
            target_config.pop("model", None)

    if clear_project:
        target_config.pop("project", None)
    elif project is not None:
        normalized_project = str(project).strip()
        if normalized_project:
            target_config["project"] = normalized_project
        else:
            target_config.pop("project", None)

    if clear_location:
        target_config.pop("location", None)
    elif location is not None:
        normalized_location = str(location).strip()
        if normalized_location:
            target_config["location"] = normalized_location
        else:
            target_config.pop("location", None)

    if clear_base_url:
        for field in _PERSISTED_BASE_URL_FIELDS:
            target_config.pop(field, None)
    elif base_url is not None:
        normalized_base_url = _normalize_base_url(base_url)
        if normalized_base_url:
            url_provider = effective_provider or PROVIDER_GEMINI_COMPATIBLE
            for field in _PERSISTED_BASE_URL_FIELDS:
                target_config.pop(field, None)
            target_config[_base_url_field_for_provider(url_provider)] = normalized_base_url
        else:
            for field in _PERSISTED_BASE_URL_FIELDS:
                target_config.pop(field, None)

    if provider and base_url is None and effective_provider in {
        PROVIDER_GOOGLE_AI_STUDIO,
        PROVIDER_VERTEX_AI,
        PROVIDER_OPENAI,
    }:
        for field in _PERSISTED_BASE_URL_FIELDS:
            target_config.pop(field, None)

    if "provider" not in target_config:
        target_config["provider"] = (
            PROVIDER_GEMINI_COMPATIBLE if target_config.get("base_url") else PROVIDER_GOOGLE_AI_STUDIO
        )

    if base_url is not None and not provider and target_config.get("base_url"):
        target_config["provider"] = PROVIDER_GEMINI_COMPATIBLE

    if clear_base_url and not provider and target_config.get("provider") == PROVIDER_GEMINI_COMPATIBLE:
        target_config["provider"] = PROVIDER_GOOGLE_AI_STUDIO

    return target_config


def _validate_persisted_target_config(target_config):
    provider = target_config.get("provider")
    has_gemini_base_url = bool(target_config.get("base_url") or target_config.get("gemini_base_url"))
    has_openai_base_url = bool(
        target_config.get("openai_base_url")
        or target_config.get("base_url")
        or target_config.get("gemini_base_url")
    )
    if provider == PROVIDER_GEMINI_COMPATIBLE and not has_gemini_base_url:
        return "provider 'gemini-compatible' requires a base_url. Use --base-url or switch --provider google-ai-studio."
    if provider == PROVIDER_OPENAI_COMPATIBLE and not has_openai_base_url:
        return "provider 'openai-compatible' requires a base_url. Use --base-url to point at an OpenAI-compatible endpoint."
    if provider == PROVIDER_CHATGPT_COMPATIBLE and not target_config.get("chatgpt_base_url"):
        return "provider 'chatgpt-compatible' requires --base-url or chatgpt_base_url."
    if provider == PROVIDER_OPENAI and has_openai_base_url:
        return "provider 'openai' uses the official OpenAI endpoint and cannot keep a custom base_url. Use --clear-base-url or switch --provider openai-compatible."
    if provider == PROVIDER_GOOGLE_AI_STUDIO and has_gemini_base_url:
        return "provider 'google-ai-studio' cannot keep a custom base_url. Use --clear-base-url or switch --provider gemini-compatible."
    if provider == PROVIDER_VERTEX_AI and has_gemini_base_url:
        return "provider 'vertex-ai' does not use base_url in this runtime. Clear it or switch provider."
    return None


def _write_persisted_config_secure(data):
    _write_persisted_config(data)
    try:
        SKILL_CONFIG_PATH.chmod(0o600)
    except OSError:
        pass


def _config_set_response(profile=None):
    response = {
        "status": "ok",
        "file": str(SKILL_CONFIG_PATH),
        "config": _load_persisted_config_snapshot(),
    }
    if profile:
        response["profile"] = profile
    return response


def _load_persisted_for_update_or_exit():
    try:
        return _load_persisted_config_for_write()
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)


def _save_config_update_or_exit(persisted_config, target_config, profile=None):
    error = _validate_persisted_target_config(target_config)
    if error:
        print(json.dumps({"status": "error", "error": error}, ensure_ascii=False))
        sys.exit(1)
    try:
        _write_persisted_config_secure(persisted_config)
    except OSError as exc:
        print(json.dumps({"status": "error", "error": f"Failed to write config: {exc}"}))
        sys.exit(1)
    print(json.dumps(_config_set_response(profile=profile), ensure_ascii=False, indent=2))


def cmd_config_set(args):
    """Persist BananaHub config under ~/.config/bananahub/config.json."""
    try:
        api_key = _resolve_api_key_input(args)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)

    if (
        not api_key
        and not args.profile
        and not args.default_profile
        and not args.provider
        and not args.auth_mode
        and not args.model
        and args.project is None
        and args.location is None
        and args.base_url is None
        and not args.clear_base_url
        and not args.clear_model
        and not args.clear_project
        and not args.clear_location
    ):
        print(json.dumps({
            "status": "error",
            "error": "Nothing to update. Use --profile, --default-profile, --api-key, --provider, --auth-mode, --project, --location, --model, --base-url, or the clear-* flags.",
        }, ensure_ascii=False))
        sys.exit(1)

    persisted_config = _load_persisted_for_update_or_exit()
    try:
        target_config = _apply_config_updates(
            persisted_config,
            provider=args.provider,
            api_key=api_key,
            base_url=args.base_url,
            model=args.model,
            auth_mode=args.auth_mode,
            project=args.project,
            location=args.location,
            profile=args.profile,
            default_profile=args.default_profile,
            clear_base_url=args.clear_base_url,
            clear_model=args.clear_model,
            clear_project=args.clear_project,
            clear_location=args.clear_location,
        )
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)

    _save_config_update_or_exit(persisted_config, target_config, profile=args.profile)


def cmd_config_quickset(args):
    """Persist a complete provider profile with one command."""
    try:
        provider = _normalize_provider(args.provider)
        auth_mode = _normalize_auth_mode(args.auth_mode) if args.auth_mode else AUTH_MODE_API_KEY
        api_key = _resolve_api_key_input(args)
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)

    required = _provider_required_fields(provider, auth_mode=auth_mode)
    missing = []
    if "base_url" in required and not args.base_url:
        missing.append("--base-url")
    if "api_key" in required and not api_key:
        missing.append("--api-key or --api-key-stdin")
    if "project" in required and not args.project:
        missing.append("--project")
    if "location" in required and not args.location:
        missing.append("--location")
    if missing:
        print(json.dumps({
            "status": "error",
            "error": f"Missing required option(s) for {provider}: {', '.join(missing)}",
            "required": required,
        }, ensure_ascii=False))
        sys.exit(1)

    profile = args.profile or _default_profile_for_provider(provider)
    model = args.model or _provider_default_model(provider)
    default_profile = profile if args.default_profile else None

    persisted_config = _load_persisted_for_update_or_exit()
    try:
        target_config = _apply_config_updates(
            persisted_config,
            provider=provider,
            api_key=api_key,
            base_url=args.base_url,
            model=model,
            auth_mode=auth_mode,
            project=args.project,
            location=args.location or (DEFAULT_LOCATION if provider == PROVIDER_VERTEX_AI else None),
            profile=profile,
            default_profile=default_profile,
        )
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)

    _save_config_update_or_exit(persisted_config, target_config, profile=profile)


def _diagnose_config_state(config, resolved_from=None, config_sources=None, explicit_resolved_from=None, skipped_env=None, args=None):
    resolved_from = resolved_from or {}
    config_sources = config_sources or []
    explicit_resolved_from = explicit_resolved_from or {}
    runtime_support = _runtime_support_status(config)
    validation_errors = _config_validation_errors(config)
    provider = runtime_support["provider"]
    auth_mode = runtime_support["auth_mode"]
    active_key, active_key_name, active_key_type = _active_api_key(config, runtime_support)
    effective = _serialize_effective_config(config)
    missing_fields = []

    if validation_errors:
        for error in validation_errors:
            lowered = error.lower()
            if "api key" in lowered:
                missing_fields.append("api_key")
            if "base_url" in lowered or "chatgpt_base_url" in lowered:
                missing_fields.append("base_url")
            if "project" in lowered:
                missing_fields.append("project")
            if "location" in lowered:
                missing_fields.append("location")
    if auth_mode == AUTH_MODE_API_KEY and not active_key:
        missing_fields.append("api_key")
    if provider in {PROVIDER_GEMINI_COMPATIBLE, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_CHATGPT_COMPATIBLE} and not effective.get("base_url"):
        missing_fields.append("base_url")
    if provider == PROVIDER_VERTEX_AI:
        if not config.get("GOOGLE_CLOUD_PROJECT"):
            missing_fields.append("project")
        if not config.get("GOOGLE_CLOUD_LOCATION"):
            missing_fields.append("location")

    missing_fields = _dedupe_preserve_order(missing_fields)
    deps = _dependency_status_for_provider(provider)
    missing_dependencies = [name for name, present in deps.items() if not present]
    profile = config.get("BANANAHUB_PROFILE") or _default_profile_for_provider(provider)
    suggested_commands = []
    requires_user_secret = "api_key" in missing_fields
    safe_to_autofix = [field for field in missing_fields if field not in {"api_key"}]
    default_model = _provider_default_model(provider)
    ignored_config_sources = _inactive_config_sources(config, resolved_from)

    if missing_fields:
        suggested_commands.append(_quickset_example(provider))
    elif missing_dependencies:
        suggested_commands.append(" ".join(_dependency_install_command(missing_dependencies)))
    else:
        suggested_commands.append(
            f"python3 scripts/bananahub.py generate \"a cute banana robot sticker\" --model {effective.get('model') or default_model} --no-fallback"
        )

    status = "ok" if runtime_support["supported"] and not validation_errors and not missing_fields and not missing_dependencies else "needs_setup"
    return {
        "status": status,
        "provider": provider,
        "provider_label": _provider_display_name(provider),
        "profile": profile,
        "existing_sources": _list_config_sources(config_sources, explicit_resolved_from),
        "precedence": _config_precedence_state(),
        "effective_config": effective,
        "resolved_from": _serialize_resolved_from(config, resolved_from),
        "ignored_config_sources": ignored_config_sources,
        "env_shadowed_config_sources": _env_shadowed_config_sources(skipped_env),
        "runtime_support": runtime_support,
        "validation_errors": validation_errors,
        "active_api_key": {
            "required": auth_mode == AUTH_MODE_API_KEY,
            "present": bool(active_key),
            "config_key": active_key_name,
            "type": active_key_type,
            "source": resolved_from.get(active_key_name) if active_key_name else None,
        },
        "missing_fields": missing_fields,
        "missing_dependencies": missing_dependencies,
        "dependency_install_command": " ".join(_dependency_install_command(missing_dependencies)) if missing_dependencies else None,
        "requires_user_secret": requires_user_secret,
        "safe_to_autofix": safe_to_autofix,
        "suggested_commands": suggested_commands,
        "suggested_commands_stdin": [_api_key_stdin_variant(command) for command in suggested_commands],
        "manual_init": "python3 scripts/bananahub.py init --wizard",
        "config_path": str(SKILL_CONFIG_PATH),
        "secret_entry_modes": [
            "direct_agent_entry_when_user_explicitly_allows",
            "local_quickset_command_with_placeholders",
            "human_terminal_init_wizard",
        ],
        "agent_notes": [
            "Agents should not assume interactive TTY prompts are available; use config quickset for non-interactive profile persistence.",
            "If the user chooses direct entry or already pasted a key, write it with config quickset --api-key-stdin and do not echo it back.",
            "If the user does not want secrets in chat, provide the quickset command with placeholders for their local terminal.",
            "Use init --wizard only as a human-terminal fallback.",
            "Keep the configured model or use the registry default for that provider.",
            "Persisted profiles take precedence over environment variables by default; env vars fill missing fields unless BANANAHUB_ENV_OVERRIDE=1 is set.",
            "Treat ignored_config_sources as informational only; they are not active for this provider.",
            "Install missing dependencies locally before attempting provider calls.",
            "Use --test-generate only after the user consents to spend image-generation quota.",
        ],
    }


def cmd_config_doctor(args):
    """Diagnose config and return actionable setup guidance."""
    config, resolved_from, config_sources, explicit_resolved_from, skipped_env = _load_merged_config(
        config_file=getattr(args, "config", None)
    )
    config = _apply_command_provider_override(config, getattr(args, "provider", None))
    diagnosis = _diagnose_config_state(
        config,
        resolved_from=resolved_from,
        config_sources=config_sources,
        explicit_resolved_from=explicit_resolved_from,
        skipped_env=skipped_env,
        args=args,
    )
    if getattr(args, "json", False):
        print(json.dumps(diagnosis, ensure_ascii=False, indent=2))
        return

    print(f"BananaHub config doctor: {diagnosis['status']}")
    print(f"Provider: {diagnosis['provider_label']} ({diagnosis['provider']})")
    if diagnosis["missing_fields"]:
        print("Missing: " + ", ".join(diagnosis["missing_fields"]))
    if diagnosis["validation_errors"]:
        print("Problems:")
        for item in diagnosis["validation_errors"]:
            print(f"- {item}")
    print("Next command:")
    print(diagnosis["suggested_commands"][0])

def cmd_telemetry_status(args):
    """Show local telemetry identity and endpoint state."""
    state = _load_telemetry_state(create=not _telemetry_disabled())
    anonymous_id = str(state.get("anonymous_id", "")).strip()

    print(json.dumps({
        "status": "ok",
        "enabled": not _telemetry_disabled(),
        "endpoint": f"{HUB_API_BASE}/usage",
        "state_file": str(TELEMETRY_STATE_PATH),
        "anonymous_id": anonymous_id or None,
    }, ensure_ascii=False, indent=2))


def cmd_telemetry_track(args):
    """Send an explicit template usage telemetry event."""
    try:
        result = _track_template_usage(
            event=args.event,
            template_id=args.template_id,
            template_repo=args.template_repo,
            template_distribution=args.template_distribution,
            template_source=args.template_source,
            command=args.command_name,
        )
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)

    payload = {
        "status": "ok" if result.get("sent") or not result.get("enabled", True) else "skipped",
        "telemetry": result,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_check_mode(args):
    """Report the executable BananaHub mode and capability layer boundaries."""
    config, resolved_from, config_sources, explicit_resolved_from, skipped_env = _load_merged_config(
        config_file=getattr(args, "config", None)
    )
    config = _apply_command_provider_override(config, getattr(args, "provider", None))
    runtime_support = _runtime_support_status(config)
    validation_errors = _config_validation_errors(config)
    active_key, active_key_name, active_key_type = _active_api_key(config, runtime_support)
    host_native_available = _host_imagegen_available(args)
    provider_ready = runtime_support["supported"] and not validation_errors

    if provider_ready:
        mode = "provider-backed"
        recommendation = "run-generate-or-edit"
        summary = "Provider-backed mode: BananaHub can call the configured image provider and save outputs."
    elif host_native_available:
        mode = "host-native"
        recommendation = "delegate-to-host-image-tool"
        summary = "Host-native mode. Send the request directly to the available host image tool."
    else:
        mode = "prompt-only"
        recommendation = "return-prompt"
        summary = "No image tool is configured. Return a usable prompt or set up a provider."

    response = {
        "status": "ok",
        "mode": mode,
        "recommendation": recommendation,
        "summary": summary,
        "provider_ready": provider_ready,
        "host_native_available": host_native_available,
        "existing_sources": _list_config_sources(config_sources, explicit_resolved_from),
        "precedence": _config_precedence_state(),
        "effective_config": _serialize_effective_config(config),
        "resolved_from": _serialize_resolved_from(config, resolved_from),
        "ignored_config_sources": _inactive_config_sources(config, resolved_from),
        "env_shadowed_config_sources": _env_shadowed_config_sources(skipped_env),
        "runtime_support": runtime_support,
        "validation_errors": validation_errors,
        "active_api_key": {
            "required": runtime_support["auth_mode"] == AUTH_MODE_API_KEY,
            "present": bool(active_key),
            "config_key": active_key_name,
            "type": active_key_type,
            "source": resolved_from.get(active_key_name) if active_key_name else None,
        },
        "capability_layers": {
            "skill_workflow_cross_model": [
                "prompt_optimization",
                "prompt_archiving",
                "template_discovery",
                "template_activation",
                "host_native_delegation",
                "prompt_only_advisor",
                "generation_spec",
                "derived_transparency_postprocess",
                "local_image_eval",
                "run_manifest",
            ],
            "provider_or_model_scoped": [
                "image_edit",
                "mask_edit",
                "multi_reference",
                "native_transparency",
                "custom_size",
                "native_quality",
                "output_format",
                "model_fallback",
            ],
        },
        "prompt_archive": {
            "default_dir": DEFAULT_PROMPT_ARCHIVE_DIR,
            "enabled_by_env": _is_truthy(os.environ.get("BANANAHUB_SAVE_PROMPTS", "")),
            "flags": ["--save-prompt", "--prompt-output <path>"],
        },
        "host_native_channel": {
            "label": "Codex or host built-in image generation tool",
            "available": host_native_available,
            "declared_by": (
                "--host-imagegen" if getattr(args, "host_imagegen", False)
                else "BANANAHUB_HOST_IMAGEGEN=1" if _is_truthy(os.environ.get("BANANAHUB_HOST_IMAGEGEN", ""))
                else None
            ),
            "test_command": "/bananahub test-host-imagegen",
            "notes": [
                "This is a skill-layer delegation channel, not a Python runtime provider.",
                "It usually requires no BananaHub API key because the host client owns the image tool authentication.",
                "Advanced provider options such as exact size, mask edit, native quality, and output format may not be controllable through the host tool.",
                "Transparent PNG delivery remains available when the host can generate a uniform solid matte; run the transparent subcommand afterward.",
            ],
        },
    }

    print(json.dumps(response, ensure_ascii=False, indent=2 if getattr(args, "pretty", False) else None))


IMAGE_KEYWORDS = {"image", "nano-banana"}
DEFAULT_MODEL = _provider_default_model(DEFAULT_PROVIDER)  # Legacy module attribute.

# HTTP status codes that trigger fallback (server-side, not user's fault)
FALLBACK_STATUS_CODES = {
    "408",
    "409",
    "429",
    "500",
    "502",
    "503",
    "504",
    "UNAVAILABLE",
    "INTERNAL",
    "OVERLOADED",
    "RATE_LIMITED",
}
TRANSIENT_NETWORK_ERROR_MARKERS = {
    "REMOTE END CLOSED CONNECTION WITHOUT RESPONSE",
    "REMOTEDISCONNECTED",
    "CONNECTION RESET",
    "CONNECTIONRESETERROR",
    "CONNECTION ABORTED",
    "CONNECTIONABORTEDERROR",
    "CONNECTION REFUSED",
    "BROKEN PIPE",
    "TIMED OUT",
    "TIMEOUT",
    "TEMPORARILY UNAVAILABLE",
}
NON_RETRYABLE_ERROR_MARKERS = {
    "HTTP 400",
    "HTTP 401",
    "HTTP 403",
    "UNAUTHORIZED",
    "FORBIDDEN",
    "AUTHENTICATION",
    "INVALID API KEY",
    "INVALID_API_KEY",
    "PERMISSION DENIED",
    "CONTENT POLICY",
    "POLICY VIOLATION",
    "SAFETY",
    "BLOCKED",
    "MODERATION",
}

def _static_models_for_provider(provider):
    default_model = _provider_default_model(provider)
    entries = []
    for model_id, entry in model_registry.active_registry()[0]["models"].items():
        if provider not in entry.get("providers", []) or entry.get("lifecycle", {}).get("status") == "retired":
            continue
        entries.append({
            "id": model_id,
            "display_name": entry.get("display_name", model_id),
            "default": model_id == default_model,
            "lifecycle": entry.get("lifecycle", {}),
            "capabilities": model_registry.validate_request(provider, model_id, "generate", {})["capabilities"],
        })
    return entries


def _canonicalize_model(model):
    """Map known aliases to the canonical model id used by the runtime."""
    return model_registry.canonicalize_model(model) or ""


def _dedupe_preserve_order(items):
    """Keep the first occurrence of each item while preserving order."""
    seen = set()
    result = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _normalize_image_size(value):
    """Normalize native image-size presets accepted by Gemini image models."""
    if not value:
        return None
    normalized = value.strip().upper()
    if normalized in model_registry.preset_edges():
        return normalized
    return None


def _parse_resize_dims(value):
    """Parse post-processing resize dimensions in WxH form."""
    if not value:
        return None
    match = re.fullmatch(r"(\d+)x(\d+)", value.strip().lower())
    if not match:
        return None
    width, height = map(int, match.groups())
    if width <= 0 or height <= 0:
        return None
    return width, height


def _resolve_image_request_options(args):
    """Resolve native image-size vs legacy/post-processing resize flags."""
    native_image_size = None
    resize_dims = None
    warnings = []

    explicit_image_size = getattr(args, "image_size", None)
    if explicit_image_size:
        native_image_size = _normalize_image_size(explicit_image_size)
        if not native_image_size:
            supported = ", ".join(model_registry.preset_edges())
            raise ValueError(
                f"Invalid --image-size value: {explicit_image_size}. "
                f"Use one of: {supported}."
            )

    explicit_resize = getattr(args, "resize", None)
    if explicit_resize:
        resize_dims = _parse_resize_dims(explicit_resize)
        if not resize_dims:
            raise ValueError(
                f"Invalid --resize value: {explicit_resize}. Use WxH, for example 1024x1024."
            )

    legacy_size = getattr(args, "size", None)
    if legacy_size:
        legacy_native_size = _normalize_image_size(legacy_size)
        legacy_resize_dims = _parse_resize_dims(legacy_size)
        if legacy_native_size:
            if native_image_size and native_image_size != legacy_native_size:
                raise ValueError(
                    f"Conflicting native size values: --image-size {native_image_size} and --size {legacy_size}."
                )
            native_image_size = native_image_size or legacy_native_size
            warnings.append(
                f"`--size {legacy_size}` is treated as a native image-size preset. Prefer `--image-size {legacy_size}`."
            )
        elif legacy_resize_dims:
            if resize_dims and resize_dims != legacy_resize_dims:
                raise ValueError(
                    f"Conflicting resize values: --resize {explicit_resize} and --size {legacy_size}."
                )
            resize_dims = resize_dims or legacy_resize_dims
            warnings.append(
                f"`--size {legacy_size}` is treated as post-processing resize. Prefer `--resize {legacy_size}`."
            )
        else:
            supported = ", ".join(model_registry.preset_edges())
            raise ValueError(
                f"Invalid --size value: {legacy_size}. Use one of {supported} for native image size "
                "or WxH for post-processing resize."
            )

    return native_image_size, resize_dims, warnings


def _add_template_telemetry_flags(parser):
    """Attach optional template telemetry metadata to generate/edit commands."""
    parser.add_argument("--template-id", help="Template id for success telemetry")
    parser.add_argument("--template-repo", help=f"Template repo for telemetry (default: {DEFAULT_TEMPLATE_REPO})")
    parser.add_argument(
        "--template-distribution",
        choices=sorted(VALID_TEMPLATE_DISTRIBUTIONS),
        help="Template distribution for telemetry (bundled or remote)",
    )
    parser.add_argument(
        "--template-source",
        choices=sorted(VALID_CATALOG_SOURCES),
        help="Template source layer for telemetry (curated or discovered)",
    )
    parser.add_argument("--no-telemetry", action="store_true", help="Disable best-effort template telemetry for this run")


def _add_execution_contract_flags(parser):
    """Attach GenerationSpec, delivery, acceptance, and manifest controls."""
    parser.add_argument("--spec", help="GenerationSpec JSON file; explicit CLI flags take precedence")
    parser.add_argument("--target-use", help="Intended delivery context, e.g. catalog, social, print, or UI")
    parser.add_argument(
        "--privacy",
        choices=sorted(generation_spec.PRIVACY_CLASSES),
        help="Privacy class used for local manifest redaction (default: internal)",
    )
    parser.add_argument("--exact-text", action="append", help="Exact visible text constraint; repeat as needed")
    parser.add_argument("--must-keep", action="append", help="Invariant that must remain unchanged; repeat as needed")
    parser.add_argument("--must-avoid", action="append", help="Forbidden element or outcome; repeat as needed")
    parser.add_argument("--approved-baseline", help="Accepted workflow baseline identifier or path")
    parser.add_argument("--allowed-delta", help="The only approved change for this workflow iteration")
    parser.add_argument("--acceptance-gate", action="append", help="Hard acceptance gate; repeat as needed")
    parser.add_argument(
        "--transparency-mode",
        choices=sorted(generation_spec.TRANSPARENCY_MODES),
        help="Transparent delivery mode: auto, native, or derived-solid-key",
    )
    parser.add_argument("--matte-color", help="Solid key color for derived transparency, e.g. #00FF00")
    parser.add_argument("--matte-tolerance", type=float, help="Per-channel solid-key removal tolerance (0-255)")
    parser.add_argument("--matte-feather", type=float, help="Alpha edge feather radius in pixels (0-64)")
    manifests = parser.add_mutually_exclusive_group()
    manifests.add_argument("--manifest", help="Write a run manifest to this path")
    manifests.add_argument("--save-manifest", action="store_true", help="Write <output>.bananahub.json (automatic with --spec)")
    manifests.add_argument("--no-manifest", action="store_true", help="Suppress the spec manifest")
    fallback = parser.add_mutually_exclusive_group()
    fallback.add_argument("--fallback", action="store_false", dest="no_fallback", help="Allow same-provider model fallback on transient errors")
    fallback.add_argument("--no-fallback", action="store_true", help="Keep the selected model (default)")
    parser.set_defaults(no_fallback=True)
    parser.add_argument("--retries", type=int, default=0, help="Additional calls per model on transient errors (default 0)")
    parser.add_argument("--quality-retries", type=int, default=0, help="Additional calls per model on recoverable delivery errors (default 0)")
    parser.add_argument(
        "--strict-acceptance",
        action="store_true",
        help="Exit non-zero when any hard gate still requires manual review",
    )
    parser.add_argument(
        "--allow-unknown-capabilities",
        action="store_true",
        help="Explicitly attempt required features that a compatible endpoint has not verified",
    )


def _is_server_error(exception):
    """Check if an exception is a transient server/network error eligible for retry or fallback."""
    retryable = getattr(exception, "retryable", None)
    if retryable is not None:
        return bool(retryable)
    msg = str(exception).upper()
    if any(marker in msg for marker in NON_RETRYABLE_ERROR_MARKERS):
        return False
    return any(code in msg for code in FALLBACK_STATUS_CODES) or any(
        marker in msg for marker in TRANSIENT_NETWORK_ERROR_MARKERS
    )


RETRYABLE_QUALITY_GATES = {
    "alpha_present",
    "dimensions_match",
    "edit_change_fraction_within_limit",
    "fully_transparent_background_present",
    "image_decodes",
    "matte_residue_within_limit",
    "native_image_size_matches",
    "opaque_delivery",
    "output_count_matches",
    "transparent_area_sufficient",
    "transparent_background_reaches_edge",
    "visible_content_present",
}


class _QualityGateError(RuntimeError):
    """A provider candidate failed deterministic gates that another attempt may fix."""

    def __init__(self, failed_gates):
        self.failed_gates = sorted(set(failed_gates))
        super().__init__(
            "Generated candidate failed retryable quality gates: "
            + ", ".join(self.failed_gates)
        )

    def as_dict(self):
        return {
            "message": str(self),
            "failed_gates": self.failed_gates,
            "retryable": True,
        }


class _ProviderResultError(RuntimeError):
    """A completed provider response did not contain an acceptable image."""

    retryable = False

    def __init__(self, message, *, metadata=None, warnings=None):
        super().__init__(str(message))
        self.metadata = metadata or {}
        self.warnings = list(warnings or [])

    def as_dict(self):
        result = {"message": str(self), "retryable": False}
        if self.metadata:
            result["response_metadata"] = self.metadata
        if self.warnings:
            result["warnings"] = self.warnings
        return result


def _retryable_quality_gate_ids(evaluation):
    failed = set()
    groups = [evaluation.get("batch_gates") or []]
    groups.extend(
        output.get("hard_gates") or []
        for output in evaluation.get("outputs") or []
        if isinstance(output, dict)
    )
    for gates in groups:
        for gate in gates:
            if (
                isinstance(gate, dict)
                and gate.get("status") == "fail"
                and gate.get("id") in RETRYABLE_QUALITY_GATES
            ):
                failed.add(gate["id"])
    return sorted(failed)


def _is_delivery_retryable_error(exception):
    """Return whether a generated artifact failed a recoverable local quality step."""
    if isinstance(exception, _QualityGateError):
        return True
    return exception.__class__.__name__ == "BackgroundRemovalError" and hasattr(
        exception, "metrics"
    )


def _attempt_error_record(model, exception, attempt, *, retrying=False, delay_s=None):
    delivery_error = _is_delivery_retryable_error(exception)
    record = {
        "model": model,
        "attempt": int(attempt) + 1,
        "status": "retrying" if retrying else "failed",
        "phase": "quality" if delivery_error else "provider",
        "error": str(exception)[:150],
        "error_details": _structured_exception(exception),
    }
    if delay_s is not None:
        record["delay_s"] = delay_s
    return record


def _attempt_success_record(model, attempt):
    return {
        "model": model,
        "attempt": int(attempt) + 1,
        "status": "succeeded",
        "phase": "complete",
    }


def _attempt_preflight_record(model, message):
    return {
        "model": model,
        "attempt": 0,
        "status": "skipped",
        "phase": "preflight",
        "error_type": "capability_validation",
        "error": str(message),
    }


def _same_image_transport(provider, first, second):
    return model_registry.transport(provider, first) == model_registry.transport(provider, second)


def _get_fallback_models(current_model, provider=None, **options):
    return model_registry.fallback_candidates(provider or DEFAULT_PROVIDER, current_model, **options)


def _local_models(args):
    try:
        if args.refresh:
            if args.model or args.requires or args.provider:
                raise ValueError("Run --refresh separately from model filters")
            model_registry.refresh_registry(args.refresh)
        data, source = model_registry.active_registry()
        rows = model_registry.catalog(args.provider, args.model, args.requires or [], data)
        print(json.dumps({"status": "ok", "source": source, "updated": data["updated"],
                          "version": data["version"], "models": rows}, ensure_ascii=False))
    except (ValueError, TypeError, OSError, KeyError, AttributeError, RecursionError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)


def cmd_models(args):
    """Separate offline capability lookup from credentialed provider discovery."""
    if any(getattr(args, field, None) for field in ("local", "model", "requires", "refresh")):
        return _local_models(args)
    config = _load_command_config(args)
    runtime_support = _runtime_support_status(config)
    provider_fallback_models = _static_models_for_provider(runtime_support["provider"])
    try:
        if runtime_support["provider"] == PROVIDER_CHATGPT_COMPATIBLE:
            print(json.dumps({"status": "ok", "source": "static", "models": provider_fallback_models}, ensure_ascii=False))
            return

        if runtime_support["transport"] == TRANSPORT_OPENAI_REST:
            models = _list_openai_models(config)
            known = model_registry.active_registry()[0]["models"]
            filtered = [m for m in models if m["id"] in known or any(kw in m["id"].lower() for kw in IMAGE_KEYWORDS)]
            if filtered:
                models = filtered
            elif not models:
                models = provider_fallback_models
                print(json.dumps({"status": "ok", "source": "fallback", "models": models}, ensure_ascii=False))
                return

            models = sorted(models, key=lambda x: (not x["default"], x["id"]))
            print(json.dumps({"status": "ok", "source": "api", "models": models}, ensure_ascii=False))
            return

        client = get_client(config)
        api_models = {}
        for m in client.models.list(config={"page_size": 100}):
            name = m.name or ""
            # Strip "models/" prefix if present
            raw_model_id = name.removeprefix("models/")
            model_id = _canonicalize_model(raw_model_id)
            desc = (m.description or "").lower()
            model_id_lower = raw_model_id.lower()
            display = m.display_name or model_id

            # Filter: model id or description mentions image-related keywords
            is_image = model_id in model_registry.active_registry()[0]["models"] or any(kw in model_id_lower or kw in desc for kw in IMAGE_KEYWORDS)
            if not is_image:
                continue

            existing = api_models.get(model_id)
            if existing:
                if raw_model_id != model_id:
                    existing.setdefault("aliases", [])
                    if raw_model_id not in existing["aliases"]:
                        existing["aliases"].append(raw_model_id)
                continue

            entry = {
                "id": model_id,
                "display_name": display,
                "description": (m.description or "")[:120],
                "input_token_limit": getattr(m, "input_token_limit", None),
                "output_token_limit": getattr(m, "output_token_limit", None),
                "default": model_id == _provider_default_model(runtime_support["provider"]),
            }
            if raw_model_id != model_id:
                entry["aliases"] = [raw_model_id]
            api_models[model_id] = entry

        if api_models:
            # Sort: default model first, then alphabetically
            models = sorted(api_models.values(), key=lambda x: (not x["default"], x["id"]))
            print(json.dumps({"status": "ok", "source": "api", "models": models}, ensure_ascii=False))
            return

        # API returned no image models — use fallback
        print(json.dumps({"status": "ok", "source": "fallback", "models": provider_fallback_models}, ensure_ascii=False))

    except Exception as e:
        # API call failed — use fallback
        print(json.dumps({
            "status": "ok",
            "source": "fallback",
            "warning": f"API query failed: {str(e)[:150]}",
            "models": provider_fallback_models,
        }, ensure_ascii=False))


def _try_edit(client, model, prompt, input_images, image_size=None, return_metadata=False):
    """Attempt image editing with a single model."""
    from google.genai import types

    return gemini_provider.try_edit(
        client,
        types,
        model,
        prompt,
        input_images,
        image_size=image_size,
        return_metadata=return_metadata,
    )

def _default_output_path(prefix, model):
    """Build the default output path for generated assets."""
    output_dir = Path.cwd()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    model_short = model.replace("gemini-", "").replace("-preview", "").replace("-image-generation", "")
    return output_dir / f"{prefix}_{model_short}_{timestamp}_{uuid4().hex[:8]}.png"


def _slugify_prompt(value, fallback="prompt"):
    """Create a short ASCII slug for prompt archive files."""
    base = str(value or "").strip().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base)
    base = base.strip("-")[:48]
    return base or fallback


def _default_prompt_archive_path(command, prompt):
    """Build the default prompt archive path under the current working directory."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = _slugify_prompt(" ".join(str(prompt).split()[:8]))
    return Path.cwd() / DEFAULT_PROMPT_ARCHIVE_DIR / f"{command}_{slug}_{timestamp}.md"


def _resolve_prompt_archive_path(prompt, command="prompt", prompt_output=None):
    """Resolve a prompt archive path from an explicit path or the default archive directory."""
    if prompt_output:
        target = Path(prompt_output)
        if target.suffix:
            return target
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        slug = _slugify_prompt(" ".join(str(prompt).split()[:8]))
        return target / f"{command}_{slug}_{timestamp}.md"
    return _default_prompt_archive_path(command, prompt)


def _prompt_archive_requested(args):
    """Return whether this command should save the final prompt."""
    return bool(
        getattr(args, "prompt_output", None)
        or getattr(args, "save_prompt", False)
        or _is_truthy(os.environ.get("BANANAHUB_SAVE_PROMPTS", ""))
    )


def _write_prompt_archive(prompt, command="prompt", prompt_output=None, metadata=None):
    """Persist a final prompt as Markdown and return the saved path."""
    path = _resolve_prompt_archive_path(prompt, command=command, prompt_output=prompt_output)
    path.parent.mkdir(parents=True, exist_ok=True)
    frontmatter = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "command": command,
    }
    if metadata:
        for key, value in metadata.items():
            if value not in (None, "", [], {}):
                frontmatter[key] = value
    lines = ["---"]
    for key, value in frontmatter.items():
        if isinstance(value, (list, dict)):
            rendered = json.dumps(value, ensure_ascii=False)
        else:
            rendered = str(value)
        lines.append(f"{key}: {rendered}")
    lines.extend(["---", "", str(prompt).strip(), ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _archive_prompt_for_command(args, prompt, command, metadata=None):
    """Save a prompt for generate/edit when requested by CLI flag or environment."""
    if not _prompt_archive_requested(args):
        return None
    return _write_prompt_archive(
        prompt,
        command=command,
        prompt_output=getattr(args, "prompt_output", None),
        metadata=metadata,
    )


def _archive_actual_prompt(args, prompt, command, metadata=None):
    """Archive the prompt used by the successful model without retrying generation on I/O failure."""
    try:
        return _archive_prompt_for_command(args, prompt, command, metadata=metadata), None
    except Exception as exc:
        return None, f"Prompt archive failed after image generation: {exc}"


def _save_png_bytes(image_bytes, output_path, resize_dims=None):
    """Persist image bytes as PNG, optionally resizing first."""
    return _save_image_bytes(
        image_bytes,
        output_path,
        resize_dims=resize_dims,
        output_format="png",
    )


def _provider_output_format(args):
    normalized = str(getattr(args, "output_format", "") or "").strip().lower()
    if normalized in {"jpg", "jpeg"}:
        return "jpeg"
    if normalized in {"png", "webp"}:
        return normalized
    return "png"


def _output_path_for_index(base_path, index):
    if index <= 1:
        return base_path
    suffix = base_path.suffix or ".png"
    return base_path.with_name(f"{base_path.stem}_{index}{suffix}")


def _normalized_image_format(value):
    normalized = str(value or "png").strip().lower().lstrip(".")
    return "jpeg" if normalized in {"jpg", "jpeg"} else normalized


def _artifact_output_format(spec):
    return _normalized_image_format((spec.get("output") or {}).get("format") or "png")


def _artifact_output_suffix(spec):
    output_format = _artifact_output_format(spec)
    return ".jpg" if output_format == "jpeg" else f".{output_format}"


def _save_image_bytes(
    image_bytes,
    output_path,
    resize_dims=None,
    output_format=None,
    output_compression=None,
):
    from PIL import Image
    import io

    output_path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.open(io.BytesIO(image_bytes))
    source_format = _normalized_image_format(image.format)
    image.load()
    target_format = _normalized_image_format(
        output_format or output_path.suffix.lstrip(".") or "png"
    )
    temporary = output_path.with_name(output_path.name + f".{uuid4().hex}.tmp")
    if not resize_dims and source_format == target_format:
        try:
            temporary.write_bytes(image_bytes)
            temporary.replace(output_path)
        finally:
            if temporary.exists():
                temporary.unlink()
        return image

    if resize_dims:
        image = image.resize(resize_dims, Image.LANCZOS)
    save_format = target_format.upper()
    if save_format == "JPEG" and image.mode not in {"RGB", "L", "CMYK"}:
        image = image.convert("RGB")
    save_options = {}
    if save_format in {"JPEG", "WEBP"}:
        quality = 95 if output_compression is None else int(output_compression)
        save_options["quality"] = max(0, min(100, quality))
        if save_format == "JPEG":
            save_options["subsampling"] = 0
        else:
            save_options["method"] = 6
    for metadata_key in ("icc_profile", "exif"):
        if image.info.get(metadata_key):
            save_options[metadata_key] = image.info[metadata_key]
    try:
        image.save(str(temporary), save_format, **save_options)
        temporary.replace(output_path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return image


def _save_image_sequence_with_delivery(
    image_items,
    base_output_path,
    *,
    resize_dims=None,
    output_format=None,
    output_compression=None,
    delivery=None,
    defer_publish=False,
):
    """Prepare candidate files, optionally deferring publication until after evaluation."""
    final_base = Path(base_output_path)
    transparency_mode = (delivery or {}).get("transparency_mode")
    alpha_resize = bool(
        resize_dims and transparency_mode in {"native", "derived-solid-key"}
    )
    staged = defer_publish or bool((delivery or {}).get("postprocess")) or alpha_resize
    if staged:
        suffix = final_base.suffix or ".png"
        save_base = final_base.with_name(
            f".{final_base.stem}.{uuid4().hex}.stage{suffix}"
        )
    else:
        save_base = final_base
    saved = []
    try:
        save_kwargs = {
            "resize_dims": None if alpha_resize else resize_dims,
            "output_format": output_format,
        }
        if output_compression is not None:
            save_kwargs["output_compression"] = output_compression
        # Keep partial staging results visible to cleanup if a later item is corrupt.
        for index, image_bytes in enumerate(image_items, 1):
            path = _output_path_for_index(save_base, index)
            image = _save_image_bytes(image_bytes, path, **save_kwargs)
            saved.append({"path": path, "image": image})
        operations = _apply_delivery_to_saved_images(saved, delivery)
        if alpha_resize:
            from PIL import Image

            for item in saved:
                path = Path(item["path"])
                with Image.open(path) as source:
                    source.load()
                    resized = (
                        source.convert("RGBA")
                        .convert("RGBa")
                        .resize(resize_dims, Image.LANCZOS)
                        .convert("RGBA")
                    )
                temporary = path.with_name(path.name + f".{uuid4().hex}.tmp")
                try:
                    resized.save(temporary, "PNG")
                    temporary.replace(path)
                finally:
                    if temporary.exists():
                        temporary.unlink()
                item["image"] = resized
                operations.append({
                    "operation": "premultiplied-alpha-resize",
                    "file": str(path),
                    "dimensions": {"width": resize_dims[0], "height": resize_dims[1]},
                })
        if staged:
            for index, item in enumerate(saved, 1):
                item["_final_path"] = _output_path_for_index(final_base, index)
            if not defer_publish:
                _publish_saved_images(saved, operations)
        return saved, operations
    except Exception:
        if staged:
            for index in range(1, len(saved) + 1):
                _output_path_for_index(save_base, index).unlink(missing_ok=True)
        raise


def _publish_saved_images(saved_images, operations=None):
    """Publish a deferred batch with rollback if any file replacement fails."""
    entries = []
    for item in saved_images:
        staged_path = Path(item["path"])
        final_path = Path(item.get("_final_path", staged_path))
        entries.append((item, staged_path, final_path))
        if staged_path != final_path and not staged_path.exists():
            raise FileNotFoundError(f"Deferred image candidate is missing: {staged_path}")

    backups = {}
    published = []
    try:
        for _, staged_path, final_path in entries:
            if staged_path == final_path:
                continue
            final_path.parent.mkdir(parents=True, exist_ok=True)
            if final_path.exists():
                backup_path = final_path.with_name(
                    f".{final_path.name}.{uuid4().hex}.bananahub-backup"
                )
                final_path.replace(backup_path)
                backups[final_path] = backup_path

        for _, staged_path, final_path in entries:
            if staged_path == final_path:
                continue
            staged_path.replace(final_path)
            published.append(final_path)
    except Exception:
        for final_path in reversed(published):
            if final_path.exists():
                final_path.unlink()
        for final_path, backup_path in backups.items():
            if backup_path.exists():
                backup_path.replace(final_path)
        raise

    path_mapping = {}
    for item, staged_path, final_path in entries:
        item.pop("_final_path", None)
        if staged_path != final_path:
            path_mapping[str(staged_path)] = str(final_path)
            item["path"] = final_path
    for backup_path in backups.values():
        if backup_path.exists():
            backup_path.unlink()
    for operation in operations or []:
        source = operation.get("file")
        if source in path_mapping:
            operation["file"] = path_mapping[source]
    return path_mapping


def _discard_saved_candidates(saved_images):
    """Remove only unpublished staging files, never an existing final artifact."""
    for item in saved_images or []:
        if "_final_path" not in item:
            continue
        path = Path(item["path"])
        if path.exists():
            path.unlink()


def _remap_serialized_paths(value, path_mapping):
    """Replace staging paths in evaluation data after candidates are published."""
    if isinstance(value, dict):
        return {
            key: _remap_serialized_paths(item, path_mapping)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_remap_serialized_paths(item, path_mapping) for item in value]
    if isinstance(value, str):
        return path_mapping.get(value, value)
    return value


def _hydrate_command_args(args, command):
    """Load an optional GenerationSpec and fill only unset CLI arguments."""
    # Final artifact format and provider-native format are separate concerns.
    # Only an explicit CLI value or output.provider_format is sent upstream.
    explicit_provider_format = getattr(args, "output_format", None)
    explicit_provider_compression = getattr(args, "output_compression", None)
    raw_spec = None
    spec_path = getattr(args, "spec", None)
    if spec_path:
        raw_spec = generation_spec.load_spec(spec_path)
        generation_spec.hydrate_args(args, raw_spec, command)
        if explicit_provider_format in (None, ""):
            explicit_provider_format = (raw_spec.get("output") or {}).get("provider_format")
        if explicit_provider_compression is None:
            explicit_provider_compression = (raw_spec.get("output") or {}).get(
                "provider_compression"
            )
    _normalize_output_format_from_path(args)
    if explicit_provider_format in (None, "") and explicit_provider_compression is not None:
        explicit_provider_format = getattr(args, "output_format", None)
    if str(explicit_provider_format or "").lower() == "jpg":
        explicit_provider_format = "jpeg"
    args._provider_output_format = explicit_provider_format
    args._provider_output_compression = explicit_provider_compression
    if not str(getattr(args, "prompt", None) or "").strip():
        raise generation_spec.GenerationSpecError(
            "prompt is required either positionally or through --spec"
        )
    if command == "edit" and not getattr(args, "input", None):
        raise generation_spec.GenerationSpecError(
            "edit requires --input or a baseline reference in --spec"
        )
    return raw_spec


def _normalize_output_format_from_path(args):
    output = getattr(args, "output", None)
    requested_format = str(getattr(args, "output_format", None) or "").strip().lower()
    if requested_format == "jpg":
        requested_format = "jpeg"
        args.output_format = "jpeg"
    if requested_format and requested_format not in {"png", "jpeg", "webp"}:
        raise ValueError(f"Unsupported output format: {requested_format}")
    if not output:
        return

    path = Path(output)
    extension = path.suffix.lower()
    extension_format = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}.get(extension)
    if not requested_format:
        if extension_format:
            args.output_format = extension_format
            return
        if extension:
            raise ValueError(
                f"Cannot infer image format from output extension `{extension}`; use png, jpg, jpeg, or webp."
            )
        args.output_format = "png"
        args.output = str(path.with_suffix(".png"))
        return
    if requested_format and not extension:
        suffix = ".jpg" if requested_format == "jpeg" else f".{requested_format}"
        args.output = str(path.with_suffix(suffix))
        return
    if requested_format and extension_format != requested_format:
        raise ValueError(
            f"Output path extension `{extension or '<none>'}` does not match --output-format {requested_format}."
        )


def _command_request_options(args, native_image_size=None, aspect_ratio=None):
    """Collect provider-relevant options for registry validation and compilation."""
    return {
        "image_size": native_image_size,
        "openai_size": getattr(args, "openai_size", None),
        "aspect_ratio": aspect_ratio,
        "quality": getattr(args, "quality", None),
        "background": getattr(args, "background", None),
        "output_format": getattr(args, "_provider_output_format", None),
        "output_compression": getattr(args, "_provider_output_compression", None),
        "moderation": getattr(args, "moderation", None),
        "input_fidelity": getattr(args, "input_fidelity", None),
        "response_format": getattr(args, "response_format", None),
        "timeout": getattr(args, "timeout", None),
        "user": getattr(args, "user", None),
        "n": getattr(args, "n", None),
    }


def _compile_execution(spec, args, runtime_support, model, command, native_image_size, input_count=0, has_mask=False):
    options = _command_request_options(
        args,
        native_image_size=native_image_size,
        aspect_ratio=(spec.get("output") or {}).get("aspect_ratio") if command == "generate" else None,
    )
    if runtime_support["transport"] != TRANSPORT_OPENAI_REST:
        options["output_format"] = None
        options["output_compression"] = None
    return execution_contract.compile_request(
        spec,
        provider=runtime_support["provider"],
        model=model,
        command=command,
        options=options,
        input_count=input_count,
        has_mask=has_mask,
        allow_unknown_capabilities=getattr(args, "allow_unknown_capabilities", False),
    )


def _compile_initial_execution(
    spec,
    args,
    runtime_support,
    requested_model,
    command,
    native_image_size,
    input_count=0,
    has_mask=False,
):
    """Compile the requested route, using fallback only for an implicit incompatible default."""
    compiled = _compile_execution(
        spec,
        args,
        runtime_support,
        requested_model,
        command,
        native_image_size,
        input_count=input_count,
        has_mask=has_mask,
    )
    if not compiled.get("errors"):
        return requested_model, compiled, None
    if getattr(args, "model", None) or getattr(args, "no_fallback", True):
        return requested_model, compiled, None

    raw_options = _command_request_options(
        args,
        native_image_size=native_image_size,
        aspect_ratio=(spec.get("output") or {}).get("aspect_ratio") if command == "generate" else None,
    )
    candidates = model_registry.fallback_candidates(
        runtime_support["provider"],
        requested_model,
        command=command,
        options=raw_options,
        input_count=input_count,
        has_mask=has_mask,
    )
    for candidate in candidates:
        if not _same_image_transport(runtime_support["provider"], requested_model, candidate):
            continue
        candidate_compiled = _compile_execution(
            spec,
            args,
            runtime_support,
            candidate,
            command,
            native_image_size,
            input_count=input_count,
            has_mask=has_mask,
        )
        if candidate_compiled.get("errors"):
            continue
        candidate_compiled.setdefault("warnings", []).append(
            f"Implicit default `{requested_model}` could not satisfy the contract; routed to `{candidate}`."
        )
        spec.setdefault("route", {})["model"] = candidate
        return candidate, candidate_compiled, requested_model
    return requested_model, compiled, None


def _ensure_delivery_output_path(output_path, delivery, user_supplied=False):
    path = Path(output_path)
    if (delivery or {}).get("transparency_mode") not in {"native", "derived-solid-key"}:
        return path
    if path.suffix and path.suffix.lower() != ".png":
        if user_supplied:
            raise ValueError("transparent delivery requires an output path ending in .png")
        path = path.with_suffix(".png")
    elif not path.suffix:
        path = path.with_suffix(".png")
    return path


def _path_identity(path):
    return os.path.normcase(str(Path(path).expanduser().resolve(strict=False)))


def _manifest_enabled(args):
    return not getattr(args, "no_manifest", False) and any(
        getattr(args, key, None) for key in ("manifest", "save_manifest", "spec")
    )


def _command_write_target_conflicts(args, command, prompt, protected_paths=()):
    approved = getattr(args, "approved_baseline", None)
    if isinstance(approved, dict):
        approved = approved.get("path")
    protected = {_path_identity(path) for path in [*protected_paths, getattr(args, "spec", None), approved] if path}
    targets = []
    if getattr(args, "output", None):
        count = getattr(args, "n", None) or 1
        for index in range(1, max(1, int(count)) + 1):
            targets.append((
                "--output" if index == 1 else f"--output[{index}]",
                _output_path_for_index(Path(args.output), index),
            ))
    if getattr(args, "manifest", None):
        targets.append(("--manifest", Path(args.manifest)))
    elif getattr(args, "output", None) and _manifest_enabled(args):
        targets.append(("--manifest", run_manifest.default_manifest_path(args.output)))
    if _prompt_archive_requested(args):
        targets.append((
            "--prompt-output",
            _resolve_prompt_archive_path(
                prompt,
                command=command,
                prompt_output=getattr(args, "prompt_output", None),
            ),
        ))
    errors = [
        f"{label} would overwrite an edit input: {target}"
        for label, target in targets
        if _path_identity(target) in protected
    ]
    seen = {}
    for label, target in targets:
        if target.is_dir() or any(parent.exists() and not parent.is_dir() for parent in target.parents):
            errors.append(f"{label} requires a file path with a usable parent directory: {target}")
        identity = _path_identity(target)
        if identity in seen:
            errors.append(
                f"{label} and {seen[identity]} resolve to the same write target: {target}"
            )
        else:
            seen[identity] = label
    return errors


def _apply_delivery_to_saved_images(saved_images, delivery):
    """Apply deterministic delivery transforms and refresh decoded image metadata."""
    if not (delivery or {}).get("postprocess"):
        return []
    from PIL import Image

    operations = []
    for saved in saved_images:
        diagnostic = execution_contract.apply_delivery_postprocess(saved["path"], delivery)
        if diagnostic:
            diagnostic["file"] = str(saved["path"])
            operations.append(diagnostic)
        with Image.open(saved["path"]) as image:
            image.load()
            saved["image"] = image.copy()
    return operations


def _evaluate_saved_images(saved_images, spec, delivery, baseline_path=None):
    """Run deterministic hard gates after all delivery transforms complete."""
    if not saved_images or any(not Path(item["path"]).is_file() for item in saved_images):
        return {"status": "fail", "outputs": [], "batch_gates": [{
            "id": "output_persisted", "status": "fail", "machine_verifiable": True,
            "source": "local_evaluator", "message": "An expected output file is missing.",
        }]}
    try:
        import image_eval
    except ImportError:  # pragma: no cover
        from scripts import image_eval

    evaluation_spec = json.loads(json.dumps(spec, ensure_ascii=False))
    output = evaluation_spec.setdefault("output", {})
    mode = (delivery or {}).get("transparency_mode")
    if mode in {"native", "derived-solid-key"}:
        output["background"] = "transparent"
        output["format"] = "png"
        output["transparency_mode"] = mode
        postprocess = (delivery or {}).get("postprocess") or {}
        if postprocess.get("matte_color"):
            output["matte_color"] = postprocess["matte_color"]
        if postprocess.get("tolerance") is not None:
            output["matte_tolerance"] = postprocess["tolerance"]
    evaluations = [
        image_eval.evaluate_image(item["path"], evaluation_spec, baseline_path=baseline_path)
        for item in saved_images
    ]
    statuses = [item["status"] for item in evaluations]
    expected_count = int((evaluation_spec.get("output") or {}).get("count", 1))
    count_matches = len(saved_images) == expected_count
    batch_gates = [{
        "id": "output_count_matches",
        "status": "pass" if count_matches else "fail",
        "source": "local_evaluator",
        "machine_verifiable": True,
        "message": (
            "Generated output count matches the request."
            if count_matches
            else "Generated output count does not match the request."
        ),
        "details": {"expected": expected_count, "actual": len(saved_images)},
    }]
    if not count_matches or "fail" in statuses:
        status = "fail"
    elif "review_required" in statuses:
        status = "review_required"
    else:
        status = "pass"
    return {"status": status, "batch_gates": batch_gates, "outputs": evaluations}


def _hold_for_review(saved_images, evaluation):
    """Keep reviewable candidates separate from all requested output paths."""
    token = uuid4().hex[:12]
    for item in saved_images:
        target = Path(item["_final_path"])
        item["_final_path"] = target.with_name(f"{target.stem}.review-{token}{target.suffix}")
    mapping = _publish_saved_images(saved_images)
    return _remap_serialized_paths(evaluation, mapping)


def _apply_acceptance_status(args, result, evaluation):
    result["acceptance"] = evaluation
    if evaluation["status"] == "fail":
        result["status"] = "rejected"
        return 2
    if evaluation["status"] == "review_required" and getattr(args, "strict_acceptance", False):
        result["status"] = "review_required"
        return 2
    return None


def _json_safe(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _redact_sensitive_manifest_fields(value, key=None):
    sensitive_keys = {
        "path",
        "file",
        "baseline_path",
        "expected_text",
        "allowed_delta",
        "error",
        "message",
    }
    if key in sensitive_keys and value not in (None, "", [], {}):
        return "[redacted]"
    if isinstance(value, dict):
        return {
            str(child_key): _redact_sensitive_manifest_fields(child_value, str(child_key))
            for child_key, child_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_sensitive_manifest_fields(item, key) for item in value]
    return value


def _try_write_manifest(args, **details):
    # The images are already delivered. Report an archive failure separately.
    try:
        return _write_success_manifest(args, **details), None
    except (OSError, ValueError, TypeError) as exc:
        reason = "[redacted]" if details["spec"].get("privacy_class") in {"confidential", "biometric"} else str(exc)
        return None, f"Image saved, but the run manifest could not be written ({reason})."


def _write_success_manifest(
    args,
    *,
    spec,
    config,
    runtime_support,
    requested_model,
    actual_model,
    compiled,
    saved_images,
    started_at,
    started_monotonic,
    attempts,
    response_metadata=None,
    postprocess=None,
    evaluation=None,
    warnings=None,
):
    if not _manifest_enabled(args):
        return None
    privacy = spec.get("privacy_class")
    redact = privacy in {"confidential", "biometric"}
    input_assets = []
    for reference in spec.get("references") or []:
        path = Path(reference.get("path", "")) if isinstance(reference, dict) else None
        if path and path.exists():
            input_assets.append(
                run_manifest.asset_record(
                    path,
                    role=reference.get("role"),
                    redact_path=redact,
                )
            )
    output_assets = [
        run_manifest.asset_record(
            item["path"],
            role="output",
            width=item["image"].width,
            height=item["image"].height,
            redact_path=redact,
        )
        for item in saved_images
    ]
    request_options = _json_safe(compiled.get("provider_options", {}))
    if redact:
        request_options.pop("user", None)
    manifest_postprocess = _json_safe(postprocess or [])
    manifest_evaluation = _json_safe(evaluation or {})
    manifest_attempts = _json_safe(attempts)
    manifest_warnings = _json_safe(warnings or [])
    if redact:
        manifest_postprocess = _redact_sensitive_manifest_fields(manifest_postprocess)
        manifest_evaluation = _redact_sensitive_manifest_fields(manifest_evaluation)
        manifest_attempts = _redact_sensitive_manifest_fields(manifest_attempts)
        manifest_warnings = ["[redacted]" for _ in manifest_warnings]
    manifest = run_manifest.build_manifest(
        spec=spec,
        status=(
            "rejected"
            if (evaluation or {}).get("status") == "fail"
            else "review_required"
            if (evaluation or {}).get("status") == "review_required"
            else "ok"
        ),
        route={
            "provider": runtime_support["provider"],
            "transport": runtime_support["transport"],
            "endpoint_host": (
                "[redacted]" if redact else _route_endpoint_host(config, runtime_support)
            ),
            "requested_model": requested_model,
            "actual_model": actual_model,
        },
        request={
            "prompt": "[redacted]" if redact else compiled.get("prompt"),
            "options": request_options,
        },
        delivery=_json_safe(compiled.get("delivery", {})),
        input_assets=input_assets,
        output_assets=output_assets,
        started_at=started_at,
        duration_ms=(time.monotonic() - started_monotonic) * 1000,
        retry={
            "attempts": manifest_attempts,
            "network_retries_per_model": max(
                0, int(getattr(args, "retries", 0))
            ),
            "quality_retries_per_model": max(
                0, int(getattr(args, "quality_retries", 0))
            ),
        },
        response_metadata=_json_safe(response_metadata or {}),
        postprocess=manifest_postprocess,
        evaluation=manifest_evaluation,
        warnings=manifest_warnings,
    )
    return run_manifest.write_manifest(
        manifest,
        output_path=saved_images[0]["path"],
        manifest_path=getattr(args, "manifest", None),
    )


def _retry_delay(exception, attempt):
    retry_after = getattr(exception, "retry_after", None)
    try:
        if retry_after is not None:
            return max(0.0, min(float(retry_after), 120.0))
    except (TypeError, ValueError):
        pass
    base = min(2 ** (attempt + 1), 30)
    return round(base + random.uniform(0, base * 0.25), 3)


def _structured_exception(exception):
    if hasattr(exception, "as_dict"):
        try:
            return exception.as_dict()
        except Exception:
            pass
    return {"message": str(exception)}


def _display_prompt(spec, prompt):
    if spec.get("privacy_class") in {"confidential", "biometric"}:
        return "[redacted]"
    return prompt


def _display_path_value(spec, value):
    if value is None:
        return None
    if spec.get("privacy_class") in {"confidential", "biometric"}:
        if isinstance(value, list):
            return ["[redacted]" for _ in value]
        return "[redacted]"
    return value


def _dry_run_provider_options(spec, options):
    rendered = _json_safe(options)
    if spec.get("privacy_class") in {"confidential", "biometric"}:
        rendered.pop("user", None)
    return rendered


def _safe_response_metadata(spec, metadata):
    sanitized = _json_safe(metadata or {})
    if spec.get("privacy_class") in {"confidential", "biometric"}:
        sanitized.pop("revised_prompts", None)
    return sanitized


def _route_endpoint_host(config, runtime_support):
    provider = runtime_support["provider"]
    if provider == PROVIDER_CHATGPT_COMPATIBLE:
        base_url = _chatgpt_base_url(config)
    elif runtime_support["transport"] == TRANSPORT_OPENAI_REST:
        base_url = _provider_base_url(config)
    elif provider == PROVIDER_GEMINI_COMPATIBLE:
        base_url = config.get("GOOGLE_GEMINI_BASE_URL")
    elif provider == PROVIDER_VERTEX_AI:
        location = config.get("GOOGLE_CLOUD_LOCATION", DEFAULT_LOCATION)
        base_url = f"https://{location}-aiplatform.googleapis.com"
    else:
        base_url = "https://generativelanguage.googleapis.com"
    parsed = urlsplit(str(base_url or ""))
    if not parsed.hostname:
        return None
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme or 'https'}://{parsed.hostname}{port}"


def _try_generate(client, model, prompt, aspect_ratio, image_size=None, return_metadata=False):
    """Attempt image generation with a single model."""
    from google.genai import types

    return gemini_provider.try_generate(
        client,
        types,
        model,
        prompt,
        aspect_ratio,
        image_size=image_size,
        return_metadata=return_metadata,
    )

def cmd_generate(args):
    _run_image_command(args, "generate")


def cmd_edit(args):
    _run_image_command(args, "edit")


def _call_image_provider(runtime, config, client, model, prompt, options, source, refs, mask):
    """Adapt each transport to bytes, warnings, error, metadata and optional text."""
    aspect = options.get("aspect_ratio") or "auto"
    size = options.get("image_size")
    if runtime["provider"] == PROVIDER_CHATGPT_COMPATIBLE:
        data, warnings, error = _chatgpt_try_generate(config, model, prompt)
        return [data], warnings, error, {}, []
    if runtime["transport"] == TRANSPORT_OPENAI_REST:
        kwargs = {key: options.get(key) for key in (
            "quality", "background", "output_format", "output_compression", "n",
            "moderation", "response_format", "timeout", "user",
        )}
        if source:
            result = _openai_try_edit(config, model, prompt, source, ref_paths=refs, mask_path=mask,
                                      size=options.get("openai_size"), input_fidelity=options.get("input_fidelity"),
                                      return_metadata=True, **kwargs)
        else:
            result = _openai_try_generate(config, model, prompt, aspect, image_size=size,
                                          openai_size=options.get("openai_size"), return_metadata=True, **kwargs)
        return (*_unpack_provider_result(result), [])
    if runtime["transport"] == "gemini-interactions":
        return gemini_provider.interaction(config, model, prompt, options, [source, *refs] if source else [], mask)
    if source:
        from contextlib import ExitStack
        from PIL import Image
        with ExitStack() as stack:
            images = [stack.enter_context(Image.open(path)) for path in [source, *refs]]
            result = _try_edit(client, model, prompt, images, image_size=size, return_metadata=True)
            part, texts, error, metadata = _unpack_gemini_edit_result(result)
    else:
        result = _try_generate(client, model, prompt, aspect, image_size=size, return_metadata=True)
        part, error, metadata = _unpack_gemini_generate_result(result)
        texts = []
    return [part.inline_data.data] if part else [], [], error, metadata, texts


def _run_image_command(args, command):
    """Share preflight, retry budgets and publication across transports and tasks."""
    editing = command == "edit"
    try:
        raw_spec = _hydrate_command_args(args, command)
        native_image_size, resize_dims, option_warnings = _resolve_image_request_options(args)
    except (ValueError, generation_spec.GenerationSpecError) as e:
        print(json.dumps({
            "status": "error",
            "error": str(e),
            "error_type": "invalid_request",
        }, ensure_ascii=False))
        sys.exit(1)
    config = _load_command_config(args)
    runtime_support = _runtime_support_status(config)
    if runtime_support["provider"] == PROVIDER_CHATGPT_COMPATIBLE:
        unsupported = [
            name
            for name in (
                "aspect",
                "image_size",
                "openai_size",
                "n",
                "quality",
                "moderation",
                "response_format",
                "timeout",
                "user",
            )
            if getattr(args, name, None) not in (None, "")
        ]
        if unsupported:
            print(json.dumps({
                "status": "error",
                "error": "chatgpt-compatible does not expose these controls: " + ", ".join(unsupported),
                "error_type": "unsupported_provider_option",
            }, ensure_ascii=False))
            sys.exit(1)
    input_path = Path(args.input) if editing else None
    ref_paths = [Path(v) for v in (args.ref or [])] if editing else []
    mask_path = Path(args.mask) if editing and args.mask else None
    input_count = 1 + len(ref_paths) if editing else 0
    if editing:
        from PIL import Image
        try:
            if not runtime_support["capabilities"].get("edit"):
                raise ValueError("The selected provider does not support editing.")
            if args.ref_role and len(args.ref_role) != len(ref_paths):
                raise ValueError("Provide exactly one --ref-role per --ref.")
            for path in [input_path, *ref_paths, mask_path]:
                if path:
                    with Image.open(path) as image:
                        image.verify()
        except (OSError, ValueError, SyntaxError) as exc:
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
            sys.exit(1)
    if runtime_support["transport"] != TRANSPORT_OPENAI_REST:
        unsupported = [name for name in ("openai_size", "quality", "moderation", "input_fidelity",
                       "response_format", "timeout", "user", "n") if getattr(args, name, None) is not None]
        if unsupported:
            print(json.dumps({"status": "error", "error_type": "unsupported_provider_option",
                              "error": "OpenAI REST options unavailable here: " + ", ".join(unsupported)}))
            sys.exit(1)
    requested_model_input = _resolve_default_model(config, getattr(args, "model", None))
    requested_model = _canonicalize_model(requested_model_input)
    try:
        spec = generation_spec.build_spec(
            args,
            command,
            provider=runtime_support["provider"],
            model=requested_model,
            raw_spec=raw_spec,
        )
    except generation_spec.GenerationSpecError as e:
        print(json.dumps({
            "status": "error",
            "error": str(e),
            "error_type": "invalid_generation_spec",
        }, ensure_ascii=False))
        sys.exit(1)

    requested_model, compiled_request, capability_routed_from = _compile_initial_execution(
        spec,
        args,
        runtime_support,
        requested_model,
        command,
        native_image_size, input_count=input_count, has_mask=bool(mask_path),
    )
    if compiled_request.get("errors"):
        print(json.dumps({
            "status": "error",
            "error": compiled_request["errors"][0],
            "errors": compiled_request["errors"],
            "warnings": option_warnings + compiled_request.get("warnings", []),
            "error_type": "capability_validation",
            "requested_model": requested_model_input,
        }, ensure_ascii=False))
        sys.exit(1)
    runtime_support = {**runtime_support, "transport": model_registry.transport(runtime_support["provider"], requested_model)}
    if mask_path and runtime_support["transport"] != TRANSPORT_OPENAI_REST:
        try:
            if runtime_support["transport"] != "gemini-interactions":
                raise ValueError("This transport cannot send masks.")
            gemini_provider.validate_mask(input_path, mask_path)
        except (ValueError, OSError) as exc:
            print(json.dumps({"status": "error", "error": str(exc)}))
            sys.exit(1)
    if getattr(args, "output", None):
        try:
            _ensure_delivery_output_path(
                args.output, compiled_request["delivery"], user_supplied=True
            )
        except ValueError as e:
            print(json.dumps({
                "status": "error",
                "error": str(e),
                "error_type": "invalid_output",
            }, ensure_ascii=False))
            sys.exit(1)

    target_conflicts = _command_write_target_conflicts(
        args, command, compiled_request["prompt"], [input_path, mask_path, *ref_paths]
    )
    if target_conflicts:
        print(json.dumps({
            "status": "error",
            "error": target_conflicts[0],
            "errors": target_conflicts,
            "error_type": "unsafe_write_target",
        }, ensure_ascii=False))
        sys.exit(1)

    models_to_try = [requested_model]
    if not getattr(args, "no_fallback", True):
        models_to_try.extend(_get_fallback_models(
            requested_model, runtime_support["provider"], command=command,
            options=compiled_request["provider_options"], input_count=input_count, has_mask=bool(mask_path),
        ))
    models_to_try = [m for m in models_to_try if _same_image_transport(runtime_support["provider"], requested_model, m)]
    retries = max(0, int(getattr(args, "retries", 0)))
    quality_retries = max(0, int(getattr(args, "quality_retries", 0)))
    if getattr(args, "dry_run", False):
        prompt_archive = None
        if _prompt_archive_requested(args):
            prompt_archive = str(_resolve_prompt_archive_path(compiled_request["prompt"], command=command,
                                                              prompt_output=getattr(args, "prompt_output", None)))
        print(json.dumps({
            "status": "ok",
            "dry_run": True,
            "command": command,
            "input": _display_path_value(spec, str(input_path)) if editing else None,
            "ref": _display_path_value(spec, [str(path) for path in ref_paths]),
            "mask": _display_path_value(spec, str(mask_path)) if mask_path else None,
            "ref_role": getattr(args, "ref_role", None) or [],
            "capabilities": runtime_support.get("capabilities", {}),
            "max_provider_calls": len(models_to_try) * (1 + retries + quality_retries),
            "provider": runtime_support["provider"],
            "transport": runtime_support["transport"],
            "requested_model": requested_model_input,
            "resolved_model": requested_model,
            "capability_routed_from": capability_routed_from,
            "prompt": _display_prompt(spec, compiled_request["prompt"]),
            "prompt_archive": _display_path_value(spec, prompt_archive),
            "aspect_ratio": (spec.get("output") or {}).get("aspect_ratio"),
            "native_image_size": native_image_size,
            "post_resize": f"{resize_dims[0]}x{resize_dims[1]}" if resize_dims else None,
            "fallback_chain": models_to_try,
            "provider_options": _dry_run_provider_options(spec, compiled_request["provider_options"]),
            "delivery": compiled_request["delivery"],
            "generation_spec": run_manifest.redact_spec(spec),
            "warnings": option_warnings + compiled_request.get("warnings", []),
        }, ensure_ascii=False))
        return

    client = None
    _require_runtime_dependencies(runtime_support)
    if runtime_support["transport"] == TRANSPORT_GENAI:
        client = get_client(config)

    prompt = compiled_request["prompt"]
    aspect_ratio = (spec.get("output") or {}).get("aspect_ratio") or "auto"
    user_output = args.output
    saved_prompt_path = None
    last_attempt_prompt = None
    last_attempt_model = None

    tried = []
    last_error = None
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    started_monotonic = time.monotonic()

    for model in models_to_try:
        model_compiled = compiled_request if model == requested_model else _compile_execution(
            spec,
            args,
            runtime_support,
            model,
            command,
            native_image_size, input_count=input_count, has_mask=bool(mask_path),
        )
        if model_compiled.get("errors"):
            last_error = execution_contract.ExecutionContractError(
                model_compiled["errors"][0]
            )
            tried.append(_attempt_preflight_record(model, last_error))
            continue
        model_prompt = model_compiled["prompt"]
        provider_options = model_compiled["provider_options"]
        last_attempt_prompt = model_prompt
        last_attempt_model = model
        fatal_error = False
        server_retries_used = 0
        quality_retries_used = 0
        for attempt in range(1 + retries + quality_retries):
            saved_images = []
            provider_finished = False
            try:
                delivery_items, extra_warnings, gen_error, response_metadata, text_parts = _call_image_provider(
                    runtime_support, config, client, model, model_prompt, provider_options,
                    input_path, ref_paths, mask_path,
                )
                response_metadata = _safe_response_metadata(spec, response_metadata)
                if gen_error and runtime_support["provider"] == PROVIDER_CHATGPT_COMPATIBLE and extra_warnings:
                    output_path = Path(user_output) if user_output else _default_output_path("bananahub_chatgpt_url", model).with_suffix(".url.txt")
                    if output_path.suffix.lower() != ".txt":
                        output_path = output_path.with_suffix(output_path.suffix + ".url.txt")
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_text(
                        json.dumps({"error": gen_error, "image_reference": extra_warnings[0]}, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    print(json.dumps({
                        "status": "partial",
                        "file": str(output_path),
                        "requested_model": requested_model_input,
                        "actual_model": model,
                        "prompt": _display_prompt(spec, model_prompt),
                        "prompt_file": str(saved_prompt_path) if saved_prompt_path else None,
                        "warning": "Chat response contained an image reference, but BananaHub could not download it. Saved reference metadata instead.",
                        "details": extra_warnings,
                    }, ensure_ascii=False))
                    return

                if gen_error:
                    raise _ProviderResultError(
                        gen_error,
                        metadata=response_metadata,
                        warnings=extra_warnings,
                    )

                # A local timeout after a successful request must never repeat the paid call.
                provider_finished = True
                if user_output:
                    output_path = Path(user_output)
                else:
                    output_path = _default_output_path("bananahub_edit" if editing else "bananahub", model).with_suffix(
                        _artifact_output_suffix(spec)
                    )

                output_path = _ensure_delivery_output_path(
                    output_path,
                    model_compiled["delivery"],
                    user_supplied=bool(user_output),
                )

                saved_images, postprocess = _save_image_sequence_with_delivery(
                    delivery_items,
                    output_path,
                    resize_dims=resize_dims,
                    output_format=_artifact_output_format(spec),
                    output_compression=(spec.get("output") or {}).get("compression"),
                    delivery=model_compiled["delivery"],
                    defer_publish=True,
                )
                combined_warnings = (
                    option_warnings
                    + model_compiled.get("warnings", [])
                    + extra_warnings
                )
                for operation in postprocess:
                    combined_warnings.extend(operation.get("warnings", []))
                evaluation = _evaluate_saved_images(saved_images, spec, model_compiled["delivery"], baseline_path=input_path)
                failed_quality_gates = _retryable_quality_gate_ids(evaluation)
                if failed_quality_gates and quality_retries_used < quality_retries:
                    raise _QualityGateError(failed_quality_gates)
                blocked = {"requested_model": requested_model_input, "actual_model": model,
                           "models_tried": tried, "published": False}
                if _apply_acceptance_status(args, blocked, evaluation) is not None:
                    if blocked["status"] == "review_required":
                        blocked["acceptance"] = _hold_for_review(saved_images, evaluation)
                        blocked["review_files"] = [str(item["path"]) for item in saved_images]
                    else:
                        _discard_saved_candidates(saved_images)
                        for item in evaluation.get("outputs", []):
                            item["image"].pop("path", None)
                    if spec.get("privacy_class") in {"confidential", "biometric"}:
                        blocked = _redact_sensitive_manifest_fields(blocked)
                    print(json.dumps(blocked, ensure_ascii=False))
                    sys.exit(2)
                path_mapping = _publish_saved_images(saved_images, postprocess)
                evaluation = _remap_serialized_paths(evaluation, path_mapping)
                image = saved_images[0]["image"]
                output_files = [str(item["path"]) for item in saved_images]
                saved_prompt_path, archive_warning = _archive_actual_prompt(
                    args,
                    model_prompt,
                    command,
                    metadata={
                        "provider": runtime_support["provider"],
                        "requested_model": requested_model_input,
                        "actual_model": model,
                        "aspect_ratio": aspect_ratio,
                        "n": getattr(args, "n", None),
                    },
                )
                if archive_warning:
                    combined_warnings.append(archive_warning)
                manifest_path, manifest_warning = _try_write_manifest(
                    args,
                    spec=spec,
                    config=config,
                    runtime_support=runtime_support,
                    requested_model=requested_model_input,
                    actual_model=model,
                    compiled=model_compiled,
                    saved_images=saved_images,
                    started_at=started_at,
                    started_monotonic=started_monotonic,
                    attempts=tried + [_attempt_success_record(model, attempt)],
                    response_metadata=response_metadata,
                    postprocess=postprocess,
                    evaluation=evaluation,
                    warnings=combined_warnings,
                )

                if manifest_warning:
                    combined_warnings.append(manifest_warning)
                result = {
                    "status": "ok",
                    "file": output_files[0],
                    "requested_model": requested_model_input,
                    "actual_model": model,
                    "prompt": _display_prompt(spec, model_prompt),
                    "prompt_file": str(saved_prompt_path) if saved_prompt_path else None,
                    "aspect_ratio": aspect_ratio,
                    "image_size": f"{image.width}x{image.height}",
                    "generation_spec_hash": generation_spec.spec_hash(spec),
                    "delivery": model_compiled["delivery"],
                }
                if response_metadata:
                    result["response_metadata"] = response_metadata
                if len(output_files) > 1:
                    result["files"] = output_files
                    result["generated_images"] = len(output_files)
                if requested_model_input != requested_model:
                    result["resolved_requested_model"] = requested_model
                if capability_routed_from:
                    result["capability_routed_from"] = capability_routed_from
                if native_image_size:
                    result["native_image_size"] = native_image_size
                if resize_dims:
                    result["post_resize"] = f"{resize_dims[0]}x{resize_dims[1]}"
                if combined_warnings:
                    result["warnings"] = combined_warnings
                if postprocess:
                    result["postprocess"] = postprocess
                if manifest_path:
                    result["manifest"] = str(manifest_path)
                if model != requested_model:
                    result["fallback_from"] = requested_model
                result["fallback_chain"] = models_to_try
                result["models_tried"] = tried + [_attempt_success_record(model, attempt)]
                if editing:
                    result.update(input=str(input_path), total_images=input_count,
                                  ref_images=[str(path) for path in ref_paths])
                    if mask_path:
                        result["mask"] = str(mask_path)
                    if text_parts:
                        result["model_text"] = _display_prompt(spec, " ".join(text_parts))
                result["acceptance"] = evaluation
                if evaluation["status"] == "review_required":
                    result["status"] = "review_required"
                else:
                    telemetry = _track_template_usage_from_args(args, event=f"{command}_success", command=command)
                    if telemetry:
                        result["template_telemetry"] = telemetry
                print(json.dumps(result, ensure_ascii=False))
                return

            except Exception as e:
                _discard_saved_candidates(saved_images)
                last_error = e
                server_error = not provider_finished and _is_server_error(e)
                delivery_error = _is_delivery_retryable_error(e)
                if not server_error and not delivery_error:
                    failure = _attempt_error_record(model, e, attempt)
                    if provider_finished:
                        failure["phase"] = "delivery"
                    tried.append(failure)
                    fatal_error = True
                    break
                if delivery_error:
                    retrying = quality_retries_used < quality_retries
                    tried.append(
                        _attempt_error_record(
                            model, e, attempt, retrying=retrying, delay_s=0.0
                        )
                    )
                    if retrying:
                        quality_retries_used += 1
                        continue
                    fatal_error = True
                    break
                if server_retries_used < retries:
                    delay = _retry_delay(e, server_retries_used)
                    tried.append(
                        _attempt_error_record(
                            model, e, attempt, retrying=True, delay_s=delay
                        )
                    )
                    if delay:
                        time.sleep(delay)
                    server_retries_used += 1
                    continue
                tried.append(_attempt_error_record(model, e, attempt))
                break
        if fatal_error:
            break

    # All models failed
    error_msg = str(last_error or "No compatible model completed the generation request.")
    archive_warning = None
    if last_attempt_prompt:
        saved_prompt_path, archive_warning = _archive_actual_prompt(
            args,
            last_attempt_prompt,
            command,
            metadata={
                "provider": runtime_support["provider"],
                "requested_model": requested_model_input,
                "actual_model": last_attempt_model,
                "aspect_ratio": aspect_ratio,
                "n": getattr(args, "n", None),
            },
        )
    hint = ""
    if "SAFETY" in error_msg.upper() or "BLOCKED" in error_msg.upper():
        hint = "Content was blocked by safety filters. Try rephrasing the prompt."
    elif "QUOTA" in error_msg.upper() or "429" in error_msg:
        hint = "API quota exceeded. Wait a moment and try again."
    else:
        hint = _provider_error_hint(config, error_msg)

    result = {
        "status": "error",
        "error": error_msg,
        "prompt": _display_prompt(spec, last_attempt_prompt or prompt),
        "prompt_file": str(saved_prompt_path) if saved_prompt_path else None,
        "requested_model": requested_model_input,
        "resolved_requested_model": requested_model,
        "retries_per_model": retries,
        "quality_retries_per_model": quality_retries,
        "fallback_chain": models_to_try,
        "models_tried": tried,
        "error_details": _structured_exception(last_error) if last_error else None,
    }
    if native_image_size:
        result["native_image_size"] = native_image_size
    if resize_dims:
        result["post_resize"] = f"{resize_dims[0]}x{resize_dims[1]}"
    terminal_warnings = list(option_warnings)
    if archive_warning:
        terminal_warnings.append(archive_warning)
    if terminal_warnings:
        result["warnings"] = terminal_warnings
    if hint:
        result["hint"] = hint
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(1)


def cmd_transparent(args):
    """Convert a generated solid-matte asset into a validated transparent PNG."""
    input_path = Path(args.input)
    if not input_path.exists():
        print(json.dumps({
            "status": "error",
            "error": f"Input image not found: {input_path}",
            "error_type": "invalid_input",
        }, ensure_ascii=False))
        sys.exit(1)
    output_path = Path(args.output) if args.output else input_path.with_name(
        input_path.stem + "_transparent.png"
    )
    if output_path.suffix.lower() != ".png":
        print(json.dumps({
            "status": "error",
            "error": "transparent output path must end in .png",
            "error_type": "invalid_output",
        }, ensure_ascii=False))
        sys.exit(1)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    source_bytes = input_path.read_bytes()
    work_path = output_path.with_name(output_path.name + f".{uuid4().hex}.work")
    work_path.write_bytes(source_bytes)
    delivery = {
        "transparency_mode": "derived-solid-key",
        "postprocess": {
            "operation": "remove-solid-background",
            "matte_color": getattr(args, "matte_color", None),
            "tolerance": getattr(args, "matte_tolerance", 24),
            "feather": getattr(args, "matte_feather", 1.0),
        },
    }
    try:
        diagnostic = execution_contract.apply_delivery_postprocess(work_path, delivery)
        work_path.replace(output_path)
    except Exception as e:
        if work_path.exists():
            work_path.unlink()
        print(json.dumps({
            "status": "error",
            "error": str(e),
            "error_type": "background_removal_failed",
            "error_details": _structured_exception(e),
        }, ensure_ascii=False))
        sys.exit(1)

    print(json.dumps({
        "status": "ok",
        "file": str(output_path),
        "input": str(input_path),
        "delivery": "derived-solid-key",
        "postprocess": diagnostic,
    }, ensure_ascii=False))


def main():
    raw_args = sys.argv[1:]
    skill_args = raw_args
    if raw_args and raw_args[0] == "--config" and len(raw_args) >= 3:
        skill_args = raw_args[2:]
    elif raw_args and raw_args[0].startswith("--config="):
        skill_args = raw_args[1:]
    if _handle_skill_layer_command(skill_args):
        return

    parser = argparse.ArgumentParser(prog="bananahub.py", description="BananaHub - provider-backed image generation")
    parser.add_argument("--config", help="Path to config file (JSON or .env)")
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # generate command
    gen_parser = subparsers.add_parser("generate", help="Generate an image from a prompt")
    gen_parser.add_argument("prompt", nargs="?", help="Text prompt for image generation (optional with --spec)")
    gen_parser.add_argument("--provider", type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS), help="Provider override for this command")
    gen_parser.add_argument("--model", "-m", help="Model ID (default depends on provider)")
    gen_parser.add_argument("--aspect", "-a", help="Aspect ratio, e.g. 1:1, 16:9, 9:16 (default: 1:1)")
    gen_parser.add_argument("--image-size", help="Model-native image-size preset such as 1K, 2K, 4K or 8K where supported")
    gen_parser.add_argument("--n", type=int, help="OpenAI-native number of images to generate")
    gen_parser.add_argument("--openai-size", help="OpenAI-native size, e.g. 1024x1024 or model-supported custom size")
    gen_parser.add_argument("--quality", help="Provider-native quality preset, e.g. low/medium/high/auto")
    gen_parser.add_argument("--background", choices=sorted(generation_spec.BACKGROUND_MODES), help="Final background requirement: transparent, opaque, or auto")
    gen_parser.add_argument("--output-format", help="Final output format (png/jpeg/webp); requested natively when supported")
    gen_parser.add_argument("--output-compression", type=int, help="Final JPEG/WebP quality; requested natively when supported")
    gen_parser.add_argument("--moderation", help="OpenAI-native moderation mode when supported")
    gen_parser.add_argument("--response-format", choices=["url", "b64_json"], help="Legacy OpenAI Images response format override")
    gen_parser.add_argument("--timeout", type=int, help="OpenAI image request timeout in seconds")
    gen_parser.add_argument("--user", help="OpenAI user identifier for abuse monitoring")
    gen_parser.add_argument("--resize", help="Post-process resize to WxH, e.g. 1024x1024")
    gen_parser.add_argument("--size", "-s", help="Legacy compatibility flag: use 1K/2K/4K for native image size, or WxH for post-processing resize")
    gen_parser.add_argument("--output", "-o", help="Output file path (default: current directory)")
    gen_parser.add_argument("--save-prompt", action="store_true", help=f"Save the final prompt under {DEFAULT_PROMPT_ARCHIVE_DIR}/")
    gen_parser.add_argument("--prompt-output", help="Save the final prompt to a file or directory")
    gen_parser.add_argument("--dry-run", action="store_true", help="Resolve config/model/options without calling the provider")
    _add_execution_contract_flags(gen_parser)
    _add_template_telemetry_flags(gen_parser)

    # edit command
    edit_parser = subparsers.add_parser("edit", help="Edit an existing image with a text prompt")
    edit_parser.add_argument("prompt", nargs="?", help="Text prompt describing the edit (optional with --spec)")
    edit_parser.add_argument("--input", "-i", help="Path to the source image (optional with a --spec baseline)")
    edit_parser.add_argument("--mask", help="Edit mask for a supported model (OpenAI alpha or Nano Banana 3 white region)")
    edit_parser.add_argument("--ref", "-r", nargs="+", default=[], help="Reference image paths; limits are validated per model")
    edit_parser.add_argument(
        "--ref-role",
        nargs="+",
        choices=sorted(generation_spec.REFERENCE_ROLES - {"baseline", "mask"}),
        help="One semantic role per --ref image, in the same order",
    )
    edit_parser.add_argument("--provider", type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS), help="Provider override for this command")
    edit_parser.add_argument("--model", "-m", help="Model ID (default depends on provider)")
    edit_parser.add_argument("--image-size", help="Model-native image-size preset such as 1K, 2K, 4K or 8K where supported")
    edit_parser.add_argument("--n", type=int, help="OpenAI-native number of edited images to generate")
    edit_parser.add_argument("--openai-size", help="OpenAI-native size, e.g. 1024x1024 or model-supported custom size")
    edit_parser.add_argument("--quality", help="Provider-native quality preset, e.g. low/medium/high/auto")
    edit_parser.add_argument("--background", choices=sorted(generation_spec.BACKGROUND_MODES), help="Final background requirement: transparent, opaque, or auto")
    edit_parser.add_argument("--output-format", help="Final output format (png/jpeg/webp); requested natively when supported")
    edit_parser.add_argument("--output-compression", type=int, help="Final JPEG/WebP quality; requested natively when supported")
    edit_parser.add_argument("--moderation", help="OpenAI-native moderation mode when supported")
    edit_parser.add_argument("--input-fidelity", help="OpenAI-native input fidelity hint when supported, e.g. high/low")
    edit_parser.add_argument("--response-format", choices=["url", "b64_json"], help="Legacy OpenAI Images response format override")
    edit_parser.add_argument("--timeout", type=int, help="OpenAI image request timeout in seconds")
    edit_parser.add_argument("--user", help="OpenAI user identifier for abuse monitoring")
    edit_parser.add_argument("--resize", help="Post-process resize to WxH, e.g. 1024x1024")
    edit_parser.add_argument("--size", "-s", help="Legacy compatibility flag: use 1K/2K/4K for native image size, or WxH for post-processing resize")
    edit_parser.add_argument("--output", "-o", help="Output file path (default: current directory)")
    edit_parser.add_argument("--save-prompt", action="store_true", help=f"Save the final prompt under {DEFAULT_PROMPT_ARCHIVE_DIR}/")
    edit_parser.add_argument("--prompt-output", help="Save the final prompt to a file or directory")
    edit_parser.add_argument("--dry-run", action="store_true", help="Resolve config/model/options without calling the provider")
    _add_execution_contract_flags(edit_parser)
    _add_template_telemetry_flags(edit_parser)

    transparent_parser = subparsers.add_parser(
        "transparent",
        help="Remove a generated solid matte and deliver a transparent PNG",
    )
    transparent_parser.add_argument("--input", "-i", required=True, help="Solid-matte source image")
    transparent_parser.add_argument("--output", "-o", help="Transparent PNG output path")
    transparent_parser.add_argument("--matte-color", help="Known matte color; omit to estimate from the border")
    transparent_parser.add_argument("--matte-tolerance", type=float, default=24, help="Per-channel matte tolerance (default: 24)")
    transparent_parser.add_argument("--matte-feather", type=float, default=1.0, help="Alpha edge feather radius (default: 1.0)")

    gallery_parser = subparsers.add_parser("gallery", help="Browse local sample images and prompts without an API key")
    gallery_parser.add_argument("id", nargs="?", help="Sample ID to expand with recorded prompt and provenance")
    gallery_parser.add_argument("--template", help="Restrict results to one bundled template")

    # models command
    models_parser = subparsers.add_parser("models", help="List available models")
    models_parser.add_argument("--provider", type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS), help="Provider override for this command")

    models_parser.add_argument("--local", action="store_true", help="Read the local registry without credentials")
    models_parser.add_argument("--model", help="Look up one local ID, snapshot or alias")
    models_parser.add_argument("--requires", action="append", choices=["generate", "edit", "mask", "native_transparency"],
                               help="Only include known support for a capability. Repeat to require several.")
    models_parser.add_argument("--refresh", metavar="FILE_OR_HTTPS_URL", help="Validate and cache a trusted registry snapshot")

    # check-mode command
    check_mode_parser = subparsers.add_parser("check-mode", help="Report runtime mode and capability layers")
    check_mode_parser.add_argument("--provider", type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS), help="Provider override for this command")
    check_mode_parser.add_argument("--host-imagegen", action="store_true", help="Tell BananaHub that the host has a native image generation tool")
    check_mode_parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")

    # init command
    init_parser = subparsers.add_parser("init", help="Check environment and guide setup")
    init_parser.add_argument("--wizard", action="store_true", help="Run the beginner-friendly interactive setup wizard")
    init_parser.add_argument("--json", action="store_true", help="Print machine-readable diagnostics")
    init_parser.add_argument("--skip-test", action="store_true", help="Skip API connectivity test")
    init_parser.add_argument("--install-deps", action="store_true", help="Install missing Python dependencies for the selected provider")
    init_parser.add_argument("--provider", type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS), help="Provider to configure in wizard/non-interactive init")
    init_parser.add_argument("--profile", help="Named profile to create or update")
    init_parser.add_argument("--api-key", help="API key to persist; prefer --api-key-stdin for agent direct entry")
    init_parser.add_argument("--api-key-stdin", action="store_true", help="Read API key to persist from stdin")
    init_parser.add_argument("--base-url", help="Gateway base URL for compatible providers")
    init_parser.add_argument("--model", help="Default model to persist")
    init_parser.add_argument("--auth-mode", choices=sorted(SUPPORTED_AUTH_MODES), help="Auth mode for Vertex AI or compatible providers")
    init_parser.add_argument("--project", help="Google Cloud project for Vertex AI")
    init_parser.add_argument("--location", help="Google Cloud location for Vertex AI")

    # config command
    config_parser = subparsers.add_parser("config", help="Show or persist BananaHub config")
    config_subparsers = config_parser.add_subparsers(dest="config_command", help="Config actions")

    config_show_parser = config_subparsers.add_parser("show", help="Show effective config resolution")
    config_show_parser.set_defaults(config_handler=cmd_config_show)

    config_doctor_parser = config_subparsers.add_parser("doctor", help="Diagnose config and print the next setup action")
    config_doctor_parser.add_argument("--provider", type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS), help="Provider override for diagnosis")
    config_doctor_parser.add_argument("--json", action="store_true", help="Print machine-readable diagnostics for agents")
    config_doctor_parser.set_defaults(config_handler=cmd_config_doctor)

    config_quickset_parser = config_subparsers.add_parser("quickset", help="One-command provider/profile setup")
    config_quickset_parser.add_argument("--provider", required=True, type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS), help="Provider to configure")
    config_quickset_parser.add_argument("--profile", help="Named provider profile to update")
    config_quickset_parser.add_argument("--default-profile", action="store_true", help="Make this profile the default")
    config_quickset_parser.add_argument("--api-key", help="API key to persist")
    config_quickset_parser.add_argument("--api-key-stdin", action="store_true", help="Read API key to persist from stdin")
    config_quickset_parser.add_argument("--base-url", help="Gateway base URL for compatible providers")
    config_quickset_parser.add_argument("--model", help="Default model to persist")
    config_quickset_parser.add_argument("--auth-mode", choices=sorted(SUPPORTED_AUTH_MODES), help="Auth mode to persist: api_key or adc")
    config_quickset_parser.add_argument("--project", help="Google Cloud project to persist")
    config_quickset_parser.add_argument("--location", help="Google Cloud location to persist")
    config_quickset_parser.set_defaults(config_handler=cmd_config_quickset)

    config_set_parser = config_subparsers.add_parser("set", help="Write ~/.config/bananahub/config.json")
    config_set_parser.add_argument(
        "--provider",
        type=_normalize_provider, choices=sorted(SUPPORTED_PROVIDERS),
        help="Provider to persist",
    )
    config_set_parser.add_argument(
        "--auth-mode",
        choices=sorted(SUPPORTED_AUTH_MODES),
        help="Auth mode to persist: api_key or adc",
    )
    config_set_parser.add_argument("--profile", help="Named provider profile to update")
    config_set_parser.add_argument("--default-profile", help="Persist the default named provider profile")
    config_set_parser.add_argument("--api-key", help="API key to persist in BananaHub config or selected profile")
    config_set_parser.add_argument("--api-key-stdin", action="store_true", help="Read API key to persist from stdin")
    config_set_parser.add_argument("--base-url", help="Custom Gemini-compatible base URL to persist")
    config_set_parser.add_argument("--project", help="Google Cloud project to persist")
    config_set_parser.add_argument("--location", help="Google Cloud location to persist")
    config_set_parser.add_argument("--model", help="Default model to persist")
    config_set_parser.add_argument("--clear-base-url", action="store_true", help="Remove stored custom base URL")
    config_set_parser.add_argument("--clear-project", action="store_true", help="Remove stored Google Cloud project")
    config_set_parser.add_argument("--clear-location", action="store_true", help="Remove stored Google Cloud location")
    config_set_parser.add_argument("--clear-model", action="store_true", help="Remove stored default model")
    config_set_parser.set_defaults(config_handler=cmd_config_set)

    telemetry_parser = subparsers.add_parser("telemetry", help="BananaHub usage telemetry helpers")
    telemetry_subparsers = telemetry_parser.add_subparsers(dest="telemetry_command", help="Telemetry actions")

    telemetry_status_parser = telemetry_subparsers.add_parser("status", help="Show anonymous telemetry identity")
    telemetry_status_parser.set_defaults(telemetry_handler=cmd_telemetry_status)

    telemetry_track_parser = telemetry_subparsers.add_parser("track", help="Send a template telemetry event")
    telemetry_track_parser.add_argument("--event", required=True, choices=sorted(VALID_TELEMETRY_EVENTS), help="Telemetry event name")
    telemetry_track_parser.add_argument("--template-id", required=True, help="Template id")
    telemetry_track_parser.add_argument("--template-repo", default=DEFAULT_TEMPLATE_REPO, help="Template repo")
    telemetry_track_parser.add_argument(
        "--template-distribution",
        choices=sorted(VALID_TEMPLATE_DISTRIBUTIONS),
        help="Template distribution (bundled or remote)",
    )
    telemetry_track_parser.add_argument(
        "--template-source",
        choices=sorted(VALID_CATALOG_SOURCES),
        help="Template source layer (curated or discovered)",
    )
    telemetry_track_parser.add_argument("--command-name", help="Origin command name, e.g. use/generate/edit")
    telemetry_track_parser.set_defaults(telemetry_handler=cmd_telemetry_track)

    args = parser.parse_args()

    if args.command == "generate":
        cmd_generate(args)
    elif args.command == "edit":
        cmd_edit(args)
    elif args.command == "transparent":
        cmd_transparent(args)
    elif args.command == "gallery":
        try:
            print(json.dumps({"status": "ok", "samples": gallery.lookup(args.id, args.template)}, ensure_ascii=False))
        except (OSError, ValueError) as exc:
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
            sys.exit(1)
    elif args.command == "models":
        cmd_models(args)
    elif args.command == "check-mode":
        cmd_check_mode(args)
    elif args.command == "init":
        cmd_init(args)
    elif args.command == "config":
        handler = getattr(args, "config_handler", None)
        if not handler:
            config_parser.print_help()
            sys.exit(1)
        handler(args)
    elif args.command == "telemetry":
        handler = getattr(args, "telemetry_handler", None)
        if not handler:
            telemetry_parser.print_help()
            sys.exit(1)
        handler(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
