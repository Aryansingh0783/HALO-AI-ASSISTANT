"""What every voice does with a text before it speaks."""

import re

# Brackets are removed as well because espeak-ng reads [[...]] as raw phonemes.
_MARKUP = re.compile(r"^\s*#+\s|[*`\[\]<>~]+", re.M)


def speakable(text: str) -> str:
    return " ".join(_MARKUP.sub("", text).replace("_", " ").replace("|", " ").split())
