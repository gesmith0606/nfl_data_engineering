'use client';

/**
 * NFL Pulse — the public feed at the top of /dashboard: what changed, who is
 * being added and who is producing. Each section states its own time window
 * and source and fails on its own.
 *
 * Sentiment movers are left out on purpose: while labels come from keyword
 * rules they rank injured players as risers.
 */

import Link from 'next/link';
import { useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';

import { BroadcastPanel } from '@/components/nfl/broadcast-panel';
import { Badge } from '@/components/ui/badge';
import { Skeleton } from '@/components/ui/skeleton';
import { formatRelativeTime } from '@/lib/format-relative-time';
import { nflSeasonYear } from '@/lib/nfl/season';
import { cn } from '@/lib/utils';
import {
  currentWeekQueryOptions,
  mostAddedQueryOptions,
  seasonLeadersQueryOptions,
  topStoriesQueryOptions
} from '../api/queries';
import type { ScoringFormat, TopStory } from '../api/types';
import { useConnectedLeagues } from '../team-decisions/use-team-decisions';
import { SectionHeading } from './section-heading';
import { StoryRow } from './sentiment-pulse';
import { TeamDecisions } from './team-decisions';

const MINT = 'var(--wc-mint,#91edd0)';
const YELLOW = 'var(--wc-yellow,#ffd84d)';

const STORIES_SHOWN = 5;
const ADDS_SHOWN = 8;
const LEADERS_SHOWN = 10;
/** The add snapshot is daily; older than this means a refresh was missed. */
const ADDS_STALE_MS = 36 * 60 * 60 * 1000;

const SCORING: { id: ScoringFormat; label: string }[] = [
  { id: 'half_ppr', label: 'Half PPR' },
  { id: 'ppr', label: 'PPR' },
  { id: 'standard', label: 'Standard' }
];
const POSITIONS = ['All', 'QB', 'RB', 'WR', 'TE'] as const;

const easternTime = (iso: string) =>
  new Date(iso).toLocaleString('en-US', {
    timeZone: 'America/New_York',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit'
  }) + ' ET';

/** One story per player, so syndicated copies don't fill the short list. */
function distinctStories(stories: TopStory[]): TopStory[] {
  const seen = new Set<string>();
  return stories
    .filter((s) => {
      const key = s.player_id ?? s.player_name ?? s.doc_id ?? s.title ?? '';
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .slice(0, STORIES_SHOWN);
}

/** "rss" names no publisher; the article's host does. */
function publisher(story: TopStory): string | undefined {
  if (story.source !== 'rss' || !story.url) return undefined;
  try {
    return new URL(story.url).hostname.replace(/^www\./, '');
  } catch {
    return undefined;
  }
}

/* -------------------------------- shared --------------------------------- */

function PulseSection({
  label,
  overline,
  action,
  children
}: {
  label: string;
  overline: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <BroadcastPanel
      as='section'
      aria-label={label}
      rail={false}
      className='min-w-0 space-y-[var(--space-3)] p-[var(--space-3)] md:p-[var(--space-4)]'
    >
      <SectionHeading overline={overline} title={label} action={action} broadcast />
      {children}
    </BroadcastPanel>
  );
}

function Loading() {
  return (
    <div className='space-y-[var(--space-2)]'>
      {[0, 1, 2, 3].map((i) => (
        <Skeleton key={i} className='h-10 w-full' />
      ))}
    </div>
  );
}

function Note({ children }: { children: ReactNode }) {
  return <p className='text-[length:var(--fs-sm)] text-white/60'>{children}</p>;
}

function Unavailable({ what, retry }: { what: string; retry: () => void }) {
  return (
    <div className='flex flex-wrap items-center gap-[var(--space-3)]'>
      <Note>{what} unavailable right now.</Note>
      <button
        type='button'
        onClick={retry}
        className='wc-display min-h-11 text-[length:var(--fs-sm)]'
        style={{ color: MINT }}
      >
        Retry
      </button>
    </div>
  );
}

function ShowAll({
  open,
  total,
  onToggle
}: {
  open: boolean;
  total: number;
  onToggle: () => void;
}) {
  return (
    <button
      type='button'
      aria-expanded={open}
      onClick={onToggle}
      className='wc-display min-h-11 text-[length:var(--fs-sm)]'
      style={{ color: MINT }}
    >
      {open ? 'Show fewer' : `Show all ${total}`}
    </button>
  );
}

function Chips<T extends string>({
  label,
  options,
  value,
  onChange
}: {
  label: string;
  options: readonly { id: T; label: string }[];
  value: T;
  onChange: (id: T) => void;
}) {
  return (
    <div role='group' aria-label={label} className='flex flex-wrap gap-[var(--space-1)]'>
      {options.map((o) => (
        <button
          key={o.id}
          type='button'
          aria-pressed={o.id === value}
          onClick={() => onChange(o.id)}
          className={cn(
            'wc-display min-h-9 min-w-11 rounded-full border px-[var(--space-3)] text-[length:var(--fs-sm)]',
            o.id === value
              ? 'border-[var(--wc-mint,#91edd0)] text-[var(--wc-mint,#91edd0)]'
              : 'border-white/15 text-white/60'
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/**
 * A row: player name and team on the left, the figure on the right. The name
 * links to the player page when there is one to show: not for kickers, nor
 * for a player whose id did not resolve (often a rookie).
 */
function PlayerRow({
  id,
  name,
  team,
  position,
  figure,
  detail,
  scoring = 'half_ppr'
}: {
  id: string | null;
  name: string;
  team: string | null;
  position: string | null;
  figure: string;
  detail: string;
  /** The player page opens in this scoring. */
  scoring?: ScoringFormat;
}) {
  return (
    <li className='flex min-h-11 items-center justify-between gap-[var(--space-3)] border-b border-white/5 last:border-0'>
      <div className='min-w-0 text-[length:var(--fs-sm)]'>
        <div className='truncate'>
          {id && position !== 'K' ? (
            <Link
              href={`/dashboard/players/${id}${scoring === 'half_ppr' ? '' : `?scoring=${scoring}`}`}
              className='font-medium text-white underline decoration-white/30 underline-offset-2 hover:decoration-[var(--wc-mint,#91edd0)]'
            >
              {name}
            </Link>
          ) : (
            <span className='font-medium text-white'>{name}</span>
          )}
        </div>
        <div className='text-[length:var(--fs-xs)] text-white/50'>
          {[team, position].filter(Boolean).join(' · ')}
        </div>
      </div>
      <div className='shrink-0 text-right'>
        <div className='wc-display text-[length:var(--fs-lg)] tabular-nums text-white'>
          {figure}
        </div>
        <div className='text-[length:var(--fs-xs)] text-white/50'>{detail}</div>
      </div>
    </li>
  );
}

/* ------------------------------- sections -------------------------------- */

function TopStories() {
  const q = useQuery(topStoriesQueryOptions('week', 12));
  const stories = distinctStories(q.data?.stories ?? []);
  const newest = (q.data?.stories ?? [])
    .map((s) => s.published_at)
    .filter((t): t is string => !!t)
    .sort((a, b) => Date.parse(b) - Date.parse(a))[0];

  return (
    <PulseSection
      label='Top stories'
      overline='Past 7 days · biggest first'
      action={
        <Link
          href='/dashboard/news'
          className='wc-display inline-flex min-h-11 items-end text-[length:var(--fs-sm)]'
          style={{ color: MINT }}
        >
          All news
        </Link>
      }
    >
      {q.isPending ? (
        <Loading />
      ) : q.isLoadingError ? (
        <Unavailable what='News is' retry={() => q.refetch()} />
      ) : stories.length === 0 ? (
        <Note>No stories in the past 7 days.</Note>
      ) : (
        <>
          <ul className='space-y-[var(--space-2)]'>
            {stories.map((s) => (
              <li key={s.doc_id ?? s.title} className='min-w-0 break-words'>
                <StoryRow story={s} showSignals={false} sourceLabel={publisher(s)} />
              </li>
            ))}
          </ul>
          {newest && (
            <p className='text-[length:var(--fs-xs)] text-white/40'>
              Newest story {formatRelativeTime(newest)}.
            </p>
          )}
        </>
      )}
    </PulseSection>
  );
}

function MostAdded() {
  const q = useQuery(mostAddedQueryOptions());
  const [open, setOpen] = useState(false);
  const players = q.data?.players ?? [];
  const fetchedAt = q.data?.fetched_at ?? null;
  const stale = fetchedAt !== null && q.dataUpdatedAt - Date.parse(fetchedAt) > ADDS_STALE_MS;

  return (
    <PulseSection label='Most added' overline='Sleeper · 24-hour adds'>
      {q.isPending ? (
        <Loading />
      ) : q.isLoadingError ? (
        <Unavailable what='Add counts are' retry={() => q.refetch()} />
      ) : players.length === 0 || fetchedAt === null ? (
        <Note>No add counts have been captured yet.</Note>
      ) : (
        <>
          <p className='flex flex-wrap items-center gap-x-[var(--space-2)] text-[length:var(--fs-xs)] text-white/50'>
            <span>
              Captured {easternTime(fetchedAt)} ({formatRelativeTime(fetchedAt)})
            </span>
            {stale && (
              <Badge variant='outline' style={{ color: YELLOW, borderColor: YELLOW }}>
                Out of date
              </Badge>
            )}
          </p>
          <ul>
            {players.slice(0, open ? players.length : ADDS_SHOWN).map((p) => (
              <PlayerRow
                key={p.player_id ?? p.player_name}
                id={p.player_id}
                name={p.player_name}
                team={p.team}
                position={p.position}
                figure={p.adds.toLocaleString('en-US')}
                detail='adds'
              />
            ))}
          </ul>
          {players.length > ADDS_SHOWN && (
            <ShowAll open={open} total={players.length} onToggle={() => setOpen(!open)} />
          )}
          <p className='text-[length:var(--fs-xs)] text-white/40'>
            Partial list: team defenses and some players are not captured. Popular is not the
            same as worth a claim.
          </p>
        </>
      )}
    </PulseSection>
  );
}

function SeasonLeaders({
  season,
  scoring,
  onScoring
}: {
  season: number | null;
  scoring: ScoringFormat;
  onScoring: (s: ScoringFormat) => void;
}) {
  const [position, setPosition] = useState<(typeof POSITIONS)[number]>('All');
  const [open, setOpen] = useState(false);
  const q = useQuery(
    seasonLeadersQueryOptions(season, scoring, position === 'All' ? null : position)
  );
  const leaders = q.data?.leaders ?? [];
  const through = q.data?.through_week;

  return (
    <PulseSection
      label='Season leaders'
      overline={[
        season === null ? 'Regular season' : `${season} regular season`,
        through ? `through week ${through}` : null
      ]
        .filter(Boolean)
        .join(' · ')}
    >
      <div className='space-y-[var(--space-2)]'>
        <Chips label='Scoring' options={SCORING} value={scoring} onChange={onScoring} />
        <Chips
          label='Position'
          options={POSITIONS.map((p) => ({ id: p, label: p }))}
          value={position}
          onChange={setPosition}
        />
      </div>
      {q.isPending ? (
        <Loading />
      ) : q.isLoadingError ? (
        <Unavailable what='Leaders are' retry={() => q.refetch()} />
      ) : leaders.length === 0 ? (
        <Note>No completed week to show yet.</Note>
      ) : (
        <>
          <ol>
            {leaders.slice(0, open ? leaders.length : LEADERS_SHOWN).map((l) => (
              <PlayerRow
                key={l.player_id}
                id={l.player_id}
                name={l.player_name}
                team={l.team}
                position={l.position}
                figure={l.total_fantasy_points.toFixed(1)}
                detail={`${l.games_played} games · ${l.ppg.toFixed(1)} a game`}
                scoring={scoring}
              />
            ))}
          </ol>
          {leaders.length > LEADERS_SHOWN && (
            <ShowAll open={open} total={leaders.length} onToggle={() => setOpen(!open)} />
          )}
        </>
      )}
    </PulseSection>
  );
}

/* --------------------------------- page ---------------------------------- */

export function NflPulse() {
  const leagues = useConnectedLeagues();
  const connected = !!leagues?.length;
  const [scoring, setScoring] = useState<ScoringFormat>('half_ppr');
  const week = useQuery(currentWeekQueryOptions());
  const season = week.data?.season ?? (week.isError ? nflSeasonYear() : null);
  const scoringLabel = SCORING.find((s) => s.id === scoring)!.label;
  const when = [
    season === null ? null : `${season} season`,
    // Off season the API falls back to the last week played.
    week.data?.source === 'schedule' ? `Week ${week.data.week}` : null
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <>
      <header className='border-b-2 border-[var(--wc-mint,#91edd0)] pb-[var(--space-3)]'>
        <div
          className='wc-display min-h-[1lh] text-[length:var(--fs-xs)] font-semibold tracking-[0.18em] uppercase'
          style={{ color: YELLOW }}
        >
          {when}
        </div>
        <h1 className='wc-display text-[length:var(--fs-h1)] leading-[var(--lh-h1)] font-extrabold tracking-[0.04em] text-white'>
          NFL Pulse
        </h1>
        <p className='text-[length:var(--fs-sm)] text-white/60'>
          All NFL · leaders in {scoringLabel}
        </p>
      </header>

      {connected && <TeamDecisions />}

      <div className='grid grid-cols-1 items-start gap-[var(--gap-stack)] lg:grid-cols-2 xl:grid-cols-3'>
        <TopStories />
        <MostAdded />
        <SeasonLeaders season={season} scoring={scoring} onScoring={setScoring} />
      </div>

      {/* Visitors get the NFL view first; the connect prompt follows it. */}
      {leagues && !connected && <TeamDecisions />}
    </>
  );
}
