/* /d/<token>: the page links to no download. Mail link scanners fetch every URL
 * a mailed page links to, and on 2026-11-20 one spent a two-download link before
 * its recipient had seen the mail. A Download click POSTs for a short-lived URL
 * and only then navigates; a refusal is said on the page. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import de from '@/i18n/locales/de.json';
import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({
  fetchPublicShare: vi.fn(),
  unlockPublicShare: vi.fn(),
  getPublicDownloadUrl: vi.fn(),
}));
vi.mock('@/api/publicLinks', () => ({
  fetchPublicShare: (t: string) => api.fetchPublicShare(t),
  unlockPublicShare: (t: string, p: string) => api.unlockPublicShare(t, p),
  getPublicDownloadUrl: (t: string, f: string | null) => api.getPublicDownloadUrl(t, f),
  publicPreviewUrl: (t: string, f: string) => `/api/public/${t}/files/${f}/preview`,
}));
vi.mock('vue-router', () => ({ useRoute: () => ({ params: { token: 'tok-1' } }) }));

import PublicShare from '@/views/PublicShare.vue';

const FILE = {
  id: 'f1',
  original_filename: 'Artikelstamm.txt',
  relative_dir: null,
  mime_type: 'text/plain',
  size_bytes: 10,
  state: 'clean',
  av_unscanned: false,
};

function share(over: Record<string, unknown> = {}) {
  return {
    share_id: 's1',
    subject: 'Artikelstamm',
    message: null,
    expires_at: null,
    expires_in_sec: null,
    requires_password: false,
    unlocked: true,
    downloads_remaining: 2,
    preview_enabled: false,
    files: [FILE],
    ...over,
  };
}

const nav = { href: '' };

function mountView(locale: 'en' | 'de' = 'en') {
  const i18n = createI18n({ legacy: false, locale, fallbackLocale: 'en', messages: { en, de } });
  return mount(PublicShare, {
    global: { plugins: [i18n], stubs: { BrandLogo: true, BrandMark: true } },
  });
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.useFakeTimers();
  api.fetchPublicShare.mockReset().mockResolvedValue({ data: share() });
  api.getPublicDownloadUrl.mockReset();
  nav.href = '';
  vi.stubGlobal('location', nav);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('PublicShare downloads', () => {
  it('renders no download URL a scanner could follow', async () => {
    const w = mountView();
    await flushPromises();
    expect(w.text()).toContain('Artikelstamm.txt');
    expect(w.html()).not.toMatch(/\/download(-zip)?\b/);
    expect(w.findAll('a[href]').filter((a) => a.attributes('href')?.includes('/api/'))).toEqual([]);
    expect(api.getPublicDownloadUrl).not.toHaveBeenCalled();
  });

  it('a click asks for the URL and then opens it', async () => {
    api.getPublicDownloadUrl.mockResolvedValue({
      data: { url: '/api/public/tok-1/files/f1/download?t=1.sig' },
    });
    const w = mountView();
    await flushPromises();

    await w.find('.file-row button').trigger('click');
    await flushPromises();
    expect(api.getPublicDownloadUrl).toHaveBeenCalledWith('tok-1', 'f1');
    expect(nav.href).toBe('/api/public/tok-1/files/f1/download?t=1.sig');

    api.getPublicDownloadUrl.mockResolvedValue({
      data: { url: '/api/public/tok-1/download-zip?t=2.sig' },
    });
    await w.find('button.zip-all').trigger('click');
    await flushPromises();
    expect(api.getPublicDownloadUrl).toHaveBeenLastCalledWith('tok-1', null);
    expect(nav.href).toBe('/api/public/tok-1/download-zip?t=2.sig');
  });

  it('says on the page why a download was refused', async () => {
    api.getPublicDownloadUrl.mockRejectedValue({
      isAxiosError: true,
      response: {
        status: 425,
        data: { error: 'Still scanning.', code: 'SCAN_IN_PROGRESS', details: {}, request_id: 'r' },
      },
    });
    const w = mountView();
    await flushPromises();

    await w.find('.file-row button').trigger('click');
    await flushPromises();
    expect(nav.href).toBe('');
    expect(w.find('[role="alert"]').text()).toBe(en.errors.SCAN_IN_PROGRESS);
  });
});

function refusal(status: number, code: string, error: string) {
  return { isAxiosError: true, response: { status, data: { error, code, details: {}, request_id: 'r' } } };
}

describe('PublicShare speaks the page language for every refusal', () => {
  it('a throttled unlock reads in German, not the server English', async () => {
    api.fetchPublicShare.mockResolvedValue({ data: share({ requires_password: true, unlocked: false, files: [] }) });
    api.unlockPublicShare
      .mockReset()
      .mockRejectedValue(
        refusal(429, 'PUBLIC_LINK_RATE_LIMITED', 'Too many failed attempts from your address; try again later.'),
      );
    const w = mountView('de');
    await flushPromises();
    await w.find('.unlock-form input').setValue('wrong');
    await w.find('.unlock-form').trigger('submit');
    await flushPromises();
    expect(w.find('[role="alert"]').text()).toBe(de.errors.PUBLIC_LINK_RATE_LIMITED);
  });

  it('an ended link says so in the heading, without the server sentence under it', async () => {
    api.fetchPublicShare.mockRejectedValue(refusal(410, 'SHARE_EXPIRED', 'The underlying share has expired.'));
    const w = mountView('de');
    await flushPromises();
    expect(w.find('.error-state h1').text()).toBe(de.public_share.errors.SHARE_EXPIRED);
    expect(w.find('.error-state').text()).not.toContain('The underlying share has expired.');
  });

  it('a code this page has no words for gets the generic heading and the reason under it', async () => {
    api.fetchPublicShare.mockRejectedValue(refusal(429, 'PUBLIC_LINK_RATE_LIMITED', 'Too many.'));
    const w = mountView('de');
    await flushPromises();
    expect(w.find('.error-state h1').text()).toBe(de.public_share.errors.generic);
    expect(w.find('.error-state .fh-field-help').text()).toBe(de.errors.PUBLIC_LINK_RATE_LIMITED);
  });
});

// The public preview URL is opened without a mint, so for a file clamd never
// read (409 FILE_NOT_SCANNED) the modal rendered the raw JSON envelope.
describe('PublicShare preview', () => {
  const previewButtons = (w: ReturnType<typeof mountView>) =>
    w.findAll('.file-row button').filter((b) => b.text() === en.file_preview.open);

  it.each([
    [false, 1],
    [true, 0],
  ])('av_unscanned=%s offers %i Preview button(s)', async (avUnscanned, n) => {
    api.fetchPublicShare.mockResolvedValue({
      data: share({ preview_enabled: true, files: [{ ...FILE, av_unscanned: avUnscanned }] }),
    });
    const w = mountView();
    await flushPromises();
    expect(previewButtons(w)).toHaveLength(n);
  });
});

/* The page most strangers see said "file:Heron" at the top whatever name the
 * admin had set, printed the file's technical type, and ran Preview and
 * Download together as one underlined word 23 px high (promotion analysis
 * F-017, D-014). */
