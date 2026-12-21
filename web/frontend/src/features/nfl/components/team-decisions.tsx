'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';

import { Icons } from '@/components/icons';
import { BroadcastPanel } from '@/components/nfl/broadcast-panel';
import { Badge } from '@/components/ui/badge';
import { Skeleton } from '@/components/ui/skeleton';
import { updateAdvisorFocus, viewedBasis } from '@/lib/nfl/advisor-focus';
import { searchPlayers } from '@/lib/nfl/api';
import { formatEastern, getDecisionFocus, type DecisionFocus } from '@/lib/nfl/decision-focus';
import { nflSeasonYear } from '@/lib/nfl/season';
import type { ConnectedLeague } from '@/lib/nfl/types';
import { cn } from '@/lib/utils';
import {
  newsForRoster,
  nextLock,
  summarizeLeague,
  type AttentionItem,
  type LeagueSummary,
  type LineupTone,
  type PlayerRef,
  type RecommendedMove
} from '../team-decisions/derive';
import {
  STALE_AFTER_MS,
  useConnectedLeagues,
  useLeagueWeeks,
  useWeekGames,
  useWeekNews,
  type LeagueWeekState
} from '../team-decisions/use-team-decisions';
import { SectionHeading } from './section-heading';

const MINT = 'var(--wc-mint,#91edd0)';
const YELLOW = 'var(--wc-yellow,#ffd84d)';
const RED = '#ff7a7a';
const TONE_COLOR: Record<LineupTone, string> = {
  ok: MINT,
  warn: YELLOW,
  alert: RED,
  unknown: '#9aa3b8'
};
const NOT_AVAILABLE = 'not available';

const timeFmt = (ms: number) =>
  new Date(ms).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });

/* -------------------------------------------------------------------------- */
/* Player link — My Week carries Sleeper ids, player pages use GSIS ids, so  */
/* resolve by name on click (one search, only when used) and fall back to    */
/* player search when no single match exists.                               */
/* -------------------------------------------------------------------------- */

function PlayerLink({ player }: { player: PlayerRef }) {
  const router = useRouter();
  return (
    <a
      href='/dashboard/players'
      className='font-medium text-white underline decoration-white/30 underline-offset-2 hover:decoration-[var(--wc-mint,#91edd0)]'
      onClick={async (e) => {
        e.preventDefault();
        try {
          const hits = await searchPlayers(player.name);
          const match =
            hits.find((h) => h.position === player.position && h.team === player.team) ??
            hits.find((h) => h.position === player.position);
          router.push(match ? `/dashboard/players/${match.player_id}` : '/dashboard/players');
        } catch {
          router.push('/dashboard/players');
        }
      }}
    >
      {player.name}
    </a>
  );
}

function PlayerLinks({ players }: { players: PlayerRef[] }) {
  return (
    <span className='inline-flex flex-wrap gap-x-[var(--space-2)]'>
      {players.map((p) => (
        <PlayerLink key={`${p.name}-${p.team}`} player={p} />
      ))}
    </span>
  );
}

/* --------------------------------- focus --------------------------------- */

function FocusHeading({ focus }: { focus: DecisionFocus }) {
  return (
    <div className='space-y-[var(--space-1)]'>
      <SectionHeading
        overline={`${focus.weekday} · ${focus.label}`}
        title='Your Teams'
        broadcast
      />
      <p
        className='text-[length:var(--fs-sm)] leading-[var(--lh-sm)] text-white/70'
        data-testid='decision-focus'
        data-focus={focus.id}
        data-reason={focus.reason}
      >
        {focus.detail}
      </p>
    </div>
  );
}

/* ------------------------------ disconnected ----------------------------- */

function DisconnectedDecisions({ now }: { now: Date }) {
  const focus = getDecisionFocus(now);
  return (
    <section className='space-y-[var(--space-3)]' aria-label='Your teams'>
      <FocusHeading focus={focus} />
      <BroadcastPanel className='flex flex-wrap items-center gap-[var(--space-3)] p-[var(--space-4)]'>
        <p className='min-w-0 flex-1 text-[length:var(--fs-sm)] leading-[var(--lh-sm)] text-white/70'>
          Connect a league to see what changed for your teams, what to do and by when.
        </p>
        <Link
          href='/dashboard/leagues'
          className='wc-display inline-flex items-center gap-[var(--space-1)] text-[length:var(--fs-sm)]'
          style={{ color: MINT }}
        >
          Connect a league
          <Icons.arrowRight className='size-[var(--space-3)]' />
        </Link>
      </BroadcastPanel>
    </section>
  );
}

