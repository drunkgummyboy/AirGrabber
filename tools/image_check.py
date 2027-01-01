"""Starts AirGrabber's Docker image for real and looks whether it does what the server promises.

    python -m tools.image_check IMAGE [--offline] [--keep] [--previous IMAGE] [--image-file FOLDER]

For a machine with Docker (GitHub's runners: docker/try-image.yml); standard library only. Every
check says ok, FAILED or skipped with why; the exit code is 1 when one failed. The server runs on a
Docker network without a way out, so it starts as on a NAS without internet and no site is asked
anything (its own Prowlarr would try torrent sites); yt-dlp's and Prowlarr's Linux builds are
fetched and started apart from it, given no sites (`--offline` leaves those two out).

`--previous` is the image of the version before (what a NAS already runs): a data folder it made is started on this
image (migrated, the copy kept in `.previous`, the device still paired) and then on the previous image again (the way
back). `--image-file` makes tools/image_file.py's file for the older Synology Docker from the image, as the last thing
(it removes the image), loads the file again the way Docker's window does and starts the loaded copy; only the amd64 image
has one.

What is looked at inside the container is tools/image_probe/probe.py's; sitecustomize.py beside it
says in the log when anything asks for a window's package. The data folders are made for the run
and deleted after it (`--keep` leaves them).

Never printed: the pairing code, a device's token, ids, keys and addresses (`Secrets.clean` goes
over everything that is shown, the container's log included).
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import hmac
import http.client
import json
import os
import ntpath
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROBE = Path(__file__).resolve().parent / "image_probe"
PORTS = (58760, 47760)  # app/identity.py's phone_ports
OWN_USER = 1000  # docker/entrypoint.py's DEFAULT_ID
NAS_USER, NAS_GROUP = 1026, 100  # a Synology's first user, in its group "users"
START_WAIT_S = 90.0
STOP_LIMIT_S = 10.0  # what `docker stop` gives by itself
CODE_FILE = "/data/pairing-code.txt"
SAID = "image check: a window's package was asked for:"  # image_probe/sitecustomize.py
STOPPED = "AirGrabber stopped (server mode)"
FORGE_STARTED = "MediaForge started"  # app/forge/runtime.py
CANNOT_START = "AirGrabber can't start:"  # docker/entrypoint.py
NO_SERVER = "the server didn't come up"


class Failed(Exception):
    """A check's answer is no; `str()` says what was seen."""


class Skipped(Exception):
    """A check that couldn't be done; `str()` says why."""


class Secrets:
    """Everything shown goes through `clean`."""

    _PATTERNS = (
        re.compile(r"\b[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}\b"),  # a pairing code
        re.compile(r"\b[0-9a-fA-F]{32,}\b"),  # ids, keys, fingerprints
        re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b(?::\d+)?"),
        re.compile(r"https?://\S+"),
    )

    def __init__(self) -> None:
        self._known: set[str] = set()

    def add(self, *values: str) -> None:
        self._known.update(value for value in values if len(value) >= 4)

    def clean(self, text: str) -> str:
        for value in sorted(self._known, key=len, reverse=True):
            text = text.replace(value, "***")
        for pattern in self._PATTERNS:
            text = pattern.sub("***", text)
        return text


@dataclass(slots=True)
class Report:
    secrets: Secrets
    results: list[tuple[str, str, str]] = field(default_factory=list)  # (state, check, detail)

    def add(self, state: str, check: str, detail: str = "") -> None:
        detail = " ".join(self.secrets.clean(detail).split())
        self.results.append((state, check, detail))
        print(f"{state:<8}{check}{': ' + detail if detail else ''}", flush=True)

    @property
    def failed(self) -> list[tuple[str, str]]:
        return [(check, detail) for state, check, detail in self.results if state == "FAILED"]


