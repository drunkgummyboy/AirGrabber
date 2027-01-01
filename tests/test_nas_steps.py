"""The steps the Windows app shows to put AirGrabber on a NAS (docs/docker/nas-steps/): the data the app loads
(steps.json, compose.template.yaml) stays whole, in both languages, with the places it may fill in, and its text
still makes the server the image's own compose.yaml makes. No NAS and no Docker are needed."""

from __future__ import annotations

import importlib.util
import json
import re
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
STEPS = ROOT / "docs" / "docker" / "nas-steps"
PLACEHOLDERS = {"FILMS_FOLDER", "DATA_FOLDER", "FIRST_CODE", "TIME_ZONE", "PUID", "PGID", "IMAGE_FILE"}
PROGRAMS = ["synology-container-manager", "synology-docker", "qnap-container-station", "other-compose"]
SAMPLE = {
    "FILMS_FOLDER": "/volume1/Multimedia",
    "DATA_FOLDER": "/volume1/docker/airgrabber",
    "FIRST_CODE": "7K3MQ-9TZ2B-VWXYN-PRS4D",  # the shape the app makes: 20 Crockford characters
    "TIME_ZONE": "Europe/Brussels",
    "PUID": "1026",
    "PGID": "100",
}


def _data() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((STEPS / "steps.json").read_text(encoding="utf-8"))
    return loaded