/* ----------------------------- league switcher ---------------------------- */

function LeagueCard({
  state,
  summary,
  lock,
  selected,
  onSelect,
  now
}: {
  state: LeagueWeekState;
  summary: LeagueSummary | null;
  lock: Date | null;
  /** null = the only league: render as a plain panel, not a switch. */
  selected: boolean | null;
  onSelect: () => void;
  now: Date;
}) {
  const { league } = state;
  const stale =
    state.fetchedAt !== null && now.getTime() - state.fetchedAt > STALE_AFTER_MS;
  const oldSeason = Number(league.season) < nflSeasonYear(now);
  const tone: LineupTone = summary?.lineupTone ?? 'unknown';
  const status = state.isPending
    ? 'Loading…'
    : state.isError
      ? 'Could not load'
      : (summary?.lineupStatus ?? NOT_AVAILABLE);

  return (
    <BroadcastPanel
      {...(selected === null
        ? {}
        : { as: 'button', type: 'button', 'aria-pressed': selected, onClick: onSelect })}
      railColor={TONE_COLOR[tone]}
      borderColor={selected ? 'rgba(145,237,208,0.7)' : 'rgba(145,237,208,0.2)'}
      className='focus-visible:ring-ring/50 min-w-0 py-[var(--space-3)] pr-[var(--space-3)] pl-[var(--space-4)] text-left focus-visible:ring-[3px] focus-visible:outline-none'
    >
      <div className='flex min-w-0 items-center justify-between gap-[var(--space-2)]'>
        <span className='wc-display min-w-0 truncate text-[length:var(--fs-sm)] text-white'>
          {league.league_name}
        </span>
        {(stale || oldSeason) && (
          <Badge variant='secondary' className='shrink-0'>
            {oldSeason ? `${league.season} season` : 'Stale'}
          </Badge>
        )}
      </div>
      <dl className='mt-[var(--space-2)] grid grid-cols-[auto_1fr] gap-x-[var(--space-2)] gap-y-[var(--space-1)] text-[length:var(--fs-xs)] leading-[var(--lh-xs)]'>
        <dt className='text-white/50'>Lineup</dt>
        <dd className='min-w-0 font-medium' style={{ color: TONE_COLOR[tone] }}>
          {status}
        </dd>
        <dt className='text-white/50'>Next lock</dt>
        <dd className='min-w-0 text-white/80'>{lock ? formatEastern(lock) : NOT_AVAILABLE}</dd>
        <dt className='text-white/50'>Waivers</dt>
        <dd className='min-w-0 text-white/50'>deadline {NOT_AVAILABLE}</dd>
        <dt className='text-white/50'>FAAB left</dt>
        <dd className='min-w-0 text-white/50'>{NOT_AVAILABLE}</dd>
        <dt className='text-white/50'>Fetched</dt>
        <dd className='min-w-0 text-white/80'>
          {state.fetchedAt ? timeFmt(state.fetchedAt) : NOT_AVAILABLE}
        </dd>
      </dl>
    </BroadcastPanel>
  );
}

/* ----------------------------- needs attention ---------------------------- */

const KIND_LABEL: Record<AttentionItem['kind'], string> = {
  inactive: 'Inactive starter',
  status: 'Status check',
  'close-call': 'Close call',
  waiver: 'Waiver opportunity'
};
const KIND_COLOR: Record<AttentionItem['kind'], string> = {
  inactive: RED,
  status: YELLOW,
  'close-call': YELLOW,
  waiver: MINT
};

