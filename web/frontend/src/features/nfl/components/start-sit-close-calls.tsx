"use client";

/**
 * Close calls for connected users: per connected league, the weakest starter
 * vs the best bench player at a position when the projections are within
 * CLOSE_CALL_GAP points. Hidden entirely for a visitor with no connected league.
 */

import { useEffect, useState } from "react";
import { useQueries } from "@tanstack/react-query";
import { fetchLeagueMyWeek } from "@/lib/nfl/api";
import { loadConnectedLeagues } from "@/lib/nfl/connected-leagues";
import type { ConnectedLeague } from "@/lib/nfl/types";
import { findCloseCalls, type CloseCall } from "@/lib/news/player-changes";
import { Badge } from "@/components/ui/badge";
import { BroadcastPanel } from "@/components/nfl/broadcast-panel";

export function StartSitCloseCalls({
  season,
  week,
  onCompare,
}: {
  season: number;
  week: number;
  onCompare: (call: CloseCall) => void;
}) {
  const [leagues, setLeagues] = useState<ConnectedLeague[]>([]);
  useEffect(() => setLeagues(loadConnectedLeagues()), []);

  const results = useQueries({
    queries: leagues.map((l) => ({
      queryKey: ["start-sit", "my-week", l.league_id, l.user_id, season, week],
      queryFn: () => fetchLeagueMyWeek(l.league_id, l.user_id, season, week),
      staleTime: 10 * 60 * 1000,
      retry: false,
    })),
  });

  if (leagues.length === 0) return null;
  const calls = results.flatMap((r, i) =>
    r.data
      ? findCloseCalls(leagues[i].league_id, leagues[i].league_name, r.data)
      : [],
  );
  const loading = results.some((r) => r.isLoading);
  if (calls.length === 0) {
    return loading ? null : (
      <p className="text-muted-foreground text-[length:var(--fs-xs)]">
        No close calls on your connected rosters this week. Search below to
        compare anyone.
      </p>
    );
  }

  return (
    <BroadcastPanel className="space-y-[var(--space-2)] p-[var(--space-3)]">
      <div
        className="wc-display text-[length:var(--fs-xs)] tracking-[0.14em]"
        style={{ color: "var(--wc-mint,#91edd0)" }}
      >
        Close calls on your rosters
      </div>
      <ul className="space-y-[var(--space-2)]">
        {calls.map((c) => (
          <li
            key={`${c.leagueId}-${c.starter.sleeper_player_id}-${c.bench.sleeper_player_id}`}
          >
            <button
              type="button"
              onClick={() => onCompare(c)}
              className="hover:bg-accent/40 flex min-h-[var(--tap-min)] w-full flex-wrap items-center gap-x-[var(--space-2)] rounded-md border border-white/10 px-[var(--space-3)] py-[var(--space-2)] text-left text-[length:var(--fs-xs)] sm:min-h-0"
            >
              <Badge variant="outline">{c.starter.position}</Badge>
              <span className="min-w-0 break-words">
                {c.starter.player_name} (
                {c.starter.projected_points?.toFixed(1)}) vs{" "}
                {c.bench.player_name} ({c.bench.projected_points?.toFixed(1)})
              </span>
              <span className="text-muted-foreground">
                {c.leagueName} · {c.gap.toFixed(1)} pt gap
              </span>
            </button>
          </li>
        ))}
      </ul>
    </BroadcastPanel>
  );
}
