# Desktop client 1.8.0

**German in both forms of address, a window that starts in your computer's
language, and lists that reach past their first 200 entries.**

Requires server **v2.6.1 or newer** (unchanged). "Deutsch (du)" and the choice
between the two forms need server v2.43.0; with an older server German reads
formally.

---

## Language

- **German says "Sie" or "du".** Settings offers English, Deutsch (Sie) and
  Deutsch (du). The choice is saved to your account, so the website and the
  mails you get follow it. Until you choose, the form your administrator set
  for the instance applies.
- **The first start uses the language of Windows.** The window opened in
  English on a German Windows until the first sign-in.
- **The four tabs, the calendar and the role are translated.** The tabs read
  "Inbox / Outbox / New share / Secrets" above an otherwise German window, the
  calendar showed English month and weekday names, and the role was the
  internal word ("client").
- The German texts were revised with the website's: "Administrator",
  "Virenscanner", "Firma", one kind of quotation mark.

## Lists

- **Load more.** Inbox and Outbox showed the newest 200 shares and stopped.
  The line under the list now has a button that loads the next 200 of the same
  search and filters.

## Sending as a client

- **A client is told how long the company keeps the upload** in place of the
  expiry fields. Since server v2.41.0 the company sets that period once and a
  client's own choice changed nothing. With an older server the fields stay.
- **Change expiry, Change limit and End share follow the server.** On a
  client's upload every employee may change them, and the client who sent it
  may end it but not move its expiry; the app offered the buttons by its own,
  older rule.

## Messages

- **A refused field is named.** A sign-in with a mistyped address said "the
  server answered with an unexpected error (HTTP 422)"; it now says which
  field and why, for example "Please check: Email is not valid". What was typed
  is never part of the message.

## Not in this release

- A folder dropped on the upload area is still refused; send folders through
  the website, which keeps their structure. The README says so now.

---

# Desktop client 1.7.0

**Downloads that never overwrite a file, uploads that survive a break and can be
cancelled, and folder shares saved as folders.** The fixes from the December
2026 audit.

Requires server **v2.6.1 or newer** (unchanged). With a server older than
v2.37.0, a share can still be announced before a file below the direct-upload
limit has arrived, when that file takes longer than 90 seconds to upload.

---

## Downloads

- **Save all** no longer replaces a file the chosen folder already holds, or
  one another download is about to save there: the new file is saved as
  "name (1).ext". A file that appears under the same name while a download runs
  is kept too. A paused download is continued only if this app paused it in
  that folder.
- A download never deletes another program's partial file (such as Firefox's
  `.part`) or a paused download of another file with the same name; it asks you
  to choose another name. **Discard** deletes only the app's own partial
  download. A file whose name ends in `.part` or `.fhdownload` is saved with
  "_" in place of that dot.
- **Folder shares:** each file shows its folder, and **Save all to folder**
  recreates the folders under the folder you choose (names made safe, never
  outside it). It flattened `a/README.md` and `b/README.md` into `README.md`
  and `README (1).md`.
- A download over several connections is charged once against a share's
  download limit. A 0- or 1-byte file is fetched with one request, without the
  size probe an older server charged as a download.
- On Windows, large downloads start at once: the partial file is no longer
  grown to its full size first, which made the disk write the whole file in
  zeros.
- A running download shows **Pause** and **Cancel** when you open its share
  again, is not started a second time by **Save all**, and tells you when it
  finishes even after you left the page. Resuming a paused download keeps its
  progress, also when the server cannot be reached. Pausing or cancelling one
  that waits behind others takes effect at once.
- A download the server refuses (file deleted or quarantined, no longer shared
  with you, download limit reached) says why at once, in your language, and
  leaves no empty partial file behind. A paused download of a file that has
  since been deleted or quarantined can be discarded from the share page. When
  your session has ended, a download stops and asks you to sign in.

## Uploads

- Uploads above the direct-upload limit (100 MB by default) wait out a dropped
  connection or a restarting server for up to about four minutes, and
  **Retry** continues a failed one from where the server stopped. An upload the
  server refuses at the very end (for example because the share ended
  meanwhile) shows as failed instead of done, and **Retry** uploads it again.
