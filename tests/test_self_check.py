"""The check after an update (app/services/self_check.py): what it repairs quietly, what it leaves alone for good,
what it asks about. Every port is a fake: never winget, the registry or a shortcut."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from app.services import self_check
from app.services.self_check import (
    DESKTOP,
    PLACES,
    PROGRAMS,
    Ports,
    QBITTORRENT,
    STARTUP,
    VLC,
    Busy,
    LinkLook,
    NoSuchItem,
    NotOffered,
    Outcome,
    SelfCheck,
)


class FakePorts:
    def __init__(self) -> None:
        self.vlc = True
        self.qb_expected = False
        self.qb = True
        self.links: dict[str, LinkLook | Exception] = {PROGRAMS: LinkLook.FINE, DESKTOP: LinkLook.ABSENT, STARTUP: LinkLook.ABSENT}
        self.vlc_outcome = Outcome.DONE
        self.vlc_after = True  # VLC is there after the install
        self.qb_outcome = Outcome.DONE
        self.qb_after = True
        self.entry_written = False
        self.open_with_written = False
        self.menu_written = False
        self.made: list[str] = []
        self.repointed: list[str] = []
        self.calls: list[str] = []
        self.fail: set[str] = set()
        self.gate: asyncio.Event | None = None

    def _maybe_fail(self, name: str) -> None:
        self.calls.append(name)
        if name in self.fail:
            raise OSError("boom")

    async def vlc_present(self) -> bool:
        self._maybe_fail("vlc_present")
        return self.vlc

    async def install_vlc(self) -> Outcome:
        self.calls.append("install_vlc")
        if self.gate is not None:
            await self.gate.wait()
        self.vlc = self.vlc_after
        return self.vlc_outcome

    def qbittorrent_expected(self) -> bool:
        return self.qb_expected

    async def qbittorrent_present(self) -> bool:
        self._maybe_fail("qbittorrent_present")
        return self.qb

    async def reinstall_qbittorrent(self) -> Outcome:
        self.calls.append("reinstall_qbittorrent")
        self.qb = self.qb_after
        return self.qb_outcome

    async def look_link(self, place: str) -> LinkLook:
        self._maybe_fail(f"look_{place}")
        answer = self.links[place]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def repoint_link(self, place: str) -> bool:
        self.repointed.append(place)
        return "repoint" not in self.fail

    async def make_start_menu_link(self) -> bool:
        self.made.append(PROGRAMS)
        return "make" not in self.fail

    async def uninstall_entry(self) -> bool:
        return self.entry_written

    async def refresh_open_with(self) -> bool:
        return self.open_with_written

    async def refresh_menu(self) -> bool:
        return self.menu_written


class Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / self_check.FILE
        self.ports = FakePorts()
        self.on = True
        self.told: list[list[str]] = []
        self.changes = 0
        self.now = 1_000_000.0

    def make(self, version: str = "4.3.0") -> SelfCheck:
        check = SelfCheck(
            self.path, version, self.ports, lambda: self.on,
            told=self.told.append, changed=self._changed, clock=lambda: self.now, sleep=self._no_sleep,
        )
        return check

    def _changed(self) -> None:
        self.changes += 1

    @staticmethod
    async def _no_sleep(seconds: float) -> None:
        return None

    async def settle(self, check: SelfCheck) -> None:
        for _ in range(50):
            await asyncio.sleep(0)
            if not check._tasks:
                return
        await asyncio.gather(*check._tasks)

    def saved(self) -> dict[str, object]:
        data: dict[str, object] = json.loads(self.path.read_text(encoding="utf-8"))
        return data

    def items(self, check: SelfCheck) -> dict[str, dict[str, object]]:
        view = check.view()
        assert view is not None
        return {row["id"]: row for row in view["items"]}


class WhenTests(Case):
    async def test_the_first_check_of_a_version_runs_a_minute_after_the_start(self) -> None:
        waited: list[float] = []

        async def sleep(seconds: float) -> None:
            waited.append(seconds)

        check = SelfCheck(self.path, "4.3.0", self.ports, lambda: True, sleep=sleep)
        await check.run()
        self.assertEqual(waited, [60.0])
        self.assertEqual(check.view()["version"], "4.3.0")  # type: ignore[index]

    async def test_a_version_already_checked_is_not_checked_again_at_the_start(self) -> None:
        await self.make().check()
        self.ports.calls.clear()
        await self.make().run()
        self.assertEqual(self.ports.calls, [])

    async def test_a_new_version_is_checked_at_its_first_start(self) -> None:
        await self.make("4.3.0").check()
        self.ports.calls.clear()
        await self.make("4.3.1").run()
        self.assertIn("vlc_present", self.ports.calls)

    async def test_a_copy_that_does_not_apply_does_nothing_and_has_no_view(self) -> None:
        self.on = False
        check = self.make()
        await check.run()
        await check.check()
        self.assertEqual(self.ports.calls, [])
        self.assertIsNone(check.view())
        self.assertFalse(check.available)
        with self.assertRaises(NotOffered):
            check.check_now()

    async def test_check_now_checks_again_whatever_the_version(self) -> None:
        check = self.make()
        await check.check()
        self.ports.vlc = False
        self.assertTrue(check.check_now())
        await self.settle(check)
        self.assertEqual(self.items(check)[VLC]["state"], "missing")

    async def test_check_now_while_one_is_going_says_so(self) -> None:
        check = self.make()
        check._running = True
        self.assertFalse(check.check_now())

    async def test_a_check_that_blows_up_is_logged_and_never_raises(self) -> None:
        check = self.make()

        async def boom() -> None:
            raise RuntimeError("secret text")

        with self.assertLogs("app.services.self_check", "WARNING") as logs:
            await check._guarded(boom())
        self.assertNotIn("secret", "\n".join(logs.output))


class VlcTests(Case):
    async def test_a_vlc_that_is_there_is_listed_as_ok_and_nothing_is_told(self) -> None:
        check = self.make()
        await check.check()
        self.assertEqual(self.items(check), {VLC: {"id": "vlc", "state": "ok", "asked_no": False}})
        self.assertEqual(self.told, [])

    async def test_a_missing_vlc_is_listed_and_told_once(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()
        self.assertEqual(self.items(check)[VLC], {"id": "vlc", "state": "missing", "asked_no": False})
        self.assertEqual(self.told, [["vlc"]])
        await check.check()
        self.assertEqual(self.told, [["vlc"]])  # not again

    async def test_repair_installs_it_and_it_is_ok_after(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()
        check.repair(VLC)
        self.assertEqual(self.items(check)[VLC]["state"], "repairing")
        await self.settle(check)
        self.assertEqual(self.items(check)[VLC]["state"], "ok")  # well again
        self.assertIn("install_vlc", self.ports.calls)

    async def test_what_counts_is_what_is_found_after_not_the_exit_code(self) -> None:
        self.ports.vlc = False
        self.ports.vlc_after = False
        self.ports.vlc_outcome = Outcome.DONE  # winget said fine, VLC is still not there
        check = self.make()
        await check.check()
        check.repair(VLC)
        await self.settle(check)
        self.assertEqual(self.items(check)[VLC]["state"], "failed")

    async def test_a_failed_repair_says_why_in_one_sentence_and_is_not_told_again(self) -> None:
        self.ports.vlc = False
        self.ports.vlc_after = False
        self.ports.vlc_outcome = Outcome.DECLINED
        check = self.make()
        await check.check()
        check.repair(VLC)
        await self.settle(check)
        row = self.items(check)[VLC]
        self.assertEqual(row["state"], "failed")
        self.assertIn("permission", str(row["problem"]))
        self.told.clear()
        await check.check()
        self.assertEqual(self.told, [])
        self.assertEqual(self.items(check)[VLC]["state"], "failed")  # still, until it is well

    async def test_a_second_repair_while_one_goes_is_busy(self) -> None:
        self.ports.vlc = False
        self.ports.gate = asyncio.Event()
        check = self.make()
        await check.check()
        check.repair(VLC)
        with self.assertRaises(Busy):
            check.repair(VLC)
        self.ports.gate.set()
        await self.settle(check)

    async def test_an_item_that_is_not_missing_has_no_repair_and_no_dont_ask(self) -> None:
        check = self.make()
        await check.check()
        with self.assertRaises(NoSuchItem):
            check.repair(VLC)
        with self.assertRaises(NoSuchItem):
            check.dont_ask(VLC)
        with self.assertRaises(NoSuchItem):
            check.repair("something-else")

    async def test_dont_ask_again_is_a_no_that_stays_through_later_checks(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()
        self.told.clear()
        check.dont_ask(VLC)
        self.assertTrue(self.items(check)[VLC]["asked_no"])
        await check.check()
        await self.make().check()  # even after a restart (the file)
        self.assertEqual(self.told, [])
        self.assertTrue(self.items(self.make())[VLC]["asked_no"])

    async def test_a_no_is_forgotten_when_it_is_well_and_asked_once_more_when_it_goes_again(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()
        check.dont_ask(VLC)
        self.ports.vlc = True
        await check.check()
        self.assertEqual(self.items(check)[VLC], {"id": "vlc", "state": "ok", "asked_no": False})
        self.ports.vlc = False
        self.told.clear()
        await check.check()
        self.assertEqual(self.told, [["vlc"]])
        self.assertFalse(self.items(check)[VLC]["asked_no"])

    async def test_repair_after_a_no_is_allowed_and_clears_the_no(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()
        check.dont_ask(VLC)
        check.repair(VLC)
        await self.settle(check)
        self.assertEqual(self.items(check)[VLC], {"id": "vlc", "state": "ok", "asked_no": False})

    async def test_an_unreadable_look_leaves_what_was_known(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()
        self.ports.fail.add("vlc_present")
        self.told.clear()
        await check.check()
        self.assertEqual(self.items(check)[VLC]["state"], "missing")
        self.assertEqual(self.told, [])

    async def test_an_unreadable_look_at_first_says_nothing(self) -> None:
        self.ports.fail.add("vlc_present")
        check = self.make()
        await check.check()
        self.assertEqual(self.items(check), {})
        self.assertEqual(self.told, [])

    async def test_a_repair_that_raises_fails_quietly_by_its_kind(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()

        async def boom() -> Outcome:
            raise OSError("C:\\Users\\Someone\\secret")

        self.ports.install_vlc = boom  # type: ignore[method-assign]
        with self.assertLogs("app.services.self_check", "INFO") as logs:
            check.repair(VLC)
            await self.settle(check)
        self.assertEqual(self.items(check)[VLC]["state"], "failed")
        self.assertNotIn("Someone", "\n".join(logs.output))


class MoreVlcTests(Case):
    async def test_a_no_in_the_file_is_not_asked_even_when_it_was_never_told(self) -> None:
        self.path.write_text(json.dumps({"items": {"vlc": {"state": "missing", "no": True, "told": False}}}), encoding="utf-8")
        self.ports.vlc = False
        await self.make().check()
        self.assertEqual(self.told, [])

    async def test_a_repair_asked_for_after_a_no_takes_the_no_back_even_when_it_fails(self) -> None:
        self.ports.vlc = False
        self.ports.vlc_after = False
        self.ports.vlc_outcome = Outcome.FAILED
        check = self.make()
        await check.check()
        check.dont_ask(VLC)
        check.repair(VLC)
        await self.settle(check)
        row = self.items(check)[VLC]
        self.assertEqual(row["state"], "failed")
        self.assertFalse(row["asked_no"])

    async def test_an_item_the_file_names_but_the_check_does_not_know_has_no_repair(self) -> None:
        self.path.write_text(json.dumps({"items": {"winget": {"state": "missing"}}}), encoding="utf-8")
        check = self.make()
        with self.assertRaises(NoSuchItem):
            check.repair("winget")
        with self.assertRaises(NoSuchItem):
            check.dont_ask("winget")
        self.assertEqual(self.ports.calls, [])

    async def test_after_a_repair_a_new_check_can_start(self) -> None:
        self.ports.vlc = False
        check = self.make()
        await check.check()
        check.repair(VLC)
        await self.settle(check)
        self.assertTrue(check.check_now())
        await self.settle(check)

    async def test_a_copy_whose_own_names_are_not_its_to_repair_looks_only_at_the_programs(self) -> None:
        self.ports.links[PROGRAMS] = LinkLook.BROKEN
        self.ports.links[DESKTOP] = LinkLook.BROKEN
        self.ports.entry_written = True
        self.ports.vlc = False
        check = SelfCheck(self.path, "4.3.0", self.ports, lambda: True, quiet=lambda: False, told=self.told.append)
        await check.check()
        self.assertEqual(self.ports.repointed, [])
        self.assertEqual(self.ports.made, [])
        self.assertEqual(check.view()["repaired"], 0)  # type: ignore[index]
        self.assertEqual(self.items(check)[VLC]["state"], "missing")  # VLC is the PC's, not the copy's
        self.assertEqual(self.told, [["vlc"]])


class QBittorrentTests(Case):
    async def test_a_program_the_person_chose_is_never_looked_at(self) -> None:
        self.ports.qb_expected = False
        self.ports.qb = False
        check = self.make()
        await check.check()
        self.assertNotIn(QBITTORRENT, self.items(check))
        self.assertNotIn("qbittorrent_present", self.ports.calls)

    async def test_ours_and_gone_is_listed_and_told_with_vlc_in_one_message(self) -> None:
        self.ports.qb_expected = True
        self.ports.qb = False
        self.ports.vlc = False
        check = self.make()
        await check.check()
        self.assertEqual(self.items(check)[QBITTORRENT]["state"], "missing")
        self.assertEqual(self.told, [["vlc", "qbittorrent"]])

    async def test_repair_reinstalls_it_never_with_a_clean_start(self) -> None:
        self.ports.qb_expected = True
        self.ports.qb = False
        check = self.make()
        await check.check()
        check.repair(QBITTORRENT)
        await self.settle(check)
        self.assertIn("reinstall_qbittorrent", self.ports.calls)
        self.assertEqual(self.items(check)[QBITTORRENT]["state"], "ok")

    async def test_when_settings_stop_pointing_at_it_the_item_goes(self) -> None:
        self.ports.qb_expected = True
        self.ports.qb = False
        check = self.make()
        await check.check()
        self.ports.qb_expected = False
        await check.check()
        self.assertNotIn(QBITTORRENT, self.items(check))


class ShortcutTests(Case):
    """Only the target of a shortcut that is there is repaired. One that isn't there is never made: it can be one the person
    removed on purpose (or an install without shortcuts), and that can't be told from one that was never made."""

    async def test_a_shortcut_that_is_not_there_is_never_made_in_any_place(self) -> None:
        for place in PLACES:
            with self.subTest(place=place):
                self.ports.links.update({PROGRAMS: LinkLook.FINE, DESKTOP: LinkLook.FINE, STARTUP: LinkLook.FINE})
                self.ports.links[place] = LinkLook.ABSENT
                check = self.make()
                await check.check()
                self.assertEqual(self.ports.made, [])
                self.assertEqual(self.ports.repointed, [])
                self.assertEqual(check.view()["repaired"], 0)  # type: ignore[index]
                self.assertEqual(self.told, [])

    async def test_the_first_check_of_a_pc_with_no_shortcut_at_all_makes_none(self) -> None:
        for place in PLACES:
            self.ports.links[place] = LinkLook.ABSENT
        check = self.make()
        await check.check()
        await self.make("4.3.1").check()
        self.assertEqual((self.ports.made, self.ports.repointed), ([], []))

    async def test_one_that_was_there_and_is_gone_stays_gone(self) -> None:
        await self.make().check()  # it was there
        self.ports.links[PROGRAMS] = LinkLook.ABSENT
        await self.make("4.3.1").check()
        await self.make("4.3.2").check()
        self.assertEqual(self.ports.made, [])

    async def test_the_port_to_make_one_is_gone(self) -> None:
        self.assertFalse(hasattr(Ports, "make_start_menu_link"))

    async def test_a_shortcut_whose_target_is_gone_is_pointed_at_the_right_python_and_nothing_else(self) -> None:
        self.ports.links[PROGRAMS] = LinkLook.BROKEN
        self.ports.links[DESKTOP] = LinkLook.BROKEN
        self.ports.links[STARTUP] = LinkLook.BROKEN
        check = self.make()
        await check.check()
        self.assertEqual(self.ports.repointed, [PROGRAMS, DESKTOP, STARTUP])
        self.assertEqual(check.view()["repaired"], 3)  # type: ignore[index]
        self.assertEqual(self.ports.made, [])

    async def test_only_the_broken_one_is_touched(self) -> None:
        self.ports.links[DESKTOP] = LinkLook.BROKEN  # the Start menu's is fine, Startup's is not there
        await self.make().check()
        self.assertEqual(self.ports.repointed, [DESKTOP])

    async def test_a_shortcut_that_is_fine_is_not_touched(self) -> None:
        self.ports.links[DESKTOP] = LinkLook.FINE
        check = self.make()
        await check.check()
        self.assertEqual(self.ports.repointed, [])
        self.assertEqual(check.view()["repaired"], 0)  # type: ignore[index]

    async def test_a_failed_repoint_is_not_counted(self) -> None:
        self.ports.links[DESKTOP] = LinkLook.BROKEN
        self.ports.fail.add("repoint")
        check = self.make()
        await check.check()
        self.assertEqual(check.view()["repaired"], 0)  # type: ignore[index]

    async def test_a_shortcut_that_cannot_be_read_is_left_as_it_is(self) -> None:
        self.ports.links[PROGRAMS] = OSError("unreadable")
        self.ports.links[DESKTOP] = OSError("unreadable")
        await self.make().check()
        self.assertEqual((self.ports.made, self.ports.repointed), ([], []))

    async def test_a_record_of_before_with_links_and_removed_still_loads_and_is_written_without_them(self) -> None:
        self.path.write_text(json.dumps({
            "version": "4.3.0", "checked_at": 1.0, "repaired": 2, "links": ["programs"], "removed": ["desktop"],
            "items": {"vlc": {"state": "ok", "no": False, "told": False, "problem": None}},
        }), encoding="utf-8")
        check = self.make("4.3.1")
        self.assertEqual(check.view()["repaired"], 2)  # type: ignore[index]
        await check.check()
        self.assertEqual(self.ports.made, [])
        saved = self.saved()
        self.assertEqual(saved["version"], "4.3.1")
        self.assertNotIn("links", saved)
        self.assertNotIn("removed", saved)


