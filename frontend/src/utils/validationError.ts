/* What a 422 says, without anything a person typed.
 *
 * A request the server refuses for its SHAPE - an empty field, a password that
 * is too short - is answered by FastAPI itself with `{"detail": [...]}`, not
 * with the app's error envelope, so `asEnvelope` found no code and every form
 * showed "Something didn't work" (promotion analysis, F-019: sign-in and
 * accepting an invitation). Each entry of `detail` names the field (`loc`), the
 * kind of problem (`type`) and, in `ctx`, the limit. It ALSO echoes the refused
 * value in `input` and inside `msg` - a password included - so only `loc`,
 * `type` and the numeric limits are read here. */
import axios from 'axios';

export type FieldReason = 'missing' | 'too_short' | 'too_long' | 'invalid';

export interface FieldProblem {
  field: string;
  reason: FieldReason;
  /** The limit, for too_short / too_long. */
  n?: number;
}

const NOT_A_FIELD = new Set(['body', 'query', 'path', 'header', 'cookie']);

function reasonOf(type: unknown): FieldReason {
  if (type === 'missing') return 'missing';
  if (type === 'string_too_short' || type === 'too_short') return 'too_short';
  if (type === 'string_too_long' || type === 'too_long') return 'too_long';
  return 'invalid';
}

function limitOf(ctx: unknown, key: string): number | undefined {
  if (!ctx || typeof ctx !== 'object') return undefined;
  const value = (ctx as Record<string, unknown>)[key];
  return typeof value === 'number' ? value : undefined;
}

/** The fields a 422 names, or null when `err` is not one. */
export function fieldProblems(err: unknown): FieldProblem[] | null {
  if (!axios.isAxiosError(err) || err.response?.status !== 422) return null;
  const detail = (err.response.data as { detail?: unknown } | undefined)?.detail;
  if (!Array.isArray(detail)) return null;
  const problems: FieldProblem[] = [];
  for (const entry of detail as unknown[]) {
    if (!entry || typeof entry !== 'object') continue;
    const { loc, type, ctx } = entry as { loc?: unknown; type?: unknown; ctx?: unknown };
    const names = Array.isArray(loc)
      ? loc.filter((x): x is string => typeof x === 'string' && !NOT_A_FIELD.has(x))
      : [];
    const field = names[names.length - 1];
    if (!field || problems.some((p) => p.field === field)) continue;
    const reason = reasonOf(type);
    const n =
      reason === 'too_short'
        ? limitOf(ctx, 'min_length')
        : reason === 'too_long'
          ? limitOf(ctx, 'max_length')
          : undefined;
    problems.push(n === undefined ? { field, reason } : { field, reason, n });
  }
  return problems.length ? problems : null;
}
