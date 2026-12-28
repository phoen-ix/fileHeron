# file:Heron

![server](https://img.shields.io/github/v/tag/phoen-ix/fileHeron?filter=v*&sort=semver&label=server&color=b45309)
![client](https://img.shields.io/github/v/tag/phoen-ix/fileHeron?filter=client-v*&sort=semver&label=client&color=b45309)
![license](https://img.shields.io/badge/license-MIT-blue)
[![CI](https://github.com/phoen-ix/fileHeron/actions/workflows/ci.yml/badge.svg)](https://github.com/phoen-ix/fileHeron/actions/workflows/ci.yml)
![self-hosted](https://img.shields.io/badge/self--hosted-Docker%20Compose-2496ED)

**Self-hosted file exchange between a company and its clients.** Your staff send
files to clients, clients send files back to the company, and nothing leaves your
own server. Made for firms that pass documents to and fro with the people they
work for - tax advisers, architects, agencies, law firms - and want that out of
mail attachments.

[Deutsch](README.de.md) · [Quick start](#quick-start) · [Documentation](#documentation) · [Release notes](RELEASE_NOTES.md)

<p align="center">
  <img src="docs/screenshots/share-new.png" alt="Sending: recipients, files, an expiry and an optional public link on one form" width="880">
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/inbox.png" alt="What a client sees: the shares the company sent them, and a button to send files back"></td>
    <td width="50%"><img src="docs/screenshots/public-link.png" alt="A public link as a visitor without an account sees it, under the company's name"></td>
  </tr>
  <tr>
    <td align="center"><sub>A client's view: what the company sent, and "New share" to send files back</sub></td>
    <td align="center"><sub>A public link, for people without an account</sub></td>
  </tr>
</table>

Every screen, with a sentence each: [screenshot gallery](docs/screenshots/README.md).

## What it does

- **Both directions, with a clear rule.** Staff send to a client, to a group of
  clients or to an address without an account. A client sends to the company as a
  whole and picks no recipient; other clients see that upload only where an admin
  opened a group for it.
- **Large files that arrive.** Resumable uploads and downloads up to about 30 GB,
  folders included, and a whole share as one ZIP.
- **Links for outsiders.** A public link with an optional password, a download
  limit and a readable address, under your company's name.
- **Checked before anyone gets it.** Every upload is scanned for viruses; an
  optional second person approves a share before it goes out; files can be
  encrypted on disk.
- **Passwords without mail.** A secret (a password, a key) is readable a set
  number of times or until a date and is then destroyed.
- **Yours to run.** One server, Docker Compose, updates from the admin page with
  a way back, backups with a tested restore, an audit log of who did what.
  English and German, German as "Sie" or "du".

A Windows desktop client ([`client/`](client/README.md)) does the daily sending and
receiving without a browser. The full list is under [Features](#features).

## How it compares

Read from each project's own README or feature page on 26 December 2026. "-" means
the page does not state it; it may still exist.

| | file:Heron | ProjectSend | FileRise | Pingvin Share X | Gokapi | PsiTransfer | Password Pusher |
|---|---|---|---|---|---|---|---|
| Accounts for clients, grouped by customer | yes | yes | paid tier | - | roles | no accounts | - |
| Clients send files back to the company | yes | yes | - | - | - | - | - |
| Resumable transfers of very large files | ~30 GB | yes | - | - | - | - | - |
| Links with expiry and a download limit | yes | yes | - | - | yes | - | - |
| Antivirus on every upload | yes | - | yes | yes | - | - | - |
| A second person approves before sending | yes | - | - | - | - | - | - |
| One-time secrets (passwords) | yes | - | - | - | - | - | yes, only that |
| Encryption of stored files | optional | not yet | folders | - | end-to-end uploads | - | - |
| Audit log | yes | activity log | paid tier | - | - | - | - |
| Single sign-on | OIDC | LDAP | yes | yes | - | - | - |
| Two-factor sign-in | TOTP, passkeys | yes | - | - | - | - | - |
| Interface languages | 2 | 16 | German among them | 34 | - | - | 31 |
| Signed updates from the admin page | yes | - | - | - | - | - | - |

What several of these have and file:Heron does not: upload links for people without
an account, an install that fetches its own TLS certificate (file:Heron sits behind
your reverse proxy), LDAP sign-in, and more interface languages
([adding one](docs/adding-a-language.md) is a documented procedure). If you need a
general-purpose cloud drive, Nextcloud is the broader tool; file:Heron does one
thing, the exchange of files between a company and its clients - Nextcloud also
sends to groups and protects its links, and is far more than this.

## Quick start

**What you need:** a Linux server with an x86-64 (Intel/AMD) processor and about 2 GB of
RAM, Docker Engine 24+ with the Compose plugin 2.24+, `git`, `openssl`, and a reverse
proxy on the host that terminates HTTPS for your domain (Caddy, nginx, Traefik - any).

**Install** the newest stable release, as a user who may run `docker`:

```bash
curl -fsSLO https://raw.githubusercontent.com/phoen-ix/fileHeron/main/install.sh
bash install.sh --url=https://files.example.com --dir="$HOME/fileHeron"
```

The installer verifies the release's image signatures, clones the repository at that
release, writes `.env` with generated secrets and starts everything on `127.0.0.1`. It
ends with the address of the setup wizard:

```
  Once the backend is healthy (typically ~30s), visit:
    https://files.example.com/setup?token=...
```

**Then** point your reverse proxy at `127.0.0.1:8080`
([three tested examples](docs/operator-guide.md#behind-a-reverse-proxy)) and open that
address to create the first admin account.

Without the installer, by hand:

```bash
git clone https://github.com/phoen-ix/fileHeron.git && cd fileHeron
git checkout vX.Y.Z        # a release tag, never main
cp .env.example .env       # set FH_TAG=vX.Y.Z and APP_URL in it
# REQUIRED - replace all four placeholders with real random values. The
# backend refuses to boot in production while one is still a placeholder.
for k in DB_PASSWORD DB_ROOT_PASSWORD JWT_SECRET TUS_HOOK_SECRET; do
    sed -i "s|^${k}=.*|${k}=$(openssl rand -hex 32)|" .env
done
sed -i "s|^SETUP_TOKEN=.*|SETUP_TOKEN=$(openssl rand -hex 32)|" .env   # then open /setup?token=<that>
docker compose up -d       # binds everything to 127.0.0.1
```

If no SMTP server is configured, outgoing email is not sent. Outside production
it is printed to the container log instead - handy for dev; in production only its
recipient and subject are logged (the body carries live one-time links), and the
admin mail log keeps a masked copy. Full operator walkthrough: [First install](docs/operator-guide.md#first-install).

## Features

- **Bidirectional sharing** - outbound (staff → clients, groups, addresses without an account) and inbound (client → the whole company; other clients see an upload only through a group the admin opened for that), with sortable/filterable/groupable Outbox & Inbox lists and a cross-user admin **File history**.
- **Resumable transfers up to ~30 GB** (TUS) with a direct-multipart fast path under 100 MB; per-user quotas reserved atomically via Redis Lua. **Bulk ZIP** download of a whole share (single streamed archive).
- **Time-limited shares** with editable expiry + "Expire now", **public links** (Argon2 password + brute-force lockout + atomic download-count limit), and an optional **four-eyes share approval** workflow.
- **Secrets** (off by default) - send a password or other short text to people, groups, addresses without an account or a link.
  - Readable a set number of times and/or until a date, then destroyed.
  - Encrypted per secret, optional passphrase as an extra encryption layer, never readable by admins.
- **Scoped, admin-governed API tokens** - least-privilege scopes (`403 INSUFFICIENT_SCOPE` outside them); a policy gate decides who may mint them.
- **Antivirus on every upload** (ClamAV) with reversible quarantine; **in-browser preview** of PDFs / images / text from a strict allowlist.
- **Encryption at rest** (off by default) - every stored file encrypted with a per-file key, so backups, disk images and the storage bucket hold no readable contents; downloads, resumes and ZIPs are unchanged.
- **Auth**: Argon2id, JWT + rotating refresh with reuse-detection, TOTP + recovery codes, **WebAuthn/passkeys**, **multi-provider OIDC SSO**, HIBP breach check, per-user session cap, lockout + per-IP rate limits.
- **Scan guard** (off by default) - blocks sources that probe for files that don't belong here (`/.env`, `/wp-login.php` …) or keep failing sign-in, with an allowlist and a CLI to unblock.
- **Notifications** via one dispatch funnel (email + in-app SSE bell), per-user per-category channel prefs, one-click unsubscribe (RFC 8058).
- **Email + branding self-service** - per-language **ProseMirror rich-text** editor for every email template and the imprint/privacy pages; logo white-labelling; inbound **IMAP** mailbox (replies / bounces / auto-replies surfaced in-app).
- **Observability** - admin **Analytics** dashboard, **Error log** (+ configurable error/scanner alerts), **Webhooks**, **anomaly detection** (heuristic, alert-only), Prometheus `/api/metrics`, audit log, mail log.
- **Operations** - everything an operator runs from the admin console or the shell:
  - in-app **self-update** with one-click rollback and optional **automatic updates** (off by default)
  - **maintenance mode + drain-before-update**, **config backup/restore**
  - a runtime **settings registry** (knobs tunable live) and admin-tunable **cron schedules**
  - dated backups + optional `restic`, and continuously-drilled restore
- **i18n** English and German everywhere, German in both forms of address ("Sie" / "du": an instance default, and each person's own choice); a further language is one entry per part ([adding a language](docs/adding-a-language.md)); **24-hour timestamps** in an admin-set IANA timezone across UI and email. Pluggable storage: local bind-mount (default) or any **S3-compatible** store.

## Documentation

| Guide | For |
|---|---|
| [User guide](docs/user-guide.md) | anyone with an account: sending, receiving, public links, secrets, account |
| [Admin guide](docs/admin-guide.md) | admins: every `/admin` page, scan guard, policies, audit events |
| [Operator guide](docs/operator-guide.md) | whoever runs the server: install, Traefik, hardening, storage, backups, upgrades |
| [Settings reference](docs/configuration.md) | every environment variable, runtime setting and per-user preference |
| [Developer guide](docs/developer-guide.md) | contributors: code layout, request flow, uploads, workers, migrations |
| [Screenshot gallery](docs/screenshots/README.md) | every screen with a sentence each |
| [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md) · [RELEASE_NOTES.md](RELEASE_NOTES.md) | dev setup and gates · reporting vulnerabilities · per-release notes |
| `docs/engineering/*.md` | the invariants per subsystem, for anyone changing code |

## Using file:Heron

Everything a signed-in user does, page by page: [User guide](docs/user-guide.md).

- **[Logging in](docs/user-guide.md#logging-in)** - email + password (with 2FA), a passkey, or SSO, depending on what the admin enabled.
- **[The page layout](docs/user-guide.md#the-page-layout)** - brand mark, centre navigation, notification bell and name menu.
- **[Sending a share](docs/user-guide.md#sending-a-share-sharenew)** - pick recipients, drop files, set an expiry, optionally invite people without an account.
- **[Receiving a share](docs/user-guide.md#receiving-a-share-inbox)** - the inbox of shares addressed to you or your groups; each file's download or scan state, and a resumable ZIP of the whole share.
- **[Managing your shares](docs/user-guide.md#managing-your-shares-outbox)** - sort, filter and group the outbox; edit expiry, expire now, revoke, add files, manage the public link.
- **[Public links](docs/user-guide.md#public-links-anonymous-recipients)** - `/d/{token}` for anonymous recipients, with optional password and download-count limit.
- **[In-browser preview](docs/user-guide.md#in-browser-preview)** - PDFs, images and text from a strict allowlist, without spending the download budget.
- **[Share approval](docs/user-guide.md#share-approval-four-eyes)** - the optional four-eyes check before a share is delivered.
- **[Secrets](docs/user-guide.md#secrets-secrets)** - send or request a password or short text that is destroyed after its view limit or expiry.
- **[Kurzanleitung für Kunden](docs/client-guide.de.md)** - one page in German for a company to hand to its clients.
- **[Account page](docs/user-guide.md#account-page-account)** - profile and language (English, German as "Sie" or "du"), password, sessions, 2FA, passkeys, SSO, email address, notifications, API tokens.

## Administration

The admin console under `/admin`, page by page: [Admin guide](docs/admin-guide.md).

- **[Users](docs/admin-guide.md#user-management)** and **[Groups](docs/admin-guide.md#groups)** - invites, roles, a default storage limit per role, groups and who in them sees whose uploads, and what a person who left still has out.
- **[Audit log](docs/admin-guide.md#audit-log-adminaudit-log)**, **[File history](docs/admin-guide.md#file-history-adminfile-history)** and **[Sessions](docs/admin-guide.md#sessions-adminsessions)** - who did what, every file ever uploaded, every signed-in session.
- **[Quarantine](docs/admin-guide.md#quarantine-adminquarantine)** - files ClamAV flagged; download, release or purge them.
- **[Analytics](docs/admin-guide.md#analytics-adminanalytics)** and **[Error log & alerts](docs/admin-guide.md#error-log--alerts-adminerror-log--adminsettingserror-alerts)** - usage dashboard, server errors, email alerts.
- **[Webhooks](docs/admin-guide.md#webhooks-adminsettingswebhooks)** and **[Scheduled tasks](docs/admin-guide.md#scheduled-tasks-adminscheduled-tasks)** - outbound event subscriptions; every cron with its schedule and **Run now**.
- **[Scan guard](docs/admin-guide.md#scan-guard-blocking-probes-and-brute-force)** - auto-block rules for probes and brute force, blocks and allowlist.
- **[Policies & settings](docs/admin-guide.md#policies--settings)** - API tokens, public links, 2FA, SSO, SMTP, IMAP, share approval, branding, maintenance, config backup, advanced.
- **[Audit events](docs/admin-guide.md#audit-events)** - the 150+ event types, grouped.

## Operations

Installing and running the server: [Operator guide](docs/operator-guide.md).

- **[System requirements](docs/operator-guide.md#system-requirements)** and **[First install](docs/operator-guide.md#first-install)** - Docker Compose ≥ 2.24, `install.sh`, the first admin.
- **[Compose ports](docs/operator-guide.md#compose-ports)** and **[Behind a reverse proxy](docs/operator-guide.md#behind-a-reverse-proxy)** - everything binds to `127.0.0.1`; sample static and dynamic Traefik config.
- **[Production hardening checklist](docs/operator-guide.md#production-hardening-checklist)** - what `install.sh` sets and what is left to you.
- **[Storage layout](docs/operator-guide.md#storage-layout)** and **[Encryption at rest](docs/operator-guide.md#encryption-at-rest)** - `./data/`, the S3 backend, per-file AES-256-GCM.
- **[Restore](docs/operator-guide.md#restore)** - `scripts/restore.sh`, pre-update backups, restore drills.
- **[Upgrades](docs/operator-guide.md#upgrades)** - in-app self-update, automatic updates, image signatures, `scripts/deploy.sh` and `scripts/rollback.sh`.
- **[Health checks & metrics](docs/operator-guide.md#health-checks--metrics)**, **[Background jobs](docs/operator-guide.md#background-jobs--housekeeping)**, **[Common issues](docs/operator-guide.md#common-operational-issues)** and **[Escape hatches](docs/operator-guide.md#operator-escape-hatches)**.

## Backups

`./scripts/backup.sh` writes a dated directory (database, files, quarantine, Redis)
and can push it to a `restic` repo. Details: [Backups](docs/operator-guide.md#backups).

> **Back up `.env` separately - the backup does not contain it, and a restore
> without it is unrecoverable.** Every encrypted database field is encrypted under
> a key derived from `JWT_SECRET`; restored with a different one, those rows come
> back intact and permanently unreadable.

## Configuration

Three layers, each listed in full in the [Settings reference](docs/configuration.md):

1. **[Environment variables](docs/configuration.md#1-environment-variables-boot)** (`.env`, annotated in [`.env.example`](.env.example)) - read at boot; the only place for secrets and infrastructure.
2. **[Admin runtime settings](docs/configuration.md#2-admin-runtime-settings-hot---no-restart)** (`/admin/settings/*`) - applied live, no restart.
3. **[Per-user preferences](docs/configuration.md#3-per-user-preferences-account)** (`/account`).

## Development

How the code is laid out, the architecture, the tech stack, how to run the tests
and the conventions: [Developer guide](docs/developer-guide.md). Dev setup and the
gates to run before pushing: [CONTRIBUTING.md](CONTRIBUTING.md). The rules the code
follows, with the reason for each: `CLAUDE.md` and `docs/engineering/<area>.md`.

Questions and faults: [open an issue](https://github.com/phoen-ix/fileHeron/issues/new/choose).
A security problem: [report it privately](SECURITY.md).

## License

MIT - see [LICENSE](LICENSE).
