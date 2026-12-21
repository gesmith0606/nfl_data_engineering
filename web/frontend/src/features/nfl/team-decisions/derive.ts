/**
 * Pure derivations for the connected-manager home: what needs attention,
 * the recommended moves (including an explicit hold), the next lineup lock
 * and the news that touches the roster.
 *
 * Everything here reads the My Week payload as-is and never invents a value:
 * a missing range, bid or deadline is reported as missing. When P1 reshapes
 * the shared recommendation result, re-point `use-team-decisions.ts`; these
 * functions take plain data and stay testable without React.
 */

import { easternKickoff, formatEastern } from '@/lib/nfl/decision-focus';
import type {
  GameResult,
  MyWeekPlayer,
  MyWeekResponse,
  MyWeekSlot,
  MyWeekWaiverTarget,
  NewsItem
} from '@/lib/nfl/types';

/** A bench option this close (projected points) to a starter is a close call. */
export const CLOSE_CALL_PTS = 1.0;

/** Mirrors `src/roster_optimizer.py::_SLOT_ELIGIBILITY` display names. */
const SLOT_ELIGIBILITY: Record<string, string[]> = {
  FLEX: ['RB', 'WR', 'TE'],
  WRRB_FLEX: ['RB', 'WR'],
  REC_FLEX: ['WR', 'TE'],
  WRRB_WRT: ['RB', 'WR', 'TE'],
  SFLEX: ['QB', 'RB', 'WR', 'TE'],
  SUPER_FLEX: ['QB', 'RB', 'WR', 'TE'],
  QB_WR_RB_TE: ['QB', 'RB', 'WR', 'TE']
};

function eligible(slot: string, position: string | null): boolean {
  const pos = (position ?? '').toUpperCase();
  return (SLOT_ELIGIBILITY[slot.toUpperCase()] ?? [slot.toUpperCase()]).includes(pos);
}

const pts = (p: { projected_points: number | null }) => p.projected_points ?? 0;
const fmt = (n: number) => n.toFixed(1);
const inactive = (p: MyWeekPlayer) => p.is_out || p.is_bye_week;
const STATUS_CHECK = new Set(['QUESTIONABLE', 'DOUBTFUL']);

export function rangeText(p: Pick<MyWeekPlayer, 'floor' | 'ceiling'>): string {
  return p.floor != null && p.ceiling != null
    ? `${fmt(p.floor)}–${fmt(p.ceiling)}`
    : 'range not available';
}

function whyInactive(p: MyWeekPlayer): string {
  if (p.is_bye_week) return 'on bye';
  return p.injury_status ?? 'Out';
}

export interface PlayerRef {
  name: string;
  position: string | null;
  team: string | null;
}

const ref = (p: MyWeekPlayer): PlayerRef => ({
  name: p.player_name ?? 'Unknown player',
  position: p.position,
  team: p.team
});

export type AttentionKind = 'inactive' | 'status' | 'close-call' | 'waiver';

export interface AttentionItem {
  id: string;
  kind: AttentionKind;
  /** Higher = more urgent. Kind sets the band; size breaks ties within it. */
  urgency: number;
  title: string;
  detail: string;
  players: PlayerRef[];
  /** Comparison or follow-up page, when one exists. */
  href: string | null;
}

export interface RecommendedMove {
  id: string;
  kind: 'lineup' | 'waiver';
  hold: boolean;
  action: string;
  /** Projected weekly points change; 0 for a hold or a non-actionable move. */
  projectedChange: number;
  /**
   * False when the move cannot be made any more (a player in it is already
   * locked); its gain is then not shown as achievable.
   */
  actionable: boolean;
  uncertainty: string;
  evidence: string[];
  alternatives: string[];
  players: PlayerRef[];
}

export type LineupTone = 'ok' | 'warn' | 'alert' | 'unknown';

export interface LeagueSummary {
  weekly: boolean;
  lineupTone: LineupTone;
  lineupStatus: string;
  attention: AttentionItem[];
  moves: RecommendedMove[];
  /** NFL teams of everyone in (or proposed for) the lineup — for lock times. */
  starterTeams: string[];
  roster: PlayerRef[];
}

function inactiveStarters(w: MyWeekResponse): MyWeekPlayer[] {
  const seen = new Set<string>();
  // to_bench = starters set in Sleeper that the optimal lineup drops; an Out
  // player there is still in the live lineup. An Out optimal starter means
  // there was no healthy alternative for the slot.
  return [...(w.changes?.to_bench ?? []), ...w.optimal_starters].filter((p) => {
    if (!inactive(p) || seen.has(p.sleeper_player_id)) return false;
    seen.add(p.sleeper_player_id);
    return true;
  });
}

