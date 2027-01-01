# file:Heron v2.45.2

**Updated images and libraries; nothing changes in how file:Heron works.** The
virus scanner and the server for large uploads come on rebuilt images with
current system packages.

**Changed**

- **ClamAV's image was rebuilt** on Alpine 3.25 with OpenSSL 3.5.10, which
  fixes CVE-2026-124709, CVE-2026-107494, CVE-2026-121482, CVE-2026-84786 and
  CVE-2026-107493. ClamAV itself stays at 1.5.5.
- **tusd, the server for large uploads, comes from our own image**,
  `ghcr.io/phoen-ix/fileheron-tusd`: the same tusd v2.10.4, built from its
  source with Go 1.27.5 on Alpine 3.25.1. The project's own image still has
  OpenSSL 3.5.9, with the CVEs above, and busybox with CVE-2026-140044.
- **Libraries:** boto3 1.45.11 and python-dotenv 1.2.5 on the server;
  prosemirror-view 1.46.0 in the web app.

**Upgrading**

- A patch release: automatic updates install it. No migration, no default
  change.
- `docker-compose.yml` changes only the ClamAV and tusd images: once the new
  version is up, the updater recreates `clamav` and `tusd`. Files uploaded while
  ClamAV restarts wait for their scan, and a large upload in progress resumes.
  There is no forced database backup.
- Where the updater cannot sync the infrastructure, both keep their old image
  until you run `git fetch --tags && git merge --ff-only v2.45.2 && docker
  compose up -d --no-deps clamav tusd`.
- A server that may reach only Docker Hub for images needs `ghcr.io` for tusd
  too; file:Heron's own images come from there already.
- No desktop client release.

# file:Heron v2.45.1

**From reading every test.** Admin pages no longer carry English sentences the
server wrote, the product's name is spelt one way, and a connection test's
result is read out. Nothing changes in how file:Heron works.

**Fixed**

