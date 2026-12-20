/**
 * Day-of-week decision focus for the connected-manager home.
 *
 * Pure and clock-injected: callers pass `now` (and any known lock or
 * deadline), so the same input always gives the same focus and every branch
 * is unit-testable. Weekdays are read in US Eastern time, the clock the NFL
 * schedule and most waiver runs use, so a manager in another timezone sees
 * the same focus as the slate.
 *
 * | Eastern weekday | Default focus                                   |
 * |-----------------|-------------------------------------------------|
 * | Monday          | Results, missed opportunities, emerging roles  |
 * | Tuesday         | Waivers, drop costs, fallback claims, budgets  |
 * | Wednesday       | Claim outcomes and remaining free agents       |
 * | Thursday–Friday | Early locks, practice reports, contingencies   |
 * | Saturday–Sunday | Final decisions, inactives, late swaps, scores |
 *
 * A lineup lock or a league deadline inside `OVERRIDE_WINDOW_MS` overrides
 * the weekday default; when both are close, the sooner one wins.
 */

export type DecisionFocusId =
  | 'results'
  | 'waivers'
  | 'claims'
  | 'early-locks'
  | 'final-decisions';

export interface DecisionFocus {
  id: DecisionFocusId;
  /** Short broadcast-style label, e.g. "Waiver Day". */
  label: string;
  /** One line on what to look at now. */
  detail: string;
  /** Why this focus: the weekday table, a game lock or a league deadline. */
  reason: 'weekday' | 'lock' | 'deadline';
  /** Eastern weekday name the default was read from. */
  weekday: string;
}

/** A lock or deadline this close (or closer) overrides the weekday default. */
export const OVERRIDE_WINDOW_MS = 12 * 60 * 60 * 1000;

const ET = 'America/New_York';

const WEEKDAY_DEFAULTS: Record<string, Omit<DecisionFocus, 'reason' | 'weekday'>> = {
  Monday: {
    id: 'results',
    label: 'Results',
    detail: 'Review results, missed opportunities and emerging roles.'
  },
  Tuesday: {
    id: 'waivers',
    label: 'Waiver Day',
    detail: 'Waivers: who to add, what it costs to drop, fallback claims and budget.'
  },
  Wednesday: {
    id: 'claims',
    label: 'Claim Outcomes',
    detail: 'Check claim outcomes and the free agents still available.'
  },
  Thursday: {
    id: 'early-locks',
    label: 'Early Locks',
    detail: 'Early locks, practice reports and contingency plans.'
  },
  Friday: {
    id: 'early-locks',
    label: 'Early Locks',
    detail: 'Early locks, practice reports and contingency plans.'
  },
  Saturday: {
    id: 'final-decisions',
    label: 'Final Decisions',
    detail: 'Final lineup calls, inactives, late swaps and scores.'
  },
  Sunday: {
    id: 'final-decisions',
    label: 'Final Decisions',
    detail: 'Final lineup calls, inactives, late swaps and scores.'
  }
};

/** Eastern weekday name ("Monday") for an instant. */
export function easternWeekday(now: Date): string {
  return new Intl.DateTimeFormat('en-US', { timeZone: ET, weekday: 'long' }).format(now);
}

function easternHourMinute(d: Date): [number, number] {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: ET,
    hour: 'numeric',
    minute: 'numeric',
    hourCycle: 'h23'
  }).formatToParts(d);
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value ?? NaN);
  return [get('hour'), get('minute')];
}

/**
 * nflverse schedule kickoff (`gameday` "YYYY-MM-DD", `gametime` "HH:MM",
 * both US Eastern) to an instant. Null when either part is missing or
 * malformed — never a guessed time.
 */
export function easternKickoff(
  gameday: string | null | undefined,
  gametime: string | null | undefined
): Date | null {
  const d = /^(\d{4})-(\d{2})-(\d{2})$/.exec(gameday ?? '');
  const t = /^(\d{1,2}):(\d{2})/.exec(gametime ?? '');
  if (!d || !t) return null;
  const [y, mo, day, h, mi] = [+d[1], +d[2], +d[3], +t[1], +t[2]];
  // Eastern is UTC-5 (EST) or UTC-4 (EDT); keep the offset that round-trips.
  for (const offset of [5, 4]) {
    const candidate = new Date(Date.UTC(y, mo - 1, day, h + offset, mi));
    const [eh, em] = easternHourMinute(candidate);
    if (eh === h && em === mi) return candidate;
  }
  return null;
}

/** "Sun 1:00 PM ET" — short Eastern label for a lock or deadline. */
export function formatEastern(d: Date): string {
  return (
    new Intl.DateTimeFormat('en-US', {
      timeZone: ET,
      weekday: 'short',
      hour: 'numeric',
      minute: '2-digit'
    }).format(d) + ' ET'
  );
}

function within(now: Date, at: Date | null | undefined): at is Date {
  if (!at) return false;
  const ms = at.getTime() - now.getTime();
  return ms >= 0 && ms <= OVERRIDE_WINDOW_MS;
}

export function getDecisionFocus(
  now: Date,
  opts: { nextLock?: Date | null; nextDeadline?: Date | null } = {}
): DecisionFocus {
  const weekday = easternWeekday(now);
  const lockSoon = within(now, opts.nextLock) ? opts.nextLock! : null;
  const deadlineSoon = within(now, opts.nextDeadline) ? opts.nextDeadline! : null;

  if (lockSoon && (!deadlineSoon || lockSoon <= deadlineSoon)) {
    return {
      id: 'final-decisions',
      label: 'Lineup Lock',
      detail: `Your starters start locking ${formatEastern(lockSoon)} — settle inactives and close calls first.`,
      reason: 'lock',
      weekday
    };
  }
  if (deadlineSoon) {
    return {
      id: 'waivers',
      label: 'Waiver Deadline',
      detail: `Waivers process ${formatEastern(deadlineSoon)} — review claims, drops and budget before then.`,
      reason: 'deadline',
      weekday
    };
  }
  return { ...WEEKDAY_DEFAULTS[weekday], reason: 'weekday', weekday };
}
