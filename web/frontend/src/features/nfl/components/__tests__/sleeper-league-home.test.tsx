import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { SleeperLeagueView } from '../sleeper-league-view';
import {
  fetchLeagueCapabilities,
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
  fetchLeagueCapabilities: vi.fn(() => Promise.resolve([])),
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

describe('LeagueHome — shared decision provenance and capabilities', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    vi.mocked(fetchLeagueDraftPrep).mockResolvedValue(null as never);
    vi.mocked(fetchLeagueRosterReport).mockImplementation((id: string) =>
      Promise.resolve(report(id, id === '111' ? 'Josh Allen' : 'Lamar Jackson'))
    );
    vi.mocked(fetchLeagueMyWeek).mockImplementation((id: string) =>
      Promise.resolve(myWeek(id, id === '111' ? 'alpha week' : 'bravo week'))
    );
  });

  const BASIS = {
    key: 'abcabcabcabc',
    platform: 'sleeper',
    league_id: '111',
    season: 2026,
    week: 15,
    scoring_format_label: 'Full PPR (league)',
    scoring_hash: 'aaaaaaaaaaaa',
    roster_snapshot: 'bbbbbbbbbbbb',
    source: 'weekly_board',
    decision_rule: 'rule',
    board_file: 'projections_ppr_20261215_093000.parquet',
    data_timestamp: '2026-12-15T09:30:00',
    missing_inputs: ['projection:S10'],
    fallback_reason: 'No half-PPR board for this week; used the ppr board.'
  };

  it('shows where the weekly waiver answer came from', async () => {
    connect(LEAGUE_A);
    vi.mocked(fetchLeagueWaivers).mockResolvedValue({
      league_id: '111',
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
      targets: [],
      basis: BASIS
    } as WaiversResponse);
    render(<SleeperLeagueView />);
    await screen.findByText('alpha week');
    openTab('Waiver Targets');
    expect(await screen.findByText(/published 2026-12-15 09:30/)).toBeInTheDocument();
    expect(screen.getByText(/1 of your players has no weekly projection/)).toBeInTheDocument();
    expect(screen.getByText(/used the ppr board/)).toBeInTheDocument();
    // The advisor now carries this league and the result it saw.
    const focus = JSON.parse(sessionStorage.getItem('nfl.advisorFocus') ?? '{}');
    expect(focus.league_id).toBe('111');
    expect(focus.basis.key).toBe('abcabcabcabc');
  });

  it('opening Waiver Targets writes its own week with the basis, replacing a historical week', async () => {
    connect(LEAGUE_A);
    sessionStorage.setItem(
      'nfl.advisorFocus',
      JSON.stringify({ league_id: '111', week: 9, basis: { ...BASIS, key: 'old', week: 9 } })
    );
    vi.mocked(fetchLeagueWaivers).mockResolvedValue({
      league_id: '111',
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
      targets: [],
      basis: BASIS
    } as WaiversResponse);
    render(<SleeperLeagueView />);
    await screen.findByText('alpha week');
    openTab('Waiver Targets');
    await screen.findByText(/published 2026-12-15 09:30/);
    const focus = JSON.parse(sessionStorage.getItem('nfl.advisorFocus') ?? '{}');
    expect(focus.week).toBe(15);
    expect(focus.basis.key).toBe('abcabcabcabc');
  });

  it('a season-long waiver answer clears the weekly focus', async () => {
    connect(LEAGUE_A);
    sessionStorage.setItem(
      'nfl.advisorFocus',
      JSON.stringify({ league_id: '111', week: 9, basis: { ...BASIS, key: 'old', week: 9 } })
    );
    vi.mocked(fetchLeagueWaivers).mockResolvedValue({
      league_id: '111',
      user_id: 'U1',
      horizon: 'season',
      mode: 'season',
      season: 2026,
      week: null,
      position: null,
      message: null,
      unavailable_reason: null,
      retryable: false,
      roster_positions: [],
      targets: [],
      basis: null
    } as WaiversResponse);
    render(<SleeperLeagueView />);
    await screen.findByText('alpha week');
    openTab('Waiver Targets');
    await waitFor(() => {
      const focus = JSON.parse(sessionStorage.getItem('nfl.advisorFocus') ?? '{}');
      expect(focus.league_id).toBe('111');
      expect(focus.week).toBeUndefined();
      expect(focus.basis).toBeUndefined();
    });
  });

  it('lists unsupported features and unknown demand explicitly', async () => {
    connect(LEAGUE_A);
    vi.mocked(fetchLeagueCapabilities).mockResolvedValue([
      {
        platform: 'sleeper',
        capabilities: [
          { feature: 'transaction_history', status: 'unsupported', detail: 'Not loaded.' },
          { feature: 'competition_demand', status: 'unknown', detail: 'Never zero.' }
        ]
      }
    ]);
    render(<SleeperLeagueView />);
    await screen.findByText('alpha week');
    expect(await screen.findByText('Transaction history:')).toBeInTheDocument();
    expect(screen.getByText('Not supported')).toBeInTheDocument();
    expect(screen.getByText('Rival demand:')).toBeInTheDocument();
    expect(screen.getByText('Unknown')).toBeInTheDocument();
  });

  it('switching leagues moves the advisor focus and drops the old result', async () => {
    connect(LEAGUE_A, LEAGUE_B);
    sessionStorage.setItem(
      'nfl.advisorFocus',
      JSON.stringify({ league_id: '111', week: 15, basis: BASIS, player: 'Josh Allen' })
    );
    render(<SleeperLeagueView />);
    await screen.findByText('alpha week');
    fireEvent.click(screen.getByRole('button', { name: 'Bravo League' }));
    await screen.findByText('bravo week');
    const focus = JSON.parse(sessionStorage.getItem('nfl.advisorFocus') ?? '{}');
    expect(focus.league_id).toBe('222');
    expect(focus.basis).toBeUndefined();
    expect(focus.week).toBeUndefined();
  });
});
