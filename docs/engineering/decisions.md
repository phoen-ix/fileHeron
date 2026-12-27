# Don't re-propose / don't re-file

Engineering deep dive, split out of `CLAUDE.md`. The root file keeps a short
summary and points here. Read this before changing the code listed below.

**Code:** none of its own - read it before proposing a split or a "fix", or filing a finding; `backend/app/services/file.py` cites accepted residual #4 by number

## Don't re-propose / don't re-file

### Deliberately NOT split

Each split silently breaks a pin:

- **`services/scan_guard.py` (1,874 lines).** Six module-level globals behind two `global` statements form a closed cache unit, and `tests/test_scan_guard_middleware.py` does `monkeypatch.setattr(sg, "_distinct_paths_seen", ...)` twice - `note_offence` resolves that name from its OWN module globals, so a package split leaves both tests **passing while testing unpatched behaviour**. 34% of the file is documented invariants.
- **`services/share.py` (1,965).** `_user_group_ids` is a hub across four clusters and is imported BY NAME from `routers/account.py`; cluster C's notification helpers fan into three other clusters; 47 function-local imports already mark cycle pressure; and `test_share_recipient_privacy.py` AST-scans a hardcoded path.
- **`services/config_backup.py::apply_backup` (550 lines)** - see `docs/engineering/config-backup.md`.

### Open / deferred / dropped

- **Dropped:** Locust load-test baseline (real-load operation supersedes); zxcvbn-ts strength meter (HIBP is the real defense).
- **Rejected (2026-10-10): upload links for people without an account ("file requests").** Only signed-in users upload - staff, or clients an admin invited; public links stay download-only. The owner's decision, not a technical limit.
- **Rejected:** OpenAPI codegen for the frontend types (see CLAUDE.md §Testing + CI gates); a per-token access denylist (see `docs/engineering/auth.md` §Revocation); splitting the three files above.

### Decided 2026-12-06 (audit owner's calls - don't re-propose the alternative)

- **B1-02** the `immediate` email-change mode applies at once only to changes an admin makes; a self-service change still confirms the new address.
- **B1-05** a pending invite is refused at use when its inviter may no longer invite (disabled, demoted).
- **B1-08** change-email keeps answering `EMAIL_TAKEN` - accepted residual #10.
- **B1-16** enabling TOTP and connecting SSO ask for the password (step-up), and both send a notice mail.
- **B1-17** a lockout (`users.locked_until`) refuses the password paths only; passkey and SSO sign-in keep working (see `auth.assert_account_may_sign_in`).
- **B2-07** the stale-upload sweep completes a row whose stored bytes are whole instead of failing it.
- **B2-14** encrypted and over-limit archives are stored `av_unscanned`, not `clean` and not quarantined (`AlertEncrypted*`, `AlertExceedsMax`).
- **B5-20** webhooks refuse the instance's own networks and gateway (`WEBHOOK_OWN_NETWORK_CIDRS` overrides); LAN receivers stay allowed. The admin-set SMTP, IMAP, OIDC and update URLs are not restricted this way (admin + step-up gated).
- **B7-16** the release check runs at least hourly on the testing channel; `promote-release` counts the soak from the testing host's install time (`installed_at`), `skip_soak` with a reason still overrides.
- **F3-13** the webhook PATCH keeps its API-only rotate and edit fields; the SPA has no UI for them and removing them would drop a capability.
- **C1-17** the client `.exe` carries a build provenance attestation; the published SHA-256 is a corruption check only.
- **C2-15** the desktop client shows folders and Save all recreates them; uploading folders from the client is not planned.
- **I1-17** a weekly scheduled dependency audit; no dependency-update bot.
- **I1-18** `install.sh` and `deploy.sh` verify image signatures before deploying (fail closed; `SHIM_REQUIRE_SIGNATURE=false` for forks).
- **I1-19** nightly file backups are incremental (`rsync --link-dest` trees); DB and Valkey dumps stay full.

### Verified FALSE - don't re-file

Checked against the code and found not to be defects. The gitignored audit file
that raised them was deleted, so this is the last copy:

- `drain_pending_update` does **not** double-fire - see `docs/engineering/self-update.md` §Maintenance mode + drain-before-update.
- `share_expiring` is **not** at-least-once-unsafe - `notification.dispatch` defers its enqueue to `run_after_commit`, so the marker and the email share a transaction.
- `image.py`'s decompression-bomb guard **is** tested - in `test_guard_thresholds.py`, **not** `test_image.py`.
- `<a href="javascript:">` **is** covered - in `test_email_template_overrides.py`.
- **16 CodeQL alerts were dismissed on 2026-09-29, each with its reason on GitHub**: SHA-1 in `hibp.py` (the range API requires it), SHA-256 in `sha256_hex` (random tokens only), logged key or event NAMES taken for passwords, 0644 on the updater's job and rollback files (root executor ↔ uid-1000 backend), the admin OIDC probe's URL, and the admin live-check `str(e)`. **Four more on 2026-10-02**, same class: `secret_reveal.py`'s lock warning (secret id, recipient id, two counts) and the desktop client's `i18n.py` missing-key warnings (a translation KEY such as `secrets.reveal.passphrase_label`, never user input). If one of them comes back under a new number after a code move, dismiss it again with the same reason rather than changing the code. The admin OIDC probe's URL did exactly that: it came back as #51 once the outbound size caps moved every request into `utils/http_fetch.fetch_json_capped`, and was dismissed again on 2026-10-02. **Two of these classes came back on 2026-11-11 and were fixed in code instead (owner decision):** the settings decrypt-failure warning no longer names the key (#57), and the admin live checks answer only the exception class name and log the message (#55/#56).

