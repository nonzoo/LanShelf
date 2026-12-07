from __future__ import annotations

import argparse
import ipaddress
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from lanshelf import __version__
from lanshelf.auth import Auth, generate_pin
from lanshelf.config import (
    DEFAULT_MAX_TRANSFERS,
    MAX_TRANSFERS_LIMIT,
    Settings,
)
from lanshelf.mdns import start_mdns
from lanshelf.pairing import pairing_url
from lanshelf.server import LanShelfServer, create_server

PROJECT_ROOT = Path(__file__).resolve().parent
WEB_ROOT = PROJECT_ROOT / "web"

VIRTUAL_ADAPTER_MARKERS = (
    "vethernet",
    "hyper-v",
    "virtualbox",
    "vboxnet",
    "vmware",
    "vmnet",
    "vpn",
    "tap-",
    "tun",
    "ppp",
    "ipsec",
    "isatap",
    "teredo",
    "tailscale",
    "zerotier",
    "wireguard",
    "wsl",
    "docker",
    "loopback",
    "bluetooth",
    "wifi direct",
    "wi-fi direct",
    "local area connection*",
    "local area connection *",
    "hosted network",
    "npcap",
    "hamachi",
    "radmin",
    "openvpn",
    "anyconnect",
    "globalprotect",
    "zscaler",
    "pangp",
    "default switch",
)

WIFI_ADAPTER_MARKERS = ("wi-fi", "wifi", "wireless", "wlan", "802.11")


@dataclass
class LanAddress:
    address: str
    interface: str = ""
    likely: bool = False
    virtual: bool = False


def adapter_is_virtual(name: str) -> bool:
    folded = name.casefold()
    return any(marker in folded for marker in VIRTUAL_ADAPTER_MARKERS)


def adapter_is_wifi(name: str) -> bool:
    folded = name.casefold()
    return any(marker in folded for marker in WIFI_ADAPTER_MARKERS)


def normalize_pin(raw: str) -> str:
    pin = raw.strip()
    if not pin.isascii() or not pin.isdigit() or not 4 <= len(pin) <= 12:
        raise ValueError("--pin must be 4 to 12 digits")
    return pin



def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="lanshelf",
        description="Share one folder with your phone over the local network.",
    )
    parser.add_argument(
        "--root",
        required=True,
        metavar="DIR",
        help="folder to share (required)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="TCP port to listen on (default: 8000)",
    )
    parser.add_argument(
        "--bind",
        default="0.0.0.0",
        metavar="ADDRESS",
        help="address to bind (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--pin",
        metavar="DIGITS",
        help=(
            "PIN required to open the share, 4-12 digits "
            "(a random 6-digit PIN is generated if omitted)"
        ),
    )
    parser.add_argument(
        "--max-transfers",
        type=int,
        default=DEFAULT_MAX_TRANSFERS,
        metavar="N",
        help=(
            "maximum simultaneous downloads/uploads "
            f"(default: {DEFAULT_MAX_TRANSFERS})"
        ),
    )
    parser.add_argument(
        "--no-uploads",
        action="store_true",
        help="disable uploads and make the share read-only",
    )

    parser.add_argument(
        "--no-mdns",
        action="store_true",
        help="do not publish lanshelf.local",
    )

    args = parser.parse_args(argv)

    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    if args.pin is not None:
        try:
            args.pin = normalize_pin(args.pin)
        except ValueError as exc:
            parser.error(str(exc))

    if not 1 <= args.max_transfers <= MAX_TRANSFERS_LIMIT:
        parser.error(
            f"--max-transfers must be between 1 and {MAX_TRANSFERS_LIMIT}"
        )
    return args