- **Cancel uploads** on the upload screen, and **Cancel** in **Add files** while
  files upload (closing its window cancels too). A cancelled upload is ended on
  the server, so it no longer holds up the share's notice. Signing out stops
  running uploads, and closing the app or signing out asks first while uploads
  run.
- **Add files** stays open when one of several files fails, with the reason
  under that file; **Upload** retries only the files that have not gone
  through, and the closing message says how many of how many were added.
- Recipients of a new share are told once all its files have uploaded and been
  scanned, instead of after 90 seconds without a new file.
- After a break, a direct upload no longer sends the file twice: the app renews
  the session first when less than half of its lifetime is left.
- Dropping a folder onto **New share** says that folders are not uploaded from
  the desktop app.

## Signing in and settings

- Pressing Enter again while signing in no longer starts a second sign-in or
  opens a second main window.
- A password sign-in to an account that still has to set up two-factor sign-in
  is refused with a message to set it up on the website first (or to use an API
  token), instead of opening a main window where everything failed.
- Signing in again keeps **Diagnostics logging** on when you turned it on in
  Settings. Settings shows the language you chose, and **Auto** no longer
  switches the account back to the sign-in language.

## Shares and secrets

- **Edit expiry** opens on the share's current expiry in the instance's time
  zone, so **OK** without changes keeps it. A date typed in another format
  (13.12.2026) shows an error instead of the button doing nothing, and
  **Never expires** greys out the time. **New share** starts from a fresh form
  after a share was sent.
- Share and file states (awaiting approval, rejected, scanning, ...) are shown
  in your language, and the Inbox/Outbox state filter can select every state; a
  share awaiting approval was missing under the default **Active**. The
  Sender/Recipient filter lists two people with the same name separately.
- A share's public link says "Locked until ..." only while the lock lasts.
- Escape acts only on the page you are looking at: it no longer closes a share
  or secret page in another tab, or clears a secret you revealed there.
- A late answer to an earlier recipient search no longer replaces the results
  for what you typed since. **Send a secret**, **Request a secret** and
  answering a request flag a passphrase longer than 256 characters before
  sending.
- Refreshing Inbox or Outbox, or switching to either, no longer rebuilds every
  row, so the window stays responsive with many shares.
- Error answers that are not in the server's usual format (a proxy's error page
  during an update) show a short translated message, "server is restarting"
  for a gateway error. Errors in the app's screens are written to `crash.log`.

## Security

- File names are shown and saved without text-direction control characters
  (such as right-to-left override), so a program can no longer pose as a PDF.
- The app accepts a server certificate only when its chain ends at a trusted
  root certificate; a cached intermediate certificate alone no longer does.
- With Diagnostics logging on, `app.log` no longer records the full address of
  each download, so it never holds a temporary download link.
- When signing in with an API token, changing the server address replaces the
  token with the one saved for that server (or empties it), so a token is never
  sent to another server.
- The `.exe` carries a GitHub build provenance attestation:
  `gh attestation verify fileheron-client.exe -R phoen-ix/fileHeron` checks
  where it was built. The published SHA-256 only checks that the download is
  not damaged.
- Released beside server v2.37.0.

# Desktop client 1.6.4

**Security fixes.**

Requires server **v2.6.1 or newer** (unchanged).

---

- **Open** on a public link now opens only a web address (`https://` or
  `http://`). The address comes from the server, and on Windows the browser
  call it used would also have run a file path or a network-share path.
- **Save all** also renames files called like the console devices
  `CONIN$` / `CONOUT$`, and names with spaces before the extension such as
  `NUL .log`, which Windows would otherwise treat as devices rather than files.
- Released beside server v2.31.0.

# Desktop client 1.6.3

**Bug fixes.**

Requires server **v2.6.1 or newer** (unchanged).

---

- **Download** and **Save all** are offered only for files that have finished
  their antivirus scan. Files still being scanned were offered too, and every
  such download failed ("scan in progress").
- A large upload (above the direct-upload limit, sent in resumable parts) no
  longer fails outright when the server briefly answers "bad gateway" while it
  updates, once its transfer has started; it retries the part and continues.
- A session that expired while a share page loaded its public link now signs
  you out cleanly instead of showing the page without the link.
- After adding files to a share with **Notify recipients** unticked, the app no
  longer claims that recipients could not be notified.
