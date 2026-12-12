#!/usr/bin/env python3
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

spec = importlib.util.spec_from_file_location("config_store", ROOT / "scripts" / "config_store.py")
config_store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config_store)


def canonicalize(value):
    aliases = {"gpt image 2": "gpt-image-2"}
    return aliases.get(value, value)


def test_profile_merge():
    data = {
        "default_profile": "gpt",
        "profiles": {
            "gpt": {"provider": "openai", "openai_api_key": "k", "model": "gpt image 2"},
            "nano": {"provider": "google-ai-studio", "api_key": "g"},
        },
    }
    config = {}
    resolved = {}
    config_store.apply_json_config(config, resolved, data, "test.json", canonicalize)
    assert config["BANANAHUB_PROVIDER"] == "openai"
    assert config["OPENAI_API_KEY"] == "k"
    assert config["BANANAHUB_MODEL"] == "gpt-image-2"


def test_chatgpt_inference_and_validation():
    config = {"BANANAHUB_CHATGPT_API_KEY": "k", "BANANAHUB_CHATGPT_BASE_URL": "https://example.com/api"}
    resolved = {}
    config_store.finalize_config(config, resolved)
    assert config["BANANAHUB_PROVIDER"] == "chatgpt-compatible"
    assert config_store.config_validation_errors(config) == []
    support = config_store.runtime_support_status(config)
    assert support["capabilities"]["chat_image"] is True
    assert support["capabilities"]["edit"] is False


def test_openai_compatible_marks_advanced_image_capabilities_unknown():
    config = {
        "BANANAHUB_PROVIDER": "openai-compatible",
        "BANANAHUB_TRANSPORT": "openai-rest",
        "BANANAHUB_AUTH_MODE": "api_key",
        "GEMINI_API_KEY": "k",
        "OPENAI_BASE_URL": "https://example.com/v1",
    }
    support = config_store.runtime_support_status(config)

    assert support["supported"] is True
    assert support["capabilities"]["edit"] == "unknown"
    assert support["capabilities"]["mask_edit"] == "unknown"


def test_empty_config_defaults_to_openai_compatible_gpt_path():
    config = {}
    resolved = {}
    config_store.finalize_config(config, resolved)

    assert config["BANANAHUB_PROVIDER"] == "openai-compatible"
    assert config["BANANAHUB_TRANSPORT"] == "openai-rest"
    assert resolved["BANANAHUB_PROVIDER"] == "default"


def test_openai_base_url_infers_openai_compatible_provider():
    config = {"OPENAI_BASE_URL": "https://gateway.example/v1", "OPENAI_API_KEY": "k"}
    resolved = {"OPENAI_BASE_URL": "env:OPENAI_BASE_URL", "OPENAI_API_KEY": "env:OPENAI_API_KEY"}
    config_store.finalize_config(config, resolved)

    assert config["BANANAHUB_PROVIDER"] == "openai-compatible"
    assert resolved["BANANAHUB_PROVIDER"] == "inferred:OPENAI_BASE_URL"


def test_existing_gemini_key_keeps_google_ai_studio_provider():
    config = {"GEMINI_API_KEY": "k"}
    resolved = {"GEMINI_API_KEY": "config.json"}
    config_store.finalize_config(config, resolved)

    assert config["BANANAHUB_PROVIDER"] == "google-ai-studio"
    assert resolved["BANANAHUB_PROVIDER"] == "inferred:GEMINI_API_KEY"


def test_openai_compatible_accepts_openai_api_key():
    config = {
        "BANANAHUB_PROVIDER": "openai-compatible",
        "BANANAHUB_TRANSPORT": "openai-rest",
        "BANANAHUB_AUTH_MODE": "api_key",
        "OPENAI_API_KEY": "k",
        "OPENAI_BASE_URL": "https://gateway.example/v1",
    }

    assert config_store.config_validation_errors(config) == []


def test_official_openai_rejects_custom_gateway_config():
    config = {
        "BANANAHUB_PROVIDER": "openai",
        "BANANAHUB_TRANSPORT": "openai-rest",
        "BANANAHUB_AUTH_MODE": "api_key",
        "OPENAI_API_KEY": "official-key",
        "OPENAI_BASE_URL": "https://old-gateway.example/v1",
    }

    errors = config_store.config_validation_errors(config)

    assert len(errors) == 1
    assert "official OpenAI endpoint" in errors[0]
    assert "openai-compatible" in errors[0]


