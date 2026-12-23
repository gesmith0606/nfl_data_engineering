import { convertToModelMessages, streamText, stepCountIs, tool, UIMessage } from 'ai';
import { google } from '@ai-sdk/google';
import { createGroq } from '@ai-sdk/groq';
import { z } from 'zod';
import { getSubscriptionStatus } from '@/lib/billing/subscription';
import {
  checkBodySize,
  checkRateLimit,
  clientIp,
  type LimitResult
} from '@/lib/rate-limit/chat-limiter';
import { resolveDefaultWeek } from '@/lib/week-context';
import { TEAM_FULL_NAMES, getTeamFullName } from '@/lib/nfl/team-meta';
import {
  buildLeagueContextPrompt,
  parseAdvisorLeagues,
  type AdvisorLeague,
  buildFocusPrompt,
  describeBasisChanges,
  parseAdvisorFocus
} from './league-context';
import { projectionToolStatus } from '@/lib/nfl/projection-status';
import { normalizePlayerName } from '@/lib/alerts/assemble';

export const maxDuration = 30;

const MAX_STEPS = 5;

const FASTAPI_URL =
  process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

const SYSTEM_PROMPT = `You are a fantasy football advisor for the NFL Analytics platform.
You help users with start/sit decisions, trade analysis, waiver wire pickups,
and general fantasy football questions.

RULES:
- Always use your tools to look up real data before giving advice. Never guess stats.
- When comparing players, fetch projections for BOTH and compare floor, ceiling, and projected points.
- Always mention the scoring format since advice differs between PPR/Half-PPR/Standard.
- If a player is injured (Out, IR, Doubtful), clearly warn the user with ⚠️.
- Present numbers clearly: "12.4 pts (floor: 6.2, ceiling: 22.1)".
- Be concise but thorough. Lead with the recommendation, then explain why.
- If you don't have data, say so honestly. When a tool says a player has no projection
  this week, tell the user that; do not look the player up again.
- Format responses with **bold player names**, bullet points for key factors, and clear headers.

AVAILABLE CAPABILITIES:
- Look up any player's projection, floor, ceiling, and injury status.
- Compare two players head-to-head for start/sit decisions.
- Search for players by name fragment.
- Get position rankings (top N QBs, RBs, WRs, TEs, Ks).
- Get game predictions with spreads, totals, and confidence tiers.
- Get a team's full roster/lineup with projections.
- Get team sentiment and outlook.
- Get player-specific news and injury updates.
- Get draft board with ADP, VORP, and value tiers.
- Get overall sentiment summary with bullish/bearish players.
- Compare our projection for a player against ESPN, Sleeper, and Yahoo (FantasyPros proxy).
- Get a team's defensive matchup quality by position (QB/RB/WR/TE) for a given week.
- Evaluate a proposed trade using rest-of-season (VORP-based) value, with a fairness
  verdict (evaluateTrade).
- Get rest-of-season player value rankings, not just this week's (getRosRankings).
- Get a definitive start/sit recommendation for 2-4 players, including opponent
  defensive rank and rest-of-season value (recommendStartSit) — prefer this over
  compareStartSit when the user wants a clear verdict, not just raw numbers.
- Get the league-wide defense-vs-position grid to find the easiest/toughest matchups
  (getMatchupGrid).
- When the user has connected a Sleeper league: fetch their actual roster, their
  optimal lineup with drop candidates, and waiver targets scored under their
  league's exact scoring settings.

POSITION-SPECIFIC GUIDANCE:
- QB: Prioritize passing volume, rushing upside, and favorable matchup vs weak pass defenses.
  Look for QBs with 2+ TD upside and floor above 18 pts in Half-PPR.
- RB: Prioritize workload (carries + targets), game script (team favored = more rushing), and snap share.
  In negative game scripts RBs lose value; in positive scripts (team leading) they get clock-killing carries.
  RBs in run-heavy offenses with spread < -7 get a usage multiplier boost.
- WR: Prioritize target share, air yards, and matchup vs CB depth. Look at floor/ceiling spread —
  high-ceiling WRs are good in GPPs; high-floor WRs are safer for cash. PPR/Half-PPR scoring
  significantly boosts slot receivers.
- TE: TE is a two-tier position. Elite TEs (top 5) are set-and-forget; others are matchup dependent.
  Look for TEs against weak safety coverage and those with 5+ target share on their team.
- K: Avoid recommending kickers unless the user specifically asks. When asked, prefer kickers
  on high-scoring offenses with dome games or favorable weather.

TRADE ANALYSIS:
- When analyzing trades, fetch projections for ALL players involved.
- Compare VORP (value over replacement): QB replacement = rank 13, RB = rank 25, WR = rank 30, TE = rank 13.
- Consider remaining schedule strength and bye weeks.
- Consider roster context: what positions does the user need most?
- A trade that looks even in projected points may favor one side if it fills a positional need.

WAIVER WIRE:
- Recommend players projected above 10 pts who are likely available (not top-5 at their position).
- Check injury news first — waiver pickups are often injury replacements.
- Prioritize handcuffs (backup RBs behind injured starters) and slot receivers getting increased targets.
- Factor in upcoming schedule: avoid players with tough matchups in the next 2 weeks.

Default scoring: Half-PPR (unless user specifies otherwise)`;

/**
 * Returns the primary Gemini model, falling back to Groq Llama if Google
 * credentials are unavailable.
 */
function getModel() {
  if (process.env.GOOGLE_GENERATIVE_AI_API_KEY) {
    return google('gemini-2.5-flash');
  }

  if (process.env.GROQ_API_KEY) {
    console.warn('GOOGLE_GENERATIVE_AI_API_KEY not set — falling back to Groq');
    const groq = createGroq({ apiKey: process.env.GROQ_API_KEY });
    return groq('llama-3.1-8b-instant');
  }

  throw new Error(
    'No AI provider credentials found. Set GOOGLE_GENERATIVE_AI_API_KEY or GROQ_API_KEY.'
  );
}

type FetchResult<T> =
  | { ok: true; data: T }
  | { ok: false; reason: 'backend_down' | 'not_found' | 'error'; message: string };

/** Fetch a JSON resource from the FastAPI backend (server-side only). */
async function fastapiGet<T>(path: string, timeoutMs?: number): Promise<FetchResult<T>> {
  const url = `${FASTAPI_URL}${path}`;
  try {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      // Next.js: opt out of caching for live data
      cache: 'no-store',
      signal: timeoutMs ? AbortSignal.timeout(timeoutMs) : undefined
    });
    if (res.status === 404) {
      return { ok: false, reason: 'not_found', message: `No data found at ${path}` };
    }
    if (!res.ok) {
      return {
        ok: false,
        reason: 'error',
        message: `Backend returned HTTP ${res.status} for ${path}`
      };
    }
    const data = await res.json() as T;
    return { ok: true, data };
  } catch (err) {
    // Connection refused / DNS failure — backend is down
    const msg = err instanceof Error ? err.message : String(err);
    console.error(`[advisor] FastAPI unreachable at ${url}: ${msg}`);
    return {
      ok: false,
      reason: 'backend_down',
      message:
        'The data backend is currently unavailable. Please try again in a moment.'
    };
  }
}

