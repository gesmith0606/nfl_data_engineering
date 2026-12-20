/**
 * League context for the AI advisor.
 *
 * The chat client (use-persistent-chat) sends the user's connected Sleeper
 * leagues with every request. This module sanitizes that untrusted payload
 * and renders the system-prompt block that makes the advisor league-aware.
 */

export interface AdvisorLeague {
  league_id: string;
  league_name: string;
  season: string;
  user_id: string;
  username: string;
  roster_positions: string[];
  scoring_format_label: string;
}

const MAX_LEAGUES = 3;

// Sleeper IDs are numeric snowflakes (18-19 digits); allow word chars only,
// length-capped, so untrusted client payloads can never smuggle path segments
// into backend URLs.
const SAFE_ID = /^\w{1,30}$/;

// Free-text fields flow into the system prompt: strip newlines and cap length
// so a crafted value can't open a fake system-prompt block.
function asLabel(value: unknown, fallback: string, maxLen: number): string {
  const s = typeof value === 'string' && value.length > 0 ? value : fallback;
  return s.replace(/\s+/g, ' ').trim().slice(0, maxLen);
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}

/**
 * Sanitize the `leagues` field of the chat request body. Drops entries
 * without the identifiers required to call league endpoints; never throws.
 */
export function parseAdvisorLeagues(raw: unknown): AdvisorLeague[] {
  if (!Array.isArray(raw)) return [];
  const leagues: AdvisorLeague[] = [];
  for (const entry of raw) {
    if (leagues.length >= MAX_LEAGUES) break;
    if (typeof entry !== 'object' || entry === null) continue;
    const e = entry as Record<string, unknown>;
    const leagueId = asString(e.league_id);
    const userId = asString(e.user_id);
    if (!SAFE_ID.test(leagueId) || !SAFE_ID.test(userId)) continue;
    leagues.push({
      league_id: leagueId,
      user_id: userId,
      league_name: asLabel(e.league_name, 'Unnamed league', 100),
      season: asLabel(e.season, '', 10),
      username: asLabel(e.username, '', 40),
      roster_positions: Array.isArray(e.roster_positions)
        ? e.roster_positions
            .filter((p): p is string => typeof p === 'string')
            .slice(0, 25)
            .map((p) => asLabel(p, '', 12))
        : [],
      scoring_format_label: asLabel(e.scoring_format_label, 'Half PPR', 60)
    });
  }
  return leagues;
}

/**
 * Render the system-prompt block describing the user's connected leagues.
 * Returns '' when no leagues are connected so the base prompt is unchanged.
 */
export function buildLeagueContextPrompt(leagues: AdvisorLeague[]): string {
  if (leagues.length === 0) return '';

  const lines = leagues.map((l, i) => {
    const starters = l.roster_positions.filter((p) => p !== 'BN');
    const roster =
      starters.length > 0 ? ` | Starting slots: ${starters.join(', ')}` : '';
    const primary = i === 0 && leagues.length > 1 ? ' (PRIMARY)' : '';
    return `- "${l.league_name}"${primary} — league_id: ${l.league_id}, season: ${l.season}, Sleeper user: ${l.username} (user_id: ${l.user_id}), scoring: ${l.scoring_format_label}${roster}`;
  });

  return `

CONNECTED LEAGUE CONTEXT:
The user has connected the following Sleeper league(s) on this site:
${lines.join('\n')}

Because of this you KNOW who the user is — never ask them for a league ID or user ID.
- When they ask about "my team", "my lineup", "my roster", "who should I start",
  or "who should I drop": call getMyRoster or getMyLineup first (they default to
  the primary league) so advice is grounded in their actual players.
- When they ask about waivers or free agents ("who should I pick up this week"):
  call getMyWaiverTargets with its default horizon='week' — it only returns players
  actually unrostered in their league, ranked by league-scored WEEKLY projection for
  the week it reports. Name that week in your answer. Use horizon='season' only for
  rest-of-season or dynasty research, and call it a season ranking. If it returns
  available=false, say the weekly list is unavailable and why; do not answer with
  season or generic rankings instead.
- Use the league's scoring format shown above (not generic Half-PPR) when framing advice.
- If they name a different connected league, pass that league's leagueId to the tools.`;
}

/** What the user is looking at (sent by the client; see lib/nfl/advisor-focus). */
export interface AdvisorFocusContext {
  league_id: string | null;
  week: number | null;
  player: string | null;
  comparison: string[];
  /** The shared decision result the user last saw on screen. */
  viewed: {
    key: string;
    week: number | null;
    roster_snapshot: string;
    scoring_hash: string;
    board_file: string | null;
    data_timestamp: string | null;
  } | null;
}

const HASH = /^[0-9a-f]{12}$/;
const BOARD_FILE = /^[\w.-]{1,120}$/;
const TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/;