def test_resolved_from_is_provider_scoped_and_ignored_sources_are_explicit():
    config = {
        "BANANAHUB_PROVIDER": "google-ai-studio",
        "BANANAHUB_TRANSPORT": "genai",
        "BANANAHUB_AUTH_MODE": "api_key",
        "GEMINI_API_KEY": "gemini-key",
        "BANANAHUB_CHATGPT_API_KEY": "chat-key",
        "BANANAHUB_CHATGPT_BASE_URL": "https://chat.example/v1",
    }
    resolved = {
        "BANANAHUB_PROVIDER": "config.json",
        "BANANAHUB_TRANSPORT": "default:google-ai-studio",
        "BANANAHUB_AUTH_MODE": "default:google-ai-studio",
        "GEMINI_API_KEY": "config.json",
        "BANANAHUB_CHATGPT_API_KEY": "env:BANANAHUB_CHATGPT_API_KEY",
        "BANANAHUB_CHATGPT_BASE_URL": "env:BANANAHUB_CHATGPT_BASE_URL",
    }

    serialized = config_store.serialize_resolved_from(config, resolved)
    ignored = config_store.inactive_config_sources(config, resolved)

    assert serialized["api_key"] == "config.json"
    assert serialized["base_url"] is None
    assert {
        "field": "chatgpt_base_url",
        "internal_key": "BANANAHUB_CHATGPT_BASE_URL",
        "source": "env:BANANAHUB_CHATGPT_BASE_URL",
        "reason": "inactive for selected provider",
    } in ignored


def test_command_provider_override():
    config = {"BANANAHUB_PROVIDER": "google-ai-studio", "BANANAHUB_TRANSPORT": "genai"}
    updated = config_store.apply_command_provider_override(config, "openai")
    assert updated["BANANAHUB_PROVIDER"] == "openai"
    assert updated["BANANAHUB_TRANSPORT"] == "openai-rest"
    assert config["BANANAHUB_PROVIDER"] == "google-ai-studio"


def test_cross_provider_override_cannot_reuse_compatible_gateway_for_official_openai():
    config = {
        "BANANAHUB_PROVIDER": "openai-compatible",
        "BANANAHUB_TRANSPORT": "openai-rest",
        "BANANAHUB_AUTH_MODE": "api_key",
        "BANANAHUB_MODEL": "gateway-image-model",
        "OPENAI_API_KEY": "gateway-key",
        "OPENAI_BASE_URL": "https://gateway.example/v1",
        "GOOGLE_GEMINI_BASE_URL": "https://inactive.example/v1",
    }

    updated = config_store.apply_command_provider_override(config, "openai")

    assert updated["BANANAHUB_PROVIDER"] == "openai"
    assert updated["BANANAHUB_TRANSPORT"] == "openai-rest"
    assert updated["BANANAHUB_AUTH_MODE"] == "api_key"
    assert "BANANAHUB_MODEL" not in updated
    assert "OPENAI_API_KEY" not in updated
    assert "OPENAI_BASE_URL" not in updated
    assert "GOOGLE_GEMINI_BASE_URL" not in updated
    effective = config_store.serialize_effective_config(updated, lambda _: None)
    assert effective["base_url"] == "https://api.openai.com/v1"
    assert effective["endpoint_resolution"]["resolved_base_url"] == "https://api.openai.com/v1"


def test_cross_provider_override_restores_explicit_target_environment_secret():
    config = {
        "BANANAHUB_PROVIDER": "openai-compatible",
        "BANANAHUB_TRANSPORT": "openai-rest",
        "BANANAHUB_AUTH_MODE": "api_key",
        "OPENAI_API_KEY": "persisted-gateway-key",
        "OPENAI_BASE_URL": "https://gateway.example/v1",
    }

    updated = config_store.apply_command_provider_override(
        config,
        "openai",
        environment={"OPENAI_API_KEY": "explicit-official-key"},
    )

    assert updated["OPENAI_API_KEY"] == "explicit-official-key"
    assert "OPENAI_BASE_URL" not in updated
    assert config_store.config_validation_errors(updated) == []


