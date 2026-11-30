import { spawnSync } from 'node:child_process';
import { randomInt } from 'node:crypto';

import { test as base, expect, type Browser, type Page } from '@playwright/test';

import { ADMIN, BASE, apiFetch, apiLogin, freshPassword } from '../../helpers';

/* Shared setup for the user-side specs (COVERAGE.a.md). Every test makes its
 * own accounts and data with a unique suffix, through the API; only the
 * journey under test goes through the browser. */

const problems: string[] = [];

/** Collect what must never happen on a page: an uncaught error or a 5xx. */
export function watch(page: Page): Page {
  page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
  page.on('response', (r) => {
    if (r.status() >= 500) problems.push(`${r.status()} ${r.request().method()} ${r.url()}`);
  });
  return page;
}

/** A refusal the journey itself is about (an upload during maintenance mode
 * answers 503): take it off the list once the page has shown the person why.
 * Anything else that failed still fails the test. */
export function expectedRefusal(pattern: RegExp): void {
  const hits = problems.filter((p) => pattern.test(p));
  expect(hits, `a refusal matching ${pattern}`).not.toEqual([]);
  for (const hit of hits) problems.splice(problems.indexOf(hit), 1);
}

/** `test` with every watched page checked after each test. */
export const test = base.extend<{ guard: void }>({
  guard: [
    async ({ page }, use) => {
      problems.length = 0;
      watch(page);
      await use();
      expect(problems).toEqual([]);
    },
    { auto: true },
  ],
});
export { expect };

export const uid = (): string => `${Date.now().toString(36)}${randomInt(46_656).toString(36)}`;

export type Role = 'client' | 'employee' | 'admin';
export interface Persona {
  id: number;
  email: string;
  password: string;
  name: string;
  role: Role;
}

let adminToken: Promise<string> | null = null;
/** The bootstrap admin's access token (15 min; one per spec file is plenty). */
export function admin(): Promise<string> {
  adminToken ??= apiLogin(ADMIN.email, ADMIN.password);
  return adminToken;
}

/** A config import with accounts ends EVERY session - the cached token above
 * included. Call this after one, or the next helper is answered 401. */
export function forgetAdmin(): void {
  adminToken = null;
}

export async function ok<T = unknown>(r: Response | Promise<Response>, what: string): Promise<T> {
  const res = await r;
  if (!res.ok) throw new Error(`[e2e] ${what}: ${res.status} ${await res.text()}`);
  return (res.status === 204 ? undefined : await res.json()) as T;
}

/** A fresh, verified account made by the admin (no invite round-trip). */
export async function newUser(role: Role, label: string = role): Promise<Persona> {
  const tag = uid();
  const p = { email: `${label}-${tag}@e2e.example`, password: freshPassword(), name: `${label} ${tag}`, role };
  const created = await ok<{ id: number }>(
    apiFetch(await admin(), '/api/admin/users', {
      method: 'POST',
      body: JSON.stringify({ email: p.email, display_name: p.name, password: p.password, target_role: role }),
    }),
    `create ${p.email}`,
  );
  return { ...p, id: created.id };
}

export const tokenOf = (p: Persona): Promise<string> => apiLogin(p.email, p.password);

/** A group with these members (made by the admin). */
export async function group(name: string, members: number[]): Promise<number> {
  const token = await admin();
  const g = await ok<{ id: number }>(
    apiFetch(token, '/api/groups', { method: 'POST', body: JSON.stringify({ name, description: 'e2e' }) }),
    'create group',
  );
  await ok(
    apiFetch(token, `/api/groups/${g.id}/members`, { method: 'POST', body: JSON.stringify({ user_ids: members }) }),
    'add members',
  );
  return g.id;
}

/** An employee may address only the clients they are connected to; sharing a
 * group connects them. */
export async function connect(...people: Persona[]): Promise<void> {
  await group(
    `E2E team ${uid()}`,
    people.map((p) => p.id),
  );
}

