"""A language's base code (stdlib only): "eng" -> "en", "pt-BR" -> "pt", lower case. The ISO 639-2 names video
files and Plex use, mapped to the two-letter codes Settings › Subtitles has (the same table as
`app/forge/core/file_check.py`'s, which stays MediaForge's own)."""

from __future__ import annotations

_ISO_639_2 = {
    "eng": "en", "dut": "nl", "nld": "nl", "ger": "de", "deu": "de", "fre": "fr", "fra": "fr",
    "spa": "es", "ita": "it", "por": "pt", "swe": "sv", "dan": "da", "nor": "no", "nob": "no",
    "nno": "no", "fin": "fi", "pol": "pl", "cze": "cs", "ces": "cs", "hun": "hu", "rum": "ro",
    "ron": "ro", "gre": "el", "ell": "el", "tur": "tr", "rus": "ru", "ukr": "uk", "ara": "ar",
    "heb": "he", "hin": "hi", "ind": "id", "jpn": "ja", "kor": "ko", "chi": "zh", "zho": "zh",
}  # fmt: skip
NO_LANGUAGE = frozenset({"", "und", "unk", "mul", "zxx", "mis"})


def base_language(code: str | None) -> str:
    """`code`'s base ("" when it names no language: "und", "mul", empty)."""
    text = (code or "").strip().lower()
    base = _ISO_639_2.get(text, text.split("-")[0].split("_")[0])
    return "" if base in NO_LANGUAGE else base