function NeedsAttention({ items }: { items: AttentionItem[] }) {
  return (
    <section className='space-y-[var(--space-2)]' aria-label='Needs attention'>
      <h3 className='wc-display text-[length:var(--fs-sm)] tracking-[0.08em] text-white uppercase'>
        Needs attention
      </h3>
      {items.length === 0 ? (
        <p className='text-[length:var(--fs-sm)] text-white/60' data-testid='no-action'>
          Nothing needs attention — no inactive starters, close calls or free-agent
          upgrades this week.
        </p>
      ) : (
        <ol className='space-y-[var(--space-2)]'>
          {items.map((it) => (
            <li key={it.id}>
              <BroadcastPanel
                railColor={KIND_COLOR[it.kind]}
                className='py-[var(--space-2)] pr-[var(--space-3)] pl-[var(--space-4)]'
              >
                <div className='flex flex-wrap items-baseline gap-x-[var(--space-2)]'>
                  <span
                    className='text-[length:var(--fs-xs)] font-semibold tracking-[0.08em] uppercase'
                    style={{ color: KIND_COLOR[it.kind] }}
                  >
                    {KIND_LABEL[it.kind]}
                  </span>
                  <span className='min-w-0 text-[length:var(--fs-sm)] break-words text-white'>
                    {it.title}
                  </span>
                </div>
                <p className='mt-[var(--space-1)] text-[length:var(--fs-xs)] leading-[var(--lh-xs)] break-words text-white/60'>
                  {it.detail}
                </p>
                <div className='mt-[var(--space-1)] flex flex-wrap items-center gap-x-[var(--space-3)] text-[length:var(--fs-xs)]'>
                  <PlayerLinks players={it.players} />
                  {it.href && (
                    <Link href={it.href} className='inline-flex items-center gap-[var(--space-1)]' style={{ color: MINT }}>
                      {it.kind === 'close-call' ? 'Compare' : 'Waiver targets'}
                      <Icons.arrowRight className='size-[var(--space-3)]' />
                    </Link>
                  )}
                </div>
              </BroadcastPanel>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

/* ---------------------------- recommended moves --------------------------- */

function MoveCard({ move }: { move: RecommendedMove }) {
  return (
    <BroadcastPanel
      railColor={move.hold || !move.actionable ? '#9aa3b8' : MINT}
      className='min-w-0 space-y-[var(--space-2)] py-[var(--space-3)] pr-[var(--space-3)] pl-[var(--space-4)]'
      data-testid={`move-${move.id}`}
    >
      <div className='flex flex-wrap items-baseline justify-between gap-x-[var(--space-2)]'>
        <span className='text-[length:var(--fs-xs)] font-semibold tracking-[0.08em] text-white/50 uppercase'>
          {move.kind === 'lineup' ? 'Lineup' : 'Waivers'}
          {move.hold ? ' · Hold' : ''}
        </span>
        <span
          className='wc-display text-[length:var(--fs-sm)] tabular-nums'
          style={{ color: move.hold || !move.actionable ? '#9aa3b8' : MINT }}
        >
          {move.hold
            ? '±0.0 proj'
            : move.actionable
              ? `+${move.projectedChange.toFixed(1)} proj`
              : 'gain n/a'}
        </span>
      </div>
      <p className='text-[length:var(--fs-sm)] leading-[var(--lh-sm)] break-words text-white'>
        {move.action}
      </p>
      <dl className='space-y-[var(--space-1)] text-[length:var(--fs-xs)] leading-[var(--lh-xs)] break-words'>
        <div>
          <dt className='inline text-white/50'>Range: </dt>
          <dd className='inline text-white/70'>{move.uncertainty}</dd>
        </div>
        {move.evidence.map((e) => (
          <div key={e}>
            <dt className='inline text-white/50'>Evidence: </dt>
            <dd className='inline text-white/70'>{e}</dd>
          </div>
        ))}
        {move.alternatives.map((a) => (
          <div key={a}>
            <dt className='inline text-white/50'>Alternative: </dt>
            <dd className='inline text-white/70'>{a}</dd>
          </div>
        ))}
      </dl>
      {move.players.length > 0 && (
        <div className='text-[length:var(--fs-xs)]'>
          <PlayerLinks players={move.players} />
        </div>
      )}
    </BroadcastPanel>
  );
}

function RecommendedMoves({ moves }: { moves: RecommendedMove[] }) {
  return (
    <section className='space-y-[var(--space-2)]' aria-label='Recommended moves'>
      <h3 className='wc-display text-[length:var(--fs-sm)] tracking-[0.08em] text-white uppercase'>
        Recommended moves
      </h3>
      <div className='grid grid-cols-1 gap-[var(--gap-stack)] md:grid-cols-2'>
        {moves.map((m) => (
          <MoveCard key={m.id} move={m} />
        ))}
      </div>
      <p className='text-[length:var(--fs-xs)] text-white/40'>
        Read-only: GIQ never files a claim or sets a lineup. Make moves on your league site.
      </p>
    </section>
  );
}

/* ------------------------------- roster news ------------------------------ */

function RosterNews({
  summary,
  season,
  week
}: {
  summary: LeagueSummary;
  season: number;
  week: number;
}) {
  const news = useWeekNews(season, week);
  const items = news.data ? newsForRoster(news.data, summary.roster) : [];
  return (
    <section className='space-y-[var(--space-2)]' aria-label='News affecting my teams'>
      <h3 className='wc-display text-[length:var(--fs-sm)] tracking-[0.08em] text-white uppercase'>
        News affecting my team
      </h3>
      {news.isPending ? (
        <Skeleton className='h-[var(--space-8)] w-full' />
      ) : news.isError ? (
        <p className='text-[length:var(--fs-sm)] text-white/60'>News is unavailable right now.</p>
      ) : items.length === 0 ? (
        <p className='text-[length:var(--fs-sm)] text-white/60'>
          No week {week} stories about your players.
        </p>
      ) : (
        <ul className='space-y-[var(--space-2)]'>
          {items.map(({ item, player }) => (
            <li
              key={item.doc_id ?? `${item.title}-${player.name}`}
              className='min-w-0 text-[length:var(--fs-sm)] leading-[var(--lh-sm)]'
            >
              <div className='flex flex-wrap items-baseline gap-x-[var(--space-2)] text-[length:var(--fs-xs)] text-white/50'>
                <PlayerLink player={player} />
                <span>·</span>
                <span>{item.source}</span>
                <span>·</span>
                <time dateTime={item.published_at ?? undefined}>
                  {item.published_at
                    ? new Date(item.published_at).toLocaleString('en-US', {
                        month: 'short',
                        day: 'numeric',
                        hour: 'numeric',
                        minute: '2-digit'
                      })
                    : 'time not available'}
                </time>
              </div>
              {item.url ? (
                <a
                  href={item.url}
                  target='_blank'
                  rel='noopener noreferrer'
                  className='break-words text-white/80 hover:underline'
                >
                  {item.title ?? 'Untitled story'}
                </a>
              ) : (
                <span className='break-words text-white/80'>{item.title ?? 'Untitled story'}</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/* -------------------------------- connected ------------------------------- */

function SelectedLeague({ state, summary }: { state: LeagueWeekState; summary: LeagueSummary | null }) {
  if (state.isPending) {
    return <Skeleton className='h-[calc(var(--space-8)*3)] w-full' />;
  }
  if (state.isError || !state.data) {
    return (
      <BroadcastPanel railColor={RED} className='flex flex-wrap items-center gap-[var(--space-3)] p-[var(--space-4)]'>
        <p className='min-w-0 flex-1 text-[length:var(--fs-sm)] text-white/70'>
          Couldn’t load {state.league.league_name}. Other leagues are unaffected.
        </p>
        <button
          type='button'
          onClick={state.refetch}
          className='wc-display text-[length:var(--fs-sm)]'
          style={{ color: MINT }}
        >
          Retry
        </button>
      </BroadcastPanel>
    );
  }
  const data = state.data;
  if (!summary || !summary.weekly) {
    return (
      <BroadcastPanel className='p-[var(--space-4)]' data-testid='weekly-unavailable'>
        <p className='text-[length:var(--fs-sm)] text-white/70'>
          {data.message ?? 'This week’s board is not available yet.'}
        </p>
      </BroadcastPanel>
    );
  }
  return (
    <div className='space-y-[var(--gap-stack)]'>
      {data.unmatched_player_ids.length > 0 && (
        <p className='text-[length:var(--fs-xs)] text-white/50'>
          {data.unmatched_player_ids.length} rostered player
          {data.unmatched_player_ids.length > 1 ? 's are' : ' is'} not on this week’s board —
          treated as missing, not zero.
        </p>
      )}
      <NeedsAttention items={summary.attention} />
      <RecommendedMoves moves={summary.moves} />
      {data.week != null && <RosterNews summary={summary} season={data.season} week={data.week} />}
    </div>
  );
}

function ConnectedDecisions({ now, leagues }: { now: Date; leagues: ConnectedLeague[] }) {
  const states = useLeagueWeeks(leagues);
  const [selectedId, setSelectedId] = useState(leagues[0].league_id);
  const selected = states.find((s) => s.league.league_id === selectedId) ?? states[0];

  const games = useWeekGames(selected.data?.season ?? null, selected.data?.week ?? null);
  // The schedule only describes the selected league's season and week.
  const gamesFor = (d: LeagueWeekState['data']) =>
    d && games.data && d.week === selected.data?.week && d.season === selected.data?.season
      ? games.data.games
      : null;
  const summaries = states.map((s) => {
    if (!s.data) return null;
    const g = gamesFor(s.data);
    return summarizeLeague(s.data, g ? { games: g, now } : undefined);
  });
  const selSummary = summaries[states.indexOf(selected)];
  const lockFor = (i: number) => {
    const g = gamesFor(states[i].data);
    const s = summaries[i];
    return g && s ? nextLock(g, s.starterTeams, now) : null;
  };

  // GX-01 answers about the league selected here, with the week on screen.
  // React Query keeps `data` referentially stable until it changes.
  const selData = selected.data;
  const selLeagueId = selected.league.league_id;
  useEffect(() => {
    if (!selData) {
      updateAdvisorFocus({ league_id: selLeagueId });
      return;
    }
    const weekly = selData.mode === 'weekly';
    updateAdvisorFocus({
      league_id: selLeagueId,
      week: weekly ? (selData.week ?? undefined) : undefined,
      basis: weekly ? viewedBasis(selData.basis) : undefined
    });
  }, [selLeagueId, selData]);
  const focus = getDecisionFocus(now, { nextLock: lockFor(states.indexOf(selected)) });

  return (
    <section className='space-y-[var(--gap-stack)]' aria-label='Your teams'>
      <FocusHeading focus={focus} />
      <div
        className={cn(
          'grid grid-cols-1 gap-[var(--gap-stack)]',
          states.length > 1 && 'sm:grid-cols-2 lg:grid-cols-3'
        )}
        aria-label='Leagues'
      >
        {states.map((s, i) => (
          <LeagueCard
            key={s.league.league_id}
            state={s}
            summary={summaries[i]}
            lock={lockFor(i)}
            selected={states.length > 1 ? s === selected : null}
            onSelect={() => setSelectedId(s.league.league_id)}
            now={now}
          />
        ))}
      </div>
      <SelectedLeague state={selected} summary={selSummary} />
    </section>
  );
}

/**
 * Connected-manager decisions block for the home hub: league switcher,
 * needs attention, recommended moves and roster news, in that order.
 * Anonymous visitors get the weekday focus and a connect prompt only —
 * nothing personal renders without a connected league.
 */
/** How often the production clock advances (locks, staleness). */
const CLOCK_TICK_MS = 60 * 1000;

/** The current time, advanced every minute; an injected clock stays fixed (tests). */
export function useNow(fixed?: Date): Date {
  const [now, setNow] = useState(() => fixed ?? new Date());
  useEffect(() => {
    if (fixed) return;
    const id = setInterval(() => setNow(new Date()), CLOCK_TICK_MS);
    return () => clearInterval(id);
  }, [fixed]);
  return fixed ?? now;
}

export function TeamDecisions({ now: nowProp }: { now?: Date }) {
  const leagues = useConnectedLeagues();
  const now = useNow(nowProp);

  if (leagues === null) {
    return <Skeleton className='h-[calc(var(--space-8)*2)] w-full' aria-hidden />;
  }
  if (leagues.length === 0) return <DisconnectedDecisions now={now} />;
  return <ConnectedDecisions now={now} leagues={leagues} />;
}
