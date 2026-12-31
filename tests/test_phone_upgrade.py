"""Library's ⬆ Upgrade for the desktop app (app/services/phone/upgrade.py, `POST /v1/releases` with
`"kind": "upgrade"` in downloads.py): only a Plex film below 1080p, only 1080p and 4K releases, chosen
by hand and grabbed through `/v1/grab`. A fake Plex list and fake sources; nothing reaches a network
or a torrent program."""

from __future__ import annotations

from typing import Any

from app.models import GrabTarget, MediaType
from app.models.plex import PlexTitle
from app.services.phone.upgrade import upgradable
from tests.test_phone_downloads import DownloadsCase

DUNE = 438631
DUNE_TARGET = GrabTarget(media_type=MediaType.MOVIE, media_id=DUNE)
UPGRADE = {"kind": "upgrade", "id": DUNE}


def plex_film(resolution: str | None, tmdb_id: int | None = DUNE, **fields: Any) -> PlexTitle:
    return PlexTitle(
        kind="movie", key="1", title="Dune", year=2021, resolution=resolution, tmdb_id=tmdb_id,
        imdb_id="tt1160419", **fields,
    )


class UpgradeCase(DownloadsCase):
    async def asyncSetUp(self) -> None:
        self.titles: list[PlexTitle] = [plex_film("720p")]
        self.folders: list[PlexTitle] = []
        await super().asyncSetUp()

    def use_indexers(self, *indexers: Any, **options: Any) -> None:
        super().use_indexers(*indexers, **options)

        async def titles() -> list[PlexTitle]:
            return list(self.titles)

        async def folders() -> list[PlexTitle]:
            return list(self.folders)

        self.service._upgrades = upgradable(titles, folders)

    async def releases(self) -> list[dict[str, Any]]:
        reply = await self.post("/v1/releases", UPGRADE)
        self.assertEqual(reply.status, 200, reply.body)
        items: list[dict[str, Any]] = reply.body["releases"]
        return items


def folder_film(resolution: str | None, tmdb_id: int | None = DUNE) -> PlexTitle:
    return PlexTitle(
        kind="movie", key=f"folder:movie:{tmdb_id}", title="Dune", year=2021, resolution=resolution,
        tmdb_id=tmdb_id, imdb_id="tt1160419",
    )


