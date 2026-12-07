from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Callable

from lanshelf import __version__

SERVICE_TYPE = "_http._tcp.local."
BASE_NAME = "lanshelf"
MAX_MDNS_LABEL = 63


def sanitize_label(value: str) -> str:
    label = re.sub(r"[^a-z0-9-]+", "-", value.casefold()).strip("-")
    label = re.sub(r"-{2,}", "-", label)
    return label[:MAX_MDNS_LABEL].strip("-")


def mdns_candidates(hostname: str | None = None) -> list[str]:
    """Names to try, in order, when lanshelf.local is already taken."""
    names = [BASE_NAME]
    names.extend(f"{BASE_NAME}-{number}" for number in range(2, 10))

    fallback = sanitize_label(
        hostname if hostname is not None else socket.gethostname()
    )
    if fallback:
        fallback = f"{BASE_NAME}-{fallback}"
        fallback = fallback[:MAX_MDNS_LABEL].rstrip("-")
        if fallback not in names:
            names.append(fallback)

    return names


def usable_ipv4(addresses: list[str]) -> list[str]:
    """Keep real, unique IPv4 addresses that are worth advertising."""
    found: dict[str, None] = {}
    for raw in addresses:
        try:
            address = ipaddress.IPv4Address(raw)
        except ValueError:
            continue

        if (
            address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
        ):
            continue

        found[str(address)] = None

    return list(found)


@dataclass(frozen=True)
class MdnsResult:
    publisher: "MdnsPublisher | None" = None
    error: str | None = None

    @property
    def url(self) -> str | None:
        return self.publisher.url if self.publisher else None


class MdnsPublisher:
    def __init__(self, service: object, zeroconf: object, url: str) -> None:
        self._service = service
        self._zeroconf = zeroconf
        self.url = url

    def close(self) -> None:
        try:
            self._zeroconf.unregister_service(self._service)
        except Exception:
            pass
        try:
            self._zeroconf.close()
        except Exception:
            pass


def start_mdns(
    addresses: list[str],
    port: int,
    *,
    zc_factory: Callable[[], object] | None = None,
) -> MdnsResult:
    """Register lanshelf.local, falling back to another name on conflict."""
    usable = usable_ipv4(addresses)
    if not usable:
        return MdnsResult(error="no LAN IPv4 address to advertise")
    if not 0 < port < 65536:
        return MdnsResult(error="invalid port")

    try:
        from zeroconf import (
            DNSQuestionType,
            IPVersion,
            NonUniqueNameException,
            ServiceInfo,
            Zeroconf,
        )
    except ImportError:
        return MdnsResult(error="zeroconf is not installed")

    factory = zc_factory or Zeroconf
    try:
        try:
            # Some Windows setups resolve .local over IPv6 even when the
            # service only advertises an IPv4 address. Listen on both so
            # those queries still receive the A record.
            zeroconf = factory(ip_version=IPVersion.All)
        except TypeError:
            # Older zeroconf versions and test doubles may not take this.
            zeroconf = factory()
        except Exception:
            # IPv6 may be unavailable; IPv4-only is still useful.
            zeroconf = factory()
    except Exception as exc:
        return MdnsResult(error=f"could not start mDNS: {exc}")

    packed_addresses = [socket.inet_aton(address) for address in usable]

    for name in mdns_candidates():
        # The built-in conflict probe uses a unicast response. On Windows
        # that response can be delivered to the system mDNS resolver
        # instead of this process, so ask for a multicast response first.
        try:
            existing = zeroconf.get_service_info(
                SERVICE_TYPE,
                f"{name}.{SERVICE_TYPE}",
                timeout=750,
                question_type=DNSQuestionType.QM,
            )
        except Exception:
            existing = None
        if existing is not None:
            continue

        try:
            service = ServiceInfo(
                SERVICE_TYPE,
                f"{name}.{SERVICE_TYPE}",
                addresses=packed_addresses,
                port=port,
                properties={
                    "path": "/",
                    "version": __version__,
                },
                server=f"{name}.local.",
            )
            zeroconf.register_service(service)
        except NonUniqueNameException:
            continue
        except Exception as exc:
            zeroconf.close()
            return MdnsResult(
                error=f"mDNS registration failed: {exc}"
            )

        return MdnsResult(
            publisher=MdnsPublisher(
                service,
                zeroconf,
                f"http://{name}.local:{port}",
            )
        )

    zeroconf.close()
    return MdnsResult(error="no free mDNS name")