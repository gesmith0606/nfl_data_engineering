import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { SleeperLeagueView } from '../sleeper-league-view';
import {
  fetchLeagueRosterReport,
  fetchLeagueWaivers,
  fetchLeagueDraftPrep,
  fetchLeagueMyWeek
} from '@/lib/nfl/api';
import type {
  ConnectedLeague,
  MyWeekResponse,
  RosterReportResponse,
  WaiversResponse
} from '@/lib/nfl/types';

// P1 item 4 — league tabs isolate their loading errors, and a league switch
// never shows the previous league's results.

vi.mock('@/components/ui/infobar', () => ({
  useInfobar: () => ({ setContent: vi.fn() })
}));

vi.mock('@/lib/nfl/api', () => ({
  sleeperLogin: vi.fn(),
  fetchLeagueOverview: vi.fn(),
  fetchLeagueRosterReport: vi.fn(),
  fetchLeagueWaivers: vi.fn(),
  fetchLeagueDraftPrep: vi.fn(),
  fetchLeagueMyWeek: vi.fn()
}));

function league(id: string, name: string, scoring: string): ConnectedLeague {
  return {
    league_id: id,
    league_name: name,
    season: '2026',
    user_id: 'U1',
    username: 'george',
    roster_positions: ['QB', 'RB', 'WR', 'TE', 'FLEX', 'BN'],
    scoring_format_label: scoring,
    connected_at: '2026-12-01T00:00:00Z'
  };
}

const LEAGUE_A = league('111', 'Alpha League', 'Full PPR (league)');
const LEAGUE_B = league('222', 'Bravo League', 'Half PPR (league)');

function report(leagueId: string, starter: string): RosterReportResponse {
  return {
    league_id: leagueId,
    user_id: 'U1',
    roster_size: 1,
    roster_format: 'standard',
    starters: [
      {
        slot: 'QB',
        player_name: starter,
        position: 'QB',
        team: 'BUF',
        projected_season_points: 300
      }
    ],
    bench: [],
    drop_candidates: [],
    unmatched_player_ids: []
  } as unknown as RosterReportResponse;
}

function myWeek(leagueId: string, message: string): MyWeekResponse {
  return {
    league_id: leagueId,
    user_id: 'U1',
    season: 2026,
    week: null,
    mode: 'preseason',
    message,
    scoring_format_label: '',
    roster_positions: [],
    optimal_starters: [],
    bench: [],
    changes: null,
    waiver_targets: [],
    unmatched_player_ids: []
  } as unknown as MyWeekResponse;
}

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function connect(...leagues: ConnectedLeague[]) {
  localStorage.setItem('nfl.connectedLeagues', JSON.stringify(leagues));
}

function openTab(name: string) {
  const trigger = screen.getByRole('tab', { name });
  // Radix tabs activate on mousedown (pointer) or click (keyboard path).
  fireEvent.mouseDown(trigger, { button: 0 });
  fireEvent.click(trigger);
}