class FolderUpgradeTests(UpgradeCase):
    """A film only the user's own folders have (2026-12-18): their file's resolution counts as Plex's."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.titles = []
        self.folders = [folder_film("720p")]

    async def test_a_folder_film_below_1080p_is_upgraded_as_plexs_is(self) -> None:
        self.use_sources(
            self.good("Dune.2021.720p.WEB.x264-GROUP", h=1),
            self.good("Dune.2021.2160p.WEB.x265-GROUP", h=3, size=9000 * 1024 * 1024),
        )
        items = await self.releases()
        self.assertEqual([(one["title"], one["quality"]) for one in items],
                         [("Dune.2021.2160p.WEB.x265-GROUP", "4K")])
        reply = await self.post("/v1/grab", {"ref": items[0]["ref"]})
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.assertEqual(self.grabs.grab.await_args.args[1], DUNE_TARGET)  # as any film download

    async def test_the_search_is_made_from_the_folder_titles_name_year_and_imdb_id(self) -> None:
        film = await upgradable(lambda: self._none(), lambda: self._folders())(DUNE)
        assert film is not None
        self.assertEqual((film.movie.title, film.movie.year, film.imdb_id), ("Dune", 2021, "tt1160419"))

    async def _none(self) -> list[PlexTitle]:
        return []

    async def _folders(self) -> list[PlexTitle]:
        return list(self.folders)

    async def test_only_below_1080p_with_a_tmdb_id_and_a_known_quality(self) -> None:
        for folders in (
            [folder_film("1080p")], [folder_film("4K")], [folder_film(None)],
            [folder_film("SD", tmdb_id=1)], [],
        ):
            with self.subTest(folders=folders):
                self.folders = folders
                reply = await self.post("/v1/releases", UPGRADE)
                self.assertEqual((reply.status, reply.body["error"]), (410, "no_longer_there"))
        self.folders = [folder_film("SD")]
        self.use_sources(self.good("Dune.2021.1080p.WEB.x264-GROUP", h=2))
        self.assertEqual(len(await self.releases()), 1)

    async def test_a_film_plex_has_too_is_plexs_alone(self) -> None:
        self.titles = [plex_film("1080p")]  # Plex has it well; the folder copy's 720p doesn't count
        reply = await self.post("/v1/releases", UPGRADE)
        self.assertEqual(reply.status, 410)
        self.titles = [plex_film("720p")]  # Plex's own copy below 1080p: as before
        self.folders = []
        self.use_sources(self.good("Dune.2021.1080p.WEB.x264-GROUP", h=2))
        self.assertEqual(len(await self.releases()), 1)

    async def test_a_folder_show_is_never_upgraded(self) -> None:
        self.folders = [folder_film("720p").model_copy(update={"kind": "show"})]
        reply = await self.post("/v1/releases", UPGRADE)
        self.assertEqual(reply.status, 410)

    async def test_without_a_folder_source_it_is_as_before(self) -> None:
        self.service._upgrades = upgradable(self._none)
        reply = await self.post("/v1/releases", UPGRADE)
        self.assertEqual(reply.status, 410)


class UpgradeTests(UpgradeCase):
    async def test_only_1080p_and_4k_with_their_quality(self) -> None:
        self.use_sources(
            self.good("Dune.2021.720p.WEB.x264-GROUP", h=1, seeders=900),
            self.good("Dune.2021.1080p.WEB.x264-GROUP", h=2, seeders=50),
            self.good("Dune.2021.2160p.WEB.x265-GROUP", h=3, seeders=20, size=9000 * 1024 * 1024),
        )
        items = await self.releases()
        self.assertEqual(
            sorted((item["title"], item["quality"]) for item in items),
            [("Dune.2021.1080p.WEB.x264-GROUP", "1080p"), ("Dune.2021.2160p.WEB.x265-GROUP", "4K")],
        )
        self.assertEqual(
            set(items[0]) - {"reason"},  # Upgrade is /v1/releases: the same item, plus its quality
            {"ref", "title", "source", "size_bytes", "seeders", "leechers", "published_at", "recommended",
             "quality", "site", "version", "speed", "tags", "warnings", "had"},  # facts: 2026-12-29
        )

    async def test_the_hidden_ones_too_are_1080p_or_4k(self) -> None:
        self.use_sources(
            self.good("Arrival.2016.720p.WEB.x264-GROUP", h=1),
            self.good("Arrival.2016.1080p.WEB.x264-GROUP", h=2),
        )
        reply = await self.post("/v1/releases", UPGRADE)
        self.assertEqual(
            [(item["title"], item["quality"]) for item in reply.body["hidden"]],
            [("Arrival.2016.1080p.WEB.x264-GROUP", "1080p")],
        )

    async def test_the_chosen_one_is_grabbed(self) -> None:
        self.use_sources(self.good("Dune.2021.1080p.WEB.x264-GROUP", h=2))
        (item,) = await self.releases()
        reply = await self.post("/v1/grab", {"ref": item["ref"]})
        self.assertEqual(reply.body["outcome"], "grabbed", reply.body)
        self.assertEqual(self.grabs.grab.await_args.args[1], DUNE_TARGET)

    async def test_only_a_film_plex_has_below_1080p(self) -> None:
        for titles in (
            [plex_film("1080p")],
            [plex_film("4K")],
            [plex_film(None)],  # an unknown quality never counts
            [plex_film("SD", tmdb_id=1)],
            [],
        ):
            with self.subTest(titles=titles):
                self.titles = titles
                reply = await self.post("/v1/releases", UPGRADE)
                self.assertEqual((reply.status, reply.body["error"]), (410, "no_longer_there"))
        self.titles = [plex_film("SD")]
        self.use_sources(self.good("Dune.2021.1080p.WEB.x264-GROUP", h=2))
        self.assertEqual(len(await self.releases()), 1)

    async def test_nothing_better_says_so(self) -> None:
        self.use_sources(self.good("Dune.2021.720p.WEB.x264-GROUP", h=1))
        reply = await self.post("/v1/releases", UPGRADE)
        self.assertEqual(reply.body["releases"], [])
        self.assertIn("Dune", reply.body["message"])

    async def test_a_tap_doesnt_upgrade_by_itself(self) -> None:
        reply = await self.post("/v1/download", UPGRADE)
        self.assertEqual(reply.status, 400)
        self.grabs.grab.assert_not_awaited()