- Upload no longer sends your sign-in token to the upload server, which never
  used it.
- Released beside server v2.30.0.

# Desktop client 1.6.2

**Housekeeping, no behaviour change.**

Requires server **v2.6.1 or newer** (unchanged).

---

- Unused code removed (a never-called `normalised_server_url` helper and a
  `has_text` method nothing read) together with 21 texts in both languages
  that no screen used any more - leftovers of an older two-line toast.
- The two secret detail screens share one skeleton (header, back button,
  scrollable slots, the links section and the error toast after a background
  call), and the expiry and download-limit dialogs share one window frame.
  What each screen shows is unchanged.
- Released beside server v2.29.4.

# Desktop client 1.6.1

**Security and bug-fix updates to what the app carries inside it.**

Requires server **v2.6.1 or newer** (unchanged).

---

- The app carries setuptools 84.2.1 (was 84.0.0), which fixes a low-rated flaw
  (GHSA-xmj3-9gf7-h52w) in how setuptools installs Python packages on Windows.
  The app never installs packages, so the flaw could not be reached through
  it; the update stops security scanners from flagging the `.exe`.
- The app carries Python 3.15.2 (was 3.15.1), the newest bug-fix release.
- Features and settings are unchanged.

---

# Desktop client 1.6.0

**The app now runs on Python 3.15, and needs Windows 10 or newer.**

Requires server **v2.6.1 or newer** (unchanged).

---

## A current Python inside the app

The app carries its own copy of Python inside the `.exe`. Until now that was
Python 3.12.10 from April 2025: Python's makers stop publishing Windows builds
of a version once it only gets security fixes, so no fix made to Python 3.12
since then - or to the OpenSSL library it brings for secure connections -
reached the app. This version carries Python 3.15, which gets Windows builds
until about October 2028.

## Windows 10 or newer

Python 3.15 does not run on Windows 8.1, so **neither does this version of the
app**. Microsoft stopped updating Windows 8.1 in January 2023. On Windows 8.1,
stay on 1.5.2.

Features and settings are unchanged.

## Also

- Updated libraries: pydantic 2.14.0, platformdirs 4.12.4 and the time-zone
  database (tzdata 2026.5).
- certifi 2026.10.23 no longer carries the emSign root certificates, whose
  intermediate CA keys were compromised (PYSEC-2026-4320). The app also trusts
  the Windows certificate store, so it still trusts them where Windows does.

---

# Desktop client 1.5.2

**Outlined buttons are readable again in the light theme.**

Requires server **v2.6.1 or newer** (unchanged).

---

## Buttons that showed no text

Buttons drawn as an outline - **Back**, **Open folder**, **Cancel** and
**Discard** on the share page, **Settings** in the top bar, and the remove
button in **Add files** - showed white text on the light background, so they
looked like empty boxes. Their text now shows in both themes.

## Also

- A translated message (English and German) when the server cannot read an
  encrypted file (server v2.25.0 with encryption at rest on).
- Updated libraries: cryptography 50.0.2, platformdirs 4.12.2.

---

# Desktop client 1.5.1

**A share's public link now shows on its page in the app.**

Requires server **v2.6.1 or newer** (unchanged).

---

## The public link on the share page

The share page was meant to show a share's public link (since 0.5.3), but a
fault meant it never appeared. It does now, for the person who created the
share and for administrators:

- the link itself, with **Copy** and **Open**;
- whether it has a password, how many downloads are left, and whether you are
  notified on each download.

Recipients see no link, as before, and nothing changes for a share without one.

## Also

- On a share with a public link, the buttons at the bottom of the page (**Add
  files**, **Edit expiry**, **Edit limit**, **End share**, **Save all**) stay
  visible at the app's normal window size.

---

# Desktop client 1.5.0

**Secrets come to the desktop app: send, request, reveal and answer them in a
new Secrets tab.**

Requires server **v2.6.1 or newer** (unchanged). The Secrets tab needs server
**v2.24.0** with secrets switched on by an administrator; without that it is
simply not shown.

---

## The Secrets tab

- **Received, Sent and Requests:** the secrets sent to you, the ones you sent,
  and the requests you made or were asked to answer, with search and a filter
  for active or ended ones.
