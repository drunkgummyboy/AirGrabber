"""A title the person had AirGrabber delete from their library on purpose (owner 2026-12-28; contract
docs/companion/2026-12-28-delete-files-contract.md §2.3). Ids and numbers only: no name, no path."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class DeletedMark(BaseModel):
    """One film or episode (a double episode names `episode_end`) deleted on purpose: never "missing", never "due",
    never fetched again by itself, until it is put back or the person downloads it themselves."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["movie", "episode"]
    tmdb_id: int  # the film's or the show's
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None

    def numbers(self) -> range:
        """The episode numbers it covers (a double episode two or more); empty for a film."""
        if self.kind != "episode" or self.episode is None:
            return range(0)
        last = self.episode_end if self.episode_end is not None and self.episode_end > self.episode else self.episode
        return range(self.episode, last + 1)
