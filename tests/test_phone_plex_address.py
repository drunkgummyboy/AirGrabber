"""The Plex address the phone is handed (app/services/phone/plex_address.py): pure cases, then
`/v1/hello` through the service with a fake list of servers. Nothing reaches a network."""

from __future__ import annotations

import unittest
from typing import Any

from app.models.plex import PlexConnection, PlexServer
from app.services.phone.plex_address import phone_plex_address
from app.services.phone.service import PhoneService
from tests.test_phone_service import HOME, PLEX, PLEX_TOKEN, ServiceCase

DIRECT = "https://192-168-1-5.0123abcd.plex.direct:32400"


def server(*connections: PlexConnection, machine_id: str = "a1b2") -> PlexServer:
    return PlexServer(machine_id=machine_id, name="Alex-NAS", connections=connections)


def local(uri: str, *, https: bool = False, plain: bool = False) -> PlexConnection:
    return PlexConnection(uri=uri, local=True, https=https, plain=plain)


def remote(uri: str) -> PlexConnection:
    return PlexConnection(uri=uri, local=False, https=True)


class AddressTests(unittest.TestCase):
    def asked(self, stored: str, *servers: PlexServer, mine: list[str] | None = None) -> Any:
        return phone_plex_address(stored, servers, "a1b2", lambda: mine or [])

    def test_a_plex_direct_name_stays_and_its_lan_address_comes_beside_it(self) -> None:
        self.assertEqual(self.asked(DIRECT), (DIRECT, "http://192.168.1.5:32400"))
        self.assertEqual(
            self.asked("https://10-0-0-9.abc.plex.direct:443"),
            ("https://10-0-0-9.abc.plex.direct:443", "http://10.0.0.9:443"),
        )

    def test_the_address_the_pc_reached_goes_first_then_plexs_others(self) -> None:
        listed = server(
            local("https://10-0-0-7.h.plex.direct:32400", https=True),
            local("https://192-168-1-5.h.plex.direct:32400", https=True),
            local("http://100.64.1.2:32400", plain=True),
            remote("https://84-12-0-3.h.plex.direct:32400"),
        )
        self.assertEqual(self.asked(DIRECT, listed), (DIRECT, "http://192.168.1.5:32400"))
        # With a stored address that spells nothing, Plex's own list decides: private IPv4 first.
        nothing = "https://plex.example.com"
        self.assertEqual(self.asked(nothing, listed), (nothing, "http://10.0.0.7:32400"))
        only_shared = server(
            local("http://fd00--7:32400", plain=True), local("http://100.64.1.2:32400", plain=True)
        )
        self.assertEqual(self.asked(nothing, only_shared)[1], "http://100.64.1.2:32400")

    def test_never_loopback_and_never_another_server_or_a_remote_one(self) -> None:
        listed = server(
            local("http://127.0.0.1:32400", plain=True),
            local("http://169.254.3.4:32400", plain=True),  # no router: not a home address
            remote("https://84-12-0-3.h.plex.direct:32400"),
            machine_id="other",
        )
        self.assertEqual(self.asked("https://plex.example.com", listed), ("https://plex.example.com", None))

    def test_this_pcs_own_plex_gets_this_pcs_home_address(self) -> None:
        for stored in ("https://127.0.0.1:32400", "http://localhost:32400", "https://[::1]:32400"):
            with self.subTest(stored=stored):
                self.assertEqual(
                    self.asked(stored, mine=["192.168.1.20", "10.0.0.7"]),
                    ("http://192.168.1.20:32400", None),  # the loopback one isn't offered, no twin
                )
        # Plex's own list wins over a guess from this PC's addresses.
        listed = server(local("https://192-168-1-5.h.plex.direct:32400", https=True))
        self.assertEqual(
            self.asked("https://127.0.0.1:32400", listed, mine=["10.0.0.7"]),
            ("http://192.168.1.5:32400", None),
        )
        # Nothing to name: the phone is left to plex.tv's connections.
        self.assertEqual(self.asked("https://127.0.0.1:32400", mine=["8.8.8.8", "127.0.0.1"]), ("", None))

    def test_an_ip_address_or_a_name_nothing_is_known_of_stays(self) -> None:
        self.assertEqual(
            self.asked("https://192.168.1.5:32400"),
            ("https://192.168.1.5:32400", "http://192.168.1.5:32400"),
        )
        self.assertEqual(self.asked("http://192.168.1.5:32400"), ("http://192.168.1.5:32400", None))
        self.assertEqual(self.asked("https://plex.example.com:32400"), ("https://plex.example.com:32400", None))
        self.assertEqual(self.asked("not an address"), ("not an address", None))
        # A public IP the PC reached it on (a port forward) isn't a home address: kept as it is.
        self.assertEqual(self.asked("https://84-12-0-3.h.plex.direct:32400")[0], "https://84-12-0-3.h.plex.direct:32400")

    def test_an_ipv6_address_goes_in_brackets(self) -> None:
        stored = "https://fd00-0-0-0-0-0-0-7.h.plex.direct:32400"
        self.assertEqual(self.asked(stored), (stored, "http://[fd00::7]:32400"))


class HelloTests(ServiceCase):
    async def hello_plex(self, **settings: str) -> dict[str, Any] | None:
        await self.settings.update(**PLEX)
        if settings:
            await self.settings.update(**settings)
        self.service = PhoneService(
            self.settings,
            self.paths,
            self.profiles,
            routes_factory=lambda: {},
            port=self.port,
            finder_port=self.finder_port,
            addresses=lambda: [HOME],
            plex_servers=lambda: (
                server(local("https://10-0-0-7.h.plex.direct:32400", https=True)),
            ),
        )
        self.addAsyncCleanup(self.service.aclose)
        await self.service.set_on(True)
        status, paired = await self.pair()
        self.assertEqual(status, 200)
        status, hello = await self.ask("GET", "/v1/hello", token=paired["token"])
        self.assertEqual(status, 200)
        self.assertEqual(hello["plex"], paired["plex"])  # pair and hello say the same
        await self.service.set_on(False)
        result: dict[str, Any] | None = hello["plex"]
        return result

    async def test_the_phone_gets_what_the_pc_uses_and_the_lan_address_beside_it(self) -> None:
        plex = await self.hello_plex()
        self.assertEqual(
            plex,
            {
                "uri": PLEX["plex_server_uri"],  # as an older Companion has always seen it
                "lan_uri": "http://192.168.1.5:32400",
                "token": PLEX_TOKEN,
                "server_id": "a1b2",
                "server_name": "Alex-NAS",
            },
        )

    async def test_a_loopback_address_is_never_handed_out(self) -> None:
        plex = await self.hello_plex(plex_server_uri="https://127.0.0.1:32400")
        assert plex is not None
        self.assertEqual(plex["uri"], "http://10.0.0.7:32400")  # Plex's own list says where
        self.assertNotIn("lan_uri", plex)  # the LAN address is `uri` itself
        self.assertNotIn("127.0.0.1", str(plex))

    async def test_a_name_with_nothing_to_work_out_stays_and_has_no_lan_twin(self) -> None:
        plex = await self.hello_plex(plex_server_uri="https://plex.example.com:32400", plex_server_id="zz")
        assert plex is not None
        self.assertEqual(plex["uri"], "https://plex.example.com:32400")
        self.assertNotIn("lan_uri", plex)


if __name__ == "__main__":
    unittest.main()