- **Reveal:** enter the passphrase if the secret has one (an answer to your
  own request may also ask for the passphrase you chose when asking).
  - The secret appears hidden behind dots until you press **Show**.
  - **Copy** works while it is hidden.
  - When you leave the page, the text is removed from the window.
  - A wrong passphrase is shown under the field and does not use up a view.
- **Your sent secrets:** who it went to, who viewed it and when, your links
  again, and **Burn now**.
- **Send a secret / Request a secret:** the same choices as in the web app -
  people and groups, and email addresses or a link where your administrator
  allows it, how often and how long it may be read, an optional passphrase.
  **Generate a password** fills in a random one. A list under the form says
  what is still missing before you can send.
- **Answering a request:** type the secret, optionally with a passphrase of
  your own, and send it. The person who asked is told.

---

# Desktop client 1.4.6

**A server restart no longer signs you out, and the app is built from pinned,
hash-checked parts.**

Requires server **v2.6.1 or newer** (unchanged).

---

## A brief server outage signed you out and paused your transfers

When your sign-in needed renewing at the moment the server was unavailable -
typically the few seconds an administrator's in-app update restarts it - the
app treated the failed renewal as the end of your session: it closed the main
window, paused every download and upload, and asked you to sign in again. Only
a real "your session is over" answer from the server does that now. A server
that is briefly unavailable shows "The server is not answering right now",
and your transfers keep their progress so you can resume them.

## Built from pinned, hash-checked dependencies

The Windows program is now assembled from an exact, checksum-verified list of
the libraries it contains, instead of whatever versions were newest on the day
it was built. Nothing changes in how the app looks or behaves; what is inside
it is now the same every time, and verifiable.

## Also

- A setup link without its token now shows a translated message.
- Two unused internal functions were removed.

---

# Desktop client 1.4.5

**Uploads that respect your server's limit, sign-ins that renew during a long
batch, and partial downloads that survive signing out.**

The client half of the 2026-09 audit: every module read, every fix pinned by a
test. Nothing changes in how you use the app; several things stop failing.

Requires server **v2.6.1 or newer** (unchanged). Against server v2.15.0 the new
"this file is in quarantine" refusal is shown in your language.

---

## Mid-size uploads failed on servers with a lowered upload limit

The app decided between a one-shot upload and a resumable one at a fixed 100
MB, while the server publishes the limit it actually enforces - and an
administrator can lower it. On such a server every file between the two limits
was sent the wrong way and refused, repeatably, while both smaller and larger
files worked. The app now reads the server's limit at sign-in, exactly as the
web app does.

## Uploads are queued, and a queued upload renews your sign-in

Every file in a batch used to start at once - forty files, forty simultaneous
uploads competing for one connection, every progress bar crawling. At most four
now upload at a time; the rest show *Pending* until a slot frees.

That made a latent gap real: a one-shot upload never renewed an expired sign-in
the way every other request does, so a file that started after the fifteen-
minute mark would have failed with "session expired". It renews now.

## A revoked API token left a dead screen

If the token this app signed in with was revoked or expired on the server, the
app stayed open with every panel reporting an error, and only Settings → Sign
out got you back to the login screen. It now returns to the login screen with
the server's reason, and a token that is refused at sign-in shows that reason
instead of a spinner that never stops.

## Interrupted downloads lost their Resume button until the next launch

When your sign-in expired in the middle of a download, the partial file stayed
on disk but the share page offered a plain *Download* again until you restarted
the app. Signing out, or being returned to the login screen, now pauses every
running download, keeps the partial, and offers *Resume* on your next visit.
"Save all" fetches two files at a time (each still over several connections)
instead of all of them at once.

## Smaller fixes

- Changing the language in Settings froze the window for the length of a
  server round-trip - the full timeout when the server was unreachable.
- The New share form offered a public link to accounts whose administrator has
  excluded them from creating one; they learned of it only after filling in the
  whole form. The section is hidden for them now.
- Ticking "Never" for the expiry greyed the date and left the time editable.
- A public-link download limit of 0 or less silently meant "unlimited"; it is
  refused like the share limit is.
- A resumable upload that failed for good waited its longest retry interval
  before saying so.
- A sign-in renewed during a request kept that request's own timeout on the
  retry; an unusual error reply from a proxy no longer breaks the error report
  itself; a hand-edited `config.json` with the wrong type in a field can no
  longer break downloads.

