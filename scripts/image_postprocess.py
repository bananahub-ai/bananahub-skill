"""Deterministic image post-processing helpers.

The background remover in this module is deliberately conservative.  It is
intended for generated assets placed on a known or easily estimated solid
matte, not for arbitrary photographic background segmentation.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from math import isfinite
from typing import Any, Sequence

from PIL import (
    Image,
    ImageChops,
    ImageDraw,
    ImageFilter,
    ImageMath,
    ImageOps,
    UnidentifiedImageError,
)


_MIN_BORDER_INLIER_RATIO = 0.82
_MIN_GOOD_CORNERS = 3
_GOOD_CORNER_INLIER_RATIO = 0.70


@dataclass(frozen=True)
class BackgroundRemovalResult:
    """A transparent PNG plus JSON-serializable diagnostics."""

    png_bytes: bytes
    metrics: dict[str, Any]
    warnings: list[dict[str, str]]


class BackgroundRemovalError(ValueError):
    """An actionable failure raised when deterministic removal is unsafe."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        metrics: dict[str, Any] | None = None,
        suggestions: Sequence[str] = (),
    ) -> None:
        self.code = code
        self.message = message
        self.metrics = metrics or {}
        self.suggestions = list(suggestions)
        detail = message
        if self.suggestions:
            detail += " " + " ".join(self.suggestions)
        super().__init__(f"{code}: {detail}")

    def as_dict(self) -> dict[str, Any]:
        """Return an error payload suitable for a workflow run manifest."""

        return {
            "code": self.code,
            "message": self.message,
            "metrics": self.metrics,
            "suggestions": self.suggestions,
        }