def _texts(node: Any) -> list[dict[str, Any]]:
    """Every {en, nl} text inside the data."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if "en" in node and "nl" in node:
            found.append(node)
        else:
            for value in node.values():
                found.extend(_texts(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_texts(value))
    return found


def _render(template: str, values: dict[str, str]) -> str:
    """What the app does: fill the places in; a line holding an empty one is dropped."""
    lines = []
    for line in template.splitlines():
        names = re.findall(r"\{([A-Z_]+)\}", line)
        if any(not values.get(name) for name in names):
            continue
        lines.append(re.sub(r"\{([A-Z_]+)\}", lambda m: values[m.group(1)], line))
    return "\n".join(lines) + "\n"


@unittest.skipUnless(STEPS.is_dir(), "docs/ is only in the development folder, not on GitHub")
class NasStepsTests(unittest.TestCase):
    def test_every_program_is_there_with_what_the_app_shows(self) -> None:
        data = _data()
        self.assertEqual(data["schema"], 1)
        self.assertEqual([p["id"] for p in data["programs"]], PROGRAMS)
        for program in data["programs"]:
            with self.subTest(program["id"]):
                self.assertIn(program["mode"], {"compose", "wizard"})
                self.assertTrue(program["steps"])
                self.assertTrue(program["sources"])
                self.assertLessEqual(len(program["waiting"]), 3)  # "three points at most"
                self.assertLessEqual(len(program["update"]), 2)  # "one or two steps"
                self.assertTrue(program["share_path"]["pattern"])
                root = program["share_path"].get("root")  # optional: where the app starts the folder fields
                if root is not None:
                    self.assertRegex(root, r"^/[a-z0-9]+/$")
                for source in program["sources"]:
                    self.assertRegex(source["read"], r"^\d{4}-\d{2}-\d{2}$")

    def test_only_a_program_tried_for_real_says_tried(self) -> None:
        tried = [p["id"] for p in _data()["programs"] if p["evidence"] == "tried"]
        self.assertEqual(tried, ["synology-docker"])  # the owner's DS1812+ is the one NAS tried
        for program in _data()["programs"]:
            self.assertIn(program["evidence"], {"tried", "makers_pages"})
            self.assertTrue(program["not_looked_up"] or program["evidence"] == "tried")

    def test_the_program_without_a_text_to_paste_is_the_wizard_one(self) -> None:
        modes = {p["id"]: p["mode"] for p in _data()["programs"]}
        self.assertEqual(modes["synology-docker"], "wizard")
        self.assertEqual({k for k, v in modes.items() if v == "compose"}, set(PROGRAMS) - {"synology-docker"})

    def test_a_text_people_see_holds_none_of_our_own_notes(self) -> None:
        """What was looked up or tried, the owner and his NAS belong in `not_looked_up` / `tried`, never in a
        sentence the app shows (steps, waiting, update, folder_rule, share_path, for, name)."""
        data = _data()
        shown: list[tuple[str, dict[str, Any]]] = [("folder_rule", data["folder_rule"])]
        for program in data["programs"]:
            for key in ("name", "for", "share_path"):
                shown += [(f"{program['id']}.{key}", text) for text in _texts(program[key])]
            for key in ("steps", "waiting", "update"):
                shown += [(f"{program['id']}.{key}", text) for text in program[key]]
        self.assertGreater(len(shown), 40)
        notes = re.compile(
            r"looked up|opgezocht|owner|eigenaar|\btried\b|geprobeerd|DS1812|users' posts|berichten van gebruikers|trial|proef",
            re.IGNORECASE,
        )
        for where, text in shown:
            for language in ("en", "nl"):
                with self.subTest(where=where, text=text[language][:40]):
                    self.assertIsNone(notes.search(text[language]))

    def test_the_folder_rule_is_two_sentences_at_most(self) -> None:
        for language in ("en", "nl"):
            rule = _data()["folder_rule"][language]
            self.assertLessEqual(len(re.findall(r"[.!?](?:\s|$)", rule)), 2)
            self.assertLess(len(rule), 300)

    def test_every_text_is_in_both_languages(self) -> None:
        texts = _texts(_data())
        self.assertGreater(len(texts), 40)
        for text in texts:
            with self.subTest(text["en"][:40]):
                self.assertTrue(text["en"].strip())
                self.assertTrue(text["nl"].strip())
                if len(text["en"]) > 30:  # a program's name is the same in both
                    self.assertNotEqual(text["en"], text["nl"])
                self.assertEqual(text["en"].count("**") % 2, 0)  # a bold name is closed
                self.assertEqual(text["nl"].count("**") % 2, 0)
                self.assertEqual(
                    sorted(re.findall(r"\{([A-Z_]+)\}", text["en"])), sorted(re.findall(r"\{([A-Z_]+)\}", text["nl"]))
                )

    def test_only_the_known_places_are_filled_in(self) -> None:
        data = _data()
        self.assertEqual(set(data["placeholders"]), PLACEHOLDERS)
        used = {name for text in _texts(data) for name in re.findall(r"\{([A-Z_]+)\}", text["en"])}
        self.assertLessEqual(used, PLACEHOLDERS)
        template = (STEPS / data["template"]).read_text(encoding="utf-8")
        self.assertLessEqual(set(re.findall(r"\{([A-Z_]+)\}", template)), PLACEHOLDERS - {"IMAGE_FILE"})
        for program in data["programs"]:
            for step in program["steps"]:
                if "only_if" in step:
                    self.assertIn(step["only_if"], PLACEHOLDERS)

    def test_the_text_to_paste_is_what_compose_yaml_is(self) -> None:
        template = (STEPS / "compose.template.yaml").read_text(encoding="utf-8")
        rendered = _render(template, SAMPLE)
        for must in (
            "image: ghcr.io/drunkgummyboy/airgrabber:latest",
            "network_mode: host",  # the finder's broadcast and home addresses
            "restart: unless-stopped",
            "no-new-privileges:true",
            ':/data"',
            ':/media"',  # one mount, read and write: MediaForge sorts there
        ):
            self.assertIn(must, rendered)
        self.assertNotIn(":ro", rendered)
        self.assertIn('AIRGRABBER_FIRST_CODE: "7K3MQ', rendered)
        sample = (ROOT / "docker" / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("image: ghcr.io/drunkgummyboy/airgrabber", sample)

    def test_the_sample_code_has_the_servers_shape_and_the_entrypoint_never_prints_it(self) -> None:
        # docs/companion/2026-12-31-one-windows-app-contract.md section 5: Crockford base32, 16 to 64 characters, dashes ignored
        code = SAMPLE["FIRST_CODE"].replace("-", "")
        self.assertRegex(code, r"^[0-9A-HJKMNP-TV-Z]{16,64}$")
        entrypoint = (ROOT / "docker" / "entrypoint.py").read_text(encoding="utf-8")
        self.assertNotIn("FIRST_CODE", entrypoint)  # it only becomes the server's environment, never read or said here
        self.assertNotRegex(entrypoint, r"print\([^)]*environ(?!\.get)")

    def test_without_a_user_number_the_two_lines_are_left_out(self) -> None:
        template = (STEPS / "compose.template.yaml").read_text(encoding="utf-8")
        rendered = _render(template, {**SAMPLE, "PUID": "", "PGID": ""})
        self.assertNotIn("PUID", rendered)
        self.assertNotIn("PGID", rendered)
        self.assertIn("TZ:", rendered)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML is not a requirement of AirGrabber")
    def test_the_rendered_text_is_yaml_with_the_two_folders(self) -> None:
        import yaml

        template = (STEPS / "compose.template.yaml").read_text(encoding="utf-8")
        for values in (SAMPLE, {**SAMPLE, "PUID": "", "PGID": ""}, {**SAMPLE, "DATA_FOLDER": "/volume1/My Films/air"}):
            service = yaml.safe_load(_render(template, values))["services"]["airgrabber"]
            self.assertEqual(service["volumes"], [f"{values['DATA_FOLDER']}:/data", f"{values['FILMS_FOLDER']}:/media"])
            self.assertEqual(service["network_mode"], "host")
            self.assertIsInstance(service["environment"]["TZ"], str)
            self.assertEqual(("PUID" in service["environment"]), bool(values["PUID"]))


if __name__ == "__main__":
    unittest.main()
