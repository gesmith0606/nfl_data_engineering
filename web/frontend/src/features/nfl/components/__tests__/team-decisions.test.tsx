import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, renderHook, screen, within, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { TeamDecisions, useNow } from '../team-decisions';
import { fetchLeagueMyWeek, fetchGames, fetchNewsFeed } from '@/lib/nfl/api';
import { CONNECTED_LEAGUES_KEY } from '@/lib/nfl/connected-leagues';
import type { ConnectedLeague } from '@/lib/nfl/types';
import { busyWeek, quietWeek } from '../../team-decisions/__tests__/fixtures';

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('@/lib/nfl/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/nfl/api')>()),
  fetchLeagueMyWeek: vi.fn(),
  fetchGames: vi.fn(),
  fetchNewsFeed: vi.fn(),
  searchPlayers: vi.fn(async () => [])
}));

const myWeek = vi.mocked(fetchLeagueMyWeek);

const league = (id: string, name: string, season = '2026'): ConnectedLeague => ({
  league_id: id,
  league_name: name,
  season,
  user_id: 'U1',
  username: 'secret-handle',
  roster_positions: [],
  scoring_format_label: 'Half PPR',
  connected_at: '2026-09-01T00:00:00Z'
});

// Sunday 2026-12-20, 9 AM ET.
const NOW = new Date('2026-12-20T14:00:00Z');

function renderAt(now = NOW) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TeamDecisions now={now} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.mocked(fetchGames).mockResolvedValue({
    season: 2026,
    week: 16,
    count: 1,
    games: [
      {
        game_id: 'NE_BUF',
        season: 2026,
        week: 16,
        home_team: 'BUF',
        away_team: 'NE',
        home_score: null,
        away_score: null,
        winner: null,
        point_spread_result: null,
        total_points: null,
        game_date: '2026-12-20',
        game_time: '13:00'
      }
    ]
  });
  vi.mocked(fetchNewsFeed).mockResolvedValue([
    {
      doc_id: 'n1',
      title: 'Allen limited Friday, expected to play',
      source: 'rotowire',
      url: 'https://example.com/a',
      published_at: '2026-12-19T15:00:00Z',
      sentiment: null,
      category: null,
      player_id: '00-1',
      player_name: 'Josh Allen',
      team: 'BUF',
      is_ruled_out: false,
      is_inactive: false,
      is_questionable: false,
      is_suspended: false,
      is_returning: false,
      body_snippet: null,
      event_flags: [],
      summary: null
    }
  ]);
  myWeek.mockReset();
});

