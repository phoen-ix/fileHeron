# Email: notifications, templates, mail log

Engineering deep dive, split out of `CLAUDE.md`. The root file keeps a short
summary and points here. Read this before changing the code listed below.

**Code:** `backend/app/services/{notification,notification_prefs,email,email_placeholders,mail_log,mail_test_gate,unsubscribe_token,sse,sse_token}.py`, `backend/app/utils/emailing.py`, `backend/app/templates/email/`, `backend/app/routers/{notifications,notification_subscriptions}.py`, `backend/app/routers/admin/{mail,email_templates}.py`, `backend/app/workers/send_email.py`, `frontend/src/components/NotificationBell.vue`, `frontend/src/composables/useSSE.ts`

## Email: notifications, templates, mail log

**Single funnel `services/notification.py::dispatch(db, user, category, payload,
*, email_to=None)`** - **every** callsite goes through it (no direct
`notifications` writes, no direct `send_email_job`): resolves channel (pref row →
`_DEFAULT_CHANNEL`), writes a row unless `off`, renders the locale template +
enqueues `send_email_job` when the channel includes email and `email_to` is
given. Failures are logged, never propagated. Categories + defaults:
`models/notification.py::NotificationCategory` + `_DEFAULT_CHANNEL`. Fan-outs use
`job_queue.enqueue_many` (one pool); `dispatch` accumulates on `db.info` and pairs
its `run_after_commit` flush with a `run_after_rollback` clear - without the
latter a rolled-back batch is silently adopted by the next dispatch on that
session.

