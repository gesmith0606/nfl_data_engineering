import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { NuqsTestingAdapter } from 'nuqs/adapters/testing';
import { GameResultsGrid } from '../index';
import { fetchCurrentWeek, fetchGames, fetchGameSeasons } from '@/lib/nfl/api';
import type { GamesResponse, GameSeasonsResponse } from '@/lib/nfl/types';

// vi.mock is hoisted — factory must be self-contained.
vi.mock('@/lib/nfl/api', () => ({
  fetchGames: vi.fn(),
  fetchGameSeasons: vi.fn(),
  fetchCurrentWeek: vi.fn(),
  ApiError: class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  }
}));

/** Mimics a real weekly slate — several games, not just one — so a
 *  regression that silently drops rows (e.g. an accidental slice/filter/
 *  early-return in the query or render path) shows up as a failing count
 *  assertion instead of passing on a single-game fixture. */
function buildGame(
  away: string,
  home: string,
  awayScore: number,
  homeScore: number
): GamesResponse['games'][number] {
  return {
    game_id: `2025_01_${away}_${home}`,
    season: 2025,
    week: 1,
    home_team: home,
    away_team: away,
    home_score: homeScore,
    away_score: awayScore,
    winner: awayScore > homeScore ? away : home,
    point_spread_result: null,
    total_points: awayScore + homeScore,
    game_date: '2025-09-07',
    game_time: '13:00'
  };
}

const GAMES: GamesResponse = {
  season: 2025,
  week: 1,
  count: 4,
  games: [
    buildGame('BAL', 'KC', 27, 20),
    buildGame('ARI', 'NO', 23, 13),
    buildGame('DAL', 'PHI', 19, 24),
    buildGame('CIN', 'CLE', 17, 16)
  ]
};

const SEASONS: GameSeasonsResponse = {
  seasons: [
    { season: 2025, game_count: 272, has_player_stats: true },
    { season: 2026, game_count: 200, has_player_stats: true }
  ]
};

function renderGrid(searchParams?: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <NuqsTestingAdapter searchParams={searchParams}>
        <GameResultsGrid />
      </NuqsTestingAdapter>
    </QueryClientProvider>
  );
}

