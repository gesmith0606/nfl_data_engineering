"use client";

/**
 * News filters: My Players / Opportunities / All NFL News.
 *
 * "All NFL News" is the existing page. The other two render player-bound
 * stories as PlayerChangeCards. Rosters come from the connected leagues
 * (localStorage + /api/league/{id}/overview, same as the alerts bell); a
 * visitor with no connected league gets a connect prompt, never roster data.
 */

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { fetchLeagueWaivers } from "@/lib/nfl/api";
import { loadConnectedLeagues } from "@/lib/nfl/connected-leagues";
import { fetchRosterEntriesReport } from "@/features/alerts/api/service";
import { normalizePlayerName } from "@/lib/alerts/assemble";
import {
  buildRosterIndex,
  isOpportunity,
  isPlayerSubject,
  rosteredLeagues,
  shortNameKey,
} from "@/lib/news/player-changes";
import type { ConnectedLeague } from "@/lib/nfl/types";
import { currentWeekQueryOptions, newsFeedQueryOptions } from "../api/queries";
import { EmptyState } from "@/components/EmptyState";
import { Icons } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { itemBadges } from "./news-feed";
import { PlayerChangeCard } from "./player-change-card";

export type NewsLensId = "all" | "mine" | "opportunities";

export const LENSES: { id: NewsLensId; label: string }[] = [
  { id: "mine", label: "My Players" },
  { id: "opportunities", label: "Opportunities" },
  { id: "all", label: "All NFL News" },
];

const PAGE = 12;