/** Pick a recipient the way a user does: type, take the option the list shows.
 * Typing opens the list, also for the next pick in the still-focused field.
 *
 * Never add a key press, a blur or a wait here to make the option appear. When
 * it does not, the picker is broken: it was, from the first release until
 * 2026-11-20 (a second recipient could not be added), and two copies of this
 * helper pressed ArrowDown or blurred around it instead of failing. */
export async function pickRecipient(page: Page, query: string, option?: string | RegExp): Promise<void> {
  const box = page.locator('.recipient-picker').getByRole('combobox');
  await box.fill(query);
  const name = option ?? new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const opt = page.getByRole('option', { name });
  await expect(opt).toBeVisible();
  await opt.click();
}

/** Sign in through the form; ends off /login. */
export async function signIn(page: Page, p: { email: string; password: string }): Promise<void> {
  await page.goto('/login');
  await page.getByLabel('Email', { exact: true }).fill(p.email);
  await page.getByLabel('Password', { exact: true }).fill(p.password);
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page).not.toHaveURL(/\/login(\?|$)/);
}

/** A watched page in a fresh browser context, signed in as `p` (or a guest). */
export async function session(browser: Browser, p?: Persona): Promise<Page> {
  const ctx = await browser.newContext();
  const page = watch(await ctx.newPage());
  if (p) await signIn(page, p);
  return page;
}

export interface ShareOpts {
  /** `inbound` is what a client sends: to the organisation, with no recipients. */
  kind?: 'outbound' | 'inbound';
  users?: number[];
  groups?: number[];
  emails?: string[];
  subject?: string;
  message?: string;
  files?: Record<string, string>;
  publicLink?: { password?: string | null; download_limit?: number | null; notify_on_download?: boolean };
  expiresAt?: string | null;
  downloadLimit?: number;
  notify?: boolean;
}

/** A share with its files uploaded (direct path) and announced. */
export async function createShare(token: string, o: ShareOpts = {}): Promise<{ id: string; linkUrl?: string }> {
  const share = await ok<{ id: string; public_link?: { url: string } | null }>(
    apiFetch(token, '/api/shares', {
      method: 'POST',
      body: JSON.stringify({
        kind: o.kind ?? 'outbound',
        recipients: { user_ids: o.users ?? [], group_ids: o.groups ?? [], emails: o.emails ?? [] },
        expires_at: o.expiresAt ?? null,
        subject: o.subject ?? `E2E share ${uid()}`,
        message: o.message ?? null,
        public_link: o.publicLink ?? null,
        download_limit: o.downloadLimit ?? null,
        notify_recipients: o.notify ?? null,
      }),
    }),
    'create share',
  );
  const ids: string[] = [];
  for (const [name, text] of Object.entries(o.files ?? {})) ids.push(await upload(token, share.id, name, text));
  if (ids.length) {
    await ok(
      apiFetch(token, `/api/shares/${share.id}/files-added`, {
        method: 'POST',
        body: JSON.stringify({ notify: true, file_ids: ids }),
      }),
      'announce files',
    );
    await scanned(token, share.id, ids);
  }
  return { id: share.id, linkUrl: share.public_link?.url };
}

/** Wait until the worker has marked these uploads clean (the scan is skipped in
 * e2e, but still a job). Pages that list files do not refresh on their own, so
 * one opened earlier shows "Scanning" and no Download link, and an approver's
 * page signs a content fingerprint that moves with the file state. */
export async function scanned(token: string, shareId: string, fileIds: string[]): Promise<void> {
  await expect
    .poll(
      async () => {
        const share = await ok<{ files: { id: string; state: string }[] }>(
          apiFetch(token, `/api/shares/${shareId}`),
          'read share',
        );
        return share.files.filter((f) => fileIds.includes(f.id) && f.state !== 'clean').length;
      },
      { timeout: 30_000 },
    )
    .toBe(0);
}

