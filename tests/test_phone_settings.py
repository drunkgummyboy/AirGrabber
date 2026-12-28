"""The phone's Settings screen, the PC's side (`/v1/settings`, app/services/phone/settings.py):
asked over the real phone server (TLS), with a manager's phone and a viewer's."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.i18n import Language, set_language
from app.models import (
    LibraryViewChoice,
    PairedPhone,
    QualityProfile,
    Settings,
)
from app.models.settings import QUALITY_NAMES
from app.services.auto_pause import longest_pause
from app.services.discover_hide import (
    FILM_GENRE_CHOICES,
    SHOW_GENRE_CHOICES,
    genre_choices,
    genre_groups,
    language_choices,
)
from app.services.phone.server import Handler
from app.services.phone.settings import PhoneSettings
from tests.test_phone_service import ServiceCase

NOW = datetime(2026, 11, 21, 13, 30, tzinfo=UTC)
ENGLISH_LABELS = [
    {"id": "1080p", "label": "Full HD (1080p)"},
    {"id": "720p", "label": "HD (720p)"},
    {"id": "2160p", "label": "4K (2160p)"},
    {"id": "x265", "label": "Smaller files (1080p x265)"},
    {"id": "Any", "label": "Any quality"},
]


class SettingsCase(ServiceCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.now = NOW
        routes: dict[tuple[str, str], Handler] = {}
        self.service = self.make_service(routes)
        routes.update(
            PhoneSettings(
                self.settings, self.profiles, self.service.change_phone, now=lambda: self.now
            ).routes()
        )
        await self.service.set_on(True)
        _, manager = await self.pair("Sam's phone")  # the first phone pairs as a manager's
        _, viewer = await self.pair("Kim's phone", await self.viewer_person())
        self.manager, self.manager_id = manager["token"], manager["phone_id"]
        self.viewer, self.viewer_id = viewer["token"], viewer["phone_id"]

    async def read(self, token: str) -> tuple[int, dict[str, Any]]:
        return await self.ask("GET", "/v1/settings", token=token)

    async def change(self, token: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return await self.ask("PATCH", "/v1/settings", body, token=token)

    def stored_phone(self, id: str) -> Any:
        return next(phone for phone in self.settings.current.phone_devices if phone.id == id)


class ReadTests(SettingsCase):
    async def test_a_managers_phone(self) -> None:
        status, body = await self.read(self.manager)
        self.assertEqual(status, 200)
        self.assertEqual(
            body["shared"],
            {
                "subtitle_languages": ["en"],
                "auto_download_new_shows": False,
                "auto_download_new_films": False,
                "auto_paused_until": None,
                "quality_tv": "1080p",
                "quality_movie": "1080p",
                "quality_choices": ENGLISH_LABELS,
                "auto_wait_hours": 2,
                "wait_choices": [1, 2, 4, 6, 12],
                "stuck_swap_hours": 6,
                "stuck_choices": [0, 3, 6, 12, 24],
                "subtitles_hearing_impaired": "avoid",
                "hearing_choices": ["avoid", "prefer", "either"],
                "language": "en",
                "language_running": "en",
                "language_choices": [
                    {"id": "en", "name": "English"},
                    {"id": "nl", "name": "Nederlands"},
                ],
                "always_audio": "",
                "always_subtitles": "",
                "size_tv_min_gb": None,
                "size_tv_max_gb": None,
                "size_movie_min_gb": None,
                "size_movie_max_gb": None,
                "play_in": "airgrabber",
                "play_in_choices": ["airgrabber", "vlc"],
                "library_view": "two",
                "library_view_choices": ["two", "one"],
                "library_view_offered": False,  # not both Plex and the folders here
                "discover_hide_languages": [],
                "discover_hide_film_genres": [],
                "discover_hide_show_genres": [],
                "discover_language_choices": [
                    {"id": code, "name": name} for code, name in language_choices()
                ],
                "discover_film_genre_choices": [
                    {"id": id, "name": name} for id, name in genre_choices(FILM_GENRE_CHOICES)
                ],
                "discover_show_genre_choices": [
                    {"id": id, "name": name} for id, name in genre_choices(SHOW_GENRE_CHOICES)
                ],
                "discover_genre_choices": [
                    {
                        "id": group.key,
                        "name": group.name,
                        "film_genres": list(group.film_ids),
                        "show_genres": list(group.show_ids),
                    }
                    for group in genre_groups()
                ],
            },
        )
        self.assertEqual(
            body["phone"],
            {
                "name": "Sam's phone",
                "profile_id": self.profiles.current_id,
                "profiles": [
                    {"id": self.profiles.current_id, "name": "Me"},
                    {"id": await self.viewer_person(), "name": "Viewer"},
                ],
                "manager": True,
                "library_view": "pc",
                "library_view_choices": ["pc", "two", "one"],
                "calendar_only_watchlist": False,
                "remove_ready_films": False,
            },
        )

    async def test_a_viewers_phone_sees_the_same_and_every_person(self) -> None:
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        _, managers = await self.read(self.manager)
        status, body = await self.read(self.viewer)
        self.assertEqual(status, 200)
        self.assertEqual(body["shared"], managers["shared"])
        self.assertEqual(body["phone"]["name"], "Kim's phone")
        self.assertIs(body["phone"]["manager"], False)
        self.assertEqual(
            body["phone"]["profiles"],
            [
                {"id": self.profiles.current_id, "name": "Me"},
                {"id": await self.viewer_person(), "name": "Viewer"},
                {"id": kim.id, "name": "Kim"},
            ],
        )

    async def test_quality_labels_stay_english_on_a_dutch_pc(self) -> None:
        set_language(Language.NL)
        self.addCleanup(set_language, Language.EN)
        _, body = await self.read(self.manager)
        self.assertEqual(body["shared"]["quality_choices"], ENGLISH_LABELS)
        self.assertEqual(
            [choice["id"] for choice in body["shared"]["quality_choices"]],
            [profile.value for profile in QUALITY_NAMES],
        )
        self.assertEqual({QualityProfile(c["id"]) for c in ENGLISH_LABELS}, set(QualityProfile))

    async def test_an_ended_pause_reads_as_none(self) -> None:
        await self.settings.update(auto_paused_until=NOW - timedelta(minutes=1))
        _, body = await self.read(self.manager)
        self.assertIsNone(body["shared"]["auto_paused_until"])

    async def test_hello_says_the_pc_has_settings(self) -> None:
        status, body = await self.ask("GET", "/v1/hello", token=self.viewer)
        self.assertEqual(status, 200)
        self.assertIs(body["settings"], True)
        self.assertIs(body["calendar_films"], True)


class SharedTests(SettingsCase):
    async def test_a_manager_changes_each_field(self) -> None:
        until = NOW + timedelta(hours=2)
        status, body = await self.change(
            self.manager,
            {
                "shared": {
                    "subtitle_languages": ["nl", "en"],
                    "auto_download_new_shows": True,
                    "auto_download_new_films": True,
                    "auto_paused_until": until.isoformat(),
                    "quality_tv": "2160p",
                    "quality_movie": "x265",
                }
            },
        )
        self.assertEqual(status, 200)
        current = self.settings.current
        self.assertEqual(current.subtitle_languages, ("nl", "en"))
        self.assertTrue(current.auto_download_new_shows and current.auto_download_new_films)
        self.assertEqual(current.auto_paused_until, until)
        self.assertEqual(
            (current.quality_tv, current.quality_movie), (QualityProfile.UHD, QualityProfile.HEVC)
        )
        # The answer is the whole GET body as it is now.
        _, read = await self.read(self.manager)
        self.assertEqual(body, read)
        shared = body["shared"]
        self.assertEqual(shared["subtitle_languages"], ["nl", "en"])
        self.assertEqual(datetime.fromisoformat(shared["auto_paused_until"]), until)
        self.assertIsNotNone(datetime.fromisoformat(shared["auto_paused_until"]).utcoffset())
        self.assertEqual((shared["quality_tv"], shared["quality_movie"]), ("2160p", "x265"))

    async def test_one_field_alone(self) -> None:
        status, body = await self.change(
            self.manager, {"shared": {"auto_download_new_films": True}}
        )
        self.assertEqual(status, 200)
        self.assertIs(body["shared"]["auto_download_new_films"], True)
        self.assertFalse(self.settings.current.auto_download_new_shows)

    async def test_a_viewer_is_refused_and_nothing_is_stored(self) -> None:
        before = self.settings.current
        status, body = await self.change(
            self.viewer,
            {"shared": {"auto_download_new_shows": True}, "phone": {"name": "Renamed"}},
        )
        self.assertEqual((status, body["error"]), (403, "not_manager"))
        self.assertTrue(body["message"])
        self.assertEqual(self.settings.current, before)
        self.assertEqual(self.stored_phone(self.viewer_id).name, "Kim's phone")

    async def test_every_quality_id_and_only_those(self) -> None:
        for profile in QualityProfile:
            with self.subTest(profile=profile):
                status, _ = await self.change(
                    self.manager, {"shared": {"quality_movie": profile.value}}
                )
                self.assertEqual(status, 200)
                self.assertIs(self.settings.current.quality_movie, profile)
        for wrong in ("x265/HEVC", "8K", "Full HD (1080p)", 1080, None):
            with self.subTest(wrong=wrong):
                status, body = await self.change(self.manager, {"shared": {"quality_tv": wrong}})
                self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertIs(self.settings.current.quality_tv, QualityProfile.FULL_HD)

    async def test_switches_are_strictly_true_or_false(self) -> None:
        for wrong in ("true", 1, 0, None):
            with self.subTest(wrong=wrong):
                status, _ = await self.change(
                    self.manager, {"shared": {"auto_download_new_shows": wrong}}
                )
                self.assertEqual(status, 400)
        self.assertFalse(self.settings.current.auto_download_new_shows)

    async def test_subtitle_languages_through_the_models_rules(self) -> None:
        status, body = await self.change(
            self.manager, {"shared": {"subtitle_languages": ["NL", "pt-br", "xx", "nl"]}}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["shared"]["subtitle_languages"], ["nl", "pt-BR"])
        for wrong in ([], ["xx"], "en,nl", [1], None):
            with self.subTest(wrong=wrong):
                status, body = await self.change(
                    self.manager, {"shared": {"subtitle_languages": wrong}}
                )
                self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertEqual(self.settings.current.subtitle_languages, ("nl", "pt-BR"))

    async def test_all_or_nothing(self) -> None:
        before = self.settings.current
        status, body = await self.change(
            self.manager,
            {
                "shared": {
                    "auto_download_new_shows": True,
                    "subtitle_languages": ["nl"],
                    "quality_tv": "8K",
                },
                "phone": {"name": "Renamed"},
            },
        )
        self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertEqual(
            body["message"], "AirGrabber doesn't offer that quality, so choose another one."
        )
        self.assertEqual(self.settings.current, before)
        self.assertEqual(self.stored_phone(self.manager_id).name, "Sam's phone")

    async def test_unknown_fields_are_refused_and_shown_ones_change_nothing(self) -> None:
        wrong: list[dict[str, Any]] = [
            {"shared": {"theme_mode": "dark"}},  # the desktop app's own
            {"phone": {"token_hash": "x"}},
            {"other": {}},
            {"shared": ["auto_download_new_shows"]},
        ]
        for body in wrong:
            with self.subTest(body=body):
                status, answer = await self.change(self.manager, body)
                self.assertEqual((status, answer["error"]), (400, "bad_request"))
        # What the phone can't change, sent back as it read it: nothing changes.
        status, answer = await self.change(
            self.viewer,
            {"shared": {"quality_choices": []}, "phone": {"manager": True, "profiles": []}},
        )
        self.assertEqual(status, 200)
        self.assertIs(answer["phone"]["manager"], False)
        self.assertFalse(self.stored_phone(self.viewer_id).manager)

    async def test_an_open_settings_window_hears_it_once(self) -> None:
        heard: list[Settings] = []
        self.addCleanup(self.settings.subscribe(heard.append))
        await self.change(
            self.manager,
            {"shared": {"auto_download_new_shows": True, "quality_tv": "720p"}},
        )
        self.assertEqual(len(heard), 1)  # one update: the window's listener hears it at once
        self.assertTrue(heard[0].auto_download_new_shows)
        self.assertIs(heard[0].quality_tv, QualityProfile.HD)


class PauseTests(SettingsCase):
    async def pause(self, value: Any) -> tuple[int, dict[str, Any]]:
        return await self.change(self.manager, {"shared": {"auto_paused_until": value}})

    async def test_a_pause_to_come(self) -> None:
        local = (NOW + timedelta(hours=1)).astimezone()
        status, body = await self.pause(local.isoformat())
        self.assertEqual(status, 200)
        self.assertEqual(self.settings.current.auto_paused_until, NOW + timedelta(hours=1))
        self.assertEqual(
            datetime.fromisoformat(body["shared"]["auto_paused_until"]), NOW + timedelta(hours=1)
        )
        status, _ = await self.pause("2026-11-21T14:00:00Z")  # Z is a time zone too
        self.assertEqual(status, 200)
        self.assertEqual(self.settings.current.auto_paused_until, NOW + timedelta(minutes=30))

    async def test_an_ended_time_and_null_resume(self) -> None:
        await self.pause((NOW + timedelta(hours=1)).isoformat())
        status, body = await self.pause((NOW - timedelta(seconds=1)).isoformat())
        self.assertEqual(status, 200)
        self.assertIsNone(self.settings.current.auto_paused_until)
        self.assertIsNone(body["shared"]["auto_paused_until"])
        await self.pause((NOW + timedelta(hours=1)).isoformat())
        status, body = await self.pause(None)
        self.assertEqual(status, 200)
        self.assertIsNone(self.settings.current.auto_paused_until)

    async def test_a_time_without_a_time_zone_is_refused(self) -> None:
        for wrong in ("2026-11-21T22:00:00", "2026-11-22", "tonight", 1763762400, True):
            with self.subTest(wrong=wrong):
                status, body = await self.pause(wrong)
                self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertIsNone(self.settings.current.auto_paused_until)

    async def test_capped_as_the_tray_menus_longest(self) -> None:
        status, body = await self.pause((NOW + timedelta(days=5)).isoformat())
        self.assertEqual(status, 200)
        self.assertEqual(self.settings.current.auto_paused_until, longest_pause(NOW))
        self.assertLessEqual(longest_pause(NOW), NOW + timedelta(days=1))
        self.assertEqual(
            datetime.fromisoformat(body["shared"]["auto_paused_until"]), longest_pause(NOW)
        )

    def test_the_longest_pause(self) -> None:
        self.assertGreaterEqual(longest_pause(NOW), NOW + timedelta(hours=3))
        tomorrow = (NOW.astimezone() + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        self.assertGreaterEqual(longest_pause(NOW), tomorrow)


class PhoneTests(SettingsCase):
    async def test_any_phone_renames_itself(self) -> None:
        status, body = await self.change(self.viewer, {"phone": {"name": "  Kim's\nPixel  "}})
        self.assertEqual(status, 200)
        self.assertEqual(body["phone"]["name"], "Kim's Pixel")  # cleaned up as Settings does
        self.assertEqual(self.stored_phone(self.viewer_id).name, "Kim's Pixel")
        self.assertEqual(self.stored_phone(self.manager_id).name, "Sam's phone")
        status, _ = await self.change(self.viewer, {"phone": {"name": 5}})
        self.assertEqual(status, 400)

    async def test_a_manager_chooses_whose_lists_it_follows(self) -> None:
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        status, body = await self.change(self.manager, {"phone": {"profile_id": kim.id}})
        self.assertEqual(status, 200)
        self.assertEqual(body["phone"]["profile_id"], kim.id)
        self.assertEqual(self.stored_phone(self.manager_id).profile_id, kim.id)

    async def test_only_my_watchlist_is_the_persons_own(self) -> None:
        """Any phone, for the person it follows: the others keep the popular films."""
        mine = self.stored_phone(self.viewer_id).profile_id
        for on, stored in ((True, (mine,)), (True, (mine,)), (False, ())):
            status, body = await self.change(
                self.viewer, {"phone": {"calendar_only_watchlist": on}}
            )
            self.assertEqual((status, body["phone"]["calendar_only_watchlist"]), (200, on))
            self.assertEqual(self.settings.current.calendar_only_watchlist, stored)
        await self.change(self.viewer, {"phone": {"calendar_only_watchlist": True}})
        _, managers = await self.read(self.manager)
        self.assertIs(managers["phone"]["calendar_only_watchlist"], False)
        for wrong in (1, "yes"):
            with self.subTest(wrong=wrong):
                status, body = await self.change(
                    self.viewer, {"phone": {"calendar_only_watchlist": wrong}}
                )
                self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertEqual(self.settings.current.calendar_only_watchlist, (mine,))

    async def test_remove_ready_films_is_the_persons_own_too(self) -> None:
        """Any phone, for the person it follows; the other switch and the other people stay."""
        mine = self.stored_phone(self.viewer_id).profile_id
        for on, stored in ((True, (mine,)), (True, (mine,)), (False, ())):
            status, body = await self.change(self.viewer, {"phone": {"remove_ready_films": on}})
            self.assertEqual((status, body["phone"]["remove_ready_films"]), (200, on))
            self.assertEqual(self.settings.current.remove_ready_films, stored)
        await self.change(self.viewer, {"phone": {"remove_ready_films": True}})
        _, managers = await self.read(self.manager)
        self.assertIs(managers["phone"]["remove_ready_films"], False)
        self.assertEqual(self.settings.current.calendar_only_watchlist, ())  # a switch of its own
        await self.change(self.manager, {"phone": {"remove_ready_films": True}})
        self.assertEqual(
            self.settings.current.remove_ready_films,
            tuple(sorted((mine, self.stored_phone(self.manager_id).profile_id))),
        )
        for wrong in (1, "yes", None, [True]):
            with self.subTest(wrong=wrong):
                status, body = await self.change(
                    self.viewer, {"phone": {"remove_ready_films": wrong}}
                )
                if wrong is None:
                    self.assertEqual(status, 200)  # as the others: not sent is not changed
                else:
                    self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertIn(mine, self.settings.current.remove_ready_films)

    async def test_both_switches_in_one_body(self) -> None:
        mine = self.stored_phone(self.viewer_id).profile_id
        status, body = await self.change(
            self.viewer,
            {"phone": {"calendar_only_watchlist": True, "remove_ready_films": True}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            (body["phone"]["calendar_only_watchlist"], body["phone"]["remove_ready_films"]),
            (True, True),
        )
        self.assertEqual(self.settings.current.calendar_only_watchlist, (mine,))
        self.assertEqual(self.settings.current.remove_ready_films, (mine,))

    async def test_a_bad_remove_switch_changes_nothing_else_in_the_body(self) -> None:
        status, _ = await self.change(
            self.viewer,
            {"phone": {"calendar_only_watchlist": True, "remove_ready_films": "yes"}},
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.settings.current.calendar_only_watchlist, ())

    async def test_an_echoed_remove_switch_stays_with_the_person_it_was_shown_for(self) -> None:
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        mine = self.stored_phone(self.manager_id).profile_id
        status, body = await self.change(
            self.manager, {"phone": {"profile_id": kim.id, "remove_ready_films": True}}
        )
        self.assertEqual((status, body["phone"]["remove_ready_films"]), (200, False))
        self.assertEqual(self.settings.current.remove_ready_films, (mine,))

    async def test_a_removed_persons_remove_switch_goes_with_them(self) -> None:
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        await self.settings.update(remove_ready_films=(kim.id,))
        await self.profiles.remove(kim.id)
        self.assertEqual(self.settings.current.remove_ready_films, ())

    async def test_an_echoed_switch_stays_with_the_person_it_was_shown_for(self) -> None:
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        mine = self.stored_phone(self.manager_id).profile_id
        status, body = await self.change(
            self.manager, {"phone": {"profile_id": kim.id, "calendar_only_watchlist": True}}
        )
        self.assertEqual((status, body["phone"]["calendar_only_watchlist"]), (200, False))
        self.assertEqual(self.settings.current.calendar_only_watchlist, (mine,))

    async def test_a_removed_persons_switch_goes_with_them(self) -> None:
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        await self.settings.update(calendar_only_watchlist=(kim.id,))
        await self.profiles.remove(kim.id)
        self.assertEqual(self.settings.current.calendar_only_watchlist, ())

    async def test_only_an_existing_person(self) -> None:
        own = self.stored_phone(self.manager_id).profile_id
        for wrong in (999, "1", True, 1.0):
            with self.subTest(wrong=wrong):
                status, body = await self.change(self.manager, {"phone": {"profile_id": wrong}})
                self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertEqual(self.stored_phone(self.manager_id).profile_id, own)

    async def test_a_viewer_cant_choose_a_person(self) -> None:
        kim = await self.profiles.add("Kim", self.profiles.current.colour)
        own = self.stored_phone(self.viewer_id).profile_id
        status, body = await self.change(
            self.viewer, {"phone": {"profile_id": kim.id, "name": "Renamed"}}
        )
        self.assertEqual((status, body["error"]), (403, "not_manager"))
        self.assertEqual(self.stored_phone(self.viewer_id).profile_id, own)
        self.assertEqual(self.stored_phone(self.viewer_id).name, "Kim's phone")


class LibraryViewTests(SettingsCase):
    async def test_each_device_chooses_its_own(self) -> None:
        _, body = await self.read(self.viewer)
        self.assertEqual(
            (body["phone"]["library_view"], body["phone"]["library_view_choices"]),
            ("pc", ["pc", "two", "one"]),
        )
        status, body = await self.change(self.viewer, {"phone": {"library_view": "one"}})  # any phone
        self.assertEqual((status, body["phone"]["library_view"]), (200, "one"))
        self.assertEqual(body["shared"]["library_view"], "two")  # the PC's own stays
        self.assertIs(self.stored_phone(self.viewer_id).library_view, LibraryViewChoice.ONE)
        self.assertIsNone(self.stored_phone(self.manager_id).library_view)
        _, hello = await self.ask("GET", "/v1/hello", token=self.viewer)
        self.assertEqual(hello["library_view_device"], "one")
        status, body = await self.change(self.viewer, {"phone": {"library_view": "pc"}})
        self.assertEqual((status, body["phone"]["library_view"]), (200, "pc"))
        self.assertIsNone(self.stored_phone(self.viewer_id).library_view)
        for wrong in ("both", 1, None, True):
            with self.subTest(wrong=wrong):
                status, _ = await self.change(self.viewer, {"phone": {"library_view": wrong}})
                self.assertEqual(status, 400 if wrong is not None else 200)

    async def test_a_value_from_a_newer_version_keeps_the_phone(self) -> None:
        stored = self.stored_phone(self.viewer_id).model_dump(mode="json") | {"library_view": "three"}
        self.assertIsNone(PairedPhone.model_validate(stored).library_view)


class LogTests(SettingsCase):
    async def test_nothing_private_in_the_log(self) -> None:
        kim = await self.profiles.add("Grandma Kim", self.profiles.current.colour)
        until = (NOW + timedelta(hours=1)).isoformat()
        with self.assertLogs("app", level="DEBUG") as logs:
            await self.change(
                self.manager,
                {
                    "shared": {"subtitle_languages": ["pt-BR"], "auto_paused_until": until},
                    "phone": {"name": "Secret Pixel", "profile_id": kim.id},
                },
            )
            await self.change(self.manager, {"shared": {"quality_tv": "Sneaky value"}})
            await self.change(self.viewer, {"phone": {"name": "Another Secret"}})
        text = "\n".join(logs.output)
        for private in ("Secret Pixel", "Another Secret", "Grandma", "pt-BR", until, "Sneaky"):
            self.assertNotIn(private, text)
        self.assertIn("subtitle_languages", text)  # the fields' names are what it says
        self.assertNotIn(self.manager, text)  # nor a token


class MoreSharedTests(SettingsCase):
    """The fields added 2026-11-30 (the parity list)."""

    async def test_the_waits_hearing_impaired_and_language(self) -> None:
        status, body = await self.change(
            self.manager,
            {"shared": {"auto_wait_hours": 6, "stuck_swap_hours": 0,
                        "subtitles_hearing_impaired": "prefer", "language": "nl"}},
        )
        self.assertEqual(status, 200, body)
        current = self.settings.current
        self.assertEqual((current.auto_wait_hours, current.stuck_swap_hours), (6, 0))
        self.assertEqual(current.subtitles_hearing_impaired.value, "prefer")
        self.assertEqual(current.language.value, "nl")
        self.assertEqual(body["shared"]["language_running"], "en")  # applies at the next start

    async def test_only_the_choices(self) -> None:
        for shared in ({"auto_wait_hours": 3}, {"stuck_swap_hours": True},
                       {"subtitles_hearing_impaired": "loud"}, {"language": "de"}):
            with self.subTest(shared=shared):
                status, _ = await self.change(self.manager, {"shared": shared})
                self.assertEqual(status, 400)
        self.assertEqual(self.settings.current.auto_wait_hours, 2)

    async def test_a_viewer_cant(self) -> None:
        status, _ = await self.change(self.viewer, {"shared": {"stuck_swap_hours": 0}})
        self.assertEqual(status, 403)


class AlwaysPickTests(SettingsCase):
    """The player's Always pick (added 2026-11-30, for the standalone player host)."""

    async def test_a_manager_sets_and_clears_them(self) -> None:
        status, body = await self.change(
            self.manager, {"shared": {"always_audio": "EN", "always_subtitles": "nl"}}
        )
        self.assertEqual(status, 200, body)
        self.assertEqual((self.settings.current.always_audio,
                          self.settings.current.always_subtitles), ("en", "nl"))
        self.assertEqual(body["shared"]["always_subtitles"], "nl")
        status, _ = await self.change(self.manager, {"shared": {"always_subtitles": "off"}})
        self.assertEqual((status, self.settings.current.always_subtitles), (200, "off"))
        status, _ = await self.change(self.manager, {"shared": {"always_audio": ""}})
        self.assertEqual((status, self.settings.current.always_audio), (200, ""))

    async def test_only_a_rule_the_player_reads(self) -> None:
        for shared in ({"always_audio": "off"}, {"always_audio": 3}, {"always_subtitles": None},
                       {"always_subtitles": "und"}, {"always_audio": "nl; rm"},
                       {"always_audio": "x" * 17}):
            with self.subTest(shared=shared):
                status, _ = await self.change(self.manager, {"shared": shared})
                self.assertEqual(status, 400)
        self.assertEqual(self.settings.current.always_audio, "")

    async def test_a_viewer_cant(self) -> None:
        status, _ = await self.change(self.viewer, {"shared": {"always_audio": "nl"}})
        self.assertEqual(status, 403)
        self.assertEqual(self.settings.current.always_audio, "")


