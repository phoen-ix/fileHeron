# Using file:Heron (end-user guide)

Part of the [file:Heron](../README.md) documentation.

Audience: anyone with an account - admin, employee, or client.

## Logging in

<img src="screenshots/login.png" alt="The sign-in page" width="800">

Open the app URL and you land on **Login**. Up to three ways to authenticate,
depending on what the admin configured:

1. **Email + password** (default). With 2FA on, submitting your password reveals one **Authentication code** field that accepts either a 6-digit TOTP code **or** a one-time recovery code (`XXXX-XXXX`; upper or lower case, the hyphen optional) - no toggle. **Use a passkey instead** there takes a passkey registered on `/account` in place of the code (only one that verifies you with a PIN or fingerprint).
2. **Passkey** - only while an admin has switched **passkey sign-in** on (`/admin/settings/twofa`): **Sign in with a passkey** needs no email and no password, and browsers that can also offer your passkeys in the email field's autofill. A passkey then also counts as two-factor authentication: with a passkey and no authenticator app, the password step ends with **Use your passkey**.
3. **SSO (OIDC)** - one **Sign in with {provider}** button per enabled provider. With two-factor authentication set up, SSO ends on a second-factor page: your code, or your passkey while passkey sign-in is on. A client account is connected to the provider on its first SSO sign-in when the provider confirms the same email; **staff (employees and admins) connect SSO once under Account → SSO connections**, after signing in with their password.

Five wrong passwords in a row **locks the account for 15 minutes** (you get one email,
deduplicated to once per 6 h). The lock stops password sign-in only: a passkey (while
passkey sign-in is on) or SSO still signs you in. After login you land on **Received**, unless you chose
another **default landing page** in `/account` or the admin switched the start page on.

## The page layout