def test_cross_provider_override_keeps_inactive_destination_env_fields_only():
    config = {
        "BANANAHUB_PROVIDER": "google-ai-studio",
        "BANANAHUB_TRANSPORT": "genai",
        "BANANAHUB_AUTH_MODE": "api_key",
        "BANANAHUB_MODEL": "gemini-model",
        "GEMINI_API_KEY": "google-key",
        "GOOGLE_GEMINI_BASE_URL": "https://old-gemini-gateway.example/v1",
        "OPENAI_API_KEY": "destination-gateway-key",
        "OPENAI_BASE_URL": "https://destination-gateway.example/v1",
        "GOOGLE_CLOUD_PROJECT": "old-project",
        "BANANAHUB_CHATGPT_API_KEY": "unrelated-key",
    }

    updated = config_store.apply_command_provider_override(config, "openai-compatible")

    assert updated["OPENAI_API_KEY"] == "destination-gateway-key"
    assert updated["OPENAI_BASE_URL"] == "https://destination-gateway.example/v1"
    assert "GEMINI_API_KEY" not in updated
    assert "GOOGLE_GEMINI_BASE_URL" not in updated
    assert "GOOGLE_CLOUD_PROJECT" not in updated
    assert "BANANAHUB_CHATGPT_API_KEY" not in updated
    assert "BANANAHUB_MODEL" not in updated
    assert config_store.config_validation_errors(updated) == []


def test_same_provider_override_preserves_provider_state():
    config = {
        "BANANAHUB_PROVIDER": "openai-compatible",
        "BANANAHUB_TRANSPORT": "openai-rest",
        "BANANAHUB_AUTH_MODE": "api_key",
        "BANANAHUB_MODEL": "gateway-image-model",
        "OPENAI_API_KEY": "gateway-key",
        "OPENAI_BASE_URL": "https://gateway.example/v1",
    }

    updated = config_store.apply_command_provider_override(config, "openai-compatible")

    assert updated == config
    assert updated is not config


def test_vertex_override_defaults_to_adc_after_old_provider_auth_is_removed():
    config = {
        "BANANAHUB_PROVIDER": "google-ai-studio",
        "BANANAHUB_TRANSPORT": "genai",
        "BANANAHUB_AUTH_MODE": "api_key",
        "GEMINI_API_KEY": "old-ai-studio-key",
        "GOOGLE_CLOUD_PROJECT": "destination-project",
        "GOOGLE_CLOUD_LOCATION": "us-central1",
    }

    updated = config_store.apply_command_provider_override(config, "vertex-ai")

    assert "GEMINI_API_KEY" not in updated
    assert updated["BANANAHUB_AUTH_MODE"] == "adc"
    assert updated["GOOGLE_CLOUD_PROJECT"] == "destination-project"
    assert updated["GOOGLE_CLOUD_LOCATION"] == "us-central1"


def test_persisted_config_roundtrip(tmp_path=None):
    if tmp_path is None:
        import tempfile

        tmp_dir = tempfile.TemporaryDirectory()
        config_path = Path(tmp_dir.name) / "config.json"
    else:
        tmp_dir = None
        config_path = tmp_path / "config.json"

    data = {
        "default_profile": "chat",
        "profiles": {
            "chat": {
                "provider": "chatgpt-compatible",
                "chatgpt_api_key": "test-key",
                "chatgpt_base_url": "https://example.com/chatgpt-api",
                "model": "gpt-5.4",
            }
        },
    }

    try:
        config_store.write_persisted_config(data, config_path=config_path)
        loaded = config_store.load_persisted_config_for_write(config_path=config_path)
        assert loaded == data

        config = {}
        resolved = {}
        config_store.apply_json_config(config, resolved, loaded, str(config_path), canonicalize)
        config_store.finalize_config(config, resolved)
        assert config["BANANAHUB_PROVIDER"] == "chatgpt-compatible"
        assert config["BANANAHUB_CHATGPT_API_KEY"] == "test-key"
        assert config["BANANAHUB_CHATGPT_BASE_URL"] == "https://example.com/chatgpt-api"
        assert config["BANANAHUB_MODEL"] == "gpt-5.4"
    finally:
        if tmp_dir is not None:
            tmp_dir.cleanup()


