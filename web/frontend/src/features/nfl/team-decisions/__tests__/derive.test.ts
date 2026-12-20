import { describe, it, expect } from 'vitest';
import type { GameResult, NewsItem } from '@/lib/nfl/types';
import { newsForRoster, nextLock, summarizeLeague } from '../derive';
import { busyWeek, quietWeek } from './fixtures';

describe('summarizeLeague', () => {
  it('orders needs-attention by urgency: inactive, status, close call, waiver', () => {
    const s = summarizeLeague(busyWeek());
    expect(s.attention.map((a) => a.kind)).toEqual([
      'inactive',
      'status',
      'close-call',
      'waiver'
    ]);
    expect(s.attention[0].title).toBe('Tee Higgins is Out');
    expect(s.attention[0].detail).toMatch(/still in your set lineup/i);
    expect(s.lineupTone).toBe('alert');
    expect(s.lineupStatus).toBe('1 inactive starter');
  });

  it('flags a bench player within 1 pt of an eligible starter as a close call', () => {
    const close = summarizeLeague(busyWeek()).attention.find((a) => a.kind === 'close-call')!;
    // Spears (RB, 12.4) vs Wilson at FLEX (13.0): RB is FLEX-eligible.
    expect(close.title).toBe('Close call at FLEX: Garrett Wilson vs Tyjae Spears');
    expect(close.href).toBe('/dashboard/start-sit');
  });

  it('proposes the lineup change and the best waiver upgrade with evidence and alternatives', () => {
    const [lineup, waiver] = summarizeLeague(busyWeek()).moves;
    expect(lineup.hold).toBe(false);
    expect(lineup.projectedChange).toBe(13);
    expect(lineup.action).toBe('Start Garrett Wilson (FLEX); bench Tee Higgins');
    expect(lineup.alternatives[0]).toMatch(/Hold the current lineup \(60\.0 pts\)/);
    expect(waiver.hold).toBe(false);
    expect(waiver.projectedChange).toBe(2);
    expect(waiver.action).toMatch(/^Add Jauan Jennings .* over Garrett Wilson at FLEX$/);
    expect(waiver.uncertainty).toContain('10.0–21.0');
    expect(waiver.alternatives.at(-1)).toMatch(/^Hold/);
    expect(waiver.evidence.join(' ')).toMatch(/bid.*not in this data/i);
  });

  it('says hold explicitly when nothing should change (no-action state)', () => {
    const s = summarizeLeague(quietWeek());
    expect(s.attention).toEqual([]);
    expect(s.lineupStatus).toBe('Lineup optimal');
    expect(s.moves.map((m) => [m.id, m.hold])).toEqual([
      ['lineup-hold', true],
      ['waiver-hold', true]
    ]);
  });

  it('never fabricates a weekly answer when the board is missing', () => {
    const s = summarizeLeague(
      quietWeek({ mode: 'preseason', week: null, changes: null, optimal_starters: [], bench: [], waiver_targets: [] })
    );
    expect(s.weekly).toBe(false);
    expect(s.lineupTone).toBe('unknown');
    expect(s.moves).toEqual([]);
    expect(s.attention).toEqual([]);
  });

  it('reports a missing range as not available, not zero', () => {
    const w = busyWeek();
    w.waiver_targets[0] = { ...w.waiver_targets[0], floor: null, ceiling: null };
    expect(summarizeLeague(w).moves[1].uncertainty).toContain('range not available');
  });
});

describe('nextLock', () => {
  const game = (home: string, away: string, day: string, time: string): GameResult => ({
    game_id: `${away}_${home}`,
    season: 2026,
    week: 16,
    home_team: home,
    away_team: away,
    home_score: null,
    away_score: null,
    winner: null,
    point_spread_result: null,
    total_points: null,
    game_date: day,
    game_time: time
  });
  const games = [
    game('KC', 'DEN', '2026-12-19', '16:30'),
    game('BUF', 'NE', '2026-12-20', '13:00'),
    game('LA', 'SF', '2026-12-21', '20:15')
  ];

  it('returns the earliest future kickoff involving my starters, aliasing LAR to LA', () => {
    const now = new Date('2026-12-20T12:00:00Z');
    expect(nextLock(games, ['BUF', 'LAR'], now)!.toISOString()).toBe('2026-12-20T18:00:00.000Z');
    expect(nextLock(games, ['LAR'], now)!.toISOString()).toBe('2026-12-22T01:15:00.000Z');
  });

  it('ignores past kickoffs and teams not in my lineup', () => {
    const now = new Date('2026-12-20T12:00:00Z');
    expect(nextLock(games, ['KC'], now)).toBeNull();
    expect(nextLock(games, ['DAL'], now)).toBeNull();
  });
});

describe('newsForRoster', () => {
  const item = (over: Partial<NewsItem>): NewsItem => ({
    doc_id: null,
    title: 't',
    source: 'rss',
    url: null,
    published_at: null,
    sentiment: null,
    category: null,
    player_id: null,
    player_name: null,
    team: null,
    is_ruled_out: false,
    is_inactive: false,
    is_questionable: false,
    is_suspended: false,
    is_returning: false,
    body_snippet: null,
    event_flags: [],
    summary: null,
    ...over
  });
  const roster = [{ name: 'Puka Nacua', position: 'WR', team: 'LA' }, { name: 'Kenneth Walker III', position: 'RB', team: 'SEA' }];

  it('keeps player-subject stories about rostered players, newest first, deduped', () => {
    const out = newsForRoster(
      [
        item({ doc_id: 'a', player_name: 'Puka Nacua', published_at: '2026-12-18T10:00:00Z' }),
        item({ doc_id: 'b', player_name: 'Kenneth Walker', published_at: '2026-12-19T10:00:00Z' }),
        item({ doc_id: 'a', player_name: 'Puka Nacua', published_at: '2026-12-18T10:00:00Z' }),
        item({ doc_id: 'c', player_name: 'Puka Nacua', subject_type: 'coach' }),
        item({ doc_id: 'd', player_name: 'Someone Else' })
      ],
      roster
    );
    expect(out.map((n) => n.item.doc_id)).toEqual(['b', 'a']);
    expect(out[0].player.name).toBe('Kenneth Walker III');
  });
});
