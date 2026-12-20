import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { PlayerNewsLens } from '../player-news-lens';
import {
  fetchCurrentWeek,
  fetchLeagueOverview,
  fetchLeagueWaivers,
  fetchNewsFeed,
  fetchPlayerImpact
} from '@/lib/nfl/api';
import { CONNECTED_LEAGUES_KEY } from '@/lib/nfl/connected-leagues';

vi.mock('@/lib/nfl/api', () => ({
  fetchCurrentWeek: vi.fn(),
  fetchLeagueOverview: vi.fn(),
  fetchLeagueWaivers: vi.fn(),
  fetchNewsFeed: vi.fn(),
  fetchPlayerImpact: vi.fn()
}));

const item = (over: Record<string, unknown>) => ({
  doc_id: 'd',
  title: 'Headline',
  source: 'rss_espn',
  published_at: '2026-12-17T12:00:00+00:00',
  player_id: 'g1',
  player_name: 'Jahmyr Gibbs',
  team: 'DET',
  subject_type: 'player',
  event_flags: ['Ruled Out'],
  ...over
});
const FEED = [
  item({ doc_id: '1', title: 'Gibbs ruled out' }),
  item({ doc_id: '2', title: 'Other ruled out', player_id: 'o1', player_name: 'Other Guy' }),
  item({ doc_id: '3', title: 'Team news', player_id: null, player_name: null, subject_type: 'team' })
];
const LEAGUE = {
  league_id: 'A', league_name: 'League A', season: '2026', user_id: 'u1',
  username: 'u', roster_positions: [], scoring_format_label: 'PPR', connected_at: ''
};
const pt = (points: number, as_of: string) => ({ points, as_of });
const change = (id: string, name: string, before: unknown, after: unknown) => ({
  player_id: id, player_name: name, team: 'DET', position: 'RB', before, after
});

function renderLens(lens: 'mine' | 'opportunities') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <PlayerNewsLens lens={lens} season={2026} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  (fetchCurrentWeek as any).mockResolvedValue({ season: 2026, week: 15, source: 'schedule' });
  (fetchNewsFeed as any).mockResolvedValue(FEED);
  (fetchLeagueOverview as any).mockResolvedValue({
    user_roster: [{ sleeper_player_id: 's1', player_name: 'Jahmyr Gibbs', position: 'RB', team: 'DET' }]
  });
  (fetchLeagueWaivers as any).mockResolvedValue({ targets: [] });
});

describe('My Players', () => {
  it('shows a connect prompt, and never fetches rosters, when disconnected', async () => {
    renderLens('mine');
    expect(await screen.findByText('Connect a league to see your players')).toBeTruthy();
    expect(screen.queryByText('Gibbs ruled out')).toBeNull();
    expect(fetchLeagueOverview).not.toHaveBeenCalled();
  });

  it('shows only rostered players with league tag and a known beneficiary', async () => {
    localStorage.setItem(CONNECTED_LEAGUES_KEY, JSON.stringify([LEAGUE]));
    (fetchPlayerImpact as any).mockResolvedValue({
      impact_status: 'estimated', reason: null, week: 15,
      subject: change('g1', 'Jahmyr Gibbs', pt(15, '2026-12-16T10:00:00+00:00'), pt(0, '2026-12-18T10:00:00+00:00')),
      beneficiary: change('b1', 'Backup Back', pt(6, '2026-12-16T10:00:00+00:00'), pt(12.5, '2026-12-18T10:00:00+00:00')),
      beneficiary_basis: 'Best-projected teammate at the same position on our latest board.'
    });
    renderLens('mine');
    expect(await screen.findByText('Gibbs ruled out')).toBeTruthy();
    expect(screen.queryByText('Other ruled out')).toBeNull();
    expect(screen.getByText(/League A/)).toBeTruthy();
    expect(screen.getByText('On your roster', { exact: false })).toBeTruthy();
    await waitFor(() => expect(screen.getByText(/Backup Back \(RB, DET\)/)).toBeTruthy());
    expect(screen.getByText(/15\.0 → 0\.0/)).toBeTruthy();
    expect(screen.getByText(/6\.0 → 12\.5/)).toBeTruthy();
    expect(screen.getAllByText(/Dec 16, 10:00 AM UTC/).length).toBe(2);
    const links = screen.getAllByRole('link').map((a) => a.getAttribute('href'));
    expect(links.some((h) => h?.startsWith('/dashboard/start-sit?players=g1%2Cb1'))).toBe(true);
    expect(links.some((h) => h?.startsWith('/dashboard/advisor?q='))).toBe(true);
  });
});

describe('Opportunities', () => {
  it('says impact is not estimated rather than inventing a number', async () => {
    (fetchPlayerImpact as any).mockResolvedValue({
      impact_status: 'not_estimated', reason: 'No projection board has been generated since this story.',
      week: 15, subject: change('g1', 'Jahmyr Gibbs', null, null), beneficiary: null, beneficiary_basis: null
    });
    renderLens('opportunities');
    expect(await screen.findByText('Gibbs ruled out')).toBeTruthy();
    expect(screen.getByText('Other ruled out')).toBeTruthy();
    expect(screen.queryByText('Team news')).toBeNull(); // team subject is not a player opportunity
    await waitFor(() =>
      expect(screen.getAllByText(/Impact not yet estimated\. No projection board/).length).toBe(2)
    );
    expect(screen.queryByText(/→/)).toBeNull();
  });

  it('shows a beneficiary free in one league and rostered in none', async () => {
    localStorage.setItem(CONNECTED_LEAGUES_KEY, JSON.stringify([LEAGUE]));
    (fetchLeagueWaivers as any).mockResolvedValue({
      targets: [{ player_name: 'Backup Back' }]
    });
    (fetchPlayerImpact as any).mockResolvedValue({
      impact_status: 'not_estimated', reason: 'x', week: 15,
      subject: change('g1', 'Jahmyr Gibbs', null, null),
      beneficiary: change('b1', 'Backup Back', null, null),
      beneficiary_basis: 'basis'
    });
    renderLens('opportunities');
    await waitFor(() => expect(screen.getAllByText(/Free agent/).length).toBeGreaterThan(0));
  });
});