- **English sentences from the server on German admin pages.** File history
  and Quarantine printed who a file went to as the server worded it ("Anna
  (client), Team (group), +2 more"), the Email templates page listed every
  placeholder's name and help in English, and the hint under a failed mail
  test was English too. Each is worded in the admin's language, "Sie" or "du".
- **The product was called "fileHeron" in a dozen texts**, among them the
  setup wizard's welcome, the single sign-on messages and the update notice,
  beside 13 that said "file:Heron". All say file:Heron.
- **A connection test's result was not read out.** "Test connection" for
  outgoing mail, inbound mail and a single sign-on provider showed its result
  in a coloured box that a screen reader did not announce.
- **Texts sent admins to pages that do not exist.** "Set one under Admin >
  Settings > Email" is now "Email & notifications > Outgoing mail (SMTP)", and
  the question before "Sign out all other sessions" names the section "API
  tokens" (it said "Connected API clients").

**Upgrading**

- A patch release: automatic updates install it. No migration, no default
  change; `docker-compose.yml` is unchanged.
- For API users: each file in `GET /api/admin/files` carries `recipients`
  (the first person and their role, the first group, how many more) beside the
  English `recipients_summary`, which stays.
- No desktop client release.

# file:Heron v2.45.0

**From reading every page and mail line by line.** Nothing new to learn: pages
that looked unfinished or showed internal words are put right, mails say sizes
in words a reader uses, and a first install that was interrupted can be started
again.

**Fixed**

- **A person's role and other states were shown as English code words.** Beside
  a name the pages printed `client`, `employee`, `admin` as stored, the role and
  file-state pick lists offered those words, the user pages said "2FA on", and
  the status of a scheduled task, a live check, a webhook delivery or a file
  read `success`, `ok`, `sent`, `ready_unscanned`. They show the translated
  word ("Kunde", "Mitarbeiter", "Erfolgreich", "Wird geprüft").
- **Warnings and some error messages looked like plain notes.** 21 warnings,
  among them the one that approving a share also publishes its public link and
  the one before importing a configuration backup, and the error messages on
  five admin pages were drawn as a grey box. Warnings are amber and errors red
  on every page; the badge for a task's last run is green, amber or red.
- **Three admin pages drew their fields and tables with the browser's
  defaults.** Blocked sources, Errors & alerts and the scan guard rules use the
  same fields as every other form; the admin inbox, the watch list and the list
  of blocks are tables with spacing and row lines. The backup import's Preview
  button no longer looks like the main action, and Delete on a mailed-in
  message is red.
- **Sortable columns were not announced to screen readers** on File history and
  Sessions: nine column headers were built as buttons, so neither the column's
  name nor its sort direction was read out. Two form labels that labelled
  nothing (language on the invitation page, the expiry presets) name their
  group of buttons.
- **A file's size in the "downloaded from your public link" mail was a bare
  number of bytes.** It reads "46 MB", written the reader's way, also where an
  admin changed the mail's text.
- **The mail about a new version named a page by its address** and had no
  button to it. It has one, to Status & updates.
- **Three English mail wordings.** The mail to the person who sent an
  invitation says that the invitation was accepted (it read like a stranger
  had registered); the reminder before a share expires says that the files are
  then deleted for good.
- **A first install interrupted while the database was being set up could not
  be started again.** Each later start failed with "Table 'users' already
  exists", and the only way out was to delete the database. The 21 oldest
  upgrade steps now ask before they create a table, an index or a column, like
  all later ones. An existing install is not affected.

**Upgrading**

- One database migration removes the unused column `groups.is_company_inbox`
  and its index, as announced with v2.44.0. It takes no time. A Rollback to
  v2.44.0 works: that release no longer reads the column.
- Nothing to do on the host. `docker-compose.yml` is unchanged.
- If a mail filter or a script reads the German or English wording of the
  status words above from a page, it needs the new words. The API is unchanged:
  it still answers the stored values.

# file:Heron v2.44.0

**Large installs and housekeeping.** The admin pages cope with hundreds of
groups, the worker's log is readable again, and two small things about
scanners are put right.

**Fixed**

- **With hundreds of groups the group list was one wall of rows.** It has a
  search over name and description and shows 50 groups a page.
- **The policy pages printed every group so that a few could be ticked.** Two-
  factor enforcement, the public-link, API-token, share-approval and secrets
  policies and the invitation form show the groups that are chosen, each with
  Remove, and a search field that offers matching groups to add. With up to 12
  groups they are the same checkboxes as before.
- **The file history was wider than the screen.** One long file name pushed
  the whole page, heading and filters included, past the right edge. A wide
  table now scrolls inside its own frame on every admin page.
- **The worker wrote about 12,000 routine log lines a day on an idle
  instance**, a start and an end line for every run of every scheduled task.
  A run that did nothing writes no line any more; a run that did something, a
  mail, a scan and every warning or error are logged as before
  (`LOG_LEVEL=DEBUG` brings the routine lines back). A mail poll that could
  not reach the mailbox logs one warning instead of an error with a stack
  trace.
- **The scan guard's help said "one hit is enough".** With the shipped limit of
  3 a source is blocked by its fourth such request within the counting window.
  The settings page and the admin guide say what happens, and that a scanner
  which sends fewer is recorded, not blocked. The counting is unchanged.
- **A request for a backup archive was answered with the app's page.** `GET
  /backup.sql.gz` got a 200; a scanner that reads only the status takes that
  for a hit, and the request was neither logged nor counted. Archive endings
  (`.gz`, `.zip`, `.tar`, `.7z` and the like) are answered 404 like the other
  endings that never belong to the app.

**Upgrading**

- One database migration gives the unused column `groups.is_company_inbox` a
  default value; it takes no time. The column itself is removed in the release
  after this one, so that a Rollback to v2.43.0 keeps working.
- Nothing to do on the host. `docker-compose.yml` is unchanged; the frontend
  image carries the changed web server configuration.

# file:Heron v2.43.0

**German and languages.** German exists in both forms of address, "Sie" and
"du", in every page and every mail; no German page or mail carries English
fragments or internal codes any more; and a language is one entry per part of
the product.

**Read this before updating: German changes from "du" to "Sie".** Until now
most pages and every mail said "du", some pages said "Sie". After the update
an instance addresses everyone as "Sie". One switch under Branding
("Address people informally", `branding.informal_default`) changes that for
the whole instance, and each person can choose their own form under Account.

**New**

- **"Sie" or "du".** Both wordings are complete: about 330 page texts and 70
  mails differ between them. The instance has a default (formal), used for
  everyone who has not chosen, for mails to people without an account and for
  the pages visitors see. Account offers **English, Deutsch (Sie), Deutsch
  (du)**; the choice also decides the wording of the mails that person gets.
- **Alert mails say what happened.** Subject and headline were the alert's
  internal code ("Betriebswarnung: av_unhealthy"). They are a sentence in the
  admin's language ("Der Virenscanner antwortet nicht - Uploads werden nicht
  geprüft"), the code is one small row, and the button opens the page the alert
  is about instead of always the System page. A server-error mail's subject
  says what failed.
- **Scheduled tasks have names.** The page listed code names
  (`cleanup_stale_uploads`) with an English sentence. Each task has a name and
  one sentence in both languages, with the code name small beside it; alerts
  about a task use the name too.
- **Adding a language is one entry per part.** The web app, the server and the
  desktop client each have one list of languages; pickers, date formats and
  checks are read from it. A language may start partial and falls back to
  English text by text. `docs/adding-a-language.md` is the procedure, and
  `scripts/language_report.py <code>` lists what a language still lacks.

**Fixed**

- **English fragments in German mails.** The new-sign-in alert said "Chrome
  135 on Windows" and "unknown", a download notice "3 files (ZIP)", update
  notices whole English sentences. Each is worded in the reader's language.
- **Three security mails showed a code nobody could read** as the "rough
  source" of a sign-in ("~3fa2c"). The mails about a changed password, two-
  factor sign-in switched on and a locked account show the address, as the
  new-device mail always did.
- **The mail test and the erasure receipt were English for everyone.** Both
  are written in the language of the admin who asks for them, under the
  instance's name. The receipt is the document that may end up in front of an
  authority.
- **The editor for imprint and privacy opened on the English tab**, whatever
  the admin's language.
- **One word for one thing in German:** "Administrator" (not Admin or
  Administration), "Virenscanner" (not Antivirus or ClamAV, where the product
  is not meant), "Kunde" and "Kunden" for the client role, "Konto", "Benutzer",
  "SSO-Anbieter", "in Quarantäne"; one kind of quotation mark; no doubled
  gender forms.

**Changed defaults**

- **German reads "Sie"** on every instance until an admin switches
  "Address people informally" on (see above).
- **German dates are written in numbers:** 27.12.2026, 14:30 on every page
  (they read "27. Dez. 2026"). In mails: 27.12.2026, 14:30:00.
- **Alert mails have a new subject** (a sentence instead of a code). A mail
  filter that matched the old subjects "Betriebswarnung: <code>" or
  "operations alert: <code>" needs the new wording; the prefix is unchanged.
- **The Scheduled tasks API returns `title`** beside `description`, both in
  the language of the admin who asks.

**Upgrading**

- One database migration adds a column to `users` (`formality`); it takes no
  time.
- Nothing to do on the host. `docker-compose.yml` is unchanged.
- The desktop client's German texts and its language picker ship with
  desktop client 1.8.0.

# file:Heron v2.42.0

**What outsiders see.** The pages a stranger lands on carry your company's
name, a link can have an address people can read, and the app no longer locks
up when more visitors arrive at once than it can serve.

**Fixed**

- **The whole app locked up under many simultaneous downloads.** At about 100
  visitors downloading at once the app answered nobody for minutes - signed-in
  people included - and was reported unhealthy, with an idle processor. After
  every download the app looked up webhooks on a second database connection
  while still holding its first, so the requests blocked each other. That
  lookup now waits until the first connection is given back, and the app takes
  in only as many requests at a time as it can serve; the rest wait their turn
  and are served. Measured on a small server: 100 and 200 visitors downloading
  at once now get 27 to 29 downloads a second without an error, where 100 used
  to bring everything to a halt. Only a request that has waited 10 seconds is
  told "the server is busy, try again" (`503`, with `Retry-After`), and the
  health check no longer mistakes a busy app for a database outage.
- **On the public link page, "Preview" and "Download" ran together** as one
  underlined word. They are two buttons with space between them and a height a
  thumb can hit; the file's technical type is gone from the page.
- **Deleting the last file of a share ended it, and its public link for good,
  without a warning.** The confirmation now says so, and **Replace** on a file
  uploads the new one first and removes the old one after, so the share and
  its link keep working.
- **A client's pages spoke the company's language.** In Received a share from
  the company was labelled "outgoing", the share page opened with an internal
  ID, files showed their technical type and checksum, and the account page
  listed an API token section and notification rows that cannot concern a
  client. A client now reads "From the company", "From another client" or "To
  the company", and sees only what applies to them.

**New**

- **Your company's name on the pages outsiders see.** The public link page and
  the two public secret pages carry the name set under Branding at the top,
  where they said "file:Heron", and a small "powered by file:Heron" link at the
  foot. That link can be switched off under Branding.
- **A readable address for a public link.** The sender may give a link a name,
  so its address reads `/d/preisliste-2027`; the random address keeps working.
  3 to 60 letters, digits or hyphens; capitals are lowered and umlauts written
  out. The form warns that such an address can be guessed. A name whose link
  has ended can be used for a new link.
- **Every link shows how often it was downloaded**, with or without a limit
  (counted from this release on).
- **"Download all" saves an archive named after the share's subject** instead
  of an internal id.

**Changed defaults**

- **A request waits at most 5 seconds for a free database connection** (it was
  30), and at most 10 seconds for its turn when the app is at its limit,
  before it is answered "busy". `DB_POOL_TIMEOUT_SEC` and
  `REQUEST_QUEUE_WAIT_SEC` in `.env` change that.

**Upgrading**

- One database migration adds two columns to `public_links`; it takes no time.
- Nothing to do on the host. `docker-compose.yml` is unchanged.

# file:Heron v2.41.0

**Who sees whom.** Staff reach every client, a client's uploads are seen by
other clients only where an admin says so, and the company decides how long it
keeps what clients send. **Read "Changed behaviour" before updating**: several
things work differently from the moment the update is installed.

**Changed behaviour**

- **Clients no longer see each other's uploads through a shared group.** Until
  now a client saw every upload made by any client they shared a group with -
  with the sender's name and email address, and could download it. One broad
  group ("all clients") therefore showed every client every other client's
  uploads. Each group now has a switch, **Members see each other's uploads**,
  and it is **off for every existing group** after the update. Switch it on
  under *Groups* for the groups meant to work that way, typically the group of
  one customer's people.
- **Every employee can send to every client and every group**, and finds every
  client in the recipient search by name or email address. Before, an employee
  reached only the clients they had invited or shared a group with, and only
  their own groups. An employee who invites a client may put them into any
  group. Reading is unchanged: what was sent to a group is read by its members.
- **A client is not asked for an expiry or a download limit any more.** What a
  client sends is kept for the period set under *Files & transfers* (30 days
  unless changed; 0 keeps it until someone ends it), with no download limit.
  Every employee and admin can keep a single upload longer or end it on its
  page; the client who sent it can withdraw it. Uploads that already exist
  keep the expiry they have. An older desktop client still shows both fields
  to a client; what it sends for them is ignored.
- **New client accounts start with a 5 GB storage limit.** Employees and admins
  start without one. The three defaults are under *Files & transfers → Storage
  limit for new accounts*, and the setup wizard asks for the client value.
  Existing accounts keep what they have.
- **The "company inbox" mark on groups is gone.** It had stopped deciding
  anything except which groups an employee could reach, and every employee
  reaches every group now.

**Fixed**

- **A client could list the company's staff teams and their sizes**, and read
  the number of clients off their own group. A client is now told of no group
  they could send to, and of no member counts.
- **The "expires in 24 hours" warning skipped most recipients.** Members of a
  group a share was sent to, and the staff when a client's upload was about to
  end, were told nothing. They are now told in the bell; mail still goes only
  to the sender and to people addressed by name.

**New**

- **When someone leaves:** the admin's page of a person lists what they have
  sent that is still active, marks what hangs on a public link, and **End
  all** ends it in one step. The page now says that switching an account off
  ends sessions and API tokens but not the shares.
- **Clients find only their contacts, or every employee** - one switch under
  *Files & transfers*. It decides whom a client can send a secret to or ask
  for one.
- **The cap on new shares is a setting** (60 in 15 minutes per person), and a
  request made with an API token has its own, higher cap (600) and its own
  count - for systems that send many shares at once.

**Upgrading**

- One database migration adds a column to `groups`; it takes no time.
- Nothing to do on the host. `docker-compose.yml` is unchanged.

# file:Heron v2.40.0

**The first day inside the app.** A new install says its own name, tells its
admin what is not set up yet, and no longer reports mails as sent that never
left.

**Fixed**

- **A mail that could not leave was logged as sent.** On a server with no mail
  server set up, an invitation or a password reset was created, listed as
  "sent" in the mail log and reached nobody. Such a mail is now logged as
  failed, with the reason. The invitation form says before sending that no
  mail will leave, and the admin Overview opens with a notice until mail is
  set up.
- **Account mails ignored the name set under Branding.** The invitation, the
  password reset, the address verification and six other mails were signed
  "fileHeron" whatever name an admin had given the instance. Every mail uses
  that name now.
- **Sign-in and accepting an invitation answered "Something didn't work"** for
  an empty or mistyped field. Both forms now say which field is wrong, and so
  does every other form the server refuses for a missing or too long value.

**New**

- **The setup wizard asks more than the account:** the company name (shown on
  every page and in the mails your clients receive), the time zone (taken from
  the browser), and which optional features to switch on: Secrets, sending to
  people without an account, share approval and passkey sign-in, each with a
  short explanation. It then leads the new admin to the Overview.
- **The first mails a client receives say who is writing.** Their subject leads
  with the instance's name ("Muster GmbH: Sarah Baumgartner sent you files"),
  the invitation says what the site is for, and the notice to someone without
  an account says on whose site the files are.
- **Invitation validity is a setting** (Sign-in policies), and the invitation
  mail states the date the link ends.

**Changed defaults**

- **An invitation is valid for 7 days** (it was 24 hours).
- **People land on Received after signing in**, and the start page (`/`) is
  off unless you switch it on under General. It was on, and showed a name, a
  role and two links. Whoever picked another first page keeps it.
- **Admins are told when a file is quarantined**, unless you switch that off
  on the Quarantine page. It was off, so a client's upload could be flagged
  with only the uploader hearing of it.
- A setting you saved yourself is not touched by any of the three.

## On this update

- A minor release: automatic updates install it where their scope includes
  minors. No migration; `docker-compose.yml` is unchanged.
- If you rely on the start page, switch it on again after the update:
  Admin, Site & appearance, General.
- If you customised the mail templates for the invitation or the two file
  notices, yours stay as they are. The new placeholder `[EXPIRES_AT]` is
  available for the invitation.
- No desktop client release.

# file:Heron v2.39.0

**Installing, and the first day of an install.** The installer installs a
release again, a second install on one server no longer collides with the
first, a backup says what it does not contain and a restore checks itself.
With it come security and dependency updates and a fix for servers that reach
the internet over IPv6 only.

**Security**

- **axios 1.22.0** in the web app (GHSA-26pv-57r2-4g6r, medium): a base address
  consisting only of a slash could be bypassed by an absolute address.

**Fixed**

- **On an IPv6-only server the update check, webhooks, single sign-on and the
  mail test were refused.** Such a server reaches hosts that have no IPv6
  address, GitHub's API among them, through addresses its provider translates
  (NAT64, `64:ff9b::/96`), and the check that keeps the app from calling
  internal addresses took every one of them for an internal address: no update
  was ever offered, and no webhook or sign-in provider without IPv6 could be
  saved. A translated address is now judged by the address it stands for, and
  a refused address is named in the message.

- **The installer could not install any release.** `install.sh` and
  `scripts/deploy.sh` read the release an image was signed for from a field the
  signing tool (cosign 3.1) no longer prints, and took every signed image for
  an unsigned one. The tool now checks the release itself. A fork that signs
  under its own identity was refused the same way by the in-app updater.
- **An install made by hand pointed its updater at `/opt/fileHeron`**, because
  the example settings file named that directory. The example leaves the two
  settings empty, and the updater checks before each update that the
  directories it was given are this install's; if not, the update fails with a
  message naming `UPDATER_HOST_WORKSPACE` and `UPDATER_HOST_STATE`.
- **A second install on the same server answered to the first one's name.**
  The installer now derives the compose project name from the install
  directory, writes it into `.env` and refuses a name another install uses.
  `scripts/backup.sh` and `scripts/restore.sh` say which project and database
  they act on and refuse a stack that is not their directory's.
- **A restore reported success on a server with another secret.**
  `scripts/restore.sh` now checks what it restored and, when `JWT_SECRET` in
  `.env` is not the one the backup was made under, says so and how to put it
  right.
- **A restore run by an account that is neither root nor the containers' user
  (number 1000) stopped halfway**: it stopped the stack and then could not
  delete the old files. It now empties the two data directories through a
  helper container, as it already did for their ownership. A backup run by
  such an account records its run for the status page the same way.
- On an ARM or other non-x86-64 server the installer failed late, in a pull.
  It now stops at the start with one sentence: the images are built for x86-64.

**New**

- **The nightly backup can be switched on by the installer** (asked at its end,
  or `--backup=yes`), and at any time with `sudo scripts/ops/install-units.sh`
  (`--drill` adds the weekly restore drill). The service files are filled in for
  your install directory, its owner and its project name.
- **Status & updates shows the backups:** when the last one finished, whether
  its offsite copy was written, and a tick for "I have stored a copy of the
  settings file (.env)". The Overview shows an amber item until a backup has
  run and that copy is confirmed. `.env` holds the key everything encrypted
  hangs on and is in no backup; every backup run now says so.
- **`scripts/set_password_link.py <email>`** prints a one-time set-password
  link from the server, for an account that cannot use "Forgot password"
  because mail is not set up or does not arrive.
- **Any reverse proxy.** The operator guide lists what a proxy must do and
  gives tested examples for Caddy, nginx and Traefik. The quick start in the
  README is two lines that fetch and run the installer.

**Changed**

- Newer versions of the Python and web libraries, Node 26.15.1 and
  Alpine 3.25.1. Downloads of encrypted files were adapted to the new version
  of the web framework.
- The job store runs the rebuilt image of the same Valkey version (9.2.2).

## On this update

- A minor release: automatic updates install it where their scope includes
  minors. No migration, no default change.
- `docker-compose.yml` changes the Valkey image, so the update recreates
  `redis` while the app is stopped. Its data stays.
- **If you installed the backup or drill timers by copying the unit files:**
  they keep running. The files in `scripts/ops/` are templates now, so do not
  copy them again; run `sudo scripts/ops/install-units.sh` (add `--drill` if
  you run the drill) to renew them. `--to=/tmp/units` writes them there first
  if you want to compare with units you edited.
- `scripts/restore.sh` ends with a check and exits 1 when it fails. A wrapper
  that treats any non-zero exit as "restore failed" should read its last lines.
- `scripts/backup.sh` and `scripts/restore.sh` now let a `COMPOSE_PROJECT_NAME`
  set for the run win over the one in `.env`, as the installer and
  `scripts/deploy.sh` already did.
- The updater's check of its two directories starts with the update after this
  one (this update is still run by the previous updater). If that later update
  fails naming `UPDATER_HOST_WORKSPACE`, set both to the install directory and
  its `data/updater` in `.env`, or empty them, and run
  `docker compose up -d updater-shim`.
- No desktop client release.

# file:Heron v2.38.1

**Nothing changes for your instance.** This release carries a tool for the
project's own release process: the host that tests each release now asks for
its promotion to a stable release by itself.

**Changed**

- **A tested release becomes the stable release without waiting for a person.**
  Every release is published for testing first and promoted once it has run on
  the project's testing host for 48 hours. Starting that promotion was a manual
  step, and three releases in a row had been left waiting for it. The testing
  host now starts it itself: when the release has run there for 48 hours, every
  container is healthy and was never restarted, and its error log holds no
  server error and no failed scheduled task since. A release that does not meet
  that is held back, and the host's admins are told why, once.

## On this update

- A patch release: automatic updates install it. No migration, no default
  change, `docker-compose.yml` does not change.
- Nothing to install. `scripts/promote_when_soaked.sh` and
  `scripts/release/fileheron-promote.{service,timer}` are for a testing host
  that may start the promotion on GitHub, not for an ordinary instance. A fork
  that publishes its own releases can use them
  (`docs/engineering/releases.md`, *Cutting a release*).
- No desktop client release.

# file:Heron v2.38.0

**file:Heron tells you when its background worker has stopped, and a sent mail
no longer lingers in the job queue and its backups.** Three more fixes from an
audit of a running instance come with it.

**New**

- **Status & updates shows whether the background worker is running.** The
  worker sends every mail, releases uploads from the virus scan, runs the
  scheduled tasks and raises every alarm, so when it stopped nothing could tell
  you. **Live checks** has a fourth line, *Background worker*; when the worker
  is down it says when it was last seen. The admin Overview shows it beside
  Database, Redis and Antivirus. No mail is sent about it: the worker is what
  sends mail.
- **The worker container's health is the worker's own heartbeat.**
  `docker compose ps` shows `fileheron-worker` as unhealthy once the worker has
  not ticked for five minutes. The check used to ask only whether Redis
  answers, which it does while the worker hangs.

**Fixed**

- **An update or rollback you start yourself records how it ended.** Only
  postponed and automatic updates wrote *update completed* or *update failed*
  to the audit log and told the admins; one started from the dialog left
  *update triggered* and nothing after it. A rollback now reports *rollback
  completed* or *rollback failed* the same way.
- **The nightly backup's clean-up works below an install path with a space.**
  With file:Heron installed in, say, `/srv/my apps/fileHeron`, the clean-up
  removed no old backup and deleted a directory named like the part of the path
  before the space (`/srv/my`) if there was one.
- **The command-line helpers close their database connection**
  (`send_ops_alert.py`, `reset_2fa.py`, `promote_user.py`, `unblock_ip.py`,
  `decrypt_files_at_rest.py`, `rotate_jwt_secret.py`, `restore_validate.py`).
  Each run left an "Aborted connection" warning in MariaDB's log.

**Changed**

- The worker's log names a sent mail by its mail log entry, not by recipient
  and subject.
- The operator guide explains Valkey's "Memory overcommit must be enabled"
  start-up warning.

## Security

- **A sent mail no longer stays readable in Valkey for an hour.** The job queue
  kept every finished job together with what it was given, for an hour. For a
  mail that is its whole text, including download, secret and unsubscribe
  links - the links the mail log masks. The nightly and the pre-update backup
  copy Valkey's snapshot, so such mails were in `redis.rdb` there too. Finished
  jobs now leave nothing behind. A mail that is still waiting or being retried
  stays in the queue until it has gone out.

## On this update

- A minor release: automatic updates install it only where they include minor
  versions. No migration.
- **Backups made before this update:** `redis.rdb` in `backups/<date>/` and
  `backups/pre-update/` can hold mails sent within the hour before that backup.
  The nightly ones rotate out after seven nights and the pre-update ones after
  three updates; an offsite restic repository keeps its snapshots for as long
  as its retention says. Remove them earlier if those links matter to you.
- **Two new alert types** under *Operational alerts · Updates* in every admin's
  notification settings: *A rollback finished* (bell) and *A rollback failed*
  (email and bell). *An update finished* now also arrives for an update you
  started yourself.
- `docker-compose.yml` changes only the worker's healthcheck; nothing but the
  app containers is recreated. After a rollback the older worker image keeps
  its previous check.
- No desktop client release.

# file:Heron v2.37.2

**A shared link's page shows when its mail went out, and the web server ships
the zlib fix.** Current library and base image versions come with it.

**Fixed**

- **A share's page updates a pending link mail by itself.** After you share a
  link by mail, the recipient's line said "pending" until you reloaded the
  page. While a link mail is pending, the page now asks again every 5 seconds
  and shows "emailed" as soon as it went out.
- **The web server's image upgrades its Alpine packages at build**, which
  brings zlib 1.4 (CVE-2026-4738, critical): nginx 1.31.11's image still ships
  zlib 1.3.2.

**Changed**

- **Valkey 9.2.2** on Alpine 3.25 for the cache and queues, pinned by digest.
- **Python 3.15.3** for the server images and **Node 26.15.0** for the web
  app's build.
- **Libraries:** FastAPI 0.167.0, uvicorn 0.56.0, uvloop 0.24.0, SQLAlchemy
  2.1.10, boto3 1.44.23, idna 3.22, opentelemetry-api 1.46.1 and pyotp 2.12.5
  on the server; prosemirror-view 1.44.3 in the web app.

## On this update

- A patch release: automatic updates install it. No migration, no default
  change.
- `docker-compose.yml` changes only the Valkey image: the infra sync recreates
  `redis` on Valkey 9.2.2 (its data in `data/valkey` stays). There is no forced
  database backup.
- No desktop client release.

# file:Heron v2.37.1

**Only tusd may deliver upload hooks, with nothing to set.** v2.37.0 asked you
to set `TUS_HOOK_ALLOWED_IPS=tusd` by hand; that is now the default.

**Changed**

- The backend accepts its internal upload hooks (`/api/internal/tus-hooks`)
  only from `tusd`, the upload service, out of the box. `TUS_HOOK_ALLOWED_IPS`
  used to be empty by default, which accepted any source, with the signed hook
  envelope as the only check. `docker-compose.yml` now fills in `tusd` whenever
  `.env` leaves it empty or out. The name is looked up on every hook, so it
  follows tusd when an update recreates it.

## On this update

- A patch: automatic updates install it.
- No migration. `docker-compose.yml` changes only the backend and worker
  environment, which every update recreates anyway; no infra service is
  recreated. Where the updater cannot fast-forward the checkout, the new
  default arrives with `git fetch --tags && git merge --ff-only v2.37.1`
  (until then the old behaviour stays).
- If you set `TUS_HOOK_ALLOWED_IPS=tusd` for v2.37.0, keep it or empty it: both
  mean the same now. A value of your own (a range, a name) is kept.
- **If tusd runs outside file:Heron's compose file** (another name, another
  host), set its name or range, or `0.0.0.0/0,::/0` to accept any source as
  before. Otherwise every large upload is refused with `TUS_HOOK_FORBIDDEN`.
- No desktop client release.

# file:Heron v2.37.0

**The fixes from a full audit of file:Heron (December 2026): sign-in, share
approval, uploads, mail, configuration backups, the nightly backup and the
updater.** Most of them need nothing from you. What changes for admins comes
first; the steps on the host are under *On this update* at the end. Two of them
are best done before you update, because the nightly backup changes: install
rsync 3.1.3 or newer, and copy the backup and restore-drill systemd units again.

**Change: turning on two-factor sign-in and connecting SSO ask for your
password.** Both open a small password dialog, as adding a passkey does, and
the account's owner is notified when either happens. An authenticator or an SSO
identity added from a borrowed session would otherwise lock the owner out or
let someone else in. An account that has only ever signed in through SSO has no
password: its owner sets one with **Forgot password** first.

**Change: webhooks no longer reach file:Heron's own network.** A webhook URL
that points at a service of this installation (the database, Valkey, the other
containers on its Docker network) or at the Docker host is refused when it is
saved and on every delivery. Receivers elsewhere on your network work as
before. A webhook that points there today fails with `URL_BLOCKED` after the
update: run its receiver outside file:Heron's Docker network, or set
`WEBHOOK_OWN_NETWORK_CIDRS` in `.env` to the networks webhooks must not reach
(it replaces the automatic list, so what it leaves out is allowed) and run
`docker compose up -d backend worker`. The setting is meant for a backend on
the host network, where the automatic list would cover your whole LAN.

**Change: the email-change mode *Apply immediately (no verification)* applies
only an admin's change at once.** It is now called *Apply admin changes
immediately*. Someone changing their own address confirms it from the new
address; a change an admin makes still applies at once. Before, anyone could take an address they do not
own, receive the shares sent to it and be linked to its SSO sign-in.

**Change: a lockout after wrong passwords blocks only password sign-in.**
Anyone who knows an address can set it off, so passkey and SSO sign-in, which
do not use the password, keep working while it lasts. The code step after an
SSO sign-in has its own limit per account.

**Change: encrypted archives are "unscanned", not "clean".** ClamAV cannot read
a password-protected archive or document, or an archive past its size and depth
limits, and reported such files as clean. They are now delivered marked
*unscanned* and without Preview, as files too large to scan already were.
Malware ClamAV does find inside such an archive is still quarantined.

**Change: a new release source switches automatic updates off.** Saving a
different update-check URL on **Status & updates** turns automatic updates off
and forgets what the old address announced; the page says so. Turn them on
again (with your password) and press **Check now**. An automatic update installs
only a release read from the address configured at that moment. On the
**Testing** channel the release check now runs at least hourly, whatever its
schedule says (a switched-off check stays off).

**Change: restoring a backup's settings alone matches people by name.**
Restored without the backup's user accounts and groups, the lists of who may
approve shares, create public links or API tokens and send secrets, and the
groups that must use two-factor, were applied by the numbers they had on the
other instance - user 7 there became whoever is user 7 here. Each entry is now
matched by email address or group name. One that cannot be matched is dropped,
and the preview and the import's warnings name it. Backups made before this
release record no names, so restoring their settings alone drops those entries:
check the lists afterwards. A two-factor group whose number still exists here
is kept and named, so two-factor is never lifted by mistake.

**New: `scripts/reset_2fa.py`** for someone who lost both the authenticator and
the recovery codes, which nothing could clear before:
`docker compose exec backend python scripts/reset_2fa.py <email>` removes the
person's authenticator and recovery codes (their passkeys too with
`--passkeys`) and signs them out everywhere. Where two-factor is required, they
set it up again at their next sign-in.

**Fixes: sign-in and accounts.**

- Cancelling at the identity provider, a switched-off provider and an
  unreachable one bring you back to the sign-in page (or the account page) with
  a message instead of a raw error page.
- Recovery codes are accepted as people type them: lower case, without the
  hyphen, with spaces. They were refused and counted towards the lockout. A
  wrong recovery code after an SSO or passkey sign-in gets the same message as
  at password sign-in.
- A deep link keeps its full address through an SSO sign-in and through a
  passkey sign-in that still asks for a second factor. Someone required to set
  up two-factor is taken on to their start page once they have saved their
  recovery codes. An invited person is registered in the language the
  invitation page was shown in.
- A pending invite stops working when its sender is disabled or may no longer
  invite that role.
- 256 characters is the longest password everywhere: the setup wizard accepted
  longer ones that could never sign in.
- When a two-factor secret cannot be read, the message names the remedy that
  exists: sign in with a recovery code, then turn two-factor off and on again.
- `rotate_jwt_secret.py` now really signs everyone out, as the runbook says. API
  tokens keep working.
- **Sign-in log and audit log:** a failed passkey after a correct password, an
  SSO sign-in to a disabled account and an SSO identity without an account are
  recorded like other refused sign-ins, and ending your own sessions is
  recorded. A reset caused by someone's own email change is no longer logged as
  forced by an admin. The routine "enter your code" step no longer fills the
  error log.
- The hourly token cleanup also deletes reset, verification and email-change
  links that ended more than `REFRESH_TOKEN_RETENTION_DAYS` ago (30 by default);
  every Forgot password left a row for good.
- **Users page:** clearing a quota makes the storage unlimited (the old limit
  stayed), and a blank display name is refused.

**Fixes: shares and approval.**

- **Files added to an approved share** are offered to the approvers even while
  the share's own announcement still waits. Releasing them covers only the
  files the approver reviewed; one uploaded during the decision stays pending.
  Recipients are mailed only when the sender chose to notify them, and only
  once the files are scanned. A share approved before its files arrived is
  announced when an approver releases them, counting only released files.
- **Discarding added files** takes an optional reason for the sender and a
  second click; if the files changed meanwhile, the form closes and the
  approver looks again. The sender is told the added files were removed and the
  rest of the share is unchanged - not "share rejected, resubmit it" - and the
  bell says "Files you added to a share were discarded".
- The sender or an admin can change the expiry of a share that awaits approval
  (to a date; a "days after it is ready" choice cannot pass before approval). An
  approver refused because the expiry has passed is told the sender must extend
  it. An approver previewing an added file is recorded in its access trail, and
  one deciding added files is told when the share has a public link.
- **Public links:** admins see the public-link panel on every active share and
  can create, copy, re-limit or revoke the link there. The share's owner can
  revoke a link an admin attached, and its download notices go to the owner. A
  refused download-limit raise says only an admin can raise it. The panel says
  when the link could not be loaded, with **Retry**, instead of offering a new
  one. A link or secret locked after wrong passwords no longer shows as locked
  once the lock has ended. After sending a share held for approval, the upload
  screen says its public link works once the share is approved.
- A share's page shows for each outside address whether its link was mailed,
  will be mailed when the files are ready, or must be sent by hand. It offers
  Download, Preview and Download all only to someone who may fetch the files,
  and only while the download limit is not used up.
- A live share that never received a file ends as failed once the upload stale
  window has passed (3 hours by default); it stayed in its recipients' lists,
  empty, for good.
- Changing a share's download limit while a download runs no longer gives that
  download back. Resuming a "download all" ZIP no longer splices two archives
  when a file was replaced by another of the same name and size.
- Deleting a group is also refused while it is a recipient of a rejected share
  (which can be resubmitted), an active secret or an open secret request; the
  message says how many of each.
- **Lists and secrets:** a new search or sort in the share lists clears the
  selection, so a bulk action touches only rows you can see. A secret request's
  answer lifetime shows as it was set ("for 1 hour"), not rounded up to a day;
  where secrets are limited to fewer than 7 days, the forms start on the
  longest allowed choice; a just-revealed secret stays on screen when the
  refresh after it fails.
- The public share page shows its errors in the page's language. A file too
  large to scan has no Preview button there or on the share page. Escape
  closes the file preview even after a click inside it.

**Fixes: uploads.**

- A file dropped again after its upload failed uploads into a new entry
  instead of completing the abandoned one; Retry still continues where it
  stopped. Removing a failed file, or Cancel and *Create another*, ends its
  upload on the server, so the share's announcement no longer waits for it.
- A share is no longer announced while a small file is still arriving by
  direct upload (the desktop client sends small files this way). Recipients
  heard about the files that had landed and never about the late one.
- An upload whose bytes were stored but whose last step failed is completed
  and scanned by the next sweep or by the upload server's retry, instead of
  failing the share. Two uploads of one file that finish together store and
  scan it once. Cancelling one upload no longer deletes the file while another
  upload of it is being stored. Parallel direct uploads to one share no longer
  wait for each other.
- If none of a new share's files arrive, the progress screen says so and offers
  to discard the share. Its activity log shows the newest 200 lines, so
  thousands of files no longer slow it down.
- A 0- or 1-byte file is no longer charged twice when the desktop client
  downloads it.

**Fixes: antivirus and quarantine.**

- An admin purge whose file delete fails ends the file anyway and records the
  leftover bytes ("file purge failed"). Files the retention task purged now end
  as deleted, so they leave the Quarantine page and the Overview count; rows
  earlier versions left behind are cleaned up on the next run.
- Downloading a quarantined file no longer stops after 30 seconds, and it works
  on S3 storage. CSV exports, configuration backups, erasure receipts and
  mailed-in attachments are no longer cut off after 30 seconds either, and
  mailed-in attachments download on S3 too.
- Moving an infected file into quarantine no longer pauses the worker's other
  jobs (mail, scans, scheduled tasks) for the length of the copy.
- With "notify admins on quarantine" on, the mail names the uploader and links
  to the Quarantine page; it greeted every admin as the uploader.
- The Release / Purge dialog stays open until its request has answered.
- A virus flag on a share that was once rejected and later approved no longer
  lets the nightly cleanup delete the share's other files early. File History
  marks the files of a rejected share as orphaned, and an admin can reclaim
  them there.

**Fixes: mail.**

- Saving outgoing or inbound mail settings that would send the stored password
  to another server or login, or over a less secure connection (no TLS,
  certificate check off), asks for that password again; testing the saved
  server with those checks off asks for your own. With inbound mail on *Use my
  outgoing email (SMTP) account*, such a save asks for your own password in a
  dialog. Confirming the inbound mail Test dialog no longer also saves the page.
- A mail that could not be handed to the mail queue (for example while Valkey
  restarts) is marked as an error and counted as undeliverable, so the hourly
  check alerts; it stayed "queued" for good. Resending one while the queue is
  unreachable says the service is unavailable.
- **Inbound mail:** *Leave untouched* no longer marks fetched messages as read.
  A connection that drops part-way leaves the remaining messages for the next
  fetch instead of skipping them; a message that drops it three runs in a row
  is skipped and left on the server, with an audit entry. A storage error
  (for example a full disk) skips only that message.
- A customised English mail used for a language without its own version is
  entirely English, subject, footer and date format included. `[LOCKED_UNTIL]`
  in a customised lockout warning shows the local time with its time zone.
- Resending a logged mail about an account sends it to the account's current
  address. Notification mails no longer offer an email address to unsubscribe
  (nothing read it); one-click unsubscribe and the manage link stay.

**Fixes: configuration backup and erasure.**

- Restoring a backup with logs no longer brings back the sign-ins, mail,
  addresses, file names or notifications of someone erased after the backup was
  taken: every logs import erases them again. It no longer duplicates the
  erasure receipt, and a logs-only import matches each row's person by email
  address, never by a number that belongs to someone else here.
- An import no longer copies another instance's scheduler clocks, release
  check or update state, and no longer leaves the replaced logo on storage.
- The preview lists the same users as the import, and shows the mail relay,
  alert recipients and update source the backup installs, whether it turns
  encryption at rest on or off, and which list entries it will drop or keep.
  An import that switches encryption at rest is recorded in the audit log like
  the switch itself.
- A user an import could not erase is left disabled and signed out, named in
  the result and recorded as `user_disabled` in the audit log; erase them from
  their user page. A user whose files cannot all be deleted is erased properly
  instead of deleted with the files left on disk.
- Notification types from a newer release no longer break the notification
  settings or the export after a Rollback.
- Erasing someone also removes their address from audit entries when it has
  non-ASCII characters or is longer than 64 characters, and no longer removes
  the sign-ins, mail log or mailed-in documents of a similar-looking address
  (müller and muller).

**Fixes: admin pages.**

- A settings page that cannot load shows the error in place of the form. It
  showed default values, and Save then overwrote the real settings (two-factor
  enforcement, share approval, token and public-link policies and others). The
  site URL, timezone and email pages show their load error too.
- A slower answer no longer overwrites a newer choice: email templates, the
  backup import preview, webhook deliveries, the analytics range. Search
  results and *Recently changed* scroll to the setting. Cancel in a group's
  Edit form discards the changes; they came back and were saved with the next
  edit.
- The site URL takes only scheme, host and port, and says what to enter; a
  pasted address with a path broke every link in outgoing mail. Legal pages and
  email templates too long to store are refused with a clear message, and the
  maintenance banner is limited to 280 characters.
- **Status & updates** and **Scheduled tasks** update by themselves when a task
  finishes. Scheduled tasks keeps a row's unsaved edits, shows the saved
  schedule after a save, and puts back the schedule in effect when a save is
  refused.
- The scan guard page has a control for the most new blocks per minute.
  Analytics "Top shares" no longer lists shares of erased users, and the admin
  file list's date filters follow the browser's time zone.
- **Notifications:** removing one the server had already removed no longer
  brings it back. A notification that links to this site under another address
  opens. The bell and **Status & updates** no longer stop receiving live
  updates ("too many connections") after tabs were closed while connecting.

**Fixes: updates and scheduled tasks.**

- After an update that rolled itself back, **Status & updates** no longer
  offers a Rollback to the version already running.
- A postponed or automatic update that fails before restarting anything lifts
  maintenance mode at once, not 30 minutes later. An update the updater never
  picks up is marked failed after 30 minutes, reported, and maintenance is
  lifted. Maintenance an admin turns on by hand is never lifted by an earlier
  update.
- A scheduled task stopped by its time limit or a worker shutdown is recorded
  as failed, with an alert; it stayed "running".
- A malformed answer from the update source counts as a failed check, not an
  error. Saving the release channel refreshes the offered update at once, and
  **Check now** says "Found new release" only for a real upgrade.
- A pre-update backup waits for Valkey's own background save (up to 5 minutes)
  instead of failing the update; so does the nightly backup, which also fails
  now instead of keeping an old snapshot when Valkey refuses to save.

**Fixes: scan guard, webhooks and the error log.**

- Changing the scan guard's IPv6 grouping releases only the automatic IPv6
  blocks it makes stale; IPv4 and manual blocks stay. Two admins adding
  allowlist entries at once no longer lose one. The "404 on API paths" signal
  blocks at the configured number of distinct paths. The credential-stuffing
  alert no longer reports an office for its own rate-limited sign-ins.
- Scan guard and error-alert settings take effect the moment they are saved.
- Webhooks: `occurred_at` is the time of the event, in UTC with its offset, and
  the same on every retry.
- With 4xx capture on, only the codes on its list use the capture budget.
  Errors on secret and secret-request links keep their own paths and alert
  cooldowns.
- The nightly history prune deletes inbound-mail attachment files together with
  their messages.

**For API users.**

- `GET /api/notifications` ignores `unread`, and `unread_count` is the number of
  notifications the user has. Nothing has marked a notification read since
  v1.6.1, so the filter matched every one.
- A wrong recovery code in the second step after SSO or a passkey answers
  `INVALID_RECOVERY`, as password sign-in does; `INVALID_RECOVERY_CODE` is no
  longer sent.
- Shares carry `external_recipient_status`, per outside address.
- Request bodies are capped at 1 MiB (64 KiB for browser reports; uploads,
  backup imports and the logo keep their own limits) and answered
  `413 PAYLOAD_TOO_LARGE` past it.

**Under the hood**, from the same audit: duplicated rules folded into one place
in the server and the web app, unused code removed, fewer database queries on
several pages, the admin settings pages on one shared form, and tests that pin
each change.

## Security

- **SSO subjects are compared exactly.** Where an identity provider's subject is
  a user name or an address, an account registered there as `Alice` signed in
  to the file:Heron account linked as `alice`.
- **SSO set-up.** A provider whose discovery document names a sign-in address
  that is not `https://` (or `http://` with `OIDC_ALLOW_INSECURE_HTTP`) is
  refused instead of being sent to the browser. A started SSO connection can be
  completed only once, and not after **Sign out all other sessions** or a
  password change.
- **Password reset.** A reset link stops working once the account's email
  address or password changes or another of its links is used. Forgot password
  sends at most three links per account per hour, whoever asks.
- **IPv6 callers are counted by /64 network** for sign-in, Forgot password,
  registration, the second-factor step, the first-admin setup, public-link
  passwords and secret links, as an office behind one IPv4 address already was;
  so does the credential-stuffing alert. Rotating addresses within one /64 can
  no longer lock a secret or a public link for its recipient on their own.
- **No account probing by timing.** The sign-in that sets off a lockout no
  longer waits for the warning mail, whose delay told whether the account
  exists.
- **The setup wizard closes for good** once a first admin exists, however it was
  created (the wizard, `ADMIN_BOOTSTRAP_EMAIL` or `promote_user.py`).
- **Accounts.** Invites to and email changes onto the address domain of erased
  accounts are refused, and an account named "[erased]" is no longer treated
  as erased. The admin live-status stream refuses an admin who has not yet set
  up the required two-factor sign-in.
- **Request size.** The server refuses oversized request bodies itself, whatever
  proxy sits in front: the documented Traefik routing sends `/api` straight to
  it, and two large posts could exhaust its memory.
- **Unfinished uploads.** The upload server handed the bytes of an unfinished
  large upload - unscanned, unapproved, unlogged - to anyone who had its upload
  address. That download is switched off.
- **Share approval.** Releasing a quarantined file from a share waiting for
  approval sent the share to its recipients unapproved; it now goes back to the
  approvers. The "waiting for approval" notice goes only to staff who may
  approve, never to a client.
- **Mail passwords stay with their server.** Pointing the mail settings at
  another server, login or a less secure connection kept the stored password,
  and the next send, poll or test logged in there with it. Email template
  subjects can no longer contain one-time links (reset, verification,
  invitation, email-change, secret, answer and download links), and the mail
  log masks any such token in a subject.
- **Secret keys stay out of the error log.** Page-not-found and CSP reports
  were stored with the part of the address after `#`, where secret links carry
  their key.
- **The updater** accepts an image only when its signature names the exact
  release being installed, so an older signed image re-tagged as a newer
  release is refused. A compromised web container can no longer redirect the
  updater shim's job file into its private rollback record. A forged release
  source no longer lingers after the address is changed back, and the release
  link in the banner and mails must be on `https://` (on that repository's
  releases page for a GitHub source). A fork that sets `GHCR_OWNER` runs its
  own verified images after an update instead of pulling upstream's.
  `install.sh` and `scripts/deploy.sh` verify signatures too.
- **Configuration backups.** A mail password in a hand-edited backup is stored
  encrypted, and one an earlier import stored in clear leaves every export as a
  secret. A backup marking an ordinary setting as encrypted is refused.
- **Load.** The anonymous branding logo was compressed anew on every request on
  the server's main loop, which anyone could use to tie up its CPU. Scanner
  probes that the edge rate-limits get exactly the same 404 as the ones it lets
  through, so the limit cannot be detected.
- Also above: webhooks into the stack, "apply immediately" email changes,
  two-factor and SSO connect without a password, lockouts of passkey and SSO
  sign-in, encrypted archives stored as clean, allowlists restored by number.

## On this update

- A minor release: automatic updates install it only where the update scope
  allows minor versions. Like every release since v2.36.0 it reaches the
  **Testing** channel first and **Stable** once it is promoted.
- One migration, applied automatically: SSO subjects are compared exactly,
  case and accents included. Stored links are not changed. Only someone whose
  identity provider now sends their subject in another case or accent than when
  they connected is affected: that sign-in no longer finds their account.
- **The update recreates three services**: Valkey (`redis`), with the app
  paused for a few seconds, so that from now on it stops cleanly and saves its
  data; then, once the new app is up, `tusd` (it no longer serves unfinished
  uploads) and `clamav` (the new `docker/clamav/clamd.conf` that reports
  encrypted and over-limit archives). The database is unchanged, so there is no
  forced backup.
- A Rollback to v2.36.0 moves only the app. ClamAV keeps reporting encrypted and
  over-limit archives, which v2.36.0 quarantines as infected; release such a
  file from the Quarantine page.
- Where the updater cannot sync the infrastructure (local changes in the
  checkout, an override file, infra sync switched off), the three services and
  the scripts on the host stay as they are until
  `git fetch --tags && git merge --ff-only v2.37.0 && docker compose up -d --no-deps redis clamav tusd`.
  Until then ClamAV still reports encrypted archives as clean.
- **Once:** after the update, automatic updates install nothing until the
  release check has run on v2.37.0, because the release it had cached does not
  record the address it came from. The check runs daily by default (hourly on
  Testing); **Check now** on **Status & updates** runs it at once.
- **Changed behaviour to pass on** (details above): two-factor and SSO connect
  ask for the password, and people who sign in only through SSO set one with
  Forgot password first; webhooks into the stack fail with `URL_BLOCKED`;
  *Apply admin changes immediately* applies only admins' email changes; a
  lockout blocks only password sign-in; encrypted archives arrive *unscanned*.

**On the host - the updater does not do these.** The updater moves the
checkout to v2.37.0, so the next night's backup already runs the new script:
do the first two before you update.

- **Install rsync 3.1.3 or newer** (`apt install rsync`); without it the nightly
  backup fails. The backup now keeps `data/files` and `data/quarantine` as
  trees in which a file unchanged since the night before is a hard link to the
  same bytes, so a night copies only what changed and seven nights cost about
  one copy plus the changes. The database and Valkey are still dumped in full.
  The first night after the update copies the whole store once. Older backups
  (`files.tar.gz`) still restore and drill.
- **Copy `fileheron-backup.service` and `fileheron-restore-drill.service` from
  `scripts/ops/` again** (keep your own `User=` and paths) and run
  `sudo systemctl daemon-reload`. They now allow 6 hours instead of 30 minutes
  (`TimeoutStartSec=6h`): a first full copy stopped by the old limit leaves
  nothing to link against, and every later night starts from scratch again.
  The restore drill builds its throwaway copy beside the backups now, not in
  `/tmp`; `DRILL_WORKDIR` in its unit puts it on another disk. The drill and
  `scripts/restore.sh` check every file against its recorded checksum first.
- **`TUS_HOOK_ALLOWED_IPS`**, if you set it to tusd's address: this update
  recreates tusd, which can give it another address, and every large upload is
  then refused. Set it to `tusd`, the service name, which v2.37.0 resolves on
  every hook (then `docker compose up -d backend`). v2.36.0 does not read
  names; a range of the Docker network (for example `172.18.0.0/16`) works on
  both, if you change it before the update.
- **`install.sh` and `scripts/deploy.sh` verify the image signatures**, as the
  in-app updater does, and pull the verified images by digest. They need Docker
  Hub (an Alpine image), the Alpine package mirror and Sigstore reachable, and
  refuse to deploy when they cannot verify (`deploy.sh` exits 4 with nothing
  changed). A fork that does not sign its images sets
  `SHIM_REQUIRE_SIGNATURE=false`. `install.sh` installs releases only and
  writes the one it installed to `.env` (`FH_TAG=vX.Y.Z`, no longer `latest`);
  a re-run without `--tag` keeps that version, never installs an older one, and
  checks out the release's tag instead of `main`. Pass `--tag=latest` to move
  on.
- **S3 storage:** let the bucket policy allow `s3:ListBucket`. A "download all"
  archive then checks its files with one listing per 1,000 files; without it,
  file:Heron checks each file on its own, as before, and says so once in the
  server log.
- If you copied the Traefik sample from `docker/traefik/README.md`: the
  direct-upload body cap (`fileheron-large-body`) is 110 MiB
  (`maxRequestBodyBytes: 115343360`), not 1 GiB, because Traefik spools every
  body it accepts there to disk.
- `make dev` runs as its own compose project, `fileheron_dev`, and refuses to
  start in a checkout whose `data/` a running stack uses; run it from a
  separate clone and stop it with `make dev-down`.
- Desktop client **1.7.0** is released beside it. It still works with servers
  from v2.6.1 on.

# file:Heron v2.36.0

**Release channels: choose whether this instance gets each release first, or only
once it has proven itself.** From this release on, every new version is published
for testing first and promoted to a stable release after it has run on testing
instances for at least two days.

**New**

- **Release channel** under **Status & updates**, above the automatic update
  settings. **Stable**, the default, offers only promoted releases. **Testing**
  also offers each release as soon as it is out. The channel applies to manual and
  automatic updates; changing it while automatic updates are on asks for your
  password.
- A release that has not been promoted yet is marked *Testing release* on the
  page, in the update banner and in the update dialog.
- Switching back to Stable never goes back a version: the instance keeps the one
  it runs until a newer stable release is out.

## On this update

- A minor release: automatic updates install it only where they include minor
  versions.
- No migration. Every instance starts on **Stable**, which offers exactly what
  was offered before: only full releases. `UPDATES_CHANNEL=testing` in `.env`
  sets the default for an instance that has not chosen one.
- This release itself is stable at once: earlier versions cannot see a testing
  release, so it could not have been offered to anyone otherwise.
- `install.sh` and `FH_TAG=latest` keep meaning the newest stable release.
- `docker-compose.yml` does not change.
- No desktop client release.

# file:Heron v2.35.1

**The weekly restore drill no longer raises a false alarm; nothing changes in
how file:Heron works.** Since v2.35.0 the drill could fail on a sound backup and
mail its alarm. Current library versions come with the fix.

**Fixed**

- The weekly restore drill no longer reports a sound backup as empty when
  every redis key in it has expired since the backup was taken. Since the move
  to Valkey every key in the cache expires, most within an hour, and the drill
  restores the night's backup about an hour and a half after it was taken. It
  now reads how many keys the snapshot holds and how many of them have expired:
  a snapshot that is empty or did not load still fails the drill.
  `scripts/restore.sh` makes the same distinction in its warning.

**Changed**

- **The updater shim runs on Alpine 3.25.0**, and its check of an image digest
  is stricter: the whole value has to be one sha256 digest.
- **Libraries:** cryptography 51.0.1 (with pyOpenSSL 26.5.1), FastAPI 0.165.1,
  boto3 1.44.18, pydantic-settings 2.16.4, pyotp 2.12.4 and reportlab 5.1.3 on
  the server; prosemirror-history 1.5.3 and prosemirror-view 1.44.1 in the web
  app, which Node 26.14.0 builds. cross-spawn 7.1.2 (GHSA-ghv9-86vm-4v8m),
  minimatch 11.0.10 and glob 14.0.7 in the web app's build tools; the app
  itself does not ship them.

## On this update

- A patch release: automatic updates install it. No migration, no default
  change.
- `docker-compose.yml` does not change: no infrastructure service is
  recreated and there is no forced database backup. The updater shim restarts
  on its new image at the end of the update.
- The restore drill and `scripts/restore.sh` run from the checkout, so the fix
  arrives when the updater moves the checkout to v2.35.1. Where it does not
  (local changes in the checkout, an override file, infra sync switched off),
  run `git fetch --tags && git merge --ff-only v2.35.1`.
- No desktop client release.

# file:Heron v2.35.0

**Maintenance: the cache server is Valkey now, and every part runs on current
versions.** Nothing changes in how file:Heron is used.

**Changed**

- **Valkey instead of Redis.** The `redis` service runs Valkey 9.2.1, the
  open-source fork of Redis, and keeps its data in `data/valkey/`. Valkey
  cannot read the snapshot Redis wrote, so it starts empty once: jobs still
  queued at the moment of the update are dropped, and rate-limit and sign-in
  lockout windows start over. The quota counters are rebuilt from the
  database. Nothing in the database or in the stored files is touched. The
  pre-update backup keeps the last Redis snapshot.
- **MariaDB 12.3.4** (was 12.3.3).
- **The web front end's nginx runs unprivileged** from the start, no longer
  as root.
- **Libraries:** FastAPI 0.165, Starlette 1.10, SQLAlchemy 2.1.9 and pydantic
  2.14.4 on the server; the web app's libraries on their newest minor and patch
  versions (Vite 8.4, prosemirror-view 1.44.0). ws 8.23.1 in the web app's
  build tools (GHSA-37g9-w4hg-h9qr); the app itself does not ship ws.
- `docker-compose.yml` names its project `fileheron`, the name the stack
  already runs under.

## On this update

- A minor release: automatic updates install it only where they include minor
  versions.
- No migration, no changed default.
- `docker-compose.yml` changes, so the update backs up first (the database
  service changes; `updates.backup_on_db_change`, on by default), recreates the
  database on MariaDB 12.3.4 and `redis` on Valkey with an empty
  `data/valkey/`, then starts the new app. Where the infra sync is switched
  off, both stay as they are until
  `git fetch --tags && git merge --ff-only v2.35.0 && docker compose up -d --no-deps db redis clamav tusd`;
  the app runs on either.
- A Rollback to v2.34.0 moves only the app, which keeps running on Valkey and
  MariaDB 12.3.4.
- Optional host step once the stack runs on Valkey: `data/redis/` is no longer
  read, `sudo rm -rf data/redis` removes it.
- No desktop client release.

# file:Heron v2.34.0

**A link in a mail no longer does anything just by being opened.** Mail
security scanners (Microsoft 365 and others) open every link in a mail and
display the page before its reader has seen the mail. Four of file:Heron's
pages acted as soon as they were displayed, so the scanner did it for the
reader. Each of them now says what the link does and waits for one press of a
button.

**Changed: a mailed link acts on a button.**

- **Unsubscribe.** The *Unsubscribe* link in a mail's footer opens the
  notification settings and asks "Stop "..." emails?"; the **Unsubscribe**
  button there applies it, and *Undo* is offered as before. The mail program's
  own Unsubscribe button (RFC 8058) is unchanged: that request comes from the
  mail program when its reader presses it.
- **Confirm or cancel an email change, verify an address.** The page names what
  the link does and waits for the button.
- Links in mails that were already sent keep working; they now lead to the
  button.

What it did before: on the reference installation a person was unsubscribed
from two kinds of notification within 80 seconds of each mail going out, and
the owner of a public link stopped being told about downloads after the first
two mails. With the default setting for email changes, the cancel link goes to
the old address as soon as a change is requested, so a scanned mailbox would
have cancelled every change before its owner could confirm it; on the new
address the scanner would have confirmed it without anyone reading the mail.

**Worth a look after updating:** someone whose mail is scanned this way may
have notifications switched off that they never switched off. Each person sees
their own choices under *Account → Notifications*. Nothing recorded past
changes, so they cannot be listed for them - from this release on they are:

**New: the audit log records a changed notification preference**
(`notification_preference_changed`): which one, from and to which channel, and
how - on the account page, through a mailed link, or by the mail program's
Unsubscribe button.

**Fixed**

- **Log format.** What the web server process (uvicorn) logs itself, an error
  trace included, is now one JSON object per line like everything else. Four
  start-up lines stay plain text: the two each process prints before
  file:Heron's own start-up code runs.
- **Error log.** With 401 capture switched on, every page view by a signed-out
  visitor left a row ("Refresh cookie missing"). It no longer does. A sign-in
  that stops at the second factor is still recorded.
- **Configuration backup.** An import refuses a per-alert-type notification
  choice whose type name cannot be stored before it starts. It used to fail
  half-way, after it had ended every active share.
- **Uploads.** The large-upload server offers a way to send one file as
  several uploads joined on the server, which file:Heron never uses. It is now
  refused. No way around the upload checks was found; this closes an unused
  path.

## On this update

- A minor release: automatic updates install it only where they include minor
  versions.
- No migration, no changed default, no host step. `docker-compose.yml` is
  unchanged, so nothing but the app containers is recreated, and a Rollback to
  v2.33.2 works as usual.
- No desktop client release.

# file:Heron v2.33.2

**Security fixes in the virus scanner and the upload server; nothing changes in
how file:Heron works.** ClamAV moves to 1.5.5, which fixes ten vulnerabilities
in the code that unpacks and reads files - every uploaded file reaches that
code. Update soon.

## Container images

- **ClamAV 1.5.5** (was 1.5.4) fixes CVE-2026-76411, CVE-2026-76414,
  CVE-2026-76415, CVE-2026-76416, CVE-2026-76417, CVE-2026-76421,
  CVE-2026-76422, CVE-2026-76430, CVE-2026-76515 and CVE-2026-76516: memory
  errors, endless loops and missing limits in the readers for Office (OLE2),
  CHM, LZX, XAR, InstallShield and packed Windows programs (UPX, yC), in the
  phishing check's URL handling, and in a log message format.
- **tusd v2.10.4** (was v2.10.1), the server for large uploads, hardens how it
  handles upload IDs (GHSA-4jc4-7xx3-gfcv). file:Heron was not exposed: tusd
  makes up every upload ID itself and nothing else can set one.
- **Redis 8.12.0** (was 8.10.3), the new release line. None of its listed
  changes touch what file:Heron uses; Redis keeps its data.
- **nginx 1.31.10** (was 1.31.9) in the web app's image fixes CVE-2026-132779
  in TLS early data. TLS ends at the host's Traefik, so it could not be
  reached.
- The web app takes patch and minor updates of its libraries (Uppy 6.3.2,
  Vue 3.5.46, vue-i18n 11.4.23, the ProseMirror editor packages).

## On this update

- A patch release: automatic updates install it. No migration, no default
  change.
- **The updater recreates Redis** with the app stopped - a few seconds - and,
  once the new version is up, **ClamAV and tusd**. The database stays as it
  is, so there is no forced database backup.
- Where the updater cannot sync the infrastructure (local changes in the
  checkout, an override file, infra sync switched off), Redis, ClamAV and tusd
  keep their old versions until you run `git fetch --tags && git merge
  --ff-only v2.33.2 && docker compose up -d --no-deps redis clamav tusd`. The
  release runs with either, but the ClamAV and tusd fixes arrive only with
  that step.
- No desktop client release.

# file:Heron v2.33.1

*v2.33.0 was tagged but never published: its release run stopped at the
end-to-end check on a test that reloaded the page in the instant it pressed
Save, so no v2.33.0 images exist. This release is that work with the test
corrected; the product is the same.*

**An admin hears about a virus scan that could not finish, chooses per alert
type where it reaches them, and several hand-overs between people that led
nowhere now work.**

**New: a scan that could not finish raises an alarm.** When ClamAV answered
with an error for an upload (for example "Access denied"), the only trace was a
log line; an admin learned of it from the sender. Now the audit log records it
(`file_scan_failed`) and every admin is alerted at once, at most once an hour.
A scheduled task that cannot be started is alerted the same way.

**New: choose per alert type.** *Account → Notifications* had one row,
"Operational alerts", for sixteen different things, shown in the bell only. It
is now one row per alert type, grouped (Antivirus, Storage, Mail, Scheduled
tasks, Updates, ...), each with its own choice of bell, mail, both or off.

- **Changed default:** what means "something is broken" - a failed scan, ClamAV
  or Redis not answering, storage low or unreadable, a failing task, failing
  mail, a failed update - is now **mailed as well** to every admin who never
  chose. Notices (update scheduled / started / finished, cleanup) stay in the
  bell, and so do unusual activity and scan-guard blocks, which can arrive by
  the dozen under attack. An admin who had set "Operational alerts" before
  keeps that choice for every type until they change one.
- The bell now says what each alert is; ten of the sixteen read only
  "Operational alert."

**New: the uploader is told how a quarantine ended.** Someone whose file was
quarantined heard that, and then nothing. They are now told when an admin
releases the file ("released from quarantine", with a link to the share) and
when it is removed - by an admin or by the retention period. Bell and mail by
default; two new rows under *Account → Notifications* and two new templates
under *Mail templates*. Your release reason is not passed on.

**New: the share page names the people.** A share's page listed its groups and
outside addresses but not the people it was sent to. The sender, admins and
approvers now see their names and roles there; a recipient sees no list, as
before.

**Changes on the Users page.**

- **Activate account directly** said the person "can sign in via SSO
  immediately". The account it creates has no password, and an employee or
  admin is not connected to SSO automatically, so they could not sign in at
  all. Activating now shows you a **one-time link with which the person sets a
  password** (valid one hour; *Force password reset* makes another), and the
  dialog says so.
- **Force password reset** showed a bare token under "Password reset link". It
  now shows the link itself.

**Change: nothing is sent during maintenance mode.** The new-share form used
to create the share, then fail the upload, leaving an empty share behind; "+ Add
files" on an existing share uploaded and then failed. While the maintenance
banner is up both name it as the reason and their buttons stay disabled.

**Change: only employees and admins approve shares.** The list of additional
approvers accepted any person and any group, and a client on it - or in a
listed group - became an approver: they saw every recipient's name on staff
shares and could review the files. A client now never approves. The approval
settings offer no client for the list and refuse to save one; if a client is
on your list today, they stop approving with this update, and the page marks
them so you can remove them.

**Change: recipients are not told about files that still await approval.** With
share approval on, a file added to an approved share waits for its own
decision. Its name was already hidden from recipients, but their share page
showed a notice counting such files and their Received list counted them in.
Recipients now see neither until the file is released; the sender and the
approvers see it as before.

**Fixes.**

- **A second use works everywhere.** The fault behind "a second recipient
  cannot be added" existed in other places: the admin setting search stayed
  shut after Escape, the group page lost the search field and the scroll
  position on every change, pickers could refill with an outdated answer after
  a pick, a failed copy still said "Copied", and several forms kept the last
  values and error after Cancel.
- **A click beside a label no longer jumps into the field.** A field takes a
  click on its label's words and on the field itself, not on the help text or
  the empty space next to the label. The recipient search line is as wide as
  the other fields.
- **A released file's share is announced.** Releasing a false positive put the
  share back but did not tell its recipients when the share was older than two
  days. They are now told on release.
- **Someone who must still set up two-factor** got an error on every page from
  the notification bell asking for data they may not have yet. It waits until
  they are set up.
- **A token an admin switched off** is marked "Switched off by an
  administrator" in its owner's list; it looked untouched while their script
  was refused.
- **Secrets and secret requests:** *Sent* and *Asked by me* now open showing
  everything; they opened on active / open items only, so a secret dropped out
  the moment it was read and a request the moment it was answered - and the
  list then said "You haven't asked for a secret yet". *Received* and *Asked of
  me* still open on what is left to do, and say when that hides what is there,
  with **Show all**.
- **The "Via group" filter** of the Sent and Received lists offered no groups
  to anyone but an admin. It now offers the groups you are in (Received) or
  may send to (Sent).
- **Restoring a configuration backup** failed when the admin restoring it had a
  notification preference of their own.
- The **Update** dialog puts the cursor in the password field every time it
  opens.

## On this update

- A minor release: automatic updates install it only where the update scope is
  `minor` or `any` (the default is `patch`).
- One migration, applied automatically: a new table for the per-alert choices.
  Nothing existing is changed. No step on the host.
- **Admins will start receiving mail for alarms** (see the changed default
  above). Each admin can change that per alert type under *Account →
  Notifications*.
- **If clients are on your approver list** (*Sharing & files → Share approval*),
  they stop approving with this update. Check that enough employees or admins
  remain to approve.
- No desktop client release.

# file:Heron v2.32.0

**A company's mail scanner no longer uses up a public link, a link's download
limit can be changed, and a share takes several recipients again.**

**Change: only a click on a public link's page counts as a download.** Many
companies' mail systems (Microsoft 365, Proofpoint, Mimecast) open every link in
an incoming email to check it. On a public link that meant the check itself
downloaded the files: a two-download link was used up seconds after the email
arrived, before the recipient had seen it, and the sender was told it had been
downloaded. The link's page now carries no download address. Its Download
buttons ask the server for one that works for a few minutes, and only that
counts. Opening the link, checking it or previewing a file costs nothing. An
interrupted download still resumes as before.

- If you fetch public-link downloads with a script (`curl`, `wget`), it now has
  to `POST /api/public/{token}/download-ticket` (with `{"file_id": "<id>"}`, or
  `null` for the whole share as one ZIP) and fetch the `url` it returns. The
  bare download address answers 403 `DOWNLOAD_TICKET_REQUIRED`.

**New: change a public link's download limit.** The share page's public-link
panel has **Change limit**: raise it, lower it or remove it, and the link keeps
its address, so the one already sent keeps working. Downloads already made
still count; raising the limit of a used-up link opens it again. Before, the
only way to allow more downloads was to revoke the link and create a new one,
with a new address. On a share that needed approval, only an admin can raise or
remove the limit; lowering it is always possible. The audit log records the
change as `public_link_updated`.

**Fixes.**

- **Several recipients on one share.** After picking the first recipient, the
  list of suggestions did not open again while typing the next one, so the
  second address could not be picked and **Create** stayed disabled. Typing
  opens the list again. Enter now waits until the search for what you typed has
  answered, so a quick Enter can no longer add someone else from the previous
  list.
- **Recipients are emailed the moment a share is ready.** When the virus scan
  finished at the same instant the upload completed, both checks could decide
  "not yet", and the email waited for the once-a-minute check instead. The
  share is now checked again after each of them, so whichever comes second
  sends the email. The same applies when a share is approved while its last
  file is being scanned.
- The share page's **Downloads** limit is now labelled as the one for
  recipients with an account. A public link has its own limit, in its panel.
- The public-link form no longer says a link "auto-revokes" at its limit: it
  stops working, and you can raise the limit.

## On this update

- A minor release: automatic updates install it only where the update scope is
  `minor` or `any` (the default is `patch`). No migration, no default change,
  nothing to do on the host.
- Tell people who download public links with scripts about the extra step
  above. Recipients in a browser notice nothing.

# file:Heron v2.31.1

**Files up to 100 MB are virus-scanned again, so their recipients are emailed
again.** Since v1.21.0 a file uploaded in one piece - everything up to 100 MB,
from the web app and from the desktop client, and attachments picked up from
the mailbox - was stored readable by the server alone. ClamAV runs as its own
user and could not open it: the scan failed, the file stayed "being scanned"
on every retry, and the share's recipients were never emailed. Larger uploads
(sent in resumable parts) were not affected.

- New uploads are stored so ClamAV can read them.
- A file that is already stuck is now scanned by sending its contents to
  ClamAV directly. The hourly clean-up retries every file still waiting, so
  stuck files are scanned, and their recipient emails go out, within about an
  hour of the update - nothing to do by hand.
- Each release page on GitHub now shows only that release's notes, with the
  download links for the desktop client.
- The frontend image runs nginx 1.31.9 (was 1.31.8), and the web app takes
  patch and minor updates of its libraries (axios 1.21.1, vue-router 5.5.1,
  vue-i18n 11.4.20, Vite 8.3.8).

## On this update

- A patch release: automatic updates install it. No migration, no default
  change, nothing to do on the host.

# file:Heron v2.31.0

**Security fixes from an audit, and one change for staff who sign in with
single sign-on.**

**Change: staff link single sign-on from their account page.** An admin or
employee who has never signed in through SSO is no longer linked automatically
because the identity provider reports their email address; the sign-in page now
says to sign in with the password once and connect SSO under **Account**.
Accounts already linked, and client accounts, are unchanged. (Admins were
already handled this way; employees can read every client's uploads, so a
provider whose email claim can be influenced must not be able to take one over.)

**Fixes.**

- **Sign out other sessions** keeps your own session as it was. It used to
  start a new one, which restarted the 30-day session limit, and it could hand
  a new session to someone holding only a short-lived access token.
- Typing a wrong current password when changing your password or email now
  counts towards the same per-person limit as the other password prompts, and
  each miss is in the audit log (`step_up_failed`).
- Download and preview links from the web app stop working as soon as you
  **Sign out everywhere**, reset or change your password. A link opened before
  this update needs one more click.
- API tokens keep working while an account's password sign-in is temporarily
  locked after wrong passwords - that lock could be set by anyone who knew the
  address. Disabling the account still stops its tokens.
- The in-app updater refuses an update job that was changed after the updater
  checked it, and a **Rollback** now runs the current release's updater rather
  than the older one it returns to.
- Entering your password for a passkey, a backup import or a mail test no
  longer freezes the server for everyone else for a moment; neither does
  setting a new password.
- A rate-limit counter can no longer end up blocking an address for good after
  a brief Redis outage.

## On this update

- A minor release: automatic updates set to **patches only** do not install
  it; install it from **Admin → System** or wait for an automatic update that
  allows minor versions. No migration, nothing to do on the host.
- Tell staff who use SSO but never signed in with it yet: they sign in with
  their password once and connect SSO under **Account**. Someone whose account
  an admin activated directly (**Activate** on an invite) has no password yet
  and uses **Forgot password** first.
- Desktop client **1.6.4** is released beside it.

# file:Heron v2.30.2

**A maintenance release: nothing changes in how file:Heron behaves.** The
rich-text editor's library prosemirror-model moves to 1.25.13 (was 1.25.12),
and the web app is built with Node.js 26.13.1 (was 26.13.0).

## On this update

- A patch release: automatic updates install it. No migration, no default
  change, nothing to do on the host.

# file:Heron v2.30.1

**The web app's Content-Security-Policy can now be enforced.** Until now the
policy was only *reported*: a violation went to **Admin → Error log** (source
`csp`) and nothing was blocked. An operator can now enforce it with
`CSP_ENFORCE=true` in `.env` (operator guide, "Production hardening
checklist"), once that log has stayed free of `csp` entries. It stays
report-only by default: on the S3 storage backend previews and downloads
redirect to a presigned bucket URL, which the policy does not allow.

**Fixes.**

- The web server no longer announces its nginx version in the `Server` header
  and on error pages.
- A stored setting that cannot be decrypted is logged without the setting's
  name, and a failed Redis or ClamAV check on **Admin → System** shows only the
  kind of error; the full message goes to the server log.

**Dependencies.** dnspython 2.9.2 and opentelemetry-api 1.45.2 (two
denial-of-service advisories, CVE-2026-128089 and CVE-2026-126360), and the
weekly minor and patch updates of the web app's libraries.

## On this update

- A patch release: automatic updates install it. No migration, no default
  change.
- New and optional: `CSP_ENFORCE` in `.env` (default `false`). The frontend
  container reads it when it starts, so after changing it run
  `docker compose up -d frontend`.

# file:Heron v2.30.0

**Turning off two-factor sign-in now takes your password through the same
guarded check as other sensitive actions.** Disabling two-factor sign-in and
creating new recovery codes ask for your password and a current code, as
before. Wrong attempts now count against a per-account limit (both the password
and the code), each failure is recorded in the audit log, and a wrong entry
shows as "password incorrect" or "code incorrect" in the form instead of
looking like an expired session. Before, someone holding a signed-in session
who knew the password could keep guessing the six-digit code without limit.

**Removing a passkey asks for your password**, the same way adding one does.
While passkey sign-in is switched on, a passkey can be an account's only second
factor, so a borrowed session must not be able to remove it.

**Right-to-erasure also clears the person's IP address from the audit log**
for the actions they took. The audit entries stay; the address goes, as it
already did from the download and error logs.

**Fixes.**

- An approver previewing a file in a pending share leaves one audit entry per
  preview, not one per chunk the PDF or video viewer requests.
- The encryption backfill stops and reports a failed run while Redis is
  unreachable, instead of encrypting nothing and reporting success.
- Deleting an inbox message, and the nightly history prune, now record any
  attachment file that could not be removed (as every other deletion does).
- A file that still has no antivirus verdict six hours after upload makes the
  stale-uploads task report a failed run, so a scanner that keeps failing on a
  file is no longer silent.
- **Fetch now** on the inbox says how many messages were refused because the
  sender is not a known user, and how many wait for the next run. The IMAP
  **Test** button tries the "accept any certificate" setting as shown on
  screen, not the saved one.
- A webhook switched off while a delivery was waiting for its retry closes that
  delivery as failed instead of leaving it pending for ever.
- The updates URL is checked against the same address rules when it is saved
  as when it is used.
- Backup **Preview** rejects a damaged backup file with the same message as
  **Import**, instead of a server error.
- An expired or already-ended share can no longer be revoked a second time
  (which changed how it showed as ending). Discarding a rejected share works as
  before.
- Setting both a download limit and "no limit" in one change is refused rather
  than silently dropping the limit.
- The first admin created by the setup wizard gets the language the wizard was
  shown in.
- Change-password and change-email no longer share one attempt limit.
- The analytics page's "today" and the storage snapshot follow the site
  timezone, not UTC, around midnight.
- Searching the admin console for "preview" or "notify recipients" opens the
  Transfers page, where those settings now live.
- The System page's failed-task count matches the Overview and the Scheduled
  tasks page.
- List pages no longer load twice when a filter changes on a later page, and a
  slow earlier search can no longer overwrite a newer one's results.
- Copy buttons that hit a blocked clipboard no longer raise an error in the
  browser; the webhook secret's Copy button now confirms the copy.
- The browser tab shows the instance's own name, not always "file:Heron".
- Faster pages: the account and settings endpoints read their settings in one
  query, the secret lists no longer query per row, and the scheduler's
  once-a-minute check needs two queries instead of about seventy.

**Under the hood**, from a second full audit: more duplicated code folded into
one place (admin notifications, CSV exports, modal dialogs, copy buttons, the
list pages, the settings sections, the mail and IMAP test confirmation),
unused code removed, stricter lint rules, and tests that pin each change.

## On this update

- A minor release: automatic updates set to **patches only** do not install
  it; install it from **Admin → System** or wait for an automatic update that
  allows minor versions. No migration; no default change.
- **`.env` must set `ENVIRONMENT`.** `docker-compose.yml` no longer falls back
  to `development` when it is missing, because that ran a public instance in
  development mode. `docker compose` refuses to start and says so. `install.sh`
  and `.env.example` set `ENVIRONMENT=production`; a hand-kept `.env` without
  the line needs `ENVIRONMENT=production` added once.
- Forks: `GHCR_OWNER` can now be set in `.env` for the updater shim.
- The desktop client 1.6.3 ships beside it; 1.6.2 keeps working.

# file:Heron v2.29.4

**Scheduled tasks no longer hide a failed run.** Eleven background tasks caught
their own errors, logged them to the container and reported the run as a
success - so a task could be broken for weeks while **Admin → Scheduled tasks**
stayed green and no alert went out. Each now reports the run as failed, with
what failed in the row, when part of its work did not happen: the quota
reconcile with Redis unreachable, an expiry warning that could not be sent, an
orphaned or quarantined file that could not be removed, a stuck upload whose
bytes could not be deleted, an anomaly detector that raised, an inbound
attachment that could not be scanned, an abandoned upload that could not be
swept, an attachment blob the history prune could not delete, and the ops
check's own alert when it could not be delivered. A failed run writes the
`cron_failed` audit row and alerts admins as every other failure does.

**A password change or "sign out other sessions" is no longer counted as a
sign-in.** Both re-mint the current session; they used to leave a sign-in
record, which showed on the admin **Sign-in** page and counted for the anomaly
check's "this address also signed in successfully" rule.

**Smaller fixes.**

- An account already at its storage quota is refused a direct upload up front
  instead of streaming the whole file (up to the direct-upload cap) first.
- A passkey sign-in that is refused because the account is disabled, locked or
  unverified now leaves the same sign-in record as a refused password sign-in.
- The public share, secret, subscription, passkey and legal pages give up on a
  stalled request after 30 seconds instead of waiting indefinitely.
- The settings reference (`docs/configuration.md`) now lists every environment
  variable, including the scan-guard, retention, object-storage and
  `SETUP_TOKEN` knobs it was missing.

**Under the hood**, from a full audit of the code: unused code and parameters
removed, duplicated logic folded into one place (the refresh-cookie policy,
the "alert every admin" fan-out, the IP allowlist parser, the policy-gate
checks, the file-state gates, the signed-token primitive, the admin settings
sections, the desktop client's detail views), every stored-text clip derived
from its column, and new tests that pin each of these so they stay that way.

**Dependencies.** The updater shim moves to Alpine 3.24.4; the web app takes
the minor and patch updates of its libraries (axios 1.21, ProseMirror,
ESLint 10.14, vue-tsc 3.3.14).

## On this update

- A patch release: automatic updates install it. No migration, no default
  change, no infrastructure change.
- `docker-compose.yml` no longer falls back to `latest` when `FH_TAG` is
  missing from `.env`: `docker compose` refuses to start and says so, instead
  of silently pulling the newest image. The in-app updater and `install.sh`
  write the line, so an instance set up or updated either way already has it.
  A hand-maintained `.env` without it needs `FH_TAG=v2.29.4` (or `latest`)
  added once.
- A scheduled task may now show **failed** where it showed green before. That
  is a failure that was already happening; its row says what failed and the
  Errors & alerts page has the detail.
- The desktop client 1.6.2 ships beside it (housekeeping only, no behaviour
  change; the 1.6.1 build keeps working).

# file:Heron v2.29.3

**Outgoing mail looks less like spam.** Mail servers greet each other with a
name, and file:Heron used the container's random id when the EHLO name was
left empty - a sign spam filters score. With the field empty it now uses the
domain of the From address. An EHLO name set under **Admin → Email &
notifications → Outgoing mail (SMTP)** is used as before.

**A From address that cannot work is refused.** With a mail server set up, a
From address at `fileheron.local`, another `.local` domain, `example.com` or a
name without a dot is refused when mail is sent, with an error that says why
(the page's test send shows it). Such mail failed the receiving server's
sender checks anyway.

**Unsubscribe by mail uses the right address.** The `List-Unsubscribe` header
of notification mails named the From address from the server's `.env` even
when the admin page set another one; it now names the one actually used.

## On this update

- A patch release: automatic updates install it. No migration, no host step,
  no default change, no infrastructure change.
- If mail stops after the update, check the From address on the **Outgoing
  mail (SMTP)** page: it is the placeholder case above.

---

# file:Heron v2.29.2

**A wrong password that locks an account no longer stalls the server.** The
sign-in attempt that locked an account sent its owner the lockout warning while
the account's database record was still held, and on MariaDB that made the
request wait 50 seconds. For those 50 seconds the server answered no one else
either - every page, download and upload waited - and the warning then went
missing from the mail log. Anyone could set it off by guessing passwords for an
existing account. The lock is now saved first, and the sign-in answers at once.
Update soon.

**Retry finishes the upload it retries.** Two fixes for large uploads, the ones
that resume after an interruption:

- Retry after a failed upload registered the file a second time. The data went
  into the first entry, while the second one stayed "uploading" on the share
  page and held back the email to the recipients until the cleanup of stalled
  uploads removed it. Retry now carries on with the same file.
- Once the server had refused an upload's authorisation (it expires after an
  hour, or the cleanup had already ended the file), every further Retry failed
  the same way. Now the next Retry starts that file afresh.

**Smaller fixes in the web app:**

- Text typed into a legal page or an email template just before clicking
  **Save** is saved too; the last keystrokes used to be lost.
- An invitation you send shows up under *Pending invites* at once, without
  reloading the page.
- A failed **Check now** for updates shows its error and time in the version
  card at once, not only after a reload.
- Screen readers: the logo upload, the backup file picker and the scheduled
  tasks' fields are announced by what they are (they were all called
  "Filter"); the sortable columns in *Sent* and *Received* are read as column
  headers again, with their sort order; the home page has a main heading.

**Desktop client 1.6.1 is released beside it** (see below).

## On this update

- A patch release: automatic updates install it. No migration, no host step,
  no default change.
- **Redis moves to 8.10.3** (a patch release of the same version). The updater
  recreates the Redis container with the app stopped - a few seconds - and
  Redis keeps its data. The database, ClamAV and tusd stay as they are, so
  there is no forced database backup. Where the updater cannot sync the
  infrastructure (local changes in the checkout, an override file, infra sync
  switched off) Redis stays on 8.10.2 until you run `git fetch --tags && git
  merge --ff-only v2.29.2 && docker compose up -d --no-deps redis`; the
  release works with either.
- The backend, worker and updater images run Python 3.15.2 (was 3.15.1), and
  the web app is built with Node.js 26.13.0.

## Desktop client 1.6.1

- The app carries setuptools 84.2.1, which fixes a low-rated flaw
  (GHSA-xmj3-9gf7-h52w) in how setuptools installs Python packages on Windows.
  The app never installs packages, so the flaw could not be reached through
  it; the update stops security scanners from flagging the `.exe`.
- The app carries Python 3.15.2 (was 3.15.1), the newest bug-fix release.
- Features and settings are unchanged.

---

# file:Heron v2.29.1

**A fix to the v2.29.0 update: the updater now recreates an infrastructure
container that does not carry the release's security settings.** v2.29.0 made
every service drop all Linux capabilities. The updater decided which of the
database, Redis, ClamAV and tusd to recreate by comparing the compose file in
the checkout with the release's - so on an install whose checkout already held
the new file before the update (pulled by hand, or a checkout that is also a
working copy), it compared the release with itself, and a container whose
image had not changed kept its old settings. On the reference install that was
tusd, still running with Docker's default capabilities after the update. The
updater now also reads each of those containers' capabilities, read-only root
and security options back from Docker and recreates the ones that differ from
the release, wherever the checkout is.

**`:latest` now verifies like the version tags.** Moving `:latest` re-wrapped
the backend image in a new index, so `cosign verify
ghcr.io/phoen-ix/fileheron-backend:latest` answered "no signatures found" even
though it served the signed image. `:latest` is now the signed image itself,
and the release workflow verifies all five `:latest` images before it publishes
a release. The updater never used `:latest`, so updates were not affected.

**Security: pyasn1 0.6.5 in the backend image.** 0.6.4 had four high-rated
advisories (CVE-2026-119194, -119195, -119196, -119197): crafted ASN.1 input
makes its decoder spend quadratic CPU time. In file:Heron only passkey
registration reads ASN.1 through it (an Android "android-key" attestation),
and registering a passkey needs a signed-in user who re-enters their password -
so the exposure was a signed-in user tying up a worker, not an outside attacker.

## On this update

- A patch release: automatic updates install it. No migration, no host step,
  no default change.
- An install that went to v2.29.0 the normal way recreates nothing. One whose
  checkout already held the v2.29.0 compose file recreates the containers that
  missed the capability settings - usually just tusd, a few seconds, and
  uploads in progress resume.
- The update's job log no longer fills with image download progress, so the
  lines saying what the updater decided stay in it.

# file:Heron v2.29.0

**The updater now checks who built an image before it runs it.** Every server
image published from this release on is signed when it is built (Sigstore
cosign, keyless, under the identity of this repository's release workflow on a
release tag). Before an Update, the updater-shim verifies that signature on the
updater image for the requested version and runs it by the verified digest; the
executor verifies the backend, worker, frontend and updater images the same way
before swapping anything. An image that is not signed by the release workflow is
refused and nothing changes. **Forks that publish their own images:** set
`SHIM_REQUIRE_SIGNATURE=false` in `.env` (you then trust your registry account
alone), or sign the same way and set `SHIM_SIGNER_IDENTITY_RE` if you renamed
the repository. See README › Upgrades › What the updater trusts.

**The shim now enforces two rules it used to leave to the web app.** An Update
never installs a version older than the one running - the shim asks Docker which
version the backend container is, not the request - and a Rollback returns only
to the version that was running before the last update, which the shim records
itself in a new root-owned directory, `data/updater-private/`, that the app
containers never see. The first Rollback after this update has no record yet and
is allowed with a warning.

**Every container now drops all Linux capabilities.** Each service adds back
only what its image needs to start, with the reason written next to it in
`docker-compose.yml`: the database, Redis and ClamAV need four or five to chown
their data and switch to their own user before they serve anything; nginx needs
four to bind port 80 and start its workers; the backend, worker and tusd never
run as root and get none. **The updater containers are hardened further:** the
shim keeps a single capability, runs on a read-only filesystem and under a
process limit; the executor runs with a minimal capability set,
`no-new-privileges`, a process limit and a memory limit. The executor also no longer writes through any path under
`data/updater/` that the app containers could have planted - it opens nothing
there that is not a regular file, writes only through exclusively created temp
files, and never falls back to writing in place - and the `.env` rewrite that
records the installed version is atomic now: `.env` is the one file no backup
restores.

**Infra images are pinned by digest.** `docker-compose.yml` names MariaDB,
Redis, ClamAV and tusd as `tag@sha256:…`, so a rebuild on Docker Hub arrives as
a Dependabot pull request instead of following silently. **On this update the
database, Redis, ClamAV and tusd are recreated** - their definitions changed
(the capability lists), and most hosts also run older builds of three of those
tags than the pinned ones (Docker Hub rebuilt them after the hosts pulled). The
updater backs the database up first, as for every database change, and the app
is stopped while the data layer restarts - a minute or two.

**No migration. Host step:** none where the updater can fast-forward your
checkout - it recreates the shim with its new definition at the end of the
update. Where it cannot (local changes, infra sync off, an override file), run
`git pull && docker compose up -d --no-deps updater-shim` afterwards; until then
the shim verifies signatures but does not bind rollbacks, and says so once in
its log. **Default move:** image signature verification is ON.

---

## Security

- The updater-shim and updater-executor pulled and ran registry images by tag,
  unsigned - every instance trusted the registry account absolutely. Both now
  verify a cosign signature from this repository's release workflow and pull by
  the verified digest. `server-release.yml` signs every image it publishes.
- The executor, which runs as root with the host checkout mounted, wrote its
  progress through a predictable temp file name and a symlink-following call,
  with an in-place fallback, into a directory the app containers can write.
  Every read there now refuses anything but a regular file and every write goes
  through a randomly named, exclusively created temp file; the fallback is gone.
- The "no downgrade" rule and the rollback target were enforced only by the web
  app, from files it owns. The shim enforces both itself.
- The `.env` rewrite that records the installed version was a truncate-then-
  write of the file holding every secret; it is an atomic replace now, and
  follows an operator's symlinked `.env` to its target.
- Every container ran with Docker's default fourteen capabilities. All of them
  now start with none and add back a measured minimum, so an exploited nginx or
  clamd no longer holds raw sockets, device creation or chroot for free.

## Updater

- `data/updater-private/` is new, root-owned, and the shim's alone: it holds
  the version that was running before the last successful update or rollback.
  If you move versions by hand and a Rollback is then refused, remove
  `data/updater-private/rollback_target.json` as root and retry.
- The shim container: `cap_drop: ALL` + `DAC_OVERRIDE`, read-only root
  filesystem, `/tmp` in memory, 64 processes, memory limit 256 MB (was 128 MB;
  the image now carries cosign and is about 200 MB).
- The executor container: `--cap-drop ALL` with the six capabilities it needs,
  `--security-opt no-new-privileges`, 256 processes, 512 MB
  (`UPDATER_EXECUTOR_MEM_LIMIT`).
- The update job's log and error text are size-capped on the way to the admin
  page.

---

# file:Heron v2.28.0

**The server now runs on Python 3.15.** The backend, worker and updater
containers move to Python 3.15.1, the newest Python version, which gets bug
fixes until about October 2028 and security fixes until October 2031. Nothing
changes in how file:Heron works.

**No migration, no host step, no default moves.** The database, Redis, ClamAV
and tusd versions are unchanged.

**Desktop client 1.6.0 is released beside it** (see below).

---

## Container images

- The backend, worker and updater-executor images run Python 3.15.1 (was
  3.14.9).
- Two libraries the server uses, hiredis and PyYAML, are not yet published
  ready-built for Python 3.15. The backend image now builds them in a separate
  build step, so the image you run still contains no compiler.

---

## Desktop client 1.6.0

- The app now carries Python 3.15, not 3.14 as the v2.25.3 notes announced.
  Until now it carried a Python from April 2025, for which no Windows security
  fixes were published any more.
- Python 3.15 does not run on **Windows 8.1**, so 1.6.0 needs **Windows 10 or
  newer**. On Windows 8.1, stay on 1.5.2.
- It no longer trusts the emSign root certificates, whose intermediate CA keys
  were compromised.

---

## Upgrading

This is a **minor** release, so automatic updates at the default *patch* scope
don't install it. Click **Update**.

---

# file:Heron v2.27.2

**Security fixes in image handling and trusted certificates.** The backend now
uses Pillow 13.0.0, which fixes 39 security vulnerabilities in Pillow's image
readers and writers. It also uses certifi 2026.10.23, which stops trusting the
emSign root certificates after their intermediate CA keys were compromised.
Update soon.

**No migration, no host step, no default moves.** Nothing changes in how
file:Heron works. The database, Redis, ClamAV and tusd versions are unchanged.

---

## Security

- **Pillow 13.0.0** (was 12.3.0). file:Heron uses Pillow to resize the logo an
  admin uploads for the desktop client. The fixed advisories include heap
  buffer overflows in the JPEG and TIFF decoders, multi-frame images that got
  around the decompression-bomb check, and small files that made opening an
  image loop or run out of memory (GHSA-78g4-xqwv-q3g8, CVE-2026-96636 and 37
  more).
- **certifi 2026.10.23** (was 2026.7.22) drops the emSign root CAs
  (PYSEC-2026-4320). The backend's outgoing HTTPS connections - SSO sign-in,
  webhooks, the release check, the leaked-password check - no longer accept
  certificates that chain to them.

---

## Container images

- The backend and updater-executor images run Python 3.14.9 (was 3.14.8), a
  patch release with security fixes.
- The frontend image runs nginx 1.31.8 (was 1.31.7, bug fixes) and is built with
  Node 26.12.1, a security release.
- The updater-shim image is built on Alpine 3.24.3 (was 3.24.2).
- The web app: Vue 3.5.44, Pinia 4.1.0 and Uppy 6.3.0 (patch and minor updates).

---

## Upgrading

Click **Update**. Automatic updates install it at any scope, patch included.

---

# file:Heron v2.27.1

**Security fixes in the web server.** The web app's container now runs nginx
1.31.7, which fixes five security vulnerabilities in nginx. Update soon.

**No migration, no host step, no default moves.** Nothing changes in how
file:Heron works. The database, Redis, ClamAV and tusd versions are unchanged.

---

## Container images

- The frontend image is built on nginx 1.31.7 (was 1.31.6). nginx 1.31.7 fixes
  CVE-2026-15176, CVE-2026-93479, CVE-2026-95101, CVE-2026-97629 and
  CVE-2026-97205: two buffer overflows, a use-after-free, a TLS session that
  could be forged, and an HTTP/3 request body that could bypass
  `client_max_body_size`.

---

## Upgrading

Click **Update**. Automatic updates install it at any scope, patch included.

---

# file:Heron v2.27.0

**Sign in with a passkey.** An admin can now let people sign in with a passkey
alone - no email, no password. It is **off by default**: switch it on under
**2FA enforcement** (`/admin/settings/twofa`).

**One migration** (`202610110001`, runs by itself on start). **No default
moves, no host step.** While passkey sign-in is off, nothing changes.

---

## Passkey sign-in

- The sign-in page offers **Sign in with a passkey**. The browser offers the
  passkeys it keeps for this site, and browsers that can also list them in the
  email field's suggestions.
- The passkey must verify you with a PIN, fingerprint or face, because nothing
  else is asked: the device and that check are the two factors.
- A passkey that fails to sign in never counts towards locking the account;
  attempts are limited per network address instead.

## A passkey counts as two-factor authentication

While passkey sign-in is on:

- Someone with a passkey and no authenticator app who signs in with their
  password finishes with the passkey (**Use your passkey**).
- After signing in with SSO, the second-factor page takes the passkey as well
  as the code.
- A passkey meets the two-factor policy: someone who must use two-factor
  authentication and already has a passkey is not asked to set up an
  authenticator app. Someone with neither still sets up the app first and can
  add a passkey afterwards.
- The admin user list and user page show **2FA on** for someone whose second
  factor is a passkey.

**The desktop app cannot use passkeys yet.** While passkey sign-in is on,
people whose only second factor is a passkey can sign in to the desktop app
only with an API token.

**Keep a second way in.** A passkey has no recovery codes. Someone who loses
their only passkey and has no authenticator app cannot sign in while passkey
sign-in is on; switching it off lets them in with their password again. The
account page reminds passkey owners to add a second passkey or an
authenticator app.

## Also

- The account page marks a passkey that can sign in on its own with **Signs
  in without a password**. Passkeys added before this version carry no mark
  but may still work.

## Upgrading

This is a **minor** release, so automatic updates at the default *patch* scope
don't install it. Click **Update**.

---

# file:Heron v2.26.0

**Folders keep their structure.** Drop a folder into a share, or pick one with
**Choose a folder**, and the share page, the public link page and
**Download all (ZIP)** keep its folders. Also two fixes: a share label that
could name a file still awaiting approval, and adding more than 1,000 files at
once.

**One migration** (`202610100001`, runs by itself on start). **No default
moves, no host step.** The desktop client is unchanged; it gets folder support
in its next release.

---

## Folders

- Drop a folder onto the upload area, or click **Choose a folder**. Every file
  keeps the folder it came from.
- The share page and the public link page list the files under one heading per
  folder.
- **Download all (ZIP)** recreates the folders. Two names that differ only in
  upper and lower case get a number, because Windows would treat them as one
  file.
- The admin **File history** shows each file's folder and finds files by
  folder name.
- The desktop client's **Save all** still saves the files side by side for now.

## Fixes

- **Share approval:** a share without a subject is labelled with its first
  file's name. That label could be the name of a file added after approval and
  still waiting for its own review, which recipients must not see yet. The
  label now always comes from an approved file.
- **Many files at once:** adding more than 1,000 files in one go failed, and
  none of them was registered with the share. They are now registered in
  batches, and recipients still get one notification.

## Upgrading

This is a **minor** release, so automatic updates at the default *patch* scope
don't install it. Click **Update**. A **Download all (ZIP)** that was paused
during the update starts again from the beginning once.

---

# file:Heron v2.25.3

**Up-to-date dependencies.** The server's libraries are refreshed to their
current releases, and the web app is now built with Node.js 26. Desktop client
**1.6.0** ships beside it and needs **Windows 10 or newer**.

**No migration, no host step, no default moves.** Nothing changes in how
file:Heron works. The database, Redis, ClamAV and tusd versions are unchanged.

---

## Server

- Updated libraries: FastAPI 0.143.0, pydantic 2.14.0, SQLAlchemy 2.1.4,
  httptools 0.9.0, websockets 17.2, dnspython 2.9.0 and smaller updates. No
  known vulnerability affected the previous versions.

## Web app

- Built with Node.js 26, the release line that becomes Node's long-term
  support version on 28 October. Node.js only builds the web app; a running
  installation does not run it.
- Updated libraries: Vite 8.3.4, Vue Router 5.4.0, vue-i18n 11.4.14 and
  smaller updates.

## Container images

- The backend image no longer contains curl: its health check now uses the
  image's own Python. If you ran curl inside the backend container
  (`docker compose exec backend curl ...`), run it on the host instead, for
  example `curl http://127.0.0.1:8000/api/health`.
- The updater containers pin the versions of their system packages, and the
  updater shim, the container that controls Docker, no longer carries curl.

## Desktop client 1.6.0

- The app now carries Python 3.14. Until now it carried a Python from April
  2025, for which no Windows security fixes were published any more.
- Python 3.14 does not run on **Windows 8.1**, so 1.6.0 needs **Windows 10 or
  newer**. On Windows 8.1, stay on 1.5.2.

---

## Upgrading

Click **Update**. Automatic updates install it at any scope, patch included.

---

# file:Heron v2.25.2

**Fixes from an audit of the code and of a running instance's logs.** Daily
scheduled tasks no longer run twice when the clocks go back (next: the night of
25 October). IMAP **Fetch now** works again. A browser tab left open across an
update no longer gets stuck. A short network outage no longer loses the mails
sent during it. **New: a session ends 30 days after its sign-in.**

**No migration, no host step. One default move:** sessions end 30 days after
sign-in (below). The desktop client stays at **1.5.2**.

---

## Sessions end 30 days after sign-in

- Until now, a browser tab left open stayed signed in indefinitely. Every
  refresh issued a new session token, and the notification bell refreshes every
  15 minutes.
- New setting **Session lifetime from sign-in (days)** at **Admin › People &
  access › Sessions › Policy**: default **30**, `0` = no limit. When it is reached, the next page
  load asks the user to sign in again. Their other sessions are not affected.
- **On the update:** anyone who signed in more than 30 days ago is asked to
  sign in again, in the desktop client too. To keep the old behaviour, set the
  value to `0`.

## Scheduled tasks and daylight saving time

- Six of the seven daily tasks run between 02:05 and 02:51. When the clocks go
  back that hour happens twice, and each of those tasks ran twice. When they go
  forward the hour does not exist, and a task in it ran every minute for most
  of the next hour (the 02:51 one up to 52 times).
- **Now** each runs once per day. A time that happens twice runs at its first
  occurrence; a time that does not exist runs one hour later.
- **Scheduled tasks** shows the right next run on those nights as well.

## IMAP: Fetch now

- **Fetch now** at **Admin › Email & notifications › Inbound mail (IMAP)**
  answered with an internal error whenever the mailbox was polled successfully,
  and mailed the admins an error alert. It works again.

## After an update

- A browser tab opened before an update kept the old version of the app. The
  next time it opened a page it had not shown yet, the click did nothing.
- **Now** such a tab reloads itself into the new version, at most once.
- The tab that ran the update reloads itself once the new version is up, and
  then says which version it is running.

## Mail during an outage

- A mail that could not be sent was retried for less than three minutes. In a
  network outage of a few minutes, every mail sent during it was lost.
- **Now** it is retried for almost two hours: after 10 seconds, then 1, 5, 15,
  30 and 60 minutes. The **Mail log** shows it as queued, with the attempts so
  far.

## Fewer false alerts

- **One failed IMAP poll** no longer alerts the admins. The next poll, five
  minutes later, usually works. The admins are alerted when the mailbox has not
  answered for 15 minutes. Wrong credentials and certificate problems are still
  reported at once.
- **One mail per failed task:** an admin who receives both operations alerts
  and error alerts by mail got the same failure twice. The error alert is now
  the mail; the operations alert stays in the bell.

## Secrets

- The person who answers a secret request could turn the answer into a link,
  which only the requester should ever read. When the request had a
  passphrase, opening that link caused an internal error. Answers can no longer
  be shared as a link, and any such link no longer opens.
- On an instance with more than 1,000 active secrets, the check that ends a
  secret nobody can read any more (its readers left the group or were disabled)
  never reached the newer ones. It now goes through all of them.

## Smaller fixes

- **Uploads:** finishing a resumable upload checks the size of the stored data
  against the size that was authorised before keeping it. This is a security
  hardening. A mismatch is refused and recorded in the audit log as
  `upload_size_mismatch`.
- **Database log:** every update and restart left a burst of "Aborted
  connection" warnings in MariaDB's log. The containers now open and close
  their database connections cleanly.

---

## Upgrading

Click **Update**. Automatic updates install it at any scope, patch included.

---

# file:Heron v2.25.1

**No more false "ClamAV unhealthy" alerts when the virus signatures update.**
Also: the README's architecture overview is up to date again.

**No migration, no default moves, no host step.** The desktop client stays at
**1.5.2**.

---

## A false antivirus alert

Admins could receive an **operations alert** "av_unhealthy - ClamAV ping
returned false" although the virus scanner was working.

- **Why:** once a day ClamAV downloads new signatures and switches over to
  them, and for several seconds during the switch it does not answer. The
  hourly health check asked exactly then on two days in a row, got no answer
  within its 5 seconds, and alerted at once.
- **Now:** a check that gets no answer tries again twice, 10 seconds apart, and
  alerts only when ClamAV still does not answer. A real outage is still
  reported in the same hourly run; the signature switch-over no longer is.
- Uploads were never affected: a scan that meets the switch-over retries.

## Documentation

- **README, Architecture:** the diagram and notes now show MariaDB 12.3 and
  Redis 8.10, tusd's hooks into the backend, the in-app updater, encryption at
  rest, the virus scan's ~2 GiB limit and the desktop client. The tech stack
  names the encryption library.
- A test of the admin policy pages no longer removes HTML comments with a
  regular expression (a code-scanning finding). The product is unaffected.

---

## Upgrading

Click **Update**. Automatic updates install it at any scope, patch included.

---

# file:Heron v2.25.0

**Encryption at rest: stored files can be kept encrypted, so backups, disk
images and the storage bucket hold no readable file contents.** Off by default.
Also: admins can unlock a locked-out account, the account page shows a pending
email change, and the admin Overview lists the latest settings changes. Desktop
client **1.5.2** ships alongside.

**One migration** (`202610030001`, runs by itself on start). **No default
moves**: encryption ships off. **tusd moves to 2.10.1**, which the update
applies by itself wherever it can update infrastructure (below). An empty
`FORWARDED_ALLOW_IPS=` in `.env` now means "any proxy" (below).

---

## Encryption at rest (off by default)

Turn it on at **Admin › Security & audit › Encryption at rest**. First tick that
you keep a safe copy of `.env`, then confirm with your password. README
§Encryption at rest has the details.

- **New uploads** are encrypted right after the virus scan, before anyone is
  told they are there. Until then they cannot be downloaded, as before.
- **Files already stored** are encrypted in the background, a few at a time, by
  the scheduled task `encrypt_existing_files` (every 10 minutes). The
  unencrypted copy is deleted an hour later. Inbound mail attachments are
  stored encrypted from the start.
- **Downloads work as before:** previews, resumed downloads, the desktop client
  and ZIP archives. A download paused at the moment its file gets encrypted
  starts once more from the beginning when resumed.
- **What it protects:** file contents in backups, offsite copies, disk images,
  a stolen disk and the S3 bucket. **What it does not protect against:** anyone
  who controls the server, because the key is kept beside the files.
- **Backups need `.env` to restore encrypted files.** The key comes from this
  instance's `JWT_SECRET` in `.env`, and backups deliberately do not contain
  `.env`. Keep a copy of `.env` somewhere safe and apart from the backups.
  `scripts/restore_validate.py` now decrypts a sample after a restore and says
  so when the key does not match.
- **Turning it off** also asks for your password. It stops encrypting new
  uploads; files already encrypted stay encrypted and keep working.
- **If a file cannot be encrypted** (for example, too little free space), it is
  stored unencrypted for now, recorded in the audit log, and tried again later.
  After three failures it is set aside for a day; **Try them again** on the
  page retries at once.
- **Rolling back to an earlier version is refused while encrypted files
  exist**, because earlier versions cannot read them. Decrypt first with
  `docker compose exec backend python scripts/decrypt_files_at_rest.py --turn-off --purge-now`.
- On a **versioned S3 bucket**, the replaced unencrypted objects stay as older
  versions until a lifecycle rule removes them.

## Admin pages

- **Unlock now:** a user locked out by too many wrong passwords shows
  **locked until** a time on their admin page, with an **Unlock now** button.
  The user list shows them as locked.
- **Recently changed settings** on the Admin overview: the latest settings
  changes, who made them, and a link to the page each was made on.
- **Branding & legal** is now two tabs, **Branding** and **Legal pages**.
  Addresses are unchanged.

## Your account

- **A pending email change** shows on the account page, with **Cancel change**.
- When an admin cancels someone's email change, the audit log now names the
  admin, not the user.

## Fixes

- **`FORWARDED_ALLOW_IPS`:** an empty value in `.env` reached the server as
  "trust no proxy", so behind a reverse proxy every user shared the proxy's
  address in the sign-in limits. An empty value now means `*`, as it already
  did in the development setup. A value you have set is unchanged.
- A long display name without spaces (such as an email address) made every
  page wider than a phone screen. It is now shortened with "…".
- While Redis is down, the alerts about failing checks (disk space, scheduled
  tasks, Redis itself) are no longer sent again on every run.
- Requests to SSO providers, the update check and webhook targets now refuse
  an oversized answer instead of reading it whole.
- **Status & updates** and **Scheduled tasks** load with a fixed, small number
  of database queries, and a notification to many people sends its live
  updates over one connection.

## For API clients

- **New routes:**
  - `GET` and `PUT /api/admin/settings/encryption`. The `PUT` needs the
    caller's `password` whenever it turns encryption on or off; turning it on
    also needs `acknowledge_key_custody: true`, or it answers `400
    ENCRYPTION_ACK_REQUIRED`.
  - `POST /api/admin/settings/encryption/retry-failed`.
  - `POST /api/admin/users/{id}/unlock`.
  - `GET /api/account/email`: the pending email change, or `null`.
  - `GET /api/admin/audit-log/settings-changes`.
- **`locked_until`** on the admin user payload, set while a lockout is in force.
- **`POST /api/admin/system/rollback`** answers `409
  ROLLBACK_BLOCKED_BY_ENCRYPTION` while encrypted files exist and the target
  version predates encryption.
- **New error code `FILE_UNREADABLE`** (500): an encrypted file that cannot be
  read.
- **New audit events:** `account_unlocked`, `encryption_at_rest_changed`,
  `file_encryption_deferred`, `file_encryption_failed`,
  `file_integrity_failed`.

## Desktop client 1.5.2

- Outlined buttons (Back, Open folder, Cancel, Discard, Settings) showed no
  text in the light theme. They do now.
- A translated message for an encrypted file the server cannot read.
- Updated libraries.

## Also

- **Updated components:** tusd 2.10.1 and Python 3.14.8 in the images, and
  library updates for the server and the web app (among them Uppy 6 and
  VueUse 15).

---

## Upgrading

Click **Update**. This is a minor release: automatic updates install it only if
you set them to minor or any release. Nothing changes until an admin turns
encryption on.

- **tusd 2.10.1:** the update recreates tusd wherever it can update
  infrastructure. Where it cannot (a modified or diverged checkout, an override
  file, `COMPOSE_FILE` set), the update log names the manual step; afterwards
  run `docker compose up -d --no-deps tusd`.
- **Before turning encryption on,** make sure a copy of `.env` is kept
  somewhere other than the backups.

---

# file:Heron v2.24.0

**Secrets: send a password, a key or any short text that can be read a set
number of times or until a date, and is then destroyed - and ask someone to
send you one.** Off by default. Desktop client **1.5.0** ships alongside, with
a Secrets tab.

**Two migrations** (`202610010001` and `202610020001`, run by themselves on
start). **No default moves**: secrets ship off. **No host step.** One
environment variable is no longer read, `PUBLIC_LINK_BASE_PATH` (below).

---

## Secrets (off by default)

Turn them on at **Admin › Sharing & files › Secrets › Policy**. A **Secrets**
link then appears in the header. README §Secrets has the details.

- **Sending:** the text (up to 10,000 characters, or **Generate a password**),
  an optional label, and the recipients - people and groups as for a share.
  If the policy allows it, also an email address without an account (each
  address is mailed its own link) or a link you pass on yourself.
- **Limits:** a number of views, an expiry, or both; whichever comes first
  ends the secret. Views can count per person or for everyone together, and
  with a group among the recipients also per recipient.
- **Passphrase (optional):** it is part of the encryption, so nobody can open
  the secret without it - not even the server's operator - and a lost one
  cannot be recovered.
- **The text is never in an email.** Recipients are told a secret is waiting
  and open it in file:Heron. Only the **Reveal** button uses a view: opening
  the page or a link costs nothing, so mail scanners that follow links cannot
  use it up. A wrong passphrase never uses a view.
- **Wrong passphrases:** they are slowed down. A link is locked for a while
  only when the wrong guesses come from several addresses, so one person
  guessing cannot lock out the real recipient. You can choose instead that too
  many wrong passphrases destroy the secret for that recipient.
- **When a secret ends** - views used, expired, or burned - its encrypted text,
  key and links are deleted from the database at once.
- **The sender** sees who viewed it and when, can **Burn now**, copy their links
  again, and replace or remove the link. Neither the sender nor an admin can
  read the text.

**Admin settings:**
- the on/off switch - turning it off stops new secrets, and those already sent
  stay readable until they end;
- who may send secrets (default everyone; a client reaches only the employees
  they are connected to);
- who may send them outside the organisation, to an address or as a link
  (default employees and admins, never a client);
- what wrong passphrases do (slow down and lock, or destroy after a number);
- the limits: most views (100), latest expiry (90 days), longest life
  (90 days, also for a secret with only a view limit).

The **Secrets** tab next to **Policy** lists every secret's details, with
**Burn now**, but never its text or links. An ended secret's record (label,
recipients, views) is kept 90 days, then removed; the period is under **Data
retention & storage**.

## Requesting a secret

Instead of sending, you can ask someone for a password: **Request a secret** on
the Secrets page.

- **The request:** say what you need (and an optional note), whom you ask
  (people, groups, addresses without an account, or a link), how long the
  request stays open, and how the answer may be read.
- **Answering:** the person asked types the secret into file:Heron, with a
  passphrase of their own if they like. Someone asked through an address or
  a link needs no account.
- **The first answer closes the request**, and every other link to it stops
  working. The answer arrives as a secret only you can open, and you are told
  in the app and by email.
- **Your passphrase (optional):** the answer is encrypted to it. Nobody, the
  server included, can open the answer without it, and nobody has to pass a
  passphrase to you.
- **Afterwards:** you can cancel an open request, copy its links again, and
  discard the answer unread. An unanswered request expires at its time and you
  are told.

Who may ask follows the same rules as who may send. Admins see every request
under **Secrets › Requests** and can cancel it.

## Desktop client 1.5.0

The desktop client gains a **Secrets** tab with received and sent secrets and
requests. It can send and request a secret, reveal one and answer a request.

- A revealed secret is masked until **Show**; **Copy** works while it is
  masked.
- The text is removed from the window when you leave the page.
- The tab appears only when the server runs this release with secrets
  switched on. Everything else still works with server v2.6.1 or newer.

## `PUBLIC_LINK_BASE_PATH` is no longer read

The public-link path is now fixed at `/d`, like the new `/s` (secrets) and
`/r` (requests).

- The web app only ever served `/d`, so a different value in `.env` produced
  links that led nowhere. An instance that had set it gets working links
  again.
- The variable is gone from `.env.example`; a leftover line in your `.env` is
  ignored and can be deleted.

## For API clients

- **New routes:**
  - `/api/secrets`, `/api/secret-requests`;
  - for link and address holders, `POST /api/public/secrets/peek` and
    `/reveal`, and `POST /api/public/secret-requests/peek` and `/answer`.
    The token always travels in the request body.
- **Six new token scopes:**
  - `secrets:send` (also used to answer a request);
  - `secrets:read` (details, never the text) and `secrets:reveal` (the text);
  - `secrets:manage`, `secrets:links` and `secrets:request`.

  Existing tokens limited to chosen scopes do not get them.
- **`/api/account/me`** has `secrets_enabled`, `can_send_secrets`,
  `can_send_secrets_external` and `secret_limits`.
- **A wrong passphrase answers `403`** with `SECRET_PASSPHRASE_INVALID` (or
  `SECRET_REQUEST_PASSPHRASE_INVALID` for the requester's own passphrase),
  never `401`.
- **New webhook events:** `secret_created`, `secret_viewed`, `secret_burned`,
  `secret_request_created`, `secret_request_answered`. Like the audit log,
  they carry no text, token or address.
- **New notification types:** `secret_received`, `secret_viewed`,
  `secret_ended`, `secret_requested`, `secret_request_update`.
- **Configuration backup:** importing one now also burns every active secret
  and cancels open requests, beside invalidating active shares. Secrets are
  never exported.

## Also

- **Security updates of two libraries:**
  - pyjwt 2.15.0 (CVE-2026-101918): a deeply nested token could crash the
    token parser instead of being refused;
  - urllib3 2.8.0 (CVE-2026-97687, -97688, -97689), used only by the S3
    storage backend.

---

## Upgrading

Click **Update**. This is a minor release: automatic updates install it only if
you set them to minor or any release. Nothing changes until an admin turns
secrets on.

---

# file:Heron v2.23.2

**Confirming your password now happens in a popup**, the way the Update button
already did, instead of in a password field on the page.

**No migration, no default move, no host step.** No desktop client release.

---

## What changes

Eight actions ask for your own password before they run. Each opened a
password field inside the page; they now all open the same popup, like
**Update** does:

- turning automatic updates on, or changing them while they are on;
- exporting and importing a configuration backup. For import, the popup is
  also the warning: the separate "are you sure" dialog and the password are
  now one step;
- creating an API token (your own, or one for another user);
- adding a passkey. After the password, your browser's own passkey prompt
  follows as before;
- erasing a user (the last step);
- testing SMTP or IMAP against a different server while using the saved
  password.

A wrong password is shown inside the popup, which stays open. **Esc** or
**Cancel** closes it.

Unchanged: signing in, changing your password or email address, and the
two-factor pages that also ask for a code.

---

## Upgrading

Click **Update**, or let automatic updates install it: it is a patch release.

---

# file:Heron v2.23.1

**Emails from file:Heron are no longer malformed**, **nightly backups can now
be read only by their owner**, and **one malformed key at your identity
provider no longer breaks SSO sign-in.**

**No migration, no default move.** One optional host step (below). No desktop
client release.

---

## What changes

- **Emails:** every email file:Heron sent had a broken sender line. The colon
  in "file:Heron" made `From:` read as a group of addresses rather than one
  sender. The emails also had no Date and no Message-ID. Some mail servers,
  Gmail among them, reject mail like that, and spam filters score it down.
  Emails now carry a correct sender, a date and a message ID, and mark
  themselves as automatic so out-of-office replies do not answer them. This
  covers every email: sign-in and password mails, share notifications,
  alerts.
- **Operations alerts** name their reason in the subject, so they no longer
  all land in one conversation. An update or rollback alert now shows the
  release, who started it, when, and the running version. The plain-text
  part links to the admin area like the HTML part does.
- `scripts/backup.sh` now creates each backup folder as 0700 and its files as
  0600, like the backups the updater takes before an update. Until now
  `db.sql` - every password hash, every email address and the encrypted
  secrets - and `files.tar.gz` were 0644 in a 0755 folder, so any local
  account on the server could read them.
- If the updater has to create the `backups/` folder itself, it now creates it
  0700 instead of 0755.
- **SSO:** if your identity provider's published key list contained one key
  file:Heron could not read, every sign-in through that provider failed. That
  key is now skipped (and logged) and the others still work. The JWT library
  is updated to pyjwt 2.14.0, which fixes the same problem and other security
  issues (CVE-2026-102274).
- Code-scanning cleanup: the remaining findings were in test code, or turned
  out not to be defects. Nothing else changes in how file:Heron behaves.

The in-app update brings the new `backup.sh` with the checkout wherever it can
update the checkout; where it cannot, the update log says so and names the
command. The next nightly backup after that is owner-only.

## Backups taken before this release

Older backups keep their old modes. To tighten them, run this in the install
directory as the user that owns `backups/`:

```
chmod 700 backups backups/20*/
chmod 600 backups/20*/*
```

---

## Upgrading

Click **Update**, or let automatic updates install it: it is a patch release.

---

# file:Heron v2.23.0

**A big upload no longer fails because its share expired, a share's expiry
starts when its files are ready, and recipients are emailed only once the
download actually works.**

**One migration** (`202609280003`, runs by itself on start). **No default
moves.** No host step. No desktop client release.

---

## Why a big upload could fail

The hourly cleanup expired a share even while a file was still being uploaded
into it. The upload kept running and was refused only after its last byte - a
20 GB transfer lost at the very end. On top of that, "1 hour" counted from the
moment you clicked, so a long upload used up the share's time.

## What changes

- **No expiry during an upload.** A share is not expired while an upload into
  it is still making progress. An upload that has stopped moving no longer
  holds it, so an abandoned transfer cannot keep a share alive. This also
  covers the desktop client and API clients.
- **Presets count from "ready".** "1 hour", "7 days" and the other presets
  start when the files can be downloaded, not when you click. Until then the
  new-share form, the share page, the share list and the public link page show
  "1 hour after the files are ready". A date and time you type stays exact,
  and changing the expiry on the share page replaces the preset.
- **Emails only when the download works.** Recipients - and addresses emailed
  the link - hear about a share only after the upload and the virus scan are
  done, so the link never answers "scan in progress". The email goes out right
  after the scan finishes. "Files added" emails wait the same way and never
  arrive before the share's own announcement.

One visible difference: for files under 2 GB the recipient email now arrives
after the virus scan, usually a few seconds later than before. Larger files are
not scanned (as before) and are announced as soon as they have landed.

## For API clients

- `POST /api/shares`: optional `expires_in_sec` - the share lives that long
  after its files are ready. Send `expires_at: null` with it; sending both is a
  422. A client that sends only `expires_at` keeps the exact-time behaviour.
- The share payload, the share list and the public link metadata carry
  `expires_in_sec`; while it is set, `expires_at` is `null` because the clock
  has not started. A share created this way shows no expiry in the desktop
  client until its files are ready.

---

## Upgrading

Click **Update**. This is a minor release: automatic updates install it only if
you set them to minor or any release.

---

# file:Heron v2.22.1

**Public links are no longer described as "shown once".** You can always copy
a share's public link again from the share's page.

**No migration, no default move, no host step.** No desktop client release.

---

## What changes

- After **Create + send**, the link box read "Public link (shown once) - Copy
  this URL now - it won't be shown again". That was not true: every link's
  address is stored, and the share's page shows it to its owner and to admins,
  with **Copy** and a **QR code**, for as long as the link exists. The box now
  says so.
- Creating a link on the share's page no longer opens a one-time box with "It
  will not be shown again" and an "I've saved the URL" button. The new link
  appears straight away in the normal **Public link** panel.
- Only a very old link, created before addresses were stored, cannot be shown
  again; the panel says so and suggests revoking it and creating a new one, as
  before.

API tokens and webhook signing secrets really are shown only once and keep
that warning.

---

## Upgrading

Click **Update**, or let automatic updates install it: it is a patch release.

---

# file:Heron v2.22.0

**An address without an account no longer dead-ends the new-share form, and
the sender decides whether it is emailed the download link.**

**One migration** (`202609280002`, runs by itself on start). **No default
moves.** No host step. No desktop client release.

---

## The recipient field says what you can actually do

In v2.21.0, typing an address that has no account, while **Recipients without
an account** is off, led in a circle: the hint said to attach a public link, and
after you did, the form still would not send and told you to "choose it from the
list" - which that address can never be. Now:

- The hint and the list above **Create + send** say what is possible: clear the
  field and send the public link yourself. Admins also get a link to the
  **Recipients without an account** switch.
- A **Clear** button next to the hint empties the field in one click.
- The typed address still stops the share from being sent until you clear it,
  so an address is never silently dropped.

## The sender decides whether the link is emailed

With **Recipients without an account** turned on, adding such an address now
shows **Email the download link to these addresses** (ticked by default).
Untick it to only record the address and send the link yourself.

This used to follow **Notify recipient(s) by email**, so keeping a share quiet
for colleagues also silently withheld the link from the outside address. That
box now covers recipients with an account only. The share page says **link
emailed** or **not emailed - send the link yourself** next to the addresses.

## For API clients

- `POST /api/shares`: optional `email_external_link` (default `true`, what
  v2.21.0 did). `false` records `recipients.emails` and mails none of them. It no
  longer depends on `notify_recipients`.
- The share payload has `external_recipients_emailed`.

---

## Upgrading

Click **Update**. This is a minor release: automatic updates install it only if
you set them to minor or any release.

---

# file:Heron v2.21.0

**The new-share form says why it cannot be sent yet.** Plus, off by default:
sending a share to an email address that has no account, by emailing it the
share's public link. And for share approval, a public link now counts as
leaving the organisation.

**One migration** (`202609280001`, runs by itself on start). **No default
moves.** **One behaviour change for share approval with the scope *outbound to
clients*** (see below). No host step. No desktop client release.

---

## Why "Create + send" is grey

The button used to turn grey with nothing on the page saying why. The most
common cause: an address typed into **Recipients** but never picked from the
list is not a recipient, and the list could not even show "No matches.". A
short list above the button now names everything that is missing - no file
yet, no recipient or public link, text typed into Recipients but not picked,
no expiry - and the button is enabled only when that list is empty. The
recipient field also says so directly: "isn't added yet", or "No one you can
send to has this address".

## Recipients without an account (off by default)

Turn it on at **Admin › Sharing › Public links › Recipients without an
account**.

- Anyone allowed to create public links can type an address that matches no one
  and pick **Send a download link to …**. The share's public link is switched on
  (it has to be), and the address is emailed that link once the files have
  landed - after approval, if the share needs it. No account is created.
- **The link's password is never in the email**; the sender passes it on. Everyone
  emailed shares the one link and its download counter.
- The link is masked in the mail log and cannot be resent from there, like a
  password-reset link.
- The addresses show on the share page for the sender, admins and approvers,
  and are forgotten by the daily cleanup once the share ends. The mail log keeps
  the record of the send for its own retention window.
- A second switch, **Ask the sender whether to also invite them**, adds a
  question to the form: invite each such address as a client account (unticked
  by default). The link goes out either way; a failed invite never undoes the
  share.

## Share approval: a public link leaves the organisation

**Only if share approval is on with the scope *outbound to clients*.** That
scope holds shares that leave the organisation, but it only looked at
recipients: a share whose audience was a public link went live without review.
Now:

- A share created **with a public link**, or to an address without an account,
  is held like one addressed to a client.
- **Attaching a public link later** to a live share that this policy would hold
  needs an admin (`409 APPROVAL_REQUIRED`). An approver whose own shares are
  exempt can still attach one to their own share.

Shares already live are not re-checked; only a link attached from now on is.

## For API clients

- `POST /api/shares`: optional `recipients.emails` (up to 20 addresses). Refused
  with `403 EXTERNAL_RECIPIENTS_DISABLED` while the switch is off, and with
  `400 EXTERNAL_RECIPIENT_NEEDS_LINK` without `public_link`. The public-link
  policy applies as for any link.
- The share payload has `external_recipients` (empty unless the caller may see
  the full recipient list); `/api/account/me` has `can_share_external` and
  `offer_invite_on_external`.
- `GET`/`PUT /api/admin/settings/public-links/policy` carry
  `external_recipients_enabled` and `external_recipients_offer_invite`; both are
  optional on the `PUT` (left out = unchanged).
- `POST /api/shares/{id}/public-link` can now answer `409 APPROVAL_REQUIRED` for a
  share that was never held, under the scope above.

---

## Upgrading

Click **Update**. This is a minor release: automatic updates install it only if
you set them to minor or any release. Nothing changes until an admin turns the
new switches on, except the approval behaviour above.

---

# file:Heron v2.20.1

**The admin search finds the update settings again.** Searching the admin
Overview for "updates" or "release API URL" opened the General page, which has
not held those settings since they moved; both results now open **Status &
updates** at the updates card.

**No migration, no default move, no host step.** No desktop client release.

---

## Upgrading

Click **Update**, or let automatic updates install it if you turned them on:
it is a patch release.

---

# file:Heron v2.20.0

**Automatic updates, off by default.** Turn them on under **Status & updates**
and file:Heron installs new releases by itself, at a time you choose, the same
careful way a postponed update runs: new transfers pause, running ones finish,
the database is backed up and the app restarts.

**No migration, no default move, no host step.** Nothing changes until an admin
turns automatic updates on. No desktop client release.

---

## What changes

- **Automatic updates** (Status & updates). Choose which releases install
  themselves - **patch releases only** (the default, e.g. v2.19.1 → v2.19.2),
  patch and minor, or any newer release - and how long a release must have been
  public first (**24 hours** by default, so a quick follow-up fix can come out
  first). Releases outside your choice are still announced; install those with
  **Update** as before.
- **It asks for your password.** Turning automatic updates on, or widening them
  while they are on, needs your password, because they install releases without
  anyone entering it. Turning them off never asks.
- **Its own scheduled task.** `auto_update` runs daily at **03:30** (site time).
  Change its time, pause it or run it now on **Scheduled tasks**. The update card
  shows what it will install and when.
- **How it installs.** Exactly like **Postpone**: new transfers pause, running ones
  finish (at most the drain wait), then the update runs with your usual
  pre-update backup setting. It waits if an update is already running or
  pending, and never starts while you have turned maintenance mode on yourself.
- **You hear how it went.** Admins get an alert when an automatic update is
  scheduled and another when it ends. This also applies to updates you
  postponed, which used to finish silently. The audit log records
  `update_auto_scheduled`, `update_completed` and `update_failed`.
- **No retry loop.** A release whose automatic install fails or is rolled back
  is not retried automatically; a newer release, or a manual **Update**, still
  works. The update card names the release it skipped.

## For API clients

- New `GET` / `PUT /api/admin/settings/auto-update`. The `PUT` requires the
  caller's `password` when it turns automatic updates on or changes them while
  they are on; a wrong or missing one answers `403 INVALID_PASSWORD`.
- In `GET /api/admin/system/transfer-activity`, `pending_update.requested_by_id`
  is `null` for an update the automatic updater scheduled, and a new `origin`
  field says `admin` or `auto`.

---

## Upgrading

Click **Update**. Automatic updates stay off until you turn them on.

---

# file:Heron v2.19.2

**The updater's helper container now stops at once.** Every update ended with
a 10-second wait while Docker stopped the old updater-shim, which ignored the
stop signal until Docker killed it. It now exits immediately. The app was never
affected: this happened after the update had already finished.

**No migration, no default move, no host step.** No desktop client release.

---

## Upgrading

Click **Update**. This update still has to stop the old helper, so its last
step takes 10 seconds one more time; updates after it do not.

---

# file:Heron v2.19.1

**Updates keep the app down for less time.** An update that upgrades the
database or Redis now stops the app only while those two are recreated, and the
backend stops within seconds instead of waiting on open browser connections.
On the v2.19.0 update these two accounted for about 42 of the 70 seconds the app
was down.

**No migration, no default move, no host step.** No desktop client release.

---

## What changes

- **ClamAV and tusd are recreated after the new version is up**, while it
  serves requests. Neither is needed to answer a request and a failure of
  either only adds a warning, so the app no longer waits on ClamAV's start -
  22 seconds on the v2.19.0 update, minutes when ClamAV has to download its
  signatures first. The Update dialog shows the step as "Upgrading ClamAV and
  tusd…" and reports the update finished only after it. The database and Redis
  are still recreated first, with the app stopped, exactly as before.
- **The backend stops within 5 seconds.** It used to wait for every open
  connection to close, and the notification bell and the admin status page
  each hold one for up to 60 seconds, so any restart took whatever an open
  browser tab had left. Requests still running after 5 seconds are cut off, as
  Docker's kill did before. This shortens every backend restart, including the
  swap every update does.

## Upgrading

Click **Update**. This release changes no infra service, so the update only
swaps the app. It still stops the running v2.19.0 backend, which does not have
the 5-second bound yet, so that one stop may take up to 10 seconds. Updates
after this one get both improvements.

If you run the backend with your own `command:` override, add
`--timeout-graceful-shutdown 5` to it. The image's default command carries it.

---

# file:Heron v2.19.0

**The in-app Update now upgrades the database, Redis, ClamAV and tusd itself,
and backs up the database first.** This release is the first to use it:
**MariaDB 11 → 12.3 LTS, Redis 7 → 8.10, ClamAV 1.5.4**, with no host step.

**No migration. Two default moves**, both on the updater: an update now backs
up the database before a database upgrade, and brings changed infra services to
the release. Both are settings (below). No desktop client release.

---

## What this update does on your server

Clicking **Update** runs these steps; nothing on the host changes before the
backup has succeeded:

1. Checks which infra services the release changes. For this release: the
   database, Redis and ClamAV. tusd stays as it is.
2. Pulls the new images.
3. **Backs up MariaDB and Redis** to `backups/pre-update/<date>_<from>-to-<to>/`
   in your checkout. It happens anyway here, because the release upgrades the
   database. A failed backup stops the update with nothing changed. It needs
   free disk space of about 1.2× the database plus 1 GiB.
4. **Fast-forwards your checkout** (`/opt/fileHeron`) to the release with
   `git merge --ff-only`, as the checkout's owner. `docker-compose.yml`,
   `docker/` and `scripts/` then match the release.
5. Recreates the database, Redis and ClamAV one at a time, each waiting for its
   health check. **The app is down meanwhile**: backend and worker are stopped
   while MariaDB upgrades its data files (`MARIADB_AUTO_UPGRADE`). That takes
   about a minute on a typical instance.
6. Starts the new app, as every update does.

**A MariaDB major upgrade cannot be undone in place.** If the database or Redis
does not come back healthy, the update stops, the old app is started again,
and the job names the backup. README › *Restoring a pre-update backup* has the
steps. A plain **Roll back** afterwards returns the app only; the database
stays on 12.3.

## When the infra step is skipped

The app update still runs, and the job log shows a warning with this manual
command:

```bash
git fetch --tags && git merge --ff-only v2.19.0 \
  && docker compose up -d --no-deps db redis clamav tusd
```

It skips in these cases:

- the checkout has local edits to files this release changes, or has diverged
  from it;
- a `docker-compose.override.yml` exists, or `.env` sets `COMPOSE_FILE`;
- the install is not a git clone, or is a shallow one;
- the release's compose file needs a variable your `.env` lacks.

Keep site settings in `.env`, not in `docker-compose.yml`, so later releases can
update it.

## New settings (Admin › Status & updates)

| setting | default |
|---|---|
| Back up the database before updating (pre-checked) | on |
| Always back up when the release upgrades the database | on |
| Pre-update backups to keep | 3 |
| Delete pre-update backups older than (days) | 30 (the newest is always kept) |
| Let updates upgrade db, Redis, ClamAV and tusd | on |

The Update dialog gains a **"Back up database first"** checkbox, starting from
the setting. **For this update you still see the old dialog**, without the box.
The new updater backs up anyway because the database changes. Its progress
shows in the dialog's log, including any warning. Pre-update backups are
separate from the nightly `scripts/backup.sh`: they are not counted by its
retention, not drilled and not pushed to restic.

## Also in this release

- `scripts/restore.sh` restores a pre-update backup (database + Redis) without
  touching `data/files`. Before, a backup without the file archives wiped
  `data/files` and then failed on the missing tarball. The script now checks
  what a backup holds before asking anything.
- **`.env` created from the shipped example:** `TEST_ACCOUNT_DISPLAY_NAME=Test
  User` was unquoted. That line made `backup.sh`, `restore.sh`, `deploy.sh`,
  `rollback.sh` and the restore drill stop at once with "User: command not
  found". The example is fixed. **Check your `.env`**, and quote the value if the
  line is there:
  `TEST_ACCOUNT_DISPLAY_NAME="Test User"`.
- The restore drill honours a caller's `FH_TAG` over `.env`; it used to drill
  whatever version `.env` named.
- The container base images are pinned to exact versions (Python 3.14.7,
  Node 24.21.0, nginx 1.31.6, Alpine 3.24.2), so a rebuild gives the same image.

## Host notes

- **Nothing is required** when the updater can sync (see above). Your host
  Traefik config is unaffected. `scripts/ops/` units have not changed.
- During the fast-forward, git may warn `unable to unlink
  'data/redis/.gitkeep': Permission denied`. That is harmless: the file is no
  longer tracked, and Redis 8 needs that directory free of unknown files.

# file:Heron v2.18.0

**Security release: a password-reset link could be mailed to a lookalike address.
Also: the update banner never offers an older version, a fresh install's setup
wizard needs a one-time token, and a backup that missed its configured offsite
copy now fails.** Plus about thirty smaller fixes, most of them in the web app.

**One migration** (`202609240001`, runs by itself on start). **No default moves.**
**No host step** for the app itself; the two optional ones are under
Host notes below. Desktop client **1.4.6** ships alongside, with its own
notes.

---

## Password-reset links went to lookalike addresses

The database compared email addresses ignoring case **and accents**, so
`victim@exämple.com` matched the account `victim@example.com`. A password-reset
request naming the lookalike found the real account and mailed its reset link
to the address **as typed**, which was the lookalike. Anyone who registers such
a domain could reset the password of any account without enrolled two-factor
authentication, admin accounts included. The lockout warning, SSO account
linking, the inbound-mail sender check and the unsubscribe footer relied on the
same loose match.

Fixed on two levels:

- The migration switches `users.email` and `invite_tokens.email` to exact
  (binary) comparison. It lowercases stored addresses first, so no existing
  account becomes unreachable.
- Every lookup of an address someone else typed is re-checked for an exact
  match, and reset and lockout mail always goes to the address on the account.

**Checking whether it was used on your instance:** Admin › Mail log lists
every password-reset email with its recipient. A reset mail whose recipient
differs from the account's address only in accents or lookalike characters
is the sign.

## Updates only move forward

The banner showed the newest release by **publication date**, and any version
that differed from the running one counted as an update. An older release
could therefore be offered, emailed to every admin, and applied by the Update
button. That happened when a backport was published after a newer release, or
when the host had been upgraded by hand before the daily check ran. The banner
and the email now appear only for a strictly newer version. `POST
/api/admin/system/update` refuses an older target with **`409
DOWNGRADE_REFUSED`**; **Roll back** remains the way to an earlier version.

A failed update on an install that still runs the shipped `FH_TAG=latest` rolled
itself back correctly but reported **"auto-rollback FAILED"**. It now reports
the rollback as a rollback.

## The setup wizard asks for a one-time token (new installs)

`install.sh` starts the stack behind your proxy before you open `/setup`, and
the wizard used to accept the first visitor as the first admin. `install.sh`
now writes a random `SETUP_TOKEN` to `.env` and prints a
`/setup?token=...` link. The wizard refuses the admin account without that
token (`403 SETUP_TOKEN_INVALID`), and asks for it only if the link lost it.
**Instances that are already set up never ask**, and a manual install that
leaves `SETUP_TOKEN` empty keeps the open wizard.

## A backup that missed its offsite copy now fails

With `BACKUP_RESTIC_REPO` set but no password, or `restic` not installed,
`scripts/backup.sh` printed one line and **exited 0**. The failure alert never
fired, and the offsite copy you believed existed did not. That case now **exits
1** after the local backup is complete. So does a restic push that fails, which
previously also skipped local retention, leaving an extra full copy of `data/`
on the disk every night of the outage. Without a repository configured, the
script prints a one-line "local-only" notice and still succeeds.

## Web app

- **Admin › Users, pending invites: "Copy link" is now "New link".** It always
  created a *new* invite link, which silently broke the one already emailed. On
  plain-HTTP installs, where the browser has no clipboard access, nobody was
  left with a working link. It now asks first, says the emailed link stops
  working, and shows the new link in a field you can copy from.
- **On phones, the user menu has Sent, Received, Approvals and New share.** The
  header navigation is hidden below 720 px, so a recipient on a phone had no way
  to reach their inbox.
- **Leaving a page during an upload now asks first.** Navigating away discarded
  resumable uploads on the server.
- **On phones, pages no longer scroll sideways.** A wide table widened the whole
  page, header and filters included; tables now scroll within their own box, and
  the admin inbox filters and the scan-guard form wrap. Action buttons in admin
  tables (Sessions, API tokens, Blocked sources, Quarantine, SSO providers) line
  up with their row again.
- Files uploaded late (a Retry, or the successful part of a partly failed batch)
  are now added to the share, announced and audited like the rest. Finished rows
  no longer offer "Remove", which only hid the row.
- Clearing an expiry date field no longer means "never expires", which could
  create a permanent API token behind a highlighted "90 days".
- Lists: the share list and File history no longer repeat or skip rows between
  pages. The default sort column can be reversed. The inbox "Sender" column no
  longer sorts by date.
- The two-factor page shows errors instead of loading forever, and Account no
  longer reads "2FA is off" when the status could not be loaded. The
  forgot-password page reports rate limits and server errors.
- API tokens: a failed revoke is reported, and a failed load no longer reads
  "No API tokens yet".
- `/admin/sessions` and Sign-in policies › Email change showed their page
  heading twice. Session lists name Android and iPhone correctly (they read
  "Linux" and "macOS").
- The admin area no longer reloads its whole layout on every click.
- Counts use proper singular/plural forms in English and German.
- A duplicate passkey is named as such; other browser passkey errors show
  their own message.
- The web app uses the server's upload endpoint, so a non-default
  `TUS_PUBLIC_BASE` is honoured.

## Server

- An account locked by wrong **recovery codes** is now audited and warned by
  email, like one locked by wrong passwords or codes.
- The nginx `/api/` route streams downloads instead of buffering them into
  the frontend container. This matters only if you point clients at port 8080
  instead of your reverse proxy.
- The updater-shim now reports its own health. `docker compose ps` shows it as
  unhealthy if it hangs, while a running update, which can take up to 20 minutes,
  keeps it healthy. See the host notes.

## Host notes

- **Nothing is required.** The migration runs on start. The in-app Roll back
  across it is safe: the columns stay exact, which older versions only compare
  more strictly.
- The **backup change** is in `scripts/`, which runs from your checkout. It
  applies after a `git pull` on the host.
- The **updater-shim health check** is defined in `docker-compose.yml`. It
  appears once your checkout has the new file (`git pull`) and the shim is
  recreated. The next in-app update does that at the end of its run, or you
  can run `docker compose up -d updater-shim`.

# file:Heron v2.17.2

**Hotfix for v2.17.1: the admin sidebar showed nothing but "Overview".** The six
sections and their pages were missing from the sidebar on desktop; every page was
still reachable from the Overview's cards and by URL, and on a phone the sidebar was
complete. Nothing else changed. No migration, no host step, no defaults move.

---

## What went wrong

A conditional added to the sidebar's Overview link took over the branch that renders
the sections beneath it, so at desktop width the categories were never drawn. No test
mounted the sidebar itself: the collapse logic was tested through a bare harness and
the section list through its data file, but not the template that joins them. That
test exists now and renders the sidebar at both widths.

# file:Heron v2.17.1

*v2.17.0 was tagged but never published: its release run stopped at the dependency
audit on three fresh CVEs in `anyio` 4.14.1, so no v2.17.0 images exist. This release
is that work plus `anyio` 4.14.2.*

**The admin area has a new map. Six task-based sections replace the four that had
grown one entry per release, every page has a clickable breadcrumb and one name,
`/admin` opens an Overview with a search box that finds any setting, and the
"Advanced" grab-bag is gone - its settings now live on the page of the thing they
tune. Not one URL changed.**

No migration, no host step, no defaults move. Every bookmark, email link and
notification link keeps working; what moved is where things appear, not where they
are. The only dependency change is `anyio` 4.14.1 → 4.14.2 (CVE-2026-63374,
CVE-2026-64847, CVE-2026-63349).

---

## Why

The admin sidebar had 32 links in four folders. Eighteen of them were settings
pages, mixed in with logs and lists, and the "System" folder alone held fourteen
entries - everything shipped in the last twenty releases had been appended there.
Four pairs of neighbours differed by one word ("Quarantine" / "Quarantine alerts",
"API tokens" / "Token policy", "Error log" / "Error alerts", "Scan guard" /
"Blocked sources"), six settings pages had three or fewer fields, and "Advanced"
held 42 knobs in eleven groups, three of them editable on a second page as well.

## The new sidebar

| Section | Pages |
|---|---|
| **People & access** | Users · Groups · Sessions [Active \| Policy] · API tokens [Tokens \| Policy] · SSO providers · 2FA enforcement · Sign-in policies [Passwords & brute force \| Email change] |
| **Sharing & files** | File history · Quarantine [Files \| Alerts & scanner] · Share approval · Public links · Files & transfers · Analytics |
| **Email & notifications** | Inbox · Mail log · Outgoing mail (SMTP) · Inbound mail (IMAP) · Email templates · Webhooks |
| **Security & audit** | Blocked sources [Blocks & allowlist \| Auto-block rules (Scan guard)] · Anomaly detection · Audit log |
| **Site & appearance** | General · Branding & legal |
| **System** | Status & updates · Scheduled tasks · Errors & alerts [Log \| Alerts] · Maintenance mode · Backup & restore · Data retention & storage |

A policy and the thing it controls are now **tabs on one page** instead of two
neighbours: the quarantine list and its alert toggle, the token inventory and the
token policy, the error log and the alert settings, the blocked sources and the
scan guard's rules. Each tab keeps the URL it always had, so a link to
`/admin/settings/scan-guard` still opens exactly that - as the second tab of
Blocked sources.

**Blocked sources is the page and the scan guard is a tab inside it**, not the
other way round: in an incident the word in your head is "block", and the guard
ships switched off.

## The Overview

`/admin` used to redirect to Users. It is now a landing page with three things:
what needs attention right now (unread inbox mail, quarantined files, live blocks,
failed tasks in the last day, and pending approvals if you are an approver), a
**"Find a setting"** box that searches every page, tab, section and field - type
"cooldown", "timezone" or "HIBP" and it takes you to the control - and every admin
page as cards.

## Where things went

Every setting that left the Advanced page or the General page is on the page of
its task. The old paths still open; this is the map for the day you look for
something in the old place.

| Setting | Was | Now |
|---|---|---|
| Access-token and refresh-token lifetime, sessions per user | Advanced › Sessions & authentication | Sessions › **Policy** |
| Account lockout, per-address sign-in and registration limits | Advanced › Rate limits & lockout | Sign-in policies › **Passwords & brute force** |
| Have I Been Pwned check | Advanced › Security | Sign-in policies › **Passwords & brute force** |
| Public-link password attempts, window, lockout | Advanced › Rate limits & lockout | **Public links** |
| Direct-upload size cap; signed-URL lifetime; resume credit | Advanced › Uploads / Downloads | **Files & transfers** |
| Share defaults; file preview | General | **Files & transfers** |
| Anomaly thresholds | Advanced › Anomaly detection | **Anomaly detection** (its own page) |
| Release API URL | General › Updates | **Status & updates** |
| Postponed-update drain wait | Advanced › Updates | **Status & updates** |
| Application name | Advanced › Branding | **Branding & legal** |
| Scan capture rate for the error log | Advanced › Errors & alerts | **Errors & alerts › Alerts** |
| Retention windows, low-disk thresholds | Advanced | **Data retention & storage** (same URL) |

Email change is the second tab of Sign-in policies. The alert cooldown, the hourly
alert cap and the error-log retention were editable both on Errors & alerts and on
Advanced; they are on Errors & alerts only now.

## Smaller things that were wrong

- **Three Advanced settings showed their internal key instead of a name** (the
  public-link attempt retention, the block-history retention and the download
  resume credit). They have labels and help text in both languages now.
- **Changing the error-log scan capture rate took up to a minute to apply** when
  done from Advanced, because that page did not reset the in-process cache the
  Errors page resets. It does now.
- **Six sidebar labels differed from the title of the page they opened**
  ("Token policy" opened "API token policy", "SSO / OIDC" opened "SSO"). One name
  per page now, in the sidebar, the page heading and the browser tab. Renamed:
  "SSO / OIDC" → **SSO providers**, "Email / SMTP" → **Outgoing mail (SMTP)**,
  "System" → **Status & updates**. In German, "Posteingang (IMAP)" sat directly
  under "Posteingang"; it is **Eingehende E-Mail (IMAP)** now.
- Two different pages shared the browser-tab title "Quarantine".
- User, group and SSO-provider detail pages had no way back but the sidebar. They
  have a back link and a breadcrumb.
- On a phone the whole sidebar stacked above every page. It is a strip of section
  chips now, showing only the open section's pages.

## For API clients

Nothing on the API changed except one detail of the sidebar preference:
`PATCH /api/account/admin-nav-open` accepts the new section keys (`people`,
`sharing`, `email`, `security`, `site`, `system`) and rejects the old four. Only
the web app sends this. A stored preference holding old keys needs nothing: the
app ignores unknown keys and rewrites the list on the next toggle.

## What did not change

Every URL. The names Users, Groups, Sessions, File history, Quarantine, Mail log,
Audit log, Inbox, Webhooks, Scheduled tasks, Maintenance mode, Backup & restore.
"Scan guard" as the feature's name. Share approval and Public links as separate
pages. Approvals stays in the top bar - it is a role, not administration; the
Overview only counts it. Scheduled tasks stays the one place a cadence is set.

# file:Heron v2.16.1

**Follow-ups to the v2.16.0 log audit: scheduled tasks were quietly running
slower than their own page claimed, an update could restart your database and
take five times as long as it needed to, and the audit log was hiding almost half
of what it recorded.**

No migration, no host step, no defaults move. Everything here is a fix to
behaviour that was already wrong rather than a change of intent.

---

## The audit log was hiding almost half of what it recorded

Opening an automatic block in the audit log showed the event, a target of
`ip_block:17`, and two dashes - no indication of which address had been blocked.
The address was never lost: it is recorded in the entry's details, and the CSV
export has always included it. The on-screen table simply had no column for it,
so 704 of 1,537 entries on the instance this was found on displayed nothing
useful at all.

Entries that carry details now have a **+** beside the timestamp that expands
them in place. The IP column staying empty for these events is correct and
unchanged: it records the address of the person who *did* something, and an
automatic block, a failed scheduled task or an undeliverable email has no such
person. What the event was *about* is in the details.

## Scheduled tasks ran slower than the page said they did

Every interval task was late, and the shorter the interval the worse the error.
The dispatcher wakes once a minute and records its own wake time as the task's
last run, so the gap it measures next time is one minute give or take a fraction
of a second - and whenever that landed a hair under the configured interval, the
task waited a further whole minute.

Measured before the fix: a one-minute task ran every **91 seconds**, the
five-minute inbound-mail poll every **5 minutes 48 seconds**, hourly tasks every
**60 minutes 41 seconds**. A task is now allowed to be up to five seconds early,
which is far more than the scheduler's own jitter and far less than the
one-minute minimum interval, so cadences settle on the value you configured.

## An update could restart your database, and take five times as long

Applying an update brings up the three application containers - but "bring up"
also covers anything they depend on, so whenever the database or cache needed
recreating, they were restarted as part of the update too. The server cannot
start until a cold database reports itself healthy, and that wait is what
stretches the outage: the health check runs every ten seconds and has to see the
storage engine finish initialising first.

Measured: one update was unreachable for **30 seconds**, against **6 seconds**
for updates that left the database alone. Updates now never touch the database or
cache - they only swap the three application images, which is all a release
changes. This applies to the update that installs it, not just the one after.

The errors returned during that window come from the reverse proxy rather than
from file:Heron: while the container is being replaced there is no application
there to answer at all, so nothing reaches your error log.

If the database really is down when you update, the new server now fails its
health check and the automatic rollback runs, which is the right outcome:
starting a database as a side effect of an image swap was never intended.

## Failure alerts read "None"

The email telling you a backup or a restore drill had failed opened with
"A server error occurred: None None" and "Status: None", and left the occurrence
count blank. The real content was further down and correct, but the first three
lines of the mail that tells you your backups have stopped were noise. These
alerts now describe themselves properly in both languages.

## Also fixed

- The server was never shut down gracefully. It ran one process removed from the
  signal that stops it, so it was killed outright after the ten-second grace
  period instead of closing down: in-flight requests were cut rather than
  finished, and downloads in progress were not deregistered - which is what the
  maintenance drain counts before deciding the system is idle enough to update.
  A stop now completes in about a second, cleanly.
- The inbound-mail settings held a "poll interval" value that nothing read. The
  cadence has lived on the Scheduled tasks page since v1.28.0; changing the old
  value did nothing.

# file:Heron v2.16.0

**Your server was failing quietly: background tasks that broke emailed nobody,
the record of them breaking deleted itself on recovery, and every log line the
app wrote carried no timestamp and no severity.**

This release comes out of reading one instance's logs end to end rather than its
code. Nothing had crashed and nothing had returned an error, which is exactly the
problem - several of the controls that exist to tell you something is wrong were
themselves broken, silently, in some cases since they were written. No migration
and no host step. **Two defaults move, both described below:** failed scheduled
tasks now email administrators, and links to the notification-preferences page
expire after 30 days instead of 180.

---

## Failed scheduled tasks emailed nobody

The error-alert settings page could say "alerting enabled, server errors on"
while no background-task failure ever produced an email. Alerting for scheduled
tasks was opt-in *per task*, defaulted off, and lived on a different page - so
unless somebody had walked all twenty tasks and switched each one on, nothing was
ever sent. On the instance this was found on, twenty-seven days of a broken
inbound-mail poll produced ninety-seven recorded failures and no mail at all, and
background tasks were the only thing on that server producing errors.

**Failed scheduled tasks now email administrators by default.** Each task keeps
its own switch on the Scheduled tasks page and that switch still wins in both
directions, so a single noisy task can be silenced without turning the feature
off. A new master toggle for background tasks sits beside the one for server
errors. The existing limits are unchanged: one mail per task per hour, the
cooldown, and the hourly cap all still apply.

*If you would rather it stayed quiet:* turn "Failed background tasks" off at
Settings → Error alerts before or after updating.

## A task that recovered deleted the evidence it had ever failed

The history behind the Scheduled tasks page keeps the most recent 200 runs of
each task and trimmed itself only when a run succeeded. For a task that runs
every minute, 200 runs is under four hours - so a task that failed for weeks and
then recovered erased its own failure history within a day, and the page then
showed it as having never failed. That is how the ninety-seven failures above
disappeared before anyone looked.

Failures are now kept when the history is trimmed and age out on the normal
thirty-day schedule instead. Note the "last 24 hours" counters on that page are
still taken from the retained rows, so for the most frequent tasks they cover
less than a day.

## Every log line the server wrote had no timestamp and no severity

The application writes one JSON object per event to its container log. Both the
time and the level - `error`, `warning`, `info` - were being written as empty on
every line, in every release. You could not filter that log by severity, sort it
by time, or point any log collector at it, and the container log is the only
durable record of anything that never reaches the browsable Error log.

Separately, every background-worker event was being written **twice**, once in
each format, which is roughly half of a 26 MB log produced in three days by an
idle server.

Both are fixed. Log lines now carry a real timestamp and a real level, and
appear once.

## Links to the notification-preferences page now expire after 30 days

The "manage notifications" link in the footer of every email is a credential: it
opens your preferences without a password. It was valid for 180 days and, because
it travels as part of a web address, it is written in full into the access log of
every proxy it passes through. Six months is far longer than any email needs.

**These links now expire after 30 days.** Links already sent keep the lifetime
they were issued with. As before, changing your password, resetting it, or
signing out of all sessions invalidates them immediately.

## Also fixed

- Background work could be dropped. Jobs queued from a web request - virus scans
  and error notifications among them - were handed to the event loop without
  keeping a reference, so the garbage collector could take one mid-flight. The
  mechanism that was supposed to report that could not see it either, because it
  only runs when a job finishes.
- The weekly backup restore drill could fail against a healthy backup. It asked
  the throwaway database whether it was ready, accepted the answer from the
  temporary server that the database engine runs while initialising, and then
  found it gone a moment later. It now waits for the real server. A drill that
  fails this way means the drill is broken, not your backups - but it had been
  red since the previous run, which is a week of unverified restores.
- Scanner probes that arrived faster than the edge rate limit were answered with
  a different error than the ones that did not, which told a scanner it had found
  a rate limit and where the threshold was. They now get the same answer as any
  other unknown address.
- The admin IP-blocks page showed "1 hit" for every block no matter how many
  requests it had actually refused, so there was no way to tell a block whose
  scanner had moved on from one under sustained attack.
- Inbound-mail connection failures named the wrong network. On a server
  reachable over both IPv4 and IPv6, the reported error always came from
  whichever was tried last, so a fault on one was reported as a fault on the
  other. The error now names every address tried and which one failed.

# file:Heron v2.15.0

**A full audit of the web app and the desktop client: a passkey sign-in that
could never finish, a Delete button that destroyed quarantine evidence, and a
restart that could still sign you out.**

Every file of the backend and the web app was read for bugs, dead code and
hardening, and every fix landed with a test that fails without it. No
migration, no host step, no default moves. Two things change on the wire, both
deliberate and both described below: adding a passkey now asks for your
password first, and deleting a quarantined file is refused. Desktop client
**1.4.5** ships alongside on its own tag with the client half of the audit.

---

## Signing in with a passkey could never complete on a two-factor account

Since v2.12.0 the server answers a passkey sign-in on an account with
two-factor authentication by asking for the second factor. The web app never
learned to read that answer: it looked for a session, found none, and reported
an error. The "Use passkey" button is shown exactly to those users, so for them
it failed every time, and no test on either side covered it.

A passkey assertion that the authenticator verified you for - a PIN or a
fingerprint - now counts as the second factor and signs you straight in. One
that did not takes you to the code step, where a one-time code or a recovery
code completes the sign-in. Because a passkey can now stand in for your
authenticator app, **adding a passkey asks for your password first**, the same
step-up that turning two-factor off requires.

*For scripted clients:* `POST /api/account/webauthn/register/begin` now needs
`password` in its body. Passkeys are a browser feature; the desktop client does
not use them.

## Deleting a file could destroy quarantine evidence

When the virus scanner flags a file, the stored copy *is* the quarantine copy.
The Delete button on a share page, on the admin file history and on a user's
file list reached the same helper as an ordinary delete, so an administrator
pressing it unlinked the quarantined bytes under a plain "file deleted" audit
row - bypassing the Quarantine page and the purge receipt it writes.

Deleting a quarantined file now answers `409 FILE_QUARANTINED`, and the admin
pages show a link to Quarantine in place of the button. Right-to-erasure and a
configuration import still purge quarantined bytes, deliberately, under their
own receipts.

## A restarting server could still sign the web app out

v2.13.4 stopped a failed session renewal from signing you out during a
restart. The request right after the renewal - loading your profile - had the
same hole: a 502 there was treated as "not signed in" and remembered for the
life of the tab, so the in-app updater's own restart could still leave you on
the login page. Only a genuine 401 or 403 is a verdict now; anything else is
retried on the next navigation.

## Also fixed in the web app

- Extending a share's expiry after the 24-hour warning had gone out never
  re-armed the warning, so the new expiry passed silently.
- Cancelling the "Create API token" dialog re-seeded the form with the old
  defaults - no expiry, all permissions - instead of the 90-day, limited ones.
- Adding or removing a passkey was recorded in the audit log as turning the
  authenticator app on or off. Two passkey events exist now.
- "Test connection" on an SSO provider reported success for an issuer URL that
  every sign-in would then refuse. It now compares the issuer the provider
  announces with the one configured, with the same tolerance sign-in uses.
- A sign-in through SSO minted a session for an account that was locked after
  too many password failures.
- Expiring several shares at once could put raw database or filesystem error
  text into the notification shown to the user. It is logged instead.
- `%` and `_` in three admin searches (mail log, inbox, sessions) matched
  everything instead of themselves.
- A very long forwarded client address on the ZIP download route failed the
  download instead of being clipped like every other route.
- On the notification page reached from an email link, a save that failed was
  neither shown nor rolled back. A share created only from large uploads
  recorded "0 files added" in its audit row. The login page ignored the
  "your sign-in step expired" it was sent to. A dozen search and reload timers
  outlived the page they belonged to.
- The sessions panel now states the window a revoked session's access token
  stays valid for (15 minutes by default), on the account page and the admin
  user page.

## Housekeeping

Dead code is gone on both sides: twelve unused backend symbols, two unused API
wrappers, nineteen over-exported symbols, three unused design tokens and
forty-one locale keys nothing rendered. A new test fails on any locale key that
nothing can reach, alongside the one that already failed on a missing key.

Hardening, none of it visible: one grouped query in the hourly quota
reconciliation instead of one per user; a time limit on the cached SSO
discovery document, so a provider that moves an endpoint is picked up within an
hour instead of at the next restart; timeouts on the three Redis clients that
had none; every client address written the same way, so an IPv6-mapped address
is one address in the forensics and the rate limiter alike; the share list
loads once instead of six times when switching between inbox and outbox.

## Upgrade notes

No migration and no host step: update from *Admin → System*. An API-token
client that adds passkeys must send the password (see above); one that deletes
files must expect `409 FILE_QUARANTINED` for a quarantined file. Nothing else
that was accepted before is refused now.

The desktop client's notes are in `client/RELEASE_NOTES.md` under 1.4.5.

# file:Heron v2.14.1

**A documented command that reconfigured your live server, and three controls
that could not go off.**

A patch release, and like the last one it is mostly about the checks rather than
the product. No migration, no host step, no API change, no default moves, no
desktop-client release beside it. Two things move on the wire, both narrow and
both described below: what a configuration import does after it finishes, and
how the two anonymous telemetry endpoints treat an oversized request.

---

## The contributor guide's end-to-end command reconfigured your live server

`CONTRIBUTING.md` told you to run the browser test suite like this:

```
docker compose -f docker-compose.yml -f docker-compose.e2e.yml up -d --build
```

That is missing `COMPOSE_PROJECT_NAME=fileheron_e2e`, which the compose file
it names carries in its own header. Docker Compose defaults the project name to
the directory, and for a checkout in `fileHeron/` that resolves to `fileheron`
— **the live project**. So the command does not stand up an isolated test
stack. It recreates your running containers with the test overrides: **antivirus
scanning disabled**, the application in development mode, **secure cookies
off**, and the login rate limit raised to 1000 attempts. Development mode also
switches on the dev account seeding, which creates `user@e2e.local` with a
password published in this repository.

There was also no teardown line, so the natural next step — `docker compose
down` — takes production with it.

**If you have ever run that command from your live checkout:** bring the stack
back up normally (`docker compose up -d`), which restores every one of those
settings, then look in *Admin → Users* for `user@e2e.local` and delete it. It is
an ordinary client account, not an administrator — the administrator bootstrap
refuses to create a second admin on an instance that already has one, so
`admin@e2e.local` is never created here.

The part that does not undo itself is the antivirus. Anything uploaded while
the stack was in that state was recorded as clean **without being scanned**, and
that mark is permanent: there is no rescan action, because the automatic
re-scan only revisits files whose scan never completed, and these have a
completed result. If the window was more than a moment, treat files uploaded
during it as unscanned.

The guide now sets the project name, explains what happens without it, and
gives the matching teardown. A test fails the build if it loses either again.

## Importing a configuration could leave IP blocks enforcing invisibly

Importing a configuration backup writes settings straight into the database. It
does not go through the code path the settings pages use, and that path does
more than write — it replays a set of side effects. Three of them were being
skipped.

**The scan guard's blocked networks.** Each block records the network it covers
as text, computed from the IPv6 grouping prefix that was in force when it was
written. Changing that prefix through the settings page releases the live
network blocks for exactly this reason. An import did not, so a backup carrying
a different prefix left blocks stamped under the old one — and because a block
matches by address containment rather than by that text, the orphaned block
went on refusing service while the *Blocked sources* page had nothing to show
you. Now they are released properly, each with its own audit entry, and the
import summary tells you how many and why.

**A guard that cannot fire.** The settings page refuses to save a scan guard
that is switched on with none of its three detection signals enabled, because
that renders as "on" and can never do anything. A backup can contain precisely
that combination. It is now switched off on import with a warning in the
summary, rather than stored — you can see it is off and turn it on deliberately.

**Single sign-on signing keys.** Provider identities survive an import
unchanged, and the cache of each provider's signing keys is keyed on that
identity alone for an hour. Reusing an identity for a different provider
therefore validated sign-in tokens against the previous provider's keys until
the cache expired. The cache is now cleared when providers are imported.

All three run after the import has committed, so none of them can undo it; a
failure is reported in the summary instead.

## A restore could report a redis snapshot as loaded when it was not

`scripts/restore.sh` reloads the redis snapshot from your backup. Version 2.13.1
found three defects in that sequence and fixed them — in the weekly *drill*, and
never in the restore script itself. The control got the fix; the thing an
operator runs in an emergency did not.

All three were still there. The script waited a fixed three seconds and then
asked how many keys had loaded, which on a production-sized snapshot answers
"still loading" — reported as an empty backup. It then discarded the reply when
switching the append-only log back on, and `redis-cli` signals success at the
process level even when the server refused. Finally it waited two more seconds
and checked a status field that reads "ok" before any rewrite has run, so it
could not detect the condition it named, while the wait itself was short enough
to cut a real rewrite in half and leave a partial log.

It now waits for the actual conditions and reads the actual replies. It also has
a cleanup handler: the loader container holds your redis data directory, and any
failure between starting it and shutting it down used to leave it running,
mid-restore, with the real service never brought back up.

The drill still *fails* where the restore script *warns*. That difference is
deliberate — a human is watching a restore, whereas the drill exists to go red
on its own.

## The telemetry beacons buffered whatever you sent them

The two anonymous endpoints that accept browser error reports existed to take a
few hundred bytes of JSON, and inherited the 1 GB request limit that exists for
direct file uploads. Both read the whole body before they could reject it — one
explicitly, the other because request validation runs before any handler code,
so no check inside the application could get there first. They are now capped at
64 KB at the edge, which no real report approaches, and the size is checked
before the body is read. The per-address rate limits were always in front of
them, so this was a cost, not an opening.

## Under the hood

**A test suite that was leaking a gigabyte a day of disk.** Three test files
need a real database and skip without one. In CI that database is disposable.
Locally there was no supported way to get one at all — the files said only
"point the connection settings at a throwaway" — so the throwaway was invented
from scratch each time, and the invented one stranded a 167 MB volume per run.
`make test-mariadb` is the supported path now; it cleans up after itself, and a
test fails the build if any script or workflow in this repository starts a
detached database container it does not remove properly. The release pipeline's
own boot test was doing the same thing, harmlessly on disposable build machines
and not harmlessly anywhere else.

**A test file that had never run.** It was written, reviewed and committed,
gated behind the same flag as the migration round-trip, and then named nowhere
in the pipeline that supplies that flag — so it did not fail, it skipped, on
every commit since it was added. It runs now, alongside a new one covering the
database row locks, and the step that runs them says what to do when a third is
added.

## Upgrading

Nothing to do beyond the usual update. Every setting is preserved, no
configuration changes shape, and no service needs restarting by hand.

Two things are worth doing afterwards. If you have ever run the end-to-end
command from your live checkout, check for the seeded accounts described at the
top. And if you keep configuration backups, note that the import fixes above
apply to importing *any* backup, including ones you already have — nothing about
your existing files needs to change.

---

# file:Heron v2.14.0

**Every email the product sends now has an HTML half — and a plain-text one.**

No migration, no host step, no API change, no default moves, no desktop-client
release beside it. What moves is what lands in your recipients' inboxes.

Twelve of the twenty-six emails file:Heron sends had **no HTML template at
all**. They went out as bare `text/plain` and rendered as raw monospace prose:
the operations alert, the server-error alert, the inbound-message notice — and,
more visibly, **the first emails any new user ever receives**: verify your
address, reset your password, you have been invited, and all four
email-change messages. They now use the same restrained editorial layout the
new-device sign-in alert has always used.

**The plain-text part has not gone away, and never could.** Every message is
`multipart/alternative` — a hand-written text part first, the HTML as an
alternative — so a client that refuses HTML sees exactly what it saw before.
That was already true for the fourteen emails that had HTML; it is now true for
all twenty-six.

---

## The release-available email was dead code

`release_available.html.j2` named a layout block that does not exist
(`{% block body %}` where the layout renders `content`), and declared no
`subject` block while the layout asked for one. Rendering it raised
`UndefinedError` on every send. `render_email` caught that exception, set the
HTML body to `None`, **logged nothing at all**, and sent the mail text-only.

So the template was written, translated into German, shipped, and never once
rendered — in either locale, for its entire life. Nothing failed. Nothing was
logged. The email simply arrived plainer than intended, forever.

Nothing in the test suite enumerated the template directory. Of the fifteen
slugs that shipped an HTML template, exactly two had any assertion on their
HTML output at all.

`backend/tests/test_email_template_matrix.py` is the control that was missing:
it takes the slug list from `subjects.json`, requires all four files per slug
(`{en,de}` x `{txt,html}`), compiles each one in its own locale, renders every
combination, and fails if any produces no HTML. It is driven by the shipped
data, never a hand-written list — the two previous times this repo kept "a list
you must remember to update", the list went stale.

## Three faults it turned up on the way

**A syntax error in a German template silently sent the English one.** The
locale fallback caught every exception, not just a missing file — so a broken
`de/` template fell through to `en/` and the recipient got a German text part
beside an English HTML part, with nothing logged. The fallback is now
`TemplateNotFound` only.

**Every German email carried a dangling `Empfangsdatum: .`** — a label with no
date. The footer printed it unconditionally while the value it names is only
ever set for the SMTP connectivity test.

**A rebranded instance still said `file:Heron` in the email header.** The
wordmark was hardcoded, so an operator who set their own application name got
their name in the subject line and the product's name in the header of every
message. Stock installs are unchanged.

## Smaller corrections in the same pass

- The lockout email printed a raw ISO timestamp followed by a hardcoded
  `(UTC)`, which was wrong on any instance with a site timezone set. It now
  renders in the site timezone and names it.
- The operations alert printed its timestamp as a raw ISO string.
- The admin template preview rendered `[UPLOADER]` and `[THREAT]` as blanks for
  the quarantine email, and could only ever show one side of each branch in the
  email-change templates, because the sample context omitted those keys.
- The German session-eviction email greeted the reader in English.
- The inbound-message email pointed at a bare `/admin/inbox` path rather than a
  link you can click.

## Under the hood

The layout vocabulary — eyebrow, serif headline, mono fact table, quote card,
ink call-to-action — is now a set of Jinja macros in
`backend/app/templates/email/_components.html.j2` instead of being copy-pasted
per file. The call-to-action style string alone had twenty-two copies. The
fourteen emails that already looked right are unchanged in substance; they just
compose from the shared pieces now.

---

# file:Heron v2.13.6

**A warning that could never appear, and a check that was skipping a third of
the backend.**

A patch release, and almost all of it is about the checks rather than the
product. No migration, no host step, no change to any default, and no
desktop-client release beside it. One thing moves on the wire and it is
additive: 43 endpoints that had never declared their response shape now do, so
a number of responses carry fields they previously left out — as `null`, or as
the field's own default where it has one. Two are booleans and arrive as
`false` rather than `null`: `already_verified` on
`POST /api/auth/resend-verification`, and `ignored` on the internal tus hook.
Nothing that was sent before is sent differently, and nothing has been
removed.

---

## Importing a backup never warned you that it came from a different version

Before a configuration import, file:Heron shows a dry-run preview: what will be
replaced, how many shares will be invalidated, what cannot be restored. If the
backup was taken on an instance running a different database schema, that
preview is supposed to carry a warning above the summary, so you can stop and
think before replacing your configuration with one that predates a migration.

It has never appeared. Not on your instance, not on any instance, not once
since the feature shipped.

The check compares the schema revision recorded in the backup against the one
this instance is on, and needs both to say anything. Recording it called a
method that does not exist on the migration library's context object. That
raised an error, a catch-all swallowed it, and the function returned "unknown"
every single time — so every backup file ever written recorded its schema
revision as `null`, and a comparison that needs two values never had one.

Both halves are fixed: new backups record the revision, and the preview
compares it.

**Backups you already have still record `null`,** and nothing can retrofit
that — the value was never captured. A backup taken from this release forward
can produce the warning; one taken before it cannot, and will import silently
as it always has. If you keep long-lived backups for disaster recovery, this is
a reason to take a fresh one.

## The type checker was examining two-thirds of the backend and reporting success

file:Heron runs a static type check in CI. It passed on every commit. It was
also skipping 37% of the backend — 18,719 lines — because 47 modules were
exempted wholesale rather than by individual known problem, and the exemption
switches the module off entirely rather than silencing its listed errors.

The exempted set was not a random third. It was every authentication module,
every session module, and the quota, rate-limiting, two-factor, passkey and
storage code — that is, the files where a mistake costs the most. New code
written into any of them was never checked at all.

The list is empty now. All the errors behind it are fixed, the checker is
pinned to an exact version like the linter beside it, and a test fails the
build if an exemption is ever added back. The bug above is what that exemption
list had been hiding.

## The browser app and the API had drifted apart in eight places

The web interface keeps its own hand-written description of every API response.
Nothing compared the two, and they had diverged eight times — most of them
harmless, all of them invisible to the compiler, because each was a wrong field
inside a correctly-named shape rather than a missing one.

The longest-standing: the notification category the instance uses to tell
administrators it is throwing server errors had been missing from that list for
289 commits. Nothing broke — the page renders what the API sends — but every
piece of code that reasoned about "which categories exist" was reasoning from a
list with a hole in it.

A test now reads both sides and fails if they disagree. It found two of the
eight itself. Alongside it, 43 API responses that had no declared shape at all
now have one, which is what makes the comparison possible.

## Corrections

- The reference host was documented as running the previous release and
  awaiting an update. It was already up to date.

## Upgrading

Nothing to do beyond the usual update. Every setting is preserved, no
configuration changes shape, and no service needs restarting by hand.

The one thing worth doing afterwards is taking a fresh configuration backup, if
you keep them: only backups written from this release forward record the schema
revision, and only those can produce the mismatch warning described above.

---

# file:Heron v2.13.5

**An update check that blamed you, and alerts one tap from silence.**

A patch release. It began as "why does *Check for updates* say there is no
backend release" — for most instances the answer was that GitHub was having a
bad afternoon — and ended in the messages, the records and the alerts this
product uses to say that something is wrong. No migration, no host step, no
desktop-client change. Two things do move, both described below: the address the
Updates page offers for the update check, and one endpoint that now refuses two
categories it used to accept.

---

## "Check for updates" blamed your repository for someone else's outage

On 17 August, GitHub's releases list began answering requests with an empty
list: a perfectly successful response that simply contained nothing, while its
own paging headers said there were eight pages of releases to be had. file:Heron
reported this as `no backend release (vX.Y.Z) in GitHub response` — a sentence
about *your* repository and *your* settings. Neither was involved. The newest
release was sitting there, published, and the instance asking the question was
already running it.

Two quite different situations produced that one sentence, and they are fixed by
different people doing different things:

- **nothing came back at all** — the far end is having a problem, or the address
  being asked is wrong; and
- **releases came back, none of them a server release** — the filter, the fork
  or how far back the search reaches is wrong.

They now say so separately, and the second names how many releases it saw and
which was newest, which is exactly what identifies the configuration mistake
described in the next section.

When the request does not complete at all, the reason is legible now too. A
timeout says how long it waited instead of ending in a colon with nothing after
it, which is what an administrator actually saw. An HTTP error leads with its
status code, and a 403 says whether the cause is that this machine's
unauthenticated request allowance with GitHub is spent — worth knowing, because
that allowance is per network address and shared with everything else running on
the same host.

## Opening the update settings and pressing Save broke update checking for good

The Updates settings page pre-fills its address field for you. The address it
offered was left behind by a change in v1.1.8, which moved the update check to a
different GitHub endpoint and did not revisit the settings page. So the field
suggested an address the check cannot use: it returns the newest release of
*any* kind, which for this project is nearly always a desktop-client release and
almost never a server one.

Nothing was wrong until someone opened that page and pressed Save. Saving stored
the suggestion, and from then on every update check — scheduled and manual
alike — failed with precisely the message above, permanently, on an instance
where nothing was actually wrong. The suggestion was written down in three
separate places; they now have one definition, and the build fails if they ever
disagree again.

**If your instance has this saved already, update checking has been failing ever
since.** Open *Settings → Updates*: if the address ends in `/releases/latest`,
replace it with

    https://api.github.com/repos/phoen-ix/fileHeron/releases?per_page=30

The field cannot be cleared to restore the default, so it has to be typed. The
new message names the tag it is seeing, so the cause is now visible rather than
implied. Pointing this at a fork's own `/releases/latest` is still supported —
it is simply no longer what the page hands you unasked.

## A scheduled task that had been failing showed as successful

A scheduled task is recorded as failed when it stops with an error. The update
check does not stop with an error: it catches the problem, records it and
returns normally. So it was written down as a success on every single run, no
matter how long it had been failing — green on the Scheduled tasks page, nothing
in the audit log, nobody told.

Two consecutive scheduled failures now mark the task as failed and raise it the
same way any other failing task is raised. One failure stays quiet deliberately:
the thing being contacted belongs to somebody else, and one bad minute is not
news. Pressing *Check now* never counts toward it either — an administrator
watching an outage presses that button repeatedly, and those presses are not
evidence that anything is broken.

The count is kept rather than the elapsed time, so it means "two scheduled
attempts in a row", whatever cadence you have set the check to.

## One tap in a mail client could switch off the alerts

Operational alerts — a scheduled task failing, a backup failing, a disk filling
up, a burst of server errors — were treated by the mail system as ordinary
notifications somebody might not want. Every one of them therefore carried the
headers that make Gmail and Outlook place an **Unsubscribe** button next to the
sender, and the footer offered the same thing in a single click.

One tap, on one alert that arrived at an inconvenient moment, and this instance
stops telling anyone it is in trouble. Permanently, with nothing recorded
anywhere, and on a small deployment where a single administrator may be the only
person receiving them at all. Losing a share-expiry reminder costs a reminder;
losing these costs the thing that would have told you the alerting had stopped.

Both categories can still be switched off — deliberately, on your notification
preferences page, where it is a decision rather than a reflex. What is gone is
the one-tap route: no Unsubscribe button in the mail client, no unsubscribe link
in the footer, and the equivalent links in mail already delivered no longer work
either, because the refusal is enforced where the change is made rather than
where the link is drawn. The one consequence for anyone automating against the
API: the endpoint behind those links now refuses these two categories, where it
previously performed the change.

They were deliberately *not* made permanently on. That would also have made them
read-only and forced everyone back to the standard channel — which on the
reference instance would have switched off email for the one administrator who
had gone in and deliberately switched it on.

**This release does not turn anyone's notifications back on.** If someone has
already opted out of these, they are still opted out; it is worth a glance at
the preferences of whoever is supposed to be receiving them.

## Fixes found reviewing the above

- The header that offers one-click unsubscribe carried the wrong value — not the
  one the specification fixes, which mail clients match exactly. So one-click
  had most likely never functioned in any client, which is the only reason the
  problem above had not already happened to somebody. Correcting it on its own
  would have *armed* that problem rather than fixed it, so both changed
  together.
- Six comments in the source described behaviour that had not existed for
  several releases. The largest was a table in the background worker listing
  sixteen scheduled jobs and the minute each one ran at, none of which has
  governed anything since v1.28.0, when schedules became editable in the admin
  interface.

---

# file:Heron v2.13.4

**A noisy error log, and the sign-outs that were hiding behind it.**

A patch release. It began as a question about the error log filling with
`TOKEN_EXPIRED` and ended in the session-refresh path, which turned out to sign
people out in three situations where it should not have: when two clients
refreshed at the same moment, when the server was merely restarting, and when
someone mistyped a code during two-factor setup. No migration, no host step, no
API change, no default moves. Desktop client changes ship alongside on their own
tag.

---

## The error log was 78% one harmless event

Turning on 4xx capture with `401` in the code list made the log fill with
`TOKEN_EXPIRED`. Nothing was broken: access tokens last 15 minutes, the web
interface only discovers that a token has expired by making a request that
fails, and the notification bell reconnects every minute — so the bell is always
the thing that finds out first. One entry per fifteen minutes per open tab,
each one followed within the same second by a successful refresh and a
successful retry. Invisible to the user, and forever.

On the reference instance that was 32 of one day's 41 entries, on a four-user
install, and it scales with tabs and hours. The entries the log exists to
surface were being pushed out by an event that is not an error.

`TOKEN_EXPIRED` is no longer recorded. This is deliberately narrow: it is
suppressed by error code, not by status, so every other 401 — a failed sign-in,
a route that refuses a valid session, a scanner probing for credentials — is
still captured exactly as before. That distinction matters: the same 401 capture
caught a real defect on this instance in ninety minutes.

The trade, stated plainly: a genuine mass expiry, such as a host clock jumping,
will no longer show up here. It remains visible in the proxy access log and in
users being asked to sign in again.

## Two tabs refreshing at once could sign you out everywhere

The web interface holds one refresh cookie shared by every tab. Each tab keeps
its own short-lived access token in memory, and refreshes only when one expires.
Open a laptop after it has slept and every tab wakes at once, every token is
already expired, and every tab tries to refresh with the same cookie.

The server allows exactly one of them. What happened to the others depended on
timing, and one of the two outcomes was bad:

- the loser is told its token was already rotated, and that tab returns to the
  sign-in page although the session is alive; or
- the loser's request arrives just after the winner's succeeded, which looks
  identical to somebody replaying a stolen token — so **every session on every
  device is revoked**, and a security event is recorded saying the token was
  reused.

The second one signs you out of your phone and the desktop client because you
opened a laptop lid.

This is not fixable by making the server more forgiving. A replay arriving one
millisecond after a legitimate rotation genuinely cannot be told apart from a
stolen token, and any allowance wide enough to help would also help an attacker.
So the fix is that clients no longer refresh concurrently: the web interface
serialises its refreshes across tabs, and the desktop client across its
threads. Reuse detection is unchanged and still as strict as it was.

The desktop client was the more reliable trigger of the two. A large download
runs several connections from one access token, so when it expired mid-transfer
every connection tried to refresh at once — on every long download, every
fifteen minutes. They now share a single refresh.

## Being returned to the sign-in page when the session really is gone

If a request failed, the session was refreshed successfully, and the retry
failed again, the web interface did nothing at all — the page simply stopped
working, with every subsequent request failing silently. That happens when a
session is revoked or an account is disabled in the moment between the two. It
now returns you to the sign-in page, which is what it always claimed to do.

Fixing that exposed a second problem, fixed in the same release: entering a
wrong code while setting up two-factor authentication is also reported as a
failed request. Left alone, a typo during 2FA setup would have signed the user
out. Every endpoint that rejects a wrong password or code — rather than an
expired session — is now excluded from that path, and the rule is written down
so the list is not guessed at next time.

## Being signed out because the server was restarting

The widest of the three, and the one most likely to have been noticed as "it
logged me out for no reason". Your browser holds a short-lived key that it
renews every fifteen minutes. If renewing it failed, you were signed out — and
*every* kind of failure counted, including "the server did not answer".

Updating file:Heron restarts the server for roughly ten to twenty-five seconds.
Any tab whose key came up for renewal in that window was signed out, with a
perfectly valid session, by the update itself.

Now only an actual answer counts. If the server says the session is over, you
are signed out, exactly as before. If the server cannot be reached — it is
restarting, the network dropped, the request timed out — the session is left
alone; whatever you clicked reports an error, and the next thing you do works
normally once the server is back. The same distinction applies when you load the
page fresh during a restart: the tab no longer stays stuck as signed-out until
you reload it by hand.

There is deliberately no retrying-in-the-background here. A restart lasts longer
than any delay that would not freeze the interface, and the session recovers on
its own within about a minute regardless of whether you do anything.

## A mistyped two-factor code no longer signs you out

If you sign in with single sign-on or a passkey and then mistype your
authenticator code, that was treated the same as an expired session: the app
quietly resent the same wrong code, then signed you out and sent you back
through the whole sign-on round trip. It also counted the mistake twice against
the lockout threshold, so you got half as many attempts as the setting says.

The same shape had already been fixed once during two-factor *setup*. This is
the second place it hid, so the rule is no longer a list someone maintains by
hand: every endpoint that rejects a wrong password or code is now enumerated
from the server automatically, and the build fails if one of them is not
excluded from the retry path.

## Fixes found reviewing the above

Several of these only bite on a self-hosted install reached over plain HTTP,
which is the default for a fresh setup.

- A restart that answered with an unreadable page — a misconfigured proxy, or a
  captive portal on a café network — was read as a *successful* renewal. The app
  then sent every subsequent request with no credentials at all and signed you
  out. It is now treated as "server unreachable", like any other failed renewal.
- If your computer's clock stepped backwards — an automatic time correction, or
  resuming a laptop or virtual machine — the coordination between browser tabs
  could stall every tab for the length of the correction. A timestamp in the
  future is now ignored rather than trusted.
- With several tabs open and the server hung rather than down, tabs could queue
  behind one another indefinitely, freezing navigation and leaving a newly
  opened tab blank. That wait is now bounded.
- A renewal that succeeded could be discarded if the tab-coordination step
  failed immediately afterwards, failing a request whose retry would have
  worked.
- The desktop client could rotate your session twice where once was correct, and
  a resumed download could report "couldn't reach the server" when the real
  cause was an expired session — the exact misreport that was fixed for the
  ordinary case earlier.

---

# file:Heron v2.13.3

**Two more consequences of the same v2.13.1 change, both found by review.**

A patch release, and the third and last instalment of one mistake: v2.13.1 let
an approver reach a live share carrying files awaiting their decision, and did
not revisit everything else that depended on them *not* being able to. v2.13.2
fixed the download budget. These are the remaining two. No migration, no host
step, no API change, no desktop-client change.

Both only bite specific configurations, described below.

---

## The approvals queue listed other people's recipients

An approver's queue returned, for every share in it, the display name and role
of every recipient and the name of every group it was addressed to. For shares
genuinely awaiting approval that is correct and unchanged — deciding whether
something may go out means knowing who it goes to. But v2.13.1 added *live*
shares to that queue when files were appended to them, and for those the
approver is deciding on an attachment, not on the audience. They were shown the
audience anyway.

The rule that governs this everywhere else in the product now has a single
definition, and every place that builds a recipient list is checked against it
automatically — including places not written yet, which is how this one slipped
through: the rule had been applied to the two screens someone thought of, so the
third was built from scratch without it.

Affects instances using four-eyes approval where approvers are not admins. The
web interface never displayed this field, so the exposure was to API clients.

## An approver could be sent to a page that refused them

With content review turned **off**, appending a file to an approved share
emailed the approver a link to that share — and the link returned "you don't
have access". They could still approve it through the API, sight unseen, which
is precisely the blind approval the four-eyes workflow exists to prevent.

The setting says it controls whether approvers may preview or download files
awaiting review, and now that is all it controls. An approver who may decide can
open the share and see what they are deciding on; the file contents, including
filenames, stay hidden unless content review is on, and the download is still
refused.

Affects instances that turned content review off while leaving approval on.

## A queue with no way in

Requiring approval is recorded on each share when it is created, and that record
sticks. So a file appended to such a share is held for review even if four-eyes
has since been switched off — but with it off nobody is notified and the
Approvals link disappears from the menu, while the queue behind it is not empty.
The files stayed held with nothing in the interface leading to the decision that
would release them. The Approvals link now appears whenever there is genuinely
something waiting.

---

# file:Heron v2.13.2

**A regression v2.13.1 introduced, found by reviewing v2.13.1.**

A patch release. One high-severity fix, plus corrections to three checks that
could not detect what their own failure messages claimed. No migration, no host
step, no API change, no default moves. Desktop client **1.4.3** ships alongside
it on its own tag.

---

## An approver reviewing a file could exhaust a share's download budget

v2.13.1 fixed an approver being locked out of the very files they had to decide
on. That fix let a non-admin approver open an active share carrying files
awaiting review — but the download routes still treated "this is a review, not a
delivery" as meaning only *the whole share is awaiting approval*. An approver
reviewing files appended to a **live** share was therefore charged like a
recipient.

On a share limited to one download, the approver's own review spent it, and
every real recipient then got "this share has reached its download limit". The
files were never delivered to anyone.

Both download routes now decide this through one shared rule: access granted
purely by review rights is free, and an approver who is also a recipient still
pays like any other recipient.

This only affects instances using four-eyes approval with content review and a
per-share download limit. If that is you, any share whose budget was consumed
this way can be given more downloads from the share's own page.

## Three checks that could not fail for the reason they named

The restore drill gained real Redis assertions in v2.13.1. Two of them were
wrong in ways that only show up on a bigger instance than the one they were
written against:

- The readiness wait watched for the port to open rather than for the data to
  load, so on a production-sized snapshot the drill could declare a perfectly
  good backup empty. It now waits for Redis to answer with a real key count.
- The check that the rewritten log had succeeded read a field that says "ok"
  before any rewrite has happened, so it could not detect the failure it
  described — and the drill could shut the server down mid-rewrite, causing the
  very problem the next check would then report. It now waits for the rewrite to
  actually finish.
- A refused configuration change was reported as success, because the error text
  was being discarded.

## Corrections

Two sentences in the v2.13.1 notes were wrong and are fixed above them: the
approval-fingerprint fix was about non-ASCII values, not oversized ones, and
four stale comments were corrected in that release, not three.

---

# file:Heron v2.13.1

**Closing the audit backlog — 23 recorded defects, no new features.**

A maintenance release. Nothing here changes how the product is used; it fixes
things that were wrong underneath. No migration, no host step, no API change,
and no default moves. Desktop client **1.4.2** ships alongside it on its own
tag.

Two of these matter more than the rest, and both are controls that were not
controlling anything: the weekly restore drill never actually restored Redis,
and the release pipeline checked its own changelog only after publishing five
images.

---

## The restore drill's Redis step did nothing, and checked nothing

The weekly drill exists to prove the backups restore. It copied the Redis
snapshot into the container and restarted the service — but Redis runs with
append-only mode on, and Redis 7 with AOF enabled ignores `dump.rdb` entirely,
creating an empty log instead of loading the snapshot. The drill then asserted
nothing about the result beyond the file's magic header.

So a quarter of what the drill claimed to prove would have passed identically
against a snapshot of zeros. It now performs the load sequence the production
restore path has used since July, and fails outright if the restored Redis
comes back empty — checked once after loading and again after the restart.

Verified both ways on the reference instance: green against a real backup,
red against a valid but empty snapshot.

## Release notes were checked after the images were already public

The pipeline verified that `RELEASE_NOTES.md` had been rewritten for the tag as
the first step of the *last* job. A tag with stale notes therefore spent the
full test suite, pushed all five images, moved `:latest` on each of them, and
only then failed — leaving the new version live for fresh installs with no
GitHub release attached, and no in-app update banner for existing ones. Release
tags cannot be reused, so recovery meant burning another version number.

The check now runs before anything is built.

## Security and correctness

- **Legal pages that were switched off were still served.** Disabling the
  imprint or privacy page hid it in the app but left the content readable
  directly from the API, so unpublished drafts were reachable.
- **An SSO login could be accepted with an unverified email.** A provider
  reporting `email_verified` as the *string* `"false"` was read as true.
- **Approvers could not see what they were approving.** With four-eyes review
  on, a non-admin approver was notified that files needed review, then refused
  access to the share holding them — they could approve through the API but
  never look first. Scoped to shares that actually have files awaiting review.
- **Cancelling a pending email change could report success without doing
  anything**, if the change had already been applied or cancelled.
- **Releasing a file from quarantine could strand it**, leaving the bytes in
  neither place if the database write failed afterwards; every retry then
  failed permanently.
- **Restoring a configuration backup silently cleared maintenance mode** and
  the low-disk guard.
- **Large inbound emails could be lost.** A message whose text grew past the
  database's packet limit during processing failed after the mailbox had
  already been advanced past it.
- **Re-entering your password could be rejected on the wrong grounds** — the
  browser silently retried a wrong password instead of showing the error.
- **Signing in with a recovery code stalled the server for about two seconds**,
  on an endpoint that needs no login — the ten stored codes were verified one
  after another on the thread serving every other request.
- **Admins were not always told an update had started.** The notification was
  prepared and then discarded.
- Admin-minted API tokens now default to limited scope and a 90-day expiry, as
  the self-service form already did.
- Notification streams no longer leak a reconnect timer, a **non-ASCII**
  approval fingerprint is rejected cleanly instead of erroring the request out,
  and the client-side 404 beacon has an overall ceiling.
- German and English both gained a missing permission label.

## Tests and documentation

Four pieces of test coverage were found not to test what they named. Two
asserted that a phrase appeared in a function's source — and it also appears in
a comment there, so deleting the guard left them green. One walked a hand-written
list of three old database migrations, so it could not see a new one, which is
where the mistake actually gets made; it now scans them all. And the address
check in front of the mail-server "test connection" buttons — the strongest
outbound-request primitive in the product — had no test at all: replacing it
with an empty function broke nothing.

All four were rewritten to fail when the thing they name is removed, and every
fix in this release was checked the same way: revert the fix, confirm the test
goes red, restore.

Four comments describing mechanisms that do not exist were corrected — the
most consequential being the upload-reaper setting, still documented as a cap
on how long an upload may take. It has measured inactivity since v2.12.0, and
the old reading is what killed three live transfers.

---

# file:Heron v2.13.0

**The scan guard's brute-force half could not safely be switched on, and this
release is why.** `signal_auth_failure` classified on the HTTP status alone, and
`TOTP_REQUIRED` — the ordinary two-factor prompt — is a 401. Every normal login
by every 2FA user was therefore counted as credential guessing, at a threshold
of 3 tuned for scanner bait. It also ships a dedicated **Blocked sources** page.

No migration. No host step. No setting changes on upgrade: `signal_auth_failure`
still ships **off**, so this release is behaviour-neutral until you opt in.

---

## Turning on the brute-force signal would have blocked your own office

Measured on a live instance while validating this release. Four sign-ins from
one address — two successful two-factor logins and two mistyped passwords:

| | old behaviour | v2.13.0 |
|---|---|---|
| successful 2FA login | **counted** (`TOTP_REQUIRED` is a 401) | not counted |
| mistyped password | counted | counted |
| total offences | **4** | **2** |

At the shipped threshold of 3, the fourth offence blocks — and the fourth was
the two-factor prompt of a *successful* login. The address would have been
404'd off the entire product at the moment it signed in correctly.

Four things were wrong at once, and all four are fixed:

- **Only the codes that mean a submitted secret was wrong now count.** The
  middleware sees a status, not the error envelope, so the code is published to
  the request scope and matched against an allowlist. `TOTP_REQUIRED` is
  excluded, as are `ACCOUNT_DISABLED` and `EMAIL_NOT_VERIFIED` — both raised
  *after* the password verified, i.e. a confused user, not a guesser. An
  unrecognised code does not count.
- **Four of the six watched paths matched nothing.** `/api/webauthn/` and
  `/api/oidc/` are not routes this app serves (they are under `/api/auth/`), and
  forgot-password, reset-password and register-from-invite answer 200/404/410,
  never 401. Real coverage was `/api/auth/login` alone. The list is now the four
  live credential routes, including `/api/auth/2fa/complete`, and a test pins
  every entry against the router table.
- **Credential failures have their own threshold** (`auth_threshold`, default
  15) and their own counter. Sharing one budget with scanner bait meant two
  probes plus one password typo was a block.
- **A source whose own successful logins explain its failures is exempt** —
  across two different accounts, so a single attacker-held login cannot launder
  a campaign from the same address.

## Blocked sources — a page for what the guard is doing

**Admin → System → Blocked sources.** Previously a small table at the bottom of
the scan-guard settings page.

- Every block with filters for released and expired history, reason, origin and
  address — including "what is blocking *this* address", which finds the range
  containing it, not just an exact match.
- Block an address or range by hand; release; **Release + allow** in one action,
  because releasing without exempting just hands the source back to be
  re-blocked.
- The **allowlist** moved here from the settings form, where it was a free-text
  box. It is now edited one entry at a time under a row lock: as a whole-list
  field on that form, saving the settings page silently erased entries added
  anywhere else.
- A **watchlist** of sources accruing offences that have not been blocked, so a
  scan is visible before it becomes a block. It holds those addresses for at
  most one counting window; turn it off with `scan_guard.watchlist` if you would
  rather it never held them.

## One deliberate refusal

`PUT /api/admin/settings/advanced` **no longer accepts the nine `scan_guard.*`
keys** and answers `400 SETTING_MANAGED_ELSEWHERE`; they are also gone from the
Advanced page. That route wrote them while bypassing the scan-guard page's
side effects, so changing the IPv6 prefix there left live network blocks no
longer matching what the guard computes — their evidence stopped counting and an
orphaned block kept refusing traffic after the visible one was released. Use
**Admin → Settings → Scan guard**, which is now the only writer.

Scripted callers setting those keys through the generic endpoint must move.

## Also fixed

- **IPv4-mapped IPv6 is unwrapped at the door.** `::ffff:8.8.8.8` grouped as
  `::/64` — one prefix covering the entire mapped IPv4 space — so on a
  dual-stack deployment three such sources could have escalated a single block
  over every IPv4 client, and an IPv4 allowlist entry could not have rescued
  them.
- **Releasing a block clears the counters that produced it.** They survived the
  release, so the next offending request re-blocked the source within seconds
  and the release looked like it had done nothing.
- **A manual block no longer folds into an automatic one.** It kept the
  automatic origin, discarded the admin's note and identity, wrote no audit row,
  and could not shorten the block.
- **Admin blocks and releases record the address they came from.** Allowlist
  changes did; blocks and releases did not.
- **`scripts/unblock_ip.py` matches by containment.** Naming your own address
  now clears the range that caught you — it compared strings, so it failed at
  the exact moment it exists for. Host-side releases are also audited now.
- Escalation reads a released block as ended rather than waiting out its
  original expiry, and the scan-guard settings are read in one query rather
  than twenty every fifteen seconds.

## Corrections to earlier claims

Two statements in the docs were false and are now fixed:

- **"Redis down ⇒ the guard fails open"** — it does not. The rate limiter
  catches its own Redis errors and falls back to an in-process counter, so
  probe-path and auth-failure detection keep counting *and blocking* per worker.
  Only the API-404 signal genuinely fails open. The test that covered this
  stubbed a call path that cannot occur.
- The `min_distinct_paths` diversity gate and the authenticated-user exemption
  were both effectively untested; the exemption's test passed whether or not the
  code existed.

## Upgrading

Nothing to do beyond the usual update. No migration, no compose change, no host
step, and every existing setting is preserved. Two new keys appear with
defaults: `scan_guard.auth_threshold` (15) and `scan_guard.watchlist` (on).

If you want the brute-force signal, put your own egress address on the allowlist
**first** — the guard refuses ahead of routing, so a blocked admin cannot reach
the page to undo it. `scripts/unblock_ip.py` on the host is the way back.