def remove_solid_background(
    image_bytes: bytes | bytearray | memoryview,
    *,
    tolerance: float = 24,
    feather: float = 1.0,
    matte_color: Sequence[int] | str | None = None,
    min_removed_fraction: float = 0.005,
    max_removed_fraction: float = 0.995,
) -> BackgroundRemovalResult:
    """Convert a solid-matte image to an RGBA PNG.

    ``tolerance`` is the maximum per-channel RGB distance from the selected
    matte. ``feather`` is a spatial radius in pixels. ``matte_color`` may be an
    ``(r, g, b)`` sequence or ``#RGB``/``#RRGGBB`` string; when omitted, the
    matte is estimated from the outer border and corner patches.

    Only near-matte pixels connected to an image edge are removed.  Matching
    pixels enclosed by the foreground therefore remain opaque.  The function
    raises :class:`BackgroundRemovalError` rather than returning a dubious
    result when the border is not sufficiently uniform or the removed area is
    outside the configured bounds.
    """

    tolerance_value = _validate_finite_number("tolerance", tolerance, 0, 255)
    feather_value = _validate_finite_number("feather", feather, 0, 64)
    min_fraction = _validate_fraction("min_removed_fraction", min_removed_fraction)
    max_fraction = _validate_fraction("max_removed_fraction", max_removed_fraction)
    if min_fraction >= max_fraction:
        raise ValueError("min_removed_fraction must be less than max_removed_fraction")

    rgba = _decode_image(image_bytes)
    width, height = rgba.size
    pixel_count = width * height
    border_samples, corner_samples = _sample_border_and_corners(rgba)
    if not border_samples:
        raise BackgroundRemovalError(
            "NO_OPAQUE_BORDER_SAMPLES",
            "No opaque pixels were available along the image border to validate a matte.",
            metrics={"width": width, "height": height},
            suggestions=(
                "Use the existing alpha channel directly, or provide an opaque solid-matte source image.",
            ),
        )

    estimated_color = _median_color(border_samples + [pixel for corner in corner_samples for pixel in corner])
    selected_color = _parse_matte_color(matte_color) if matte_color is not None else estimated_color
    border_distances = [_color_distance(pixel, selected_color) for pixel in border_samples]
    corner_inlier_ratios = [
        _inlier_ratio(corner, selected_color, tolerance_value) if corner else 0.0
        for corner in corner_samples
    ]
    border_inlier_ratio = sum(distance <= tolerance_value for distance in border_distances) / len(
        border_distances
    )
    good_corner_count = sum(
        ratio >= _GOOD_CORNER_INLIER_RATIO for ratio in corner_inlier_ratios
    )
    border_distance_p95 = _percentile(border_distances, 0.95)
    metrics: dict[str, Any] = {
        "width": width,
        "height": height,
        "background": {
            "rgb": list(selected_color),
            "source": "explicit_matte" if matte_color is not None else "border_estimate",
            "estimated_rgb": list(estimated_color),
        },
        "parameters": {
            "tolerance": tolerance_value,
            "feather": feather_value,
            "min_removed_fraction": min_fraction,
            "max_removed_fraction": max_fraction,
        },
        "border": {
            "sample_count": len(border_samples),
            "inlier_ratio": round(border_inlier_ratio, 6),
            "distance_p95": round(border_distance_p95, 3),
            "corner_inlier_ratios": [round(value, 6) for value in corner_inlier_ratios],
            "good_corner_count": good_corner_count,
        },
    }

    if border_inlier_ratio < _MIN_BORDER_INLIER_RATIO or good_corner_count < _MIN_GOOD_CORNERS:
        raise BackgroundRemovalError(
            "NON_UNIFORM_BACKGROUND",
            "The image edge is not uniform enough for reliable solid-background removal.",
            metrics=metrics,
            suggestions=(
                "Regenerate or crop the image so a single matte reaches at least three corners.",
                "If the matte is known, pass matte_color and use a tolerance that covers only small compression or antialiasing differences.",
            ),
        )

    distance_image = _max_channel_distance_image(rgba.convert("RGB"), selected_color)
    threshold_lut = [255 if distance <= tolerance_value else 0 for distance in range(256)]
    near_matte = distance_image.point(threshold_lut)
    connected_matte = _edge_connected_mask(near_matte)
    removed_pixels = connected_matte.histogram()[255]
    removed_fraction = removed_pixels / pixel_count
    metrics["removal"] = {
        "candidate_pixels": near_matte.histogram()[255],
        "connected_pixels": removed_pixels,
        "connected_fraction": round(removed_fraction, 6),
    }

    if removed_fraction <= min_fraction:
        raise BackgroundRemovalError(
            "INSUFFICIENT_BACKGROUND_REMOVAL",
            "Too little edge-connected matte was found to produce a trustworthy transparent asset.",
            metrics=metrics,
            suggestions=(
                "Confirm that the requested matte reaches the image boundary.",
                "Increase tolerance slightly only when the border contains compression or antialiasing variation.",
            ),
        )
    if removed_fraction >= max_fraction:
        raise BackgroundRemovalError(
            "EXCESSIVE_BACKGROUND_REMOVAL",
            "Almost the entire image matches the matte, so the foreground cannot be identified safely.",
            metrics=metrics,
            suggestions=(
                "Use a matte color that contrasts with the subject, or lower tolerance.",
                "Inspect the generated image for a missing or extremely small foreground subject.",
            ),
        )

    removal_mask = connected_matte
    if feather_value > 0:
        blurred = connected_matte.filter(ImageFilter.GaussianBlur(radius=feather_value))
        # Keep known background fully transparent and soften only toward the foreground.
        removal_mask = ImageChops.lighter(connected_matte, blurred)

    original_alpha = rgba.getchannel("A")
    output_alpha = ImageChops.multiply(original_alpha, ImageOps.invert(removal_mask))
    alpha_histogram = output_alpha.histogram()
    transparent_pixels = alpha_histogram[0]
    partially_transparent_pixels = sum(alpha_histogram[1:255])
    red, green, blue = _decontaminate_matte_edges(
        rgba.convert("RGB"),
        output_alpha,
        selected_color,
    )
    output = Image.merge("RGBA", (red, green, blue, output_alpha))
    effective_transparency = sum(
        count * (255 - alpha) for alpha, count in enumerate(alpha_histogram)
    ) / (255 * pixel_count)
    metrics["output"] = {
        "mode": "RGBA",
        "format": "PNG",
        "transparent_fraction": round(transparent_pixels / pixel_count, 6),
        "partially_transparent_fraction": round(partially_transparent_pixels / pixel_count, 6),
        "effective_transparency_fraction": round(effective_transparency, 6),
        "despill": {
            "method": "alpha-unblend",
            "applied": partially_transparent_pixels > 0,
            "fully_transparent_rgb_cleared": True,
        },
    }

    warnings: list[dict[str, str]] = []
    alpha_extrema = original_alpha.getextrema()
    if alpha_extrema != (255, 255):
        warnings.append(
            {
                "code": "EXISTING_ALPHA_PRESERVED",
                "message": "The source already contained transparency; output alpha combines it with the matte-removal mask.",
            }
        )
    if border_inlier_ratio < 0.92:
        warnings.append(
            {
                "code": "LOW_BORDER_CONFIDENCE",
                "message": "The matte passed validation but a noticeable part of the border differs from it.",
            }
        )
    if removed_fraction < 0.03 or removed_fraction > 0.97:
        warnings.append(
            {
                "code": "EXTREME_REMOVAL_RATIO",
                "message": "The removed area is close to the configured safety bound; inspect the output before publishing it.",
            }
        )

    buffer = BytesIO()
    output.save(buffer, format="PNG", optimize=False, compress_level=9)
    return BackgroundRemovalResult(
        png_bytes=buffer.getvalue(),
        metrics=metrics,
        warnings=warnings,
    )


