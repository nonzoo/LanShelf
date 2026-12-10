<p align="center">
  <img src="assets/lanshelf-logo.png" alt="LanShelf" width="170">
</p>

<h1 align="center">LanShelf</h1>

<p align="center">
  Share a folder with your phone over Wi-Fi. No cloud, no accounts.
</p>

<p align="center">
  <a href="https://github.com/nonzoo/LanShelf/releases">Download</a>
  ·
  <a href="https://github.com/nonzoo/LanShelf/issues">Report an issue</a>
  ·
  <a href="LICENSE">MIT License</a>
</p>

LanShelf is a small Windows app that turns a folder on your PC into a private
web file browser for your phone. Start the server, scan the QR code, then
browse, stream, download, or upload files over your local network.

![tests](https://github.com/nonzoo/LanShelf/actions/workflows/tests.yml/badge.svg)

<p align="center">
  <img src="assets/transfer-queue.png" alt="LanShelf transfer queue on a phone showing a completed ZIP download and active uploads" width="360">
</p>

<p align="center">
  <em>Uploads, ZIP downloads, live progress, and the queue — all from the phone.</em>
</p>

## Features

- **Instant sharing** — pick a folder, start the server, scan the QR code.
- **PIN fallback** — log in from any browser on the same network.
- **Browse and stream** — open files in the phone browser without copying them
  to the cloud.
- **Downloads** — save one file or several files as a ZIP.
- **Uploads** — send files from the phone to the PC in resumable chunks.
- **Transfer queue** — five active transfers by default, configurable up to 20.
- **Windows context menu** — right-click a folder and choose **Share with
  LanShelf**.
- **Per-user install** — no administrator rights required for the app itself.

## Requirements

- Windows 10 or Windows 11, 64-bit.
- The PC and phone on the same Wi-Fi or LAN.
- A modern browser on the phone.

## Install

Download the latest installer from the
[Releases page](https://github.com/nonzoo/LanShelf/releases). The first
self-signed build is published as a pre-release:

```text
LanShelf-2.1.0-setup.exe
```

Run it normally. LanShelf installs for the current user in
`%LOCALAPPDATA%\Programs\LanShelf`, so no administrator rights are needed to
install or run the app.

> **Beta and code signing**
>
> This build is not signed by a public certificate authority, so Windows
> SmartScreen may show **"Windows protected your PC"**. Choose
> **More info → Run anyway**.
>
> The installer also asks whether to trust the LanShelf certificate. **Yes**
> enables the Windows 11 primary **Share with LanShelf** menu and elevates only
> a small trust helper. **No** continues normally and keeps the legacy menu
> under **Show more options**.
>
> A public code-signing certificate is planned. Until then, verify the installer
> hash published with each release.

## Use

1. Launch **LanShelf** from the Start menu.
2. Choose the folder you want to share.
3. Click **Start server**.
4. Scan the QR code with your phone, or open the shown URL and enter the PIN.
5. If the phone cannot connect, click **Firewall…** and allow LanShelf on
   private networks.

The tray menu can show the window, copy the URL, show the QR code, stop the
server, or quit. Starting LanShelf again focuses the existing instance.

### Share with LanShelf

Right-click a folder in File Explorer:

- **Windows 11:** **Share with LanShelf** appears in the primary menu.
- **Windows 10, or when package registration is unavailable:** the same command
  appears under **Show more options**.

You can also share a folder from a terminal:

```powershell
LanShelf.exe --share "C:\Users\you\Documents"
```

If LanShelf is already running, the folder is handed to the existing window.

### Settings

- **Port** — 1024 to 65535; the default is 8000.
- **Max transfers** — 1 to 20; the default is 5.
- **Allow uploads** — on by default.

## Security and privacy

- LanShelf only listens on your local network. It does not use a cloud service,
  an account, or telemetry.
- A six-digit PIN is required. Login attempts are rate-limited per address.
- QR login uses a single-use token that expires after five minutes.
- Sessions expire after 12 hours; generating a new PIN revokes existing sessions
  and pairing tokens.
- Write requests require a CSRF token. File paths are checked against the shared
  folder to block traversal outside it.
- The optional firewall rule allows inbound connections on the private profile
  only.

LanShelf serves plain HTTP on the LAN. Do not port-forward it or expose it to
the internet. Guest Wi-Fi networks that block device-to-device traffic
("AP isolation") will prevent the phone from connecting.

## Uninstall

Use **Settings → Apps → Installed apps → LanShelf → Uninstall**, or
**Control Panel → Programs and Features**. The uninstaller removes the app, the
registered context-menu package, and the legacy Explorer menu entries.

## Build from source

Requirements:

- Python 3.14
- Node.js (for the JavaScript tests)
- Inno Setup 6
- Visual Studio Build Tools with the MSVC x64 toolset and the Windows SDK
  (only for the Windows 11 context-menu DLL)

```powershell
py -3.14 -m pip install -r requirements-build.txt
winget install --id JRSoftware.InnoSetup -e
powershell -NoProfile -ExecutionPolicy Bypass -File build\build.ps1
```

The build runs the tests, generates the icon, packages the app with PyInstaller,
builds the context-menu package, and compiles the installer into `dist\`.

Without a signing certificate the build is unsigned, and the Windows 11 primary
menu will not appear; the legacy menu still works. Signing instructions are in
[`build/context-menu/README.md`](build/context-menu/README.md).

Run the tests directly with:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tests\run.ps1
```

## Project layout

```text
lanshelf/           HTTP server, authentication, uploads, transfers
lanshelf/desktop/   Tkinter UI, tray, settings, context menu
web/                phone web UI
build/              PyInstaller spec, Inno Setup script, context menu
tests/              Python and JavaScript tests
```

## Contributing

Issues and pull requests are welcome. Run `tests\run.ps1` before opening a pull
request and keep the change focused.

## License

[MIT](LICENSE) © 2026 NazaTekh LTD