describe('LeagueHome — isolated loading errors', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.mocked(fetchLeagueDraftPrep).mockResolvedValue(null as never);
  });

  it('a failed waiver request leaves the roster report visible', async () => {
    connect(LEAGUE_A);
    vi.mocked(fetchLeagueRosterReport).mockResolvedValue(report('111', 'Josh Allen'));
    vi.mocked(fetchLeagueMyWeek).mockResolvedValue(myWeek('111', 'alpha week'));
    vi.mocked(fetchLeagueWaivers).mockRejectedValue(new Error('500 boom'));

    render(<SleeperLeagueView />);
    await screen.findByText('alpha week');

    openTab('Waiver Targets');
    expect(await screen.findByText(/Failed to load waiver targets: 500 boom/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();

    openTab('Roster Report');
    expect(await screen.findByText('Josh Allen')).toBeInTheDocument();
    expect(screen.queryByText(/Failed to load waiver targets/)).not.toBeInTheDocument();
  });

  it('a failed roster report keeps My Week and its tabs usable', async () => {
    connect(LEAGUE_A);
    vi.mocked(fetchLeagueRosterReport).mockRejectedValue(new Error('503 projections'));
    vi.mocked(fetchLeagueMyWeek).mockResolvedValue(myWeek('111', 'alpha week'));

    render(<SleeperLeagueView />);
    // My Week owns its fetch: it still renders despite the report failure.
    expect(await screen.findByText('alpha week')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Waiver Targets' })).toBeInTheDocument();

    openTab('Roster Report');
    expect(
      await screen.findByText(/Failed to load the roster report: 503 projections/)
    ).toBeInTheDocument();
  });
});

describe('LeagueHome — league switch never shows stale results', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.mocked(fetchLeagueDraftPrep).mockResolvedValue(null as never);
  });

  it('ignores the previous league responses that land after a switch', async () => {
    connect(LEAGUE_A, LEAGUE_B);
    const reportA = deferred<RosterReportResponse>();
    const weekA = deferred<MyWeekResponse>();
    vi.mocked(fetchLeagueRosterReport).mockImplementation((id: string) =>
      id === '111' ? reportA.promise : Promise.resolve(report('222', 'Lamar Jackson'))
    );
    vi.mocked(fetchLeagueMyWeek).mockImplementation((id: string) =>
      id === '111' ? weekA.promise : Promise.resolve(myWeek('222', 'bravo week'))
    );

    render(<SleeperLeagueView />);
    await waitFor(() => expect(fetchLeagueRosterReport).toHaveBeenCalledWith('111', 'U1', 2026));

    // Switch to Bravo while Alpha's requests are still in flight.
    fireEvent.click(screen.getByRole('button', { name: 'Bravo League' }));
    expect(await screen.findByText('bravo week')).toBeInTheDocument();

    // Alpha's answers arrive late — they must not replace Bravo's.
    await act(async () => {
      reportA.resolve(report('111', 'Josh Allen'));
      weekA.resolve(myWeek('111', 'alpha week'));
    });
    expect(screen.queryByText('alpha week')).not.toBeInTheDocument();

    openTab('Roster Report');
    expect(await screen.findByText('Lamar Jackson')).toBeInTheDocument();
    expect(screen.queryByText('Josh Allen')).not.toBeInTheDocument();
  });

  it('a failure in one league does not carry over to the next', async () => {
    connect(LEAGUE_A, LEAGUE_B);
    vi.mocked(fetchLeagueRosterReport).mockImplementation((id: string) =>
      id === '111'
        ? Promise.resolve(report('111', 'Josh Allen'))
        : Promise.resolve(report('222', 'Lamar Jackson'))
    );
    vi.mocked(fetchLeagueMyWeek).mockImplementation((id: string) =>
      id === '111' ? Promise.resolve(myWeek('111', 'alpha week')) : Promise.resolve(myWeek('222', 'bravo week'))
    );
    vi.mocked(fetchLeagueWaivers).mockImplementation((id: string) =>
      id === '111'
        ? Promise.reject(new Error('alpha waivers down'))
        : Promise.resolve({
            league_id: '222',
            user_id: 'U1',
            horizon: 'week',
            mode: 'weekly',
            season: 2026,
            week: 15,
            position: null,
            message: null,
            unavailable_reason: null,
            retryable: false,
            roster_positions: [],
            targets: []
          } as WaiversResponse)
    );

    render(<SleeperLeagueView />);
    await screen.findByText('alpha week');
    openTab('Waiver Targets');
    await screen.findByText(/alpha waivers down/);

    fireEvent.click(screen.getByRole('button', { name: 'Bravo League' }));
    // The remounted home starts on My Week for Bravo, with no Alpha error.
    expect(await screen.findByText('bravo week')).toBeInTheDocument();
    expect(screen.queryByText(/alpha waivers down/)).not.toBeInTheDocument();
    openTab('Waiver Targets');
    expect(await screen.findByText(/Week 15/)).toBeInTheDocument();
    expect(screen.queryByText(/alpha waivers down/)).not.toBeInTheDocument();
  });
});