export function NewsLensTabs({
  value,
  onChange,
}: {
  value: NewsLensId;
  onChange: (id: NewsLensId) => void;
}) {
  return (
    <div
      role="tablist"
      aria-label="News filter"
      className="flex flex-wrap gap-[var(--space-1)]"
    >
      {LENSES.map(({ id, label }) => (
        <button
          key={id}
          role="tab"
          aria-selected={value === id}
          onClick={() => onChange(id)}
          className={`wc-display min-h-[var(--tap-min)] rounded-md px-[var(--space-3)] text-[length:var(--fs-sm)] tracking-[0.04em] sm:min-h-0 sm:py-[var(--space-1)] ${
            value === id
              ? "bg-primary text-primary-foreground"
              : "text-muted-foreground hover:text-foreground hover:bg-muted border"
          }`}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

export function PlayerNewsLens({
  lens,
  season,
  week,
}: {
  lens: Exclude<NewsLensId, "all">;
  season: number;
  week?: number;
}) {
  const [leagues, setLeagues] = useState<ConnectedLeague[] | null>(null);
  const [shown, setShown] = useState(PAGE);
  useEffect(() => setLeagues(loadConnectedLeagues()), []);

  const { data: cw } = useQuery(currentWeekQueryOptions());
  const impactWeek = cw && cw.season === season ? cw.week : null;

  const {
    data: feed,
    isLoading: feedLoading,
    isError: feedError,
    refetch: refetchFeed,
  } = useQuery(newsFeedQueryOptions(season, week, undefined, undefined, 100, 0));

  // Rosters are per manager: the same league reconnected as another user
  // must not reuse the previous user's roster.
  const leagueKey = (leagues ?? [])
    .map((l) => `${l.league_id}:${l.user_id}`)
    .join(",");
  const { data: rosters, isLoading: rosterLoading } = useQuery({
    queryKey: ["news-lens", "rosters", leagueKey],
    queryFn: () => fetchRosterEntriesReport(leagues as ConnectedLeague[]),
    enabled: !!leagues && leagues.length > 0,
    staleTime: 5 * 60 * 1000,
  });
  const index = useMemo(
    () => buildRosterIndex(rosters?.entries ?? []),
    [rosters],
  );
  const failedRosters = rosters?.failedLeagues ?? 0;

  // Top free-agent targets per league: the only league-wide pool we can see.
  const waiverResults = useQueries({
    queries: (leagues ?? []).map((l) => ({
      queryKey: ["news-lens", "waivers", l.league_id, l.user_id],
      queryFn: () => fetchLeagueWaivers(l.league_id, l.user_id),
      enabled: lens === "opportunities" || lens === "mine",
      staleTime: 10 * 60 * 1000,
      retry: false,
    })),
  });
  const { freeAgentNames, freeAgentKeys } = useMemo(() => {
    const names: Record<string, Set<string>> = {};
    const keys: Record<string, Set<string>> = {};
    (leagues ?? []).forEach((l, i) => {
      const targets = waiverResults[i]?.data?.targets;
      if (targets) {
        names[l.league_id] = new Set(
          targets.map((t) => normalizePlayerName(t.player_name)),
        );
        keys[l.league_id] = new Set(
          targets
            .map((t) => shortNameKey(t.player_name, t.team, t.position))
            .filter(Boolean),
        );
      }
    });
    return { freeAgentNames: names, freeAgentKeys: keys };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [leagues, waiverResults.map((r) => r.dataUpdatedAt).join(",")]);

  if (leagues === null || feedLoading) {
    return <Skeleton className="h-40 w-full" />;
  }

  if (lens === "mine" && leagues.length === 0) {
    return (
      <EmptyState
        icon={Icons.news}
        title="Connect a league to see your players"
        description="My Players follows the rosters of your connected Sleeper leagues. Nothing is shown until you connect one."
        action={
          <Button asChild>
            <Link href="/dashboard/leagues">Connect a league</Link>
          </Button>
        }
      />
    );
  }
  if (lens === "mine" && rosterLoading)
    return <Skeleton className="h-40 w-full" />;

  // A failed feed is an outage, not an all-clear.
  if (feedError) {
    return (
      <EmptyState
        icon={Icons.news}
        title="News is unavailable right now"
        description="The news feed did not respond, so we cannot say whether anything changed for your players."
        action={
          <Button variant="outline" onClick={() => void refetchFeed()}>
            Retry
          </Button>
        }
      />
    );
  }

  const rosterNote =
    failedRosters > 0 ? (
      <p className="text-muted-foreground text-[length:var(--fs-xs)]">
        Roster could not be loaded for {failedRosters} league
        {failedRosters > 1 ? "s" : ""}.
      </p>
    ) : null;

  const items = (feed ?? []).filter((item) => {
    if (!isPlayerSubject(item)) return false;
    return lens === "mine"
      ? rosteredLeagues(item, index).length > 0
      : isOpportunity(item, itemBadges(item));
  });

  if (items.length === 0) {
    if (lens === "mine" && failedRosters >= leagues.length) {
      return (
        <EmptyState
          icon={Icons.news}
          title={`Roster could not be loaded for ${failedRosters} league${failedRosters > 1 ? "s" : ""}.`}
          description="Without your roster we cannot tell which stories are about your players. Try again shortly."
        />
      );
    }
    return (
      <div className="space-y-[var(--gap-stack)]">
        {rosterNote}
        <EmptyState
        icon={Icons.news}
        title={
          lens === "mine"
            ? "No news on your players"
            : "No opportunities in this feed"
        }
        description={
          lens === "mine"
            ? "None of the players on your connected rosters appear in the current feed."
            : "No ruled-out, inactive or suspended player stories right now."
        }
        />
      </div>
    );
  }

  return (
    <div className="space-y-[var(--gap-stack)]">
      {rosterNote}
      <div className="grid grid-cols-1 gap-[var(--space-3)] md:grid-cols-2">
        {items.slice(0, shown).map((item, i) => (
          <PlayerChangeCard
            key={item.doc_id ?? i}
            item={item}
            season={season}
            impactWeek={impactWeek}
            leagues={leagues}
            index={index}
            freeAgentNames={freeAgentNames}
            freeAgentKeys={freeAgentKeys}
          />
        ))}
      </div>
      {items.length > shown && (
        <div className="flex justify-center">
          <Button variant="outline" onClick={() => setShown((n) => n + PAGE)}>
            Show more
          </Button>
        </div>
      )}
    </div>
  );
}
