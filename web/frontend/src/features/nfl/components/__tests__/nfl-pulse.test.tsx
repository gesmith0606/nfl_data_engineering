import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { NflPulse } from '../nfl-pulse';
import {
  fetchCurrentWeek,
  fetchMostAdded,
  fetchSeasonLeaders,
  fetchTopStories
} from '@/lib/nfl/api';
import { CONNECTED_LEAGUES_KEY } from '@/lib/nfl/connected-leagues';
import type { TopStory } from '@/lib/nfl/types';

vi.mock('@/lib/nfl/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/nfl/api')>()),
  fetchCurrentWeek: vi.fn(),
  fetchTopStories: vi.fn(),
  fetchMostAdded: vi.fn(),
  fetchSeasonLeaders: vi.fn(),
  isNotFoundError: () => true
}));
// My Teams has its own tests; here only its presence and position matter.
vi.mock('../team-decisions', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../team-decisions')>()),
  TeamDecisions: () => <div data-testid='my-teams' />
}));

const HOUR = 60 * 60 * 1000;
const ago = (hours: number) => new Date(Date.now() - hours * HOUR).toISOString();

const story = (n: number, over: Partial<TopStory> = {}): TopStory => ({
  doc_id: `d${n}`,
  title: `Story ${n}`,
  source: 'pft',
  url: `https://example.com/${n}`,
  published_at: ago(n),
  sentiment: -0.9,
  category: 'injury',
  player_id: `00-${n}`,
  player_name: `Player ${n}`,
  team: 'BUF',
  is_ruled_out: true,
  is_inactive: false,
  is_questionable: false,
  is_suspended: false,
  is_returning: false,
  body_snippet: null,
  event_flags: ['Usage Boost'],
  summary: null,
  story_score: 1,
  ...over
});

const added = (n: number, over: Partial<Record<string, unknown>> = {}) => ({
  player_id: `00-9${n}`,
  player_name: `Adder ${n}`,
  team: 'SEA',
  position: 'RB',
  adds: 1000 * (20 - n),
  ...over
});

const leader = (n: number) => ({
  player_id: `00-7${n}`,
  player_name: `Leader ${n}`,
  team: 'DET',
  position: 'RB',
  total_fantasy_points: 400 - n,
  games_played: 13,
  ppg: 27.24,
  best_week: 45.7,
  worst_week: 13.4
});

function renderPulse() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <NflPulse />
    </QueryClientProvider>
  );
  return client;
}

const section = (name: string) => screen.getByRole('region', { name });

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  vi.mocked(fetchCurrentWeek).mockResolvedValue({ season: 2026, week: 16, source: 'schedule' });
  vi.mocked(fetchTopStories).mockResolvedValue({
    window: 'week',
    as_of: ago(0),
    story_count: 1,
    stories: [story(1)]
  });
  vi.mocked(fetchMostAdded).mockResolvedValue({
    source: 'sleeper',
    lookback_hours: 24,
    fetched_at: ago(5),
    players: [added(1)]
  });
  vi.mocked(fetchSeasonLeaders).mockImplementation(async (season, scoring, position) => ({
    season,
    scoring_format: scoring,
    position: position ?? null,
    through_week: 15,
    leaders: [leader(1)]
  }));
});

