"""Paste a magnet link on the Downloads page (owner 2026-12-28; docs/companion/2026-12-28-add-magnet-contract.md):
the strict check, where the link goes, the magnet guard watching it (also after a restart, with no history row)
and the refusals. Fake torrent programs and a fake opener: never a real program, link or network."""

from __future__ import annotations

import base64
import json
import logging
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app.models import DownloadMode, TorrentApp
from app.services.magnet_paste import (
    MAX_LINK,
    MagnetPaste,
    PastedMagnets,
    PasteRefused,
    looks_like_film,
    parse_magnet,
)
from app.services.program_guard import WATCH_FOR
from app.services.remote import ReleaseRefused
from tests.test_program_guard import PROGRAM_FILE, TASK_NAME, Clock, GuardTestCase

HEX = "a1" * 20
BASE32 = base64.b32encode(bytes.fromhex(HEX)).decode()
PASSKEY = "TRACKERPASSKEY123"
LINK = (
    f"magnet:?xt=urn:btih:{HEX}&dn=Some.Show.S01E02.1080p.WEB&tr=https%3A%2F%2Ftracker.example%2F{PASSKEY}%2Fannounce"
)
FILM_LINK = f"magnet:?xt=urn:btih:{HEX}&dn=Dune.2021.2160p.WEB-DL"


class ParseTests(unittest.TestCase):
    def test_a_link_with_a_hex_hash_and_a_name(self) -> None:
        found = parse_magnet(LINK)
        assert found is not None
        self.assertEqual((found.info_hash, found.name), (HEX, "Some.Show.S01E02.1080p.WEB"))

    def test_a_base32_hash_is_the_same_hash_and_the_scheme_and_key_any_case(self) -> None:
        found = parse_magnet(f"  MAGNET:?XT=urn:btih:{BASE32}\n")
        assert found is not None
        self.assertEqual((found.info_hash, found.name), (HEX, None))

    def test_the_name_is_decoded_cleaned_and_kept_short(self) -> None:
        found = parse_magnet(f"magnet:?xt=urn:btih:{HEX}&dn=Dune+%282021%29%0A%00x")
        assert found is not None
        self.assertEqual(found.name, "Dune (2021) x")
        long = parse_magnet(f"magnet:?xt=urn:btih:{HEX}&dn={'a' * 900}")
        assert long is not None and long.name is not None
        self.assertLessEqual(len(long.name), 200)

    def test_a_hybrid_link_counts_by_its_v1_hash(self) -> None:
        v2 = "1220" + "ab" * 32
        found = parse_magnet(f"magnet:?xt=urn:btmh:{v2}&xt=urn:btih:{HEX}")
        assert found is not None
        self.assertEqual(found.info_hash, HEX)

    def test_what_is_not_a_usable_magnet(self) -> None:
        v2 = "1220" + "ab" * 32
        bad: dict[str, object] = {
            "nothing": "",
            "a web link": f"https://example.org/?xt=urn:btih:{HEX}",
            "a file": r"C:\Users\x\a.torrent",
            "no xt": "magnet:?dn=Dune",
            "a short hash": "magnet:?xt=urn:btih:abcdef",
            "a hash that is not hex": "magnet:?xt=urn:btih:" + "zz" * 20,
            "only a v2 hash": f"magnet:?xt=urn:btmh:{v2}",
            "a space inside": f"magnet:?xt=urn:btih:{HEX}&dn=a b",
            "a new line inside": f"magnet:?xt=urn:btih:{HEX}\n&dn=ab",
            "a control character": f"magnet:?xt=urn:btih:{HEX}&dn=a\x07b",
            "a quote": f'magnet:?xt=urn:btih:{HEX}&dn="x"',
            "an angle bracket": f"magnet:?xt=urn:btih:{HEX}&dn=<x>",
            "a caret": f"magnet:?xt=urn:btih:{HEX}&dn=a^b",
            "a pipe": f"magnet:?xt=urn:btih:{HEX}&dn=a|b",
            "too long": f"magnet:?xt=urn:btih:{HEX}&tr={'a' * MAX_LINK}",
            "not a text": None,
            "a number": 5,
        }
        for what, link in bad.items():
            self.assertIsNone(parse_magnet(link), what)