function closeCalls(w: MyWeekResponse): AttentionItem[] {
  const items: AttentionItem[] = [];
  const healthyBench = w.bench.filter((p) => !inactive(p));
  for (const s of w.optimal_starters) {
    if (inactive(s)) continue;
    let best: { p: MyWeekPlayer; gap: number } | null = null;
    for (const b of healthyBench) {
      if (!eligible(s.slot, b.position)) continue;
      const gap = pts(s) - pts(b);
      if (gap >= 0 && gap <= CLOSE_CALL_PTS && (!best || gap < best.gap)) {
        best = { p: b, gap };
      }
    }
    if (best) {
      items.push({
        id: `close-${s.sleeper_player_id}-${best.p.sleeper_player_id}`,
        kind: 'close-call',
        urgency: 200 + (CLOSE_CALL_PTS - best.gap),
        title: `Close call at ${s.slot}: ${s.player_name} vs ${best.p.player_name}`,
        detail: `${fmt(pts(s))} (${rangeText(s)}) vs ${fmt(pts(best.p))} (${rangeText(
          best.p
        )}) — ${fmt(best.gap)} pts apart, inside the noise; check news before lock.`,
        players: [ref(s), ref(best.p)],
        href: '/dashboard/start-sit'
      });
    }
  }
  return items;
}

function starterFor(w: MyWeekResponse, name: string | null, slot: string | null) {
  return w.optimal_starters.find((s) => s.player_name === name && (!slot || s.slot === slot));
}

/**
 * Free agents who would start. `starter` is the player pushed out of the best
 * lineup, or null when the free agent fills a starting slot the roster leaves
 * empty. `upgrade_slot` is the slot the free agent himself would start in.
 */
function waiverUpgrades(w: MyWeekResponse) {
  return w.waiver_targets
    .map((t) => {
      if (!t.upgrades_over) {
        return t.upgrade_slot ? { t, starter: null, gain: pts(t) } : null;
      }
      const starter = starterFor(w, t.upgrades_over, null);
      return starter ? { t, starter, gain: pts(t) - pts(starter) } : null;
    })
    .filter((x): x is NonNullable<typeof x> => x !== null && x.gain > 0)
    .sort((a, b) => b.gain - a.gain);
}

/** "would start at RB, pushing X out of the lineup" / "would fill your empty QB slot". */
function startsText(t: MyWeekWaiverTarget, starter: MyWeekSlot | null): string {
  const slot = t.upgrade_slot ?? starter?.slot ?? 'a starting slot';
  return starter
    ? `would start at ${slot}, pushing ${starter.player_name} out of the lineup`
    : `would fill your empty ${slot} slot`;
}

/** Schedule context for lock checks; omit it and nothing is treated as locked. */
export interface LockContext {
  /** The games of the payload's own season and week. */
  games: GameResult[];
  now: Date;
}

/** Kickoff of the player's game when it is at or before `now`, else null. */
function kickedOff(p: MyWeekPlayer, lock: LockContext | undefined): Date | null {
  if (!lock || !p.team) return null;
  const team = canonTeam(p.team);
  for (const g of lock.games) {
    if (canonTeam(g.home_team) !== team && canonTeam(g.away_team) !== team) continue;
    const at = easternKickoff(g.game_date, g.game_time);
    if (at && at <= lock.now) return at;
  }
  return null;
}