def test_env_fills_missing_but_does_not_override_persisted_profile(tmp_path=None):
    if tmp_path is None:
        import tempfile

        tmp_dir = tempfile.TemporaryDirectory()
        config_path = Path(tmp_dir.name) / "config.json"
    else:
        tmp_dir = None
        config_path = tmp_path / "config.json"

    old_env = {
        key: os.environ.get(key)
        for key in [
            "BANANAHUB_CHATGPT_API_KEY",
            "BANANAHUB_CHATGPT_BASE_URL",
            "BANANAHUB_MODEL",
            "BANANAHUB_ENV_OVERRIDE",
        ]
    }
    data = {
        "default_profile": "chat",
        "profiles": {
            "chat": {
                "provider": "chatgpt-compatible",
                "chatgpt_api_key": "persisted-key",
                "chatgpt_base_url": "https://token.bigfish.space",
                "model": "gpt-5.4",
            }
        },
    }

    try:
        config_store.write_persisted_config(data, config_path=config_path)
        os.environ["BANANAHUB_CHATGPT_API_KEY"] = "env-key"
        os.environ["BANANAHUB_CHATGPT_BASE_URL"] = "https://old.example/chat"
        os.environ["BANANAHUB_MODEL"] = "env-model"
        os.environ.pop("BANANAHUB_ENV_OVERRIDE", None)

        config, resolved, sources, explicit, skipped = config_store.load_merged_config(
            None,
            canonicalize,
            lambda path: {},
            config_path=config_path,
        )

        assert config["BANANAHUB_CHATGPT_API_KEY"] == "persisted-key"
        assert config["BANANAHUB_CHATGPT_BASE_URL"] == "https://token.bigfish.space"
        assert config["BANANAHUB_MODEL"] == "gpt-5.4"
        assert resolved["BANANAHUB_CHATGPT_BASE_URL"] == str(config_path)
        assert sources == [str(config_path)]
        assert explicit["BANANAHUB_CHATGPT_BASE_URL"] == str(config_path)
        assert {
            "key": "BANANAHUB_CHATGPT_BASE_URL",
            "alias": "BANANAHUB_CHATGPT_BASE_URL",
            "source": "env:BANANAHUB_CHATGPT_BASE_URL",
            "active_source": str(config_path),
            "reason": "persistent_config_precedence",
        } in skipped
    finally:
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if tmp_dir is not None:
            tmp_dir.cleanup()


def test_env_override_flag_allows_env_to_override_persisted_profile(tmp_path=None):
    if tmp_path is None:
        import tempfile

        tmp_dir = tempfile.TemporaryDirectory()
        config_path = Path(tmp_dir.name) / "config.json"
    else:
        tmp_dir = None
        config_path = tmp_path / "config.json"

    old_env = {
        key: os.environ.get(key)
        for key in [
            "BANANAHUB_CHATGPT_API_KEY",
            "BANANAHUB_CHATGPT_BASE_URL",
            "BANANAHUB_MODEL",
            "BANANAHUB_ENV_OVERRIDE",
        ]
    }
    data = {
        "default_profile": "chat",
        "profiles": {
            "chat": {
                "provider": "chatgpt-compatible",
                "chatgpt_api_key": "persisted-key",
                "chatgpt_base_url": "https://token.bigfish.space",
                "model": "gpt-5.4",
            }
        },
    }

    try:
        config_store.write_persisted_config(data, config_path=config_path)
        os.environ["BANANAHUB_CHATGPT_API_KEY"] = "env-key"
        os.environ["BANANAHUB_CHATGPT_BASE_URL"] = "https://old.example/chat"
        os.environ["BANANAHUB_MODEL"] = "env-model"
        os.environ["BANANAHUB_ENV_OVERRIDE"] = "1"

        config, resolved, _, _, skipped = config_store.load_merged_config(
            None,
            canonicalize,
            lambda path: {},
            config_path=config_path,
        )

        assert config["BANANAHUB_CHATGPT_API_KEY"] == "env-key"
        assert config["BANANAHUB_CHATGPT_BASE_URL"] == "https://old.example/chat"
        assert config["BANANAHUB_MODEL"] == "env-model"
        assert resolved["BANANAHUB_CHATGPT_BASE_URL"] == "env:BANANAHUB_CHATGPT_BASE_URL"
        assert skipped == []
    finally:
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if tmp_dir is not None:
            tmp_dir.cleanup()


if __name__ == "__main__":
    test_profile_merge()
    test_chatgpt_inference_and_validation()
    test_openai_compatible_marks_advanced_image_capabilities_unknown()
    test_empty_config_defaults_to_openai_compatible_gpt_path()
    test_openai_base_url_infers_openai_compatible_provider()
    test_existing_gemini_key_keeps_google_ai_studio_provider()
    test_openai_compatible_accepts_openai_api_key()
    test_official_openai_rejects_custom_gateway_config()
    test_resolved_from_is_provider_scoped_and_ignored_sources_are_explicit()
    test_command_provider_override()
    test_cross_provider_override_cannot_reuse_compatible_gateway_for_official_openai()
    test_cross_provider_override_restores_explicit_target_environment_secret()
    test_cross_provider_override_keeps_inactive_destination_env_fields_only()
    test_same_provider_override_preserves_provider_state()
    test_vertex_override_defaults_to_adc_after_old_provider_auth_is_removed()
    test_persisted_config_roundtrip()
    test_env_fills_missing_but_does_not_override_persisted_profile()
    test_env_override_flag_allows_env_to_override_persisted_profile()
    print("ok")