describe('TeamDecisions', () => {
  it('disconnected: weekday focus + connect prompt, no personal or league details', async () => {
    renderAt();
    expect(await screen.findByText('Connect a league')).toBeInTheDocument();
    expect(screen.getByTestId('decision-focus')).toHaveAttribute('data-focus', 'final-decisions');
    expect(myWeek).not.toHaveBeenCalled();
    expect(screen.queryByText(/secret-handle|Needs attention|FAAB/i)).toBeNull();
  });

  it('one league: switcher facts, attention by urgency, moves, roster news and a lock override', async () => {
    localStorage.setItem(CONNECTED_LEAGUES_KEY, JSON.stringify([league('L1', 'Mantis')]));
    myWeek.mockResolvedValue(busyWeek());
    renderAt();

    const attention = await screen.findByRole('region', { name: 'Needs attention' });
    const titles = within(attention)
      .getAllByRole('listitem')
      .map((li) => li.textContent ?? '');
    expect(titles[0]).toMatch(/Inactive starter.*Tee Higgins is Out/);
    expect(titles[titles.length - 1]).toMatch(/Waiver opportunity/);

    // Switcher: lineup status, lock from BUF's 1 PM kickoff, explicit gaps.
    expect(screen.getByText('1 inactive starter')).toBeInTheDocument();
    expect(await screen.findByText('Sun 1:00 PM ET')).toBeInTheDocument();
    expect(screen.getByText('deadline not available')).toBeInTheDocument();
    expect(screen.getAllByText('not available').length).toBeGreaterThan(0);
    // Only one league -> not a switch.
    expect(screen.queryByRole('button', { pressed: true })).toBeNull();

    // A 1 PM lock 4h away overrides the Sunday default.
    expect(screen.getByTestId('decision-focus')).toHaveAttribute('data-reason', 'lock');

    expect(screen.getByTestId('move-lineup-change')).toHaveTextContent('+13.0 proj');
    expect(screen.getByTestId('move-waiver-f1')).toHaveTextContent(/Alternative: Hold/);

    const news = await screen.findByRole('region', { name: 'News affecting my teams' });
    expect(await within(news).findByText('Allen limited Friday, expected to play')).toBeInTheDocument();
    expect(within(news).getByText('Josh Allen')).toBeInTheDocument();
  });

  it('multiple leagues: switching changes the selected league, a failed league stays isolated', async () => {
    localStorage.setItem(
      CONNECTED_LEAGUES_KEY,
      JSON.stringify([league('L1', 'Mantis'), league('L2', 'La Liga')])
    );
    myWeek.mockImplementation(async (id) => {
      if (id === 'L2') throw new Error('boom');
      return quietWeek();
    });
    renderAt();

    const tabs = await screen.findAllByRole('button', { pressed: false });
    expect(screen.getByRole('button', { pressed: true })).toHaveTextContent('Mantis');
    expect(await screen.findByTestId('no-action')).toBeInTheDocument();

    fireEvent.click(tabs.find((t) => t.textContent?.includes('La Liga'))!);
    expect(await screen.findByText(/Couldn’t load La Liga/)).toBeInTheDocument();
    expect(screen.getByRole('button', { pressed: true })).toHaveTextContent('La Liga');
    // Mantis still reports its own status on the switcher.
    expect(screen.getByText('Lineup optimal')).toBeInTheDocument();
  });

  it('stale: old fetch and an old-season league are labelled', async () => {
    localStorage.setItem(
      CONNECTED_LEAGUES_KEY,
      JSON.stringify([league('L1', 'Mantis'), league('L0', 'Old League', '2025')])
    );
    myWeek.mockResolvedValue(quietWeek());
    renderAt(new Date(Date.now() + 60 * 60 * 1000));
    expect(await screen.findByText('Stale')).toBeInTheDocument();
    expect(screen.getByText('2025 season')).toBeInTheDocument();
  });

  it('empty: a missing weekly board shows the API message, no moves', async () => {
    localStorage.setItem(CONNECTED_LEAGUES_KEY, JSON.stringify([league('L1', 'Mantis')]));
    myWeek.mockResolvedValue(
      quietWeek({
        mode: 'preseason',
        week: null,
        changes: null,
        optimal_starters: [],
        bench: [],
        waiver_targets: [],
        message: 'Weekly projections are not published yet.'
      })
    );
    renderAt();
    expect(await screen.findByTestId('weekly-unavailable')).toHaveTextContent(
      'Weekly projections are not published yet.'
    );
    expect(screen.queryByRole('region', { name: 'Recommended moves' })).toBeNull();
    expect(screen.getByText('Weekly board not available')).toBeInTheDocument();
  });

  it('no action needed: explicit holds for lineup and waivers', async () => {
    localStorage.setItem(CONNECTED_LEAGUES_KEY, JSON.stringify([league('L1', 'Mantis')]));
    myWeek.mockResolvedValue(quietWeek());
    renderAt();
    expect(await screen.findByTestId('no-action')).toBeInTheDocument();
    expect(screen.getByTestId('move-lineup-hold')).toHaveTextContent('Hold your lineup');
    expect(screen.getByTestId('move-waiver-hold')).toHaveTextContent(
      /Hold — none of the 1 free agent checked/
    );
  });

  it('a swap whose game has kicked off is not shown as an actionable gain', async () => {
    localStorage.setItem(CONNECTED_LEAGUES_KEY, JSON.stringify([league('L1', 'Mantis')]));
    myWeek.mockResolvedValue(busyWeek());
    vi.mocked(fetchGames).mockResolvedValue({
      season: 2026,
      week: 16,
      count: 1,
      games: [
        {
          game_id: 'PIT_CIN',
          season: 2026,
          week: 16,
          home_team: 'CIN',
          away_team: 'PIT',
          home_score: null,
          away_score: null,
          winner: null,
          point_spread_result: null,
          total_points: null,
          game_date: '2026-12-17',
          game_time: '20:15'
        }
      ]
    });
    renderAt();
    const card = await screen.findByTestId('move-lineup-change');
    await waitFor(() => expect(card).toHaveTextContent(/Not actionable: 1 player already locked/));
    expect(card).not.toHaveTextContent('+13.0 proj');
    expect(card).toHaveTextContent('gain n/a');
  });

  it('fetches My Week for the league’s own season, keyed by it', async () => {
    localStorage.setItem(
      CONNECTED_LEAGUES_KEY,
      JSON.stringify([league('L1', 'Mantis'), league('L0', 'Old League', '2025')])
    );
    myWeek.mockResolvedValue(quietWeek());
    renderAt();
    await waitFor(() => expect(myWeek).toHaveBeenCalledTimes(2));
    expect(myWeek).toHaveBeenCalledWith('L1', 'U1', 2026);
    expect(myWeek).toHaveBeenCalledWith('L0', 'U1', 2025);
  });

  it('selecting a league moves the advisor focus to it and its week/basis', async () => {
    sessionStorage.clear();
    sessionStorage.setItem(
      'nfl.advisorFocus',
      JSON.stringify({ league_id: 'OTHER', week: 3, player: 'Josh Allen' })
    );
    localStorage.setItem(
      CONNECTED_LEAGUES_KEY,
      JSON.stringify([league('L1', 'Mantis'), league('L2', 'La Liga')])
    );
    myWeek.mockImplementation(async (id) => quietWeek({ league_id: id, week: id === 'L2' ? 15 : 16 }));
    renderAt();
    const focus = () => JSON.parse(sessionStorage.getItem('nfl.advisorFocus') ?? '{}');
    await waitFor(() => expect(focus()).toMatchObject({ league_id: 'L1', week: 16 }));
    expect(focus().player).toBeUndefined();

    const tabs = await screen.findAllByRole('button', { pressed: false });
    fireEvent.click(tabs.find((t) => t.textContent?.includes('La Liga'))!);
    await waitFor(() => expect(focus()).toMatchObject({ league_id: 'L2', week: 15 }));
  });
});

describe('useNow', () => {
  afterEach(() => vi.useRealTimers());

  it('advances every minute in production and stays fixed when a clock is injected', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-20T14:00:00Z'));
    const live = renderHook(() => useNow());
    const fixed = renderHook(() => useNow(NOW));
    expect(live.result.current.toISOString()).toBe('2026-12-20T14:00:00.000Z');
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(live.result.current.toISOString()).toBe('2026-12-20T14:01:00.000Z');
    expect(fixed.result.current).toBe(NOW);
  });
});