function lineupMove(w: MyWeekResponse, lock?: LockContext): RecommendedMove | null {
  const c = w.changes;
  if (!c) return null;
  if (c.net_gain <= 0) {
    return {
      id: 'lineup-hold',
      kind: 'lineup',
      hold: true,
      actionable: true,
      action: 'Hold your lineup',
      projectedChange: 0,
      uncertainty: 'No change proposed.',
      evidence: [
        `Your set lineup matches the optimal lineup (${fmt(c.optimal_points)} pts, ${w.scoring_format_label}).`
      ],
      alternatives: [],
      players: []
    };
  }
  const start = c.to_start.map((p: MyWeekSlot) => `${p.player_name} (${p.slot})`).join(', ');
  const bench = c.to_bench.map((p) => p.player_name).join(', ');
  const involved = [...c.to_start, ...c.to_bench];
  // My Week does not pair the starts with the benchings, so the gain of the
  // swaps still open cannot be recomputed here: report the whole change as
  // not actionable rather than show a gain that includes a locked player.
  const locked = involved.filter((p) => kickedOff(p, lock));
  if (locked.length > 0) {
    const n = locked.length;
    return {
      id: 'lineup-change',
      kind: 'lineup',
      hold: false,
      actionable: false,
      action: `Not actionable: ${n} player${n > 1 ? 's' : ''} already locked — re-check your lineup on your league site.`,
      projectedChange: 0,
      uncertainty: involved.map((p) => `${p.player_name} ${rangeText(p)}`).join(' · '),
      evidence: [
        ...locked.map((p) => `${p.player_name}'s game kicked off ${formatEastern(kickedOff(p, lock)!)}.`),
        `The unconstrained optimal lineup (${fmt(c.optimal_points)} vs set ${fmt(c.current_points)} pts) includes locked players, so its gain is not achievable.`
      ],
      alternatives: [],
      players: involved.map(ref)
    };
  }
  return {
    id: 'lineup-change',
    kind: 'lineup',
    hold: false,
    actionable: true,
    action: bench ? `Start ${start}; bench ${bench}` : `Start ${start}`,
    projectedChange: c.net_gain,
    uncertainty: involved.map((p) => `${p.player_name} ${rangeText(p)}`).join(' · '),
    evidence: [
      `Optimal ${fmt(c.optimal_points)} vs set ${fmt(c.current_points)} pts, week ${w.week} projections under ${w.scoring_format_label}.`,
      ...involved.filter(inactive).map((p) => `${p.player_name} is ${whyInactive(p)}.`)
    ],
    alternatives: [`Hold the current lineup (${fmt(c.current_points)} pts).`],
    players: involved.map(ref)
  };
}

function waiverMove(w: MyWeekResponse): RecommendedMove {
  const ups = waiverUpgrades(w);
  if (ups.length === 0) {
    const n = w.waiver_targets.length;
    return {
      id: 'waiver-hold',
      kind: 'waiver',
      hold: true,
      actionable: true,
      // Only the ranked candidates in the payload were checked, not the pool.
      action: n
        ? `Hold — none of the ${n} free agent${n > 1 ? 's' : ''} checked would start for you this week`
        : 'Hold — no ranked free agents to check this week',
      projectedChange: 0,
      uncertainty: 'No change proposed.',
      evidence: [
        w.waiver_targets.length
          ? `Checked the top ${w.waiver_targets.length} free agents by week ${w.week} projection under ${w.scoring_format_label}.`
          : 'No ranked free agents on this week’s board.'
      ],
      alternatives: [],
      players: []
    };
  }
  const [{ t, starter, gain }, ...rest] = ups;
  return {
    id: `waiver-${t.sleeper_player_id}`,
    kind: 'waiver',
    hold: false,
    actionable: true,
    action: `Add ${t.player_name} (${t.position}, ${t.team ?? 'FA'}) — ${startsText(t, starter)}`,
    projectedChange: gain,
    uncertainty: starter
      ? `${t.player_name} ${rangeText(t)} · ${starter.player_name} ${rangeText(starter)}`
      : `${t.player_name} ${rangeText(t)}`,
    evidence: [
      starter
        ? `${fmt(pts(t))} vs ${fmt(pts(starter))} pts, week ${w.week} projection under ${w.scoring_format_label}.`
        : `${fmt(pts(t))} pts in a slot that is empty now, week ${w.week} projection under ${w.scoring_format_label}.`,
      'One-week view only: bid, drop cost and rest-of-season value are not in this data.'
    ],
    alternatives: [
      ...rest
        .slice(0, 2)
        .map((u) =>
          u.starter
            ? `Add ${u.t.player_name} (+${fmt(u.gain)} over ${u.starter.player_name}).`
            : `Add ${u.t.player_name} (+${fmt(u.gain)} in an empty slot).`
        ),
      'Hold — keep the roster as is.'
    ],
    players: starter ? [ref(t), ref(starter)] : [ref(t)]
  };
}

/**
 * `lock` = the week's games and the current time; pass it only when the games
 * belong to the payload's season and week.
 */
