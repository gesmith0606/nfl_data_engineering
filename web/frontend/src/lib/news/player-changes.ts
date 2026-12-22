/**
 * Pure helpers for the News "explain player changes" views (P4).
 *
 * No DOM, no network. Roster data only ever enters through arguments, so a
 * disconnected visitor (empty roster index) can never be shown anyone's data.
 */

import {
  buildRosterIndex,
  normalizePlayerName,
  type RosterEntry,
  type RosterIndex,
} from "@/lib/alerts/assemble";
import type { MyWeekResponse, MyWeekPlayer } from "@/lib/nfl/types";

export type ImpactEvent =
  | "ruled_out"
  | "inactive"
  | "suspended"
  | "questionable"
  | "returning"
  | "other";

/** Events after which a teammate at the same position gains playing time. */
export const VACATING_EVENTS: ReadonlySet<ImpactEvent> = new Set([
  "ruled_out",
  "inactive",
  "suspended",
]);

const LABEL_TO_EVENT: Record<string, ImpactEvent> = {
  "Ruled Out": "ruled_out",
  Inactive: "inactive",
  Suspended: "suspended",
  Questionable: "questionable",
  Returning: "returning",
};

/** Most significant supported event among an item's (already attribution-filtered) badges. */
export function eventKind(badges: string[]): ImpactEvent {
  for (const label of [
    "Ruled Out",
    "Inactive",
    "Suspended",
    "Questionable",
    "Returning",
  ]) {
    if (badges.includes(label)) return LABEL_TO_EVENT[label];
  }
  return "other";
}

export interface SubjectItem {
  player_id?: string | null;
  player_name?: string | null;
  subject_type?: string | null;
}

/** An item is about a player only when it is bound to one (PR 215 subject binding). */
export function isPlayerSubject(item: SubjectItem): boolean {
  return !!item.player_id && (item.subject_type ?? "player") === "player";
}

/** Opportunity = a bound player's availability event that opens playing time. */
export function isOpportunity(item: SubjectItem, badges: string[]): boolean {
  return isPlayerSubject(item) && VACATING_EVENTS.has(eventKind(badges));
}

/** Leagues (deduped) where the item's player is on the user's roster. */
export function rosteredLeagues(
  item: SubjectItem,
  index: RosterIndex,
): { leagueId: string; leagueName: string }[] {
  if (!isPlayerSubject(item) || index.size === 0) return [];
  const hits = [
    ...(index.byId.get(item.player_id as string) ?? []),
    ...(index.byName.get(normalizePlayerName(item.player_name)) ?? []),
  ];
  const seen = new Set<string>();
  return hits
    .filter((h) => !seen.has(h.leagueId) && !!seen.add(h.leagueId))
    .map((h) => ({ leagueId: h.leagueId, leagueName: h.leagueName }));
}

/**
 * `unknown` = not on the user's roster and not among the free agents we can
 * see; `not_checked` = we could not confidently identify the player at all.
 */
export type Availability = "rostered" | "free_agent" | "unknown" | "not_checked";

export interface LeagueAvailability {
  leagueId: string;
  leagueName: string;
  status: Availability;
}

/**
 * Per connected league: rostered (on the user's roster), free agent (named in
 * that league's available pool), else unknown. We only ever see the user's own
 * roster and the top free-agent targets, so "not on my roster" is NOT "free".
 */
export function availabilityByLeague(
  item: SubjectItem,
  leagues: { league_id: string; league_name: string }[],
  index: RosterIndex,
  freeAgentNames: Record<string, Set<string>>,
): LeagueAvailability[] {
  const mine = new Set(rosteredLeagues(item, index).map((l) => l.leagueId));
  const name = normalizePlayerName(item.player_name);
  return leagues.map((l) => ({
    leagueId: l.league_id,
    leagueName: l.league_name,
    status: mine.has(l.league_id)
      ? "rostered"
      : name && freeAgentNames[l.league_id]?.has(name)
        ? "free_agent"
        : "unknown",
  }));
}

const TEAM_ALIASES: Record<string, string> = { LAR: "LA", JAC: "JAX", WSH: "WAS" };
const SUFFIXES = new Set(["jr", "sr", "ii", "iii", "iv", "v"]);

/**
 * Identity key shared by Gold's abbreviated names ("R.White") and Sleeper's
 * full names ("Rachaad White"): first initial + final name word + team +
 * position. '' when any part is missing, so a partial identity never matches.
 */
