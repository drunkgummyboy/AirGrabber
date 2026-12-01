"""The queue's preset card's option buttons and a preset's extras by name: the window's card
(app/forge/ui/queue_parts.py re-exports them) and the app's (app/forge/core/hand_queue.py's
`card_options`) show the same ones. Settings › Naming reads `OPTION_LABELS`."""

from __future__ import annotations

from dataclasses import dataclass

from app.i18n import N_

# A preset's extras by their own names (Settings › Naming shows them).
OPTION_LABELS: dict[str, str] = {
    "move_to_library": N_("Move to library folder"),
    "movie_poster": N_("Movie poster"),
    "series_poster": N_("Series poster"),
    "season_poster": N_("Season posters"),
    "trailer": N_("Trailer"),
    "clean_junk": N_("Clean junk"),
    "prune_empty": N_("Remove empty folders"),
    "subtitles": N_("Subtitles"),
    "quality_in_name": N_("Quality in the file name"),
    "nfo": N_("NFO files"),
    "backdrop": N_("Background picture (fanart)"),
}

SUBTITLES_OPTION = "subtitles"  # shown only while this version has a key
QUALITY_OPTION = "quality_in_name"  # its button shows whether the rule has the code


@dataclass(frozen=True, slots=True)
class OptionButtonSpec:
    """An option button of the preset card: its name, its explanation (the tooltip) and the
    preset option it switches for shows and for films (None: not for that kind)."""

    name: str
    tip: str
    series: str | None
    movies: str | None


MOVE = N_("Move")

EXTRAS = N_("Extras")

TIDY_UP = N_("Tidy up")

MOVE_BUTTON = N_("To library folder")

MOVE_TIP = N_(
    "After forging, the files go to your Series or Movies folder. Off: they are only renamed, "
    "where they are."
)

MOVE_ALWAYS_TIP = N_("Downloads MediaForge finds always move to your library folder.")

NO_LIBRARY_FOLDER = N_("{n} file wasn't forged: choose its library folder in Settings › Folders.")

NO_LIBRARY_FOLDERS = N_(
    "{n} files weren't forged: choose their library folder in Settings › Folders."
)

NAME_GROUP = N_("Name")

OPTION_GROUPS: tuple[tuple[str, tuple[OptionButtonSpec, ...]], ...] = (
    (
        MOVE,
        (OptionButtonSpec(MOVE_BUTTON, MOVE_TIP, "move_to_library", "move_to_library"),),
    ),
    (
        NAME_GROUP,
        (
            OptionButtonSpec(
                N_("Quality"),
                N_(
                    "Adds the quality the current file name mentions, like 1080p H.265, to the "
                    "new name"
                ),
                QUALITY_OPTION,
                QUALITY_OPTION,
            ),
        ),
    ),
    (
        EXTRAS,
        (
            OptionButtonSpec(
                N_("Poster"),
                N_("Saves the film or show poster next to the files"),
                "series_poster",
                "movie_poster",
            ),
            OptionButtonSpec(
                N_("Season posters"), N_("One poster per season folder"), "season_poster", None
            ),
            OptionButtonSpec(
                N_("Trailer"), N_("Downloads the trailer next to the files"), "trailer", "trailer"
            ),
            OptionButtonSpec(
                N_("Subtitles"),
                N_("Gets a subtitle per chosen language right after the rename, named to match"),
                SUBTITLES_OPTION,
                SUBTITLES_OPTION,
            ),
            OptionButtonSpec(
                N_("Background"),
                N_("Saves the film's or show's background picture (fanart) with the files"),
                "backdrop",
                "backdrop",
            ),
            OptionButtonSpec(
                N_("NFO"),
                N_("Saves an NFO file with the title, year and summary, for Kodi and Jellyfin"),
                "nfo",
                "nfo",
            ),
        ),
    ),
    (
        TIDY_UP,
        (
            OptionButtonSpec(
                N_("Clean junk"),
                N_("Removes sample files, .nfo and .txt left by the release"),
                "clean_junk",
                "clean_junk",
            ),
            OptionButtonSpec(
                N_("Empty folders"),
                N_("After moving, deletes folders that are left empty"),
                "prune_empty",
                "prune_empty",
            ),
        ),
    ),
)