describe('PublicShare - whose page it is, and its two actions', () => {
  async function mounted(over: { name?: string; poweredBy?: boolean; preview?: boolean } = {}) {
    const { useSiteStore } = await import('@/stores/site');
    const site = useSiteStore();
    site.appName = over.name ?? 'Muster GmbH';
    site.branding = { ...site.branding, powered_by: over.poweredBy ?? true };
    api.fetchPublicShare.mockResolvedValue({ data: share({ preview_enabled: over.preview ?? false }) });
    const w = mountView();
    await flushPromises();
    return w;
  }

  it("leads with the company's name and ends with one line for the product", async () => {
    const w = await mounted();
    expect(w.get('.fh-eyebrow').text()).toBe('Muster GmbH');
    const powered = w.get('[data-testid="powered-by"] a');
    expect(powered.text()).toBe('powered by file:Heron');
    expect(powered.attributes('href')).toBe('https://github.com/phoen-ix/fileHeron');
    expect(powered.attributes('rel')).toContain('noopener');
  });

  it('drops the product line when the admin switched it off, or the name is still the product name', async () => {
    expect((await mounted({ poweredBy: false })).find('[data-testid="powered-by"]').exists()).toBe(false);
    const own = await mounted({ name: 'file:Heron' });
    expect(own.get('.fh-eyebrow').text()).toBe('file:Heron');
    expect(own.find('[data-testid="powered-by"]').exists()).toBe(false);
  });

  it('shows the size and not the technical type', async () => {
    const w = await mounted();
    expect(w.get('.file-row .sub').text()).toBe('10 B');
    expect(w.text()).not.toContain('text/plain');
  });

  it('offers Preview and Download as two buttons of their own', async () => {
    const w = await mounted({ preview: true });
    const preview = w.get('[data-testid="public-preview"]');
    const download = w.get('[data-testid="public-download"]');
    expect(preview.element).not.toBe(download.element);
    expect(preview.classes()).toContain('file-action');
    expect(download.classes()).toContain('file-action');
    expect(preview.text()).toBe(en.file_preview.open);
    expect(download.text()).toContain(en.public_share.download);
  });
});
