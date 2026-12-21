import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { WaiverHistory, WaiverReviewTable, WaiverReviewView, bidLabel } from '../waiver-review-view';
import { fetchWaiverPlayerDetail, fetchWaiverReview } from '../../api';
import type { ClaimRow, HistoryResponse, HistoryRow, WaiverReviewResponse } from '../../api';
import type { ConnectedLeague } from '@/lib/nfl/types';

vi.mock('../../api', () => ({
  fetchWaiverReview: vi.fn(),
  fetchWaiverPlayerDetail: vi.fn(),
  fetchWaiverHistory: vi.fn()
}));

const LEAGUE: ConnectedLeague = {
  league_id: '123',
  league_name: 'Test League',
  season: '2026',
  user_id: 'U1',
  username: 'me',
  roster_positions: ['QB'],
  scoring_format_label: 'PPR',
  connected_at: '2026-12-01'
};

const UNAVAILABLE = { available: false, reason: 'not modelled' };

function claim(priority: number, name: string, extra: Partial<ClaimRow> = {}): ClaimRow {
  return {
    priority,
    add: {
      sleeper_player_id: `P${priority}`,
      player_name: name,
      position: 'RB',
      team: 'TB',
      projected_points: 12,
      floor: 6,
      ceiling: 18.5,
      injury_status: null,
      is_bye_week: false
    },
    role: null,
    role_source: null,
    drop: {
      sleeper_player_id: 'D1',
      player_name: 'Bench Guy',
      position: 'WR',
      team: 'NYJ',
      projected_points: 2,
      floor: null,
      ceiling: null,
      injury_status: null,
      is_bye_week: false
    },
    drop_reason: 'weakest_bench',
    drop_basis: 'weekly_projection',
    drop_dynasty_value: null,
    drop_dynasty_rank: null,
    drop_consequence: 'Lowest projected value on your bench.',
    lineup_gain: 3.5,
    bid: { state: 'unavailable', amount: null, reason: 'no model' },
    confidence: UNAVAILABLE,
    competition: UNAVAILABLE,
    alternatives: [],
    shares_drop_with: [],
    conditional_note: null,
    ...extra
  };
}

const REVIEW: WaiverReviewResponse = {
  league_id: '123',
  user_id: 'U1',
  season: 2026,
  week: 15,
  mode: 'weekly',
  message: null,
  unavailable_reason: null,
  retryable: false,
  review_only_note: 'Review only. GIQ never files claims.',
  win_probability: { available: false, reason: 'No calibrated curve.' },
  dynasty_values: null,
  budget: {
    waiver_type: 'faab',
    faab_budget: 100,
    faab_used: 30,
    faab_left: 70,
    waiver_priority: null
  },
  room_bids: {
    available: true,
    reason: null,
    weeks_observed: [1, 2],
    n: 4,
    median: 8,
    p75: 12,
    max: 40,
    label: 'Observed winning bids, not a bid recommendation.'
  },
  teams: [],
  claims: [
    claim(1, 'Rachaad White'),
    claim(2, 'Romeo Doubs', {
      conditional_note: 'Shares the drop of #1: it can only process if those claims fail.'
    })
  ],
  shared_drops: [{ sleeper_player_id: 'D1', player_name: 'Bench Guy', priorities: [1, 2] }]
};

describe('bidLabel', () => {
  it('keeps $0, pass and unavailable pricing distinct', () => {
    const labels = [
      bidLabel({ state: 'zero', amount: 0, reason: '' }),
      bidLabel({ state: 'pass', amount: null, reason: '' }),
      bidLabel({ state: 'unavailable', amount: null, reason: '' }),
      bidLabel({ state: 'amount', amount: 7, reason: '' })
    ];
    expect(labels).toEqual(['$0 bid', 'Pass', 'Pricing unavailable', '$7']);
  });
});

