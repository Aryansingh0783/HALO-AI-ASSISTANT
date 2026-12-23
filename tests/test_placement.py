"""Where the floating windows go, and the change from physical to logical pixels."""

import pytest

from jarvis.ui.web.host import scale_down
from jarvis.ui.web.placement import (
    CARD,
    VIEWS,
    Box,
    card_height,
    place_card,
    place_reticle,
    place_widget,
    widget_size,
)

SCREEN = Box(0, 0, 1920, 1040)
SECOND = Box(1920, -400, 1080, 1900)


def _overlap(a: Box, b: Box) -> bool:
    return (
        a.x < b.x + b.width
        and b.x < a.x + a.width
        and a.y < b.y + b.height
        and b.y < a.y + a.height
    )


def _inside(box: Box, area: Box) -> bool:
    return (
        area.x <= box.x
        and area.y <= box.y
        and box.x + box.width <= area.x + area.width
        and box.y + box.height <= area.y + area.height
    )


@pytest.mark.parametrize(
    ("view", "size"),
    [
        ("compose", (424, 52)),
        ("welcome", (472, 130)),
        ("rest", (254, 42)),
        ("pebble", (44, 44)),
        ("compact", (184, 72)),
        ("controls", (472, 232)),
        ("setup", (472, 204)),
        ("expanded", (472, 368)),
    ],
)
def test_sizes_are_hovers(view: str, size: tuple[int, int]) -> None:
    assert widget_size(view) == size


def test_measured_sizes_are_limited() -> None:
    assert widget_size("compact", width=5) == (100, 72)
    assert widget_size("compact", width=5000) == (332, 72)
    assert widget_size("compose", width=5000, height=5000) == (680, 208)
    assert widget_size("expanded", bar=640) == (640, 368)
    assert widget_size("expanded", bar=316) == (472, 368)
    assert widget_size("rest", bar=640, width=600, height=600) == (254, 42)


@pytest.mark.parametrize("area", [SCREEN, SECOND])
@pytest.mark.parametrize("view", sorted(VIEWS))
def test_the_widget_stays_on_its_screen(view: str, area: Box) -> None:
    size = widget_size(view)
    hanging = place_widget(size, area)
    assert hanging.y == area.y + 5
    assert abs(hanging.x + size[0] / 2 - (area.x + area.width / 2)) <= 1
    for pin in [(-9e3, -9e3), (9e3, 9e3), (area.x + 1, area.y + area.height - 1)]:
        assert _inside(place_widget(size, area, pin), area)


def test_growing_and_shrinking_keeps_the_pinned_middle() -> None:
    pin = (900.0, 300.0)
    for view in VIEWS:
        box = place_widget(widget_size(view), SCREEN, pin)
        assert abs(box.x + box.width / 2 - 900) <= 0.5 and box.y == 300


@pytest.mark.parametrize(
    "target",
    [
        Box(700, 5, 424, 52),
        Box(1450, 5, 424, 52),
        Box(0, 980, 44, 44),
        Box(1870, 980, 44, 44),
        Box(100, 300, 1700, 60),
        Box(100, 900, 1700, 60),
    ],
)
def test_the_card_is_beside_its_target_and_does_not_cover_it(target: Box) -> None:
    card = place_card(SCREEN, target)
    assert card[2:] == CARD
    assert _inside(card, SCREEN) and not _overlap(card, target)


def test_the_card_without_a_target_is_in_the_middle() -> None:
    assert place_card(SCREEN) == Box(748, 407, 424, 226)


def test_a_tall_card_still_fits_a_small_screen() -> None:
    small = Box(0, 0, 768, 384)
    card = place_card(small, Box(300, 200, 80, 30), card_height(200))
    assert _inside(card, small) and card.height > CARD[1]


def test_the_reticle_surrounds_its_target() -> None:
    assert place_reticle(Box(100, 100, 200, 60)) == Box(87, 87, 226, 86)
    assert place_reticle(Box(100, 100, 10, 10)) == Box(70, 75, 70, 60)
    assert place_reticle(Box(0, 0, 2000, 1000))[2:] == (440, 190)


# A screen at 150 % on the left of one at 100 %. Qt gives both corners in physical pixels.
_MIXED = [(Box(0, 0, 1280, 720), 1.5), (Box(1920, 0, 1920, 1080), 1.0)]


@pytest.mark.parametrize(
    ("physical", "logical"),
    [
        ((150, 300, 300, 60), Box(100, 200, 200, 40)),
        ((1800, 0, 90, 90), Box(1200, 0, 60, 60)),
        ((1920, 0, 300, 60), Box(1920, 0, 300, 60)),
        ((2000, 500, 300, 60), Box(2000, 500, 300, 60)),
        # Outside every screen: the nearest one counts.
        ((-150, 0, 30, 30), Box(-100, 0, 20, 20)),
    ],
)
def test_physical_pixels_are_scaled_by_their_own_screen(
    physical: tuple[int, int, int, int], logical: Box
) -> None:
    assert scale_down(*physical, _MIXED) == logical


def test_a_screen_left_of_the_main_one() -> None:
    screens = [(Box(0, 0, 1920, 1080), 1.0), (Box(-2560, 100, 1280, 720), 2.0)]
    assert scale_down(-2560 + 200, 100 + 50, 100, 80, screens) == Box(-2460, 125, 50, 40)
