# file:Heron desktop client

CustomTkinter desktop client for the file:Heron platform (migrated off
PySide6 in v0.4.0 - pure-Python GUI, ~10 MB of deps vs Qt6's ~150 MB).
Talks to the same REST API as the SPA - login (email/password + TOTP or
API token), browse Inbox & Outbox, download files, and create new
shares (direct multipart for ≤100 MB, TUS resumable for larger). With a
server v2.24.0 or newer that has secrets switched on, a **Secrets** tab
sends, requests, reveals and answers secrets; a revealed secret is masked
until *Show* and is dropped from the window when you leave it.

Windows-first. Linux + macOS source-runs the same; only the
release-build pipeline is Windows-only for now.

**Languages:** English and German, German in both forms of address
("Deutsch (Sie)" / "Deutsch (du)", chosen in Settings and saved to the account).
The first start uses the language of Windows. The client's languages are one
list in `src/fileheron_client/i18n.py`; adding one is described in
[`docs/adding-a-language.md`](../docs/adding-a-language.md).

**What the website does and this app does not:**

- **Folders.** A folder dropped on the upload area is refused; the app sends
  single files. Send a folder through the website, which keeps its structure.
  (A folder share you *receive* is saved with its folders.)
- **Two-factor set-up and passkeys.** Both are set up on the website. An
  account that signs in with a passkey uses an API token here.
- **Admin pages.** There are none; the app is for sending and receiving.

Inbox and Outbox load 200 shares at a time; **Load more** under the list
fetches the next 200 of the same search and filters.

## Install (end users)

Grab the latest `fileheron-client.exe` from the
[releases page](https://github.com/phoen-ix/fileHeron/releases) and
run it. It needs **Windows 10 or newer**: the `.exe` bundles Python 3.15, which
does not run on Windows 8.1 (since client-v1.6.0). First launch asks for the server URL
(e.g. `https://files.example.com`) and credentials. Config is
stored at `%LOCALAPPDATA%\fileHeron\config.json` (logs alongside it in
`Logs\`; note LOCAL AppData, not roaming). An **API token**, if you sign in
with one, is held in Windows Credential Manager (the OS keyring). A
password sign-in keeps its refresh cookie in memory for the life of the
process only - nothing about that session survives a restart, so you sign in
again next launch. (This said the refresh token was stored in Credential
Manager; it never has been - audit 2026-07-30, client-9.)

### Behind a corporate proxy or TLS inspection

The client trusts the **Windows certificate store** as well as the bundled
public-CA list, so an organisation's own root CA - the kind a TLS-inspecting
proxy presents, pushed to the machine by group policy - is accepted exactly as
your browser accepts it. No configuration needed.

An explicit proxy is read from the standard `HTTPS_PROXY` / `HTTP_PROXY`
environment variables. A proxy configured only through **automatic
configuration (PAC / WPAD)** is *not* discovered - Windows resolves those inside
WinHTTP, which this client does not use. If your browser reaches the server and
the client reports a connection error, set `HTTPS_PROXY` to the proxy your PAC
script would have chosen.

### Unsigned build - the SmartScreen warning is expected

The official `.exe` is **not code-signed**, so Windows SmartScreen shows a
"Windows protected your PC" prompt on first run - click **More info -> Run
anyway**.

**To check it was built here**, verify its build provenance attestation with
the [GitHub CLI](https://cli.github.com/). Each release's `.exe` carries one: a
signed statement, made by this repository's release workflow, that this exact
file was built from this repository at the release's tag. Someone who can only
replace the files on a release page cannot make one. (Releases published before
attestations were added have none.)

```powershell
# Must report a verified attestation from .github/workflows/client-release.yml
gh attestation verify .\fileheron-client.exe -R phoen-ix/fileHeron
```

The `fileheron-client.exe.sha256` next to the `.exe` is a **corruption check,
not proof of origin**: it is published in the same place as the `.exe`, so
whoever could replace one could replace both. It tells you the download arrived
whole:

```powershell
# PowerShell: this hash must equal the one in fileheron-client.exe.sha256
(Get-FileHash .\fileheron-client.exe -Algorithm SHA256).Hash.ToLower()
```

Want a signed binary? The build is fully reproducible from source - build it
yourself and Authenticode-sign it with your own certificate (see
[Build a Windows .exe locally](#build-a-windows-exe-locally)).

## Develop

```bash
cd client
python3 -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install --require-hashes --no-deps -r requirements-dev.lock
pip install --no-deps -e .
pytest                        # the whole suite: no GUI, no network, gated at 25% coverage
pytest tests/test_tus.py --no-cov   # a few files: without the coverage gate
python -m fileheron_client    # launches the GUI against the server URL the config dialog asks for
```

Python 3.15+. The runtime deps (customtkinter, tkinterdnd2, httpx, pydantic,
keyring, platformdirs) are all standard PyPI; no system packages required
beyond Python itself. Every one is permissively licensed (MIT/BSD/Apache), so
the published `.exe` can stay MIT - the date picker is built in-tree on stdlib
tkinter rather than pulling GPL-3.0 tkcalendar.

## Build a Windows .exe locally

```bash
pip install --require-hashes --no-deps -r requirements-dev.lock   # carries PyInstaller
pip install --no-deps -e .
pyinstaller pyinstaller.spec    # produces dist/fileheron-client.exe
```

The locks are resolved for Windows; regenerate them from the repository root after
changing `pyproject.toml`: `LOCK_PLATFORM=windows mise x uv@0.13.13 -- bash scripts/lock.sh client`.

PyInstaller's `--onefile` mode extracts the bundled assets to a temp
dir at runtime (~3 s cold start on Windows).

To ship a **signed** build to your own users, Authenticode-sign the output with
your code-signing certificate (this removes the SmartScreen warning as your
signature builds reputation):

```powershell
signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a `
  dist\fileheron-client.exe
```

## Release

Push a tag `client-vX.Y.Z` to trigger
`.github/workflows/client-release.yml`. The workflow builds the
Windows .exe and publishes it to the matching GitHub release.

Three files carry the version and must agree before you tag:
`pyproject.toml` (`version`), `src/fileheron_client/__init__.py`
(`__version__`) and `RELEASE_NOTES.md`, whose first five lines must name it
(`# Desktop client X.Y.Z`). `ci.yml`'s client-tests job checks that on every
push ("Client version files must agree"), and the release workflow checks all
three against the tag before it builds. `client-v*` tags are immutable, so a
tag whose build fails that check spends the number: bump all three, push, wait
for CI to pass, then tag.

```bash
git tag client-vX.Y.Z
git push origin client-vX.Y.Z
```

## Regenerate the icon

Source artwork is `assets/heron.svg` (copied from
`frontend/public/heron.svg`). To regenerate the `.ico` and `.png`
after the SVG changes:

```bash
pip install pillow cairosvg     # one-off, cairosvg is not in the dev lock
python scripts/make_icon.py
```

## Layout

```
client/
├── pyproject.toml
├── pyinstaller.spec
├── assets/                # heron.svg + generated icon.ico, icon.png
├── src/fileheron_client/
│   ├── __main__.py        # entry point
│   ├── config.py          # platformdirs + keyring
│   ├── models.py          # subset Pydantic mirrors of backend schemas
│   ├── api/               # httpx wrappers (auth, shares, files, uploads, secrets)
│   ├── secret_rules.py    # secret forms: blockers, presets, generator (no Tk)
│   ├── tus.py             # raw TUS 1.0.0 client (chunked PATCH + resume)
│   └── ui/                # CustomTkinter windows + workers
└── tests/                 # pytest, no GUI, no real network
```