def _decode_image(image_bytes: bytes | bytearray | memoryview) -> Image.Image:
    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or not image_bytes:
        raise BackgroundRemovalError(
            "INVALID_IMAGE",
            "image_bytes must contain a non-empty encoded image.",
            suggestions=("Pass PNG, JPEG, or another Pillow-supported image as bytes.",),
        )
    try:
        with Image.open(BytesIO(bytes(image_bytes))) as source:
            source.load()
            return ImageOps.exif_transpose(source).convert("RGBA")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise BackgroundRemovalError(
            "INVALID_IMAGE",
            "The input could not be decoded as an image.",
            suggestions=("Pass complete, non-corrupt bytes in a Pillow-supported format.",),
        ) from exc


def _sample_border_and_corners(
    rgba: Image.Image,
) -> tuple[list[tuple[int, int, int]], list[list[tuple[int, int, int]]]]:
    width, height = rgba.size
    short_edge = min(width, height)
    band = max(1, min(8, round(short_edge * 0.01)))
    corner_size = max(band, min(32, max(2, round(short_edge * 0.05))))

    border_boxes = [
        (0, 0, width, min(band, height)),
        (0, max(0, height - band), width, height),
    ]
    if height > 2 * band:
        border_boxes.extend(
            [
                (0, band, min(band, width), height - band),
                (max(0, width - band), band, width, height - band),
            ]
        )
    corner_boxes = [
        (0, 0, min(corner_size, width), min(corner_size, height)),
        (max(0, width - corner_size), 0, width, min(corner_size, height)),
        (0, max(0, height - corner_size), min(corner_size, width), height),
        (max(0, width - corner_size), max(0, height - corner_size), width, height),
    ]
    border_samples = [
        pixel
        for box in border_boxes
        for pixel in _opaque_rgb_pixels(rgba.crop(box))
    ]
    corner_samples = [_opaque_rgb_pixels(rgba.crop(box)) for box in corner_boxes]
    return border_samples, corner_samples


def _opaque_rgb_pixels(image: Image.Image) -> list[tuple[int, int, int]]:
    if hasattr(image, "get_flattened_data"):
        pixels = image.get_flattened_data()
    else:  # Pillow < 12.1
        pixels = image.getdata()
    return [(red, green, blue) for red, green, blue, alpha in pixels if alpha >= 128]


