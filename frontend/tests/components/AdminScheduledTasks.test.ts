import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const LIST = {
  site_timezone: 'Europe/Vienna',
  items: [
    {
      name: 'expire_files',
      group: 'shares',
      title: 'End expired shares',
      description: 'Expire shares.',
      enabled: true,
      kind: 'interval',
      interval_minutes: 60,
      daily_time: '02:00',
      min_interval_minutes: 1,
      last_run_at: '2026-06-07T10:00:00',
      last_status: 'success',
      last_duration_ms: 12,
      last_error: null,
      next_run_at: '2026-06-07T11:00:00',
      last_24h: { success: 5, failure: 0, running: 0 },
    },
    {
      name: 'prune_history',
      group: 'maintenance',
      title: 'Trim the logs',
      description: 'Prune history.',
      enabled: true,
      kind: 'daily',
      interval_minutes: 1440,
      daily_time: '02:43',
      min_interval_minutes: 1,
      last_run_at: null,
      last_status: null,
      last_duration_ms: null,
      last_error: null,
      next_run_at: '2026-06-08T02:43:00',
      last_24h: { success: 0, failure: 0, running: 0 },
    },
  ],
};

// A copy per answer, as from a server: the page edits its rows in place.
const fromServer = async () => ({ data: structuredClone(LIST) });
const getCrons = vi.fn(fromServer);
const updateCronSchedule = vi.fn(async (name: string, p: unknown) => ({
  data: { ...LIST.items[0], name, ...(p as object) },
}));
const runCron = vi.fn(async (_name?: string) => ({ data: { job_name: 'expire_files', queued: true } }));

vi.mock('@/api/admin', () => ({
  getCrons: () => getCrons(),
  updateCronSchedule: (n: string, p: unknown) => updateCronSchedule(n, p),
  runCron: (n: string) => runCron(n),
}));
vi.mock('@/api/notifications', () => ({ getStreamToken: vi.fn(async () => ({ data: { token: 'x' } })) }));

// The page starts the admin stream (it never did, so a hand-triggered cron
// showed `running` forever - audit #2), through the real useSSE.
let streams: EventTarget[] = [];
class FakeEventSource extends EventTarget {
  constructor() {
    super();
    streams.push(this);
  }
  close() {
    /* nothing to release */
  }
}

const pushToast = vi.fn();
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast }) }));

import AdminScheduledTasks from '@/views/AdminScheduledTasks.vue';

function makeWrapper() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(AdminScheduledTasks, {
    global: {
      plugins: [i18n],
      stubs: {
        RouterLink: true,
        AdminPageHeader: { template: '<header><slot name="title" /><slot /><slot name="actions" /></header>' },
      },
    },
  });
}

