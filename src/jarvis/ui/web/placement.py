"""Where the floating windows go. Sizes are Hover's, in logical pixels."""

from typing import NamedTuple

BAR_WIDTH = 424
MIN_BAR, MAX_BAR = 316, 640
_MAX_COMPOSE = 680
_MAX_HEIGHT = 520
CARD = (424, 226)
_MAX_CARD = 460
_CARD_LINES = 4
_CARD_LINE = 15.4
LABEL = (380, 74)
_TOP_GAP = 5
_CARD_GAP = 10
_EDGE = 4
_FIXED = {
    "rest": (254, 42),
    "pebble": (44, 44),
    "welcome": (472, 130),
    "controls": (472, 232),
    "setup": (472, 204),
    "expanded": (472, 368),
}
VIEWS = frozenset({"compact", "compose", *_FIXED})


class Box(NamedTuple):
    x: int
    y: int
    width: int
    height: int


def _clamp(value: float, low: float, high: float) -> int:
    return round(max(low, min(high, value)))


def widget_size(
    view: str, bar: int = BAR_WIDTH, width: float | None = None, height: float | None = None
) -> tuple[int, int]:
    """Return the size of a view of the command bar, with the size its page measured if any."""
    if view == "compact":
        return _clamp(width or 184, 100, 332), 72
    if view == "compose":
        return _clamp(width or bar, MIN_BAR, _MAX_COMPOSE), _clamp(height or 52, 52, 208)
    fixed_width, fixed_height = _FIXED[view]
    if view in {"controls", "setup", "expanded"}:
        fixed_width = max(fixed_width, bar)
    if view == "controls" and height:
        fixed_height = _clamp(height, fixed_height, _MAX_HEIGHT)
    return fixed_width, fixed_height


def _inside(x: float, y: float, size: tuple[int, int], area: Box, edge: int = 0) -> Box:
    width, height = size
    right = max(area.x + edge, area.x + area.width - width - edge)
    bottom = max(area.y + edge, area.y + area.height - height - edge)
    return Box(_clamp(x, area.x + edge, right), _clamp(y, area.y + edge, bottom), width, height)


def place_widget(size: tuple[int, int], area: Box, pin: tuple[float, float] | None = None) -> Box:
    """`pin` is the middle of the top edge. Without one, the bar hangs from the top centre."""
    middle, top = pin or (area.x + area.width / 2, area.y + _TOP_GAP)
    return _inside(middle - size[0] / 2, top, size, area)


def card_height(lines: int) -> int:
    """Return how tall the approval card must be to show that many lines of details."""
    return min(_MAX_CARD, round(CARD[1] + max(0, lines - _CARD_LINES) * _CARD_LINE))


def place_card(area: Box, target: Box | None = None, height: int = CARD[1]) -> Box:
    """Put the approval card beside what it is about, or in the middle of the screen."""
    width, height = CARD[0], min(height, area.height - 2 * _EDGE)
    if target is None:
        x, y = area.x + (area.width - width) / 2, area.y + (area.height - height) / 2
    elif target.x + target.width + _CARD_GAP + width <= area.x + area.width - _EDGE:
        x, y = target.x + target.width + _CARD_GAP, target.y
    elif target.x - _CARD_GAP - width >= area.x + _EDGE:
        x, y = target.x - _CARD_GAP - width, target.y
    else:
        x = target.x
        below = target.y + target.height + _CARD_GAP
        fits = below + height <= area.y + area.height - _EDGE
        y = below if fits else target.y - _CARD_GAP - height
    return _inside(x, y, (width, height), area, _EDGE)


def place_reticle(target: Box) -> Box:
    width = _clamp(target.width + 26, 70, 440)
    height = _clamp(target.height + 26, 60, 190)
    return Box(
        round(target.x + (target.width - width) / 2),
        round(target.y + (target.height - height) / 2),
        width,
        height,
    )
