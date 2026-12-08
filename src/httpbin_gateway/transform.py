import json
import re
from collections.abc import Mapping
from typing import Final

from pydantic import JsonValue

# Markup that must stay byte-for-byte: comments, <script>/<style> bodies, any tag with
# its attributes. Only the text between them is rewritten.
_MARKUP: Final = re.compile(
    r"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>|<[^>]*>",
    re.DOTALL | re.IGNORECASE,
)


def mark_word(html: str, word: str, marker: str = "#") -> str:
    """Wrap every standalone occurrence of ``word`` in the visible text of ``html``.

    ``so`` becomes ``#so#``; ``also``, ``soul`` and ``So`` stay as they are.
    """
    pattern = re.compile(rf"\b{re.escape(word)}\b")
    replacement = f"{marker}{word}{marker}"
    parts: list[str] = []
    position = 0
    for markup in _MARKUP.finditer(html):
        parts.append(pattern.sub(replacement, html[position : markup.start()]))
        parts.append(markup.group())
        position = markup.end()
    parts.append(pattern.sub(replacement, html[position:]))
    return "".join(parts)


def to_form_fields(payload: Mapping[str, JsonValue]) -> dict[str, str]:
    """Flatten a JSON object into form fields, which is what httpbin reports as ``form``.

    Strings go as they are; numbers, booleans, null, arrays and objects go as compact JSON.
    Raises ``ValueError`` for NaN and Infinity, which have no JSON form.
    """
    return {
        key: value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        for key, value in payload.items()
    }