class FilmTests(unittest.TestCase):
    def test_only_a_name_that_is_clearly_a_film_goes_to_the_films_place(self) -> None:
        for name in ("Dune.2021.2160p.WEB-DL", "Dune (2021) 1080p BluRay", "The.Matrix.1999.REMASTERED.1080p"):
            self.assertTrue(looks_like_film(name), name)
        for other in (
            None,
            "",
            "Some.Show.S01E02.1080p.WEB",
            "Some Show 2021 S02",
            "Some.Show.2021.1x03.720p",
            "Some Show Season 2 Complete 2021",
            "Dune.Part.Two.1080p",  # no year: not clearly a film
            "Some.Show.2021.Complete.Series",
        ):
            self.assertFalse(looks_like_film(other), other)


class LedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "pasted-magnets.json"
        self.clock = Clock()
        self.ledger = PastedMagnets(self.path, now=self.clock)

    def test_what_was_pasted_lasts_a_day_and_survives_a_restart(self) -> None:
        self.ledger.add(HEX)
        self.clock.advance(3600)
        self.assertEqual(PastedMagnets(self.path, now=self.clock).recent(), [(HEX, self.clock.now - timedelta(hours=1))])
        self.clock.advance(WATCH_FOR.total_seconds())
        self.assertEqual(PastedMagnets(self.path, now=self.clock).recent(), [])

    def test_the_file_holds_hashes_and_times_only(self) -> None:
        self.ledger.add(HEX)
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(sorted(json.loads(text)), ["hashes"])
        for secret in ("magnet", "tracker", PASSKEY, "Some.Show"):
            self.assertNotIn(secret, text)

    def test_a_hash_pasted_again_is_there_once_and_only_the_newest_fifty_stay(self) -> None:
        self.ledger.add(HEX)
        self.ledger.add(HEX)
        self.assertEqual(len(self.ledger.recent()), 1)
        for n in range(80):
            self.ledger.add(f"{n:040x}")
        self.assertEqual(len(self.ledger.recent()), 50)
        self.assertEqual(self.ledger.recent()[0][0], f"{79:040x}")  # newest first

    def test_a_broken_file_is_an_empty_ledger_and_a_write_that_fails_is_no_error(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(PastedMagnets(self.path, now=self.clock).recent(), [])
        self.path.write_text(json.dumps({"hashes": [{"hash": 5, "at": "x"}, "no", {"hash": HEX}]}), encoding="utf-8")
        self.assertEqual(PastedMagnets(self.path, now=self.clock).recent(), [])
        blocked = PastedMagnets(self.path.parent, now=self.clock)  # a folder where the file should be
        blocked.add(HEX)  # no error: the guard just can't pick it up after a restart


class PasteCase(GuardTestCase):
    """A real DownloadService and magnet guard on a fake torrent program (test_program_guard.py's)."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.opened: list[str] = []
        self.app: TorrentApp | None = TorrentApp(name="qBittorrent")
        self.downloads = type(self.downloads)(
            self.http, self.db.history, self.settings, self.remote, self.downloads._torrent_cache,
            find_app=lambda: self.app, opener=self.opened.append,
        )
        self.guard._downloads = self.downloads
        self.downloads.subscribe_magnets(self.guard.watch)
        self.heard = 0
        self.downloads.subscribe(self.listener)
        self.windows = True
        self.ledger_path = self.ledger_file()
        self.ledger = PastedMagnets(self.ledger_path, now=self.clock)
        self.guard.use_pasted(self.ledger)
        self.paste = MagnetPaste(
            self.downloads, self.settings, self.remote, self.ledger, on_windows=lambda: self.windows
        )

    def ledger_file(self) -> Path:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name) / "pasted-magnets.json"

    def listener(self) -> None:
        self.heard += 1

    async def refused(self, link: object) -> PasteRefused:
        with self.assertRaises(PasteRefused) as raised:
            await self.paste.add(link)
        return raised.exception


class SendTests(PasteCase):
    async def test_a_link_goes_to_the_program_and_the_name_comes_back(self) -> None:
        self.assertEqual(await self.paste.add(LINK), "Some.Show.S01E02.1080p.WEB")
        self.assertEqual(self.program.magnets, [LINK])
        self.assertEqual(self.opened, [])

    async def test_without_a_name_the_answer_has_none(self) -> None:
        self.assertIsNone(await self.paste.add(f"magnet:?xt=urn:btih:{HEX}"))

    async def test_the_guard_watches_it_and_the_page_looks_again(self) -> None:
        await self.paste.add(LINK)
        self.assertEqual(self.guard.watching, {HEX})
        self.assertEqual(self.heard, 1)  # the Downloads page's `after_grab` is a listener of this
        self.assertEqual(len(self.ledger.recent()), 1)

    async def test_no_history_row_is_written(self) -> None:
        await self.paste.add(LINK)
        self.assertEqual(await self.db.history.every_grab(), [])

    async def test_a_film_goes_to_the_films_place_and_the_rest_to_the_usual_one(self) -> None:
        moves: list[bool] = []

        async def add_magnet(magnet: str, *, movie: bool = False) -> None:
            moves.append(movie)

        self.program.add_magnet = add_magnet  # type: ignore[method-assign]
        await self.paste.add(FILM_LINK)
        await self.paste.add(LINK.replace(HEX, "b2" * 20))
        self.assertEqual(moves, [True, False])

    async def test_folder_mode_sends_it_to_the_program_too_and_needs_one(self) -> None:
        await self.settings.update(download_mode=DownloadMode.FOLDER)
        self.assertTrue(self.paste.available)
        await self.paste.add(LINK)
        self.assertEqual(self.program.magnets, [LINK])
        await self.settings.update(remote_url="", remote_username="", remote_password="")
        self.assertFalse(self.paste.available)
        refused = await self.refused(f"magnet:?xt=urn:btih:{'c3' * 20}")
        self.assertEqual(refused.kind, "no_program")

    async def test_a_program_that_is_not_set_up_is_no_program_and_nothing_goes(self) -> None:
        await self.settings.update(remote_url="", remote_username="", remote_password="")
        self.assertFalse(self.paste.available)
        refused = await self.refused(LINK)
        self.assertEqual(refused.kind, "no_program")
        self.assertIn("isn't set up", refused.text)
        self.assertEqual(self.program.magnets, [])


class AppModeTests(PasteCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.settings.update(download_mode=DownloadMode.APP)

    async def test_the_checked_link_is_handed_to_windows_and_nothing_is_watched(self) -> None:
        self.assertTrue(self.paste.available)
        self.assertEqual(await self.paste.add(LINK), "Some.Show.S01E02.1080p.WEB")
        self.assertEqual(self.opened, [LINK])
        self.assertEqual(self.program.magnets, [])
        self.assertEqual((self.guard.watching, self.ledger.recent()), (frozenset(), []))
        self.assertEqual(self.heard, 1)

    async def test_what_is_no_magnet_never_reaches_windows(self) -> None:
        for link in (f"https://example.org/{HEX}", f"magnet:?xt=urn:btih:{HEX}&dn=a b", "C:\\Windows\\notepad.exe"):
            refused = await self.refused(link)
            self.assertEqual(refused.kind, "not_magnet", link)
        self.assertEqual(self.opened, [])

    async def test_no_torrent_program_or_not_windows_is_no_program(self) -> None:
        self.app = None
        self.assertEqual((await self.refused(LINK)).kind, "no_program")
        self.app = TorrentApp(name="qBittorrent")
        self.windows = False
        self.assertFalse(self.paste.available)
        self.assertEqual((await self.refused(LINK)).kind, "no_program")
        self.assertEqual(self.opened, [])

    async def test_a_program_that_cannot_open_it_is_a_failure_with_a_sentence(self) -> None:
        def broken(link: str) -> None:
            raise OSError(2, "No application is associated")

        self.downloads._opener = broken
        refused = await self.refused(LINK)
        self.assertEqual(refused.kind, "failed")
        self.assertNotIn(PASSKEY, refused.text)


class RefusalTests(PasteCase):
    async def test_not_a_magnet(self) -> None:
        for link in ("", "hello", None, 5, f"magnet:?xt=urn:btih:{HEX}&dn=a b"):
            self.assertEqual((await self.refused(link)).kind, "not_magnet", repr(link))
        self.assertEqual((self.program.magnets, self.heard), ([], 0))

    async def test_what_the_program_has_is_already_there(self) -> None:
        self.program.has(HEX)
        refused = await self.refused(LINK)
        self.assertEqual(refused.kind, "already_there")
        self.assertIn("qBittorrent", refused.text)
        self.assertEqual((self.program.magnets, self.heard, self.ledger.recent()), ([], 0, []))

    async def test_another_hash_in_the_program_is_not_it(self) -> None:
        self.program.has("d4" * 20)
        await self.paste.add(LINK)
        self.assertEqual(self.program.magnets, [LINK])

    async def test_a_release_that_held_a_program_is_refused_for_good(self) -> None:
        await self.settings.update(refused_hashes=(HEX,))
        refused = await self.refused(LINK.upper().replace("MAGNET", "magnet"))
        self.assertEqual(refused.kind, "refused")
        self.assertEqual((self.program.magnets, self.heard), ([], 0))

    async def test_a_program_that_does_not_answer_or_turns_it_down_is_a_failure(self) -> None:
        self.program.down = True
        refused = await self.refused(LINK)
        self.assertEqual(refused.kind, "failed")
        self.assertNotIn("192.168", refused.text)  # only a plain sentence, never an address
        self.program.down = False

        async def turned_down(magnet: str, *, movie: bool = False) -> None:
            raise ReleaseRefused("qBittorrent at 192.168.1.20:8080 turned it down.")

        self.program.add_magnet = turned_down  # type: ignore[method-assign]
        refused = await self.refused(LINK)
        self.assertEqual(refused.kind, "failed")
        self.assertEqual((self.guard.watching, self.ledger.recent(), self.heard), (frozenset(), [], 0))

    async def test_nothing_of_the_link_is_logged(self) -> None:
        self.program.has(HEX)
        with self.assertLogs("app", logging.DEBUG) as logs:
            logging.getLogger("app.services.magnet_paste").info("start")
            await self.refused(LINK)
            self.program.tasks.clear()
            await self.paste.add(LINK)
        text = "\n".join(logs.output)
        for secret in (PASSKEY, HEX, "Some.Show", "tracker.example"):
            self.assertNotIn(secret, text)


class GuardTests(PasteCase):
    async def test_a_pasted_magnet_holding_a_program_is_removed_refused_and_told_without_a_title_to_fetch(self) -> None:
        await self.paste.add(LINK)
        self.program.has(HEX, files=("readme.txt", PROGRAM_FILE))
        await self.tick(2)
        self.assertEqual(self.program.removed, [[HEX]])
        self.assertIn(HEX, self.settings.current.refused_hashes)
        self.assertEqual(self.guard.watching, frozenset())
        [caught] = self.caught
        self.assertEqual((caught.title, caught.entry, caught.avoid), (TASK_NAME, None, ()))
        # Pasted again: refused at the door.
        self.assertEqual((await self.refused(LINK)).kind, "refused")

    async def test_a_clean_one_is_let_go(self) -> None:
        await self.paste.add(LINK)
        self.program.has(HEX, files=("Some.Show.S01E02.mkv",))
        await self.tick(2)
        self.assertEqual((self.program.removed, self.guard.watching, self.caught), ([], frozenset(), []))

    async def test_after_a_restart_the_last_day_is_watched_again_from_the_ledger(self) -> None:
        await self.paste.add(LINK)
        self.clock.advance(3600)
        later = type(self.guard)(
            self.remote, self.settings, self.db.history, self.downloads, show=self.show, now=self.clock
        )
        later.use_pasted(PastedMagnets(self.ledger_path, now=self.clock))
        self.assertEqual(await later.pick_up(), 1)
        self.assertEqual(later.watching, {HEX})
        self.program.has(HEX, files=(PROGRAM_FILE,))
        await later.check_due()
        self.assertEqual(self.program.removed, [[HEX]])

    async def test_a_ledger_older_than_a_day_or_a_refused_hash_is_not_watched(self) -> None:
        await self.paste.add(LINK)
        self.clock.advance(WATCH_FOR.total_seconds() + 1)
        fresh = type(self.guard)(
            self.remote, self.settings, self.db.history, self.downloads, show=self.show, now=self.clock
        )
        fresh.use_pasted(PastedMagnets(self.ledger_path, now=self.clock))
        self.assertEqual(await fresh.pick_up(), 0)
        self.clock.now -= timedelta(hours=2)
        await self.settings.update(refused_hashes=(HEX,))
        self.assertEqual(await fresh.pick_up(), 0)

    async def test_a_guard_without_a_ledger_picks_up_as_before(self) -> None:
        plain = type(self.guard)(
            self.remote, self.settings, self.db.history, self.downloads, show=self.show, now=self.clock
        )
        self.assertEqual(await plain.pick_up(), 0)

