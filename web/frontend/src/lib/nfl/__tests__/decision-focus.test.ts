import { describe, it, expect } from 'vitest';
import {
  easternKickoff,
  easternWeekday,
  getDecisionFocus
} from '../decision-focus';

// Week of Mon 2026-12-14 .. Sun 2026-12-20; 17:00Z = noon EST.
const noonEt = (day: number) => new Date(Date.UTC(2026, 11, day, 17, 0));

describe('getDecisionFocus — weekday defaults (Eastern)', () => {
  it.each([
    [14, 'Monday', 'results'],
    [15, 'Tuesday', 'waivers'],
    [16, 'Wednesday', 'claims'],
    [17, 'Thursday', 'early-locks'],
    [18, 'Friday', 'early-locks'],
    [19, 'Saturday', 'final-decisions'],
    [20, 'Sunday', 'final-decisions']
  ])('Dec %i is %s -> %s', (day, weekday, id) => {
    const f = getDecisionFocus(noonEt(day));
    expect(f.weekday).toBe(weekday);
    expect(f.id).toBe(id);
    expect(f.reason).toBe('weekday');
  });

  it('reads the weekday in Eastern time, not UTC', () => {
    // 2026-12-15 03:00Z is still Monday 10 PM in New York.
    expect(easternWeekday(new Date(Date.UTC(2026, 11, 15, 3, 0)))).toBe('Monday');
    expect(getDecisionFocus(new Date(Date.UTC(2026, 11, 15, 3, 0))).id).toBe('results');
  });
});

describe('getDecisionFocus — overrides', () => {
  it('a lineup lock within 12h overrides the weekday default', () => {
    // Monday noon; a Monday Night kickoff at 8:15 PM ET.
    const lock = easternKickoff('2026-12-14', '20:15')!;
    const f = getDecisionFocus(noonEt(14), { nextLock: lock });
    expect(f.id).toBe('final-decisions');
    expect(f.reason).toBe('lock');
    expect(f.detail).toContain('Mon 8:15 PM ET');
  });

  it('a lock further out than 12h does not override', () => {
    const lock = easternKickoff('2026-12-17', '20:15')!; // Thursday night
    expect(getDecisionFocus(noonEt(16), { nextLock: lock }).id).toBe('claims');
  });

  it('a lock already passed does not override', () => {
    const lock = easternKickoff('2026-12-14', '09:00')!;
    expect(getDecisionFocus(noonEt(14), { nextLock: lock }).reason).toBe('weekday');
  });

  it('a league deadline within 12h overrides, and the sooner of lock/deadline wins', () => {
    const deadline = new Date(noonEt(16).getTime() + 2 * 3600_000);
    const lock = new Date(noonEt(16).getTime() + 6 * 3600_000);
    expect(getDecisionFocus(noonEt(16), { nextDeadline: deadline }).reason).toBe('deadline');
    expect(
      getDecisionFocus(noonEt(16), { nextDeadline: deadline, nextLock: lock }).reason
    ).toBe('deadline');
    expect(
      getDecisionFocus(noonEt(16), {
        nextDeadline: new Date(lock.getTime() + 1),
        nextLock: lock
      }).reason
    ).toBe('lock');
  });
});

describe('easternKickoff', () => {
  it('converts EST and EDT schedule times', () => {
    expect(easternKickoff('2026-12-20', '13:00')!.toISOString()).toBe(
      '2026-12-20T18:00:00.000Z'
    );
    expect(easternKickoff('2026-09-13', '13:00')!.toISOString()).toBe(
      '2026-09-13T17:00:00.000Z'
    );
  });

  it('returns null for missing or malformed parts', () => {
    expect(easternKickoff(null, '13:00')).toBeNull();
    expect(easternKickoff('2026-12-20', null)).toBeNull();
    expect(easternKickoff('12/20/2026', '13:00')).toBeNull();
  });
});
