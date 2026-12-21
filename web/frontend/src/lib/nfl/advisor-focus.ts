/**
 * What the user is looking at right now, for the GX-01 advisor.
 *
 * League Sync records the selected league, the week on screen and the
 * shared decision result it showed (its basis); Start/Sit records the
 * players being compared. The chat client sends this with every request so
 * the advisor answers about the same league, week and comparison — and can
 * say why a result changed since it was viewed. Tab-scoped (sessionStorage):
 * nothing here is written to public assets or sent anywhere else.
 */

import type { DecisionBasis } from '@/lib/nfl/types';

export const ADVISOR_FOCUS_KEY = 'nfl.advisorFocus';

/** The basis fields needed to explain a change (subset of DecisionBasis). */
export type ViewedBasis = Pick<
  DecisionBasis,
  'key' | 'week' | 'roster_snapshot' | 'scoring_hash' | 'board_file' | 'data_timestamp'
>;

export interface AdvisorFocus {
  league_id?: string;
  week?: number;
  player?: string;
  comparison?: string[];
  basis?: ViewedBasis;
}

function storage(): Storage | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export function loadAdvisorFocus(): AdvisorFocus | null {
  const s = storage();
  if (!s) return null;
  try {
    const raw = s.getItem(ADVISOR_FOCUS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as unknown;
    return parsed && typeof parsed === 'object' ? (parsed as AdvisorFocus) : null;
  } catch {
    return null;
  }
}

/**
 * Merge `patch` into the stored focus. Selecting a different league drops
 * the previous league's week, player, comparison and basis so they never
 * leak across; the patch may supply new ones. A key the patch sets to
 * `undefined` is cleared.
 */
export function updateAdvisorFocus(patch: AdvisorFocus): void {
  const s = storage();
  if (!s) return;
  const current = loadAdvisorFocus() ?? {};
  const switching = patch.league_id !== undefined && patch.league_id !== current.league_id;
  const base: AdvisorFocus = switching ? {} : current;
  try {
    s.setItem(ADVISOR_FOCUS_KEY, JSON.stringify({ ...base, ...patch }));
  } catch {
    /* quota / private mode — focus is best-effort */
  }
}

export function viewedBasis(basis: DecisionBasis | null | undefined): ViewedBasis | undefined {
  if (!basis) return undefined;
  return {
    key: basis.key,
    week: basis.week,
    roster_snapshot: basis.roster_snapshot,
    scoring_hash: basis.scoring_hash,
    board_file: basis.board_file,
    data_timestamp: basis.data_timestamp
  };
}
