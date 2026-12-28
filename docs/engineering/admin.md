# Admin console and the settings store

Engineering deep dive, split out of `CLAUDE.md`. The root file keeps a short
summary and points here. Read this before changing the code listed below.

**Code:** `frontend/src/config/admin*.ts`, `frontend/src/views/Admin*.vue`, `frontend/src/components/admin/`, `frontend/src/components/RichTextEditor.vue`, `backend/app/services/{account_prefs,erasure,user_management,invite,settings,settings_registry,policy_gate,site,richtext}.py`, `backend/app/routers/admin/settings/`, `backend/app/routers/{branding,users}.py`

## Admin

→ `docs/admin-guide.md` for pages and endpoints. `/admin` = `AdminLayout.vue`
(sidebar + nested routes), `requireAdmin` meta + `get_current_admin` dependency.

- **The sidebar is `config/adminNav.ts`, six task-based categories + an Overview** (`people · sharing · email · security · site · system`; keys mirrored by `services/account_prefs.ADMIN_NAV_CATEGORIES_ORDER` and pinned by `tests/test_admin_nav_categories_pin.py`, which reads both files). No category may exceed seven items, and a new page goes in the category of its TASK - the previous four categories grew one appended entry per release until System held 14 of 32. `sharing` is AT the cap since Secrets (v2.24.0). **A policy and the state it produces are TABS on one item - and so are the two halves of a page that outgrew one form (Branding | Legal pages)** (`AdminNavItem.tabs`, rendered by `views/AdminTabShell.vue` + `components/admin/AdminTabs.vue`): the router mounts the shell at the item's path with the tab leaves as children, the second tab's historical path as an ABSOLUTE child path (`/admin/settings/scan-guard` under `ip-blocks`) so no URL, route name, email link or persisted `notifications.link_url` changed. **Every tab leaf must be in the item's `matchNames`** - `route.name` is always the LEAF, so a missing one gives a page whose sidebar highlights nothing; `adminNav.test.ts` pins router names ⊆ `ADMIN_ROUTE_NAMES`. Persisted `admin_nav_open_categories` holding old keys need no migration (`seed()` drops unknown keys; GET never re-validates). `/admin` is `AdminOverview.vue`: attention tiles, the setting search over `config/adminSearchIndex.ts` (a STATIC registry - codegen was rejected for the same reasons as the types mirror - pinned by `adminSearchIndex.test.ts` and `test_admin_search_index_pin.py`), and category cards rendered from `ADMIN_NAV`. **The search box is not `input[type=search]`** and its placeholder avoids the word "search": `useKeyboardShortcuts`' `/` focuses the first such input in DOM order.
- **Every admin view's heading is `components/admin/AdminPageHeader.vue`**: clickable crumb (Admin › category › page) + the `<h1>`, both resolved from the SAME `admin.nav.*` key the sidebar uses, so a nav label and its page title cannot drift (they drifted on six pages while 37 views hand-built the heading in five flavours). `page_title.admin_*` carries the same string for the browser tab. Detail pages pass `:title`/`#title` + `:back-to`; `hide-title` keeps a view's own `<h1>`, and `tests/test_frontend_a11y_tokens.py` accepts the component as the heading only without it. Router-less view tests stub it with a slot-rendering stub, not `true` - controls moved into `#actions` vanish otherwise. **A tab leaf renders NO header of its own** - `AdminTabShell` owns it; two leaves did after v2.17 (two `<h1>`), pinned over every tab leaf by `test_no_tab_panel_renders_its_own_page_header`.
- **App.vue keys admin routes on the LAYOUT, not the path** (`utils/viewKeys.ts`): keyed on `route.path`, every admin click remounted AdminLayout and a tab switch replaced the tab strip mid-keypress. AdminLayout keys its child on record + params, so a detail page still remounts per id; the inbox badge refreshes around the inbox pages since the layout no longer remounts.
- **Right-to-erasure** (`services/erasure.py::erase_user`, irreversible): hard-delete the target's files; delete TOTP/recovery/refresh/API tokens; anonymize the row (`email→erased-<id>@erased.invalid`, `display_name→[erased]`, `password_hash→""`, `is_disabled`, `oidc_subject=NULL`); audit `user_erased`. Pre-flight counts + verifiable PDF receipt (reportlab). Self-erasure refused. Erasure holds a Redis run lock, because its per-file commit releases the row lock. `prune_history` never deletes `user_erased`. The retained `audit_log` rows lose the subject's client IP on the rows where they were the ACTOR (`audit_log_ip_scrubbed` in the receipt; rows ABOUT the subject carry the admin's address and keep it, `request_id` is a correlation key and stays) - `download_log.ip` and `error_log.ip` were scrubbed, `audit_log.ip` was not until 2026-11-08. **What it does to the five log tables is one helper, `erasure.scrub_subject_logs`, shared with the config import**, which runs it again for every tombstone on each logs import (`docs/engineering/config-backup.md`) - so it must stay idempotent, and it and `email_change_history` take only `str` addresses (a logs import can carry any JSON). Its audit pass matches each address both plain and `json.dumps`-escaped (`extra` stores `müller` as `müller`; `autoescape`, so the LIKE carries an ESCAPE clause), and a `target_id` equal to the address cut to the column width. **An account is erased when its email is the tombstone** (`erasure.is_erased`, the address alone; the display name `[erased]` is a name anyone may pick), and no new account may take the `@erased.invalid` domain (`erasure.is_reserved_address`, checked by invite, email change and user creation). **The address-keyed purges** (`login_attempts`, `email_log`, `inbound_messages`; `utf8mb4_unicode_ci`, where ü = u) select by `IN` and then re-check each match case-insensitively but byte-exactly in Python (`erasure._ids_at`): erasing info@muller.de took info@müller.de's sign-in attempts, mail log and mailed-in documents.
- **Scheduled tasks (`AdminScheduledTasks.vue`) refreshes its rows in place after a run** (the `cron_run` stream frame, or Run now), and a row with unsaved edits keeps them. **Out-of-order answers:** a refresh takes a number when it is sent and a Save when it is answered, and a refresh answer numbered below what the table shows is dropped - a GET that read the rows before a Save committed wrote the old cadence back, and of two overlapping refreshes the older can arrive last. A refused Save rolls the row back to the schedule the server last answered, not to a copy taken at the click (which already held the refused edit).
- **Self-service profile:** `PATCH /api/account/{locale,display-name,default-landing-page}`. `services/account_prefs.py` holds the ALLOWLIST (`ALLOWED_LANDING_ROUTES`) plus the admin-sidebar preference constants (`ADMIN_NAV_MODES`, `ADMIN_NAV_CATEGORIES` + `_ORDER`, mirrored by `frontend/src/config/adminNav.ts`); the resolution itself is frontend-side in `composables/useEffectiveLanding.ts`. **There is no `effective_landing_route` function** - don't grep for one.
- **Invites:** `POST /api/account/invite` pre-flights `USER_EXISTS`/`INVITE_PENDING`/`GROUP_NOT_FOUND`; `initial_group_ids` auto-applied on consume. An invite is refused at consume (404 `INVITE_INVALID`) when its inviter has since been disabled or can no longer invite that role (`invite.may_invite`, the same rule the create route uses): it carries the inviter's authority at consumption, not only at creation.
- `services/connection.py` lost 49 lines no caller reached, including an unguarded admin branch - don't restore them from an old diff.

### Settings store (`app_settings`)

`(key, value, is_encrypted, updated_at, updated_by_id)` generic kv overlay over
env; `services/settings.py::{get,get_bool,get_int,set_value}`. `Keys` is the
authoritative key list; `ENCRYPTED_KEYS = {smtp.password, imap.password}`
(Fernet, same HKDF as TOTP; public, because a config backup decides secrecy by it too). PATCH for secret keys: `null`=leave, `""`=clear,
other=replace. **Settings-change audits never record a SECRET value**; they record keys and counts, and
a non-secret value an investigator needs where it is the forensic fact (site URL/timezone from→to - a
changed site URL redirects every mailed link -, a scan-guard allowlist entry, a cron schedule). Every
settings change is filed `target_type="settings"` with a `target_id` naming its area, which is what the
Overview's "Recently changed" panel (`GET /api/admin/audit-log/settings-changes`) links by, through
`config/adminSettingsChanges.ts`; `test_settings_change_links_pin.py` scans every audit call for both rules.

Policy-gate pattern (mode ∈ everyone/employees_admins/admins_only + additive
user/group allowlists; admin always passes): `api_token.*`, `public_link.*`,
`share_approval.*`. The SPA renders that block once, `components/admin/PolicyGate.vue`
(labels arrive translated - the pages word it differently; the Secrets gates share its
`usePolicyAllowlist` composable), and `PolicyPages.test.ts` snapshots each page's markup. **The registry** (`services/settings_registry.py::TUNABLES`) -
each entry overlays a `config.Settings` env default, clamped, read live via
`effective(db,key)` (no boot cache). **One writer**: `PUT /api/admin/settings/advanced`.
**Many surfaces**: the frontend's `config/adminTunablePlacement.ts` says which
admin PAGE renders each group (sessions → Sessions › Policy, rate limits + HIBP →
Sign-in policies, the public-link brute-force triple → Public links,
uploads/downloads → Files & transfers, anomaly → its own page, error_alert →
Errors & alerts, updates → Status & updates, branding → Branding & legal;
retention + storage stay on `/admin/settings/advanced`, now named "Data retention
& storage"), and `components/admin/TunableFields.vue` filters the endpoint's items
by it, so a key renders on exactly one page. `null` placement = the page's own
form owns the key (the Errors page's anti-flood + retention fields). Pinned three
ways: `adminTunablePlacement.test.ts` (routes exist), `test_admin_search_index_pin.py`
(the search index points every rendered tunable at the page that renders it, and
form-owned keys carry no anchor), and the placement fallback sends an unknown
group to the Advanced page so a new tunable is never invisible. Groups in
`_MANAGED_ELSEWHERE_GROUPS` are excluded from the endpoint because that route
bypasses the side effects `update_settings` applies; the one cache the route DID
skip (`error_log.scan_capture_per_min`, ~60s) is reset by it since v2.17.

## Branding, legal pages, rich text

- `routers/branding.py`; admin `/admin/settings/branding` with the legal pages as its second tab, `/admin/settings/legal` (two halves with separate Saves that shared one form and nothing else; the legal language switch is `aria-pressed` toggles, not a second tablist); SPA `LegalPage.vue` serves `/imprint` + `/privacy`. **`/api/branding/logo` + `/api/legal/{kind}` are anonymous by design** (login page, public-link pages and emails need them). Logo served through the **storage backend** (`serve_response`, works on S3); locator in `app_settings`; `Cache-Control public max-age=24h`. `/api/branding/logo.png` is the client-sized rendition, 404s when `branding.show_client` is off. Legal HTML sanitised **on save AND on serve**.
- The admin legal-pages + email-template editor is a from-scratch **ProseMirror** (MIT) HTML editor (`components/RichTextEditor.vue` + `components/richtext/{schema,html}.ts`). Content is **HTML**, sanitised by the shared `services/richtext.py::sanitize_html` (nh3; alignment is a value-filtered `text-{left,center,right,justify}` class, no inline style). **Only true-MIT libs - never TipTap.**

### Lists and pickers at scale

- **`/admin/groups` filters and pages on the client**: `GET /api/groups` answers every group in one request (well under a second at 500), and the page searches name and description and shows 50 rows at a time. Other callers rely on the full list, so it is not paginated on the server.
- **Which groups a rule applies to is `components/admin/GroupChecks.vue`**, used by `PolicyGate`, `SecretPolicySide`, the two-factor page and the invitation form (each had its own copy of the tick list). Up to 12 groups it renders the checkboxes; beyond that the chosen groups with Remove and a search that offers at most eight matches. A new page that lets an admin pick groups uses it.
- **The admin layout's content column is `minmax(0, 1fr)`** (`views/AdminLayout.vue`). A bare `1fr` track is never narrower than its content, so one long cell made the whole page wider than the screen instead of letting `.fh-table-scroll` scroll (file history, promotion analysis F-020).
