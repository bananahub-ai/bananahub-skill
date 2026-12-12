#!/usr/bin/env python3
import importlib.util
import sys
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "image_postprocess", ROOT / "scripts" / "image_postprocess.py"
)
image_postprocess = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = image_postprocess
spec.loader.exec_module(image_postprocess)


def encode_png(image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def decode_png(image_bytes):
    with Image.open(BytesIO(image_bytes)) as image:
        image.load()
        return image.copy()


def test_removes_plain_white_background_to_rgba_png():
    image = Image.new("RGB", (32, 32), "white")
    ImageDraw.Draw(image).rectangle((8, 8, 23, 23), fill=(220, 30, 40))

    result = image_postprocess.remove_solid_background(
        encode_png(image), tolerance=4, feather=0
    )
    output = decode_png(result.png_bytes)

    assert result.png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert output.mode == "RGBA"
    assert output.getpixel((0, 0)) == (0, 0, 0, 0)
    assert output.getpixel((16, 16))[3] == 255
    assert result.metrics["background"]["rgb"] == [255, 255, 255]
    assert result.metrics["background"]["source"] == "border_estimate"
    assert result.metrics["removal"]["connected_pixels"] == 32 * 32 - 16 * 16
    assert result.metrics["output"]["despill"]["fully_transparent_rgb_cleared"] is True
    assert isinstance(result.warnings, list)


def test_handles_approximate_green_matte_and_antialiased_edge():
    scale = 4
    image = Image.new("RGB", (32 * scale, 32 * scale), (18, 238, 28))
    draw = ImageDraw.Draw(image)
    draw.ellipse((7 * scale, 7 * scale, 25 * scale, 25 * scale), fill=(225, 35, 45))
    image = image.resize((32, 32), Image.Resampling.LANCZOS)

    result = image_postprocess.remove_solid_background(
        encode_png(image),
        tolerance=12,
        feather=1.25,
        matte_color="#12ee1c",
    )
    output = decode_png(result.png_bytes)
    alpha = output.getchannel("A")
    histogram = alpha.histogram()

    assert output.getpixel((0, 0))[3] == 0
    assert output.getpixel((16, 16))[3] == 255
    assert sum(histogram[1:255]) > 0
    assert result.metrics["background"]["source"] == "explicit_matte"
    assert result.metrics["border"]["inlier_ratio"] == 1.0


def test_preserves_enclosed_pixels_that_match_background_color():
    image = Image.new("RGB", (32, 32), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((5, 5, 26, 26), fill="black")
    draw.rectangle((11, 11, 20, 20), fill="white")

    result = image_postprocess.remove_solid_background(
        encode_png(image), tolerance=0, feather=0
    )
    output = decode_png(result.png_bytes)

    assert output.getpixel((0, 0))[3] == 0
    assert output.getpixel((7, 7))[3] == 255
    assert output.getpixel((16, 16)) == (255, 255, 255, 255)
    assert result.metrics["removal"]["candidate_pixels"] > result.metrics["removal"]["connected_pixels"]


def test_rejects_non_uniform_background_with_actionable_error():
    image = Image.new("RGB", (32, 32))
    pixels = image.load()
    for y in range(32):
        for x in range(32):
            pixels[x, y] = (x * 8, y * 8, (x + y) * 4)

    try:
        image_postprocess.remove_solid_background(
            encode_png(image), tolerance=8, feather=0
        )
    except image_postprocess.BackgroundRemovalError as error:
        assert error.code == "NON_UNIFORM_BACKGROUND"
        assert error.metrics["border"]["inlier_ratio"] < 0.82
        assert error.suggestions
        assert error.as_dict()["code"] == "NON_UNIFORM_BACKGROUND"
    else:
        raise AssertionError("Expected non-uniform background rejection")


def test_rejects_excessive_removal_ratio():
    image = Image.new("RGB", (16, 16), "white")

    try:
        image_postprocess.remove_solid_background(
            encode_png(image), tolerance=0, feather=0
        )
    except image_postprocess.BackgroundRemovalError as error:
        assert error.code == "EXCESSIVE_BACKGROUND_REMOVAL"
        assert error.metrics["removal"]["connected_fraction"] == 1.0
        assert error.suggestions
    else:
        raise AssertionError("Expected excessive background removal rejection")


if __name__ == "__main__":
    test_removes_plain_white_background_to_rgba_png()
    test_handles_approximate_green_matte_and_antialiased_edge()
    test_preserves_enclosed_pixels_that_match_background_color()
    test_rejects_non_uniform_background_with_actionable_error()
    test_rejects_excessive_removal_ratio()
    print("ok")