class RegistryTests(Case):
    async def test_each_quiet_repair_counts_once(self) -> None:
        self.ports.entry_written = True
        self.ports.open_with_written = True
        self.ports.menu_written = True
        check = self.make()
        await check.check()
        self.assertEqual(check.view()["repaired"], 3)  # type: ignore[index]

    async def test_nothing_to_repair_says_zero(self) -> None:
        check = self.make()
        await check.check()
        self.assertEqual(check.view()["repaired"], 0)  # type: ignore[index]

    async def test_one_failing_repair_never_stops_the_rest(self) -> None:
        self.ports.menu_written = True

        async def boom() -> bool:
            raise OSError("x")

        self.ports.uninstall_entry = boom  # type: ignore[method-assign]
        check = self.make()
        await check.check()
        self.assertEqual(check.view()["repaired"], 1)  # type: ignore[index]
        self.assertEqual(check.view()["version"], "4.3.0")  # type: ignore[index]


class FileTests(Case):
    async def test_the_file_holds_the_version_and_the_items_and_survives_a_restart(self) -> None:
        self.ports.vlc = False
        await self.make().check()
        again = self.make()
        view = again.view()
        assert view is not None
        self.assertEqual(view["version"], "4.3.0")
        self.assertEqual(view["checked_at"], "1970-01-12T13:46:40Z")
        self.assertEqual(view["items"], [{"id": "vlc", "state": "missing", "asked_no": False}])

    async def test_a_repair_that_was_going_when_it_ended_is_missing_again(self) -> None:
        self.path.write_text(json.dumps({"version": "4.3.0", "items": {"vlc": {"state": "repairing"}}}), encoding="utf-8")
        self.assertEqual(self.items(self.make())[VLC]["state"], "missing")

    async def test_a_damaged_file_is_a_fresh_start(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        check = self.make()
        view = check.view()
        assert view is not None
        self.assertIsNone(view["version"])
        self.assertEqual(view["items"], [])

    async def test_an_unknown_item_or_state_in_the_file_is_dropped(self) -> None:
        self.path.write_text(json.dumps({"items": {"nope": {"state": "missing"}}}), encoding="utf-8")
        self.assertEqual(self.items(self.make()), {})
        self.path.write_text(json.dumps({"items": {"vlc": {"state": "weird"}}}), encoding="utf-8")
        self.assertEqual(self.items(self.make()), {})

    async def test_the_view_has_the_documented_keys(self) -> None:
        view = self.make().view()
        assert view is not None
        self.assertEqual(set(view), {"checked_at", "version", "running", "items", "repaired"})
        self.assertIsNone(view["checked_at"])

    async def test_the_page_is_told_when_something_changes(self) -> None:
        self.ports.vlc = False
        check = self.make()
        before = self.changes
        await check.check()
        self.assertGreater(self.changes, before)

    async def test_a_message_that_cannot_be_sent_never_undoes_the_check(self) -> None:
        self.ports.vlc = False

        def boom(items: list[str]) -> None:
            raise RuntimeError("x")

        check = SelfCheck(self.path, "4.3.0", self.ports, lambda: True, told=boom, sleep=self._no_sleep)
        await check.check()
        self.assertEqual(check.view()["version"], "4.3.0")  # type: ignore[index]

    async def test_the_logs_name_items_and_states_only(self) -> None:
        self.ports.vlc = False
        with self.assertLogs("app.services.self_check", "INFO") as logs:
            await self.make().check()
        text = "\n".join(logs.output)
        self.assertIn("vlc missing", text)
        self.assertNotIn(str(self.path.parent), text)


if __name__ == "__main__":
    unittest.main()
