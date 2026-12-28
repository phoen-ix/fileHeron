"""On-disk config + keyring-backed secret storage.

Config (server URL, last email, etc.) lives in a JSON file under
the platform-appropriate user-config dir (``%LOCALAPPDATA%\\fileHeron``
on Windows, ``~/.config/fileheron`` elsewhere). LOCAL, not roaming:
``platformdirs`` defaults to ``roaming=False``, so a support instruction naming
``%APPDATA%`` sends the operator to an empty folder. Logs are one level in,
under ``Logs\\``.

The only secret persisted here is an **API token**, in the OS keyring, so it
survives a restart without ever landing in a flat file. A PASSWORD sign-in is
not persisted at all: its refresh cookie lives in the requests session for the
life of the process. This module's docstring claimed the refresh token was
stored in the keyring too - it never has been, and the difference is exactly
what an operator needs to know to answer "what is on this laptop"
(audit 2026-07-30, client-9).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import keyring
import platformdirs

from .i18n import t

APP_NAME = "fileHeron"
KEYRING_SERVICE = "fileheron-client"
# The same bounds api/download_segmented.MAX_CONNECTIONS enforces at the call
# site; clamped here too so a hand-edited config.json cannot carry a value the
# UI would otherwise display as-is.
MIN_DOWNLOAD_CONNECTIONS = 1
MAX_DOWNLOAD_CONNECTIONS = 8

_log = logging.getLogger("fileheron_client.config")


def _config_dir() -> Path:
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False))


def config_path() -> Path:
    return _config_dir() / "config.json"


def log_dir() -> Path:
    """Directory holding crash.log / trace.log / app.log. Single source of
    truth for both the startup logging setup and the Settings "Open log
    folder" button."""
    d = Path(platformdirs.user_log_dir(APP_NAME, appauthor=False))
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class ClientConfig:
    server_url: str = ""
    last_email: Optional[str] = None
    auth_kind: str = "password"  # 'password' | 'api_token'
    # v0.4.16: gate verbose diagnostic logging (trace.log breadcrumbs,
    # app.log, heartbeat polling). crash.log + faulthandler always on.
    enable_diagnostic_logging: bool = False
    # v0.8.0: cached locale code from the last sign-in so the pre-login
    # screen renders in the user's language without a round trip.
    # Empty = never signed in: the first start uses the computer's language
    # (i18n.system_locale). Valid codes: i18n.LANGUAGES.
    locale: str = ""
    # v1.8.0: the form of address last in force ("formal" / "informal"), for
    # the same reason; empty = formal.
    formality: str = ""
    # v0.9.6: number of parallel connections for large downloads (segmented
    # HTTP Range). 1 disables segmenting (single stream). Clamped 1..8.
    download_connections: int = 4


def load_config() -> ClientConfig:
    p = config_path()
    if not p.is_file():
        return ClientConfig()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return ClientConfig()
    cfg = ClientConfig()
    if not isinstance(raw, dict):
        return cfg
    # Typed, not `setattr(cfg, k, raw[k])`: the file is hand-editable, and a
    # string where an int belongs used to travel all the way into a download
    # worker before failing as "invalid literal for int()" on the progress row.
    # A key no field reads any more (older clients wrote last_landing) is
    # ignored, and the next save drops it.
    for k in ("server_url", "last_email", "auth_kind", "locale"):
        v = raw.get(k)
        if isinstance(v, str):
            setattr(cfg, k, v)
    if isinstance(raw.get("enable_diagnostic_logging"), bool):
        cfg.enable_diagnostic_logging = raw["enable_diagnostic_logging"]
    try:
        conns = int(raw.get("download_connections"))
    except TypeError, ValueError:
        conns = cfg.download_connections
    cfg.download_connections = max(MIN_DOWNLOAD_CONNECTIONS, min(conns, MAX_DOWNLOAD_CONNECTIONS))
    return cfg


def save_config(cfg: ClientConfig) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write (finding C7): write a temp file in the same dir then
    # os.replace() it over the target. A crash mid-write can no longer
    # leave a truncated config.json that load_config silently resets to
    # defaults (losing the server URL / last email / locale).
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
    # Restrict to owner-only (finding L9). Best-effort: chmod is a no-op on
    # Windows ACLs but harmless; on POSIX it stops other local users reading
    # the server URL / last email from a shared machine. Set on the temp
    # file before the rename so the final file is never world-readable.
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def update_config(**changes) -> ClientConfig:
    """Write ``changes`` over what config.json holds NOW, and return the result.

    Each writer holds its own copy: the controller the one loaded at startup,
    the Settings overlay a fresh one. Saving a whole copy put back every field
    another writer had changed since - Diagnostics switched on in Settings was
    switched off again by the next sign-in (or re-sign-in after a session
    expiry) before the restart that would have used it. Only the fields a
    caller means to change are written."""
    cfg = load_config()
    for name, value in changes.items():
        if not hasattr(cfg, name):
            raise TypeError(f"unknown config field {name!r}")
        setattr(cfg, name, value)
    save_config(cfg)
    return cfg


