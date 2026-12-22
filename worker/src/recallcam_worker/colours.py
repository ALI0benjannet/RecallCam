"""P08 colour attributes: name the dominant colour of a box region from its pixels.

Baseline from specification M2: colour clustering in HSV on box crops, mapped to the eleven
P01 colours. Pixels are sampled on a bounded grid, so the cost per region is constant.
Uncertain regions return ``None``; uncertain tracks leave their colour unset (P01 rule).
"""

from __future__ import annotations

import colorsys
from collections import Counter
from dataclasses import dataclass

from recallcam_shared.contracts.enums import Colour

Box = tuple[float, float, float, float]

# Region of a box as fractions (x1, y1, x2, y2). Central strips avoid background at the edges.
UPPER_BODY: Box = (0.25, 0.18, 0.75, 0.48)
LOWER_BODY: Box = (0.28, 0.55, 0.72, 0.85)
WHOLE_OBJECT: Box = (0.2, 0.2, 0.8, 0.8)

PIXEL_ORDER = {"rgb24": (0, 1, 2), "bgr24": (2, 1, 0)}

# Faded denim under CCTV light: a clearly blue hue at low saturation, which the achromatic
# rule below would call grey or black. Measured on CITIC-MTMC jeans (hue 205-223 degrees,
# saturation 0.05-0.25, value 0.2-0.5); black trousers and charcoal tops stayed under 0.08.
DENIM_HUE = (195.0, 250.0)
DENIM_SATURATION = (0.08, 0.3)
DENIM_VALUE = (0.2, 0.7)


def name_colour(red: int, green: int, blue: int) -> Colour:
    """Map one 8-bit RGB pixel to the nearest P01 colour name."""
    hue, saturation, value = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
    hue *= 360
    if value < 0.2:
        return Colour.BLACK
    if (
        DENIM_HUE[0] <= hue < DENIM_HUE[1]
        and DENIM_SATURATION[0] <= saturation < DENIM_SATURATION[1]
        and DENIM_VALUE[0] <= value <= DENIM_VALUE[1]
    ):
        return Colour.BLUE
    if saturation < 0.18 or (saturation < 0.3 and value < 0.35):
        if value > 0.8:
            return Colour.WHITE
        return Colour.GREY if value > 0.32 else Colour.BLACK
    if (hue < 45 or hue >= 345) and value < 0.55 and saturation > 0.25:
        return Colour.BROWN
    if hue < 15 or hue >= 345:
        return Colour.PINK if saturation < 0.45 and value > 0.75 else Colour.RED
    if hue < 42:
        return Colour.ORANGE
    if hue < 70:
        return Colour.YELLOW
    if hue < 165:
        return Colour.GREEN
    if hue < 255:
        return Colour.BLUE
    if hue < 290:
        return Colour.PURPLE
    return Colour.PINK


@dataclass(frozen=True)
class RegionColour:
    colour: Colour
    share: float  # fraction of sampled pixels with this colour


def region_colour(
    image: bytes,
    width: int,
    height: int,
    pixel_format: str,
    box: Box,
    region: Box,
    *,
    samples_per_side: int = 16,
    min_share: float = 0.35,
) -> RegionColour | None:
    """Dominant colour of ``region`` (fractions of ``box``; box normalized to the frame)."""
    order = PIXEL_ORDER.get(pixel_format)
    if order is None:
        raise ValueError(f"Colour sampling needs rgb24 or bgr24, not {pixel_format}.")
    x1, y1, x2, y2 = box
    left = x1 + (x2 - x1) * region[0]
    right = x1 + (x2 - x1) * region[2]
    top = y1 + (y2 - y1) * region[1]
    bottom = y1 + (y2 - y1) * region[3]
    counts: Counter[Colour] = Counter()
    for row in range(samples_per_side):
        y = min(
            height - 1,
            max(0, int((top + (bottom - top) * (row + 0.5) / samples_per_side) * height)),
        )
        for column in range(samples_per_side):
            x = min(
                width - 1,
                max(0, int((left + (right - left) * (column + 0.5) / samples_per_side) * width)),
            )
            offset = (y * width + x) * 3
            pixel = image[offset : offset + 3]
            counts[name_colour(pixel[order[0]], pixel[order[1]], pixel[order[2]])] += 1
    if not counts:
        return None
    colour, count = counts.most_common(1)[0]
    share = count / sum(counts.values())
    return RegionColour(colour, share) if share >= min_share else None


@dataclass
class ColourVotes:
    """Per-track accumulation across observations; serializable as a plain dict."""

    weights: dict[str, float]
    samples: int = 0

    @classmethod
    def empty(cls) -> ColourVotes:
        return cls({}, 0)

    def add(self, result: RegionColour | None) -> None:
        self.samples += 1
        if result is not None:
            self.weights[result.colour.value] = (
                self.weights.get(result.colour.value, 0) + result.share
            )

    def decide(
        self, *, min_samples: int = 3, min_confidence: float = 0.5
    ) -> tuple[Colour, float] | None:
        """Most supported colour and its share of all samples, or ``None`` when uncertain."""
        if self.samples < min_samples or not self.weights:
            return None
        colour, weight = max(self.weights.items(), key=lambda item: (item[1], item[0]))
        confidence = min(1.0, weight / self.samples)
        return (Colour(colour), round(confidence, 4)) if confidence >= min_confidence else None

    def to_state(self) -> dict:
        return {"weights": dict(self.weights), "samples": self.samples}

    @classmethod
    def from_state(cls, state: dict) -> ColourVotes:
        return cls(dict(state["weights"]), state["samples"])
