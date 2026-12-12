#!/usr/bin/env python3
import importlib.util
import json
import os
from contextlib import redirect_stdout
from io import StringIO
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "bananahub.py"
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("bananahub", MODULE_PATH)
bananahub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bananahub)


class TempHome:
    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.old_dir = bananahub.SKILL_CONFIG_DIR
        self.old_path = bananahub.SKILL_CONFIG_PATH
        self.old_telemetry = bananahub.TELEMETRY_STATE_PATH
        new_dir = Path(self.tmp.name) / ".config" / "bananahub"
        bananahub.SKILL_CONFIG_DIR = new_dir
        bananahub.SKILL_CONFIG_PATH = new_dir / "config.json"
        bananahub.TELEMETRY_STATE_PATH = new_dir / "telemetry.json"
        return bananahub.SKILL_CONFIG_PATH

    def __exit__(self, exc_type, exc, tb):
        bananahub.SKILL_CONFIG_DIR = self.old_dir
        bananahub.SKILL_CONFIG_PATH = self.old_path
        bananahub.TELEMETRY_STATE_PATH = self.old_telemetry
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home
        self.tmp.cleanup()


class TempBananahubEnv:
    def __enter__(self):
        self.old_values = {}
        prefixes = ("BANANAHUB_", "GEMINI_", "GOOGLE_", "OPENAI_", "CHATGPT_")
        for key in list(os.environ):
            if key.startswith(prefixes):
                self.old_values[key] = os.environ.pop(key)
        return self

    def __exit__(self, exc_type, exc, tb):
        for key in list(os.environ):
            if key.startswith(("BANANAHUB_", "GEMINI_", "GOOGLE_", "OPENAI_", "CHATGPT_")):
                os.environ.pop(key, None)
        os.environ.update(self.old_values)


class Args:
    pass


def quickset_args(**overrides):
    args = Args()
    args.provider = "openai-compatible"
    args.profile = None
    args.default_profile = True
    args.api_key = "test-key"
    args.base_url = "https://token.bigfish.space/v1"
    args.model = None
    args.auth_mode = None
    args.project = None
    args.location = None
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_quickset_openai_compatible_writes_gpt_profile():
    with TempHome() as config_path:
        persisted = bananahub._load_persisted_for_update_or_exit()
        target = bananahub._apply_config_updates(
            persisted,
            provider="openai-compatible",
            api_key="test-key",
            base_url="https://token.bigfish.space/v1",
            model="gpt-image-2",
            auth_mode="api_key",
            profile="gpt",
            default_profile="gpt",
        )
        assert bananahub._validate_persisted_target_config(target) is None
        bananahub._write_persisted_config_secure(persisted)
        raw = json.loads(config_path.read_text())

    assert raw == {
        "profiles": {
            "gpt": {
                "provider": "openai-compatible",
                "auth_mode": "api_key",
                "openai_api_key": "test-key",
                "model": "gpt-image-2",
                "openai_base_url": "https://token.bigfish.space/v1",
            }
        },
        "default_profile": "gpt",
    }


def test_quickset_defaults_openai_compatible_to_gpt_image_2():
    assert bananahub.DEFAULT_PROVIDER == "openai-compatible"
    assert bananahub.DEFAULT_MODEL == "gpt-image-2"
    assert bananahub._provider_default_model("openai-compatible") == "gpt-image-2"
    assert bananahub._default_profile_for_provider("openai-compatible") == "gpt"


def test_quickset_switches_shared_gpt_profile_to_official_openai_without_gateway_state():
    with TempBananahubEnv(), TempHome() as config_path:
        stdout = StringIO()
        with redirect_stdout(stdout):
            bananahub.cmd_config_quickset(
                quickset_args(
                    provider="openai-compatible",
                    api_key="gateway-key",
                    base_url="https://gateway.example/v1",
                    model="gateway-image-model",
                )
            )
            bananahub.cmd_config_quickset(
                quickset_args(
                    provider="openai",
                    api_key="official-openai-key",
                    base_url=None,
                    model="gpt-image-2",
                )
            )
        raw = json.loads(config_path.read_text())

    assert raw["profiles"]["gpt"] == {
        "provider": "openai",
        "auth_mode": "api_key",
        "openai_api_key": "official-openai-key",
        "model": "gpt-image-2",
    }


def test_cross_provider_profile_update_clears_all_old_provider_fields():
    persisted = {
        "profiles": {
            "shared": {
                "provider": "vertex-ai",
                "transport": "genai",
                "auth_mode": "adc",
                "model": "old-model",
                "api_key": "old-google-key",
                "base_url": "https://old-gateway.example/v1",
                "project": "old-project",
                "location": "old-location",
                "use_vertexai": True,
                "chatgpt_user_agent": "old-agent",
                "label": "keep this metadata",
            }
        }
    }

    target = bananahub._apply_config_updates(
        persisted,
        provider="openai-compatible",
        api_key="new-gateway-key",
        base_url="https://new-gateway.example/v1",
        model="gpt-image-2",
        auth_mode="api_key",
        profile="shared",
    )

    assert target == {
        "provider": "openai-compatible",
        "auth_mode": "api_key",
        "openai_api_key": "new-gateway-key",
        "model": "gpt-image-2",
        "openai_base_url": "https://new-gateway.example/v1",
        "label": "keep this metadata",
    }


