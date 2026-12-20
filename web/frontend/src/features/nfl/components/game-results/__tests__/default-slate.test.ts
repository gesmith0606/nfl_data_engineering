import { describe, it, expect } from 'vitest';
import { candidateSlate, defaultSlate, slateHasScores } from '../default-slate';
import type { GameResult } from '../../../api/types';

const game = (home: number | null, away: number | null) =>
  ({ home_score: home, away_score: away }) as GameResult;

describe('Scores default slate', () => {
  it('opening day: current week has no finished games -> previous week', () => {
    const c = candidateSlate({ season: 2026, week: 1 }, [2025, 2026])!;
    expect(defaultSlate(c, false)).toEqual({ season: 2026, week: 1 }); // nothing earlier
    const w2 = candidateSlate({ season: 2026, week: 2 }, [2026])!;
    expect(defaultSlate(w2, slateHasScores([game(null, null)]))).toEqual({
      season: 2026,
      week: 1
    });
  });

  it('partial week keeps the current week', () => {
    const c = candidateSlate({ season: 2026, week: 15 }, [2025, 2026])!;
    expect(defaultSlate(c, slateHasScores([game(null, null), game(24, 17)]))).toEqual({
      season: 2026,
      week: 15
    });
  });

  it('January rollover uses the NFL season from current-week, not the calendar year', () => {
    // Calendar 2027, API says season 2026 week 18 (or 19+ clamps to 18).
    expect(candidateSlate({ season: 2026, week: 18 }, [2025, 2026])).toEqual({
      season: 2026,
      week: 18
    });
    expect(candidateSlate({ season: 2026, week: 22 }, [2026])).toEqual({
      season: 2026,
      week: 18
    });
  });

  it('falls back to the newest season with results when current has none', () => {
    expect(candidateSlate({ season: 2027, week: 1 }, [2025, 2026])).toEqual({
      season: 2026,
      week: 18
    });
  });

  it('waits for current week data (undefined)', () => {
    expect(candidateSlate(undefined, [2026])).toBeUndefined();
  });
});