def resolve_share_root(raw: str) -> Path:
    root = Path(raw).expanduser()
    if not root.exists():
        raise ValueError(f"share folder does not exist: {root}")
    if not root.is_dir():
        raise ValueError(f"share path is not a folder: {root}")

    try:
        root = root.resolve()
    except OSError as exc:
        raise ValueError(f"cannot resolve share folder: {exc}") from exc

    home = Path.home().resolve()
    if root == home:
        print("WARNING: you are sharing your whole user profile.", file=sys.stderr)
    if root == Path(root.anchor):
        print("WARNING: you are sharing an entire drive.", file=sys.stderr)
    if root == PROJECT_ROOT:
        print(
            "WARNING: sharing the project folder exposes app.py and web/.",
            file=sys.stderr,
        )

    return root


def probe_default_ipv4() -> str | None:
    # A UDP "connect" sends no packets. It asks the OS which local address
    # it would use for an outside route, which is usually the Wi-Fi adapter.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            ip = probe.getsockname()[0]
    except OSError:
        return None
    return ip if not ip.startswith("127.") else None


def ipconfig_entries() -> list[tuple[str, str]]:
    """Return (adapter, IPv4) pairs parsed from Windows ipconfig."""
    if os.name != "nt":
        return []

    try:
        result = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []

    if result.returncode != 0:
        return []

    # ipconfig writes in the OEM code page, not the ANSI one.
    output = result.stdout.decode("oem", errors="replace")
    entries: list[tuple[str, str]] = []
    adapter = ""

    for raw_line in output.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue

        if not raw_line[:1].isspace() and stripped.endswith(":"):
            adapter = stripped[:-1].strip()
            continue

        if "IPv4" not in stripped:
            continue

        match = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", stripped)
        if match:
            entries.append((adapter, match.group(0)))

    return entries


def hostname_entries() -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                entries.append(("", ip))
    except OSError:
        pass
    return entries


def lan_ipv4_addresses() -> list[LanAddress]:
    probe = probe_default_ipv4()
    raw = ipconfig_entries()
    raw.extend(hostname_entries())
    if probe:
        raw.append(("", probe))

    found: dict[str, LanAddress] = {}
    for interface, address in raw:
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue

        if (
            parsed.version != 4
            or parsed.is_loopback
            or parsed.is_link_local
            or parsed.is_unspecified
        ):
            continue

        existing = found.get(address)
        if existing is None:
            found[address] = LanAddress(
                address=address,
                interface=interface,
                virtual=adapter_is_virtual(interface),
            )
        elif not existing.interface and interface:
            existing.interface = interface
            existing.virtual = adapter_is_virtual(interface)

    addresses = list(found.values())
    candidates = [item for item in addresses if not item.virtual]

    if candidates:
        # Prefer a Wi-Fi adapter even when a VPN currently owns the default
        # route; a phone on the same Wi-Fi needs the Wi-Fi address.
        wifi = [
            item for item in candidates if adapter_is_wifi(item.interface)
        ]
        target = next(
            (item for item in wifi if item.address == probe),
            wifi[0] if wifi else None,
        )
        if target is None:
            target = next(
                (item for item in candidates if item.address == probe),
                candidates[0],
            )
        target.likely = True

    addresses.sort(
        key=lambda item: (
            not item.likely,
            item.virtual,
            item.interface.casefold(),
            item.address,
        )
    )
    return addresses


def mdns_addresses(host: str) -> list[str]:
    if host in ("0.0.0.0", "::", ""):
        return [
            item.address
            for item in lan_ipv4_addresses()
            if not item.virtual
        ]

    if host in ("127.0.0.1", "::1", "localhost"):
        return []

    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return []

    if parsed.version != 4 or parsed.is_loopback:
        return []

    return [str(parsed)]


def print_qr_code(url: str) -> None:
    try:
        import io

        import qrcode
    except ImportError:
        print("QR:      pip install qrcode to print a scannable code.")
        return

    try:
        code = qrcode.QRCode(border=1)
        code.add_data(url)
        code.make(fit=True)

        # Render to a buffer first so a non-Unicode terminal gets the
        # fallback message instead of a half-printed code.
        buffer = io.StringIO()
        code.print_ascii(out=buffer, invert=True)
        rendered = buffer.getvalue()
        rendered.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except (
        AttributeError,
        LookupError,
        OSError,
        TypeError,
        UnicodeEncodeError,
        ValueError,
    ):
        print("QR:      this terminal cannot draw the QR code.")
        return

    print("Scan this QR code with your phone:")
    sys.stdout.write(rendered)
    sys.stdout.flush()