def test_same_provider_profile_update_preserves_unmodified_route_and_model():
    persisted = {
        "profiles": {
            "gpt": {
                "provider": "openai-compatible",
                "auth_mode": "api_key",
                "openai_api_key": "old-key",
                "openai_base_url": "https://gateway.example/v1",
                "model": "gateway-image-model",
            }
        }
    }

    target = bananahub._apply_config_updates(
        persisted,
        provider="openai-compatible",
        api_key="new-key",
        profile="gpt",
    )

    assert target["openai_api_key"] == "new-key"
    assert target["openai_base_url"] == "https://gateway.example/v1"
    assert target["model"] == "gateway-image-model"
    assert target["auth_mode"] == "api_key"


def test_official_openai_profile_rejects_custom_endpoint():
    target = {
        "provider": "openai",
        "openai_api_key": "official-key",
        "openai_base_url": "https://gateway.example/v1",
    }

    error = bananahub._validate_persisted_target_config(target)

    assert "official OpenAI endpoint" in error
    assert "openai-compatible" in error


def test_doctor_reports_missing_secret_and_agent_contract():
    config = {"BANANAHUB_PROVIDER": "openai-compatible", "OPENAI_BASE_URL": "https://token.bigfish.space/v1"}
    resolved = {"BANANAHUB_PROVIDER": "test", "OPENAI_BASE_URL": "test"}
    bananahub._finalize_config(config, resolved)
    diagnosis = bananahub._diagnose_config_state(config, resolved_from=resolved)

    assert diagnosis["status"] == "needs_setup"
    assert diagnosis["provider"] == "openai-compatible"
    assert diagnosis["requires_user_secret"] is True
    assert diagnosis["active_api_key"]["config_key"] == "OPENAI_API_KEY"
    assert "api_key" in diagnosis["missing_fields"]
    assert "config quickset --provider openai-compatible" in diagnosis["suggested_commands"][0]
    assert "--api-key-stdin" in diagnosis["suggested_commands_stdin"][0]
    assert "gpt-image-2" in diagnosis["suggested_commands"][0]
    assert diagnosis["config_path"].replace("\\", "/").endswith(".config/bananahub/config.json")
    assert "direct_agent_entry_when_user_explicitly_allows" in diagnosis["secret_entry_modes"]
    assert any("config quickset --api-key-stdin" in note for note in diagnosis["agent_notes"])
    assert any("interactive TTY" in note for note in diagnosis["agent_notes"])


def test_quickset_can_read_api_key_from_stdin():
    with TempHome() as config_path:
        old_stdin = sys.stdin
        try:
            sys.stdin = StringIO("stdin-key\n")
            args = quickset_args(api_key=None, api_key_stdin=True)
            stdout = StringIO()
            with redirect_stdout(stdout):
                bananahub.cmd_config_quickset(args)
        finally:
            sys.stdin = old_stdin

        raw = json.loads(config_path.read_text())

    assert raw["profiles"]["gpt"]["openai_api_key"] == "stdin-key"


def test_doctor_scopes_resolved_from_to_active_provider():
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

    diagnosis = bananahub._diagnose_config_state(config, resolved_from=resolved)

    assert diagnosis["resolved_from"]["api_key"] == "config.json"
    assert diagnosis["resolved_from"]["base_url"] is None
    assert diagnosis["ignored_config_sources"][0]["reason"] == "inactive for selected provider"


