import { describe, expect, it } from 'vitest';
import { ApiError } from '@/lib/nfl/api';
import { getQueryClient } from './query-client';

describe('getQueryClient', () => {
  it('retries a failing server three times, but never a 404', () => {
    const retry = getQueryClient().getDefaultOptions().queries?.retry as (
      failures: number,
      error: Error
    ) => boolean;
    const error = (status: number) => new ApiError('failed', status);
    expect(retry(0, error(404))).toBe(false);
    expect(retry(2, error(500))).toBe(true);
    expect(retry(3, error(500))).toBe(false);
  });
});
