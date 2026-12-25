"""One folding for names (stdlib only): accents and the letters Unicode does not split.

"Amélie" is "Amelie" and "Æon Flux" is "Aeon Flux" wherever a title is compared with a release or
task name (`subtitle_files.normalize`, search's `normalize_text`, the folder library). NFD takes the
accents off; `SPECIAL` covers what NFD leaves whole (Æ Œ Ø ß Ł Đ Ð Þ ı …). Other scripts are left as
they are, so a Cyrillic or CJK name never turns into something it is not.
"""

from __future__ import annotations

import unicodedata

SPECIAL = str.maketrans({
    "Æ": "Ae", "æ": "ae", "Œ": "Oe", "œ": "oe", "Ĳ": "IJ", "ĳ": "ij",
    "Ø": "O", "ø": "o", "ß": "ss", "ẞ": "SS",
    "Ł": "L", "ł": "l", "Đ": "D", "đ": "d", "Ð": "D", "ð": "d",
    "Þ": "Th", "þ": "th", "ı": "i", "Ħ": "H", "ħ": "h", "Ŧ": "T", "ŧ": "t",
})


def fold_special(text: str) -> str:
    """Only the letters NFD leaves whole ("Æon" -> "Aeon")."""
    return text.translate(SPECIAL)


def fold_letters(text: str) -> str:
    """`text` without accents and with the special letters spelled out (case is kept)."""
    decomposed = unicodedata.normalize("NFD", fold_special(text))
    return "".join(char for char in decomposed if not unicodedata.combining(char))
