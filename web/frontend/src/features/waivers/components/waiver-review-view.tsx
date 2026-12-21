'use client';

/**
 * Waiver review page (GIQ web review P3). REVIEW ONLY: nothing here files a
 * claim or changes a roster. Every field without validated logic behind it
 * (bid, confidence, competition, win probability, role duration, rival needs)
 * renders an explicit "unavailable" with the reason the API gives.
 */

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { loadAdvisorFocus, updateAdvisorFocus } from '@/lib/nfl/advisor-focus';
import { loadConnectedLeagues } from '@/lib/nfl/connected-leagues';
import { nflSeasonYear } from '@/lib/nfl/season';
import { getPositionBadgeClass } from '@/lib/nfl/position-colors';
import { DANGER_TEXT, WARN_TEXT } from '@/lib/nfl/semantic-colors';
import type { ConnectedLeague } from '@/lib/nfl/types';
import { BroadcastPanel } from '@/components/nfl/broadcast-panel';
import { BroadcastTable, type BroadcastColumn } from '@/components/nfl/broadcast-table';
import { Skeleton } from '@/components/ui/skeleton';
import { WC_HEADING, WC_KICKER, WC_OUTLINE_BUTTON } from '@/features/draft/utils/broadcast-ui';
import {
  fetchWaiverHistory,
  fetchWaiverPlayerDetail,
  fetchWaiverReview,
  type BidInfo,
  type ClaimRow,
  type HistoryResponse,
  type HistoryRow,
  type OutcomeKind,
  type PlayerDetailResponse,
  type WaiverReviewResponse
} from '../api';

const MUTED = 'text-muted-foreground';
const SUB = `${WC_KICKER} mb-1`;

function pts(v: number | null | undefined): string {
  return v == null ? '—' : v.toFixed(1);
}

/** Bid cell text. $0, pass and unavailable pricing must never look alike. */
export function bidLabel(bid: BidInfo): string {
  switch (bid.state) {
    case 'amount':
      return `$${bid.amount}`;
    case 'zero':
      return '$0 bid';
    case 'pass':
      return 'Pass';
    case 'not_applicable':
      return 'No bid (priority waivers)';
    default:
      return 'Pricing unavailable';
  }
}

export const OUTCOME_LABEL: Record<OutcomeKind, string> = {
  won_uncontested: 'Won, uncontested',
  won_contested: 'Won over rival bids',
  won_free_agent: 'Added as free agent',
  lost_bid: 'Lost the bid',
  invalidated_fallback: 'Fallback invalidated',
  passed: 'Passed',
  not_filed: 'Not filed',
  failed: 'Failed',
  unknown: 'Outcome unknown'
};

/**
 * Label for an outcome; a value this page does not know (the API may add
 * one) shows the raw result text instead of borrowing a known label.
 */
export function outcomeLabel(row: Pick<HistoryRow, 'outcome_kind' | 'result'>): string {
  return (
    (Object.hasOwn(OUTCOME_LABEL, row.outcome_kind) ? OUTCOME_LABEL[row.outcome_kind] : null) ??
    ((row.result ?? '').trim() || 'Outcome not recognised')
  );
}

function NotAvailable({ children }: { children: React.ReactNode }) {
  return <p className={`text-xs ${MUTED}`}>Not available: {children}</p>;
}

