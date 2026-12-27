/* The Overview's status strip and the notice above it: what a new admin must be
 * told without looking for it. A fresh install had no working mail and no
 * backup, and the first page an admin sees showed nothing to attend to
 * (promotion analysis, F-025 and F-033). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { defineComponent, h } from 'vue';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const server = vi.hoisted((): { status: Record<string, unknown> } => ({ status: {} }));

const ok = { status: 'ok', error_type: null };
function systemStatus(over: Record<string, unknown>) {
  return {
    live: { checked_at: null, db: ok, redis: ok, av: ok, worker: { ...ok, last_seen: null } },
    crons: [],
    recent_failures: [],
    email_undeliverable_24h: 0,
    version: { running: 'v1.0.0', sha: 'abc', latest: 'v1.0.0', update_available: false },
    ...over,
  };
}

vi.mock('@/api/admin', () => ({
  adminListFiles: vi.fn(() => Promise.resolve({ data: { total: 0 } })),
  getInboxUnreadCount: vi.fn(() => Promise.resolve({ data: { unread: 0 } })),
  getSystemStatus: vi.fn(() => Promise.resolve({ data: systemStatus(server.status) })),
  listIpBlocks: vi.fn(() => Promise.resolve({ data: { total: 0 } })),
  listSettingsChanges: vi.fn(() => Promise.resolve({ data: { items: [] } })),
}));
vi.mock('@/api/shares', () => ({ listPendingApprovals: vi.fn(() => Promise.resolve({ data: { total: 0 } })) }));
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }));

import AdminOverview from '@/views/AdminOverview.vue';
import { useAuthStore } from '@/stores/auth';

// Renders the target so the test can read where a link leads.
const RouterLinkStub = defineComponent({
  props: { to: { type: Object, required: true } },
  setup:
    (props, { slots }) =>
    () =>
      h('a', { 'data-to': JSON.stringify(props.to) }, slots.default?.()),
});

async function page(status: Record<string, unknown>) {
  server.status = status;
  const auth = useAuthStore();
  auth.user = { id: 1, role: 'admin', display_name: 'A' } as unknown as typeof auth.user;
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminOverview, {
    global: {
      plugins: [i18n],
      stubs: { RouterLink: RouterLinkStub, AdminPageHeader: { template: '<header><slot /></header>' } },
    },
  });
  await flushPromises();
  return w;
}

const recent = { finished_at: '2026-12-27T03:04:12', name: 'n', offsite: null };
const texts = en.admin_overview;

beforeEach(() => {
  setActivePinia(createPinia());
});

describe('AdminOverview - mail and backup', () => {
  it('says first thing that mail is not set up, and where to set it up', async () => {
    const w = await page({ sends_mail: false });
    const note = w.get('[data-testid="ov-no-mail"]');
    expect(note.text()).toContain(texts.no_mail);
    expect(note.get('a').text()).toBe(texts.no_mail_action);
    expect(note.get('a').attributes('data-to')).toBe(JSON.stringify({ name: 'admin-settings-email' }));
    // Above the tiles, not below everything else.
    const html = w.html();
    expect(html.indexOf('ov-no-mail')).toBeLessThan(html.indexOf('ov-attention-h'));
  });

  it('shows no mail notice when mail leaves, or when the server does not say', async () => {
    expect((await page({ sends_mail: true })).find('[data-testid="ov-no-mail"]').exists()).toBe(false);
    expect((await page({})).find('[data-testid="ov-no-mail"]').exists()).toBe(false);
  });

  it.each([
    [{ last: null, stale: true, env_copy_confirmed_at: null }, texts.backup_never, true],
    [{ last: recent, stale: true, env_copy_confirmed_at: '2026-12-01T10:00:00' }, texts.backup_stale, true],
    [
      { last: { ...recent, offsite: false }, stale: false, env_copy_confirmed_at: 'x' },
      texts.backup_offsite_failed,
      true,
    ],
    [{ last: recent, stale: false, env_copy_confirmed_at: null }, texts.backup_env_open, true],
    [{ last: recent, stale: false, env_copy_confirmed_at: '2026-12-01T10:00:00' }, texts.backup_ok, false],
  ])('names what is wrong with the backups, most serious first (%#)', async (backup, said, amber) => {
    const item = (await page({ backup })).get('[data-testid="ov-backup"]');
    expect(item.text()).toContain(said);
    expect(item.get('.dot').classes()).toContain(amber ? 'warn' : 'ok');
    expect(item.attributes('data-to')).toBe(JSON.stringify({ name: 'admin-system', hash: '#backups' }));
  });

  it('shows no backup item for a server that does not report backups', async () => {
    expect((await page({})).find('[data-testid="ov-backup"]').exists()).toBe(false);
  });
});