class SizesAndPlayInTests(SettingsCase):
    """Quality & sources' size limits and Playing's "Play in" (the desktop app's Settings)."""

    async def test_a_manager_sets_and_clears_the_sizes(self) -> None:
        status, body = await self.change(
            self.manager, {"shared": {"size_tv_min_gb": 0.5, "size_tv_max_gb": 4}}
        )
        self.assertEqual(status, 200, body)
        self.assertEqual((body["shared"]["size_tv_min_gb"], body["shared"]["size_tv_max_gb"]), (0.5, 4))
        status, body = await self.change(self.manager, {"shared": {"size_tv_max_gb": None}})
        self.assertEqual(status, 200)
        self.assertIsNone(self.settings.current.size_tv_max_gb)

    async def test_min_and_max_are_checked_together(self) -> None:
        await self.change(self.manager, {"shared": {"size_movie_max_gb": 10}})
        status, body = await self.change(self.manager, {"shared": {"size_movie_min_gb": 20}})
        self.assertEqual(status, 400)
        self.assertIn("smallest can't be more than the largest", body["message"])
        self.assertIsNone(self.settings.current.size_movie_min_gb)

    async def test_only_a_size_above_zero(self) -> None:
        for value in (0, -1, "4", True):
            status, _ = await self.change(self.manager, {"shared": {"size_tv_min_gb": value}})
            self.assertEqual(status, 400, value)

    async def test_play_in(self) -> None:
        status, body = await self.change(self.manager, {"shared": {"play_in": "vlc"}})
        self.assertEqual((status, body["shared"]["play_in"]), (200, "vlc"))
        status, _ = await self.change(self.manager, {"shared": {"play_in": "mpv"}})
        self.assertEqual(status, 400)

    async def test_the_library_as_one_list(self) -> None:
        status, body = await self.change(self.manager, {"shared": {"library_view": "one"}})
        self.assertEqual((status, body["shared"]["library_view"]), (200, "one"))
        status, _ = await self.change(self.manager, {"shared": {"library_view": "grid"}})
        self.assertEqual(status, 400)
        status, _ = await self.change(self.viewer, {"shared": {"library_view": "two"}})
        self.assertEqual(status, 403)

    async def test_a_viewer_cant(self) -> None:
        status, _ = await self.change(self.viewer, {"shared": {"play_in": "vlc"}})
        self.assertEqual(status, 403)


