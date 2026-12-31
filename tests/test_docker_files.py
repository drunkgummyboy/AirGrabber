"""The Docker image's files (docker/, .dockerignore): the server's packages match requirements.txt,
the image starts the server on /data, and the release sync carries them. Docker isn't needed."""

from __future__ import annotations

import ast
import importlib.util
import inspect
import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import main
from app.bootstrap import parse_requirements
from app.config import IN_IMAGE_ENV, in_image
from app.server_mode import ALIVE_EVERY_S, ALIVE_FILE

ROOT = Path(__file__).resolve().parent.parent
DOCKER = ROOT / "docker"
WINDOW_ONLY = {"customtkinter", "async-tkinter-loop", "pystray", "pywebview", "python-vlc"}


def _requirements(path: Path) -> dict[str, tuple[tuple[str, str], ...]]:
    return {r.name.lower(): r.clauses for r in parse_requirements(path.read_text(encoding="utf-8"))}


class DockerFilesTests(unittest.TestCase):
    def test_the_servers_packages_are_requirements_txt_without_the_windows(self) -> None:
        everything = _requirements(ROOT / "requirements.txt")
        server = _requirements(DOCKER / "requirements-server.txt")
        self.assertEqual(server, {k: v for k, v in everything.items() if k not in WINDOW_ONLY})

    def test_the_image_starts_the_server_on_data(self) -> None:
        text = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("AIRGRABBER_DATA_DIR=/data", text)
        self.assertIn(f"{IN_IMAGE_ENV}=1", text)
        self.assertIn('CMD ["python", "main.py", "--server"]', text)
        self.assertIn("COPY docker/requirements-server.txt", text)
        # The container starts as root for one thing, then never is again (EntrypointTests).
        self.assertIn("COPY docker/entrypoint.py /usr/local/bin/airgrabber-entrypoint.py", text)
        # -I: as root nothing is loaded from HOME, which is the data folder the server can write in.
        self.assertIn('ENTRYPOINT ["python", "-I", "/usr/local/bin/airgrabber-entrypoint.py"]', text)
        self.assertIn("tini", text)
        self.assertLess(text.index("HOME=/data"), text.index("ENTRYPOINT"))  # no user has a home there

    def test_the_health_check_looks_at_the_servers_sign_of_life(self) -> None:
        text = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        found = re.search(r"-mmin -(\d+)", text)
        assert found is not None
        self.assertIn(f"find {ALIVE_FILE.as_posix()} -mmin", text)
        self.assertGreater(int(found[1]) * 60, 2 * ALIVE_EVERY_S)

    def test_the_image_builds_the_away_helper_itself_and_hands_it_to_the_app(self) -> None:
        from app.services.away.helper import HELPER_ENV

        text = (DOCKER / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY helpers/away", text)
        self.assertIn("AS away-helper", text)
        self.assertIn("CGO_ENABLED=0", text)  # nothing from the system but the kernel
        self.assertIn("COPY --from=away-helper /out/airgrab-away /usr/local/bin/airgrab-away", text)
        self.assertIn(f"{HELPER_ENV}=/usr/local/bin/airgrab-away", text)
        self.assertLess(text.index("AS away-helper"), text.index("FROM python"))
        self.assertTrue((ROOT / "helpers" / "away" / "go.mod").is_file())
        self.assertTrue((ROOT / "helpers" / "away" / "go.sum").is_file())
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
        self.assertNotIn("helpers", ignored)  # the build needs its source

    def test_the_sample_compose_shares_the_nas_network(self) -> None:
        text = (DOCKER / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("network_mode: host", text)  # the finder's broadcast, home addresses
        self.assertIn(":/data", text)
        self.assertIn("no-new-privileges:true", text)
        self.assertIn("PUID", text)

    def test_the_try_workflow_publishes_nothing(self) -> None:
        text = (DOCKER / "try-image.yml").read_text(encoding="utf-8")
        code = "\n".join(line.partition(" #")[0] for line in text.splitlines() if not line.startswith("#"))
        self.assertIn("branches: [docker-try]", code)
        self.assertIn("contents: read", code)
        for word in ("secrets", "ghcr", "docker login", "docker push", "--push", "write"):
            self.assertNotIn(word, code)

    def test_the_release_sync_carries_them(self) -> None:
        tree = ast.parse((ROOT / "tools" / "sync_repo.py").read_text(encoding="utf-8"))
        published = {
            target.id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name) and target.id.startswith("PUBLISHED_")
        }
        self.assertIn("docker", published["PUBLISHED_DIRS"])
        self.assertIn("helpers", published["PUBLISHED_DIRS"])
        self.assertIn(".dockerignore", published["PUBLISHED_FILES"])

    def test_installed_windows_copies_never_get_them(self) -> None:
        from app.services.updates import APP_ENTRIES

        self.assertNotIn("docker", APP_ENTRIES)
        self.assertNotIn("helpers", APP_ENTRIES)  # the helper is fetched, checksum-verified


def _entrypoint() -> Any:
    """docker/entrypoint.py: no package, so by its file."""
    spec = importlib.util.spec_from_file_location("airgrabber_entrypoint", DOCKER / "entrypoint.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSystem:
    """A container: who it runs as, and whose the files are (by default the image's own user's)."""

    def __init__(
        self, owners: dict[Path, tuple[int, int]], *, user: int = 0, writable: bool = True, films: bool = True
    ) -> None:
        self.owners = owners
        self.now = user
        self.became: tuple[int, int, list[int]] | None = None
        self.given: dict[Path, tuple[int, int]] = {}
        self._writable = writable
        self.refuses_gifts = False
        self.films = films

    def user(self) -> int:
        return self.now

    def groups(self) -> list[int]:
        return [0, 44]  # root's own, and one of compose.yaml's `group_add`

    def owner(self, path: Path) -> tuple[int, int]:
        path.lstat()
        return self.given.get(path) or self.owners.get(path, (1000, 1000))

    def give(self, path: Path, uid: int, gid: int) -> None:
        if self.refuses_gifts:
            raise PermissionError
        self.given[path] = (uid, gid)

    def become(self, uid: int, gid: int, groups: Any) -> None:
        self.now, self.became = uid, (uid, gid, list(groups))

    def writable(self, folder: Path) -> bool:
        return self._writable

    def may_write(self, folder: Path) -> bool:
        return self.films


class EntrypointTests(unittest.TestCase):
    """The server itself never runs as root (docker/entrypoint.py)."""

    def setUp(self) -> None:
        self.entry = _entrypoint()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)

    def _prepare(self, system: FakeSystem, **environ: str) -> tuple[int, int]:
        self.entry.prepare(system, environ, self.data)
        assert system.became is not None
        self.assertNotIn(0, system.became[2])
        return system.became[:2]

    def test_a_folder_docker_made_is_given_to_the_images_user(self) -> None:
        system = FakeSystem({self.data: (0, 0)})
        self.assertEqual(self._prepare(system), (1000, 1000))
        self.assertEqual(system.given, {self.data: (1000, 1000)})

    def test_a_persons_folder_makes_the_server_that_person(self) -> None:
        system = FakeSystem({self.data: (1026, 100)})
        self.assertEqual(self._prepare(system), (1026, 100))
        self.assertEqual(system.given, {})
        self.assertEqual(self._prepare(FakeSystem({self.data: (1026, 0)})), (1026, 1000))  # never root's group

    def test_puid_and_pgid_win(self) -> None:
        system = FakeSystem({self.data: (1026, 100)})
        self.assertEqual(self._prepare(system, PUID="1030", PGID=" 101 "), (1030, 101))
        self.assertEqual(system.given, {self.data: (1030, 101)})
        self.assertEqual(self._prepare(FakeSystem({self.data: (0, 0)}), PUID="1030"), (1030, 1000))

    def test_root_and_nonsense_are_refused(self) -> None:
        for environ in ({"PUID": "0"}, {"PGID": "0"}, {"PUID": "00"}, {"PUID": "me"}, {"PUID": "-1"}, {"PUID": "4294967295"}):
            with self.subTest(environ=environ):
                system = FakeSystem({self.data: (0, 0)})
                with self.assertRaises(self.entry.CannotStart):
                    self.entry.prepare(system, environ, self.data)
                self.assertIsNone(system.became)

    def test_root_that_cannot_be_given_up_starts_nothing(self) -> None:
        for broken in (mock.Mock(), mock.Mock(side_effect=PermissionError)):  # changes nothing; is refused
            system = FakeSystem({self.data: (0, 0)})
            with mock.patch.object(system, "become", broken), self.assertRaises(self.entry.CannotStart):
                self.entry.prepare(system, {}, self.data)

    def test_what_another_user_left_in_airgrabbers_folder_is_given_too(self) -> None:
        (self.data / "airgrabber.db").touch()
        (self.data / "phone").mkdir()
        key = self.data / "phone" / "key.pem"
        key.touch()
        system = FakeSystem({self.data / "phone": (0, 0), key: (0, 0)})
        self._prepare(system)
        self.assertEqual(system.given, {self.data / "phone": (1000, 1000), key: (1000, 1000)})

    def test_a_folder_chosen_wrongly_keeps_its_owners(self) -> None:
        (self.data / "other").mkdir()
        (self.data / "import").mkdir()
        system = FakeSystem(dict.fromkeys((self.data, self.data / "other", self.data / "import"), (0, 0)))
        self._prepare(system)
        self.assertEqual(set(system.given), {self.data, self.data / "import"})

    def test_a_folder_that_stays_unwritable_gives_one_line_that_says_what_to_do(self) -> None:
        for user, owner in ((0, (0, 0)), (1026, (0, 0))):  # as root on a share; with `user:`
            system = FakeSystem({self.data: owner}, user=user, writable=False)
            system.refuses_gifts = True
            with self.subTest(user=user), self.assertRaises(self.entry.CannotStart) as raised:
                self.entry.prepare(system, {}, self.data)
            self.assertIn(f"user {user or 1000} ", str(raised.exception))
            self.assertIn("PUID", str(raised.exception))
            self.assertNotIn("\n", str(raised.exception))

    def test_with_user_in_compose_nothing_is_changed(self) -> None:
        system = FakeSystem({self.data: (0, 0)}, user=1026)
        self.entry.prepare(system, {"PUID": "1030"}, self.data)
        self.assertEqual((system.became, system.given), (None, {}))

    def test_a_films_folder_the_user_cannot_write_in_gives_one_warning_and_no_stop(self) -> None:
        for films in (True, False):
            system = FakeSystem({self.data: (1026, 100)}, user=1026, films=films)
            warning = self.entry.films_warning(system, self.data)
            with self.subTest(films=films):
                if films:
                    self.assertIsNone(warning)
                    continue
                self.assertIn("user 1026 ", warning)
                self.assertIn("PUID", warning)
                self.assertNotIn("\n", warning)
                self.assertNotIn(str(self.data), warning.replace(f":{self.data}", ""))  # the person's folder is never named
        self.assertIsNone(self.entry.films_warning(FakeSystem({}, films=False), self.data / "none"))  # not mounted: no line

    def test_the_films_warning_does_not_stop_the_start(self) -> None:
        system = FakeSystem({self.data: (1026, 100)}, films=False)
        self._prepare(system)  # prepare never looks at the films folder
        self.assertIsNotNone(self.entry.films_warning(system, self.data))

    def test_the_graphics_cards_group_comes_along(self) -> None:
        card, root = self.data / "renderD128", self.data / "card0"
        card.touch()
        root.touch()
        system = FakeSystem({card: (0, 105), root: (0, 0)})
        self.assertEqual(self.entry.graphics_groups(system, self.data), [105])
        self.assertEqual(self.entry.graphics_groups(system, self.data / "none"), [])

    def test_the_server_is_started_under_tini_only_after_that(self) -> None:
        with (
            mock.patch.object(self.entry, "prepare") as prepare,
            mock.patch.object(os, "execv", side_effect=SystemExit) as execv,
            self.assertRaises(SystemExit),
        ):
            self.entry.main(["python", "main.py", "--server"])
        prepare.assert_called_once()
        execv.assert_called_once_with("/usr/bin/tini", ["/usr/bin/tini", "--", "python", "main.py", "--server"])
        with (
            mock.patch.object(self.entry, "prepare", side_effect=self.entry.CannotStart("why.")),
            mock.patch.object(os, "execv") as execv,
            mock.patch("sys.stderr") as said,
            self.assertRaises(SystemExit) as ended,
        ):
            self.entry.main(["python", "main.py", "--server"])
        execv.assert_not_called()
        self.assertEqual(ended.exception.code, 1)
        self.assertIn("AirGrabber can't start: why.", "".join(str(one) for one in said.mock_calls))


class InImageTests(unittest.TestCase):
    def test_only_the_images_value_counts(self) -> None:
        for value, expected in (("1", True), ("0", False), ("", False)):
            with self.subTest(value=value), mock.patch.dict(os.environ, {IN_IMAGE_ENV: value}):
                self.assertIs(in_image(), expected)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(in_image())

    def test_the_image_has_no_package_check_at_its_start(self) -> None:
        source = inspect.getsource(main.main)
        self.assertIn("not in_image() and not ensure_requirements(paths)", source)


if __name__ == "__main__":
    unittest.main()