function PlayerCell({ name, pos, team }: { name: string | null; pos: string | null; team?: string | null }) {
  return (
    <div className='flex min-w-0 items-center gap-2'>
      <span
        className={`inline-flex rounded-full px-2 py-0.5 text-[length:var(--fs-micro)] font-semibold ${getPositionBadgeClass(pos ?? '')}`}
      >
        {pos ?? '?'}
      </span>
      <span className='min-w-0'>
        <span className='block truncate text-sm font-medium'>{name ?? '—'}</span>
        {team && <span className={`block text-[length:var(--fs-micro)] ${MUTED}`}>{team}</span>}
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Expanded row
// ---------------------------------------------------------------------------

function ClaimDetail({ row, league, week }: { row: ClaimRow; league: ConnectedLeague; week: number }) {
  const [detail, setDetail] = useState<PlayerDetailResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchWaiverPlayerDetail(league.league_id, league.user_id, row.add.sleeper_player_id, week)
      .then((d) => live && setDetail(d))
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [league.league_id, league.user_id, row.add.sleeper_player_id, week]);

  return (
    <div className='sticky left-0 grid max-w-[calc(100vw-3rem)] min-w-0 gap-4 p-3 text-sm sm:grid-cols-2'>
      <section>
        <p className={SUB}>News (source-dated)</p>
        {error && <NotAvailable>{error}</NotAvailable>}
        {!detail && !error && <Skeleton className='h-10 w-full' />}
        {detail && detail.news.length === 0 && <NotAvailable>{detail.news_unavailable}</NotAvailable>}
        <ul className='space-y-1'>
          {detail?.news.map((n, i) => (
            <li key={i} className='break-words'>
              {n.url ? (
                <a href={n.url} target='_blank' rel='noreferrer' className='underline'>
                  {n.title ?? 'Untitled'}
                </a>
              ) : (
                (n.title ?? 'Untitled')
              )}
              <span className={`block text-xs ${MUTED}`}>
                {n.source ?? 'unknown source'} · {n.published_at}
              </span>
            </li>
          ))}
        </ul>
      </section>

      <section className='min-w-0'>
        <p className={SUB}>Last five games</p>
        {detail && detail.usage.length === 0 && <NotAvailable>{detail.usage_unavailable}</NotAvailable>}
        {detail && detail.usage.length > 0 && (
          <div className='overflow-x-auto'>
            <table className='text-xs'>
              <thead>
                <tr className={MUTED}>
                  <th className='pr-3 text-left'>Wk</th>
                  <th className='pr-3 text-left'>Opp</th>
                  <th className='pr-3 text-right'>Tgt</th>
                  <th className='pr-3 text-right'>Car</th>
                  <th className='pr-3 text-right'>Rec</th>
                  <th className='text-right'>Pts*</th>
                </tr>
              </thead>
              <tbody>
                {detail.usage.map((g) => (
                  <tr key={g.week}>
                    <td className='pr-3'>{g.week}</td>
                    <td className='pr-3'>{g.opponent ?? '—'}</td>
                    <td className='pr-3 text-right'>{g.targets ?? '—'}</td>
                    <td className='pr-3 text-right'>{g.carries ?? '—'}</td>
                    <td className='pr-3 text-right'>{g.receptions ?? '—'}</td>
                    <td className='text-right'>{pts(g.fantasy_points_half_ppr)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className={`text-[length:var(--fs-micro)] ${MUTED}`}>*Half-PPR points, not your league scoring.</p>
          </div>
        )}
      </section>

      <section>
        <p className={SUB}>Upcoming opponents</p>
        {detail && detail.upcoming.length === 0 && <NotAvailable>{detail.upcoming_unavailable}</NotAvailable>}
        <p>
          {detail?.upcoming.map((o) => `Wk ${o.week} ${o.home_away === 'home' ? 'vs' : '@'} ${o.opponent}`).join(' · ')}
        </p>
      </section>

      <section>
        <p className={SUB}>Expected duration</p>
        <NotAvailable>{detail?.expected_duration.reason ?? 'loading…'}</NotAvailable>
      </section>

      <section>
        <p className={SUB}>Drop consequences</p>
        <p>{row.drop_consequence}</p>
      </section>

      <section>
        <p className={SUB}>Competing roster needs</p>
        <NotAvailable>{detail?.competing_roster_needs.reason ?? 'loading…'}</NotAvailable>
      </section>

      <section>
        <p className={SUB}>Competition for this player</p>
        <NotAvailable>{row.competition.reason}</NotAvailable>
      </section>

      <section>
        <p className={SUB}>Alternatives</p>
        {row.alternatives.length === 0 ? (
          <NotAvailable>no other ranked free agent at this position.</NotAvailable>
        ) : (
          <ul>
            {row.alternatives.map((a) => (
              <li key={a.sleeper_player_id}>
                {a.player_name} · {pts(a.projected_points)} proj · lineup{' '}
                {a.lineup_gain != null && a.lineup_gain > 0 ? '+' : ''}
                {pts(a.lineup_gain)}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Claim table + budget panel
// ---------------------------------------------------------------------------

function claimColumns(): BroadcastColumn<ClaimRow>[] {
  return [
    {
      key: 'pri',
      header: '#',
      align: 'right',
      width: 'w-8',
      accessor: (r) => r.priority
    },
    {
      key: 'add',
      header: 'Add',
      sticky: true,
      accessor: (r) => <PlayerCell name={r.add.player_name} pos={r.add.position} team={r.add.team} />
    },
    {
      key: 'drop',
      header: 'Drop',
      accessor: (r) =>
        r.drop ? (
          <span>
            {r.drop.player_name}
            {r.drop_basis === 'dynasty_value' && (
              <span className={`block text-xs ${MUTED}`}>
                {r.drop_dynasty_value != null
                  ? `FantasyCalc value ${r.drop_dynasty_value} · rank #${r.drop_dynasty_rank ?? '?'}`
                  : 'No FantasyCalc value'}
              </span>
            )}
            {r.conditional_note && <span className={`block text-xs ${WARN_TEXT}`}>{r.conditional_note}</span>}
          </span>
        ) : r.drop_reason === 'open_roster_spot' ? (
          <span className={MUTED}>None (open spot)</span>
        ) : r.drop_reason === 'dynasty_values_unavailable' ? (
          <span className={WARN_TEXT}>Drop not proposed: dynasty values unavailable</span>
        ) : (
          <span className={WARN_TEXT}>Choose a drop</span>
        )
    },
    {
      key: 'role',
      header: 'Role',
      accessor: (r) => r.role ?? <span className={MUTED}>Unavailable</span>
    },
    {
      key: 'gain',
      header: 'Lineup gain',
      align: 'right',
      accessor: (r) =>
        r.lineup_gain == null ? (
          <span className={MUTED}>Unavailable</span>
        ) : (
          `${r.lineup_gain > 0 ? '+' : ''}${r.lineup_gain.toFixed(1)}`
        )
    },
    {
      key: 'bid',
      header: 'Bid',
      accessor: (r) => (
        <span title={r.bid.reason} className={r.bid.state === 'unavailable' ? MUTED : undefined}>
          {bidLabel(r.bid)}
        </span>
      )
    },
    {
      key: 'ceil',
      header: 'Ceiling',
      align: 'right',
      accessor: (r) => pts(r.add.ceiling)
    },
    {
      key: 'conf',
      header: 'Confidence',
      accessor: (r) =>
        r.confidence.available ? (
          'Available'
        ) : (
          <span title={r.confidence.reason} className={MUTED}>
            Unavailable
          </span>
        )
    }
  ];
}

function BudgetPanel({ data }: { data: WaiverReviewResponse }) {
  const b = data.budget;
  const room = data.room_bids;
  return (
    <BroadcastPanel className='space-y-3 p-4 text-sm'>
      <div className='grid gap-4 sm:grid-cols-2'>
        <div>
          <p className={SUB}>Your budget</p>
          {!b || b.waiver_type === 'unknown' ? (
            <NotAvailable>the league&apos;s waiver type could not be read.</NotAvailable>
          ) : b.waiver_type === 'faab' ? (
            <p>
              <span className='text-lg font-semibold'>${b.faab_left}</span> left of ${b.faab_budget} (spent $
              {b.faab_used})
            </p>
          ) : (
            <p>Waiver priority #{b.waiver_priority ?? '?'} (no FAAB)</p>
          )}
        </div>
        <div>
          <p className={SUB}>Competition (league level)</p>
          {room && room.available ? (
            <>
              <p>
                {room.n === 0
                  ? 'No winning bid above $0 observed yet.'
                  : `Median $${room.median} · p75 $${room.p75} · max $${room.max} over ${room.n} winning bids`}
              </p>
              <p className={`text-xs ${MUTED}`}>{room.label}</p>
            </>
          ) : (
            <NotAvailable>{room?.reason ?? 'no transaction data.'}</NotAvailable>
          )}
        </div>
      </div>
      {data.teams.length > 0 && (
        <p className={`text-xs ${MUTED}`}>
          FAAB left by team: {data.teams.map((t) => `${t.is_me ? 'You' : t.team} $${t.faab_left ?? '?'}`).join(' · ')}
        </p>
      )}
      {data.dynasty_values && (
        <p className={`text-xs ${MUTED}`}>
          Dynasty league: drops are chosen on {data.dynasty_values.source}
          {data.dynasty_values.fetched_at ? ` (fetched ${data.dynasty_values.fetched_at})` : ''}, not this week&apos;s
          points.
          {!data.dynasty_values.available && ` ${data.dynasty_values.reason}`}
        </p>
      )}
      <p className={`text-xs ${MUTED}`}>Win probability: not shown. {data.win_probability.reason}</p>
    </BroadcastPanel>
  );
}

export function WaiverReviewTable({ data, league }: { data: WaiverReviewResponse; league: ConnectedLeague }) {
  return (
    <div className='space-y-4'>
      <BudgetPanel data={data} />
      {data.shared_drops.length > 0 && (
        <BroadcastPanel railColor='var(--wc-yellow,#ffd84d)' className='p-4 text-sm'>
          <p className={SUB}>Shared drops</p>
          {data.shared_drops.map((s) => (
            <p key={s.sleeper_player_id}>
              {s.player_name} is the drop for claims #{s.priorities.join(', #')}. Only the first that succeeds can use
              it; the rest are invalidated unless you choose a different drop.
            </p>
          ))}
        </BroadcastPanel>
      )}
      <p className={`text-xs ${MUTED}`}>
        Order follows the shared weekly ranking (projected points this week, league scoring). Lineup gain is the change
        in your best lineup this week after the add and drop: opportunity value only, separate from competition.
      </p>
      <BroadcastTable
        columns={claimColumns()}
        rows={data.claims}
        getRowId={(r) => r.add.sleeper_player_id}
        renderExpanded={(r) => <ClaimDetail row={r} league={league} week={data.week ?? 1} />}
        minWidth='min-w-[760px]'
        emptyMessage='No free agents ranked for this week.'
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Private history
// ---------------------------------------------------------------------------

function stage(v: Record<string, string | number | null> | null): string {
  if (!v) return '—';
  return Object.entries(v)
    .filter(([, x]) => x !== null && x !== '')
    .map(([k, x]) => `${k.replace(/_/g, ' ')}: ${x}`)
    .join(' · ');
}

function historyColumns(): BroadcastColumn<HistoryRow>[] {
  return [
    { key: 'wk', header: 'Wk', align: 'right', accessor: (r) => r.week },
    { key: 'add', header: 'Add', sticky: true, accessor: (r) => r.add },
    {
      key: 'advice',
      header: 'Original advice',
      accessor: (r) => stage(r.original_advice)
    },
    {
      key: 'edit',
      header: 'Manager edit',
      accessor: (r) => stage(r.manager_edit)
    },
    { key: 'sub', header: 'Submitted', accessor: (r) => stage(r.submitted) },
    {
      key: 'result',
      header: 'Result',
      accessor: (r) => (
        <span>
          {outcomeLabel(r)}
          {r.winner_bid != null && <span className={`block text-xs ${MUTED}`}>winner ${r.winner_bid}</span>}
        </span>
      )
    }
  ];
}

export function WaiverHistory({ data }: { data: HistoryResponse }) {
  if (!data.available) {
    return (
      <BroadcastPanel className='p-4'>
        <NotAvailable>{data.reason}</NotAvailable>
      </BroadcastPanel>
    );
  }
  return (
    <div className='space-y-3'>
      <BroadcastTable
        columns={historyColumns()}
        rows={data.decisions}
        getRowId={(r, i) => `${r.week}-${r.add}-${i}`}
        minWidth='min-w-[760px]'
        emptyMessage='No claims with a known outcome.'
      />
      <p className={SUB}>Unknown outcomes ({data.unknown_outcomes.length})</p>
      <BroadcastTable
        columns={historyColumns()}
        rows={data.unknown_outcomes}
        getRowId={(r, i) => `u-${r.week}-${r.add}-${i}`}
        minWidth='min-w-[760px]'
        emptyMessage='None.'
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page body
// ---------------------------------------------------------------------------

export function WaiverReviewView() {
  const [leagues, setLeagues] = useState<ConnectedLeague[] | null>(null);
  const [leagueId, setLeagueId] = useState<string | null>(null);
  const [data, setData] = useState<WaiverReviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<'review' | 'history'>('review');
  const [history, setHistory] = useState<HistoryResponse | null>(null);

  useEffect(() => {
    const ls = loadConnectedLeagues();
    setLeagues(ls);
    const wanted = new URLSearchParams(window.location.search).get('league');
    setLeagueId(ls.find((l) => l.league_id === wanted)?.league_id ?? ls[0]?.league_id ?? null);
  }, []);

  const league = leagues?.find((l) => l.league_id === leagueId) ?? null;

  useEffect(() => {
    if (!league) return;
    let live = true;
    setData(null);
    setHistory(null);
    setError(null);
    const season = parseInt(league.season, 10) || nflSeasonYear();
    // GX-01 answers about the league on this page, not the last one viewed.
    updateAdvisorFocus({ league_id: league.league_id });
    fetchWaiverReview(league.league_id, league.user_id, season)
      .then((d) => {
        if (!live) return;
        setData(d);
        const week = d.mode === 'weekly' ? (d.week ?? undefined) : undefined;
        // This page carries no shared basis; drop one from another week.
        const stale = loadAdvisorFocus()?.basis?.week !== week;
        updateAdvisorFocus({
          league_id: league.league_id,
          week,
          ...(stale ? { basis: undefined } : {})
        });
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [league]);

  useEffect(() => {
    if (!league || tab !== 'history' || history) return;
    let live = true;
    const season = parseInt(league.season, 10) || nflSeasonYear();
    fetchWaiverHistory(league.league_id, league.user_id, season)
      .then((h) => live && setHistory(h))
      .catch(
        () =>
          live &&
          setHistory({
            league_id: league.league_id,
            season,
            available: false,
            reason: 'History is private to the signed-in league owner.',
            decisions: [],
            unknown_outcomes: []
          })
      );
    return () => {
      live = false;
    };
  }, [league, tab, history]);

  if (leagues === null) return <Skeleton className='h-40 w-full' />;
  if (!league) {
    return (
      <BroadcastPanel className='space-y-2 p-6 text-center'>
        <p className='text-sm'>Connect a Sleeper league to review waiver claims.</p>
        <Link href='/dashboard/leagues' className={`inline-block rounded px-3 py-2 ${WC_OUTLINE_BUTTON}`}>
          Go to Your Leagues
        </Link>
      </BroadcastPanel>
    );
  }

  return (
    <div className='min-w-0 space-y-4'>
      <BroadcastPanel railColor='var(--wc-yellow,#ffd84d)' className='p-4'>
        <p className={`text-sm font-medium ${WARN_TEXT}`}>{data?.review_only_note ?? 'Review only.'}</p>
      </BroadcastPanel>

      <div className='flex flex-wrap items-center gap-2'>
        {leagues.length > 1 && (
          <select
            aria-label='League'
            value={league.league_id}
            onChange={(e) => setLeagueId(e.target.value)}
            className='min-h-[44px] max-w-full rounded border bg-background px-2 text-sm'
          >
            {leagues.map((l) => (
              <option key={l.league_id} value={l.league_id}>
                {l.league_name}
              </option>
            ))}
          </select>
        )}
        <div role='tablist' className='flex gap-1'>
          {(['review', 'history'] as const).map((t) => (
            <button
              key={t}
              type='button'
              role='tab'
              aria-selected={tab === t}
              onClick={() => setTab(t)}
              className={`min-h-[44px] rounded px-3 text-sm ${WC_HEADING} ${tab === t ? 'bg-muted' : MUTED}`}
            >
              {t === 'review' ? 'This week' : 'Private history'}
            </button>
          ))}
        </div>
      </div>

      {tab === 'review' && (
        <>
          {error && <p className={`text-sm ${DANGER_TEXT}`}>Failed to load waiver review: {error}</p>}
          {!data && !error && <Skeleton className='h-64 w-full' />}
          {data?.mode === 'unavailable' && (
            <BroadcastPanel className='p-4'>
              <NotAvailable>{data.message}</NotAvailable>
            </BroadcastPanel>
          )}
          {data?.mode === 'weekly' && <WaiverReviewTable data={data} league={league} />}
        </>
      )}
      {tab === 'history' && (history ? <WaiverHistory data={history} /> : <Skeleton className='h-40 w-full' />)}
    </div>
  );
}
