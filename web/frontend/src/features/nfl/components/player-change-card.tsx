"use client";

/**
 * One news event explained: who it is about, who gains, where the player sits
 * in each connected league, and the before/after projection with timestamps.
 * Impact numbers come only from the API's dated boards; otherwise we say so.
 */

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { fetchPlayerImpact } from "@/lib/nfl/api";
import type { NewsItem } from "@/lib/nfl/types";
import type { PlayerChange } from "@/lib/news/impact-types";
import {
  advisorHref,
  advisorQuestion,
  availabilityByLeague,
  beneficiaryAvailability,
  eventKind,
  startSitHref,
  type LeagueAvailability,
  type RosterIndex,
} from "@/lib/news/player-changes";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { EventBadges } from "./EventBadges";
import { itemBadges } from "./news-feed";

const AVAILABILITY_COPY: Record<LeagueAvailability["status"], string> = {
  rostered: "On your roster",
  free_agent: "Free agent",
  unknown: "Not on your roster (waiver pool not checked)",
  not_checked: "Availability not checked",
};

function utc(iso: string): string {
  return `${new Date(iso).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: "UTC",
  })} UTC`;
}

function Availability({ rows }: { rows: LeagueAvailability[] }) {
  if (rows.length === 0) return null;
  return (
    <ul className="text-muted-foreground space-y-0.5 text-[length:var(--fs-xs)]">
      {rows.map((r) => (
        <li key={r.leagueId} className="break-words">
          <span className="text-foreground font-medium">{r.leagueName}</span>:{" "}
          {AVAILABILITY_COPY[r.status]}
        </li>
      ))}
    </ul>
  );
}

function Delta({ label, change }: { label: string; change: PlayerChange }) {
  const { before, after } = change;
  if (!before || !after) {
    return (
      <li className="break-words">
        {label}: no before/after pair on file for{" "}
        {change.player_name ?? "this player"}.
      </li>
    );
  }
  const diff = after.points - before.points;
  return (
    <li className="break-words">
      {label}:{" "}
      <span className="font-mono">
        {before.points.toFixed(1)} → {after.points.toFixed(1)}
      </span>{" "}
      ({diff >= 0 ? "+" : ""}
      {diff.toFixed(1)} pts; {utc(before.as_of)} → {utc(after.as_of)})
    </li>
  );
}

interface Props {
  item: NewsItem;
  season: number;
  /** Current projection week, or null when this season has no live week. */
  impactWeek: number | null;
  leagues: { league_id: string; league_name: string }[];
  index: RosterIndex;
  freeAgentNames: Record<string, Set<string>>;
  /** Per league: `shortNameKey`s of the visible free agents (beneficiary join). */
  freeAgentKeys?: Record<string, Set<string>>;
}

export function PlayerChangeCard({
  item,
  season,
  impactWeek,
  leagues,
  index,
  freeAgentNames,
  freeAgentKeys = {},
}: Props) {
  const badges = itemBadges(item);
  const event = eventKind(badges);
  const playerId = item.player_id as string;

  const { data: impact, isError } = useQuery({
    queryKey: [
      "news-impact",
      playerId,
      season,
      impactWeek,
      event,
      item.published_at,
    ],
    queryFn: () =>
      fetchPlayerImpact(
        playerId,
        season,
        impactWeek as number,
        event,
        item.published_at,
      ),
    enabled: impactWeek != null,
    staleTime: 10 * 60 * 1000,
    retry: false,
  });

  const subjectAvail = availabilityByLeague(
    item,
    leagues,
    index,
    freeAgentNames,
  );
  const ben = impact?.beneficiary ?? null;
  // The beneficiary is a GSIS id + Gold abbreviated name: join on identity, not id.
  const benAvail = ben
    ? beneficiaryAvailability(ben, leagues, index, freeAgentNames, freeAgentKeys)
    : [];
  const rosteredNames = subjectAvail
    .filter((a) => a.status === "rostered")
    .map((a) => a.leagueName);

  let impactBody: React.ReactNode;
  if (impactWeek == null) {
    impactBody =
      "Impact not yet estimated: no live projection week for this season view.";
  } else if (isError) {
    impactBody =
      "Impact not yet estimated: the projection service did not respond.";
  } else if (!impact) {
    impactBody = "Checking projections…";
  } else if (impact.impact_status === "not_estimated") {
    impactBody = `Impact not yet estimated. ${impact.reason ?? ""}`;
  } else {
    impactBody = (
      <ul className="space-y-0.5">
        <Delta
          label={`${impact.subject.player_name ?? item.player_name} (week ${impact.week})`}
          change={impact.subject}
        />
        {ben && (
          <Delta
            label={`${ben.player_name} (week ${impact.week})`}
            change={ben}
          />
        )}
      </ul>
    );
  }

  const compareIds = [playerId, ben?.player_id ?? ""];

  return (
    <Card className="overflow-hidden">
      <CardContent className="space-y-[var(--space-2)] p-[var(--pad-card)]">
        <div className="flex flex-wrap items-center gap-[var(--space-2)]">
          <span className="text-foreground text-[length:var(--fs-xs)] font-medium">
            {item.player_name}
            {item.team ? ` · ${item.team}` : ""}
          </span>
          <EventBadges badges={badges} />
        </div>
        <p className="min-w-0 break-words text-[length:var(--fs-sm)] leading-[var(--lh-sm)] font-medium">
          {item.title ?? item.body_snippet ?? "Untitled"}
        </p>

        <Availability rows={subjectAvail} />

        {ben && (
          <div className="space-y-0.5 text-[length:var(--fs-xs)]">
            <p className="break-words">
              <Badge variant="outline" className="mr-1">
                Who gains
              </Badge>
              {ben.player_name} ({ben.position}, {ben.team})
            </p>
            <p className="text-muted-foreground break-words">
              {impact?.beneficiary_basis}
            </p>
            <Availability rows={benAvail} />
          </div>
        )}

        <div
          className="text-muted-foreground text-[length:var(--fs-xs)]"
          data-testid="impact"
        >
          {impactBody}
        </div>

        <div className="flex flex-wrap gap-x-[var(--space-4)] gap-y-[var(--space-1)] pt-[var(--space-1)] text-[length:var(--fs-xs)]">
          <Link
            href={startSitHref(compareIds)}
            className="text-primary min-h-[var(--tap-min)] underline sm:min-h-0"
          >
            Compare in Start/Sit
          </Link>
          <Link
            href={advisorHref(
              advisorQuestion(
                item.player_name ?? "this player",
                event,
                rosteredNames,
              ),
            )}
            className="text-primary min-h-[var(--tap-min)] underline sm:min-h-0"
          >
            Ask the Advisor
          </Link>
        </div>
      </CardContent>
    </Card>
  );
}