def _median_color(samples: Sequence[tuple[int, int, int]]) -> tuple[int, int, int]:
    histograms = [[0] * 256 for _ in range(3)]
    for pixel in samples:
        for channel, value in enumerate(pixel):
            histograms[channel][value] += 1
    rank = (len(samples) - 1) // 2
    medians = []
    for histogram in histograms:
        cumulative = 0
        for value, count in enumerate(histogram):
            cumulative += count
            if cumulative > rank:
                medians.append(value)
                break
    return tuple(medians)  # type: ignore[return-value]


def _parse_matte_color(value: Sequence[int] | str) -> tuple[int, int, int]:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("#"):
            text = text[1:]
        if len(text) == 3:
            text = "".join(character * 2 for character in text)
        if len(text) != 6:
            raise ValueError("matte_color must be #RGB, #RRGGBB, or an (r, g, b) sequence")
        try:
            return tuple(int(text[index : index + 2], 16) for index in (0, 2, 4))  # type: ignore[return-value]
        except ValueError as exc:
            raise ValueError("matte_color contains invalid hexadecimal characters") from exc

    if len(value) != 3:
        raise ValueError("matte_color must contain exactly three RGB channels")
    channels = []
    for channel in value:
        if isinstance(channel, bool) or not isinstance(channel, int) or not 0 <= channel <= 255:
            raise ValueError("matte_color channels must be integers from 0 to 255")
        channels.append(channel)
    return tuple(channels)  # type: ignore[return-value]


def _color_distance(left: tuple[int, int, int], right: tuple[int, int, int]) -> int:
    return max(abs(left[channel] - right[channel]) for channel in range(3))


def _inlier_ratio(
    samples: Sequence[tuple[int, int, int]],
    background: tuple[int, int, int],
    tolerance: float,
) -> float:
    return sum(_color_distance(pixel, background) <= tolerance for pixel in samples) / len(samples)


def _percentile(values: Sequence[int], fraction: float) -> int:
    ordered = sorted(values)
    return ordered[round((len(ordered) - 1) * fraction)]


def _max_channel_distance_image(
    rgb: Image.Image, background: tuple[int, int, int]
) -> Image.Image:
    solid = Image.new("RGB", rgb.size, background)
    red, green, blue = ImageChops.difference(rgb, solid).split()
    return ImageChops.lighter(red, ImageChops.lighter(green, blue))


def _decontaminate_matte_edges(
    rgb: Image.Image,
    alpha: Image.Image,
    matte: tuple[int, int, int],
) -> tuple[Image.Image, Image.Image, Image.Image]:
    """Recover straight foreground RGB from matte-composited antialiased pixels."""
    safe_alpha = alpha.point([1 if value == 0 else value for value in range(256)])
    visible_mask = alpha.point([0 if value == 0 else 255 for value in range(256)])
    black = Image.new("L", alpha.size, 0)
    channels = []
    for channel, background in zip(rgb.split(), matte):
        recovered = ImageMath.unsafe_eval(
            "convert((channel * 255 - (255 - alpha) * background) / safe_alpha, 'L')",
            channel=channel,
            alpha=alpha,
            background=int(background),
            safe_alpha=safe_alpha,
        )
        channels.append(Image.composite(recovered, black, visible_mask))
    return tuple(channels)  # type: ignore[return-value]


def _edge_connected_mask(candidate: Image.Image) -> Image.Image:
    work = candidate.copy()
    pixels = work.load()
    width, height = work.size
    edge_points = (
        [(x, 0) for x in range(width)]
        + ([(x, height - 1) for x in range(width)] if height > 1 else [])
        + [(0, y) for y in range(1, max(1, height - 1))]
        + ([(width - 1, y) for y in range(1, height - 1)] if width > 1 else [])
    )
    for point in edge_points:
        if pixels[point] == 255:
            ImageDraw.floodfill(work, point, 128, border=0)
    return work.point([255 if value == 128 else 0 for value in range(256)])


def _validate_finite_number(name: str, value: float, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not minimum <= result <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return result


def _validate_fraction(name: str, value: float) -> float:
    return _validate_finite_number(name, value, 0, 1)