describe('NflPulse', () => {
  it('shows the NFL week and season at the top', async () => {
    renderPulse();
    expect(screen.getByRole('heading', { level: 1, name: 'NFL Pulse' })).toBeInTheDocument();
    expect(await screen.findByText(/2026 season · Week 16/)).toBeInTheDocument();
  });

  it('lists five stories, one per player, without the keyword-rule labels', async () => {
    vi.mocked(fetchTopStories).mockResolvedValue({
      window: 'week',
      as_of: ago(0),
      story_count: 8,
      stories: [
        story(1),
        story(2, { player_id: '00-1', title: 'Same player again' }),
        story(3, { source: 'rss', url: 'https://www.cbssports.com/x' }),
        story(4),
        story(5),
        story(6),
        story(7),
        story(8)
      ]
    });
    renderPulse();
    const stories = section('Top stories');
    const first = await within(stories).findByRole('link', { name: /Story 1/ });
    expect(first).toHaveAttribute('href', 'https://example.com/1');
    expect(within(stories).queryByText('Same player again')).not.toBeInTheDocument();
    expect(within(stories).getAllByRole('link', { name: /Story/ })).toHaveLength(5);
    expect(within(stories).getByText('cbssports.com')).toBeInTheDocument();
    expect(within(stories).queryByText('Usage Boost')).not.toBeInTheDocument();
    expect(within(stories).queryByText('▼')).not.toBeInTheDocument();
    expect(fetchTopStories).toHaveBeenCalledWith('week', 12);
  });

  it('shows Sleeper add counts, their age, and that the list is partial', async () => {
    vi.mocked(fetchMostAdded).mockResolvedValue({
      source: 'sleeper',
      lookback_hours: 24,
      fetched_at: ago(5),
      players: [
        added(1, { adds: 452025 }),
        added(2, { player_id: null, player_name: 'Rookie Passer' }),
        added(3, { player_name: 'Some Kicker', position: 'K' }),
        ...Array.from({ length: 9 }, (_, i) => added(i + 4))
      ]
    });
    renderPulse();
    const adds = section('Most added');
    expect(await within(adds).findByText('452,025')).toBeInTheDocument();
    expect(within(adds).getByRole('link', { name: 'Adder 1' })).toHaveAttribute(
      'href',
      '/dashboard/players/00-91'
    );
    // Nowhere to go: no id (a rookie), or a kicker, who has no player page.
    for (const name of ['Rookie Passer', 'Some Kicker']) {
      expect(within(adds).getByText(name)).toBeInTheDocument();
      expect(within(adds).queryByRole('link', { name })).not.toBeInTheDocument();
    }
    expect(within(adds).getByText(/5 hours ago/)).toBeInTheDocument();
    expect(within(adds).getByText(/Partial list/)).toBeInTheDocument();
    expect(within(adds).queryByText('Out of date')).not.toBeInTheDocument();

    expect(within(adds).queryByText('Adder 12')).not.toBeInTheDocument();
    fireEvent.click(within(adds).getByRole('button', { name: 'Show all 12' }));
    expect(within(adds).getByText('Adder 12')).toBeInTheDocument();
  });

  it('flags an add snapshot that is more than 36 hours old', async () => {
    vi.mocked(fetchMostAdded).mockResolvedValue({
      source: 'sleeper',
      lookback_hours: 24,
      fetched_at: ago(50),
      players: [added(1)]
    });
    renderPulse();
    expect(await within(section('Most added')).findByText('Out of date')).toBeInTheDocument();
  });

  it('labels leaders with the last week included and follows the filters', async () => {
    renderPulse();
    const leaders = section('Season leaders');
    expect(await within(leaders).findByRole('link', { name: 'Leader 1' })).toHaveAttribute(
      'href',
      '/dashboard/players/00-71'
    );
    expect(within(leaders).getByText(/through week 15/)).toBeInTheDocument();
    expect(fetchSeasonLeaders).toHaveBeenLastCalledWith(2026, 'half_ppr', undefined, 25);

    fireEvent.click(within(leaders).getByRole('button', { name: 'PPR' }));
    fireEvent.click(within(leaders).getByRole('button', { name: 'RB' }));
    await waitFor(() =>
      expect(fetchSeasonLeaders).toHaveBeenLastCalledWith(2026, 'ppr', 'RB', 25)
    );
    expect(screen.getByText(/leaders in PPR/)).toBeInTheDocument();
    // The player page opens in the scoring the list was in.
    expect(await within(leaders).findByRole('link', { name: 'Leader 1' })).toHaveAttribute(
      'href',
      '/dashboard/players/00-71?scoring=ppr'
    );
  });

  it('does not call missing leader data an unplayed season', async () => {
    vi.mocked(fetchSeasonLeaders).mockRejectedValue(new Error('404'));
    renderPulse();
    const leaders = section('Season leaders');
    expect(await within(leaders).findByText(/unavailable right now/)).toBeInTheDocument();
    expect(within(leaders).queryByText(/No completed week/)).not.toBeInTheDocument();
  });

  it('keeps what it has when a background refresh fails', async () => {
    const client = renderPulse();
    await screen.findByRole('link', { name: /Story 1/ });
    await screen.findByText('Adder 1');
    vi.mocked(fetchTopStories).mockRejectedValue(new Error('down'));
    vi.mocked(fetchMostAdded).mockRejectedValue(new Error('down'));
    await act(() => client.refetchQueries());
    await act(() => new Promise((r) => setTimeout(r, 20)));
    expect(screen.getByRole('link', { name: /Story 1/ })).toBeInTheDocument();
    expect(screen.getByText('Adder 1')).toBeInTheDocument();
    expect(screen.queryByText(/unavailable right now/)).not.toBeInTheDocument();
  });

  it('keeps the other sections usable when one source fails', async () => {
    vi.mocked(fetchMostAdded).mockRejectedValue(new Error('down'));
    renderPulse();
    expect(
      await within(section('Most added')).findByText(/unavailable right now/)
    ).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: /Story 1/ })).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: 'Leader 1' })).toBeInTheDocument();
  });

  it('says so when there is nothing to show', async () => {
    vi.mocked(fetchTopStories).mockResolvedValue({
      window: 'week',
      as_of: ago(0),
      story_count: 0,
      stories: []
    });
    vi.mocked(fetchMostAdded).mockResolvedValue({
      source: 'sleeper',
      lookback_hours: 24,
      fetched_at: null,
      players: []
    });
    renderPulse();
    expect(await screen.findByText('No stories in the past 7 days.')).toBeInTheDocument();
    expect(await screen.findByText('No add counts have been captured yet.')).toBeInTheDocument();
  });

  it('puts My Teams above the feed only when a league is connected', async () => {
    localStorage.setItem(
      CONNECTED_LEAGUES_KEY,
      JSON.stringify([
        {
          league_id: 'L1',
          league_name: 'Home league',
          season: '2026',
          user_id: 'U1',
          username: 'x',
          roster_positions: [],
          scoring_format_label: 'Half PPR',
          connected_at: '2026-09-01T00:00:00Z'
        }
      ])
    );
    renderPulse();
    const teams = await screen.findByTestId('my-teams');
    expect(
      teams.compareDocumentPosition(section('Top stories')) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it('gives a visitor the NFL view first and the connect prompt after it', async () => {
    renderPulse();
    const teams = await screen.findByTestId('my-teams');
    expect(
      teams.compareDocumentPosition(section('Season leaders')) & Node.DOCUMENT_POSITION_PRECEDING
    ).toBeTruthy();
  });
});
