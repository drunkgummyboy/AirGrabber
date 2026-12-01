"""What Settings › Naming and the app's naming page share: the names languages (TMDB's codes) and
the sample episode and film a preset's format is shown on. Models only (no core, no Tk), so the
Settings window can import it at its start (INTEGRATION.md 3.6)."""

from __future__ import annotations

from app.forge.models.media import MatchState, MediaKind, ParsedMedia, ResolvedMedia, TypeHint
from app.i18n import N_

# MediaForge's names languages (TMDB's codes), en-US by default.
LANGUAGES: tuple[str, ...] = (
    "en-US",
    "en-GB",
    "nl-NL",
    "de-DE",
    "fr-FR",
    "es-ES",
    "it-IT",
    "pt-BR",
    "sv-SE",
)
LANGUAGE_NAMES: dict[str, str] = {
    "en-US": N_("English (US)"),
    "en-GB": N_("English (UK)"),
    "nl-NL": N_("Dutch"),
    "de-DE": N_("German"),
    "fr-FR": N_("French"),
    "es-ES": N_("Spanish"),
    "it-IT": N_("Italian"),
    "pt-BR": N_("Portuguese (Brazil)"),
    "sv-SE": N_("Swedish"),
}

DEFAULT_FORMAT = "{ny}"  # an empty format names a file by its name (year)
SAMPLE_EXTENSION = ".mkv"
SAMPLE_EPISODE = ResolvedMedia(
    parsed=ParsedMedia(
        source_name="sample.mkv",
        kind=MediaKind.EPISODE,
        title="VisionQuest",
        season=1,
        episode=2,
        quality="1080p H.265",
    ),
    title="VisionQuest",
    year=2026,
    episode_title="Theseus",
    match_state=MatchState.CONFIDENT,
)
SAMPLE_MOVIE = ResolvedMedia(
    parsed=ParsedMedia(
        source_name="sample.mkv", kind=MediaKind.MOVIE, title="Dune Part Two", quality="1080p H.265"
    ),
    title="Dune Part Two",
    year=2024,
    episode_title=None,
    match_state=MatchState.CONFIDENT,
)
SAMPLES: dict[TypeHint, tuple[ResolvedMedia, ...]] = {
    TypeHint.AUTO: (SAMPLE_EPISODE, SAMPLE_MOVIE),  # Auto names both kinds
    TypeHint.MOVIE: (SAMPLE_MOVIE,),
    TypeHint.TV: (SAMPLE_EPISODE,),
}