export function summarizeLeague(w: MyWeekResponse, lock?: LockContext): LeagueSummary {
  const roster = [...w.optimal_starters, ...w.bench].map(ref);
  if (w.mode !== 'weekly') {
    return {
      weekly: false,
      lineupTone: 'unknown',
      lineupStatus: 'Weekly board not available',
      attention: [],
      moves: [],
      starterTeams: [],
      roster
    };
  }

  const out = inactiveStarters(w);
  const statusChecks = w.optimal_starters.filter(
    (p) => !inactive(p) && STATUS_CHECK.has((p.injury_status ?? '').toUpperCase())
  );
  const attention: AttentionItem[] = [
    ...out.map((p) => ({
      id: `inactive-${p.sleeper_player_id}`,
      kind: 'inactive' as const,
      urgency: 400 + pts(p),
      title: `${p.player_name} is ${whyInactive(p)}`,
      detail: !w.changes?.to_bench.some((b) => b.sleeper_player_id === p.sleeper_player_id)
        ? 'No healthy alternative on your roster for this slot.'
        : kickedOff(p, lock)
          ? 'Still in your set lineup, and his game has kicked off — locked.'
          : 'Still in your set lineup — swap before lock.',
      players: [ref(p)],
      href: null
    })),
    ...statusChecks.map((p) => ({
      id: `status-${p.sleeper_player_id}`,
      kind: 'status' as const,
      urgency: 300 + pts(p),
      title: `${p.player_name} is ${p.injury_status}`,
      detail: `Projected ${fmt(pts(p))} (${rangeText(p)}). Confirm the game-day ruling before lock.`,
      players: [ref(p)],
      href: null
    })),
    ...closeCalls(w),
    ...waiverUpgrades(w)
      .slice(0, 3)
      .map(({ t, starter, gain }) => ({
        id: `waiver-${t.sleeper_player_id}`,
        kind: 'waiver' as const,
        urgency: 100 + gain,
        title: starter
          ? `${t.player_name} would start over ${starter.player_name}`
          : `${t.player_name} would fill an empty starting slot`,
        detail: `Free agent, +${fmt(gain)} projected at ${t.upgrade_slot ?? starter?.slot ?? 'a starting slot'} this week.`,
        players: starter ? [ref(t), ref(starter)] : [ref(t)],
        href: `/dashboard/waivers?league=${encodeURIComponent(w.league_id)}`
      }))
  ].sort((a, b) => b.urgency - a.urgency);

  const lineup = lineupMove(w, lock);
  const gain = w.changes?.net_gain ?? 0;
  const lineupTone: LineupTone = out.length ? 'alert' : gain > 0 ? 'warn' : 'ok';
  const lineupStatus = out.length
    ? `${out.length} inactive starter${out.length > 1 ? 's' : ''}`
    : gain > 0
      ? lineup?.actionable === false
        ? 'Changes blocked — players locked'
        : `Changes suggested (+${fmt(gain)})`
      : 'Lineup optimal';

  const lineupPlayers = [...w.optimal_starters, ...(w.changes?.to_bench ?? [])];
  return {
    weekly: true,
    lineupTone,
    lineupStatus,
    attention,
    moves: [lineup, waiverMove(w)].filter((m): m is RecommendedMove => m !== null),
    starterTeams: [...new Set(lineupPlayers.map((p) => canonTeam(p.team)).filter(Boolean))],
    roster
  };
}

/* ----------------------------- locks & news ------------------------------ */

const TEAM_ALIASES: Record<string, string> = { LAR: 'LA', JAC: 'JAX', WSH: 'WAS' };
function canonTeam(team: string | null | undefined): string {
  const t = (team ?? '').toUpperCase();
  return TEAM_ALIASES[t] ?? t;
}

/** Earliest kickoff after `now` among games involving `teams`. */
export function nextLock(games: GameResult[], teams: string[], now: Date): Date | null {
  const mine = new Set(teams.map(canonTeam));
  let best: Date | null = null;
  for (const g of games) {
    if (!mine.has(canonTeam(g.home_team)) && !mine.has(canonTeam(g.away_team))) continue;
    const at = easternKickoff(g.game_date, g.game_time);
    if (at && at > now && (!best || at < best)) best = at;
  }
  return best;
}

export function normalizeName(name: string | null | undefined): string {
  return (name ?? '')
    .toLowerCase()
    .replace(/[.'’-]/g, '')
    .replace(/\b(jr|sr|ii|iii|iv|v)\b/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

export interface RosterNews {
  item: NewsItem;
  player: PlayerRef;
}

/**
 * News items whose subject is one of the roster's players, newest first.
 * Only player-subject items count (a coach or team story naming the player
 * is not about him), and status badges are deliberately not carried — see
 * GIQ_WEB_APP_REVIEW P0 #2 on injury attribution.
 */
export function newsForRoster(items: NewsItem[], roster: PlayerRef[], limit = 6): RosterNews[] {
  const byName = new Map(roster.map((p) => [normalizeName(p.name), p]));
  const seen = new Set<string>();
  const out: RosterNews[] = [];
  for (const item of items) {
    if (item.subject_type && item.subject_type !== 'player') continue;
    const player = byName.get(normalizeName(item.player_name));
    if (!player) continue;
    const key = item.doc_id ?? `${item.title}|${item.player_name}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ item, player });
  }
  const t = (n: RosterNews) => (n.item.published_at ? Date.parse(n.item.published_at) || 0 : 0);
  return out.sort((a, b) => t(b) - t(a)).slice(0, limit);
}
