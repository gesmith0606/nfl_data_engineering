/**
 * Which 2026 weeks the live scorecard has graded, and why the others are not.
 *
 * Source: `live2026.coverage` in model-metrics.json, written by
 * scripts/generate_frontend_metrics.py from output/grading/season=YYYY/scorecard_weeks.csv.
 * An older JSON without `coverage` falls back to the graded-week list: gaps up
 * to the latest graded week are shown with an unknown reason, and nothing is
 * claimed about weeks after it.
 */

export interface WeekNotGraded {
  week: number;
  status: string;
  reason: string;
}

export interface LiveCoverage {
  latestGradedWeek: number | null;
  gradedWeeks: number[];
  throughWeek: number;
  notGraded: WeekNotGraded[];
  playerWeeks: number;
}

export interface LiveCoverageSource {
  weeks_covered?: number[];
  coverage?: Partial<LiveCoverage> | null;
  overall: { n: number };
}

/** Plain-language reason per status code written by season_scorecard.py. */
export const NOT_GRADED_LABEL: Record<string, string> = {
  no_board: 'no projections were published for this week, so there is no live forecast to grade',
  awaiting_results: 'results are not in yet',
  partial_results: 'some teams have no statistics yet (games still being played, or a delayed feed); graded once every team has them',
  no_eligible: 'no gradable player-weeks',
  unknown: 'reason unknown'
};

export function notGradedLabel(status: string): string {
  // Own-property check: a status like "constructor" must not hit the prototype.
  return Object.prototype.hasOwnProperty.call(NOT_GRADED_LABEL, status)
    ? NOT_GRADED_LABEL[status]
    : 'not graded';
}

export function liveCoverage(live: LiveCoverageSource): LiveCoverage {
  const c = live.coverage;
  if (c && Array.isArray(c.gradedWeeks) && Array.isArray(c.notGraded)) {
    const graded = [...c.gradedWeeks].sort((a, b) => a - b);
    return {
      latestGradedWeek: c.latestGradedWeek ?? (graded.length ? graded[graded.length - 1] : null),
      gradedWeeks: graded,
      throughWeek: c.throughWeek ?? (graded.length ? graded[graded.length - 1] : 0),
      notGraded: [...c.notGraded].sort((a, b) => a.week - b.week),
      playerWeeks: c.playerWeeks ?? live.overall.n
    };
  }
  const graded = [...(live.weeks_covered ?? [])].sort((a, b) => a - b);
  const latest = graded.length ? graded[graded.length - 1] : null;
  const notGraded: WeekNotGraded[] = [];
  for (let w = 1; latest !== null && w <= latest; w++) {
    if (!graded.includes(w)) notGraded.push({ week: w, status: 'unknown', reason: 'unknown' });
  }
  return {
    latestGradedWeek: latest,
    gradedWeeks: graded,
    throughWeek: latest ?? 0,
    notGraded,
    playerWeeks: live.overall.n
  };
}

/** "Graded through week 13 · 9 of 15 weeks graded" (never implies a complete season). */
export function coverageHeadline(c: LiveCoverage): string {
  if (c.latestGradedWeek === null) return 'No 2026 week graded yet';
  return `Graded through week ${c.latestGradedWeek} · ${c.gradedWeeks.length} of ${c.throughWeek} weeks graded`;
}
