import type { GameResult } from '../../api/types';

export const TOTAL_WEEKS = 18;

interface Slate {
  season: number;
  week: number;
}

/** True when at least one game in the slate has a final score. */
export function slateHasScores(games: readonly GameResult[] | undefined): boolean {
  return !!games?.some((g) => g.home_score !== null && g.away_score !== null);
}

/**
 * Candidate (season, week) for the Scores page when the URL has no explicit
 * selection. Uses the site's current NFL (season, week) — never the calendar
 * year, so January 2027 still resolves to the 2026 season — and falls back to
 * the newest season that has results when the current one has none.
 */
export function candidateSlate(
  current: Slate | undefined,
  availableSeasons: readonly number[]
): Slate | undefined {
  if (!current) return undefined;
  if (availableSeasons.length === 0 || availableSeasons.includes(current.season)) {
    return { season: current.season, week: clampWeek(current.week) };
  }
  // Current season has no results yet: newest season we do have, final week.
  return { season: Math.max(...availableSeasons), week: TOTAL_WEEKS };
}

/**
 * Step back one week when the candidate week has no finished games yet
 * (opening day, or the upcoming week after a Tuesday rollover). A partially
 * played week keeps showing itself.
 */
export function defaultSlate(candidate: Slate, candidateHasScores: boolean): Slate {
  if (candidateHasScores || candidate.week <= 1) return candidate;
  return { season: candidate.season, week: candidate.week - 1 };
}

/** Most week probes issued when the current-week endpoint is down. */
export const MAX_OUTAGE_PROBES = 8;

/**
 * Walk back from `candidate.week` (at most `maxProbes` weeks, never below
 * week 1) to the first week with scores. `fetchWeek` resolves to the games of
 * a week, or undefined when the week does not exist (404); any other failure
 * must reject — a failed probe is an error, never "no scores". When every
 * probed week is empty, step back once past the last probe (opening day
 * stays on week 1).
 */
export async function findScoredSlate(
  candidate: Slate,
  maxProbes: number,
  fetchWeek: (season: number, week: number) => Promise<readonly GameResult[] | undefined>
): Promise<Slate> {
  const probes = Math.max(1, Math.min(maxProbes, candidate.week));
  for (let i = 0; i < probes; i++) {
    const week = candidate.week - i;
    if (slateHasScores(await fetchWeek(candidate.season, week))) {
      return { season: candidate.season, week };
    }
  }
  return { season: candidate.season, week: Math.max(1, candidate.week - probes) };
}

export function clampWeek(week: number): number {
  return Math.min(Math.max(week, 1), TOTAL_WEEKS);
}
