/* Admin file downloads run with no request timeout. The instance's 30 s is an
 * XHR timeout, which covers the whole response body, so a quarantined archive
 * that took longer to arrive was aborted mid-transfer on every attempt
 * (audit 2026-12, F1-08). */
import { afterEach, describe, expect, it } from 'vitest';
import type { AxiosRequestConfig } from 'axios';

import api from '@/api/client';
import { adminQuarantineDownload, exportAuditCsv, exportConfigBackup } from '@/api/admin';

const SOURCES = import.meta.glob<string>('/src/api/*.ts', { query: '?raw', import: 'default', eager: true });

const original = api.defaults.adapter;
afterEach(() => {
  api.defaults.adapter = original;
});

async function sent(call: () => Promise<unknown>): Promise<AxiosRequestConfig> {
  const seen: AxiosRequestConfig[] = [];
  api.defaults.adapter = (config) => {
    seen.push(config);
    return Promise.resolve({ status: 200, statusText: 'OK', headers: {}, config, data: new Blob(['x']) });
  };
  await call();
  expect(seen).toHaveLength(1);
  return seen[0];
}

describe('admin file downloads', () => {
  it.each([
    ['quarantine download', () => adminQuarantineDownload('f-1')],
    ['audit CSV', () => exportAuditCsv({})],
    ['config backup', () => exportConfigBackup({ categories: [], secret_mode: 'exclude', password: 'pw' })],
  ])('%s is a Blob with no timeout', async (_name, call) => {
    const config = await sent(call);
    expect(config.responseType).toBe('blob');
    expect(config.timeout).toBe(0);
  });

  it('no other API module asks for a Blob outside the shared download config', () => {
    const offenders = Object.entries(SOURCES).flatMap(([path, text]) =>
      text
        .split('\n')
        .filter((line) => /responseType:\s*'blob'/.test(line) && !/^\s*(\/\/|\*|\/\*)/.test(line))
        .map((line) => `${path}: ${line.trim()}`),
    );
    expect(offenders).toEqual([
      "/src/api/admin.ts: const FILE_DOWNLOAD = { responseType: 'blob', timeout: 0 } as const;",
    ]);
  });
});