describe('WaiverReviewTable', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows budget, observed room bids, shared drops and honest unavailable fields', () => {
    render(<WaiverReviewTable data={REVIEW} league={LEAGUE} />);
    expect(screen.getByText('$70')).toBeInTheDocument();
    expect(screen.getByText(/Median \$8 · p75 \$12/)).toBeInTheDocument();
    expect(screen.getByText(/not a bid recommendation/)).toBeInTheDocument();
    expect(screen.getByText(/Bench Guy is the drop for claims #1, #2/)).toBeInTheDocument();
    expect(screen.getAllByText('Pricing unavailable')).toHaveLength(2);
    expect(screen.getAllByText('Unavailable').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/Shares the drop of #1/)).toBeInTheDocument();
    expect(screen.getByText(/Win probability: not shown/)).toBeInTheDocument();
  });

  it('expanding a row loads detail and labels missing sections', async () => {
    vi.mocked(fetchWaiverPlayerDetail).mockResolvedValue({
      sleeper_player_id: 'P1',
      season: 2026,
      week: 15,
      news: [],
      news_unavailable: 'No dated articles.',
      usage: [],
      usage_unavailable: 'No games played.',
      upcoming: [{ week: 15, opponent: 'NO', home_away: 'home' }],
      upcoming_unavailable: null,
      expected_duration: { available: false, reason: 'No duration model.' },
      competing_roster_needs: {
        available: false,
        reason: 'Rival needs not modelled.'
      }
    });
    render(<WaiverReviewTable data={REVIEW} league={LEAGUE} />);
    fireEvent.click(screen.getAllByRole('button', { name: /expand/i })[0]);
    expect(await screen.findByText(/No dated articles/)).toBeInTheDocument();
    expect(screen.getByText(/No games played/)).toBeInTheDocument();
    expect(screen.getByText('Wk 15 vs NO')).toBeInTheDocument();
    expect(screen.getByText(/No duration model/)).toBeInTheDocument();
    expect(screen.getByText(/Rival needs not modelled/)).toBeInTheDocument();
    expect(fetchWaiverPlayerDetail).toHaveBeenCalledWith('123', 'U1', 'P1', 15);
  });
});

describe('WaiverReviewTable in a dynasty league', () => {
  it('labels the drop with its FantasyCalc value and rank', () => {
    const data: WaiverReviewResponse = {
      ...REVIEW,
      dynasty_values: {
        available: true,
        source: 'FantasyCalc dynasty market value',
        fetched_at: '2026-12-20',
        reason: null
      },
      claims: [
        claim(1, 'Rachaad White', {
          drop_reason: 'lowest_dynasty_value',
          drop_basis: 'dynasty_value',
          drop_dynasty_value: 500,
          drop_dynasty_rank: 400
        })
      ],
      shared_drops: []
    };
    render(<WaiverReviewTable data={data} league={LEAGUE} />);
    expect(screen.getByText('FantasyCalc value 500 · rank #400')).toBeInTheDocument();
    expect(
      screen.getByText(/drops are chosen on FantasyCalc dynasty market value \(fetched 2026-12-20\)/)
    ).toBeInTheDocument();
  });

  it('proposes no drop and no gain when dynasty values are unavailable', () => {
    const data: WaiverReviewResponse = {
      ...REVIEW,
      dynasty_values: {
        available: false,
        source: 'FantasyCalc dynasty market value',
        fetched_at: null,
        reason: 'FantasyCalc values could not be loaded, so no drop is proposed.'
      },
      claims: [
        claim(1, 'Rachaad White', {
          drop: null,
          drop_reason: 'dynasty_values_unavailable',
          drop_basis: null,
          lineup_gain: null
        })
      ],
      shared_drops: []
    };
    render(<WaiverReviewTable data={data} league={LEAGUE} />);
    expect(screen.getByText('Drop not proposed: dynasty values unavailable')).toBeInTheDocument();
    expect(screen.getByText(/could not be loaded, so no drop is proposed/)).toBeInTheDocument();
    // Lineup gain + confidence both read Unavailable; no number is shown.
    expect(screen.queryByText('+3.5')).not.toBeInTheDocument();
  });
});

function hrow(add: string, extra: Partial<HistoryRow>): HistoryRow {
  return {
    week: 7,
    priority: 1,
    add,
    original_advice: null,
    manager_edit: null,
    submitted: null,
    outcome_kind: 'unknown',
    result: '',
    result_detail: null,
    winner_bid: null,
    rival_bids: [],
    ...extra
  };
}

