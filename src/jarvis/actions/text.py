"""Which characters may be typed, copied or saved."""

import re
import unicodedata

# These reorder the text around them, so what is shown would differ from what is there.
_BIDI_CONTROLS = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _is_plain(character: str) -> bool:
    return unicodedata.category(character) not in {"Cc", "Cs", "Zl", "Zp"} and not (
        _BIDI_CONTROLS.match(character)
    )


def is_plain_line(text: str) -> bool:
    return all(map(_is_plain, text))


def one_line(text: str) -> str:
    """Replace whatever could break a message into lines, or that cannot be encoded."""
    return "".join(c if _is_plain(c) else "\ufffd" for c in text)


def plain_text(value: str) -> str:
    """Return the text with plain line ends, for use in a validator. Allows tabs."""
    text = value.replace("\r\n", "\n")
    if not is_plain_line(re.sub(r"[\n\t]", "", text)):
        raise ValueError("must be plain text")
    return text