def print_banner(
    server: LanShelfServer,
    root: Path,
    pin: str,
    *,
    generated: bool,
) -> None:
    host, port = server.server_address[:2]

    print(f"LanShelf {__version__}")
    print(f"Serving: {root}")
    suffix = " (generated; use --pin to choose one)" if generated else ""
    print(f"PIN:     {pin}{suffix}")
    print(f"Transfers: up to {server.settings.max_transfers} at a time")
    uploads = "enabled" if server.settings.uploads_enabled else "disabled"
    print(f"Uploads: {uploads}")
    print(f"Local:   http://127.0.0.1:{port}")

    primary_url: str | None = None

    if host in ("0.0.0.0", "::", ""):
        addresses = lan_ipv4_addresses()
        real = [item for item in addresses if not item.virtual]
        virtual = [item for item in addresses if item.virtual]

        if not addresses:
            print("Network: no LAN IPv4 address found (check Wi-Fi).")
        else:
            if real:
                for index, item in enumerate(real):
                    label = "Network:" if index == 0 else "        "
                    details = [item.interface] if item.interface else []
                    if item.likely:
                        details.append("likely")
                    detail_text = f"  ({', '.join(details)})" if details else ""
                    print(
                        f"{label} http://{item.address}:{port}{detail_text}"
                    )
                    if item.likely and primary_url is None:
                        primary_url = f"http://{item.address}:{port}"

                if primary_url is None:
                    primary_url = f"http://{real[0].address}:{port}"
            else:
                print(
                    "Network: only virtual adapters found "
                    "(VPN/Hyper-V); check Wi-Fi."
                )

            for item in virtual:
                details = [item.interface] if item.interface else []
                details.extend(["virtual", "ignored"])
                print(
                    f"Other:   http://{item.address}:{port} "
                    f"({', '.join(details)})"
                )
    elif host not in ("127.0.0.1", "::1"):
        print(f"Network: http://{host}:{port}")
        primary_url = f"http://{host}:{port}"
    else:
        print("Network: unavailable (bound to loopback).")

    server.primary_url = primary_url

    if not server.settings.mdns_enabled:
        print("mDNS:    disabled")
    elif server.mdns_url:
        print(f"mDNS:    {server.mdns_url}")
    else:
        print(
            f"mDNS:    unavailable "
            f"({server.mdns_error or 'unknown error'})"
        )

    if primary_url:
        token, ttl = server.pairing.issue()
        pair_url = pairing_url(primary_url, token)
        print(f"Pair:    {pair_url}")
        print(f"         QR valid for {ttl // 60} minutes; PIN works too.")
        print_qr_code(pair_url)

    print("Press Ctrl+C to stop.")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        root = resolve_share_root(args.root)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not WEB_ROOT.is_dir():
        print(f"error: web folder not found: {WEB_ROOT}", file=sys.stderr)
        return 2

    generated = args.pin is None
    pin = generate_pin() if generated else args.pin
    auth = Auth(pin)
    settings = Settings(
        max_transfers=args.max_transfers,
        uploads_enabled=not args.no_uploads,
        mdns_enabled=not args.no_mdns,
    )

    try:
        server = create_server(
            args.bind,
            args.port,
            root,
            WEB_ROOT,
            auth,
            settings=settings,
        )
    except OSError as exc:
        print(
            f"error: could not listen on {args.bind}:{args.port}: {exc}",
            file=sys.stderr,
        )
        print("Hint: try another port, for example --port 8001.", file=sys.stderr)
        return 1

    if settings.mdns_enabled:
        server.attach_mdns(
            start_mdns(
                mdns_addresses(args.bind),
                server.server_address[1],
            )
        )
    print_banner(server, root, pin, generated=generated)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        server.server_close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())