class HiddenTests(SettingsCase):
    """What the discovery lists leave out (added 2026-12-12)."""

    async def test_a_manager_sets_and_clears_it(self) -> None:
        status, body = await self.change(
            self.manager,
            {
                "shared": {
                    "discover_hide_languages": ["HI", "ta", "hi"],
                    "discover_hide_film_genres": [27],
                    "discover_hide_show_genres": [10764, 10767],
                }
            },
        )
        self.assertEqual(status, 200, body)
        current = self.settings.current
        self.assertEqual(current.discover_hide_languages, ("hi", "ta"))
        self.assertEqual(current.discover_hide_film_genres, (27,))
        self.assertEqual(current.discover_hide_show_genres, (10764, 10767))
        self.assertEqual(body["shared"]["discover_hide_languages"], ["hi", "ta"])
        status, _ = await self.change(self.manager, {"shared": {"discover_hide_languages": []}})
        self.assertEqual((status, self.settings.current.discover_hide_languages), (200, ()))

    async def test_anything_else_is_refused_whole(self) -> None:
        for shared in (
            {"discover_hide_languages": "hi"},
            {"discover_hide_languages": ["hindi"]},
            {"discover_hide_languages": ["hi", 3]},
            {"discover_hide_languages": ["aa"] * 101},
            {"discover_hide_film_genres": 27},
            {"discover_hide_film_genres": ["27"]},
            {"discover_hide_film_genres": [True]},
            {"discover_hide_show_genres": [0]},
            {"discover_hide_languages": ["hi"], "discover_hide_show_genres": [-1]},
        ):
            with self.subTest(shared=shared):
                status, body = await self.change(self.manager, {"shared": shared})
                self.assertEqual(status, 400, body)
        self.assertEqual(self.settings.current.discover_hide_languages, ())

    async def test_not_for_a_viewers_phone(self) -> None:
        status, _ = await self.change(
            self.viewer, {"shared": {"discover_hide_languages": ["hi"]}}
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.settings.current.discover_hide_languages, ())

    async def test_the_choices_sent_back_change_nothing(self) -> None:
        _, before = await self.read(self.manager)
        status, after = await self.change(self.manager, {"shared": before["shared"] | {
            "language": before["shared"]["language"],
        }})
        self.assertEqual(status, 200, after)

    async def test_hello_says_the_pc_can_leave_titles_out(self) -> None:
        _, body = await self.ask("GET", "/v1/hello", token=self.viewer)
        self.assertIs(body["discover_hide"], True)
