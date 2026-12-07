from __future__ import annotations

import builtins
import socket
import sys
import types
import unittest
from unittest import mock

from lanshelf import __version__
from lanshelf.mdns import (
    BASE_NAME,
    MAX_MDNS_LABEL,
    SERVICE_TYPE,
    MdnsResult,
    mdns_candidates,
    sanitize_label,
    start_mdns,
    usable_ipv4,
)


class FakeNonUniqueNameException(Exception):
    pass


class FakeDNSQuestionType:
    QM = "QM"


class FakeIPVersion:
    All = "All"


class FakeServiceInfo:
    def __init__(
        self,
        service_type: str,
        name: str,
        addresses: list[bytes],
        port: int,
        properties: dict[str, str],
        server: str,
    ) -> None:
        self.type = service_type
        self.name = name
        self.addresses = addresses
        self.port = port
        self.properties = properties
        self.server = server


class FakeZeroconf:
    def __init__(self, ip_version: object = None) -> None:
        self.ip_version = ip_version
        self.existing: dict[str, object] = {}
        self.conflict_on_register: set[str] = set()
        self.registered: list[FakeServiceInfo] = []
        self.unregistered: list[FakeServiceInfo] = []
        self.closed = False
        self.queries: list[tuple[str, str, int, object]] = []

    def get_service_info(
        self,
        service_type: str,
        name: str,
        timeout: int = 0,
        question_type: object = None,
    ) -> object | None:
        self.queries.append((service_type, name, timeout, question_type))
        return self.existing.get(name)

    def register_service(self, info: FakeServiceInfo) -> None:
        if info.name in self.conflict_on_register:
            raise FakeNonUniqueNameException(info.name)
        self.registered.append(info)

    def unregister_service(self, info: FakeServiceInfo) -> None:
        self.unregistered.append(info)

    def close(self) -> None:
        self.closed = True


def fake_zeroconf_module() -> types.ModuleType:
    module = types.ModuleType("zeroconf")
    module.DNSQuestionType = FakeDNSQuestionType
    module.IPVersion = FakeIPVersion
    module.NonUniqueNameException = FakeNonUniqueNameException
    module.ServiceInfo = FakeServiceInfo
    module.Zeroconf = FakeZeroconf
    return module


class MdnsNameTests(unittest.TestCase):
    def test_candidates_start_with_lanshelf_and_numbered_fallbacks(self) -> None:
        names = mdns_candidates("DAVV")

        self.assertEqual(names[0], BASE_NAME)
        self.assertEqual(names[1:9], [f"{BASE_NAME}-{n}" for n in range(2, 10)])
        self.assertEqual(names[-1], f"{BASE_NAME}-davv")

    def test_candidates_use_a_sanitized_hostname(self) -> None:
        names = mdns_candidates("My PC!")

        self.assertEqual(names[-1], f"{BASE_NAME}-my-pc")
        self.assertLessEqual(len(names[-1]), MAX_MDNS_LABEL)

    def test_candidates_drop_an_empty_or_duplicate_hostname(self) -> None:
        self.assertNotIn(f"{BASE_NAME}-", mdns_candidates("---"))
        self.assertEqual(
            mdns_candidates(BASE_NAME).count(f"{BASE_NAME}-{BASE_NAME}"),
            1,
        )

    def test_sanitize_label_collapses_separators(self) -> None:
        self.assertEqual(sanitize_label("  My   PC!! "), "my-pc")
        self.assertEqual(sanitize_label("---"), "")


class UsableIpv4Tests(unittest.TestCase):
    def test_keeps_real_addresses_and_removes_duplicates(self) -> None:
        addresses = usable_ipv4(
            [
                "127.0.0.1",
                "169.254.1.1",
                "0.0.0.0",
                "224.0.0.251",
                "not-an-address",
                "192.168.1.77",
                "10.0.0.2",
                "192.168.1.77",
            ]
        )

        self.assertEqual(addresses, ["192.168.1.77", "10.0.0.2"])

    def test_rejects_ipv6(self) -> None:
        self.assertEqual(usable_ipv4(["fe80::1", "::1"]), [])


class StartMdnsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = fake_zeroconf_module()
        self.patch = mock.patch.dict(sys.modules, {"zeroconf": self.module})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def start(self, addresses: list[str], port: int = 8000, **kwargs):
        return start_mdns(addresses, port, **kwargs)

    def test_registers_lanshelf_local_with_the_lan_address(self) -> None:
        fake = FakeZeroconf()

        def factory(ip_version: object = None) -> FakeZeroconf:
            fake.ip_version = ip_version
            return fake

        result = self.start(["192.168.1.77"], zc_factory=factory)

        self.assertIsNone(result.error)
        self.assertIsNotNone(result.publisher)
        self.assertEqual(result.url, "http://lanshelf.local:8000")
        self.assertEqual(fake.ip_version, FakeIPVersion.All)

        service = fake.registered[0]
        self.assertEqual(service.type, SERVICE_TYPE)
        self.assertEqual(service.name, f"lanshelf.{SERVICE_TYPE}")
        self.assertEqual(service.server, "lanshelf.local.")
        self.assertEqual(service.port, 8000)
        self.assertEqual(service.addresses, [socket.inet_aton("192.168.1.77")])
        self.assertEqual(service.properties["path"], "/")
        self.assertEqual(service.properties["version"], __version__)

    def test_conflict_check_asks_for_a_multicast_response(self) -> None:
        fake = FakeZeroconf()
        self.start(["192.168.1.77"], zc_factory=lambda **_: fake)

        service_type, name, timeout, question_type = fake.queries[0]
        self.assertEqual(service_type, SERVICE_TYPE)
        self.assertEqual(name, f"lanshelf.{SERVICE_TYPE}")
        self.assertEqual(timeout, 750)
        self.assertEqual(question_type, FakeDNSQuestionType.QM)

    def test_existing_service_falls_back_to_the_next_name(self) -> None:
        fake = FakeZeroconf()
        fake.existing[f"lanshelf.{SERVICE_TYPE}"] = object()
        result = self.start(["192.168.1.77"], zc_factory=lambda **_: fake)

        self.assertEqual(result.url, "http://lanshelf-2.local:8000")
        self.assertEqual(fake.registered[0].name, f"lanshelf-2.{SERVICE_TYPE}")
        self.assertEqual(fake.registered[0].server, "lanshelf-2.local.")

    def test_registration_conflict_falls_back_to_the_next_name(self) -> None:
        fake = FakeZeroconf()
        fake.conflict_on_register.add(f"lanshelf.{SERVICE_TYPE}")
        result = self.start(["192.168.1.77"], zc_factory=lambda **_: fake)

        self.assertEqual(result.url, "http://lanshelf-2.local:8000")
        self.assertEqual(fake.registered[0].name, f"lanshelf-2.{SERVICE_TYPE}")

    def test_all_names_taken_closes_zeroconf(self) -> None:
        fake = FakeZeroconf()
        fake.existing = {
            f"{name}.{SERVICE_TYPE}": object()
            for name in mdns_candidates()
        }
        result = self.start(["192.168.1.77"], zc_factory=lambda **_: fake)

        self.assertIsNone(result.publisher)
        self.assertEqual(result.error, "no free mDNS name")
        self.assertTrue(fake.closed)

    def test_no_usable_address_does_not_start_zeroconf(self) -> None:
        called = False

        def factory(**_: object) -> FakeZeroconf:
            nonlocal called
            called = True
            return FakeZeroconf()

        result = self.start(["127.0.0.1"], zc_factory=factory)

        self.assertEqual(result.error, "no LAN IPv4 address to advertise")
        self.assertFalse(called)

    def test_invalid_port_does_not_start_zeroconf(self) -> None:
        called = False

        def factory(**_: object) -> FakeZeroconf:
            nonlocal called
            called = True
            return FakeZeroconf()

        for port in (0, 65536, -1):
            result = self.start(["192.168.1.77"], port=port, zc_factory=factory)
            self.assertEqual(result.error, "invalid port")

        self.assertFalse(called)

    def test_factory_failure_is_reported(self) -> None:
        def factory(**_: object) -> FakeZeroconf:
            raise OSError("boom")

        result = self.start(["192.168.1.77"], zc_factory=factory)

        self.assertIsNone(result.publisher)
        self.assertEqual(result.error, "could not start mDNS: boom")

    def test_old_factory_without_ip_version_kwarg_still_works(self) -> None:
        fake = FakeZeroconf()

        def factory(**kwargs: object) -> FakeZeroconf:
            if "ip_version" in kwargs:
                raise TypeError("unexpected keyword")
            fake.ip_version = None
            return fake

        result = self.start(["192.168.1.77"], zc_factory=factory)

        self.assertIsNone(result.error)
        self.assertEqual(result.url, "http://lanshelf.local:8000")
        self.assertIsNone(fake.ip_version)

    def test_ipv6_startup_failure_falls_back_to_ipv4(self) -> None:
        fake = FakeZeroconf()

        def factory(**kwargs: object) -> FakeZeroconf:
            if kwargs.get("ip_version") is not None:
                raise OSError("IPv6 unavailable")
            fake.ip_version = None
            return fake

        result = self.start(["192.168.1.77"], zc_factory=factory)

        self.assertIsNone(result.error)
        self.assertEqual(result.url, "http://lanshelf.local:8000")
        self.assertIsNone(fake.ip_version)

    def test_missing_zeroconf_is_graceful(self) -> None:
        real_import = builtins.__import__

        def fake_import(name: str, *args: object, **kwargs: object):
            if name == "zeroconf" or name.startswith("zeroconf."):
                raise ImportError("no zeroconf")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            result = start_mdns(["192.168.1.77"], 8000)

        self.assertIsNone(result.publisher)
        self.assertEqual(result.error, "zeroconf is not installed")


class PublisherTests(unittest.TestCase):
    def test_result_url_is_none_without_a_publisher(self) -> None:
        self.assertIsNone(MdnsResult().url)
        self.assertEqual(MdnsResult(error="x").error, "x")

    def test_close_unregisters_and_closes(self) -> None:
        module = fake_zeroconf_module()
        fake = FakeZeroconf()

        with mock.patch.dict(sys.modules, {"zeroconf": module}):
            result = start_mdns(
                ["192.168.1.77"],
                8000,
                zc_factory=lambda **_: fake,
            )

        service = fake.registered[0]
        result.publisher.close()

        self.assertEqual(fake.unregistered, [service])
        self.assertTrue(fake.closed)


if __name__ == "__main__":
    unittest.main()
