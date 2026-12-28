# Admin guide

Part of the [file:Heron](../README.md) documentation.

Audience: users with the **admin** role. Everything lives under `/admin`. The landing page
is an **Overview** (what needs attention, a search over every setting, all pages as cards);
the sidebar groups the pages by task: **People & access** · **Sharing & files** ·
**Email & notifications** · **Security & audit** · **Site & appearance** · **System**.
A policy and the state it produces share one page as tabs (Quarantine: Files | Alerts &
scanner; API tokens: Tokens | Policy; Secrets: Secrets | Policy; Blocked sources: Blocks &
allowlist | Auto-block rules (Scan guard); Errors & alerts: Log | Alerts); every tab keeps its
historical URL.

<img src="screenshots/admin-overview.png" alt="The admin overview: the task-grouped sidebar, the setting search, attention tiles, service status and the recently changed settings" width="800">

## User management

<img src="screenshots/admin-users.png" alt="The admin user list: employees and clients with role, status, 2FA, storage and last sign-in" width="800">

- **`/admin/users`** - paginated, role filter, search. **Invite** (one-time link, valid 7 days unless changed under Sign-in policies; the form says the validity and warns when no mail server is set up, in which case the invitation is created and its link is handed over from Pending invites; optional initial groups; pre-flights `USER_EXISTS` / `INVITE_PENDING`) or **create directly** (set a password; account active immediately, for out-of-band hand-off). A pending invitation can be resent, given a **new link** (the mailed one stops working), deleted, or **activated** without waiting for the person to register: the account then has no password, and the page shows a one-time **set-password link** to hand to them (valid one hour; *Force password reset* on their user page makes another).
- **`/admin/users/:id`** - edit name/role/quota (NULL = unlimited)/disabled, plus three irreversible actions: **Force password reset** (shows a one-time reset LINK to hand to the person; their current password and sessions stay valid until they use it), **Erase user (GDPR)** (hard-deletes files and the secrets they sent, anonymises the row, audits `user_erased`; two-step with a pre-flight count), and **Erasure receipt PDF**. The page also shows the user's **sessions** and **current files** (with per-file delete) and authoritative **storage** figure. **When someone leaves:** switching the account off ends their sessions and API tokens at once and changes nothing for the people they sent files to - their shares stay available and their public links keep working. **Still out** lists those active shares, marks the ones on a public link, and **End all** ends them in one step (files deleted, links stopped, one audit row per share). Erasing the person does that too, and removes the account's personal data.
- **New accounts** start with the storage limit set for their role under **Files & transfers → Storage limit for new accounts** (clients 5 GB, staff unlimited unless changed; the setup wizard asks for the client value). Existing accounts keep theirs.
- **Who sees whom** (Files & transfers): whether a client finds only their contacts or every employee when sending a secret, how long the company keeps a client's upload (30 days; the client is not asked), and how many shares one account - and one API token - may create in 15 minutes.

## Groups

- **`/admin/groups`** + **`/admin/groups/:id`** - name, **Members see each other's uploads**, and members. The list has a search over name and description and shows 50 groups a page; where a policy page asks for groups, more than a dozen are picked through a search field instead of a list of all of them. Staff send to any group, whether they are in it or not, and everyone in it receives the share. A client's upload always goes to the whole company; the switch decides whether the *clients* of this group also see what the other clients in it send, with the sender's name and address. It is off for a new group and was switched off for every existing group by v2.41.0: turn it on for the group of one customer's people, and leave it off for a broad group such as "all clients". Removing a member instantly revokes access to past group-targeted shares. Deletion refuses with `GROUP_IN_USE` (409) while the group is a recipient of an active share.

## Audit log (`/admin/audit-log`)

