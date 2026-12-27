/* A 422 names the fields it refused - and echoes what was typed into them. The
 * reader takes the names, the kind of problem and the limits, and nothing
 * else (promotion analysis, F-019). */
import { AxiosError, type AxiosResponse } from 'axios';
import { describe, expect, it } from 'vitest';

import { fieldProblems } from '@/utils/validationError';

export function refusal(status: number, data: unknown): AxiosError {
  return new AxiosError('refused', 'ERR_BAD_REQUEST', undefined, undefined, { status, data } as AxiosResponse);
}

const SECRET = 'hunter2-Geheim';
// As FastAPI answers POST /api/auth/register-from-invite with a short password
// and no name: `input` and `msg` carry the refused value.
const detail = [
  { type: 'missing', loc: ['body', 'display_name'], msg: 'Field required', input: { password: SECRET } },
  {
    type: 'string_too_short',
    loc: ['body', 'password'],
    msg: `String should have at least 12 characters, got '${SECRET}'`,
    input: SECRET,
    ctx: { min_length: 12 },
  },
  { type: 'string_pattern_mismatch', loc: ['body', 'email'], msg: 'String should match pattern', input: 'nobody' },
  { type: 'string_too_long', loc: ['query', 'q'], msg: 'too long', input: 'x', ctx: { max_length: 64 } },
];

describe('fieldProblems', () => {
  it('names each field, the kind of problem and the limit', () => {
    expect(fieldProblems(refusal(422, { detail }))).toEqual([
      { field: 'display_name', reason: 'missing' },
      { field: 'password', reason: 'too_short', n: 12 },
      { field: 'email', reason: 'invalid' },
      { field: 'q', reason: 'too_long', n: 64 },
    ]);
  });

  it('carries nothing that was typed', () => {
    expect(JSON.stringify(fieldProblems(refusal(422, { detail })))).not.toContain(SECRET);
  });

  it('names a field once, and skips entries it cannot place', () => {
    const twice = [
      detail[1],
      { ...detail[1], type: 'value_error' },
      { type: 'missing', loc: ['body'] },
      'nonsense',
      null,
    ];
    expect(fieldProblems(refusal(422, { detail: twice }))).toEqual([{ field: 'password', reason: 'too_short', n: 12 }]);
  });

  it('is null for anything that is not a field refusal', () => {
    expect(fieldProblems(refusal(401, { error: 'no', code: 'INVALID_CREDENTIALS' }))).toBeNull();
    expect(fieldProblems(refusal(422, { error: 'no', code: 'MAIL_PASSWORD_REQUIRED' }))).toBeNull();
    expect(fieldProblems(refusal(422, { detail: [] }))).toBeNull();
    expect(fieldProblems(new Error('offline'))).toBeNull();
  });
});