describe('GameResultsGrid (P1 dashboard/games regression, 2026-08-01)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchGames).mockResolvedValue(GAMES);
    vi.mocked(fetchGameSeasons).mockResolvedValue(SEASONS);
    vi.mocked(fetchCurrentWeek).mockResolvedValue({
      season: 2025,
      week: 1,
      source: 'schedule'
    });
  });

  it('renders real game results once the query settles instead of hanging behind the loading skeleton', async () => {
    renderGrid();

    // Confirmed final scores appear — not the skeleton, not an empty void.
    expect(await screen.findByText('BAL')).toBeInTheDocument();
    expect(screen.getByText('KC')).toBeInTheDocument();
    expect(screen.getByText('27')).toBeInTheDocument();
    expect(screen.getByText('20')).toBeInTheDocument();
  });

  it('renders one card per game returned by the API — not just the first', async () => {
    renderGrid();

    await screen.findByText('BAL');

    const cards = document.querySelectorAll('[data-game-id]');
    expect(cards).toHaveLength(GAMES.games.length);
    expect(
      Array.from(cards).map((c) => c.getAttribute('data-game-id')).sort()
    ).toEqual(GAMES.games.map((g) => g.game_id).sort());
  });

  describe('default slate (what is actually displayed)', () => {
    const slate = (season: number, week: number, scored: boolean) => ({
      season,
      week,
      count: 1,
      games: [
        {
          ...buildGame('BAL', 'KC', 27, 20),
          game_id: `${season}_W${week}`,
          season,
          week,
          home_score: scored ? 20 : null,
          away_score: scored ? 27 : null,
          winner: scored ? 'BAL' : null,
          total_points: scored ? 47 : null
        }
      ]
    });
    /** Weeks listed in `scored` have results, every other week is unplayed. */
    const serve = (scored: number[], fail: number[] = []) =>
      vi.mocked(fetchGames).mockImplementation(async (s: number, w: number) => {
        if (fail.includes(w)) throw new Error('boom');
        return slate(s, w, scored.includes(w));
      });
    const shown = () =>
      Array.from(document.querySelectorAll('[data-game-id]')).map((c) =>
        c.getAttribute('data-game-id')
      );

    it('current week has scores: shows it', async () => {
      vi.mocked(fetchCurrentWeek).mockResolvedValue({ season: 2026, week: 15, source: 'schedule' });
      serve([15, 14]);
      renderGrid();
      await screen.findByText('BAL');
      expect(shown()).toEqual(['2026_W15']);
    });

    it('current week has none yet: steps back one week', async () => {
      vi.mocked(fetchCurrentWeek).mockResolvedValue({ season: 2026, week: 15, source: 'schedule' });
      serve([14]);
      renderGrid();
      await screen.findByText('BAL');
      expect(shown()).toEqual(['2026_W14']);
    });

    it('opening day stays on week 1', async () => {
      vi.mocked(fetchCurrentWeek).mockResolvedValue({ season: 2026, week: 1, source: 'schedule' });
      serve([]);
      renderGrid();
      await screen.findByText('BAL');
      expect(shown()).toEqual(['2026_W1']);
    });

    it('January rollover: week 18 of the NFL season, not the calendar year', async () => {
      vi.mocked(fetchCurrentWeek).mockResolvedValue({ season: 2026, week: 18, source: 'schedule' });
      serve([18]);
      renderGrid();
      await screen.findByText('BAL');
      expect(shown()).toEqual(['2026_W18']);
    });

    it('current-week endpoint down: walks back from week 18 to the latest scored week', async () => {
      vi.mocked(fetchCurrentWeek).mockRejectedValue(new Error('down'));
      serve([15, 14, 13]);
      renderGrid();
      await screen.findByText('BAL');
      expect(shown()).toEqual(['2026_W15']);
      // 18, 17, 16 empty, 15 scored: four probes, no more.
      expect(vi.mocked(fetchGames).mock.calls.map((c) => c[1])).toEqual([18, 17, 16, 15]);
    });

    it('current-week endpoint down and nothing scored: bounded probes, then still leaves loading', async () => {
      vi.mocked(fetchCurrentWeek).mockRejectedValue(new Error('down'));
      serve([]);
      renderGrid();
      await screen.findByText('BAL');
      expect(vi.mocked(fetchGames).mock.calls.length).toBeLessThanOrEqual(9);
    });

    it('current-week endpoint down and no season list: unavailable with retry, not a skeleton', async () => {
      vi.mocked(fetchCurrentWeek).mockRejectedValue(new Error('down'));
      vi.mocked(fetchGameSeasons).mockResolvedValue({ seasons: [] });
      renderGrid();
      expect(await screen.findByText('Unable to load scores')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
      expect(fetchGames).not.toHaveBeenCalled();
    });

    it('current-week endpoint and season list both fail: unavailable with retry', async () => {
      vi.mocked(fetchCurrentWeek).mockRejectedValue(new Error('down'));
      vi.mocked(fetchGameSeasons).mockRejectedValue(new Error('down'));
      renderGrid();
      expect(await screen.findByText('Unable to load scores')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
    });

    it('failed score probe is an error with retry, not a silent step back', async () => {
      vi.mocked(fetchCurrentWeek).mockResolvedValue({ season: 2026, week: 15, source: 'schedule' });
      serve([14], [15]);
      renderGrid();
      expect(await screen.findByText('Unable to load scores')).toBeInTheDocument();
      expect(shown()).toEqual([]);
      // Retry succeeds once the feed is back.
      serve([15]);
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
      await screen.findByText('BAL');
      expect(shown()).toEqual(['2026_W15']);
    });
  });

  it('keeps an explicit URL selection over the default', async () => {
    vi.mocked(fetchCurrentWeek).mockResolvedValue({ season: 2026, week: 15, source: 'schedule' });
    renderGrid('?season=2025&week=3');
    await screen.findByText('BAL');
    expect(fetchGames).toHaveBeenCalledWith(2025, 3);
    expect(fetchGames).not.toHaveBeenCalledWith(2026, 15);
  });
});