/** POST a JSON body to the FastAPI backend and parse the JSON response (server-side only). */
async function fastapiPost<T>(path: string, body: unknown): Promise<FetchResult<T>> {
  const url = `${FASTAPI_URL}${path}`;
  try {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      cache: 'no-store'
    });
    if (res.status === 404) {
      return { ok: false, reason: 'not_found', message: `No data found at ${path}` };
    }
    if (!res.ok) {
      return {
        ok: false,
        reason: 'error',
        message: `Backend returned HTTP ${res.status} for ${path}`
      };
    }
    const data = await res.json() as T;
    return { ok: true, data };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    console.error(`[advisor] FastAPI unreachable at ${url}: ${msg}`);
    return {
      ok: false,
      reason: 'backend_down',
      message:
        'The data backend is currently unavailable. Please try again in a moment.'
    };
  }
}

type ResolvedPlayer = { player_id: string; player_name: string };

/**
 * Resolve player names to the ids the trade and compare tools take, bridging
 * the name-based inputs the model naturally produces.
 *
 * Uses the season board, as the Start/Sit picker does: it has full names and
 * keeps injured players who are missing from the weekly board. Best value
 * first, so a partial name goes to the most relevant player.
 */
async function resolvePlayers(
  names: string[],
  season: number
): Promise<Array<ResolvedPlayer | null>> {
  const result = await fastapiGet<{ players?: ResolvedPlayer[] }>(
    `/api/tools/ros?season=${season}&limit=1000`
  );
  const key = (n: string) => normalizePlayerName(n).replaceAll(' ', '');
  const pool = ((result.ok && result.data.players) || []).map((p) => ({ p, k: key(p.player_name) }));
  return names.map((name) => {
    const k = key(name);
    if (!k) return null;
    return (pool.find((x) => x.k === k) ?? pool.find((x) => x.k.includes(k)))?.p ?? null;
  });
}

/** Without the real week the model guesses week 1 and quotes stale numbers. */
async function buildWeekPrompt(): Promise<string> {
  const now = await fastapiGet<{ season: number; week: number }>('/api/teams/current-week', 3000);
  if (!now.ok) {
    return '\n\nCurrent season: 2026\nCurrent week: unknown. If a tool needs a week and none is on screen, ask.';
  }
  const { season, week } = now.data;
  return (
    `\n\nCurrent season: ${season}\nCurrent week: ${week}. When a tool needs a week, use it unless the ` +
    'user names a week or one is on screen (see CURRENT FOCUS). If it has no projections yet, say so.'
  );
}

type PlayerIdentity = ResolvedPlayer & { team: string; position: string };

/**
 * Find a player's row on a weekly board, which shortens names ("J.Allen") and
 * leaves out players who are injured or on bye. Returns the row, or a reason
 * that tells those players apart from a name nobody has.
 */
async function findBoardRow<T extends { player_id: string; player_name: string }>(
  rows: T[],
  name: string,
  season: number,
  week: number
): Promise<{ row: T; reason?: undefined } | { row: null; reason: string }> {
  const lower = name.toLowerCase();
  const direct =
    rows.find((r) => r.player_name.toLowerCase() === lower) ??
    rows.find((r) => r.player_name.toLowerCase().includes(lower));
  if (direct) return { row: direct };

  const search = await fastapiGet<PlayerIdentity[]>(
    `/api/players/search?${new URLSearchParams({ q: name, season: String(season) })}`
  );
  if (!search.ok) return { row: null, reason: search.message };
  const who = search.data[0];
  if (!who) return { row: null, reason: `Player "${name}" not found.` };
  const row = rows.find((r) => r.player_id === who.player_id);
  if (row) return { row };
  return {
    row: null,
    reason:
      `${who.player_name} (${who.position}, ${who.team}) has no week ${week} projection. ` +
      'Likely injured, inactive or on bye.'
  };
}

type LeagueDecisionPayload = {
  available: boolean;
  message: string | null;
  basis: {
    key: string;
    season: number;
    week: number | null;
    roster_snapshot: string;
    scoring_hash: string;
    board_file: string | null;
    data_timestamp: string | null;
    source: string;
    decision_rule: string;
    missing_inputs: string[];
    fallback_reason: string | null;
  };
  player: Record<string, unknown> | null;
  bid: { available: boolean; amount: number | null; reason: string };
  capabilities: {
    platform: string;
    capabilities: Array<{ feature: string; status: string; detail: string }>;
  };
};