- **2026-11-07 full audit, checked and found fine:** Alembic has one head (an annotated `down_revision` fools a naive scan); `storage_backend.EncryptedFileResponse._handle_simple/_handle_single_range/_handle_multiple_ranges` are overrides of Starlette's `FileResponse` hooks (signatures checked against starlette 1.7.0), not dead code; every `settings.Keys` constant is read; every admin handler is gated at `include_router(admin.router, dependencies=_gate)`; en/de locale parity is exact and the 19 keys with no literal reference are composed dynamically; every backend error code has a frontend string; every anonymous route either rate-limits or is bounded by a single-use challenge or signed token; `isAuthCall` covers every wrong-secret route the shared axios instance reaches (the passkey routes use the bare client); the frontend timers without `clearTimeout` are copy-feedback resets; the production header of an encrypted file is a format marker and is not verified on read because every chunk carries an AES-GCM tag (the stronger check) - `verify_header` was test-only and is gone.

- **2026-12-06 full audit, refuted or already known:** a quarantine-name collision (`B2-09`: one scan worker quarantines files one at a time); a release `html_url` running `javascript:` (`F3-09`: it is opened by a `target="_blank" rel="noopener"` link, which cannot run it); the desktop client losing its in-flight logout on close (`C2-14`: httpcore still sends it); the CSP report volume (`B5-07`: beacons are double-capped); sign-out not reaching other tabs (`F1-12`: documented in `docs/engineering/auth.md`).

### Accepted residuals (deliberately CLOSED, don't re-file)

**These numbers are permanent IDs.** `backend/app/services/file.py:269` cites
"accepted residual #4" by number. Closing one leaves a tombstone line; never
renumber, or that comment silently points at a different rule.

1. **The replayed tus creation.** @uppy/tus replays the creation POST when the response is lost, so a superseded working file can linger. It is not a quota bypass: `handle_pre_finish`/`handle_post_finish` both gate on `state == uploading` so exactly one upload finalizes, post-terminate sets `state = deleted`, `quota_reconcile` is DB-authoritative, and the per-upload ceiling is the envelope's `max_size` (equality-enforced), not the 1 TiB backstop. The residual is transient staging-space amplification, reclaimed by `cleanup_abandoned_uploads` after 24h. **Pre-create must STAY idempotent rather than unlinking the superseded file** - that would delete a file tusd holds open.
2. **Single-source brute force is indistinguishable from a NAT'd office.** The guard cannot separate one determined guesser from a building behind one address, which is why `login_stuffing` needs ≥3 distinct emails and excludes a source that ALSO logged in successfully in the window, and why the auth signal ships OFF. On a single-user instance a stale password manager and a slow stuffer are indistinguishable by volume, because the limiter caps both identically and the shared-egress exemption needs two accounts. Lockout (`users.locked_until`) is the per-account control for this; the IP guard is not, and **widening it to try is how you 404 a customer's whole office**.
3. **A partial destination file if `finalize` itself dies mid-copy.** The direct-upload path compensates (`run_after_rollback` registered immediately before the commit in `routers/uploads.py`), so this is the narrower window inside `shutil.move`'s copy fallback on a cross-device bind mount. Reclaimed by the orphan sweep; not worth a second write path.
4. **`file.py`'s `was_infected` orphan is unreachable, not absent.** `mark_deleted_for_expiry` deliberately returns a None locator for a `was_infected` row so an unlink-by-`storage_path` cannot destroy quarantined evidence (`quarantine_file` REWRITES `storage_path` to the quarantine locator). The row would fall out of both purge filters if it ever got there - it cannot today, because every expiry entry point filters `Share.state == active` while quarantine revokes the parent share on marking. **Don't "fix" the None locator without re-reading that pair.**
5. **`files.sha256_hex` is direct-upload-only and verified nowhere** - see CLAUDE.md §Database schema.
6. **Encryption at rest leaves plaintext where it never reaches**: tusd's staging copy in `data/uploads` until finalize, and the disk blocks of an unlinked plaintext copy (no secure erase on a journalling filesystem or an SSD). It protects backups, restic copies, disk images and the bucket; the key lives beside the files, so it does not protect against the host.
7. **On S3 the plaintext object exists until its swap, and a VERSIONED bucket keeps it as a noncurrent version** until a lifecycle rule removes it. The admin page says so on S3; file:Heron does not manage bucket lifecycle.
8. **A backfill swap changes a file's ETag** (`"fhe-…"` instead of FileResponse's), so a browser resume paused across the swap restarts once (If-Range misses) instead of splicing. ZIP archives are byte-identical either way.
9. **`alembic_head` in `data/updater/rollback_target.json` is backend-writable.** Since v2.29.0 the shim binds a rollback's TAG to its own root-only record (`data/updater-private/`), but the schema pointer a rollback stamps still comes from the public file. It is shape-checked (`run.py::_is_valid_head`) and only feeds `alembic stamp`, which moves the pointer and runs no migration; a forged VALID older revision makes the next boot's `alembic upgrade head` re-run migrations that are guarded against exactly that (`tests/test_migration_reruns.py`). A self-inflicted re-run on an instance whose app container is already compromised is not worth a second private record.
10. **Change-email and invite tell the caller whether an address holds an account.** `POST /api/account/email` answers `409 EMAIL_TAKEN` at request time, and an employee's `POST /api/account/invite` answers `409 USER_EXISTS` (with `details.email`), against the rule that an employee is not told about clients they are not connected to (`external_recipients.py`). Since v2.41.0 an employee finds every client anyway, so the invite half discloses nothing any more. Accepted: the invite half was decided on 2026-11-22; the change-email half is the same trade - failing at confirm instead would hold a pending change for an address that can never land, and the caller is a signed-in account holder who proves their password first. Audit B1-08.
