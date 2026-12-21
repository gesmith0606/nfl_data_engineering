import { describe, it, expect } from 'vitest';
import { coverageHeadline, liveCoverage, notGradedLabel } from '../live-coverage';

const overall = { n: 1389 };

describe('liveCoverage', () => {
  it('uses the generated coverage block: gaps and pending weeks with reasons', () => {
    const c = liveCoverage({
      weeks_covered: [1, 2, 3, 11],
      overall,
      coverage: {
        latestGradedWeek: 11,
        gradedWeeks: [11, 1, 2, 3],
        throughWeek: 12,
        notGraded: [
          { week: 12, status: 'awaiting_results', reason: 'no results yet' },
          { week: 8, status: 'no_board', reason: 'no board file' }
        ],
        playerWeeks: 1389
      }
    });
    expect(c.gradedWeeks).toEqual([1, 2, 3, 11]);
    expect(c.notGraded.map((g) => g.week)).toEqual([8, 12]);
    expect(coverageHeadline(c)).toBe('Graded through week 11 · 4 of 12 weeks graded');
  });

  it('falls back to the graded-week list with unknown reasons when coverage is absent', () => {
    const c = liveCoverage({ weeks_covered: [1, 2, 4], overall });
    expect(c.latestGradedWeek).toBe(4);
    expect(c.notGraded).toEqual([{ week: 3, status: 'unknown', reason: 'unknown' }]);
    expect(c.playerWeeks).toBe(1389);
    expect(coverageHeadline(c)).toBe('Graded through week 4 · 3 of 4 weeks graded');
  });

  it('says nothing is graded when no week is', () => {
    const c = liveCoverage({ weeks_covered: [], overall: { n: 0 } });
    expect(c.latestGradedWeek).toBeNull();
    expect(c.notGraded).toEqual([]);
    expect(coverageHeadline(c)).toBe('No 2026 week graded yet');
  });

  it('falls back to a neutral label for any unrecognised status', () => {
    expect(notGradedLabel('something_new')).toBe('not graded');
    expect(notGradedLabel('')).toBe('not graded');
    expect(notGradedLabel('constructor')).toBe('not graded');
    expect(notGradedLabel('unknown')).toBe('reason unknown');
  });

  it('does not claim games remain for partial_results', () => {
    expect(notGradedLabel('partial_results')).not.toMatch(/still to play/);
    expect(notGradedLabel('partial_results')).toMatch(/no statistics yet/);
  });

  it('labels known status codes', () => {
    expect(notGradedLabel('no_board')).toMatch(/no projections were published/);
  });
});
