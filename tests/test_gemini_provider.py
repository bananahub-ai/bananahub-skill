#!/usr/bin/env python3
import json
import sys
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from providers import gemini


class FinishReason(Enum):
    STOP = "STOP"


class SafetyCategory(Enum):
    HARASSMENT = "HARM_CATEGORY_HARASSMENT"


class MetadataModel:
    def __init__(self, values):
        self.values = values

    def model_dump(self, mode=None, exclude_none=False):
        return dict(self.values)


class BrokenMetadataModel:
    def model_dump(self, mode=None, exclude_none=False):
        raise ValueError("SDK serialization failed")


class FakeImageConfig:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class FakeGenerateContentConfig:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class FakeTypes:
    ImageConfig = FakeImageConfig
    GenerateContentConfig = FakeGenerateContentConfig


class FakeModels:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def image_part(data=b"image-bytes"):
    return SimpleNamespace(
        inline_data=SimpleNamespace(mime_type="image/png", data=data),
        text=None,
    )


def build_response(parts, include_metadata=True):
    candidate = SimpleNamespace(
        content=SimpleNamespace(parts=parts),
        finish_reason=FinishReason.STOP if include_metadata else None,
        safety_ratings=(
            [
                MetadataModel(
                    {
                        "category": SafetyCategory.HARASSMENT,
                        "probability": "NEGLIGIBLE",
                        "blocked": False,
                        "prompt": "must not be retained",
                    }
                )
            ]
            if include_metadata
            else None
        ),
    )
    return SimpleNamespace(
        response_id="resp_gemini_123" if include_metadata else None,
        candidates=[candidate],
        usage_metadata=(
            MetadataModel(
                {
                    "prompt_token_count": 17,
                    "candidates_token_count": 23,
                    "total_token_count": 40,
                    "data": b"must not be retained",
                }
            )
            if include_metadata
            else None
        ),
    )


def test_generate_returns_json_safe_redacted_metadata_on_request():
    part = image_part()
    models = FakeModels(build_response([part]))
    client = SimpleNamespace(models=models)

    result_part, error, metadata = gemini.try_generate(
        client,
        FakeTypes,
        "gemini-3.1-flash-image-preview",
        "draw an icon",
        "1:1",
        image_size="2K",
        return_metadata=True,
    )

    assert result_part is part
    assert error is None
    assert metadata == {
        "response_id": "resp_gemini_123",
        "finish_reason": "STOP",
        "safety_ratings": [
            {
                "category": "HARM_CATEGORY_HARASSMENT",
                "probability": "NEGLIGIBLE",
                "blocked": False,
            }
        ],
        "usage_metadata": {
            "prompt_token_count": 17,
            "candidates_token_count": 23,
            "total_token_count": 40,
        },
    }
    assert json.loads(json.dumps(metadata)) == metadata
    assert models.calls[0]["config"].kwargs["image_config"].kwargs == {
        "aspect_ratio": "1:1",
        "image_size": "2K",
    }


def test_generate_keeps_legacy_return_shape_by_default():
    part = image_part()
    client = SimpleNamespace(models=FakeModels(build_response([part])))

    result = gemini.try_generate(
        client,
        FakeTypes,
        "gemini-3.1-flash-image-preview",
        "draw an icon",
        "1:1",
    )

    assert result == (part, None)


def test_edit_refusal_still_returns_available_response_metadata():
    text_part = SimpleNamespace(inline_data=None, text="I cannot edit that image.")
    client = SimpleNamespace(models=FakeModels(build_response([text_part])))

    result_part, text_parts, error, metadata = gemini.try_edit(
        client,
        FakeTypes,
        "gemini-3.1-flash-image-preview",
        "edit this image",
        [image_part(b"input")],
        return_metadata=True,
    )

    assert result_part is None
    assert text_parts == ["I cannot edit that image."]
    assert error == "No image in response. Model said: I cannot edit that image."
    assert metadata["response_id"] == "resp_gemini_123"
    assert metadata["finish_reason"] == "STOP"
    assert metadata["usage_metadata"]["total_token_count"] == 40


def test_extract_metadata_omits_absent_fields():
    response = SimpleNamespace(candidates=[], response_id=None, usage_metadata=None)

    assert gemini.extract_response_metadata(response) == {}


def test_generate_handles_safety_candidate_without_content():
    candidate = SimpleNamespace(
        content=None,
        finish_reason=FinishReason.STOP,
        safety_ratings=[BrokenMetadataModel()],
    )
    response = SimpleNamespace(
        response_id="resp_blocked",
        candidates=[candidate],
        usage_metadata=MetadataModel({"total_token_count": 9}),
    )
    client = SimpleNamespace(models=FakeModels(response))

    result_part, error, metadata = gemini.try_generate(
        client,
        FakeTypes,
        "gemini-3.1-flash-image-preview",
        "draw an icon",
        "1:1",
        return_metadata=True,
    )

    assert result_part is None
    assert error == (
        "No image generated. The model may have refused the prompt due to content policy."
    )
    assert metadata == {
        "response_id": "resp_blocked",
        "finish_reason": "STOP",
        "safety_ratings": [{}],
        "usage_metadata": {"total_token_count": 9},
    }


if __name__ == "__main__":
    test_generate_returns_json_safe_redacted_metadata_on_request()
    test_generate_keeps_legacy_return_shape_by_default()
    test_edit_refusal_still_returns_available_response_metadata()
    test_extract_metadata_omits_absent_fields()
    test_generate_handles_safety_candidate_without_content()
    print("ok")