Filter by event type / target / time window, paginated newest-first; each row links the
actor and shows IP + `request_id` for log correlation. **Export CSV** streams the
current filter. See [audit events](#audit-events) for the full catalogue.

## File history (`/admin/file-history`)

Cross-user inventory of every file ever uploaded, joined with parent share + uploader +
download stats. Hides deleted/abandoned rows by default. Each live row has **Delete**
(hard-deletes bytes, frees quota, auto-revokes the parent share if it was the last live
file); orphans keep **Reclaim**.

## Sessions (`/admin/sessions`)

Every signed-in session (a live refresh-token row) across all users - searchable,
sortable by **Last active** (stale devices first). Revoke one session or all of a
user's; both audited.

## Quarantine (`/admin/quarantine`)

Files ClamAV flagged. Bytes stay under `./data/quarantine/{share_id}/{filename}`. Per
row: **Download** (forensics), **Release** (back to active, re-reserves quota,
restores the share if the flag is what revoked it, and announces it to its recipients if they
had not been told yet), **Purge** (unlink bytes, keep the marker row). **Release**
requires a reason; Purge takes no body - you have already seen the file in the
list and confirmed the dialog, and the `file_quarantine_purged` audit row
records the actor and the file. The uploader is told either way (bell and mail, their own
choice under *Account → Notifications*): that the file was released, or that it was removed -
also when the retention window removes it. Your release reason is not passed on. Companion toggle at **`/admin/settings/quarantine`** fans an
infection alert out to all admins.

**A scan that could not finish** is not a quarantine: the file stays "Scanning" and is
not downloadable, a `file_scan_failed` audit row records ClamAV's answer, and every
admin gets the **Antivirus could not scan an upload** alert at once (at most one an
hour while it keeps happening). The scan is retried every hour. Typical causes: ClamAV
cannot read the storage folder (permissions, a missing mount) or it ran out of memory.

## Analytics (`/admin/analytics`)

A usage dashboard - active users, shares/files created, downloads, top senders, and a
**storage trend** fed by a tiny daily snapshot (`analytics_aggregate` cron). Charts are
hand-rolled SVG (no charting dependency).

## Error log & alerts (`/admin/error-log` + `/admin/settings/error-alerts`)

A browsable record of server-side errors, with optional email alerting - **logging and
alerting are independent**.

- **Error log** (`/admin/error-log`) - one row per captured error: HTTP **5xx**,
  opted-in **4xx**, and failed scheduled tasks. Columns include **client IP**, status,
  code, path, and an "emailed" flag. Filter by code / status / source / **IP** / time;
  open a row for full detail; **Export CSV**.
- **Errors & alerts** (`/admin/settings/error-alerts`) - the **log** switch (on by
  default for 5xx + cron failures), an opt-in **4xx capture** with a status allowlist
  (e.g. `429, 409`), retention, and the **email** side: master toggle, 5xx and (opt-in)
  4xx sources, recipients (all admins or a custom list), and anti-flood **cooldown +
  hourly cap**. Logging captures every qualifying error even when alert emails are
  deduped, capped, or off.
- **Spotting scans.** Because the SPA serves a `200` shell for unknown page paths,
  vuln-scanner probes (`/wp-login.php`, `/.env`, `/.git/config`, …) are routed at the
  edge (nginx) to the backend, which returns `404 NOT_FOUND`; with `404` in the 4xx
  allowlist they appear in the Error log with the source IP. A scan reads as a burst of
  bogus 404s from one IP. Real-browser hits on nonexistent *page* paths (which nginx
  answers `200` with the SPA shell) are additionally reported by the SPA itself via an
  anonymous beacon (`POST /api/telemetry/page-404`, opt-in with 4xx capture, per-address (an IPv6 /64)
  rate-limited, query string stripped); those rows show `source: spa`. The per-minute
  4xx capture ceiling is tunable on Advanced (`error_log.scan_capture_per_min`) if a
  scan burst exceeds the default.

## Operational alerts

What the instance tells its admins about itself. Each one rings the **bell**, and by
default the ones that mean **something is broken are also mailed**; routine notices
ring the bell only. Every admin chooses per alert type under **Account →
Notifications** (off / email / in-app / both) - one row each, grouped as below. They can
be changed there, never by a one-tap unsubscribe from a mail. Repeats are limited:
at most one alert per type per hour while a condition lasts.

An alert mail's subject and headline say what happened, in the language of the admin
who gets it ("Der Virenscanner antwortet nicht - Uploads werden nicht geprüft"); the
alert's internal name is one small row ("Kennung"), and the button opens the page the
alert is about.

| Group | Alert | Default |
|---|---|---|
| Antivirus | An upload could not be scanned (ClamAV answered an error, or the scan crashed; the file stays "Scanning" and is retried hourly) | email + bell |
| Antivirus | ClamAV is not answering | email + bell |
| Storage | Storage is critically low (uploads pause) | email + bell |
| Storage | The storage folder cannot be read | email + bell |
| Scheduled tasks | A scheduled task failed | email + bell |
| Scheduled tasks | A scheduled task keeps failing, or could not be started | email + bell |
| Services | Redis is not answering | email + bell |
| Services | Outgoing mail is failing | email + bell |
| Security | Unusual activity detected (one per finding; an attack can produce many) | bell |
| Security | The scan guard blocked an address (only if switched on there) | bell |
| Updates | An update failed | email + bell |
| Updates | Automatic update scheduled · update started · rollback started · update finished | bell |
| Housekeeping | Orphaned files were removed | bell |

An admin who had set the single "Operational alerts" row before it was split keeps that choice
for every type until they change one. Server errors (5xx) and new releases are their
own rows, as before; the mail for a failed task is sent once, by whichever of this and
[Error log & alerts](#error-log--alerts-adminerror-log--adminsettingserror-alerts) mails that admin.

## Webhooks (`/admin/settings/webhooks`)

Register outbound webhook subscriptions (events such as share/file lifecycle) and
inspect the **delivery log** (status, retries). A receiver on your LAN is fine; an address on
file:Heron's own Docker network (its own services, or the Docker host through the bridge
gateway) is refused with `URL_BLOCKED`. Each delivery's JSON body carries `occurred_at`, the
time of the event in UTC with an explicit offset - the same on every retry. Deliveries are
pruned by retention.

## Scheduled tasks (`/admin/scheduled-tasks`)

Every background task with its live status; set each to *every N minutes* or *daily at
HH:MM* (site timezone) or disable it, and **Run now** on demand. A row shows the task's
name and what it does, in your language, with its code name small beside it - the code
name is what a log line and an alert's detail row call the task. Defaults reproduce the
historical cadence. On the *Testing* release channel the release check runs at least every
60 minutes unless it is disabled; its row notes that. See [ARQ workers + cron](developer-guide.md#arq-workers--cron).

## Scan guard (blocking probes and brute force)

Self-hosted instances get scanned constantly - requests for `/.env`,
`/.git/config`, `/wp-login.php` and similar, looking for leaked secrets. These
already 404 and land in the [error log](#error-log--alerts-adminerror-log--adminsettingserror-alerts); the scan guard is
the switch that makes them stop arriving.

**It ships off.** Nothing is ever blocked until an admin enables it at
*Settings -> Scan guard*, and every part of it is configurable there: which
signals count, how many offences and over what period, how long a block lasts,
whether repeat offenders are blocked for longer, how many new blocks it may make in a
minute (60 by default - a ceiling that keeps a flood of forged client addresses from
filling the block list), and whether you are notified on every block.

- **Probes for files that don't belong here** (on by default once enabled). Each
  one counts as an offence - these paths have no legitimate use. A source is
  blocked when it commits **more** offences than the number set under "When to
  block" within the counting window: with the shipped 3, its fourth such
  request in an hour is the block. A scanner typically tries a hundred paths in
  seconds and is caught; one that sends two or three and leaves is recorded in
  the error log, not blocked. Needs no list to maintain, though you can add
  your own patterns.
- **Repeated unknown API paths** (off). An expired share link also returns 404,
  so this one can reach a real recipient. Public share links are never counted
  regardless, and it only fires after many *different* paths.
- **Repeated sign-in failures** (off) - counted on sign-in endpoints only, and
  only when the failure means a *submitted secret was wrong*. The ordinary
  two-factor prompt, a disabled account and an expired browser session all
  produce the same status code and none of them count. It has its own, much
  higher threshold than the probe signals (15 by default), because legitimate
  people mistype passwords and a whole office can share one address - and a
  source is exempted outright when its own successful sign-ins, across more than
  one account, explain its failures. Account lockout and the per-address sign-in
  limit already cover ordinary password guessing; this is the switch for someone
  who keeps trying anyway.

**Safeguards, because blocking is the one thing here that denies service:**
signed-in users are never blocked; private, loopback and allowlisted addresses
are never blocked; there is no permanent block at any level, so every mistake
expires on its own; and blocked requests get an ordinary 404, so a scanner
learns nothing. Put your own office address in the allowlist.

**Blocking a whole network is off by default and worth thinking about before you
turn it on** - an IPv4 /24 is 256 addresses, which may be a customer's office, a
mobile carrier, or a mail-security gateway that fetches share links from many
addresses at once.

For IPv6, how much counts as "one network" is adjustable (*Settings → Scan
guard*), because IPv6 addresses are handed out very
differently depending on where they come from. **A shorter prefix is not simply
"stricter"** - it is a bet about who else is behind it. The default /64 is one
customer at most hosting providers. Widening to /56 or /48 is right for a range
you know belongs to a single operator, and wrong for a hosting provider, where
one /48 can be tens of thousands of unrelated customers renting servers. Some
providers put several customers inside a single /64, so even the default can
catch a neighbour. Widen it only when you know the answer for that range.
Changing this releases any network blocks currently in force, since they were
filed under the old grouping.

Everything the guard is currently *doing* lives on its own page, *Blocked
sources*: every block with its reason and expiry, filters for released and
expired history, a Release button, "Release + allow" for a source that should
never have been caught, blocking an address or range by hand, and the allowlist
itself. It also shows a **watchlist** of sources accruing offences that have not
been blocked yet, so you can see a scan building up - and allow or block it -
before it crosses a threshold. (The watchlist keeps those addresses in memory
for at most one counting window; turn it off under *Settings → Scan guard* if
you would rather it never held them at all.)

If a block ever locks *you* out - the check runs before sign-in, so you can't
reach the admin page to undo it - release it from the host:

```bash
docker compose exec backend python scripts/unblock_ip.py --list
docker compose exec backend python scripts/unblock_ip.py --all
docker compose exec backend python scripts/unblock_ip.py 203.0.113.4
```

Naming your own address is enough even when what caught you was a whole *range*:
the tool releases any block containing that address, not just one filed under
exactly that text.

## Policies & settings

Each policy editor follows the same shape - a **mode** (`everyone` /
`employees_admins` / `admins_only`) plus an additive user/group **allowlist**; admins
always pass.

| Page | Route | Controls |
|---|---|---|
| API token policy | `/admin/settings/api-tokens` | Who may mint API tokens (+ allowlist). Cross-user inventory at `/admin/api-tokens` (disable/revoke, generate-for-user, per-token scopes); a token you disable is marked *Switched off by an administrator* in its owner's own list. |
| Public-link policy | `/admin/settings/public-links` | Who may mint public links. |
| Secrets | `/admin/settings/secrets` (the *Policy* tab of **Secrets**; the *Secrets* tab at `/admin/secrets` lists every secret's metadata, with **Burn now**, and the *Requests* tab at `/admin/secret-requests` every secret request, with **Cancel**) | The on/off switch (off by default; turning it off stops new secrets, those already sent stay readable until they end), who may send secrets (default everyone; a client reaches only connected employees), who may send them outside the organisation - to an address or as a link (default employees and admins; never a client), what wrong passphrases do (slow down and lock, or destroy after N), and the limits: most views (100), latest expiry (90 days), longest life (90 days, also ending secrets that have only a view limit; `0` = none) and the passphrase throttle - the same rules decide who may ask for a secret, and whom. Admins never see a secret's text or its links. |
| 2FA enforcement | `/admin/settings/twofa` | Which roles/groups must enrol TOTP (computed live; **no admin escape** - a user who lost both the authenticator and the recovery codes is reset by the operator on the host: `scripts/reset_2fa.py`, [operator guide §Operator escape hatches](operator-guide.md#operator-escape-hatches)). Someone who must enrol but has not is refused at the desktop app's password sign-in, with a pointer to set it up on the website first (or to use an API token, which the gate exempts). **Passkey sign-in** (off by default): a passkey alone signs in, and a passkey counts as 2FA - the desktop app cannot use passkeys yet, so people whose only second factor is a passkey sign in there with an API token. |
| SSO providers | `/admin/settings/sso` | Multi-provider OIDC CRUD (entra/google/authentik/keycloak/custom presets, smart-prefill, test-discovery). DELETE refused while users are bound. |
| SMTP / email | `/admin/settings/email` | Live SMTP override (DB beats env), HELO host, test-send with the error class/code surfaced. Password Fernet-encrypted, never echoed. Saving another host, port or username, or TLS mode *None*, with the password left blank is refused until you type the password again. |
| Inbound mail (IMAP) | `/admin/settings/imap` | Poll a mailbox into the admin **Inbox** (`/admin/inbox`); labels REPLY / BOUNCE / AUTO; attachments are ClamAV-scanned; reuses SMTP creds by default. Off by default. With **Use my outgoing email (SMTP) account**, a save that would send the saved SMTP password to another server, port or login, over encryption *None* or without certificate checks - or that switches to that account - asks for your own password first, audited and throttled like the **Test connection** prompt; with the mailbox's own login, type its password again instead. |
| Email templates | `/admin/settings/email-templates` | Per-(template, language) subject/body overrides in a **ProseMirror HTML** editor; placeholders, live preview, test-send, reset-to-default. Auth-link templates can't drop their required link. |
| Share approval | `/admin/settings/share-approval` | The four-eyes workflow (who approves, which shares, content review, self-approval). **Approvers are employees and admins only**: the list of additional approvers offers no client, a client in a listed group never approves, and saving a client on the list is refused. |
| Email-change policy | `/admin/settings/email-change` (the *Email change* tab of **Sign-in policies**) | Whether users may change their own sign-in email and the verification mode (`immediate` / `verify_new` / `verify_both`) + what happens to an OIDC binding on change. |
| Branding & legal | `/admin/settings/branding` · `/admin/settings/legal` | Two tabs. Branding: logo (magic-byte-validated; per-surface toggles), optional logo link, application name. The pages outsiders see (a public link, a public secret) carry that name at the top and a small "powered by file:Heron" link at the foot, which a switch here turns off. **Address people informally** decides how German addresses everyone who has not chosen a form under Account, people without an account and visitors: off is "Sie", on is "du" (English has one form). Legal pages: the imprint/privacy pages (per-language ProseMirror, nh3-sanitised). |
| Site | `/admin/settings/general` | Site URL (overrides `APP_URL` for links) + IANA timezone (drives 24-h timestamps). A section of **General**, not its own route. |
| Quarantine alerts / Home / MOTD | the Quarantine page's *Alerts & scanner* tab (`/admin/settings/quarantine`), and sections of `/admin/settings/general` | Single-knob toggles. Home page and MOTD are sections of **General**. The start page (`/`) is **off** unless you switch it on; off, people land on Received after signing in. Admins are told of a quarantined file unless you switch that off. |
| Sign-in policies | `/admin/settings/sign-in` | Account lockout, per-address sign-in/registration limits, the HIBP breach check; *Email change* is its second tab. |
| Files & transfers | `/admin/settings/transfers` | Share defaults, the direct-upload size cap, signed-URL lifetime + resume credit, in-browser preview. |
| Anomaly detection | `/admin/settings/anomaly` | The four heuristic thresholds; advisory only. |
| Encryption at rest | `/admin/settings/encryption` | Store every file encrypted with a key only this instance holds (off by default; turning it on needs a key-custody confirmation and your password, turning it off your password). Status, the background task's last run, and files set aside after repeated failures. See [Encryption at rest](operator-guide.md#encryption-at-rest). |
| Self-update | `/admin/system` | Releases API URL (forks repoint it), the postponed-update drain wait, the **release channel** (Stable - promoted releases only, the default - or Testing - each release as soon as it is out) and **automatic updates** (off by default; turning them on asks for your password), on **Status & updates**; the poll cadence lives on [Scheduled tasks](#scheduled-tasks-adminscheduled-tasks), not here. Saving a different Releases API URL turns automatic updates off and clears the release found at the old one; if they were on, the page says so in a warning that stays until you close it. Turning them on again (with your password) confirms the new source, and **Check now** reads it at once; saving the same URL changes nothing. |
| Backups | `/admin/system#backups` | Read-only facts on **Status & updates**: when the nightly backup last finished (amber when it is older than two days, red while none has ever run), whether its offsite copy was written, and whether an admin has ticked **I have stored a copy of the settings file (.env)**. That file holds the key everything encrypted hangs on and is in no backup; the tick only ends the reminder here and on the Overview, and is recorded in the audit log. The backup itself is switched on from the host (`sudo scripts/ops/install-units.sh`, [Operator guide](operator-guide.md#backups)). |
| Maintenance mode | `/admin/settings/maintenance` | Pause **new** transfers (in-progress + resumable ones finish); standalone or via drain-before-update. |
| Configuration backup | `/admin/settings/backup` | Export/import settings/branding/OIDC/webhooks/groups/users (+ optional logs) to one `*.fhbackup.json`; three secret modes (passphrase / ciphertext / exclude). Files and secrets excluded; import invalidates active shares, burns active secrets and revokes sessions. |
| Data retention & storage | `/admin/settings/advanced` | What remains of the **registry overlay** on this page: every retention window and the low-disk thresholds, editable **live, clamped to safe bounds**. The other registry groups render on the page of their task through the same endpoint (`frontend/src/config/adminTunablePlacement.ts`): session lifetimes on **Sessions › Policy** (`/admin/settings/sessions`), lockout + sign-in limits + HIBP on **Sign-in policies**, the public-link brute-force limits on **Public links**, the secret limits and passphrase throttle on **Secrets › Policy**, the upload cap and download tunables on **Files & transfers**, anomaly thresholds on **Anomaly detection**, the alert throttle on **Errors & alerts**, the drain wait on **Status & updates**, the app name on **Branding & legal**. |

**Anomaly detection** is heuristic and **alert-only** (it never blocks): an hourly cron
flags mass-download, multi-network access, and login-failure spikes against the
thresholds on `/admin/settings/anomaly`, dispatching an `ops_alert`.

## Audit events

150+ event types; the authoritative list is
`backend/app/models/audit_log.py::AuditEventType`.

<details>
<summary>Grouped catalogue</summary>

- **Auth / accounts:** `user_registered`, `user_created_by_admin`, `email_verified`, `login_success`, `login_failure`, `logout`, `account_locked`, `account_unlocked`, `rate_limited`, `password_changed`, `password_reset_requested` (`forced_by_admin: false` when the set-password link came from the user's own email change), `password_reset_consumed`, `totp_enabled`, `totp_disabled`, `recovery_code_used`, `two_factor_reset` (the operator cleared a user's second factor with `scripts/reset_2fa.py`, `via: host-cli`), `role_changed`, `user_disabled` (also when a config import could not finish erasing a user it removed: `via: config_import`, `erasure_failed: <code>`; that account is disabled, not erased - erase it from its user page), `user_erased`, `admin_bootstrapped`.
- **Email-change:** `email_change_requested`, `email_changed`, `email_change_cancelled`, `email_change_policy_changed`.
- **Sessions / invites:** `refresh_token_rotated`, `refresh_token_reused`, `refresh_token_evicted`, `refresh_token_admin_revoked`, `refresh_token_self_revoked` (a user ended one of their own sessions - `reason: self_revoked`, target the session - or every other one - `reason: self_revoked_others`, with `count`), `invite_created`, `invite_consumed`, `invite_revoked`, `invite_purged`.
- **Shares / files:** `share_created`, `share_revoked`, `share_expired`, `share_expiry_updated`, `share_limit_updated`, `share_files_added`, `share_failed`, `share_submitted_for_approval`, `share_approved`, `share_rejected`, `share_resubmitted`, `file_finalized`, `file_downloaded`, `file_deleted`, `file_expired`, `file_upload_abandoned`, `file_quarantined`, `file_quarantine_released`, `file_quarantine_purged`, `av_reload_triggered`.
- **Encryption at rest:** `encryption_at_rest_changed`, `file_encryption_deferred` (stored unencrypted for now; the backfill retries), `file_encryption_failed` (set aside after repeated failures), `file_integrity_failed` (an encrypted file failed to authenticate while being read).
- **Public links / groups:** `public_link_created`, `public_link_updated` (download limit changed, same URL), `public_link_revoked`, `public_link_consumed`, `group_created`, `group_updated`, `group_deleted`, `group_member_added`, `group_member_removed`.
- **Secrets:** `secret_created`, `secret_viewed`, `secret_burned` (every view used), `secret_expired`, `secret_revoked` (burned early by the sender, an admin or a config import), `secret_recipient_burned` (too many wrong passphrases), `secret_link_shown`, `secret_link_replaced`, `secret_link_removed`, `secret_policy_changed`, and for requests `secret_request_created`, `secret_request_answered`, `secret_request_cancelled`, `secret_request_expired`, `secret_request_link_shown`. Metadata only - never the text, a token or an address. `secret_created`, `secret_viewed`, `secret_burned`, `secret_request_created` and `secret_request_answered` are also webhook events.
- **API tokens / OIDC:** `api_token_created` / `_revoked` / `_disabled` / `_reactivated` / `_admin_revoked` / `_admin_created`, `oidc_linked`, `oidc_unlinked`, `oidc_provider_created` / `_updated` / `_deleted`.
- **Email / messaging:** `email_resent`, `email_undeliverable`, `email_template_changed`, `email_template_reset`, `smtp_config_changed`, `imap_config_changed`, `notification_preference_changed` (which preference, from and to which channel, and how: on the account page, through a mailed manage link, or by the mail client's one-click Unsubscribe).
- **Settings / policy:** `api_policy_changed`, `public_link_policy_changed`, `twofa_policy_changed`, `quarantine_policy_changed`, `share_defaults_policy_changed`, `share_approval_policy_changed`, `home_page_toggled`, `file_preview_toggled`, `motd_changed`, `branding_changed`, `legal_changed`, `site_url_changed`, `site_timezone_changed`, `updates_settings_changed`, `error_alert_settings_changed`, `webhook_created` / `_updated` / `_deleted`, `settings_changed`.
- **Ops / self-update:** `cron_failed`, `cron_run_triggered`, `cron_schedule_changed`, `ops_alert_dispatched`, `anomaly_detected`, `config_backup_exported`, `config_backup_imported`, `maintenance_enabled`, `maintenance_disabled`, `update_triggered` / `_completed` / `_failed`, `update_postponed`, `update_postpone_cancelled`, `update_auto_scheduled`, `rollback_triggered` / `_completed` / `_failed`.

</details>