def test_doctor_reports_env_shadowed_by_persisted_profile():
    config = {
        "BANANAHUB_PROVIDER": "chatgpt-compatible",
        "BANANAHUB_TRANSPORT": "openai-rest",
        "BANANAHUB_AUTH_MODE": "api_key",
        "BANANAHUB_CHATGPT_API_KEY": "chat-key",
        "BANANAHUB_CHATGPT_BASE_URL": "https://token.bigfish.space",
        "BANANAHUB_MODEL": "gpt-5.4",
        "BANANAHUB_PROFILE": "chat",
    }
    resolved = {
        "BANANAHUB_PROVIDER": "config.json",
        "BANANAHUB_TRANSPORT": "default:chatgpt-compatible",
        "BANANAHUB_AUTH_MODE": "config.json",
        "BANANAHUB_CHATGPT_API_KEY": "config.json",
        "BANANAHUB_CHATGPT_BASE_URL": "config.json",
        "BANANAHUB_MODEL": "config.json",
        "BANANAHUB_PROFILE": "config.json",
    }
    skipped_env = [{
        "key": "BANANAHUB_CHATGPT_BASE_URL",
        "alias": "BANANAHUB_CHATGPT_BASE_URL",
        "source": "env:BANANAHUB_CHATGPT_BASE_URL",
        "active_source": "config.json",
        "reason": "persistent_config_precedence",
    }]

    original_dependency_status = bananahub._dependency_status_for_provider
    bananahub._dependency_status_for_provider = lambda provider: {"pillow": True}
    try:
        diagnosis = bananahub._diagnose_config_state(
            config, resolved_from=resolved, skipped_env=skipped_env
        )
    finally:
        bananahub._dependency_status_for_provider = original_dependency_status

    assert diagnosis["status"] == "ok"
    assert diagnosis["precedence"]["env_mode"] == "fill-missing"
    assert diagnosis["effective_config"]["base_url"] == "https://token.bigfish.space"
    assert diagnosis["env_shadowed_config_sources"] == skipped_env
    assert any("BANANAHUB_ENV_OVERRIDE=1" in note for note in diagnosis["agent_notes"])


def test_dependency_status_is_provider_aware():
    openai_deps = bananahub._dependency_status_for_provider("openai-compatible")
    google_deps = bananahub._dependency_status_for_provider("google-ai-studio")

    assert "pillow" in openai_deps
    assert "google-genai" not in openai_deps
    assert "google-genai" in google_deps


def test_dependency_install_command_uses_current_python_user_site():
    command = bananahub._dependency_install_command(["pillow"])

    assert command[:4] == [sys.executable, "-m", "pip", "install"]
    assert "--user" in command
    assert command[-1] == "pillow"


def test_skill_layer_runtime_stub_is_machine_readable():
    stdout = StringIO()
    with redirect_stdout(stdout):
        handled = bananahub._handle_skill_layer_command(["optimize", "一只猫"])

    payload = json.loads(stdout.getvalue())

    assert handled is True
    assert payload["status"] == "skill_layer_command"
    assert payload["command"] == "optimize"
    assert "generate" in payload["runtime_commands"]


def test_host_imagegen_skill_layer_stub_is_machine_readable():
    stdout = StringIO()
    with redirect_stdout(stdout):
        handled = bananahub._handle_skill_layer_command(["test-codex-imagegen"])

    payload = json.loads(stdout.getvalue())

    assert handled is True
    assert payload["status"] == "skill_layer_command"
    assert payload["command"] == "test-codex-imagegen"
    assert "host/Codex image generation tool" in payload["agent_actions"][2]


def test_capture_workflow_skill_layer_stub_is_machine_readable():
    stdout = StringIO()
    with redirect_stdout(stdout):
        handled = bananahub._handle_skill_layer_command(["capture-workflow"])

    payload = json.loads(stdout.getvalue())

    assert handled is True
    assert payload["status"] == "skill_layer_command"
    assert payload["command"] == "capture-workflow"
    assert "template-system.md#capture-workflow" in payload["reference"]
    assert "current conversation" in payload["agent_actions"][2]
    assert "type: workflow" in payload["agent_actions"][2]


def test_check_mode_reports_host_native_channel():
    args = Args()
    args.config = None
    args.provider = None
    args.host_imagegen = True
    args.pretty = False

    with TempBananahubEnv(), TempHome():
        stdout = StringIO()
        with redirect_stdout(stdout):
            bananahub.cmd_check_mode(args)

    payload = json.loads(stdout.getvalue())

    assert payload["mode"] == "host-native"
    assert payload["recommendation"] == "delegate-to-host-image-tool"
    assert payload["host_native_channel"]["available"] is True
    assert payload["host_native_channel"]["declared_by"] == "--host-imagegen"
    assert payload["host_native_channel"]["test_command"] == "/bananahub test-host-imagegen"


if __name__ == "__main__":
    test_quickset_openai_compatible_writes_gpt_profile()
    test_quickset_defaults_openai_compatible_to_gpt_image_2()
    test_quickset_switches_shared_gpt_profile_to_official_openai_without_gateway_state()
    test_cross_provider_profile_update_clears_all_old_provider_fields()
    test_same_provider_profile_update_preserves_unmodified_route_and_model()
    test_official_openai_profile_rejects_custom_endpoint()
    test_doctor_reports_missing_secret_and_agent_contract()
    test_quickset_can_read_api_key_from_stdin()
    test_doctor_scopes_resolved_from_to_active_provider()
    test_doctor_reports_env_shadowed_by_persisted_profile()
    test_dependency_status_is_provider_aware()
    test_dependency_install_command_uses_current_python_user_site()
    test_skill_layer_runtime_stub_is_machine_readable()
    test_host_imagegen_skill_layer_stub_is_machine_readable()
    test_capture_workflow_skill_layer_stub_is_machine_readable()
    test_check_mode_reports_host_native_channel()
    print("ok")
