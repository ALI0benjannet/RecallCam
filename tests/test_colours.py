"""P08 colour naming, region sampling and per-track voting."""

import pytest

from recallcam_shared.contracts.enums import Colour
from recallcam_worker.colours import (
    LOWER_BODY,
    UPPER_BODY,
    ColourVotes,
    RegionColour,
    name_colour,
    region_colour,
)


@pytest.mark.parametrize(
    ("rgb", "expected"),
    [
        ((10, 10, 12), Colour.BLACK),
        ((245, 245, 240), Colour.WHITE),
        ((128, 128, 130), Colour.GREY),
        ((200, 20, 25), Colour.RED),
        ((30, 160, 50), Colour.GREEN),
        ((25, 60, 200), Colour.BLUE),
        ((15, 30, 90), Colour.BLUE),  # navy
        ((230, 210, 30), Colour.YELLOW),
        ((240, 130, 20), Colour.ORANGE),
        ((110, 65, 30), Colour.BROWN),
        ((250, 170, 200), Colour.PINK),
        ((120, 40, 160), Colour.PURPLE),
    ],
)
def test_name_colour(rgb, expected):
    assert name_colour(*rgb) == expected


def person_image(
    width=40, height=80, top=(200, 20, 25), bottom=(25, 60, 200), background=(0, 0, 0)
):
    """A person box filling the frame: red upper half, blue lower half."""
    rows = []
    for y in range(height):
        colour = top if y < height // 2 else bottom
        row = []
        for x in range(width):
            row.extend(background if x < 2 or x >= width - 2 else colour)
        rows.append(bytes(row))
    return b"".join(rows)


def test_region_colour_reads_upper_and_lower_body():
    image = person_image()
    whole = (0.0, 0.0, 1.0, 1.0)
    upper = region_colour(image, 40, 80, "rgb24", whole, UPPER_BODY)
    lower = region_colour(image, 40, 80, "rgb24", whole, LOWER_BODY)
    assert upper == RegionColour(Colour.RED, 1.0)
    assert lower == RegionColour(Colour.BLUE, 1.0)


def test_bgr_frames_are_read_in_their_channel_order():
    image = person_image(top=(25, 20, 200))  # red stored as BGR
    upper = region_colour(image, 40, 80, "bgr24", (0, 0, 1, 1), UPPER_BODY)
    assert upper.colour == Colour.RED
    with pytest.raises(ValueError):
        region_colour(image, 40, 80, "gray", (0, 0, 1, 1), UPPER_BODY)


def test_mixed_region_without_a_dominant_colour_is_uncertain():
    width, height = 40, 40
    palette = [(200, 20, 25), (25, 60, 200), (30, 160, 50), (230, 210, 30)]
    image = b"".join(
        bytes(palette[(x // 5 + y // 5) % 4]) for y in range(height) for x in range(width)
    )
    assert region_colour(image, width, height, "rgb24", (0, 0, 1, 1), (0, 0, 1, 1)) is None


def test_votes_need_enough_agreeing_samples():
    votes = ColourVotes.empty()
    votes.add(RegionColour(Colour.RED, 0.9))
    votes.add(RegionColour(Colour.RED, 0.8))
    assert votes.decide() is None  # only two samples
    votes.add(None)  # an uncertain sample still counts against confidence
    votes.add(RegionColour(Colour.RED, 0.9))
    colour, confidence = votes.decide()
    assert colour == Colour.RED and confidence == pytest.approx(2.6 / 4)
    restored = ColourVotes.from_state(votes.to_state())
    assert restored.decide() == votes.decide()


def test_conflicting_votes_leave_the_colour_unset():
    votes = ColourVotes.empty()
    for colour in (Colour.RED, Colour.BLUE, Colour.GREEN, Colour.RED, Colour.BLUE):
        votes.add(RegionColour(colour, 0.6))
    assert votes.decide() is None


def hsv_pixel(hue: float, saturation: float, value: float) -> tuple[int, int, int]:
    import colorsys

    return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(hue / 360, saturation, value))


@pytest.mark.parametrize(
    ("hsv", "expected"),
    [
        # Faded jeans as measured on CITIC-MTMC HallWide (hue 205-223, saturation ~0.1).
        ((210, 0.10, 0.30), Colour.BLUE),
        ((220, 0.12, 0.42), Colour.BLUE),
        ((205, 0.25, 0.20), Colour.BLUE),
        # Near-neutral greys keep their names, even with a slight cool cast.
        ((210, 0.05, 0.60), Colour.GREY),
        ((220, 0.06, 0.30), Colour.BLACK),
        ((216, 0.05, 0.37), Colour.GREY),
        # Outside the denim band: dark (black), bright (white) or not blue.
        ((230, 0.15, 0.15), Colour.BLACK),
        ((210, 0.10, 0.85), Colour.WHITE),
        ((30, 0.12, 0.40), Colour.GREY),
        ((150, 0.12, 0.40), Colour.GREY),
        # Saturated blue is unchanged.
        ((225, 0.60, 0.50), Colour.BLUE),
    ],
)
def test_faded_denim_is_blue_while_near_neutral_greys_stay_grey(hsv, expected):
    assert name_colour(*hsv_pixel(*hsv)) == expected