export async function upload(token: string, shareId: string, name: string, text: string): Promise<string> {
  const form = new FormData();
  form.append('share_id', shareId);
  form.append('file', new Blob([text], { type: 'text/plain' }), name);
  const r = await ok<{ file_id: string }>(
    fetch(`${BASE}/api/uploads/direct`, { method: 'POST', headers: { authorization: `Bearer ${token}` }, body: form }),
    `upload ${name}`,
  );
  return r.file_id;
}

/** PUT an admin settings page, returning what it held before (to restore). */
export async function setSettings(path: string, patch: Record<string, unknown>): Promise<Record<string, unknown>> {
  const token = await admin();
  const before = await ok<Record<string, unknown>>(apiFetch(token, path), `read ${path}`);
  await ok(apiFetch(token, path, { method: 'PUT', body: JSON.stringify({ ...before, ...patch }) }), `write ${path}`);
  return before;
}

export async function restoreSettings(path: string, before: Record<string, unknown>): Promise<void> {
  await ok(apiFetch(await admin(), path, { method: 'PUT', body: JSON.stringify(before) }), `restore ${path}`);
}

const BACKEND = process.env.E2E_BACKEND_CONTAINER ?? 'fileheron_e2e-backend';
const WORKER = BACKEND.replace(/-backend$/, '-worker');

/** How long a share's announcement (its recipients' mail and bell) may take.
 * It goes out when the upload's scan or the owner's files-added call finds the
 * share ready; when the two interleave, each can see the other's change still
 * uncommitted, and the minute sweep (`announce_ready_shares`, the designed
 * fallback) sends it instead - up to a minute later. */
export const ANNOUNCED_WITHIN = 75_000;

/** One printed mail (utils/emailing.send_email with SMTP unset): its recipient
 * line, then everything up to its own closing rule.
 *
 * Matched on the RECIPIENT LINE and cut at the mail's end. It was "any text
 * after an EMAIL DEV marker that mentions the address", and the log line
 * "admin created user <address>" sits after the previous mail - someone
 * else's. When the poll ran before the worker had printed the right mail, the
 * test opened that person's link (seen 2026-11-21: the manage page greeted
 * another user). */
const PRINTED_MAIL = /EMAIL DEV → (\S+)\n([\s\S]*?)\n={72}/g;

/** The newest printed mail to `email` in which `pattern` matches (its last
 * match there): the Subject line and the text body are both in reach. Polls -
 * the worker sends notification mails a moment after the request. */
export async function mailed(
  email: string,
  pattern: RegExp,
  timeout = 20_000,
  what = String(pattern),
): Promise<RegExpMatchArray> {
  const every = new RegExp(pattern.source, pattern.flags.includes('g') ? pattern.flags : `${pattern.flags}g`);
  let found: RegExpMatchArray | null = null;
  await expect
    .poll(
      () => {
        for (const c of [BACKEND, WORKER]) {
          const r = spawnSync('docker', ['logs', c], { maxBuffer: 256 * 1024 * 1024, encoding: 'utf8' });
          if (r.status !== 0) throw new Error(`[e2e] docker logs ${c}: ${r.stderr}`);
          for (const [, to, body] of (r.stderr + r.stdout).matchAll(PRINTED_MAIL)) {
            if (to !== email) continue;
            const m = [...body!.matchAll(every)];
            if (m.length) found = m[m.length - 1]!;
          }
        }
        return found !== null;
      },
      { timeout, message: `a mail to ${email} with ${what}` },
    )
    .toBe(true);
  return found!;
}

/** The newest one-time link `/<kind>/<token>` mailed to `email` (printed by the
 * backend or the worker with SMTP unset - the mail log masks these tokens). */
export async function mailedToken(kind: string, email: string, timeout = 20_000): Promise<string> {
  const m = await mailed(email, new RegExp(`/${kind}/([A-Za-z0-9._~-]+)`), timeout, `a /${kind}/ link`);
  return m[1]!;
}
