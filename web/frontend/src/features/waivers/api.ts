/**
 * Waiver review page (P3) — types and read-only fetchers for
 * web/api/routers/waiver_review.py. GET only: this page never files claims.
 */

export type BidState = 'amount' | 'zero' | 'pass' | 'unavailable' | 'not_applicable';

export interface BidInfo {
  state: BidState;
  amount: number | null;
  reason: string;
}

export interface Unavailable {
  available: boolean;
  reason: string;
}

export interface ReviewPlayer {
  sleeper_player_id: string;
  player_name: string | null;
  position: string | null;
  team: string | null;
  projected_points: number | null;
  floor: number | null;
  ceiling: number | null;
  injury_status: string | null;
  is_bye_week: boolean;
}

export interface Alternative {
  sleeper_player_id: string;
  player_name: string | null;
  projected_points: number | null;
  lineup_gain: number | null;
}

export interface ClaimRow {
  priority: number;
  add: ReviewPlayer;
  role: string | null;
  role_source: string | null;
  drop: ReviewPlayer | null;
  drop_reason:
    'open_roster_spot' | 'weakest_bench' | 'lowest_dynasty_value' | 'none_droppable' | 'dynasty_values_unavailable';
  /** What the drop was chosen on: this week's points (redraft) or dynasty market value. */
  drop_basis: 'weekly_projection' | 'dynasty_value' | null;
  drop_dynasty_value: number | null;
  drop_dynasty_rank: number | null;
  drop_consequence: string;
  lineup_gain: number | null;
  bid: BidInfo;
  confidence: Unavailable;
  competition: Unavailable;
  alternatives: Alternative[];
  shares_drop_with: number[];
  conditional_note: string | null;
}

export interface Budget {
  waiver_type: 'faab' | 'rolling' | 'unknown';
  faab_budget: number | null;
  faab_used: number | null;
  faab_left: number | null;
  waiver_priority: number | null;
}

export interface RoomBids {
  available: boolean;
  reason: string | null;
  weeks_observed: number[];
  n: number;
  median: number | null;
  p75: number | null;
  max: number | null;
  label: string;
}

export interface WaiverReviewResponse {
  league_id: string;
  user_id: string;
  season: number;
  week: number | null;
  mode: 'weekly' | 'unavailable';
  message: string | null;
  unavailable_reason: string | null;
  retryable: boolean;
  review_only_note: string;
  win_probability: Unavailable;
  budget: Budget | null;
  /** Dynasty leagues only: the basis of every proposed drop. */
  dynasty_values: { available: boolean; source: string; fetched_at: string | null; reason: string | null } | null;
  room_bids: RoomBids | null;
  teams: { team: string; is_me: boolean; faab_left: number | null }[];
  claims: ClaimRow[];
  shared_drops: {
    sleeper_player_id: string;
    player_name: string | null;
    priorities: number[];
  }[];
}

export interface PlayerDetailResponse {
  sleeper_player_id: string;
  season: number;
  week: number;
  news: {
    title: string | null;
    source: string | null;
    url: string | null;
    published_at: string | null;
  }[];
  news_unavailable: string | null;
  usage: {
    week: number;
    opponent: string | null;
    targets: number | null;
    carries: number | null;
    receptions: number | null;
    fantasy_points_half_ppr: number | null;
  }[];
  usage_unavailable: string | null;
  upcoming: { week: number; opponent: string; home_away: 'home' | 'away' }[];
  upcoming_unavailable: string | null;
  expected_duration: Unavailable;
  competing_roster_needs: Unavailable;
}

export type OutcomeKind =
  | 'won_uncontested'
  | 'won_contested'
  | 'won_free_agent'
  | 'lost_bid'
  | 'invalidated_fallback'
  | 'passed'
  | 'not_filed'
  | 'failed'
  | 'unknown';

export interface HistoryRow {
  week: number;
  priority: number | null;
  add: string;
  original_advice: Record<string, string | number | null> | null;
  manager_edit: Record<string, string | number | null> | null;
  submitted: Record<string, string | number | null> | null;
  outcome_kind: OutcomeKind;
  result: string;
  result_detail: string | null;
  winner_bid: number | null;
  rival_bids: number[];
}

export interface HistoryResponse {
  league_id: string;
  season: number;
  available: boolean;
  reason: string | null;
  decisions: HistoryRow[];
  unknown_outcomes: HistoryRow[];
}

// Browser calls go through the same-origin /api rewrite (next.config.ts), so
// the Sleeper session cookie the history gate checks travels with them.
async function getJson<T>(path: string): Promise<T> {
  const headers: Record<string, string> = {};
  const key = process.env.NEXT_PUBLIC_API_KEY;
  if (key) headers['X-API-Key'] = key;
  const res = await fetch(path, { headers, credentials: 'same-origin' });
  if (!res.ok) throw new Error(`Request failed: ${res.status}`);
  return (await res.json()) as T;
}

function qs(params: Record<string, string | number | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined) p.set(k, String(v));
  return p.toString();
}

export function fetchWaiverReview(leagueId: string, userId: string, season?: number) {
  return getJson<WaiverReviewResponse>(`/api/league/${leagueId}/waiver-review?${qs({ user_id: userId, season })}`);
}

export function fetchWaiverPlayerDetail(
  leagueId: string,
  userId: string,
  playerId: string,
  week: number,
  season?: number
) {
  return getJson<PlayerDetailResponse>(
    `/api/league/${leagueId}/waiver-review/player/${playerId}?${qs({ user_id: userId, week, season })}`
  );
}

export function fetchWaiverHistory(leagueId: string, userId: string, season?: number) {
  return getJson<HistoryResponse>(`/api/league/${leagueId}/waiver-review/history?${qs({ user_id: userId, season })}`);
}