export function shortNameKey(
  name: string | null | undefined,
  team: string | null | undefined,
  position: string | null | undefined,
): string {
  const words = (name ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/['’-]/g, "")
    .split(/[\s.]+/)
    .filter((w) => w && !SUFFIXES.has(w));
  const t = (team ?? "").toUpperCase();
  const pos = (position ?? "").toUpperCase();
  if (words.length < 2 || !t || !pos) return "";
  return `${words[0][0]}|${words[words.length - 1]}|${TEAM_ALIASES[t] ?? t}|${pos}`;
}

export interface BeneficiaryRef {
  player_id?: string | null;
  player_name: string | null;
  team: string | null;
  position: string | null;
}

/**
 * Per connected league for the impact beneficiary. Its id is a GSIS id and its
 * name is Gold's abbreviation, so neither joins to Sleeper rosters directly:
 * match on the exact normalised name or on `shortNameKey`. Without a match the
 * status is `not_checked`, never "not on your roster".
 */
export function beneficiaryAvailability(
  ben: BeneficiaryRef,
  leagues: { league_id: string; league_name: string }[],
  index: RosterIndex,
  freeAgentNames: Record<string, Set<string>>,
  freeAgentKeys: Record<string, Set<string>>,
): LeagueAvailability[] {
  const name = normalizePlayerName(ben.player_name);
  const key = shortNameKey(ben.player_name, ben.team, ben.position);
  const rostered = new Set<string>();
  for (const entries of index.byName.values()) {
    for (const e of entries) {
      if (
        (name && normalizePlayerName(e.playerName) === name) ||
        (key && shortNameKey(e.playerName, e.team, e.position) === key)
      ) {
        rostered.add(e.leagueId);
      }
    }
  }
  return leagues.map((l) => ({
    leagueId: l.league_id,
    leagueName: l.league_name,
    status: rostered.has(l.league_id)
      ? "rostered"
      : (name && freeAgentNames[l.league_id]?.has(name)) ||
          (key && freeAgentKeys[l.league_id]?.has(key))
        ? "free_agent"
        : "not_checked",
  }));
}

export { buildRosterIndex };
export type { RosterEntry, RosterIndex };

// ---------------------------------------------------------------------------
// Links (Advisor + Start/Sit)
// ---------------------------------------------------------------------------

export function advisorHref(question: string): string {
  return `/dashboard/advisor?${new URLSearchParams({ q: question })}`;
}

export function startSitHref(playerIds: string[]): string {
  const ids = playerIds.filter(Boolean);
  return ids.length
    ? `/dashboard/start-sit?${new URLSearchParams({ players: ids.join(",") })}`
    : "/dashboard/start-sit";
}

export function parsePlayerIds(raw: string | string[] | undefined): string[] {
  const s = Array.isArray(raw) ? raw[0] : raw;
  const ids = (s ?? "").split(",").map((x) => x.trim());
  return [...new Set(ids.filter(Boolean))].slice(0, 4);
}

export function advisorQuestion(
  playerName: string,
  event: ImpactEvent,
  leagueNames: string[],
): string {
  const where = leagueNames.length ? ` in ${leagueNames.join(" and ")}` : "";
  const what =
    event === "other"
      ? "the latest news"
      : `the ${event.replace("_", " ")} news`;
  return `Given ${what} on ${playerName}, what should I do${where}?`;
}

// ---------------------------------------------------------------------------
// Start/Sit close calls
// ---------------------------------------------------------------------------

export const CLOSE_CALL_GAP = 1.5;

export interface CloseCall {
  leagueId: string;
  leagueName: string;
  starter: MyWeekPlayer;
  bench: MyWeekPlayer;
  gap: number;
}

/**
 * Weakest healthy starter vs best healthy bench player at each position, kept
 * when their projections sit within CLOSE_CALL_GAP. Players with a missing
 * projection, on bye or Out are never compared (no implied zero).
 */
export function findCloseCalls(
  leagueId: string,
  leagueName: string,
  week: MyWeekResponse,
): CloseCall[] {
  if (week.mode !== "weekly") return [];
  const ok = (p: MyWeekPlayer) =>
    p.projected_points != null && !p.is_out && !p.is_bye_week && !!p.position;
  const calls: CloseCall[] = [];
  for (const pos of new Set(week.bench.map((b) => b.position))) {
    const starters = week.optimal_starters.filter(
      (s) => s.position === pos && ok(s),
    );
    const bench = week.bench.filter((b) => b.position === pos && ok(b));
    if (!starters.length || !bench.length) continue;
    const starter = starters.reduce((a, b) =>
      b.projected_points! < a.projected_points! ? b : a,
    );
    const best = bench.reduce((a, b) =>
      b.projected_points! > a.projected_points! ? b : a,
    );
    const gap = Math.abs(starter.projected_points! - best.projected_points!);
    if (gap <= CLOSE_CALL_GAP) {
      calls.push({ leagueId, leagueName, starter, bench: best, gap });
    }
  }
  return calls.sort((a, b) => a.gap - b.gap);
}