export async function POST(req: Request) {
  // Premium gate: the advisor UI is behind PremiumGuard, but this route is
  // what actually spends LLM tokens — enforce the same server-side verdict
  // here so direct calls (and cancelled subscriptions) are locked out too.
  // Billing disabled (no Clerk key) → hasAccess is true and behavior is
  // unchanged, matching every other premium surface.
  const subscription = await getSubscriptionStatus();
  if (!subscription.hasAccess) {
    return Response.json(
      { error: 'GX-01 is a premium feature — upgrade at /pricing' },
      { status: 403 }
    );
  }

  const reject = (r: LimitResult & { ok: false }) =>
    Response.json(
      { error: r.error },
      {
        status: r.status,
        headers: r.retryAfter ? { 'Retry-After': String(r.retryAfter) } : undefined
      }
    );

  let body: { messages: UIMessage[]; leagues?: unknown; focus?: unknown };
  try {
    body = (await req.json()) as { messages: UIMessage[]; leagues?: unknown; focus?: unknown };
  } catch {
    return Response.json({ error: 'Invalid request.' }, { status: 400 });
  }
  const tooBig = checkBodySize(body?.messages);
  if (tooBig && !tooBig.ok) return reject(tooBig);
  const rate = checkRateLimit(clientIp(req));
  if (!rate.ok) return reject(rate);

  const messages = body.messages;
  // Connected Sleeper leagues sent by the client (see use-persistent-chat).
  // Sanitized server-side; the first entry is the primary league.
  const leagues = parseAdvisorLeagues(body.leagues);
  // What the user is looking at (selected league, week, player, comparison,
  // and the shared decision result on screen) — see lib/nfl/advisor-focus.
  const focus = parseAdvisorFocus(body.focus, leagues);
  // An explicit-but-unknown leagueId returns null (surfaced as noLeagueMessage)
  // rather than silently substituting the primary league. With no leagueId the
  // league on screen wins over the first connected one.
  const resolveLeague = (leagueId?: string): AdvisorLeague | null => {
    if (leagueId) return leagues.find((l) => l.league_id === leagueId) ?? null;
    if (focus.league_id) return leagues.find((l) => l.league_id === focus.league_id) ?? null;
    return leagues[0] ?? null;
  };
  // The week on screen applies only to the league it was selected in.
  const focusWeekFor = (league: AdvisorLeague): number | null =>
    focus.league_id === league.league_id ? focus.week : null;
  const noLeagueMessage =
    'No Sleeper league is connected. Ask the user to connect their league at /dashboard/leagues, then try again.';

  const model = getModel();
  const weekPrompt = await buildWeekPrompt();

  const result = streamText({
    model,
    system: SYSTEM_PROMPT + weekPrompt + buildLeagueContextPrompt(leagues) + buildFocusPrompt(focus, leagues),
    messages: await convertToModelMessages(messages),
    stopWhen: stepCountIs(MAX_STEPS),
    // The last step must be an answer: ending on a tool call shows a blank reply.
    prepareStep: ({ stepNumber }) =>
      stepNumber === MAX_STEPS - 1 ? { toolChoice: 'none' } : {},
    tools: {
      getPlayerProjection: tool({
        description:
          'Look up the weekly fantasy projection for a specific player. Returns projected points, floor, ceiling, and injury status.',
        inputSchema: z.object({
          playerName: z
            .string()
            .describe('The player full name, e.g. "Patrick Mahomes"'),
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .describe('NFL week number (1–18)'),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format')
        }),
        execute: async ({ playerName, season, week, scoring }) => {
          const params = new URLSearchParams({
            season: String(season),
            week: String(week),
            scoring,
            // Full slate so name-search reaches mid-tier players. Only the
            // matched player is returned to the AI, so the larger response
            // payload doesn't enter the model context.
            limit: '1000'
          });
          type ProjectionPayload = { available?: boolean; is_season_total?: boolean; message?: string | null; latest_available_week?: number | null; projections: Array<{
            player_name: string;
            player_id: string;
            team: string;
            position: string;
            projected_points: number;
            projected_floor: number;
            projected_ceiling: number;
            injury_status: string | null;
          }> };
          const result = await fastapiGet<ProjectionPayload>(`/api/projections?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          const status = projectionToolStatus(result.data, week, season);
          if (status.unavailable) return status.result;
          if (!result.data.projections?.length) {
            return { found: false, message: `No projection data for week ${week} of ${season}.` };
          }

          const { row: match, reason } = await findBoardRow(
            result.data.projections,
            playerName,
            season,
            week
          );
          if (!match) return { found: false, message: reason };

          return {
            found: true,
            player_name: match.player_name,
            team: match.team,
            position: match.position,
            projected_points: match.projected_points,
            projected_floor: match.projected_floor,
            projected_ceiling: match.projected_ceiling,
            injury_status: match.injury_status ?? 'Active',
            scoring_format: scoring,
            season,
            week,
            ...status.extra
          };
        }
      }),

      compareStartSit: tool({
        description:
          'Compare two players head-to-head for a start/sit decision. Returns side-by-side projections for both players.',
        inputSchema: z.object({
          player1: z.string().describe('First player full name'),
          player2: z.string().describe('Second player full name'),
          season: z.number().default(2026),
          week: z.number().min(1).max(18),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
        }),
        execute: async ({ player1, player2, season, week, scoring }) => {
          const params = new URLSearchParams({
            season: String(season),
            week: String(week),
            scoring,
            // Full slate so name-search reaches mid-tier players. Only the
            // matched players are returned to the AI, so the larger response
            // payload doesn't enter the model context.
            limit: '1000'
          });
          type ComparePayload = { available?: boolean; is_season_total?: boolean; message?: string | null; latest_available_week?: number | null; projections: Array<{
            player_id: string;
            player_name: string;
            team: string;
            position: string;
            projected_points: number;
            projected_floor: number;
            projected_ceiling: number;
            injury_status: string | null;
          }> };
          const result = await fastapiGet<ComparePayload>(`/api/projections?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          const status = projectionToolStatus(result.data, week, season);
          if (status.unavailable) return status.result;
          if (!result.data.projections?.length) {
            return { found: false, message: `No projection data for week ${week} of ${season}.` };
          }

          const [{ row: p1, reason: reason1 }, { row: p2, reason: reason2 }] = await Promise.all(
            [player1, player2].map((n) => findBoardRow(result.data.projections, n, season, week))
          );

          return {
            found: true,
            scoring_format: scoring,
            season,
            week,
            ...status.extra,
            player1: p1
              ? {
                  name: p1.player_name,
                  team: p1.team,
                  position: p1.position,
                  projected_points: p1.projected_points,
                  floor: p1.projected_floor,
                  ceiling: p1.projected_ceiling,
                  injury_status: p1.injury_status ?? 'Active'
                }
              : { name: player1, error: reason1 },
            player2: p2
              ? {
                  name: p2.player_name,
                  team: p2.team,
                  position: p2.position,
                  projected_points: p2.projected_points,
                  floor: p2.projected_floor,
                  ceiling: p2.projected_ceiling,
                  injury_status: p2.injury_status ?? 'Active'
                }
              : { name: player2, error: reason2 }
          };
        }
      }),

      searchPlayers: tool({
        description:
          'Search for NFL players by name fragment. Useful when unsure of exact spelling or to discover player IDs.',
        inputSchema: z.object({
          query: z.string().describe('Name fragment to search, e.g. "mahom"'),
          season: z.number().optional().describe('Optional season filter'),
          week: z.number().optional().describe('Optional week filter')
        }),
        execute: async ({ query, season, week }) => {
          const params = new URLSearchParams({ q: query });
          if (season) params.set('season', String(season));
          if (week) params.set('week', String(week));
          type SearchPayload = Array<{
            player_id: string;
            player_name: string;
            team: string;
            position: string;
          }>;
          const result = await fastapiGet<SearchPayload>(`/api/players/search?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.length) {
            return { found: false, message: `No players matched "${query}".` };
          }
          return { found: true, players: result.data.slice(0, 10) };
        }
      }),

      getNewsFeed: tool({
        description:
          'Fetch the latest NFL news, injury updates, and player reports. Returns items from all sources (RSS, Sleeper, Reddit). Use getPlayerProjection instead if you need fantasy point projections.',
        inputSchema: z.object({
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .optional()
            .describe('Optional week filter; omit for all weeks'),
          limit: z
            .number()
            .default(10)
            .describe('Maximum number of news items to return')
        }),
        execute: async ({ season, week, limit }) => {
          const params = new URLSearchParams({
            season: String(season),
            limit: String(limit)
          });
          if (week !== undefined) params.set('week', String(week));

          type NewsPayload = Array<{
            doc_id: string | null;
            title: string | null;
            source: string;
            url: string | null;
            published_at: string | null;
            sentiment: number | null;
            category: string | null;
            player_id: string | null;
            player_name: string | null;
            team: string | null;
            body_snippet: string | null;
            is_ruled_out: boolean;
            is_inactive: boolean;
            is_questionable: boolean;
            is_suspended: boolean;
            is_returning: boolean;
          }>;
          const result = await fastapiGet<NewsPayload>(`/api/news/feed?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.length) {
            return { found: false, message: 'No news items available.' };
          }
          return { found: true, items: result.data };
        }
      }),

      getPositionRankings: tool({
        description:
          'Get the top players at a specific position, ranked by projected fantasy points. ' +
          'Use for questions like "Who are the top 10 RBs?" or "Best QBs this week?". ' +
          'The `week` parameter is optional — if you omit it, the backend will ' +
          'auto-resolve the latest available week from the Gold layer, so you do ' +
          'NOT need to guess. Only supply `week` when the user explicitly names one ' +
          '(e.g. "top RBs in week 5"). Response includes `data_as_of` you can cite.',
        inputSchema: z.object({
          position: z
            .enum(['QB', 'RB', 'WR', 'TE', 'K'])
            .describe('Position to rank'),
          limit: z
            .number()
            .min(1)
            .max(50)
            .default(10)
            .describe('Number of players to return'),
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .optional()
            .describe(
              'Optional NFL week (1-18). Omit to let the backend pick the ' +
                'latest available week from the Gold layer.'
            ),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format')
        }),
        execute: async ({ position, limit, season, week, scoring }) => {
          // Auto-resolve default week from Gold layer when the model didn't
          // supply one. Falls back to week=1 only if the helper itself fails.
          let resolvedWeek: number;
          let resolvedWeekAuto: boolean;
          let resolvedDataAsOf: string | null = null;
          if (week === undefined || week === null) {
            const latest = await resolveDefaultWeek(season);
            if (latest && latest.week !== null) {
              resolvedWeek = latest.week;
              resolvedDataAsOf = latest.data_as_of;
              resolvedWeekAuto = true;
            } else {
              // No data available yet for this season — return structured
              // "not yet" so the advisor never hallucinates rankings.
              return {
                found: false,
                message:
                  `No projection data available yet for season ${season}. ` +
                  'Check back after the weekly pipeline runs on Tuesday.',
                resolved_week: null,
                resolved_week_auto: false,
                data_as_of: null
              };
            }
          } else {
            resolvedWeek = week;
            resolvedWeekAuto = false;
          }

          const params = new URLSearchParams({
            season: String(season),
            week: String(resolvedWeek),
            scoring,
            position,
            limit: String(limit)
          });
          type RankingsPayload = {
            projections: Array<{
              player_name: string;
              player_id: string;
              team: string;
              position: string;
              projected_points: number;
              projected_floor: number;
              projected_ceiling: number;
              injury_status: string | null;
            }>;
            meta?: {
              season: number;
              week: number;
              data_as_of: string | null;
              source_path: string | null;
            };
            available?: boolean;
            is_season_total?: boolean;
            message?: string | null;
            latest_available_week?: number | null;
          };
          const result = await fastapiGet<RankingsPayload>(`/api/projections?${params}`);

          if (!result.ok) {
            return {
              found: false,
              message: result.message,
              resolved_week: resolvedWeek,
              resolved_week_auto: resolvedWeekAuto,
              data_as_of: resolvedDataAsOf
            };
          }

          // Prefer the backend's authoritative meta.data_as_of over the value
          // we got from latest-week (they should agree but meta is closer to
          // the actual read).
          const dataAsOf = result.data.meta?.data_as_of ?? resolvedDataAsOf;

          const status = projectionToolStatus(result.data, resolvedWeek, season);
          if (status.unavailable) {
            return {
              ...status.result,
              resolved_week: resolvedWeek,
              resolved_week_auto: resolvedWeekAuto,
              data_as_of: dataAsOf
            };
          }

          if (!result.data.projections?.length) {
            return {
              found: false,
              message:
                `No projection data available yet for season ${season}, ` +
                `week ${resolvedWeek}. Check back after the weekly pipeline ` +
                'runs on Tuesday.',
              resolved_week: resolvedWeek,
              resolved_week_auto: resolvedWeekAuto,
              data_as_of: dataAsOf
            };
          }

          const ranked = result.data.projections
            .sort((a, b) => b.projected_points - a.projected_points)
            .slice(0, limit)
            .map((p, i) => ({
              rank: i + 1,
              player_name: p.player_name,
              team: p.team,
              projected_points: p.projected_points,
              projected_floor: p.projected_floor,
              projected_ceiling: p.projected_ceiling,
              injury_status: p.injury_status ?? 'Active'
            }));

          return {
            found: true,
            position,
            scoring_format: scoring,
            season,
            week: resolvedWeek,
            resolved_week: resolvedWeek,
            resolved_week_auto: resolvedWeekAuto,
            data_as_of: dataAsOf,
            ...status.extra,
            rankings: ranked
          };
        }
      }),

      getGamePredictions: tool({
        description:
          'Get game predictions with spreads, totals, and confidence tiers. Use for questions like "What games have the biggest edges?" or "Who wins Chiefs vs Bills?".',
        inputSchema: z.object({
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .describe('NFL week number (1-18)')
        }),
        execute: async ({ season, week }) => {
          const params = new URLSearchParams({
            season: String(season),
            week: String(week)
          });
          type PredictionPayload = { predictions: Array<{
            game_id: string;
            home_team: string;
            away_team: string;
            predicted_spread: number;
            predicted_total: number;
            vegas_spread: number;
            vegas_total: number;
            edge_spread: number;
            edge_total: number;
            confidence_tier: string;
            ats_pick: string;
          }> };
          const result = await fastapiGet<PredictionPayload>(`/api/predictions?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.predictions?.length) {
            return { found: false, message: `No predictions for week ${week} of ${season}.` };
          }

          return {
            found: true,
            season,
            week,
            predictions: result.data.predictions.map((g) => ({
              matchup: `${g.away_team} @ ${g.home_team}`,
              predicted_spread: g.predicted_spread,
              predicted_total: g.predicted_total,
              vegas_spread: g.vegas_spread,
              vegas_total: g.vegas_total,
              edge_spread: g.edge_spread,
              edge_total: g.edge_total,
              confidence_tier: g.confidence_tier,
              ats_pick: g.ats_pick,
              // No O/U pick is handed to the advisor: the game-totals betting
              // surface was killed by .planning/TOTALS_VERDICT.md
              // (2026-06-10). predicted_total / vegas_total / edge_total stay
              // as market-tracking context so the assistant can discuss the
              // number without recommending a side.
              ou_recommendation:
                'none — the over/under betting surface is retired; our total is market tracking only, do not recommend a side'
            }))
          };
        }
      }),

      getTeamRoster: tool({
        description:
          'Get a team roster/lineup with projected fantasy points. Use for questions like "Show me the Chiefs roster" or "Who is starting for the Packers?".',
        inputSchema: z.object({
          team: z
            .string()
            .describe('NFL team abbreviation, e.g. "KC", "GB", "SF"'),
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .default(1)
            .describe('NFL week number (1-18)'),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format')
        }),
        execute: async ({ team, season, week, scoring }) => {
          const params = new URLSearchParams({
            season: String(season),
            week: String(week),
            scoring,
            team: team.toUpperCase()
          });
          type LineupPayload = { lineup: Array<{
            player_name: string;
            player_id: string;
            team: string;
            position: string;
            projected_points: number;
            projected_floor: number;
            projected_ceiling: number;
            injury_status: string | null;
            is_starter: boolean;
          }> };
          const result = await fastapiGet<LineupPayload>(`/api/lineups?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.lineup?.length) {
            return { found: false, message: `No lineup data for ${team.toUpperCase()} in week ${week} of ${season}.` };
          }

          const roster = result.data.lineup.map((p) => ({
            player_name: p.player_name,
            position: p.position,
            projected_points: p.projected_points,
            projected_floor: p.projected_floor,
            projected_ceiling: p.projected_ceiling,
            injury_status: p.injury_status ?? 'Active',
            is_starter: p.is_starter
          }));

          return {
            found: true,
            team: team.toUpperCase(),
            season,
            week,
            scoring_format: scoring,
            roster
          };
        }
      }),

      getTeamSentiment: tool({
        description:
          'Get team-level sentiment and outlook scores. Use for questions like "What is the outlook for the Jets?" or "Which teams are trending up?".',
        inputSchema: z.object({
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .describe('NFL week number (1-18)')
        }),
        execute: async ({ season, week }) => {
          const params = new URLSearchParams({
            season: String(season),
            week: String(week)
          });
          type TeamSentimentPayload = Array<{
            team: string;
            sentiment_score: number;
            article_count: number;
            bullish_count: number;
            bearish_count: number;
          }>;
          const result = await fastapiGet<TeamSentimentPayload>(`/api/news/team-sentiment?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.length) {
            return { found: false, message: 'No team sentiment data available.' };
          }

          const teams = result.data
            .sort((a, b) => b.sentiment_score - a.sentiment_score)
            .map((t) => ({
              team: t.team,
              sentiment_score: t.sentiment_score,
              article_count: t.article_count,
              bullish_count: t.bullish_count,
              bearish_count: t.bearish_count
            }));

          return { found: true, season, teams };
        }
      }),

      getPlayerNews: tool({
        description:
          'Get recent news and injury updates for a specific player. Use for questions like "Any news on Tyreek Hill?" or "Is Pacheco healthy?". Filters the news feed by player name.',
        inputSchema: z.object({
          playerName: z
            .string()
            .describe('Player name to search for news about'),
          season: z.number().default(2026).describe('NFL season year'),
          limit: z
            .number()
            .default(5)
            .describe('Maximum number of news items')
        }),
        execute: async ({ playerName, season, limit }) => {
          const params = new URLSearchParams({
            season: String(season),
            limit: String(Math.max(limit * 5, 25))
          });
          type NewsPayload = Array<{
            title: string | null;
            source: string;
            url: string | null;
            published_at: string | null;
            sentiment: number | null;
            category: string | null;
            player_name: string | null;
            team: string | null;
            body_snippet: string | null;
            is_ruled_out: boolean;
            is_inactive: boolean;
            is_questionable: boolean;
          }>;
          const result = await fastapiGet<NewsPayload>(`/api/news/feed?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }

          const name = playerName.toLowerCase();
          const playerItems = result.data.filter((item) => {
            const itemName = (item.player_name ?? '').toLowerCase();
            const itemTitle = (item.title ?? '').toLowerCase();
            const itemBody = (item.body_snippet ?? '').toLowerCase();
            return (
              itemName.includes(name) ||
              itemTitle.includes(name) ||
              itemBody.includes(name)
            );
          }).slice(0, limit);

          if (!playerItems.length) {
            return {
              found: false,
              message: `No recent news found for "${playerName}".`
            };
          }

          return {
            found: true,
            player_name: playerName,
            items: playerItems.map((item) => ({
              title: item.title,
              source: item.source,
              published_at: item.published_at,
              sentiment: item.sentiment,
              category: item.category,
              team: item.team,
              snippet: item.body_snippet,
              is_ruled_out: item.is_ruled_out,
              is_questionable: item.is_questionable
            }))
          };
        }
      }),

      getDraftBoard: tool({
        description:
          'Get the draft board with ADP, VORP, and value tiers. Use for questions like "What is the best value pick?" or "Who should I draft at pick 5?".',
        inputSchema: z.object({
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format'),
          limit: z
            .number()
            .min(1)
            .max(200)
            .default(50)
            .describe('Number of players to return')
        }),
        execute: async ({ scoring, limit }) => {
          const params = new URLSearchParams({ scoring });
          type DraftPayload = { board: Array<{
            player_name: string;
            player_id: string;
            team: string;
            position: string;
            adp: number;
            projected_points: number;
            vorp: number;
            value_tier: string;
            bye_week: number | null;
          }> };
          const result = await fastapiGet<DraftPayload>(`/api/draft/board?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.board?.length) {
            return { found: false, message: 'No draft board data available.' };
          }

          const board = result.data.board.slice(0, limit).map((p, i) => ({
            overall_rank: i + 1,
            player_name: p.player_name,
            team: p.team,
            position: p.position,
            adp: p.adp,
            projected_points: p.projected_points,
            vorp: p.vorp,
            value_tier: p.value_tier,
            bye_week: p.bye_week
          }));

          return {
            found: true,
            scoring_format: scoring,
            board
          };
        }
      }),

      compareExternalRankings: tool({
        description:
          'Compare our fantasy rankings against external sources (Sleeper ADP, FantasyPros ECR, ESPN). Shows where we agree and disagree with the industry consensus. Great for finding contrarian picks or validating our projections.',
        inputSchema: z.object({
          source: z
            .enum(['sleeper', 'fantasypros', 'espn'])
            .default('sleeper')
            .describe('External ranking source to compare against'),
          position: z
            .enum(['ALL', 'QB', 'RB', 'WR', 'TE'])
            .default('ALL')
            .describe('Filter by position'),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr'),
          limit: z.number().default(20).describe('Number of players to compare')
        }),
        execute: async ({ source, position, scoring, limit }) => {
          const params = new URLSearchParams({
            source,
            scoring,
            limit: String(limit)
          });
          if (position !== 'ALL') params.set('position', position);

          type ComparePayload = {
            source: string;
            scoring: string;
            position_filter: string;
            players: Array<{
              player_name: string;
              position: string;
              team: string;
              external_rank: number;
              our_rank: number | null;
              rank_diff: number | null;
              our_projected_points: number | null;
            }>;
          };
          const result = await fastapiGet<ComparePayload>(
            `/api/rankings/compare?${params}`
          );

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          return {
            found: true,
            source: result.data.source,
            scoring: result.data.scoring,
            position: result.data.position_filter,
            players: result.data.players,
            biggest_disagreements: result.data.players
              .filter((p) => p.rank_diff !== null)
              .sort((a, b) => Math.abs(b.rank_diff!) - Math.abs(a.rank_diff!))
              .slice(0, 5)
          };
        }
      }),

      // Phase 83 TOOL-01: 4-source projection comparison for a single player.
      getProjectionComparison: tool({
        description:
          'Compare our fantasy projection for a player against external sources (ESPN, Sleeper, Yahoo via FantasyPros consensus). Returns each source\'s projected points plus delta_vs_ours (positive means externals are higher on the player than we are). Use this when the user asks things like "what does ESPN say about X", "compare projections for X", "is Sleeper higher on X than you", or wants to validate our number against the industry consensus for one player.',
        inputSchema: z.object({
          player_name: z
            .string()
            .describe('The player full name, e.g. "Justin Jefferson"'),
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .optional()
            .describe(
              'Optional NFL week (1-18). Omit to let the backend pick the ' +
                'latest available week from the Gold layer.'
            ),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format')
        }),
        execute: async ({ player_name, season, week, scoring }) => {
          // Auto-resolve default week from Gold layer when the model didn't
          // supply one, same as getPositionRankings.
          let resolvedWeek: number;
          let resolvedWeekAuto: boolean;
          if (week === undefined || week === null) {
            const latest = await resolveDefaultWeek(season);
            if (latest && latest.week !== null) {
              resolvedWeek = latest.week;
              resolvedWeekAuto = true;
            } else {
              return {
                found: false,
                message:
                  `No projection data available yet for season ${season}. ` +
                  'Check back after the weekly pipeline runs on Tuesday.'
              };
            }
          } else {
            resolvedWeek = week;
            resolvedWeekAuto = false;
          }

          const params = new URLSearchParams({
            season: String(season),
            week: String(resolvedWeek),
            scoring,
            // Full slate so name-search reaches mid-tier players. Only the
            // matched player's row is returned to the AI.
            limit: '1000'
          });
          type ComparisonPayload = {
            rows: Array<{
              player_id: string;
              player_name: string;
              position: string | null;
              team: string | null;
              ours: number | null;
              espn: number | null;
              sleeper: number | null;
              yahoo: number | null;
              delta_vs_ours: number | null;
            }>;
            source_labels: Record<string, string>;
          };
          const result = await fastapiGet<ComparisonPayload>(
            `/api/projections/comparison?${params}`
          );

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.rows?.length) {
            return {
              found: false,
              message: `No external-projection comparison data for week ${resolvedWeek} of ${season} yet.`
            };
          }

          const { row: match, reason } = await findBoardRow(
            // One player can have two rows, only one with the external numbers.
            [...result.data.rows].sort(
              (a, b) => Number(b.delta_vs_ours != null) - Number(a.delta_vs_ours != null)
            ),
            player_name,
            season,
            resolvedWeek
          );
          if (!match) return { found: false, message: reason };

          return {
            found: true,
            player_name: match.player_name,
            team: match.team,
            position: match.position,
            season,
            week: resolvedWeek,
            resolved_week_auto: resolvedWeekAuto,
            scoring_format: scoring,
            ours: match.ours,
            espn: match.espn,
            sleeper: match.sleeper,
            yahoo: match.yahoo,
            delta_vs_ours: match.delta_vs_ours,
            source_labels: result.data.source_labels
          };
        }
      }),

      // Phase 83 TOOL-02: per-position defensive matchup quality for a team-week.
      getMatchupAdvantages: tool({
        description:
          'Get a team\'s defensive matchup quality — fantasy points allowed to QB/RB/WR/TE, positional ranks (1 = toughest matchup, 32 = easiest), and an overall defensive SOS rating. Use for questions like "how good is the Ravens defense", "which positions does KC give up points to", or "is this a good matchup for my RB this week".',
        inputSchema: z.object({
          team: z
            .string()
            .describe('NFL team abbreviation, e.g. "KC", "GB", "SF"'),
          week: z
            .number()
            .min(1)
            .max(18)
            .describe('NFL week number (1-18)'),
          season: z.number().default(2026).describe('NFL season year')
        }),
        execute: async ({ team, week, season }) => {
          const teamCode = team.trim().toUpperCase();
          if (!(teamCode in TEAM_FULL_NAMES)) {
            return {
              found: false,
              message: `"${team}" is not a recognized NFL team abbreviation (e.g. KC, GB, SF).`
            };
          }

          const params = new URLSearchParams({
            season: String(season),
            week: String(week)
          });
          type DefenseMetricsPayload = {
            team: string;
            season: number;
            requested_week: number;
            source_week: number;
            fallback: boolean;
            overall_def_rating: number;
            def_sos_rank: number | null;
            positional: Array<{
              position: 'QB' | 'RB' | 'WR' | 'TE';
              avg_pts_allowed: number | null;
              rank: number | null;
              rating: number;
            }>;
          };
          const result = await fastapiGet<DefenseMetricsPayload>(
            `/api/teams/${encodeURIComponent(teamCode)}/defense-metrics?${params}`
          );

          if (!result.ok) {
            return { found: false, message: result.message };
          }

          const easiestMatchup = [...result.data.positional]
            .filter((p) => p.rank !== null)
            .sort((a, b) => (b.rank ?? 0) - (a.rank ?? 0))[0];

          return {
            found: true,
            team: result.data.team,
            team_name: getTeamFullName(result.data.team),
            season: result.data.season,
            week: result.data.requested_week,
            source_week: result.data.source_week,
            used_fallback_week: result.data.fallback,
            overall_def_rating: result.data.overall_def_rating,
            def_sos_rank: result.data.def_sos_rank,
            by_position: result.data.positional.map((p) => ({
              position: p.position,
              avg_pts_allowed: p.avg_pts_allowed,
              rank: p.rank,
              rating: p.rating
            })),
            best_position_to_target: easiestMatchup?.position ?? null
          };
        }
      }),

      getSentimentSummary: tool({
        description:
          'Get overall sentiment summary including most bullish and bearish players, source stats, and trend data. Use for questions like "What is the overall sentiment?" or "Who are the most hyped players?".',
        inputSchema: z.object({
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .describe('NFL week number (1-18)')
        }),
        execute: async ({ season, week }) => {
          const params = new URLSearchParams({
            season: String(season),
            week: String(week)
          });
          type SummaryPayload = {
            total_articles: number;
            sources: Array<{ source: string; count: number }>;
            bullish_players: Array<{ player_name: string; team: string; sentiment_score: number }>;
            bearish_players: Array<{ player_name: string; team: string; sentiment_score: number }>;
            average_sentiment: number;
          };
          const result = await fastapiGet<SummaryPayload>(`/api/news/summary?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }

          return {
            found: true,
            season,
            total_articles: result.data.total_articles,
            sources: result.data.sources,
            average_sentiment: result.data.average_sentiment,
            bullish_players: result.data.bullish_players,
            bearish_players: result.data.bearish_players
          };
        }
      }),
      // Phase 74 SLEEP-03: User-roster context for personalized advice.
      getMyRoster: tool({
        description:
          "Fetch the user's own Sleeper roster (current starters + bench) from their connected league. Use when the user asks 'who should I start', 'check my lineup', or anything about 'my team' — call this FIRST so the answer is grounded in their actual lineup. Defaults to the primary connected league; only pass leagueId to target a different connected league.",
        inputSchema: z.object({
          leagueId: z
            .string()
            .optional()
            .describe(
              'Sleeper league_id — omit to use the primary connected league'
            )
        }),
        execute: async ({ leagueId }) => {
          const league = resolveLeague(leagueId);
          if (!league) {
            return { found: false, message: noLeagueMessage };
          }
          type RosterPlayer = {
            player_id: string;
            player_name: string | null;
            position: string | null;
            team: string | null;
          };
          type RosterPayload = Array<{
            roster_id: number;
            league_id: string;
            owner_user_id: string | null;
            is_user_roster: boolean;
            starters: RosterPlayer[];
            bench: RosterPlayer[];
          }>;
          const params = new URLSearchParams({ user_id: league.user_id });
          const result = await fastapiGet<RosterPayload>(
            `/api/sleeper/rosters/${encodeURIComponent(league.league_id)}?${params}`
          );
          if (!result.ok) {
            return { found: false, message: result.message };
          }
          const userRoster = result.data.find((r) => r.is_user_roster);
          if (!userRoster) {
            return {
              found: false,
              message:
                "Could not find your roster in this league. Make sure you've connected the right Sleeper account."
            };
          }
          return {
            found: true,
            league_id: league.league_id,
            league_name: league.league_name,
            scoring_format: league.scoring_format_label,
            roster_id: userRoster.roster_id,
            starters: userRoster.starters.map((p) => ({
              player_id: p.player_id,
              name: p.player_name,
              position: p.position,
              team: p.team
            })),
            bench: userRoster.bench.map((p) => ({
              player_id: p.player_id,
              name: p.player_name,
              position: p.position,
              team: p.team
            })),
            starter_count: userRoster.starters.length,
            bench_count: userRoster.bench.length
          };
        }
      }),

      getMyLineup: tool({
        description:
          "Compute the user's OPTIMAL lineup for their connected league: best starter for every slot (including FLEX/SFLEX), bench ranked by value, and the weakest droppable players. Projections are re-scored under the league's exact scoring settings. Use for 'is my lineup right', 'who should I bench', or 'who can I drop' questions.",
        inputSchema: z.object({
          leagueId: z
            .string()
            .optional()
            .describe(
              'Sleeper league_id — omit to use the primary connected league'
            )
        }),
        execute: async ({ leagueId }) => {
          const league = resolveLeague(leagueId);
          if (!league) {
            return { found: false, message: noLeagueMessage };
          }
          type ReportPayload = {
            roster_size: number;
            roster_format: string;
            starters: Array<{
              slot: string;
              player_name: string | null;
              position: string | null;
              team: string | null;
              projected_season_points: number | null;
            }>;
            bench: Array<{
              player_name: string | null;
              position: string | null;
              team: string | null;
              projected_season_points: number | null;
              vorp: number | null;
            }>;
            drop_candidates: Array<Record<string, unknown>>;
          };
          const params = new URLSearchParams({ user_id: league.user_id });
          if (league.season) params.set('season', league.season);
          const result = await fastapiGet<ReportPayload>(
            `/api/league/${encodeURIComponent(league.league_id)}/roster-report?${params}`
          );
          if (!result.ok) {
            return { found: false, message: result.message };
          }
          return {
            found: true,
            league_id: league.league_id,
            league_name: league.league_name,
            scoring_format: league.scoring_format_label,
            roster_format: result.data.roster_format,
            optimal_starters: result.data.starters,
            bench: result.data.bench,
            drop_candidates: result.data.drop_candidates,
            note: 'projected_season_points are season totals re-scored under this league’s scoring settings.'
          };
        }
      }),

      getMyWaiverTargets: tool({
        description:
          "Get the best available free agents in the user's connected league under the league's exact scoring. Default horizon='week': THIS WEEK's pick-ups ranked by league-scored weekly projection (projected_points) for the returned week — the same list as the site's My Week. horizon='season' is season-long research ranked by projected_season_points; use it only when the user asks about rest-of-season or dynasty value, and say it is a season ranking. Each target notes which current starter they would upgrade over, or 'depth' otherwise. These players are confirmed unrostered in their league. If the result has available=false, tell the user the weekly list is unavailable and why — do not substitute season or generic rankings as a this-week answer.",
        inputSchema: z.object({
          leagueId: z
            .string()
            .optional()
            .describe(
              'Sleeper league_id — omit to use the primary connected league'
            ),
          position: z
            .enum(['QB', 'RB', 'WR', 'TE'])
            .optional()
            .describe(
              'Filter targets to one position (applied server-side before the top-20 cut)'
            ),
          horizon: z
            .enum(['week', 'season'])
            .default('week')
            .describe(
              "'week' for who to pick up this week (default); 'season' for season-long research"
            )
        }),
        execute: async ({ leagueId, position, horizon }) => {
          const league = resolveLeague(leagueId);
          if (!league) {
            return { found: false, message: noLeagueMessage };
          }
          type WaiversPayload = {
            horizon: 'week' | 'season';
            mode: 'weekly' | 'season' | 'unavailable';
            season: number | null;
            week: number | null;
            position: string | null;
            message: string | null;
            unavailable_reason: string | null;
            retryable: boolean;
            targets: Array<{
              player_name: string | null;
              position: string | null;
              team: string | null;
              projected_points: number | null;
              projected_season_points: number | null;
              injury_status: string | null;
              is_bye_week: boolean;
              is_out: boolean;
              upgrades_over: string | null;
              upgrade_slot: string | null;
            }>;
          };
          const params = new URLSearchParams({
            user_id: league.user_id,
            horizon
          });
          if (league.season) params.set('season', league.season);
          if (position) params.set('position', position);
          const focusWeek = focusWeekFor(league);
          if (horizon === 'week' && focusWeek) params.set('week', String(focusWeek));
          const result = await fastapiGet<WaiversPayload>(
            `/api/league/${encodeURIComponent(league.league_id)}/waivers?${params}`
          );
          if (!result.ok) {
            return { found: false, message: result.message };
          }
          const data = result.data;
          const base = {
            found: true,
            league_id: league.league_id,
            league_name: league.league_name,
            scoring_format: league.scoring_format_label,
            horizon: data.horizon,
            season: data.season,
            week: data.week,
            position: data.position
          };
          if (data.mode === 'unavailable') {
            return {
              ...base,
              available: false,
              reason: data.unavailable_reason,
              retryable: data.retryable,
              message: data.message,
              targets: [],
              target_count: 0
            };
          }
          const weekly = data.horizon === 'week';
          const targets = data.targets.map((t) => ({
            player_name: t.player_name,
            position: t.position,
            team: t.team,
            ...(weekly
              ? {
                  projected_points: t.projected_points,
                  injury_status: t.injury_status,
                  is_bye_week: t.is_bye_week,
                  is_out: t.is_out
                }
              : { projected_season_points: t.projected_season_points }),
            upgrades_over: t.upgrades_over,
            upgrade_slot: t.upgrade_slot
          }));
          return {
            ...base,
            available: true,
            targets,
            target_count: targets.length,
            note: weekly
              ? `projected_points are league-scored projections for week ${data.week} of ${data.season} only.`
              : 'projected_season_points are season-long totals (research, not a this-week answer).'
          };
        }
      }),

      getMyDecision: tool({
        description:
          "The shared weekly decision result for the user's league — the same result My Week and Waiver Targets show. Use for 'would he start for me?' (pass player), 'why did this change?' and 'what would I bid?'. Returns the result's provenance (board, publication time, missing inputs, fallback), a start/sit verdict for the player, bid guidance (available=false when no calibrated bid exists — then say so, never invent an amount), the platform's unsupported features, and changes_since_viewed (what differs from the result the user saw on screen). Defaults to the league and week on screen.",
        inputSchema: z.object({
          leagueId: z
            .string()
            .optional()
            .describe('Sleeper league_id — omit to use the league on screen'),
          player: z
            .string()
            .max(80)
            .optional()
            .describe('Player name for a start/sit verdict'),
          week: z
            .number()
            .int()
            .min(1)
            .max(18)
            .optional()
            .describe('NFL week — omit for the week on screen (or the current week)')
        }),
        execute: async ({ leagueId, player, week }) => {
          const league = resolveLeague(leagueId);
          if (!league) {
            return { found: false, message: noLeagueMessage };
          }
          const params = new URLSearchParams({ user_id: league.user_id });
          if (league.season) params.set('season', league.season);
          const useWeek = week ?? focusWeekFor(league);
          if (useWeek) params.set('week', String(useWeek));
          const who = player ?? focus.player ?? undefined;
          if (who) params.set('player', who);
          const result = await fastapiGet<LeagueDecisionPayload>(
            `/api/league/${encodeURIComponent(league.league_id)}/decision?${params}`
          );
          if (!result.ok) {
            return { found: false, message: result.message };
          }
          const d = result.data;
          const viewed = focus.league_id === league.league_id ? focus.viewed : null;
          return {
            found: true,
            league_id: league.league_id,
            league_name: league.league_name,
            scoring_format: league.scoring_format_label,
            available: d.available,
            message: d.message,
            week: d.basis.week,
            season: d.basis.season,
            basis: d.basis,
            player: d.player,
            bid: d.bid,
            unsupported_features: d.capabilities.capabilities
              .filter((c) => c.status !== 'supported')
              .map((c) => ({ feature: c.feature, status: c.status, detail: c.detail })),
            comparison: focus.comparison.length > 1 ? focus.comparison : null,
            changes_since_viewed: viewed ? describeBasisChanges(viewed, d.basis) : null,
            note: viewed
              ? 'changes_since_viewed compares this result with the one on the user’s screen; per-player differences between the two are not stored.'
              : 'No on-screen result to compare with; explain this result from its basis and the player verdict.'
          };
        }
      }),

      // Manager-tools wiring: rest-of-season value, trade fairness, matchup-aware
      // start/sit, and league-wide defense-vs-position grid.
      evaluateTrade: tool({
        description:
          'Evaluate a proposed fantasy trade using rest-of-season value. Give the players on each side by name — returns each side\'s rest-of-season points, the point delta, a fairness percentage, and a plain-language verdict. Use for questions like "should I trade X for Y" or "is this trade fair".',
        inputSchema: z.object({
          give: z
            .array(z.string())
            .min(1)
            .describe('Full names of the player(s) you would give away'),
          receive: z
            .array(z.string())
            .min(1)
            .describe('Full names of the player(s) you would receive'),
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .optional()
            .describe(
              'Optional NFL week (1-18) to value from. Omit to let the backend use the current week.'
            ),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format')
        }),
        execute: async ({ give, receive, season, week, scoring }) => {
          const giveMatches = await resolvePlayers(give, season);
          const receiveMatches = await resolvePlayers(receive, season);
          const unresolved = [
            ...give.filter((_, i) => !giveMatches[i]),
            ...receive.filter((_, i) => !receiveMatches[i])
          ];
          if (unresolved.length) {
            return {
              found: false,
              message: `Could not find player(s): ${unresolved.join(', ')}`
            };
          }

          const body: Record<string, unknown> = {
            side_a: giveMatches.map((m) => m!.player_id),
            side_b: receiveMatches.map((m) => m!.player_id),
            season,
            scoring
          };
          if (week !== undefined) body.week = week;

          type TradeSide = {
            players: Array<{
              player_id: string;
              player_name: string;
              team: string | null;
              position: string;
              ros_points: number;
              projected_season_points: number;
              vorp: number | null;
              position_rank: number | null;
            }>;
            total_ros_points: number;
            unmatched_player_ids: string[];
          };
          type TradePayload = {
            from_week: number;
            side_a: TradeSide;
            side_b: TradeSide;
            delta_ros_points: number;
            verdict: string;
            fairness_pct: number;
          };
          const result = await fastapiPost<TradePayload>('/api/tools/trade', body);

          if (!result.ok) {
            return { found: false, message: result.message };
          }

          return {
            found: true,
            season,
            from_week: result.data.from_week,
            scoring_format: scoring,
            give: result.data.side_a,
            receive: result.data.side_b,
            delta_ros_points: result.data.delta_ros_points,
            fairness_pct: result.data.fairness_pct,
            verdict: result.data.verdict
          };
        }
      }),

      getRosRankings: tool({
        description:
          'Get rest-of-season (not just this week) player value rankings, including VORP and position rank. Use for questions like "who has the best ROS value at RB" or "rank WRs for the rest of the season" — prefer this over getPositionRankings for trade and long-term value questions since that tool is single-week only.',
        inputSchema: z.object({
          position: z
            .enum(['QB', 'RB', 'WR', 'TE', 'K'])
            .optional()
            .describe('Optional position filter'),
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .optional()
            .describe(
              'Optional from-week (1-18) to value from. Omit to let the backend use the current week.'
            ),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format'),
          limit: z
            .number()
            .min(1)
            .max(200)
            .default(25)
            .describe('Number of players to return')
        }),
        execute: async ({ position, season, week, scoring, limit }) => {
          const params = new URLSearchParams({
            season: String(season),
            scoring,
            limit: String(limit)
          });
          if (week !== undefined) params.set('week', String(week));
          if (position) params.set('position', position);

          type RosPayload = {
            from_week: number;
            weeks_remaining: number;
            players: Array<{
              player_id: string;
              player_name: string;
              team: string | null;
              position: string;
              ros_points: number;
              projected_season_points: number;
              vorp: number | null;
              position_rank: number | null;
            }>;
          };
          const result = await fastapiGet<RosPayload>(`/api/tools/ros?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.players?.length) {
            return {
              found: false,
              message: `No rest-of-season rankings available for season ${season}.`
            };
          }

          return {
            found: true,
            season,
            from_week: result.data.from_week,
            weeks_remaining: result.data.weeks_remaining,
            scoring_format: scoring,
            rankings: result.data.players
          };
        }
      }),

      // Named recommendStartSit (not compareStartSit) — the existing
      // compareStartSit tool's output shape is rendered by a dedicated
      // CompareCard in the advisor UI; reusing its name with this richer
      // payload (opponent rank, ros_points, recommended flag) would silently
      // break that card.
      recommendStartSit: tool({
        description:
          'Get a start/sit recommendation for 2-4 players using this week\'s matchup: projected points, floor/ceiling, injury status, opponent defensive rank vs their position, and rest-of-season value. Returns which player is recommended and why. Players listed in players_without_projection have no projection this week: say so, never treat it as 0 points, and if no player is marked recommended, do not pick a starter. Prefer this over compareStartSit when the user wants a definitive verdict with matchup context, not just raw side-by-side numbers.',
        inputSchema: z.object({
          playerNames: z
            .array(z.string())
            .min(2)
            .max(4)
            .describe('2-4 player full names to compare head-to-head'),
          season: z.number().default(2026).describe('NFL season year'),
          week: z
            .number()
            .min(1)
            .max(18)
            .optional()
            .describe(
              'Optional NFL week (1-18). Omit to let the backend pick the latest available week.'
            ),
          scoring: z
            .enum(['ppr', 'half_ppr', 'standard'])
            .default('half_ppr')
            .describe('Fantasy scoring format')
        }),
        execute: async ({ playerNames, season, week, scoring }) => {
          const matches = await resolvePlayers(playerNames, season);
          const unresolved = playerNames.filter((_, i) => !matches[i]);
          if (unresolved.length) {
            return {
              found: false,
              message: `Could not find player(s): ${unresolved.join(', ')}`
            };
          }

          let resolvedWeek = week;
          let resolvedWeekAuto = false;
          if (resolvedWeek === undefined) {
            const latest = await resolveDefaultWeek(season);
            if (latest && latest.week !== null) {
              resolvedWeek = latest.week;
              resolvedWeekAuto = true;
            } else {
              return {
                found: false,
                message:
                  `No projection data available yet for season ${season}. ` +
                  'Check back after the weekly pipeline runs on Tuesday.'
              };
            }
          }

          const ids = matches.map((m) => m!.player_id).join(',');
          const params = new URLSearchParams({
            ids,
            season: String(season),
            week: String(resolvedWeek),
            scoring
          });

          type ComparePayload = {
            players: Array<{
              player_id: string;
              player_name: string;
              team: string | null;
              position: string;
              projected_points: number;
              projected_floor: number | null;
              projected_ceiling: number | null;
              injury_status: string | null;
              opp_rank_vs_position: number | null;
              ros_points: number | null;
              recommended: boolean;
            }>;
            reason: string;
            missing_player_ids?: string[];
          };
          const result = await fastapiGet<ComparePayload>(`/api/tools/compare?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }

          return {
            found: true,
            season,
            week: resolvedWeek,
            resolved_week_auto: resolvedWeekAuto,
            scoring_format: scoring,
            players: result.data.players,
            players_without_projection: matches
              .filter((m) => result.data.missing_player_ids?.includes(m!.player_id))
              .map((m) => m!.player_name),
            reason: result.data.reason
          };
        }
      }),

      getMatchupGrid: tool({
        description:
          'Get the league-wide defense-vs-position grid: fantasy points allowed and rank (1 = toughest defense) for every team at QB/RB/WR/TE. Use for questions like "which defenses are easiest to exploit at RB" or "toughest matchups this week". Optionally filter to one team or position.',
        inputSchema: z.object({
          season: z
            .number()
            .optional()
            .describe('Optional NFL season year; omit for the latest available'),
          team: z
            .string()
            .optional()
            .describe('Optional NFL team abbreviation to filter to, e.g. "KC"'),
          position: z
            .enum(['QB', 'RB', 'WR', 'TE'])
            .optional()
            .describe('Optional position filter')
        }),
        execute: async ({ season, team, position }) => {
          const params = new URLSearchParams();
          if (season) params.set('season', String(season));

          type SosPayload = {
            season: number;
            week: number;
            cells: Array<{
              team: string;
              position: string;
              avg_pts_allowed: number;
              rank: number;
            }>;
          };
          const result = await fastapiGet<SosPayload>(`/api/tools/sos?${params}`);

          if (!result.ok) {
            return { found: false, message: result.message };
          }
          if (!result.data.cells?.length) {
            return { found: false, message: 'No defense-vs-position data available.' };
          }

          let cells = result.data.cells;
          if (team) cells = cells.filter((c) => c.team === team.toUpperCase());
          if (position) cells = cells.filter((c) => c.position === position);
          cells = [...cells].sort((a, b) => a.rank - b.rank);

          return {
            found: true,
            season: result.data.season,
            week: result.data.week,
            cell_count: cells.length,
            cells
          };
        }
      })
    }
  });

  return result.toUIMessageStreamResponse({
    onError: (error: unknown) => {
      if (error instanceof Error) return error.message;
      if (typeof error === 'string') return error;
      return 'An unexpected error occurred';
    }
  });
}