describe('WaiverHistory', () => {
  it('separates stages and keeps unknown outcomes apart', () => {
    const data: HistoryResponse = {
      league_id: '123',
      season: 2026,
      available: true,
      reason: null,
      decisions: [
        hrow('Uncontested Guy', {
          outcome_kind: 'won_uncontested',
          original_advice: { source: 'archived', model_bid: 3 },
          manager_edit: { bid: 5 },
          submitted: { bid: 5 }
        }),
        hrow('Lost Guy', {
          outcome_kind: 'lost_bid',
          submitted: { bid: 10 },
          winner_bid: 25
        }),
        hrow('Fallback Guy', { outcome_kind: 'invalidated_fallback' })
      ],
      unknown_outcomes: [hrow('Pending Guy', { outcome_kind: 'unknown' })]
    };
    render(<WaiverHistory data={data} />);
    expect(screen.getByText('Won, uncontested')).toBeInTheDocument();
    expect(screen.getByText('Lost the bid')).toBeInTheDocument();
    expect(screen.getByText('winner $25')).toBeInTheDocument();
    expect(screen.getByText('Fallback invalidated')).toBeInTheDocument();
    expect(screen.getByText('source: archived · model bid: 3')).toBeInTheDocument();
    expect(screen.getByText('Unknown outcomes (1)')).toBeInTheDocument();
    expect(screen.getByText('Outcome unknown')).toBeInTheDocument();
  });

  it('an unrecognised outcome shows the raw result, never "won uncontested"', () => {
    const data: HistoryResponse = {
      league_id: '123',
      season: 2026,
      available: true,
      reason: null,
      decisions: [
        hrow('Ledger Guy', {
          outcome_kind: 'won_competition_unknown' as HistoryRow['outcome_kind'],
          result: 'WON (competition not observed)'
        }),
        hrow('Blank Guy', { outcome_kind: 'something_new' as HistoryRow['outcome_kind'], result: '' })
      ],
      unknown_outcomes: []
    };
    render(<WaiverHistory data={data} />);
    expect(screen.getByText('WON (competition not observed)')).toBeInTheDocument();
    expect(screen.getByText('Outcome not recognised')).toBeInTheDocument();
    expect(screen.queryByText('Won, uncontested')).not.toBeInTheDocument();
  });

  it('renders the reason when history is not available', () => {
    render(
      <WaiverHistory
        data={{
          league_id: '1',
          season: 2026,
          available: false,
          reason: 'Private claim history is not enabled on this server.',
          decisions: [],
          unknown_outcomes: []
        }}
      />
    );
    expect(screen.getByText(/not enabled on this server/)).toBeInTheDocument();
  });
});

describe('WaiverReviewView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it('a disconnected visitor gets a connect prompt and no data request', () => {
    render(<WaiverReviewView />);
    expect(screen.getByText(/Connect a Sleeper league/)).toBeInTheDocument();
    expect(fetchWaiverReview).not.toHaveBeenCalled();
  });

  it('loads the connected league and keeps the review-only note visible', async () => {
    localStorage.setItem('nfl.connectedLeagues', JSON.stringify([LEAGUE]));
    vi.mocked(fetchWaiverReview).mockResolvedValue(REVIEW);
    render(<WaiverReviewView />);
    await waitFor(() => expect(fetchWaiverReview).toHaveBeenCalledWith('123', 'U1', 2026));
    expect(await screen.findByText('Review only. GIQ never files claims.')).toBeInTheDocument();
    expect(screen.getByText('Rachaad White')).toBeInTheDocument();
  });

  it('the league selector moves the advisor focus to the league and week on screen', async () => {
    const other = { ...LEAGUE, league_id: '456', league_name: 'Other League' };
    localStorage.setItem('nfl.connectedLeagues', JSON.stringify([LEAGUE, other]));
    sessionStorage.setItem(
      'nfl.advisorFocus',
      JSON.stringify({ league_id: '123', week: 9, player: 'Josh Allen' })
    );
    vi.mocked(fetchWaiverReview).mockImplementation(async (id: string) => ({
      ...REVIEW,
      league_id: id,
      week: id === '456' ? 14 : 15
    }));
    render(<WaiverReviewView />);
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem('nfl.advisorFocus') ?? '{}')).toMatchObject({
        league_id: '123',
        week: 15
      })
    );
    fireEvent.change(screen.getByLabelText('League'), { target: { value: '456' } });
    await waitFor(() => {
      const focus = JSON.parse(sessionStorage.getItem('nfl.advisorFocus') ?? '{}');
      expect(focus.league_id).toBe('456');
      expect(focus.week).toBe(14);
      expect(focus.player).toBeUndefined();
    });
  });
});