# Desktop client 1.4.4

**Signing in less often, and one wrong error message.**

A patch release, all of it in how the app renews your sign-in during long
transfers. Nothing about it is visible when everything is working; it matters on
a slow or restarting server.

Requires server **v2.6.1 or newer** (unchanged).

---

## A large download renewed your sign-in several times over

A big file is fetched over several connections at once, all sharing one sign-in.
When that sign-in came up for renewal mid-download — every fifteen minutes on a
long transfer — each connection renewed it separately.

The server allows exactly one of those, and treats the rest as suspicious. In
the worst case it reads as a stolen credential and revokes every session you
have, on every device, including your browser. On a long download that could
happen at every renewal.

The connections now share a single renewal.

## "Couldn't reach the server" when the server was fine

Resuming a download starts with a small probe request. If that probe met an
expired sign-in in a particular way, the app could retry it with the very
credential that had just been rejected, then report "Couldn't reach the server
to resume this download" — a wrong explanation for an expired session, and one
that repeats every time you try.

The probe now reports what it actually sent, so the renewal happens properly and
the download resumes.

---

# Desktop client 1.4.3

**Two faults found reviewing 1.4.2, one of them older than it.**

A patch release. 1.4.2 made Cancel stop the transfer instead of waiting for it;
this makes Cancel actually immediate, and fixes a much older bug that could
leave a downloaded file quietly incomplete.

Requires server **v2.6.1 or newer** (unchanged).

---

## A download could finish "successfully" while missing part of the file

The worst kind of bug for a file-transfer tool, and it predates 1.4.2.

A large file is fetched in several parts. If one part met an expired sign-in on
every one of its three attempts, that part gave up without reporting anything —
and the app treated silence as success. The finished file was the right size,
because the space is reserved up front, but the missing span was left as zeros.
Nothing said so, and resuming would not fetch it either, because that part had
been recorded as done.

It now fails the way any other unrecoverable part does, so the download reports
an error you can retry instead of handing you a damaged file.

## Cancel is now actually immediate

1.4.2 stopped waiting for the remaining parts, but still paused for up to two
seconds before removing the partial file — the wait was accidentally counting
parts that had already been dropped, so it always ran to its full timeout. It
now waits only for parts genuinely still running, which in practice means
Cancel returns at once.

# Desktop client 1.4.2

**Cancel stops now, and a failed download stops with it.**

Two faults in the same place: when a parallel download ended early - because
you cancelled it, or because one part of it failed for good - the app kept
downloading everything else first, and only then told you. Nothing was lost,
but a Cancel could take as long as the transfer it was cancelling.

Requires server **v2.6.1 or newer** (unchanged from 1.4.1).

---

## Cancel and Pause take effect immediately

A large file is fetched in several parts at once. Stopping the transfer waited
for every part still queued to be started and every part already running to
finish, before the app acted on your click. On a slow connection that is the
rest of the download - the one thing you had just said you did not want.

The remaining parts are now dropped, and the ones already running are told to
stop rather than discovered to have stopped.

## A part that fails for good no longer downloads the rest first

If one part of a download failed permanently, the app waited for the other
parts to finish downloading their share of the file, then threw all of it away
and reported the error it had been holding the whole time. On a multi-gigabyte
file that is hours of transfer with a guaranteed-useless result.

It now reports the failure straight away and stops the other parts. The partial
file and its resume point are kept exactly as before, so **Resume** still picks
up where it left off.

## Resuming after an interrupted download re-fetches less

Parts that had finished when a download was interrupted were sometimes not
recorded as finished, so resuming downloaded them a second time. The bytes were
always correct - this only cost time and bandwidth.

## A sign-in warning that could freeze the app

If signing in with an API token succeeded but the token could not be saved to
your keyring, the notice explaining that was delivered in a way that can lock up
the window on Windows. It now goes through the same path as every other message
from a background task.

# Desktop client 1.4.1

**Long transfers no longer die when your sign-in gets old.**

A download that took longer than your session's access token simply stopped -
and it stopped looking like a network problem, so there was nothing to tell you
that signing in again would fix it. Large files were the ones that hit it,
because they are the ones that take long enough.

