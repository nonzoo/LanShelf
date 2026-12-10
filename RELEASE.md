# Release checklist

Use this for every public release.

## 1. Preflight

- [ ] Version is consistent:
  - `lanshelf/__init__.py` (`__version__`)
  - `build/version_info.txt` (`2.1.0.0`)
  - `build/LanShelf.iss` (`MyAppVersion`)
  - `build/context-menu/AppxManifest.xml` (`Version="2.1.0.0"`)
  - `build/context-menu/build-context-menu.ps1` (`-Version` default)
- [ ] `LICENSE` and `README.md` are current.
- [ ] `git status` is clean.
- [ ] `powershell -NoProfile -ExecutionPolicy Bypass -File tests\run.ps1`
      passes (Python and JavaScript).
- [ ] Clean Windows 11 VM test:
  - installer completes;
  - certificate prompt: **Yes** and **No** paths both install;
  - **Share with LanShelf** in the primary menu;
  - folder and background launches work;
  - taskbar icon is the blue LanShelf icon;
  - legacy menu is under **Show more options**;
  - uploads, downloads, ZIP, and QR/PIN login work;
  - uninstall removes the package and both menus.

## 2. Build

```powershell
cd C:\Users\osade\Documents\PyShare
.\build\build.ps1 `
    -SigningThumbprint B9E27C2819A8B528003ACB86EA306448026DE62F `
    -Publisher "CN=NazaTekh LTD"
```

Expected output:

```text
dist\LanShelf-2.1.0-setup.exe
```

## 3. Verify the build

```powershell
Get-AuthenticodeSignature .\dist\context-menu\LanShelfShell.dll |
    Format-List Status, SignerCertificate
Get-AuthenticodeSignature .\dist\context-menu\LanShelf.ContextMenu.msix |
    Format-List Status, SignerCertificate
Get-FileHash .\dist\LanShelf-2.1.0-setup.exe -Algorithm SHA256
```

The DLL must report `Valid`. The setup exe is unsigned in the beta; publish its
SHA256 instead.

## 4. Tag and publish

```powershell
git add -A
git commit -m "Release v2.1.0"
git tag v2.1.0
git push origin main
git push origin v2.1.0
```

Create a GitHub Release for `v2.1.0`:

- Title: `LanShelf 2.1.0`
- Mark **This is a pre-release** while the build is not signed by a public CA.
  GitHub's `/releases/latest` link ignores pre-releases, so the README points
  to the Releases page instead.
- Attach `dist\LanShelf-2.1.0-setup.exe`.
- Attach `SHA256SUMS.txt`.
- Paste the release notes below and adjust if needed.

```powershell
"$((Get-FileHash .\dist\LanShelf-2.1.0-setup.exe -Algorithm SHA256).Hash.ToLower())  LanShelf-2.1.0-setup.exe" |
    Set-Content -Encoding ASCII .\dist\SHA256SUMS.txt
```

## 5. Release notes template

```markdown
## LanShelf 2.1.0

Share a folder with your phone over Wi-Fi. No cloud, no accounts.

### Highlights

- Windows 11 **Share with LanShelf** in the primary File Explorer menu.
- Legacy **Show more options** menu on Windows 10 and as a fallback.
- QR pairing with single-use, five-minute tokens; PIN fallback.
- Resumable uploads, ZIP downloads, and a configurable transfer queue.
- Per-user install with no administrator rights required.

### Install

1. Download `LanShelf-2.1.0-setup.exe`.
2. Windows SmartScreen may warn because this beta is not signed by a public
   certificate authority: choose **More info → Run anyway**.
3. When asked to trust the LanShelf certificate:
   - **Yes** enables the Windows 11 primary context menu and elevates only the
     trust helper.
   - **No** continues with the legacy **Show more options** menu.
4. Verify the download:

   ```text
   <sha256>  LanShelf-2.1.0-setup.exe
   ```

### Requirements

- Windows 10 or Windows 11, 64-bit
- PC and phone on the same Wi-Fi or LAN

### Known limitations

- The installer is not yet signed by a public CA, so SmartScreen warnings are
  expected.
- The Windows 11 primary menu requires the certificate trust step.
- Plain HTTP on the LAN; do not expose LanShelf to the internet.

Full documentation: https://github.com/nonzoo/LanShelf
```

## 6. After publishing

- [ ] Download the release asset from GitHub and install it on the clean VM.
- [ ] Confirm the published SHA256 matches the local file.
- [ ] Close the milestone / open the next one.
- [ ] Keep `signpath.md` in mind for the next release after the project has
      some traction.