beforeEach(() => {
  streams = [];
  vi.stubGlobal('EventSource', FakeEventSource);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('AdminScheduledTasks', () => {
  beforeEach(() => {
    getCrons.mockClear();
    updateCronSchedule.mockClear();
    runCron.mockClear();
    pushToast.mockClear();
  });

  it('loads and groups the crons', async () => {
    const w = makeWrapper();
    await flushPromises();
    expect(getCrons).toHaveBeenCalled();
    // What the task is called, what it does, and its code name small beside it
    // (the page showed the code name alone, with an English sentence).
    expect(w.find('.task-title').text()).toBe('End expired shares');
    expect(w.text()).toContain('Expire shares.');
    expect(w.text()).toContain('expire_files');
    expect(w.text()).toContain('prune_history');
    expect(w.text()).toContain('Shares & files');
    expect(w.text()).toContain('Maintenance');
    // interval row shows a number input; daily row a time input.
    expect(w.find('input[type="number"]').exists()).toBe(true);
    expect(w.find('input[type="time"]').exists()).toBe(true);
  });

  // share_expiring_24h_warning ran into the schedule select at 1280 px: a
  // name may break after each underscore, and still reads (and copies) whole.
  it('a task name may break after each underscore', async () => {
    const w = makeWrapper();
    await flushPromises();
    const code = w.find('.task-cell code');
    expect(code.text()).toBe('expire_files');
    expect(code.html()).toMatch(/expire_<wbr[^>]*>files/);
  });

  it('Save persists the row schedule', async () => {
    const w = makeWrapper();
    await flushPromises();
    await w.find('input[type="number"]').setValue(30);
    await w
      .findAll('button')
      .find((b) => b.text() === 'Save')!
      .trigger('click');
    await flushPromises();
    expect(updateCronSchedule).toHaveBeenCalledWith(
      'expire_files',
      expect.objectContaining({ interval_minutes: 30, kind: 'interval' }),
    );
    expect(pushToast).toHaveBeenCalled();
  });

  // On the testing channel the release check runs at least hourly (B7-16). The
  // form keeps the admin's own schedule - saving the capped one made the cap
  // permanent - and a note says what actually runs.
  it('says when a task runs more often than its own schedule', async () => {
    getCrons.mockImplementationOnce(() => {
      const data = structuredClone(LIST);
      Object.assign(data.items[1] ?? {}, { runs_every_minutes: 60 });
      return Promise.resolve({ data });
    });
    const w = makeWrapper();
    await flushPromises();
    const notes = w.findAll('[data-testid="cron-cap-note"]');
    expect(notes).toHaveLength(1);
    expect(notes.at(0)?.text()).toContain('at least every 60 minutes');
    expect(w.find('input[type="time"]').element).toHaveProperty('value', '02:43');
  });

  it('Run now triggers the cron', async () => {
    const w = makeWrapper();
    await flushPromises();
    await w
      .findAll('button')
      .find((b) => b.text() === 'Run now')!
      .trigger('click');
    await flushPromises();
    expect(runCron).toHaveBeenCalledWith('expire_files');
  });
});

// The admin stream names its frames `cron_run`, and the page never heard one:
// the composable handed only unnamed frames on. Heard, a reload then blanked the
// table and threw away a row being edited - announce_ready_shares and
// drain_pending_update finish every minute.
describe('AdminScheduledTasks - live status', () => {
  function server(change: (l: typeof LIST) => void) {
    const next = structuredClone(LIST);
    change(next);
    return { data: next };
  }
  const value = (w: ReturnType<typeof makeWrapper>, sel: string) => (w.get(sel).element as HTMLInputElement).value;
  const pills = (w: ReturnType<typeof makeWrapper>) => w.findAll('.status-cell .fh-pill').map((p) => p.text());
  const button = (w: ReturnType<typeof makeWrapper>, text: string) => {
    const found = w.findAll('button').find((b) => b.text() === text);
    if (!found) throw new Error(`no "${text}" button`);
    return found;
  };

  beforeEach(() => {
    getCrons.mockReset().mockImplementation(fromServer);
    updateCronSchedule.mockClear();
    vi.useFakeTimers();
  });

  it('a finished run refreshes the rows in place and keeps a row being edited', async () => {
    const w = makeWrapper();
    await flushPromises();
    expect(streams).toHaveLength(1);
    await w.get('input[type="number"]').setValue(30); // expire_files, not saved

    let answer!: (v: Awaited<ReturnType<typeof fromServer>>) => void;
    getCrons.mockImplementationOnce(() => new Promise((res) => (answer = res)));
    streams[0].dispatchEvent(new MessageEvent('cron_run', { data: '{"job_name":"prune_history"}' }));
    await vi.advanceTimersByTimeAsync(500);
    expect(getCrons).toHaveBeenCalledTimes(2);
    expect(w.find('.loading').exists()).toBe(false);
    expect(w.findAll('.cron-table')).toHaveLength(2);

    answer(
      server((l) => {
        l.items[0].last_status = 'running';
        l.items[1].last_status = 'success';
        l.items[1].daily_time = '03:10';
      }),
    );
    await flushPromises();

    expect(value(w, 'input[type="number"]')).toBe('30');
    expect(value(w, 'input[type="time"]')).toBe('03:10');
    expect(pills(w)).toEqual(['Running', 'Succeeded']);
  });

  it("Run now's refresh keeps another row's unsaved edit", async () => {
    const w = makeWrapper();
    await flushPromises();
    await w.get('input[type="time"]').setValue('04:15'); // prune_history, not saved
    await button(w, 'Run now').trigger('click'); // expire_files
    await flushPromises();

    getCrons.mockResolvedValueOnce(server((l) => (l.items[0].last_status = 'running')));
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();

    expect(getCrons).toHaveBeenCalledTimes(2);
    expect(value(w, 'input[type="time"]')).toBe('04:15');
    expect(pills(w)).toEqual(['Running']);
  });

  it('a saved row follows the server again', async () => {
    const w = makeWrapper();
    await flushPromises();
    await w.get('input[type="number"]').setValue(30);
    await button(w, 'Save').trigger('click');
    await flushPromises();
    expect(updateCronSchedule).toHaveBeenCalledTimes(1);

    getCrons.mockResolvedValueOnce(server((l) => (l.items[0].interval_minutes = 45)));
    streams[0].dispatchEvent(new MessageEvent('cron_run', { data: '{}' }));
    await vi.advanceTimersByTimeAsync(500);
    await flushPromises();

    expect(value(w, 'input[type="number"]')).toBe('45');
  });

  // An answer that may predate what the table already shows is dropped: a
  // refresh read before a Save committed found the saved row unedited and
  // wrote the old cadence back under the "Saved" toast.
  it('a refresh read before a Save but answered after it does not undo the Save', async () => {
    const w = makeWrapper();
    await flushPromises();
    await w.get('input[type="number"]').setValue(30);

    let answer!: (v: Awaited<ReturnType<typeof fromServer>>) => void;
    getCrons.mockImplementationOnce(() => new Promise((res) => (answer = res)));
    streams[0].dispatchEvent(new MessageEvent('cron_run', { data: '{}' }));
    await vi.advanceTimersByTimeAsync(500);
    expect(getCrons).toHaveBeenCalledTimes(2);
    await button(w, 'Save').trigger('click');
    await flushPromises();
    expect(updateCronSchedule).toHaveBeenCalledTimes(1);

    answer(server(() => undefined)); // the table as it was before the Save
    await flushPromises();
    expect(value(w, 'input[type="number"]')).toBe('30');
  });

  it('of two overlapping refreshes, the older answer arriving last is dropped', async () => {
    const w = makeWrapper();
    await flushPromises();
    const answers: ((v: Awaited<ReturnType<typeof fromServer>>) => void)[] = [];
    getCrons.mockImplementation(() => new Promise((res) => answers.push(res)));
    for (let i = 0; i < 2; i++) {
      streams[0].dispatchEvent(new MessageEvent('cron_run', { data: '{}' }));
      await vi.advanceTimersByTimeAsync(500);
    }
    expect(answers).toHaveLength(2);

    answers[1](server((l) => (l.items[0].last_status = 'failure')));
    await flushPromises();
    answers[0](server((l) => (l.items[0].last_status = 'running')));
    await flushPromises();
    expect(pills(w)).toEqual(['Failed']);
  });

  // The snapshot was taken after v-model had already written the edit into the
  // row, so the "rollback" put the refused cadence back.
  it('a refused Save puts back what the server holds, not the edit', async () => {
    const w = makeWrapper();
    await flushPromises();
    await w.get('input[type="number"]').setValue(5);
    updateCronSchedule.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 422, data: { error: 'Too often.', code: 'VALIDATION_ERROR', details: null } },
    });
    await button(w, 'Save').trigger('click');
    await flushPromises();

    expect(updateCronSchedule).toHaveBeenCalledWith('expire_files', expect.objectContaining({ interval_minutes: 5 }));
    expect(value(w, 'input[type="number"]')).toBe('60');
  });
});