Requires server **v2.6.1 or newer**.

---

## Downloads survive an expiring sign-in

Every byte transfer sent the same authorisation header it had captured when the
transfer started. Sessions expire (15 minutes by default), and nothing renewed
that header mid-transfer - so a segmented download of a large file would run
until the token aged out and then fail, no matter how much had already been
transferred. Resuming hit the same wall immediately.

Transfers now renew the session automatically and carry on. If the session has
genuinely ended, the app says so and returns you to the sign-in screen, instead
of reporting it as a connection failure.

## "Couldn't reach the server" when the server was fine

Resuming a paused download with an expired sign-in reported
`Couldn't reach the server to resume this download; try again` - and trying
again reproduced it forever, because nothing was renewing the session. That
message now only appears when the server really is unreachable.

# Desktop client 1.4.0

**The Windows release that actually gets tested on Windows.**

1.3.0 was tagged and never shipped: the timezone support it existed for was
silently dead on Windows, and nothing in CI had ever run this suite on the
platform this program is built for. Fixing that properly found a family of
Windows-only faults behind it. This release is that family.

Requires server **v2.6.1 or newer**.

---

## Expiry times were still wrong when you CREATE a share

1.3.1 fixed the *edit* dialog and left the *create* panel alone, so the two
halves of one feature disagreed with each other. Setting an expiry while
creating a share still used your laptop's timezone, not the instance's - and the
create panel didn't say which zone it meant, so there was nothing to notice.

Both surfaces now read the instance's zone, both label it, and both interpret
what you type the way the web interface does.

## Downloads no longer break on ordinary filenames

The server decides each file's name, and Windows forbids characters that are
perfectly legal everywhere else. A file called `Q3:final.xlsx` did not fail
visibly - it wrote into a hidden NTFS data stream, so the download "succeeded"
and nothing appeared in the folder. `<`, `>`, `"`, `|`, `?` and `*` failed the
save outright, and one such name in "Save all to folder" abandoned every file
after it in the batch with no error message at all.

Those characters are now stripped, each file in a batch stands on its own, and
anything that still cannot be saved is named in a message instead of vanishing.
Very long names are shortened to fit Windows' 260-character path limit rather
than failing at the last moment.

## Finishing a download no longer fails because something else was reading it

Windows refuses to rename a file another process has open - an antivirus
scanner, a search indexer, or a preview pane holding it for a fraction of a
second. A completed download could fail at the final step and then fail the same
way on every retry, permanently stuck at 100%. It now waits a moment and
retries.

## Large downloads start immediately

Reserving space for a multi-gigabyte download wrote the entire file in zeros
first, so a 4 GB transfer sat at 0% with no network activity for as long as the
disk took, then wrote it all over again for real. Space is now reserved without
that pass.

## Works behind corporate TLS inspection

The client now trusts the **Windows certificate store** as well as its built-in
list, so an organisation's own root CA - the kind a TLS-inspecting proxy uses -
is accepted exactly as your browser accepts it. Previously the browser reached
the server and the client alone could not, which looks like a server fault and
is not one. Uploads use the same trust, so a large upload can no longer fail
where signing in succeeded.

## Downloaded files carry their origin

Files saved by the client are now marked as coming from the internet, the same
mark browsers apply. Windows SmartScreen and Office Protected View treat them
with the same caution as a browser download - which matters, because the client
offers a one-click **Open** on a file the server named.

## Smaller things

- **"Folder" now selects the file.** It opened your default folder with nothing
  selected on every Windows machine.
- **File types are consistent between colleagues.** The type recorded on upload
  came from the uploader's Windows registry, so two people uploading the same
  `.csv` could label it differently for everyone who downloads it.
- **A token that can't be saved says so.** Where Windows credential storage is
  switched off by policy, sign-in worked and the token was silently discarded -
  you were asked for it again every launch with no explanation.
- **The timezone label is readable.** With no instance zone configured it showed
  a long localized Windows zone name; it now shows a plain UTC offset.
- `COM²`-style device names and a colon-prefixed drive letter are handled.

---

**Requires:** Windows. Download `fileheron-client.exe` below.

Unsigned, as before: the `.exe` carries no code-signing certificate, so Windows
SmartScreen will warn on first run. That is a deliberate choice.