function asWeek(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 18
    ? value
    : null;
}

/**
 * Sanitize the `focus` field of the chat request body. The league must be
 * one of the (already sanitized) connected leagues; everything else is
 * validated or dropped. Never throws.
 */
export function parseAdvisorFocus(raw: unknown, leagues: AdvisorLeague[]): AdvisorFocusContext {
  const empty: AdvisorFocusContext = {
    league_id: null,
    week: null,
    player: null,
    comparison: [],
    viewed: null
  };
  if (typeof raw !== 'object' || raw === null) return empty;
  const f = raw as Record<string, unknown>;
  const leagueId = asString(f.league_id);
  const league_id = leagues.some((l) => l.league_id === leagueId) ? leagueId : null;
  // Quotes are stripped too: these values are quoted in the system prompt.
  const player =
    typeof f.player === 'string' && f.player.trim() ? asLabel(f.player, '', 80).replace(/"/g, '') : null;
  const comparison = Array.isArray(f.comparison)
    ? f.comparison
        .filter((p): p is string => typeof p === 'string' && p.trim().length > 0)
        .slice(0, 4)
        .map((p) => asLabel(p, '', 80).replace(/"/g, ''))
    : [];
  let viewed: AdvisorFocusContext['viewed'] = null;
  const b = f.basis;
  // A viewed result only makes sense for the focused league.
  if (league_id && typeof b === 'object' && b !== null) {
    const v = b as Record<string, unknown>;
    const key = asString(v.key);
    const roster = asString(v.roster_snapshot);
    const scoring = asString(v.scoring_hash);
    if (HASH.test(key) && HASH.test(roster) && HASH.test(scoring)) {
      const board = asString(v.board_file);
      const ts = asString(v.data_timestamp);
      viewed = {
        key,
        week: asWeek(v.week),
        roster_snapshot: roster,
        scoring_hash: scoring,
        board_file: BOARD_FILE.test(board) ? board : null,
        data_timestamp: TIMESTAMP.test(ts) ? ts : null
      };
    }
  }
  return {
    league_id,
    week: league_id ? asWeek(f.week) : null,
    player,
    comparison,
    viewed
  };
}

/** Render the "what the user is looking at" block ('' when nothing is known). */
export function buildFocusPrompt(focus: AdvisorFocusContext, leagues: AdvisorLeague[]): string {
  const league = leagues.find((l) => l.league_id === focus.league_id);
  const parts: string[] = [];
  if (league) {
    parts.push(
      `- Selected league: "${league.league_name}" (league_id ${league.league_id}, scoring: ${league.scoring_format_label}). League tools default to it.`
    );
  }
  if (focus.week) parts.push(`- Week on screen: ${focus.week}.`);
  if (focus.player) parts.push(`- Selected player: "${focus.player}".`);
  if (focus.comparison.length > 1) {
    parts.push(`- Current comparison: ${focus.comparison.map((p) => `"${p}"`).join(' vs ')}.`);
  }
  if (parts.length === 0) return '';
  return `

CURRENT FOCUS (what the user is looking at — "he", "this week" and "this league" refer to it):
${parts.join('\n')}
- "Would he start for me?", "Why did this change?" and "What would I bid?": call
  getMyDecision (pass player when a player is meant). Answer from its result only.
  For bids: if bid.available is false, say no calibrated bid is available and why —
  never invent an amount and never treat unknown rival demand as zero.
  For "why did this change": use changes_since_viewed; if it is empty the result
  has not changed since the user saw it.`;
}

/** The basis fields used to explain a change between two results. */
export interface DecisionBasisLike {
  key: string;
  week: number | null;
  roster_snapshot: string;
  scoring_hash: string;
  board_file: string | null;
  data_timestamp: string | null;
}

/** Why the current result differs from the one the user saw, by component. */
export function describeBasisChanges(
  viewed: DecisionBasisLike,
  current: DecisionBasisLike
): string[] {
  if (viewed.key === current.key) return [];
  const reasons: string[] = [];
  if (viewed.week !== current.week) {
    reasons.push(`Different week: viewed week ${viewed.week ?? '?'}, now week ${current.week ?? '?'}.`);
  }
  if (viewed.board_file !== current.board_file) {
    reasons.push(
      `New projections: the weekly board changed (${viewed.data_timestamp ?? 'unknown time'} -> ${current.data_timestamp ?? 'unknown time'}).`
    );
  }
  if (viewed.roster_snapshot !== current.roster_snapshot) {
    reasons.push('Rosters changed in the league (an add, drop or lineup change).');
  }
  if (viewed.scoring_hash !== current.scoring_hash) {
    reasons.push('League scoring settings changed.');
  }
  if (reasons.length === 0) reasons.push('The result changed for a reason the basis does not record.');
  return reasons;
}
