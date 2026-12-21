'use client';

/**
 * The single data adapter for the connected-manager home.
 *
 * Every network read the decisions dashboard makes goes through here, so
 * when P1 lands the shared recommendation result only this file is
 * re-pointed. Read-only: nothing here files a claim or sets a lineup.
 *
 * Sources (all existing endpoints):
 *   - connected leagues: localStorage `nfl.connectedLeagues` (League Sync)
 *   - per league: GET /api/league/{id}/my-week
 *   - kickoffs for lock times: GET /api/games?season&week
 *   - roster news: GET /api/news/feed?season&week
 */

import { useMemo, useSyncExternalStore } from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';

import { fetchLeagueMyWeek } from '@/lib/nfl/api';
import { CONNECTED_LEAGUES_KEY, loadConnectedLeagues } from '@/lib/nfl/connected-leagues';
import { nflSeasonYear } from '@/lib/nfl/season';
import type { ConnectedLeague, MyWeekResponse } from '@/lib/nfl/types';
import { gamesQueryOptions, newsFeedQueryOptions } from '../api/queries';

/** My Week data older than this is flagged stale on the switcher. */
export const STALE_AFTER_MS = 30 * 60 * 1000;

function subscribe(onChange: () => void) {
  window.addEventListener('storage', onChange);
  return () => window.removeEventListener('storage', onChange);
}

/**
 * Connected leagues from League Sync, or `null` before the browser storage
 * has been read (server render / first paint) so callers can show a neutral
 * placeholder instead of flashing the anonymous view.
 */
export function useConnectedLeagues(): ConnectedLeague[] | null {
  const raw = useSyncExternalStore(
    subscribe,
    () => localStorage.getItem(CONNECTED_LEAGUES_KEY) ?? '',
    () => null
  );
  // `raw` is the memo key; loadConnectedLeagues re-reads and validates it.
  return useMemo(() => (raw === null ? null : loadConnectedLeagues()), [raw]);
}

export interface LeagueWeekState {
  league: ConnectedLeague;
  data: MyWeekResponse | undefined;
  isPending: boolean;
  isError: boolean;
  /** Client fetch time (ms). The API carries no server data timestamp. */
  fetchedAt: number | null;
  refetch: () => void;
}

/** The league's own season (as League Sync derives it), so an old league gets no live week. */
export function leagueSeason(l: ConnectedLeague): number {
  return parseInt(l.season, 10) || nflSeasonYear();
}

export function useLeagueWeeks(leagues: ConnectedLeague[]): LeagueWeekState[] {
  const results = useQueries({
    queries: leagues.map((l) => ({
      queryKey: ['nfl', 'team-decisions', 'my-week', l.league_id, l.user_id, leagueSeason(l)] as const,
      queryFn: () => fetchLeagueMyWeek(l.league_id, l.user_id, leagueSeason(l)),
      staleTime: 5 * 60 * 1000,
      retry: 1
    }))
  });
  return leagues.map((league, i) => {
    const r = results[i];
    return {
      league,
      data: r?.data,
      isPending: r?.isPending ?? true,
      isError: r?.isError ?? false,
      fetchedAt: r?.dataUpdatedAt ? r.dataUpdatedAt : null,
      refetch: () => void r?.refetch()
    };
  });
}

/** This week's schedule (kickoff times) for lock detection. */
export function useWeekGames(season: number | null, week: number | null) {
  return useQuery({
    ...gamesQueryOptions(season ?? 0, week ?? 0),
    enabled: Boolean(season && week)
  });
}

/** This week's news feed; the caller filters it to the roster. */
export function useWeekNews(season: number | null, week: number | null) {
  return useQuery({
    ...newsFeedQueryOptions(season ?? 0, week ?? undefined, undefined, undefined, 200),
    enabled: Boolean(season && week)
  });
}