- **Every mail's headers are set in `utils/emailing.py::build_message`, and From goes through `formataddr`, never an f-string.** The product's own name has a colon, and an unquoted `file:Heron <x@y>` is RFC 5322 GROUP syntax: every mail shipped as `From: file:Heron <…>;`, with no Date and no Message-ID, until v2.23.1 - Gmail rejects that, rspamd scores it, DMARC cannot take a domain from it. `build_message` also sets `Auto-Submitted: auto-generated` + `X-Auto-Response-Suppress: All` on every mail and strips the `MIME-Version` that `add_alternative` stamps on sub-parts. `test_email_headers.py` asserts on the RE-PARSED bytes; the object's own header view looks plausible either way.
- **`render_email` empties whitespace-only lines in the HTML.** Every template's layout left some (indented block tags, the optional footer lines), and quoted-printable spells each as a visible `=20` line, which reads as table rows that rendered empty. Pinned for every slug and locale in `test_email_template_matrix.py`.
- **`_resolve_subject` renders a key the payload lacks as EMPTY, never the raw template.** It returned the literal `{braces}` on a KeyError; it now trims what a missing field leaves (a trailing `: `, an empty `()`). `ops_alert`'s subject carries `{reason}`, which all eight senders pass.
- **A transient send failure is retried for about 1 h 51 min** (`workers/send_email.py::_RETRY_DEFERS_SEC`: 10 s, 1 min, 5 min, 15 min, 30 min, 60 min). It gave up 2 min 47 s after the first try, and a 3-5 minute network outage on 2026-10-07 failed every mail sent in it for good. `SEND_EMAIL_MAX_TRIES` is derived from that schedule and registered WITH the job (`func(..., max_tries=)`), so arq and the job's last-try finalization read one number; `_already_sent` keeps a redelivery from sending twice.
- **A failed scheduled job reaches an admin's inbox once.** It goes out as `cron_tracker`'s ops alert and through the error-alert pipeline; where `error_alert.mails_admin_for` says the pipeline will mail that admin (alerts on, the job's flag, recipients = admins, their own `server_error` preference), the ops alert is dispatched with `email_to=None` - bell only. Everywhere else the ops-alert mail still goes, so turning error alerts off never silences a failure.

### Unsubscribe: THREE tiers, not two

- `LOCKED_CATEGORIES` (`reset_password`, `login_alert`) = cannot be disabled at all; `effective_channel` ignores any stored row and forces the default.
- `NO_ONE_CLICK_CATEGORIES` (`ops_alert`, `server_error`) = **switchable deliberately on the preferences page, never by one tap from an email.** These are the instance reporting that it is broken, and as ordinary opt-out categories every alert shipped `List-Unsubscribe` + `List-Unsubscribe-Post`, so one tap on the mail client's Unsubscribe button ended alerting permanently and silently - on an instance where ONE admin may be the only recipient. **Do not "simplify" this into `LOCKED_CATEGORIES`**: locked also means read-only + forced-to-default, which would DOWNGRADE an admin who deliberately chose `both`.
- Everything else = fully opt-out-able.
- **`ops_alert` is chosen per TOPIC - its `reason` - not per category** (`notification_prefs.topics_of`, `admin_alerts.OPS_REASONS`; table `user_notification_topic_preferences`). It was one row for sixteen different alarms and notices, defaulting to the bell only. `list_preferences` returns one `PrefRow` per reason (`topic`, `group`) and none for the category; an update keys a topic `ops_alert:<reason>` in the same `preferences` map, through the same `update_preferences` both routes call. `effective_channel(db, user_id, category, topic=)` is: the topic's row, else the user's stored CATEGORY row (an admin who chose before the split keeps that choice for every reason), else the reason's own default - `both` for an alarm, `in_app` for a notice. `notification.dispatch` passes `payload["reason"]`; a reason nobody registered falls to the category default, now `both`. The tier above is unchanged: every topic row is `one_click: false`. Pinned by `tests/test_ops_alert_preferences.py`.
- **The guard that actually holds is in `notification_prefs.unsubscribe_category`**, the chokepoint both `/one-click` (RFC 8058) and `/unsubscribe` (the SPA's `?off=`) call - NOT the footer emission, because mail already delivered still carries a live `?off=` and one-click URL. `/one-click` stays **200** on refusal (a 4xx just shows the recipient a mail-client error) but its BODY says what happened.
- **A page reached from a mailed link changes nothing when it LOADS.** Mail link scanners (Microsoft 365, Proofpoint, Mimecast) open every link in a mail and render the page in a real browser, scripts and all; the manage page applied `?off=` as it mounted, so on 2026-11-20 and 2026-11-26 a user was unsubscribed within 80 seconds of the mail going out, and the owner of a link stopped hearing about its downloads after the first two mails. `?off=` now OFFERS (`ManageNotifications.vue`, the `unsubscribe-ask` banner) and the button applies; `/one-click` is unaffected - RFC 8058 exists because a scanner sends GETs, and that POST comes from the mail client on the reader's click. Pinned over every public route by `backend/tests/test_frontend_mailed_links.py` (no non-GET API call reachable from a public page's mount code; a POST that only reads is declared there), and end to end by use case U28.
- **Every preference that moves writes a `notification_preference_changed` audit row** (`notification_prefs._audit_change`: preference, from, to, and `via` = `account` / `mail_link` / `one_click`; `via` is a required keyword of `update_preferences` and `unsubscribe_category`, so a new caller has to say which door it is). There was none, which is why a scanner switching preferences off went unnoticed.
- **`List-Unsubscribe-Post` must read exactly `List-Unsubscribe=One-Click`** (`utils/emailing.py::ONE_CLICK_POST_VALUE`, RFC 8058 §3.1, matched literally by clients); it read `List=One-Click` for as long as the header existed, degrading one-click to the mailto fallback. `List-Unsubscribe` carries the one-click HTTPS URI only (`email.list_unsubscribe_header`); the `mailto:` alternative to the From address was dropped because nothing processes such a mail - a client that used it told the user they were unsubscribed while the mails kept coming. The footer's manage link remains. `build_message` is split out of `send_email` purely so a test can assert the header on the built object.
- **`PreferenceItem.from_row` is the ONE serialiser** - the token-authed manage route and the signed-in account route each hand-built the payload, so a flag added to one was absent from the other, and both flags decide whether an alert can be switched off.
- **The unsubscribe token is a second bearer credential** - it reads a user's display name and whole preference matrix and mutates it - so it carries an issue time, `<uid>.<iat>.<exp>.<sig>`, and is invalidated by a password change, a reset, sign-out-all and an admin revoke-all. **The revocation check is in `routers/notification_subscriptions.py::_resolve`, NOT in `unsubscribe_token.verify_full`** (signature + expiry only), so probing the latter alone reports a revoked token as valid. **TTL is 30 days** (was 180): the token travels in a URL PATH, so every hop logs it verbatim - a live one was found in the reference host's world-readable Traefik access log. **It is carried by TWO routes** - the SPA's `/manage-notifications/<t>` and the API's `/api/notification-subscriptions/<t>` - so anything that redacts or matches it must key on the token SHAPE, never on one route. **Legacy three-part tokens are still accepted and must report `iat=None`, never 0**: they are in mail already delivered, and the epoch would make every one look older than any revocation mark and lock the whole population out.
- **The footer token is redacted at rest and re-minted on the way out** (`mail_log._FOOTER_LINK_RE` / `remint_footer`). Anything that re-sends a STORED body must call `remint_footer`, or it ships `/manage-notifications/<redacted>` as a working link. Only `routers/admin/mail.py`'s resend does this today; `dispatch` never reads the body back.

### In-app bell + SSE

- `services/sse.py` Redis pubsub per-user channel `fh:sse:{user_id}`; the dispatcher publishes when the channel is `in_app`/`both`. Bell in `NotificationBell.vue`. A click follows a same-site path, or an absolute http(s) `link_url` by its path + query + hash (mails need the absolute URL, and its origin is the public site URL, not necessarily the page's); anything else is not followed and the item is kept. `remove()` treats a 404 `NOTIFICATION_NOT_FOUND` as already gone (re-reads the list) and on any other failure puts back only that item. **In `stream_for_user`, everything after the `subscribe` runs inside the one `try/finally` that unsubscribes and closes the client** - the catch-up replay yields, so a client that drops during it closes the generator there, and with the replay outside the try (until 2026-11-08) that leaked a pubsub and a connection per disconnect. Pinned in `test_sse.py`.
- **A fan-out's live pushes are batched per commit like its emails** (`notification._batch_after_commit` → `sse.publish_many`: one connection, one pipeline). They were one `publish_sync` - a client and, from a sync route, an `asyncio.run` - per recipient. The rollback discard and pop-on-flush are shared with the email batch; `test_sse_batching.py` pins both.
- **Connection lifetime is 60s BY DESIGN** (deterministic reconnect beats proxy timeouts) - the server emits `: close` on TTL and the frontend reconnects with `Last-Event-Id`. EventSource auth via `?token=` (signed, 300s TTL - longer than the stream because browsers defer a background-tab connect long past the mint).
- **A route that authenticates via a signed `?token=` cannot live behind `_gate`.** The gate calls `get_actor`, which requires an `Authorization` header - exactly what EventSource cannot send. `admin.stream_router` and `notifications.stream_router` are mounted ungated in `main.py` and must stay so; folding either back re-breaks it as a 401 that looks like any other. The evidence is the CODE: `AUTH_REQUIRED` = the gate refused it, `INVALID_SSE_TOKEN` = the handler ran. The admin live-status route had never once connected because of this.
- **The stream token honours `sessions_invalidated_at`** via `jwt_session.was_issued_before_revocation` - a revoked session otherwise kept reading `/api/notifications/stream` for the token's remaining life.
- **Both streams resolve their caller through ONE function, `sse_token.resolve_stream_user`** (signed `?token=` or `Authorization: Bearer`; the revocation mark, a disabled account, and on the Bearer path the mandatory-2FA gate); the admin stream adds only its role check. Each route resolved its caller by hand, and the mandatory-2FA check had landed in one of the two (audit 2026-12-06).
- **`useSSE` hands a NAMED frame (`event: x`) to `onMessage` only for the names its caller lists in `events`** - an EventSource delivers a named frame only to listeners of that name, never to `onmessage`. The bell lists `notification`; the System and Scheduled tasks pages list `cron_run`, the name `cron_tracker` gives its admin-stream frames (`sse.py` names every admin frame). Those two pages had no live status from `01e761b1` until 2026-12-06, because `useSSE` listened for `notification` alone.
- **A stream slot expires on its own** (`sse._SLOT_LIFETIME_SEC` = `CONNECTION_TTL_SEC` + 30 s). The slot is taken before the response and freed in the body's `finally`, which never runs for a body Starlette never starts (the client left between auth and the response start: a tab closed or reloaded, logout's `es.close()`); five such leaks left that user's bell or admin System page answering 429 `TOO_MANY_STREAMS` until a restart. The counters hold acquisition times and drop the stale ones on acquire.
- **Reverse-proxy:** `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`, `Connection: keep-alive`. **Don't add buffering middleware in Traefik labels.**
- `_catchup_frames` genuinely never raises now - `SessionLocal()` must stay inside its try; outside, the one failure its docstring promised to absorb was the one that killed a live stream.

### Mail log

Every outbound email → `email_log` via funnel `services/mail_log.py`; admin at
`/admin/mail-log`.

- **`via`:** *queued* (notifications - `dispatch` renders once, worker `workers/send_email.py` finalizes the row by id), *direct* (auth-flow), *test* / *dev_fallback* (SMTP unconfigured), *resend*. `send_email_job` declines a redelivery whose row already says `sent`.
- **A mail that could not leave is not `sent`.** `utils/emailing.send_email` returns a `Delivery`: `sent`, `printed` (no SMTP host outside production: the dev printout, logged `sent` via `dev_fallback` as before) or `not_configured` (no SMTP host in production: nothing left). Both senders - the worker and `email.send_resolved` - log `not_configured` as `failed` with `error_class="MailNotConfigured"` and `emailing.NOT_CONFIGURED_MESSAGE`, keep the row's `via` (so Resend works once mail is set up), do not retry, do not raise and write no `email_undeliverable` audit. It was logged as `sent`: on a fresh production install the first invitation was listed as sent and nothing had left (F-025). `tests/test_mail_dev_fallback.py` runs both senders with the real `send_email`.
- **A mail whose `send_email_job` never reaches the queue is recorded as unsent.** Only the worker moves a row out of `queued`, so a failed push (Valkey restarting or unreachable as the producer committed) left the row `queued` forever with a log line as the only trace - for a share's or secret's outside recipient, a masked row nobody can resend. `job_queue._record_lost_mail` (both fire-and-forget entry points, the plain and the running-loop path) hands every `send_email_job` of a failed push to `mail_log.fail_unqueued`: the row becomes `error` / `EnqueueFailed` (only while still `queued` with `attempts = 0`; a row the worker already touched is the worker's) and each mail gets an `email_undeliverable` audit row (`mail_log.audit_undeliverable`, the worker's bounce writer too), so ops_check's `smtp_failing` alert fires within the hour. A mail-log resend whose push fails does the same for its new row and answers 503 `REDIS_UNAVAILABLE`. An outside recipient's `notified_at` stays set: it is stamped in the producer's transaction and the push happens after the commit, so the trace is the mail-log row and the alert.
- **Masking (fail-closed):** `mask_sensitive` redacts tokens in reset/verify/register URLs; forced for auth-link categories; any regex error → placeholder (never persist a live token). `masked` (or via test/dev_fallback) **disables resend**. **The subject goes through the same mask** (`mail_log._mask_subject`), and a redacted subject sets `masked` too - it is listed, searched and exported.
- **A resend about an account goes to the address it has NOW** (`routers/admin/mail.py::resend_mail`, the stored-address rule in CLAUDE.md §Conventions): the logged address may be one the user has since left, and the copy carries a freshly minted footer token.
- **Retention** `retention.email_log_days` (90, 0 disables). **Erasure** scrubs the target's rows in place (PII gone, flow counts kept).

### Email templates

Overrides: `models/email_template_override.py` `UNIQUE(slug, locale)`;
`services/email.py::render_email` consults the table first and falls back to the
built-in filesystem Jinja template - **"Reset to default" just deletes the row**.
Body is **HTML** (`body_html`); legacy `body_markdown` stays NOT NULL written
`""`. Stored **raw** (token hrefs like `[RESET_URL]` must survive the editor),
**sanitised at render**, then alignment classes inlined for mail clients
(`email.py::_inline_alignment`). NULL subject = inherit from `subjects.json`;
`_load_override` falls back to `en`. Placeholder registry:
`services/email_placeholders.py`.

- **Every slug ships FOUR files**: `{en,de}` × `{txt,html}`. `tests/test_email_template_matrix.py` is the ratchet - it takes the slug list from `subjects.json`, **never a hand-written list**, requires all four files BY FULL PATH, renders every combination, and asserts en and de render DIFFERENT html - what catches a missing `de/` file hiding behind the en fallback.
- **`server_error` is SHARED with `backend/scripts/send_ops_alert.py`**, which passes `source="ops"` and no method, path, status or exception type - without an `ops` branch the template rendered four literal `None`s on the mail that tells an operator their backups have stopped. The script must spell the count `occurrence_count`, the key the template reads. Both pinned by `tests/test_ops_alert_rendering.py`, with a control that the HTTP path still renders its request line.
- **`_render`'s locale fallback must stay `except TemplateNotFound`** - a bare `Exception` let a SYNTAX ERROR in a `de/` template fall through to `en/`, so the recipient got a German text part beside an English HTML part, silently.
- **The layout DEFINES `{% block subject %}` with a default.** Only calling `{{ self.subject() }}` made the block mandatory in every child, which left `release_available.html.j2` dead in both locales for its whole life (`UndefinedError` into `render_email`'s bare `except`, nothing logged). Do not remove the default.
- **Guard the German footer date on TRUTHINESS, not `is defined`** - `_wrap_layout` passes `now=ctx.get("now")` unconditionally, so on the admin-override path the name is defined and None, which is how every German email shipped a dangling `Empfangsdatum: .`
- **`_components.html.j2` must keep its `.html.j2` suffix** - that is what puts it inside `select_autoescape(enabled_extensions=("html.j2",))`; renaming it silently turns escaping OFF inside every macro body. It is imported WITHOUT context on purpose: `dt_locale` is a `@pass_context` filter, so a macro calling it would read an empty context and format every timestamp in UTC - format at the call site. Every content macro accepts both a plain argument and a `{% call %}` body; a `caller()`-only macro raises "No caller defined", which `render_email` turns into a silently text-only email.
- **An auth token must stay in the canonical `href="…/reset-password/<token>"` path form.** `mail_log.mask_bodies` masks BOTH bodies, but `_AUTH_LINK_RE` only matches that shape, and a non-match returns the body VERBATIM while `masked=True` still claims it was handled. Wrapping, URL-encoding or line-breaking the link defeats masking silently. Pinned per slug, with a negative control.
- **A one-time-link placeholder never goes in a subject.** The editor refuses it there (`email_templates._validate_content`, 400 `LINK_PLACEHOLDER_IN_SUBJECT`, via `email_placeholders.auth_link_tokens`), and `email.render_override` never substitutes one into an override subject, so a row saved before the refusal sends the placeholder, not a live token: audit rows and logs keep subjects unmasked.
- **An `en` override standing in for a missing locale renders entirely in English** (`render_email` switches the render locale to `override.locale`): subject, layout `lang`, footer and date format. A German recipient used to get the English body under the German subject and footer.
- **A placeholder whose value is a time is declared `kind="datetime"`**; `test_email_template_matrix.py::test_a_placeholder_for_a_time_is_declared_a_datetime` derives the set from the built-in templates' `|dt_locale` keys - declared text, a `lockout_warning` override's `[LOCKED_UNTIL]` printed the raw naive-UTC ISO string.
- **A placeholder whose value is a byte count is declared `kind="size"`**, and a built-in template writes it `|size_locale(locale)` (`email_placeholders.format_size`: "38.6 MB", German "38,6 MB", the web app's rounding). The `public_link_downloaded` mail said "Size: 40476672 bytes"; `[FILE_SIZE]` is the only such placeholder today.
- **`admin_alerts.notify_admins` marks every copy it sends `for_admin: True`**; `file_quarantined` branches on it to name the uploader instead of greeting the admin as the uploader. An admin-authored override of `file_quarantined` still has one body for both audiences.
- **Admin overrides stay plain by construction** - `richtext.sanitize_html` strips every `style` attribute, so an override can never carry the built-in styling; `_default_body` seeds the editor from the `.txt.j2` deliberately. Don't "fix" it by widening the sanitiser.

### Languages, the two German forms, and what the server words itself

`backend/app/languages.py` is the server's one list of languages (the set is
`models.user.Locale`). `services/email.py` derives the template directories,
subject books and date formats from it; `tests/test_languages_one_list.py`
keeps the two request shapes that still name a field per language in step.
`docs/adding-a-language.md` is the procedure.

- **A form of address is an overlay, never a locale.** `users.formality`
  (`formal` / `informal` / NULL = the instance's `branding.informal_default`)
  sits beside `users.locale`; `languages.message_locale` gives `de` or `de-du`
  and `languages.chain` the places a text is looked for: `de-du`, `de`, `en`.
  `templates/email/de-du/` holds only the mails and subjects whose wording
  differs (the test fails on a file identical to its `de/` twin). A new value
  in `users.locale` instead would have locked those users out after a Rollback:
  the previous release reads the column through its own enum.
- **`render_email` picks the form itself**: the recipient's own, else the
  instance's - which is also what a person without an account gets. An admin's
  override of a mail is kept per LANGUAGE and stands for both forms.
- **A text the code words is a phrase, not a string** (`services/phrases.py`,
  `templates/email/<language>/phrases.json`). The code that knows the facts
  does not know the reader - one alert goes to admins of several languages -
  so it hands over a recipe: `phrases.say(payload, "detail", key, **values)`
  stores the English wording in the field (for the webhook, an older release,
  anything that reads the payload as it is) and the recipe under
  `payload["_phrases"]`. `notification.dispatch` words it for the reader before
  the bell's row is stored, `render_email` before a mail is rendered. A value
  may be a recipe, a list of recipes, or `phrases.moment(dt)` for a time in the
  reader's format. `tests/test_phrases.py` reads every literal key the app
  hands to `phrases.*` and requires it in the English book.
- **An ops alert's subject and headline are `ops.<reason>`**, derived in
  `render_email` (`_ops_headline`) from the reason and the three values a
  sentence may name (`admin_alerts.HEADLINE_VALUES`); a reason no phrase knows
  keeps its code. The reason itself is one row ("Kennung"). `page_url` is the
  notification's own `link_url`, added by `dispatch`. A `server_error` mail's
  `what` is derived the same way (`_error_what`), for every sender including
  `scripts/send_ops_alert.py`.
- **A scheduled task's name and sentence are `task.<name>.title` / `.help`**;
  `CronSpec` carries no wording. `/api/admin/crons` returns both in the asking
  admin's language.
- **A mail placeholder's name and help are `placeholder.<key>.label` / `.help`**
  (`email_placeholders.Placeholder.key`; `placeholders_for_ui(slug, code)`), and
  what the SMTP and IMAP test routes word themselves is `hint.smtp.*` /
  `hint.imap.*`: the builders answer a key and the route words it for the
  asking admin (`email.smtp_error_payload(exc, code=...)`,
  `imap_poll.test_connection(..., code=...)`). The mail server's own error text
  stays as the server sent it. All three were English literals shown on a
  German admin page (`tests/test_phrases.py`).
- **A list a page shows is sent as facts, not as a sentence**: the admin file
  list carries `recipients` (first person and role, first group, how many
  more) and `utils/recipientsLine.ts` words it; `recipients_summary` is the
  same in English for readers of the API only.
- **The date format follows the language, not the country**: German is
  `de_DE` in Babel and `de-DE` in the browser ("27.12.2026", "Januar").

### The mail test-connection gate

**`services/mail_test_gate.py`'s condition is an INTERSECTION**: the stored
SMTP/IMAP secret may only travel to the SAVED server unless the caller
re-authenticates. Testing the saved server, or a new one with a freshly typed
password, prompts for nothing - gating on host mismatch alone would break "try a
new provider before saving it", the entire reason the override exists. **Compare
resolved values, never the raw payload**: the SPA sends `user: ''` for "use SMTP
credentials" and omits `port` while the input is empty, both meaning "keep the
stored one", so a raw comparison prompts on every click and the fix gets reverted
as unusable. Without this the stored mail password went in cleartext to any host
the caller named - measured, not theorised. **`utils/net.py::assert_safe_host`
never mitigated this and cannot**: it is an ADDRESS policy with
`allow_private=True` that **fails open on an unresolvable name**, unlike
`assert_public_http_url` - deliberately, because these endpoints exist to report
connection errors legibly and a host that does not resolve cannot be a target.

- **"Somewhere new" includes HOW** (`reaches_new_target`): another host, port or login, or the saved server reached with TLS `none` or (IMAP) with certificate checks off. A stronger transport exposes nothing new and never prompts. Every test aimed at a new target is recorded with that target, refusals included (`refused_step_up_required`, `refused_invalid_password`, `refused_rate_limited`), each committed before its raise (`require_step_up`).
- **The settings PUTs ask the same question of a SAVE** (`needs_password_again`, on the resolved configs before and after the writes): saving a new target with the password left blank used to keep the stored secret, and the next send, poll or test without an override then logged in there with it (audit 2026-12-06). Such a save - SMTP, or IMAP with the inbox's own login - answers 422 `MAIL_PASSWORD_REQUIRED` (message `mail_test_gate.PASSWORD_AGAIN`) unless it carries the password. **The IMAP save under "use my outgoing email login" cannot carry the SMTP password**, so a new target or the switch to the SMTP login asks for the admin's own instead: 403 `STEP_UP_REQUIRED`, then `confirm_password` through `require_step_up` (403 `INVALID_PASSWORD`, 429 once throttled), like a test. A refused save rolls its writes back and commits only its audit row (`target_type=settings`, outcome `refused_*`, the target's host, port and TLS); a save that moves the target records the new one.
- **The SPA half of the IMAP save step-up reuses `useTestStepUp`**: `AdminSettingsImap.vue` opens a second `StepUpDialog` on the save's 403 and resends with `confirm_password`. **Every `StepUpDialog` sits OUTSIDE the page's `<form>`**: a dialog is a form of its own, and the IMAP Test dialog, inside the settings form, bubbled a submit that saved the page.
