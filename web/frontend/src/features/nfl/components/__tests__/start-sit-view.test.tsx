import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { currentWeekQueryOptions } from '@/features/nfl/api/queries';
import { toolSeason } from '@/lib/nfl/season';
import { StartSitView } from '../start-sit-view';
import { fetchCurrentWeek, fetchRosRankings, fetchStartSitCompare } from '@/lib/nfl/api';
import type {
  CurrentWeekResponse,
  RosResponse,
  ToolsCompareResponse
} from '@/lib/nfl/types';

vi.mock('@/lib/nfl/api', () => ({
  fetchCurrentWeek: vi.fn(),
  fetchRosRankings: vi.fn(),
  fetchStartSitCompare: vi.fn()
}));

const CURRENT_WEEK: CurrentWeekResponse = { season: 2025, week: 3, source: 'schedule' };

const ROS: RosResponse = {
  season: 2025,
  from_week: 3,
  weeks_remaining: 15,
  scoring_format: 'half_ppr',
  players: [
    {
      player_id: 'P1',
      player_name: 'Christian McCaffrey',
      team: 'SF',
      position: 'RB',
      ros_points: 220,
      projected_season_points: 300,
      vorp: 80,
      position_rank: 1
    },
    {
      player_id: 'P2',
      player_name: 'Josh Jacobs',
      team: 'GB',
      position: 'RB',
      ros_points: 150,
      projected_season_points: 210,
      vorp: 40,
      position_rank: 8
    }
  ]
};

// Recommended player (P1) has a clear projection edge (18.0 vs 12.0) plus
// floor/ceiling and opp-rank data, so the verdict banner should render the
// point advantage and every "why" factor.
const COMPARE: ToolsCompareResponse = {
  season: 2025,
  week: 3,
  scoring_format: 'half_ppr',
  reason: 'Start McCaffrey — clear projection edge with a safer floor.',
  players: [
    {
      player_id: 'P1',
      player_name: 'Christian McCaffrey',
      team: 'SF',
      position: 'RB',
      projected_points: 18,
      projected_floor: 12,
      projected_ceiling: 24,
      injury_status: null,
      opp_rank_vs_position: 28,
      ros_points: 220,
      recommended: true
    },
    {
      player_id: 'P2',
      player_name: 'Josh Jacobs',
      team: 'GB',
      position: 'RB',
      projected_points: 12,
      projected_floor: 8,
      projected_ceiling: 16,
      injury_status: null,
      opp_rank_vs_position: 5,
      ros_points: 150,
      recommended: false
    }
  ]
};

function renderStartSit(compare: ToolsCompareResponse | null = COMPARE) {
  const client = new QueryClient({
    // staleTime: Infinity keeps the seeded cache entries fresh so no
    // background refetch flips isFetching mid-assertion.
    defaultOptions: { queries: { retry: false, staleTime: Infinity } }
  });
  // Seed the caches the picker depends on so the autocomplete interaction is
  // fully synchronous — async mock resolution raced the fireEvent flow and
  // flaked under a loaded parallel suite run.
  client.setQueryData(currentWeekQueryOptions().queryKey, CURRENT_WEEK);
  client.setQueryData(['nfl', 'ros', toolSeason(CURRENT_WEEK.season)], ROS);
  // Also seed the compare result for the P1+P2 pick sequence the tests use,
  // so the verdict renders synchronously once both players are picked.
  if (compare) client.setQueryData(
    [
      'nfl',
      'start-sit',
      toolSeason(CURRENT_WEEK.season),
      CURRENT_WEEK.week,
      ['P1', 'P2']
    ],
    compare
  );
  return render(
    <QueryClientProvider client={client}>
      <StartSitView />
    </QueryClientProvider>
  );
}

async function pickTwoPlayers() {
  renderStartSit();
  const input = await screen.findByPlaceholderText('Add 2-4 players to compare...');

  fireEvent.change(input, { target: { value: 'Christian' } });
  fireEvent.click(await screen.findByText('Christian McCaffrey'));

  fireEvent.change(input, { target: { value: 'Josh' } });
  fireEvent.click(await screen.findByText('Josh Jacobs'));
}

describe('StartSitView verdict + why breakdown (market-gap redesign, 2026-08)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchCurrentWeek).mockResolvedValue(CURRENT_WEEK);
    vi.mocked(fetchRosRankings).mockResolvedValue(ROS);
    vi.mocked(fetchStartSitCompare).mockResolvedValue(COMPARE);
  });

  it('shows the point advantage over the runner-up, not a confidence %', async () => {
    await pickTwoPlayers();

    await screen.findByText('+6.0 pts');
    expect(screen.getByText('over Josh Jacobs')).toBeInTheDocument();
    expect(screen.queryByText(/confidence|%/i)).not.toBeInTheDocument();
  });

  it('renders the why-breakdown factors backing the verdict', async () => {
    await pickTwoPlayers();

    await screen.findByText('Floor (downside)');
    expect(screen.queryByText('Projection edge')).not.toBeInTheDocument();
    expect(screen.getByText('Matchup (opp rank)')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getAllByText('Christian McCaffrey').length).toBeGreaterThan(0)
    );
  });
});

describe('StartSitView with missing projections', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchCurrentWeek).mockResolvedValue(CURRENT_WEEK);
    vi.mocked(fetchRosRankings).mockResolvedValue(ROS);
  });

  async function pickWith(seed: ToolsCompareResponse) {
    renderStartSit(seed);
    const input = await screen.findByPlaceholderText('Add 2-4 players to compare...');
    fireEvent.change(input, { target: { value: 'Christian' } });
    fireEvent.click(await screen.findByText('Christian McCaffrey'));
    fireEvent.change(input, { target: { value: 'Josh' } });
    fireEvent.click(await screen.findByText('Josh Jacobs'));
  }

  it('shows an Active player as healthy, and flags only a real injury status', async () => {
    const [p1, p2] = COMPARE.players;
    await pickWith({
      ...COMPARE,
      players: [
        { ...p1, injury_status: 'Active' },
        { ...p2, injury_status: 'Questionable' }
      ]
    });

    await screen.findByText('Questionable');
    expect(screen.getByText('Healthy')).toBeInTheDocument();
    expect(screen.queryByText('Active')).not.toBeInTheDocument();
  });

  it('names the missing player and keeps the valid row', async () => {
    await pickWith({
      ...COMPARE,
      reason: 'No comparison: a projection is missing.',
      players: [{ ...COMPARE.players[0], recommended: false }],
      missing_player_ids: ['P2']
    });

    await screen.findByText(/No week 3 projection for Josh Jacobs/);
    expect(screen.getByText(/No comparison: a projection is missing/)).toBeInTheDocument();
    expect(screen.getByText('18.0')).toBeInTheDocument();
    expect(screen.queryByText('Recommended starter')).not.toBeInTheDocument();
    expect(screen.queryByText(/published yet/)).not.toBeInTheDocument();
  });

  it('shows the unpublished copy only for a 404', async () => {
    vi.mocked(fetchStartSitCompare).mockRejectedValue(
      Object.assign(new Error('nope'), { status: 404 })
    );
    await pickWith(null as unknown as ToolsCompareResponse);

    await screen.findByText(/published yet/);
    expect(screen.queryByText(/season starts/)).not.toBeInTheDocument();
  });
});