- Top **brand mark** ("file:Heron") - back to home (or a static label if home is disabled).
- Centre nav: **Outbox**, **Inbox**, **New share** (plus **Approvals** if you're an approver, and **Secrets** when an admin has turned them on).
- Right: 🔔 **notification bell** (live via SSE), then your **name menu** (Account, Admin for admins, Sign out).
- One warm-amber accent on warm off-white; light theme only.

## Sending a share (`/share/new`)

<img src="screenshots/share-new.png" alt="The new-share form: three files queued, a subject and message, a person and a group as recipients, and a seven-day expiry" width="640">

1. **Pick recipients** - search shows who you may send to: staff find every colleague, every client and every group, whether or not they have worked with them before. (A client picks no recipients - what a client sends goes to the company; for a secret, a client finds their contacts, that is whoever invited them or is in a group with them, or every employee if the admin opened that.) Pick a **group** to address every current member (membership changes retroactively change who can read it).
2. **Drop files** - under 100 MB go via one multipart POST; larger use resumable TUS: a dropped connection carries on by itself, and **Retry** on a failed file continues where it stopped (a file added again - after a reload or on another share - starts over). A failed file you remove - on its own, with **Create another** after sending, or with **Cancel** when adding files to a share - is ended on the server too, so it no longer holds back the recipients' email. Total is capped by your quota. **Folders** keep their structure: drop a folder, or use **Choose a folder**, and the share page lists the files under their folders, the public link page too, and **Download all (ZIP)** recreates the tree.
3. **Subject** (optional) - defaults to the first file's name.
4. **Expiry** (required; staff only) - a client is not asked: the form says how long the company keeps the upload (the admin's setting, 30 days unless changed), and no download limit applies. For staff: a preset ("1 hour", "7 days", ...) counts from when the files are **ready to download**, so a long upload never eats into it; a date and time you type stays exact. A share is never expired while an upload into it is still running. After the expiry passes, the hourly cleanup deletes the bytes.
5. **Public link** (optional, if allowed) - set password, download-count limit, and "notify me on download". On the share's page the link's panel also shows **how often it was downloaded** (with or without a limit) and lets you give it a **readable address** such as `/d/preisliste-2027` beside its random one (3 to 60 letters, digits or hyphens; capitals become lowercase, umlauts are written out). Such an address can be guessed: use it for files that may be public, or set a password. A name whose link has ended can be used again. The URL is shown when the share is created and stays available on the share's page (owner and admins), with a QR code.

Recipients are emailed once the files can actually be downloaded - after the upload **and** the virus scan - so the link never answers "scan in progress". Files added to a share later are announced the same way.

If none of the files arrive (every upload refused, for example over your quota), the progress screen says so and offers **Discard share**. Otherwise the empty share stays in its recipients' lists until the cleanup ends it as failed, a few hours later.

Until the share can be sent, a list above **Create + send** says what is missing: no file yet, no recipient (or public link), or text typed into Recipients that was never picked from the list. An address with no account cannot be picked while *Recipients without an account* is off: clear the field (one click) and send the public link yourself - admins get a link to the switch.

**Recipients without an account** (off by default; *Admin → Sharing → Public links → Recipients without an account*). When an admin turns it on, anyone allowed to create public links can type an address that matches no one and pick *Send a download link to …*. The form then asks **Email the download link to these addresses** (ticked by default): ticked, the address is emailed the share's public link once the files have landed (and, if the share needs approval, once it is approved); unticked, it is only recorded and you send the link yourself. This is separate from *Notify recipient(s) by email*, which covers recipients with an account. No account is created, and the link's password is never in the mail - pass it on yourself. Everyone emailed shares the one link and its download counter. Under the approval scope *outbound to clients*, such a share is held for approval. The addresses are shown on the share page (to you, admins and approvers) until the share ends; the daily cleanup then forgets them, and the mail log keeps the record of the send for its retention window. A second switch makes the form ask whether to also **invite** each address as a client account (unticked by default); the link goes out either way.

## Receiving a share (`/inbox`)

<img src="screenshots/inbox.png" alt="A client's inbox with two shares from an employee" width="800">

The inbox lists shares addressed to you (directly or via a group). Per file you see a
**Download** button (scanned clean), "Scan in progress" (`425`), "Quarantined"
(`410`), or "Deleted" (`410`).

**If the antivirus flags a file you sent**, the share is withdrawn and you are told
(bell and mail). You are told again how it ended: an admin released the file and
the share is back, or the file was removed for good.

> **Client submissions are company-wide, by design.** A share a *client* sends in
> (an "inbound" share) is not addressed to one person: **every employee and admin
> can see and download it**. Another client sees it only through a group both are in
> **and** for which the admin switched on "Members see each other's uploads" - off
> unless set, so a broad group such as "all clients" shows nothing. Clients do not
> pick recipients — they send to the company. Every employee and admin can keep one
> upload longer or end it on its page; the client who sent it can withdraw it.
> Outbound shares (staff → client) are the opposite: only the named recipients and
> the members of recipient groups can see them. If you need per-recipient isolation
> for inbound files, fileHeron is not a multi-tenant platform and does not provide
> it. Tell your clients what the audience is before you invite them. Downloads stream via kernel `sendfile()`; each is
logged (your IP, user, file, timestamp). A **Download all (ZIP)** option streams the
whole share as one archive - built on the fly, never cached to disk, and
**resumable**: an interrupted archive download continues from where it stopped
rather than starting over, and the resume is not charged a second time against
the share's download budget.

## Managing your shares (`/outbox`)

<img src="screenshots/outbox.png" alt="The outbox filtered to every state, with active, revoked and expired shares" width="800">

Click column headers to **sort**; **filter** by recipient/sender/state (default =
active only)/free text; **group** by recipient or group. On a share's detail page:
**Edit expiry** (also while the share awaits approval, if its expiry is a date you
typed - a preset only starts counting once the files are ready), **End share**
(deletes bytes immediately), **Add files** and **Replace** on a file (creator-only, while active;
Replace uploads the new file first and then removes the old one, so the share and its public link
keep working - deleting a share's last file ends the share and its link for good, and the page
asks before it does), and the
**Public link panel** (sender and admins, while active: create / view / copy / change
the limit / revoke). The page names who the share went to - **People**, **Groups** and addresses
without an account - to its sender, to admins and to approvers; a recipient sees only
the groups they are in, never the other recipients. Outside addresses each show whether
their link was emailed, will be emailed when the files are ready, or was not emailed (send it
yourself). **Download**, **Preview** and **Download all** are shown only to someone who may
fetch the files, and not once the share's download limit is used up.

## Public links (anonymous recipients)

<img src="screenshots/public-link.png" alt="What an anonymous recipient sees after unlocking a password-protected public link: the message, the files and the downloads left" width="800">

The recipient opens `/d/{token}` (or the readable address the sender gave the link) - the
company's name at the top, subject + file list, no login; **Preview** and **Download** are two
buttons per file, and **Download all** saves an archive named after the subject. A password prompts
to unlock first (10 wrong tries in 15 min *from at least 3 different addresses*,
an IPv6 /64 network counting as one, locks the **link** for everyone; a single address just gets rate-limited, so one
attacker cannot lock your recipients out). Each
download decrements the counter atomically; at zero the link refuses further
downloads. An interrupted download - a single file or the whole-share ZIP - can
be resumed without spending another unit, as long as the server can corroborate
that it really was in flight; a bare `Range:` header from a fresh connection is
charged like any other download.

**Only a click on the page's Download button counts.** Many companies' mail
systems (Microsoft 365, Proofpoint, Mimecast) open every link in an incoming
email to check it, and used to spend a limited link before the recipient had
seen the mail. Opening the link costs nothing; the Download button asks the
server for a download address that works for a few minutes. A script that
fetches the download address directly has to `POST /api/public/{token}/download-ticket`
first, as the button does.

## In-browser preview

Supported files get a **Preview** button (in the share view and on `/d/{token}`) that
renders inline instead of downloading: **PDF**, raster images (**PNG / JPEG / GIF /
WebP**), and **plain text** (any `text/*`, shown as source). Content is served from a strict allowlist with
`nosniff` + a restrictive CSP; SVG is never inline-rendered and HTML is served as
`text/plain`. Admins can disable the whole feature at *Settings → General → File
preview*.

**Preview does not consume the download-count budget and is not logged as a
download.** It delivers the original file, so anyone who can preview a file can
save a copy of it without moving the counter — a preview-capable recipient is
always someone already authorised to download. Treat `download_limit` as a cap
on counted *download* actions, not as a hard cap on retrievals: if you need the
latter for images, PDFs or text files, turn preview off at *Settings → General →
File preview*. (Once the budget is fully spent, preview is refused too.)

## Share approval (four-eyes)

<img src="screenshots/approvals.png" alt="The approvals queue with one share waiting for review" width="800">

Optional, admin-controlled. When enabled, a new share enters **pending approval** -
recipients aren't notified and can't access anything until an **approver** approves
(or rejects with a reason). Approvers get an **Approvals** queue; senders see "pending"
or the rejection reason + a **Resubmit** button (files kept). Configure who approves,
which shares need it, whether approvers may open files to review them, and whether
approvers' own shares auto-approve, at *Settings → Share approval*. Off by default.

**Approval covers the content, not just the share.** A share is judged when it is
created, but its owner can keep adding files afterwards - so a file uploaded into
a share that was *already* approved is held for its own decision instead of
riding on the earlier one. The share itself stays live throughout: everything
already approved keeps downloading, and any public link keeps working. Approvers
see "N file(s) added after approval" on the share and can **release** them to
recipients or **discard** them - discarding deletes the files for good, so it asks
for a reason (optional; the sender is told, with it) and a second click, and if the
files changed meanwhile the form closes and the approver must look again. For the same reason, a public link can no longer
be attached to a share after it has been approved (ask an admin), a share
cannot be approved while a file is still uploading, and an approval is refused if
the contents changed since the approver opened the page.

**A public link leaves the organisation.** With the scope *outbound to clients*,
a share that carries a public link - or goes to an address without an account -
is held like one addressed to a client. Attaching a link later to a live share
that this policy would hold needs an admin (`409 APPROVAL_REQUIRED`); an
approver whose own shares are exempt may still attach one to their own share.

## Secrets (`/secrets`)

<img src="screenshots/secrets.png" alt="The secrets page: the Sent tab with one secret and its state" width="800">

Off by default (*Admin → Sharing & files → Secrets → Policy*); once an admin turns
it on, a **Secrets** link appears in the header. A secret is a password, a key or
any short text (up to 10,000 characters) for named people or a link. It can be
read a set number of times and/or until a date, and is then destroyed. Its text is
never put in an email: recipients are told that a secret is waiting and open it in
file:Heron.

**Sending** (`/secrets/new`):

1. **The secret** - type or paste it, or **Generate a password** (length and character classes; made in your browser).
2. **Label** (optional) - the only part anyone sees before revealing it, and the only part in notifications and mail. Don't put the secret there.
3. **Recipients** - people and groups, as for a share. If the admin allows it, staff can also type an **email address without an account** (each address gets its own link, mailed to it) and **create a link** to pass on themselves (chat, phone; with a QR code). Clients can send only to the employees they are connected to.
4. **Limits** - a view limit, an expiry, or both (at least one); whichever comes first ends the secret. The form starts at 1 view and 7 days, or the longest choice under the admin's maximum when that is shorter; an expiry past the maximum is listed as a reason the form cannot be sent. How the views count: **Each person** (everyone who can read it gets them, each group member too) or **All together** (one pool; once used, it is gone for all). With a group among the recipients there is a third choice, **Each recipient**: every person, address and the link gets the views, and a group's members share theirs, so the first member's view can use them up for the rest.
5. **Passphrase** (optional) - part of the encryption, not just a prompt: without it nobody can open the secret, not even the server's operator, and if it is lost the secret cannot be recovered. Tell the recipients another way. You may choose that too many wrong passphrases destroy the secret for that recipient.
6. **Notify me when it is viewed** (off by default) - a notice for each view, and one when the secret is used up or expires unread.

**Receiving.** A secret addressed to you is under **Secrets → Received**, and you
are notified. Only the **Reveal** button uses a view: opening the page or a link
costs nothing (mail scanners open links before people do). When it was the last
view the page says so - copy it then. A group member can read a secret if they
were in the group when it was sent **and** still are. A wrong passphrase never
uses a view. Repeated wrong passphrases are slowed down, and a link is locked for
a while only when they come from several addresses, so one person guessing cannot
lock the real recipient out. If the sender or the admin chose so, too many wrong
passphrases instead destroy the secret for that recipient.

**Status.** Under **Secrets → Sent** the sender sees each secret's views left,
who viewed it and when (with the address for a view through a link or an email
link), and can **Burn now**, copy their links again, **replace the link** (a new
URL with a fresh count) or remove it. Neither the sender nor an admin can read
the secret itself. A link opens `/s#...`: the part after `#` never leaves the
browser, so the token reaches no proxy or access log.

**When a secret ends** - its views used, its expiry passed, or burned - its
encrypted text, its key and its links are deleted from the database at once. The
record (label, recipients, view log) is kept for 90 days (*Data retention &
storage*, `0` keeps it), then pruned.

**Requesting a secret** (`/secrets/requests/new`, or *Request a secret* on the
Secrets page). Instead of sending, you ask someone for a password: say what you
need (and an optional note - both are shown to whoever may answer, so never put a
secret there), whom you ask (people, groups, addresses without an account - each
mailed its own answer link - and/or a link you pass on yourself, under the same
rules as sending), how long the request stays open, and how the answer may be
read (views and/or how long after it arrives). The person asked types the secret
on the request page (or on the `/r#...` page behind a link, without an account),
optionally with a passphrase of their own. **The first answer closes the
request**: every other link stops working, and the answer arrives as a secret that
only you can open (you are told in-app and by mail). If you set a **passphrase**
when asking, the answer is encrypted to it: nobody, the server included, can open
it without that passphrase, and nobody has to pass a passphrase to you. Requests
are under **Secrets → Requests**. *Asked by me* shows every request you made,
whatever became of it; *Asked of me* opens on the ones you can still answer. The
secrets lists work the same way: *Sent* shows every secret you sent, *Received*
the ones you can still open. Where a filter hides everything, the list says so
and offers **Show all**. You can cancel an
open one, copy its links again, and discard the answer unread. An unanswered
request expires at its time and you are told.

<details>
<summary>How a secret is protected</summary>

- **Encryption.** Each secret's text is encrypted with a key made for it alone. That key is wrapped by the instance key (derived from `JWT_SECRET`, like TOTP secrets) and, with a passphrase, by an Argon2id key derived from the passphrase underneath. The passphrase is stored nowhere. `backend/scripts/rotate_jwt_secret.py` re-wraps the outer layer without needing any passphrase.
- **Only recipients read it.** The text is in exactly one response: the reveal. Audit rows, webhooks and logs carry the label, ids and counts - never the text, a token or an address (the audit log counts addresses). Notifications and mail never carry the text; the sender's "viewed" notice names who viewed it - the person, or the address or link and its IP.
- **Counting.** A view is claimed by one conditional `UPDATE ... WHERE views_used < limit` while the secret's row is locked, so two people revealing the last view at once cannot both get it.
- **Tokens.** A link token is 43 random characters; the server stores its SHA-256 for lookup and an encrypted copy so the sender can copy the link again (showing it again is audited). The page posts the token in a request body, never in a URL, and the mail log masks it (`/s#<redacted>`, no resend).
- **Ending is final.** Burned, expired and used-up secrets cannot be recovered from the database. A configuration import burns every active secret, and erasing a user deletes the secrets they sent.
- **Requests.** An answer to a request is an ordinary secret whose only reader is the requester - the same encryption, counting and shredding. The requester's passphrase is turned into a key pair when asking and only the **public** key is kept; the answer is sealed to it inside the instance layer, so opening it needs the passphrase again. The first answer is claimed by one conditional `UPDATE` while the request row is locked, so two answers cannot both land. Answer links ride `/r#<token>` like secret links.
- **API.** `/api/secrets` with six token scopes: `secrets:send` (also: answering a request), `secrets:read` (metadata, never the text), `secrets:reveal` (the text), `secrets:manage` (burn; create, replace or remove the link), `secrets:links` (read the links back) and `secrets:request` (ask for a secret: `/api/secret-requests`). Link and address holders use `POST /api/public/secrets/peek` (free) and `/reveal`, and `POST /api/public/secret-requests/peek` (free) and `/answer`.
- **Desktop client.** A **Secrets** tab, shown when the server has secrets switched on: received, sent and requests, sending and requesting, revealing (masked until *Show*; *Copy* works while masked), answering a request, and the sender's status, links and *Burn now*. Links and addresses (the `/s` and `/r` pages) are opened in a browser.

</details>

## Account page (`/account`)

<img src="screenshots/account.png" alt="The account page with its section quick-nav" width="800">

A single scrollable page (left quick-nav with scroll-spy):

- **Profile** - display name and language, saved at once. The languages are English, **Deutsch (Sie)** and **Deutsch (du)**: German comes in both forms of address, and your choice also decides how the mails you get are worded. Until you choose, the form your administrator set applies.
- **Default landing page** - where you go after login.
- **Password** - checked against HaveIBeenPwned (k-anonymity, no plaintext sent).
- **Sessions** - every active session (browser + last-seen IP, 24-h timestamps); revoke any. Per-user cap (default 10): an 11th sign-in evicts your oldest and notifies you.
- **Two-factor (TOTP)** - QR + secret, confirm with your password, get 10 one-time recovery codes.
- **Recovery codes** / **Passkeys** - regenerate codes; register/remove WebAuthn authenticators (both ask for your password: a passkey can be your second factor). While passkey sign-in is on, a passkey kept on the device is marked **Signs in without a password** - keep a second one, or an authenticator app, in case you lose that device.
- **SSO connections** - connect/disconnect OIDC providers; connecting asks for your password (an account without one sets it with Forgot password first) and refuses on email mismatch.
- **Email address** - change your sign-in email (if the admin's [email-change policy](admin-guide.md#policies--settings) allows it), via a confirm-by-email flow.
- **Notifications** - per-category channel (off / email / in-app / both). Security-critical types (password reset, sign-in alerts) are shown but **locked on**. Admins also get one row per **operational alert** type, grouped (Antivirus, Storage, Scheduled tasks, Services, Security, Updates, Housekeeping): choose for each whether it is mailed - see the [admin guide](admin-guide.md#operational-alerts).
- **API tokens** - if policy allows: **Full access** or **Limited** (tick exactly what it may do across *Sharing*, *Files* and *Secrets*); a limited token is refused (`403 INSUFFICIENT_SCOPE`) outside its scopes. Plaintext shown once. A token an administrator switched off is marked so in the list; it is refused until they reactivate it.

Every email carries a **Manage subscriptions** footer link (and ordinary
notifications an **Unsubscribe** link) that works **without logging in** via a
signed token, plus native RFC 8058 one-click unsubscribe. The Unsubscribe link
opens the page and offers the change; one press of its **Unsubscribe** button
applies it. Links that confirm or cancel an email change, or verify an address,
work the same way: the page says what the link does and waits for the button -
opening a link changes nothing, so a mail security scanner that opens it for you
changes nothing either. If a 2FA enforcement policy
covers your role/group, navigation forwards you to `/account/2fa` until you enrol.