class Docker:
    """The docker command. A command's own words are never shown: they can hold an address."""

    def run(
        self, *args: str, timeout: float = 120.0, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(
            ["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
        if check and done.returncode != 0:
            raise Failed(f"`docker {args[0]}` ended with {done.returncode}: {done.stderr.strip()[-200:]}")
        return done

    def load(self, archive: Path, timeout: float = 600.0) -> str:
        """`docker load` of a .tar.gz, unpacked on the way as a NAS's Docker window does; what Docker says."""
        with subprocess.Popen(
            ["docker", "load"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        ) as process:
            assert process.stdin is not None
            try:
                with gzip.open(archive, "rb") as packed:
                    while chunk := packed.read(1 << 20):
                        process.stdin.write(chunk)
            except (OSError, EOFError) as exc:
                process.kill()
                raise Failed(f"the file can't be unpacked ({type(exc).__name__})") from None
            finally:
                with contextlib.suppress(OSError):
                    process.stdin.close()
            said = process.stdout.read().decode("utf-8", "replace") if process.stdout else ""
            if process.wait(timeout) != 0:
                raise Failed(f"`docker load` ended with {process.returncode}: {said.strip()[-200:]}")
            return said


# -- a device --------------------------------------------------------------------------------------


def proof(code: str, side: str, fingerprint: str) -> str:
    """app/services/phone/invites.py's `device_proof` (side "device:") and `server_proof`."""
    key = code.strip().replace("-", "").upper().encode()
    return hmac.new(key, (side + fingerprint).encode(), hashlib.sha256).hexdigest()


class Device:
    """One app: it takes the certificate it sees at pairing and no other after that."""

    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port
        self.fingerprint = ""
        self.token = ""
        self.id = ""

    def ask(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # its own certificate: known by its fingerprint
        connection = http.client.HTTPSConnection(self.host, self.port, timeout=15, context=context)
        try:
            connection.connect()
            assert isinstance(connection.sock, ssl.SSLSocket)
            seen = hashlib.sha256(connection.sock.getpeercert(binary_form=True) or b"").hexdigest()
            if self.fingerprint and seen != self.fingerprint:
                raise Failed("the server shows another certificate than before")
            self.fingerprint = seen
            headers = {"X-Companion-Kind": "pc", "Content-Type": "application/json"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            connection.request(method, path, json.dumps(body) if body is not None else None, headers)
            answer = connection.getresponse()
            said = json.loads(answer.read() or b"{}")
            return answer.status, said if isinstance(said, dict) else {}
        finally:
            connection.close()

    def pair(self, code: str) -> dict[str, Any]:
        """Paired with a typed code: never sent, only a proof of it over the certificate seen."""
        self.ask("GET", "/v1/hello")  # refused, but it shows the certificate
        status, said = self.ask(
            "POST", "/v1/pair",
            {"invite_proof": proof(code, "device:", self.fingerprint), "name": "Image check"},
        )
        if status != 200:
            raise Failed(f"pairing was answered with {status}")
        self.token, self.id = str(said.get("token", "")), str(said.get("phone_id", ""))
        if said.get("fingerprint_proof") != proof(code, "server:", self.fingerprint):
            raise Failed("the server didn't prove that it knew the code")
        return said

    def hello(self) -> dict[str, Any]:
        status, said = self.ask("GET", "/v1/hello")
        if status != 200:
            raise Failed(f"hello was answered with {status}")
        if self.id and said.get("phone_id") != self.id:
            raise Failed("the server takes it for another device")
        return said


# -- the container ---------------------------------------------------------------------------------


class Server:
    """One container of the image on one data folder."""

    def __init__(self, docker: Docker, image: str, network: str, data: Path, secrets: Secrets) -> None:
        self._docker = docker
        self._image = image
        self._network = network
        self._secrets = secrets
        self.data = data
        self.name = f"airgrabber-check-{uuid.uuid4().hex[:8]}"

    def start(self, *options: str) -> None:
        """A new container, as compose.yaml has it (but for the network and the probe)."""
        self.remove()
        self._docker.run(
            "run", "--detach", "--name", self.name, "--network", self._network,
            "--security-opt", "no-new-privileges:true", "--health-interval", "5s",
            "--volume", f"{self.data}:/data", "--volume", f"{PROBE}:/probe:ro",
            "--env", "PYTHONPATH=/probe", *options, self._image,
        )

    def again(self) -> None:
        self._docker.run("start", self.name)

    def remove(self) -> None:
        self._docker.run("rm", "--force", "--volumes", self.name, check=False)

    def state(self, look: str) -> str:
        return self._docker.run("inspect", "--format", look, self.name).stdout.strip()

    @property
    def running(self) -> bool:
        return self.state("{{.State.Running}}") == "true"

    def log(self) -> str:
        done = self._docker.run("logs", self.name, check=False)
        return done.stdout + done.stderr

    def inside(self, *command: str, user: str | None = None, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
        as_user = ("--user", user) if user else ()
        return self._docker.run("exec", *as_user, self.name, *command, check=False, timeout=timeout)

    def look(self, what: str) -> Any:
        return self.answer(self.inside("python", "/probe/probe.py", what), what)

    def look_stopped(self, what: str, user: int = OWN_USER) -> Any:
        """The same, in a container of its own on this data folder, as the user the server is."""
        done = self._docker.run(
            "run", "--rm", "--network", "none", "--user", f"{user}:{user}",
            "--volume", f"{self.data}:/data", "--volume", f"{PROBE}:/probe:ro",
            "--entrypoint", "python", self._image, "/probe/probe.py", what, check=False,
        )
        return self.answer(done, what)

    @staticmethod
    def answer(done: subprocess.CompletedProcess[str], what: str) -> Any:
        try:
            said = json.loads(done.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise Failed(f"the look at {what} gave no answer (exit {done.returncode})") from None
        if isinstance(said, dict) and set(said) == {"error"}:
            raise Failed(f"the look at {what} ended in {said['error']}")
        return said

    def address(self) -> str:
        found = self.state("{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}")
        self._secrets.add(found)
        return found

    def device(self, known: Device | None = None) -> Device:
        """A device that reaches this container (with what `known` keeps), once its port answers."""
        until = time.monotonic() + START_WAIT_S
        while time.monotonic() < until:
            if not self.running:
                raise Failed(f"the container stopped with exit code {self.state('{{.State.ExitCode}}')}")
            for port in PORTS:
                device = Device(self.address(), port)
                if known is not None:
                    device.fingerprint, device.token, device.id = known.fingerprint, known.token, known.id
                try:
                    device.ask("GET", "/v1/hello")
                except (OSError, http.client.HTTPException, ValueError):
                    continue
                return device
            time.sleep(0.5)
        raise Failed(f"no port answered in {START_WAIT_S:.0f} s")

    def code(self) -> str:
        """The first device's pairing code; never shown."""
        until = time.monotonic() + START_WAIT_S
        while time.monotonic() < until:
            lines = self.inside("cat", CODE_FILE).stdout.splitlines()
            if lines:
                self._secrets.add(lines[0], lines[0].replace("-", ""))
                return lines[0]
            if not self.running:
                raise Failed(f"the container stopped with exit code {self.state('{{.State.ExitCode}}')}")
            time.sleep(0.5)
        raise Failed(f"no pairing code in the data folder after {START_WAIT_S:.0f} s")

    def forge_up(self) -> None:
        """Waits for MediaForge's own word that it started (its folder is there earlier, made for the video tools)."""
        until = time.monotonic() + 60
        while FORGE_STARTED not in self.log():
            if time.monotonic() > until:
                raise Failed("it didn't say that MediaForge started within a minute")
            time.sleep(2)

    def stop(self) -> tuple[float, int]:
        """`docker stop` as anyone gives it: how long it took and the exit code."""
        begun = time.monotonic()
        self._docker.run("stop", self.name)
        return time.monotonic() - begun, int(self.state("{{.State.ExitCode}}"))


# -- the checks ------------------------------------------------------------------------------------


def server_process(found: list[dict[str, Any]]) -> dict[str, Any]:
    """The server's own process among the container's; Failed when it is missing, or root's, or
    any other process is root's."""
    servers = [one for one in found if one["server"] and not one["tini"]]
    if not servers:
        raise Failed("no server process in the container")
    if any(one["uid"] == 0 for one in found):
        raise Failed("a process runs as root: " + ", ".join(sorted({one["program"] for one in found if one["uid"] == 0})))
    return servers[0]


def log_trouble(log: str) -> str | None:
    """What a log shows that a start should not: a traceback (its last lines' kinds), or None."""
    if "Traceback (most recent call last)" not in log:
        return None
    log = log[log.index("Traceback (most recent call last)") :]
    kinds = re.findall(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt))\b", log, re.MULTILINE)
    places = re.findall(r'^\s+File "(?:/app/)?([^"]+)", line (\d+)', log, re.MULTILINE)
    where = f" near {places[-1][0]}:{places[-1][1]}" if places else ""
    return f"{log.count('Traceback (most recent call last)')} traceback(s), {', '.join(dict.fromkeys(kinds)) or 'no kind'}{where}"


class Check:
    def __init__(
        self, docker: Docker, image: str, work: Path, *, offline: bool,
        previous: str | None = None, image_file: Path | None = None,
    ) -> None:
        self._docker = docker
        self._image = image
        self._work = work
        self._offline = offline
        self._previous = previous
        self._image_file = image_file
        self.secrets = Secrets()
        self.report = Report(self.secrets)
        self.network = f"airgrabber-check-{uuid.uuid4().hex[:8]}"
        self.servers: list[Server] = []
        self._device: Device | None = None
        self._code = ""

    def one(self, check: str, look: Callable[[], str | None], needs: object = True) -> bool:
        """One check: `look` gives a detail to show, raises Failed or Skipped. False unless ok."""
        if not needs:
            self.report.add("skipped", check, NO_SERVER)
            return False
        try:
            self.report.add("ok", check, look() or "")
            return True
        except Skipped as why:
            self.report.add("skipped", check, str(why))
        except Failed as why:
            self.report.add("FAILED", check, str(why))
        except Exception as exc:  # the check itself broke: said by its kind, the others go on
            self.report.add("FAILED", check, f"the check ended in {type(exc).__name__}")
        return False

    def server(self, folder: str, owner: str | None = None, image: str | None = None) -> Server:
        """A server on a data folder: `owner` made it, or (None) nobody did, so Docker will."""
        data = self._work / folder
        if owner is not None:
            data.mkdir()
            self._as_root(data, "chown", owner, "/folder")
        return self.on(data, image)

    def on(self, data: Path, image: str | None = None) -> Server:
        """A server of `image` (this one's by default) on a data folder that is there."""
        made = Server(self._docker, image or self._image, self.network, data, self.secrets)
        self.servers.append(made)
        return made

    def _as_root(self, folder: Path, *command: str) -> None:
        self._docker.run(
            "run", "--rm", "--network", "none", "--volume", f"{folder}:/folder",
            "--entrypoint", command[0], self._image, *command[1:],
        )

    def run(self) -> Report:
        self._docker.run("network", "create", "--internal", self.network)
        self._programs()
        self._life()
        self._older_and_newer()
        self._whose_folder()
        self._from_the_previous()
        self._windows_backup()
        self._fetched()
        self._as_a_file()  # last: it removes the image
        return self.report

    def clean_up(self, *, keep: bool) -> None:
        for server in self.servers:
            server.remove()
        self._docker.run("network", "rm", self.network, check=False)
        if not keep:
            with contextlib.suppress(Failed):  # what is there belongs to the containers' users
                self._as_root(self._work, "find", "/folder", "-mindepth", "1", "-delete")
            shutil.rmtree(self._work, ignore_errors=True)

    # -- what comes with the image --

    def _plain(self, *command: str) -> subprocess.CompletedProcess[str]:
        """A program of the image on its own, as the server's user."""
        return self._docker.run(
            "run", "--rm", "--network", self.network, "--user", f"{OWN_USER}:{OWN_USER}",
            "--entrypoint", command[0], self._image, *command[1:], check=False,
        )

    def _programs(self) -> None:
        def ffmpeg() -> str:
            # What the phone-sized copies, Cast sound and who's who ask of it.
            made = self._plain(
                "sh", "-c",
                "ffmpeg -v error -nostdin -readrate 8 -f lavfi -i color=c=black:s=256x144:d=1 "
                "-f lavfi -i sine=d=1 -c:v libx265 -x265-params log-level=error -c:a aac "
                "-f matroska /tmp/x.mkv && ffprobe -v error -show_entries stream=codec_name -of json /tmp/x.mkv",
            )
            if made.returncode != 0:
                raise Failed(f"exit {made.returncode}: {made.stderr.strip()[-200:]}")
            streams = json.loads(made.stdout)["streams"]
            if [one["codec_name"] for one in streams] != ["hevc", "aac"]:
                raise Failed("it made something else than H.265 with AAC sound")
            version = self._plain("ffmpeg", "-version").stdout.split()[2:3]
            encoders = self._plain("ffmpeg", "-v", "error", "-encoders").stdout
            cards = [one for one in ("hevc_vaapi", "hevc_qsv", "hevc_nvenc") if one in encoders]
            return f"ffmpeg {' '.join(version)}, H.265 and AAC made and read back; also built with {', '.join(cards) or 'no card encoder'}"

        def away() -> str:
            # No way out and nothing on its input: it starts, says it is ready and ends.
            done = self._plain(
                "timeout", "60", "/usr/local/bin/airgrab-away",
                "-dir", "/tmp", "-forward", "58760=127.0.0.1:58760",
            )
            events = [json.loads(line).get("event") for line in done.stdout.splitlines() if line.startswith("{")]
            if "ready" not in events:
                raise Failed(f"exit {done.returncode}, it said {events or 'nothing'}")
            return f"it started and ended (exit {done.returncode})"

        self.one("ffmpeg and ffprobe work", ffmpeg)
        self.one("the away helper runs on this processor", away)
        self.one("a graphics card makes the phone-sized copies", self._no_card)

    @staticmethod
    def _no_card() -> str:
        raise Skipped("this machine has no graphics card to give to a container")

    # -- a server's life --

    def _life(self) -> None:
        server = self.server("made-by-docker")
        begun = time.monotonic()

        def comes_up() -> str:
            server.start()
            code = server.code()
            seconds = time.monotonic() - begun
            self._device = server.device()
            self._code = code
            return f"in {seconds:.0f} s, on a data folder that didn't exist (Docker made it as root)"

        def pairs() -> str:
            assert self._device is not None
            said = self._device.pair(self._code)
            self.secrets.add(self._device.token, self._device.id, self._device.fingerprint)
            if said.get("manager") is not True:
                raise Failed("the first device isn't a manager")
            if server.inside("cat", CODE_FILE).returncode == 0:
                raise Failed("paired, but pairing-code.txt is still there")
            return "as a manager; pairing-code.txt is gone"

        def hello() -> str:
            assert self._device is not None
            said = self._device.hello()
            about = said.get("server") or {}
            wanted = {"kind": "server", "platform": "linux", "in_image": True, "version": server.look("version")}
            if about != wanted:
                raise Failed(f"hello's server says {about}")
            return f"in_image true, {about['version']} on {about['platform']}"

        def not_root() -> str:
            found = server.look("processes")
            it = server_process(found)
            if it["uid"] != OWN_USER or not any(one["pid"] == 1 and one["tini"] for one in found):
                raise Failed(f"user {it['uid']}, process 1 is {[one['program'] for one in found if one['pid'] == 1]}")
            if server.look("owners") != [OWN_USER]:
                raise Failed("not everything in the data folder is that user's")
            return f"user {it['uid']}, like everything in the data folder; tini is process 1"

        def healthy() -> str:
            until = time.monotonic() + 90
            while (state := server.state("{{.State.Health.Status}}")) != "healthy":
                if time.monotonic() > until:
                    raise Failed(f"Docker says {state}")
                time.sleep(2)
            return "Docker says healthy"

        def forge() -> str:
            server.forge_up()
            if server.inside("test", "-f", "/data/forge/forge.db").returncode != 0:
                raise Failed("it started, but its database isn't in the data folder")
            return "it says so, and its database is there"

        def no_window() -> str:
            asked = sorted({line.split(SAID, 1)[1].strip() for line in server.log().splitlines() if SAID in line})
            if asked:
                raise Failed("asked for " + ", ".join(asked))
            return "nothing asked for tkinter or the window's packages"

        def quiet_log() -> str:
            log = server.log()
            trouble = log_trouble(log)
            if trouble:
                raise Failed(trouble)
            return f"no traceback; {log.count(' WARNING ')} warnings, {log.count(' ERROR ')} errors"

        up = self.one("the server comes up and pairing-code.txt appears", comes_up)
        paired = self.one("a device pairs with that code", pairs, up)
        self.one("hello knows it is the image", hello, paired)
        self.one("it doesn't run as root", not_root, up)
        self.one("the health check says so", healthy, up)
        self.one("MediaForge starts", forge, up)
        self.one("nothing on the server's path wants a window", no_window, up)
        self.one("its log is clean", quiet_log, up)
        self._again(server, up, paired)

    def _again(self, server: Server, up: bool, paired: bool) -> None:
        def stops() -> str:
            seconds, code = server.stop()
            if code != 0:
                raise Failed(f"exit code {code} after {seconds:.1f} s")
            if seconds > STOP_LIMIT_S:
                raise Failed(f"it took {seconds:.1f} s")
            if STOPPED not in server.log():
                raise Failed("exit code 0, but the log doesn't say that it closed")
            found = server.look_stopped("databases")
            if not all(one is not None and one["whole"] for one in found.values()):
                raise Failed(f"databases: {found}")
            return f"in {seconds:.1f} s, exit code 0, both databases whole"

        def still_paired() -> str:
            assert self._device is not None
            self._device = server.device(self._device)
            self._device.hello()
            if server.inside("cat", CODE_FILE).returncode == 0:
                raise Failed("a new pairing code was made though a device is paired")
            return "the same device, the same certificate, no new code"

        def new_container() -> str:
            server.start()  # as after a pull: another container, the same folder
            return still_paired()

        def after_a_kill() -> str:
            self._docker.run("kill", server.name)
            server.again()
            return still_paired()

        def stopped_early() -> str:
            server.stop()
            server.again()
            time.sleep(0.7)
            seconds, code = server.stop()
            if seconds > STOP_LIMIT_S - 1:
                raise Failed(f"it took {seconds:.1f} s (exit code {code})")
            server.again()
            still_paired()
            return f"ended in {seconds:.1f} s (exit code {code}), and the next start works"

        self.one("docker stop ends it cleanly within 10 s", stops, up)
        self.one("a new container keeps the data and the device", new_container, paired)
        self.one("a start after a kill works", after_a_kill, paired)
        self.one("docker stop in the middle of a start", stopped_early, paired)

    # -- another version's database --

    def _older_and_newer(self) -> None:
        server = self.server("versions", owner=f"{OWN_USER}:{OWN_USER}")

        def older() -> str:
            before = server.look_stopped("older")
            server.start()
            server.code()
            now = server.look("schema")
            if f"airgrabber.db.v{before}" not in server.look("names")["previous"]:
                raise Failed(f"no copy of v{before} was kept")
            server.stop()
            found = server.look_stopped("databases")["airgrabber.db"]
            if found != {"whole": True, "schema": now}:
                raise Failed(f"the database is now {found}")
            return f"v{before} kept, then migrated to v{now}"

        def newer() -> str:
            server.start()
            device = server.device()
            device.pair(server.code())
            self.secrets.add(device.token, device.id, device.fingerprint)
            server.stop()
            now = server.look_stopped("newer")
            server.again()
            server.device(device).hello()
            if f"airgrabber.db.v{now + 1}.newer" not in server.look("names")["data"]:
                raise Failed("the newer database wasn't kept beside it")
            return f"v{now + 1} put aside, v{now} back, the device still paired"

        self.one("a database of an older image is copied, then migrated", older)
        self.one("a database of a newer image is put aside, the copy put back", newer)

    # -- whose folder --

    def _whose_folder(self) -> None:
        mine = self.server("a-persons", owner=f"{NAS_USER}:{NAS_GROUP}")
        roots = self.server("still-roots", owner="0:0")

        def runs_as(uid: int, gid: int) -> None:
            mine.device()
            mine.code()
            it = server_process(mine.look("processes"))
            if (it["uid"], it["gid"]) != (uid, gid) or 0 in it["groups"]:
                raise Failed(f"it runs as {it['uid']}:{it['gid']}, groups {it['groups']}")
            if mine.look("owners") != [uid]:
                raise Failed("not everything in the data folder is that user's")

        def as_its_owner() -> str:
            mine.start()
            runs_as(NAS_USER, NAS_GROUP)
            return f"{NAS_USER}:{NAS_GROUP}"

        def as_told() -> str:
            mine.start("--env", "PUID=1234", "--env", "PGID=1235")
            runs_as(1234, 1235)
            return "PUID 1234, PGID 1235, and what was there is that user's now"

        def one_line() -> str:
            roots.start("--user", f"{NAS_USER}:{NAS_GROUP}")
            until = time.monotonic() + 30
            while roots.running and time.monotonic() < until:
                time.sleep(0.5)
            lines = [line for line in roots.log().splitlines() if line.strip()]
            if roots.running or len(lines) != 1 or not lines[0].startswith(CANNOT_START):
                raise Failed(f"{len(lines)} lines in the log, running: {roots.running}")
            return lines[0]

        self.one("it runs as the person who made the data folder", as_its_owner)
        self.one("it runs as PUID / PGID", as_told)
        self.one("a folder it may not write in gives one clear line", one_line)

    # -- the image before this one --

    def _from_the_previous(self) -> None:
        if self._previous is None:
            self.one("a data folder of the previous image starts on this one", self._no_previous)
            self.one("the previous image starts on it again (the way back)", self._no_previous)
            return
        old = self.server("from-the-previous", owner=f"{NAS_USER}:{NAS_GROUP}", image=self._previous)
        new = self.on(old.data)
        known: list[Device] = []
        state = {"before": 0, "after": 0, "was": ""}

        def made() -> str:
            old.start()
            device = old.device()
            device.pair(old.code())
            self.secrets.add(device.token, device.id, device.fingerprint)
            known.append(device)
            old.forge_up()  # a data folder as a NAS has it: both databases
            state["was"] = str(old.look("version"))
            old.stop()
            return f"the previous image is {state['was']}; its device is paired"

        def migrated() -> str:
            before = new.look_stopped("databases", NAS_USER)["airgrabber.db"]
            if before is None or not before["whole"]:
                raise Failed(f"the folder's database was {before}")
            state["before"] = before["schema"]
            new.start()
            new.device(known[0]).hello()
            state["after"] = int(new.look("schema"))
            new.forge_up()
            names = new.look("names")
            if state["after"] != state["before"] and f"airgrabber.db.v{state['before']}" not in names["previous"]:
                raise Failed(f"v{state['before']} was migrated to v{state['after']} and no copy was kept")
            log = new.log()
            if trouble := log_trouble(log):
                raise Failed(trouble)
            if not new.running:
                raise Failed("it stopped")
            new.stop()
            found = new.look_stopped("databases", NAS_USER)
            if not all(one is not None and one["whole"] for one in found.values()):
                raise Failed(f"databases: {found}")
            moved = f"migrated v{state['before']} to v{state['after']}, the copy kept" if state["before"] != state["after"] else f"schema v{state['after']} both, nothing to migrate"
            return f"{state['was']} to {new.look_stopped('version', NAS_USER)}: {moved}; the device is still paired"

        def back() -> str:
            old.start()
            old.device(known[0]).hello()
            if trouble := log_trouble(old.log()):
                raise Failed(trouble)
            old.stop()
            found = old.look_stopped("databases", NAS_USER)["airgrabber.db"]
            if found != {"whole": True, "schema": state["before"]}:
                raise Failed(f"the database is now {found}, not v{state['before']}")
            return f"it starts, the device is still paired, the database is v{state['before']} again"

        made_ok = self.one("a data folder of the previous image is made", made)
        migrated_ok = self.one("a data folder of the previous image starts on this one", migrated, made_ok)
        self.one("the previous image starts on it again (the way back)", back, migrated_ok)

    @staticmethod
    def _no_previous() -> str:
        raise Skipped("no --previous image")

    # -- a backup made on Windows --

    def _windows_backup(self) -> None:
        server = self.server("windows-backup")
        state: dict[str, Any] = {}

        def loaded() -> str:
            server.start()
            device = server.device()
            device.pair(server.code())
            self.secrets.add(device.token, device.id, device.fingerprint)
            state["device"] = device
            backup = server.look("windows_backup")
            status, checked = device.ask("POST", "/v1/backup/check", {"backup": backup})
            summary = checked.get("summary") or {}
            if status != 200 or (summary.get("people"), summary.get("shows")) != (2, 1):
                raise Failed(f"the check was answered with {status}, it holds {summary.get('people')} people and {summary.get('shows')} shows")
            status, answer = device.ask("POST", "/v1/backup/load", {"backup": backup, "mode": "replace"})
            result = answer.get("result") or {}
            if status != 200:
                raise Failed(f"the load was answered with {status}")
            if not result.get("settings_replaced") or result.get("counts", {}).get("shows_added") != 1:
                raise Failed(f"the load did {result}")
            wrong = [name for name in ("prowlarr_kept", "folders_kept") if result.get(name) is not True]
            if wrong:
                raise Failed("it didn't keep what belongs to the other machine: " + ", ".join(wrong))
            return "2 people and a show came in; the Windows PC's own Prowlarr and folders were left"

        def stays_right() -> str:
            device: Device = state["device"]
            status, saved = device.ask("GET", "/v1/backup")
            settings = saved.get("settings") or {}
            drives = {name: str(settings[name]) for name in ("download_dir", "movie_download_dir", "subtitles_folder") if settings.get(name)}
            if status != 200 or len(saved.get("shows") or []) != 1 or len(saved.get("profiles") or []) != 2:
                raise Failed(f"saving again was answered with {status}: {len(saved.get('profiles') or [])} people")
            if any(ntpath.splitdrive(value)[0] for value in drives.values()):
                raise Failed("a folder with a drive letter is still in the settings")
            if "127.0.0.1:9696" in str(settings.get("prowlarr_url", "")):
                raise Failed("the Windows PC's own Prowlarr address is in the settings")
            return "no Windows folder and no foreign Prowlarr address in its settings; the people and the show are saved again"

        def restarts() -> str:
            server.stop()
            server.start()
            server.device(state["device"]).hello()
            log = server.log()
            if trouble := log_trouble(log):
                raise Failed(trouble)
            if "Ignoring invalid stored settings" in log:
                raise Failed("it says stored settings are invalid")
            return "after a restart it is up, the device is still paired, no invalid settings"

        done = self.one("a backup made on Windows loads into the image", loaded)
        kept = self.one("what the load left is right in the settings", stays_right, done)
        self.one("it starts again on what the load stored", restarts, kept)

    # -- the image as a file for the older Synology Docker --

    def _as_a_file(self) -> None:
        if self._image_file is None:
            return
        state: dict[str, Any] = {}

        def made() -> str:
            from tools import image_file  # stdlib only, like this tool

            arch = json.loads(self._docker.run("image", "inspect", self._image).stdout)[0]["Architecture"]
            if arch != image_file.ARCH:
                raise Skipped(f"only the {image_file.ARCH} image has one, this is {arch}")
            version = image_file.source_version()
            if version is None:
                raise Failed("this folder has no version")
            out = self._image_file
            assert out is not None
            described = image_file.pack(self._image, version, out, image_file.RealDocker())
            file, size = str(described["file"]), int(str(described["size"]))
            state.update(names=image_file.names(version), path=out / file)
            return f"{file}, {size / 1e6:.0f} MB, with its .sha256 and {image_file.INDEX}"

        def loads_again() -> str:
            for server in self.servers:
                server.remove()
            names = state["names"]
            self._docker.run("image", "rm", "--force", self._image, *names)
            if self._docker.run("image", "inspect", names[0], check=False).returncode == 0:
                raise Failed("the image is still there: loading proves nothing")
            said = self._docker.load(state["path"])
            for name in names:
                if f"Loaded image: {name}" not in said:
                    raise Failed(f"`docker load` doesn't say it loaded {name}")
            kinds = {json.loads(self._docker.run("image", "inspect", name).stdout)[0]["Architecture"] for name in names}
            if kinds != {"amd64"}:
                raise Failed(f"the loaded image is {sorted(kinds)}")
            return "both names are back, as Docker's Add from file does it"

        def starts() -> str:
            begun = time.monotonic()
            server = self.server("from-the-file", image=state["names"][0])
            server.start()
            server.code()
            server.device()
            until = time.monotonic() + 90
            while (health := server.state("{{.State.Health.Status}}")) != "healthy":
                if time.monotonic() > until:
                    raise Failed(f"Docker says {health}")
                time.sleep(2)
            return f"the loaded copy is up and healthy after {time.monotonic() - begun:.0f} s"

        made_ok = self.one("the image makes the file for the older Synology Docker", made)
        loaded_ok = self.one("the file loads again", loads_again, made_ok)
        self.one("the loaded copy starts", starts, loaded_ok)

    # -- what it fetches by itself --

    def _fetched(self) -> None:
        def fetched(what: str) -> Any:
            if self._offline:
                raise Skipped("--offline")
            done = self._docker.run(
                "run", "--rm", "--volume", f"{PROBE}:/probe:ro", self._image,
                "python", "/probe/probe.py", what, check=False, timeout=400,
            )
            return Server.answer(done, what)

        def ytdlp() -> str:
            if fetched("ytdlp") is not True:
                raise Failed("fetched, but it doesn't start")
            return "fetched, checked and started"

        def prowlarr() -> str:
            said = fetched("prowlarr")
            if not all(said.values()):
                raise Failed(", ".join(f"{name}: {'yes' if yes else 'no'}" for name, yes in said.items()))
            return "fetched, checked, answers on a port of its own, ends when asked"

        self.one("yt-dlp's Linux build", ytdlp)
        self.one("AirGrabber's own Prowlarr's Linux build", prowlarr)


# -- telling it ------------------------------------------------------------------------------------


def annotated(report: Report) -> Iterator[str]:
    """GitHub's annotations: what failed, readable without signing in (it shows ten a step)."""
    for check, detail in report.failed[:9]:
        text = f"{check}: {detail}"[:300]
        yield "::error::" + text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")


def annotated_log(server: Server, secrets: Secrets) -> str:
    """The end of a container's log as one annotation."""
    title = f"The log, data folder {server.data.name}"
    return f"::warning title={title}::" + log_tail(server, secrets, 12).replace("%", "%25").replace("\n", "%0A")


def summary(report: Report, size: str) -> str:
    rows = [f"| {state} | {check} | {detail.replace('|', '/')} |" for state, check, detail in report.results]
    return "\n".join([f"### The image ({size})", "", "| | Check | |", "|---|---|---|", *rows, ""])


def log_tail(server: Server, secrets: Secrets, lines: int = 60) -> str:
    return "\n".join(secrets.clean(line)[:240] for line in server.log().splitlines()[-lines:])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("image")
    parser.add_argument("--offline", action="store_true", help="fetch nothing (no yt-dlp, no Prowlarr)")
    parser.add_argument("--keep", action="store_true", help="leave the data folders")
    parser.add_argument("--previous", metavar="IMAGE", help="the image of the version before: checks the way over and back")
    parser.add_argument("--image-file", type=Path, metavar="FOLDER", help="make tools/image_file.py's file there, load it again and start it (last)")
    args = parser.parse_args(argv)
    docker = Docker()
    about = json.loads(docker.run("image", "inspect", args.image).stdout)[0]
    size = f"{about['Architecture']}, {about['Size'] / 1e6:.0f} MB"
    print(f"Image: {size}", flush=True)
    check = Check(
        docker, args.image, Path(tempfile.mkdtemp(prefix="airgrabber-check-")), offline=args.offline,
        previous=args.previous, image_file=args.image_file,
    )
    logs: list[str] = []
    try:
        check.run()
        if check.report.failed:
            logs = [annotated_log(server, check.secrets) for server in check.servers]
            for server in check.servers:
                print(f"\n--- the log's end, data folder {server.data.name} ---")
                print(log_tail(server, check.secrets), flush=True)
    finally:
        check.clean_up(keep=args.keep)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for line in annotated(check.report):
            print(line, flush=True)
        for line in logs:
            print(line, flush=True)
    if step := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(step, "a", encoding="utf-8") as file:
            file.write(summary(check.report, size))
    counts = {state: sum(one[0] == state for one in check.report.results) for state in ("ok", "FAILED", "skipped")}
    print(f"{counts['ok']} ok, {counts['FAILED']} failed, {counts['skipped']} skipped")
    return 1 if check.report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