def normalize_server_url(raw: str) -> str:
    """Validate + normalise a user-entered server URL (finding L9).

    Enforces https so credentials can't be sent in cleartext to a
    socially-engineered http:// endpoint. Plain http is allowed ONLY for
    localhost / 127.0.0.1 (local dev). Raises ValueError on anything else,
    with a message in the user's language - the sign-in overlay shows it.
    """
    from urllib.parse import urlparse

    s = (raw or "").strip().rstrip("/")
    if not s:
        raise ValueError(t("login.err_server_required"))
    if "://" not in s:
        # Default to https when the user omits the scheme.
        s = "https://" + s
    parsed = urlparse(s)
    host = (parsed.hostname or "").lower()
    # Reject embedded credentials (finding C8): https://user:pass@host hides
    # the real host and is a phishing/confusion vector - never legitimate here.
    if parsed.username or parsed.password:
        raise ValueError(t("login.err_server_credentials"))
    if parsed.scheme == "https":
        return s
    if parsed.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"):
        return s
    raise ValueError(t("login.err_server_https"))


def _secret_username(kind: str, server_url: str) -> str:
    """Disambiguate secrets per server URL so a user can have configs
    for multiple servers without them stomping on each other."""
    return f"{kind}:{server_url.rstrip('/')}"


def get_secret(kind: str, server_url: str) -> Optional[str]:
    """Read a secret from the keyring. Returns None if missing OR if the
    keyring backend is unavailable/locked. A keyring failure must NOT crash
    a UI flow (finding C1): persistence is best-effort, so degrade to None
    and let the caller fall back to asking the user."""
    try:
        return keyring.get_password(KEYRING_SERVICE, _secret_username(kind, server_url))
    except Exception as exc:  # keyring.errors.KeyringError + backend quirks
        _log.warning("keyring get_secret(%s) failed: %r", kind, exc)
        return None


def stored_api_token(server_url: str) -> str:
    """The API token stored for ``server_url`` as sign-in normalises and
    stores it (``normalize_server_url``), else ""."""
    try:
        server = normalize_server_url(server_url)
    except ValueError:
        return ""
    return get_secret("api_token", server) or ""


def set_secret(kind: str, server_url: str, value: str) -> bool:
    """Persist a secret; return whether it was actually stored.

    Best-effort: if the keyring backend is unavailable/locked, log and return
    rather than raising (finding C1) - the token is still live in memory for
    the session; the only cost is re-authenticating next launch. Crashing
    sign-in here surfaced as a false 'could not reach server' error even
    though auth had succeeded.

    The RETURN VALUE is what makes that cost visible. Windows Credential
    Manager is routinely switched off by enterprise policy ("Do not allow
    storage of passwords and credentials for network authentication", or a
    disabled VaultSvc), and `keyring` then resolves to a backend that raises on
    every write. The warning below goes to a logger that is silenced unless
    diagnostics are on, so the token simply stopped persisting and the user was
    asked for it again every launch with nothing to explain why.
    """
    try:
        keyring.set_password(KEYRING_SERVICE, _secret_username(kind, server_url), value)
        return True
    except Exception as exc:
        _log.warning("keyring set_secret(%s) failed: %r", kind, exc)
        return False


def keyring_problem() -> Optional[str]:
    """Describe why the keyring cannot store anything, or None if it can.

    Importable without the GUI stack so `--selfcheck` and the test suite can
    both run it - support's first question on "it forgets my token" is which
    backend resolved.
    """
    try:
        backend = keyring.get_keyring()
    except Exception as exc:
        return f"no keyring backend could be loaded ({type(exc).__name__}: {exc})"
    name = type(backend).__module__ + "." + type(backend).__name__
    if "fail" in type(backend).__module__:
        return (
            f"the resolved backend is {name}, which stores nothing - on Windows "
            "this means Credential Manager is unavailable (VaultSvc disabled, or "
            "credential storage blocked by policy)"
        )
    return None


def clear_secret(kind: str, server_url: str) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, _secret_username(kind, server_url))
    except keyring.errors.PasswordDeleteError:
        pass  # nothing stored - fine
    except Exception as exc:
        _log.warning("keyring clear_secret(%s) failed: %r", kind, exc)
