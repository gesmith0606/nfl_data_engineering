import { describe, expect, it } from 'vitest';
import { buildRosterIndex, type RosterEntry } from '@/lib/alerts/assemble';
import type { MyWeekPlayer, MyWeekResponse } from '@/lib/nfl/types';
import {
  advisorHref,
  availabilityByLeague,
  beneficiaryAvailability,
  eventKind,
  findCloseCalls,
  isOpportunity,
  parsePlayerIds,
  rosteredLeagues,
  shortNameKey,
  startSitHref
} from '../player-changes';

const entry = (leagueId: string, name: string): RosterEntry => ({
  playerId: 'sl-1',
  playerName: name,
  position: 'RB',
  team: 'DET',
  leagueId,
  leagueName: `League ${leagueId}`
});
const LEAGUES = [
  { league_id: 'A', league_name: 'League A' },
  { league_id: 'B', league_name: 'League B' }
];
const gibbs = { player_id: 'g1', player_name: 'Jahmyr Gibbs', subject_type: 'player' };

describe('events and opportunities', () => {
  it('picks the most significant supported event', () => {
    expect(eventKind(['Questionable', 'Ruled Out'])).toBe('ruled_out');
    expect(eventKind(['Usage Drop'])).toBe('other');
  });
  it('only a bound player with a vacating event is an opportunity', () => {
    expect(isOpportunity(gibbs, ['Ruled Out'])).toBe(true);
    expect(isOpportunity(gibbs, ['Questionable'])).toBe(false);
    expect(isOpportunity({ ...gibbs, player_id: null }, ['Ruled Out'])).toBe(false);
    expect(isOpportunity({ ...gibbs, subject_type: 'team' }, ['Ruled Out'])).toBe(false);
  });
});

describe('roster scoping', () => {
  it('a disconnected visitor matches nothing', () => {
    expect(rosteredLeagues(gibbs, buildRosterIndex([]))).toEqual([]);
  });
  it('rostered in one league, unknown/free in another', () => {
    const index = buildRosterIndex([entry('A', 'Jahmyr Gibbs')]);
    const free = { B: new Set(['jahmyr gibbs']) };
    const rows = availabilityByLeague(gibbs, LEAGUES, index, free);
    expect(rows.map((r) => r.status)).toEqual(['rostered', 'free_agent']);
  });
  it('not on my roster is not claimed as free without pool evidence', () => {
    const rows = availabilityByLeague(gibbs, LEAGUES, buildRosterIndex([]), {});
    expect(rows.map((r) => r.status)).toEqual(['unknown', 'unknown']);
  });
});

const p = (name: string, pos: string, pts: number | null, extra = {}): MyWeekPlayer => ({
  sleeper_player_id: name,
  player_name: name,
  position: pos,
  team: 'X',
  projected_points: pts,
  floor: null,
  ceiling: null,
  injury_status: null,
  is_bye_week: false,
  is_out: false,
  ...extra
});
const week = (starters: MyWeekPlayer[], bench: MyWeekPlayer[]): MyWeekResponse =>
  ({
    mode: 'weekly',
    optimal_starters: starters.map((s) => ({ ...s, slot: 'FLEX' })),
    bench
  }) as unknown as MyWeekResponse;

describe('beneficiary identity (Gold abbreviated name vs Sleeper full name)', () => {
  it('keys Gold and Sleeper names alike on initial + last name + team + position', () => {
    expect(shortNameKey('R.White', 'TB', 'RB')).toBe(shortNameKey('Rachaad White', 'TB', 'RB'));
    expect(shortNameKey('A.St. Brown', 'DET', 'WR')).toBe(shortNameKey('Amon-Ra St. Brown', 'DET', 'WR'));
    expect(shortNameKey('D.Moore', 'CHI', 'WR')).toBe(shortNameKey('D.J. Moore', 'CHI', 'WR'));
    expect(shortNameKey('K.Walker', 'SEA', 'RB')).toBe(shortNameKey('Kenneth Walker III', 'SEA', 'RB'));
    expect(shortNameKey('P.Nacua', 'LA', 'WR')).toBe(shortNameKey('Puka Nacua', 'LAR', 'WR'));
    expect(shortNameKey('R.White', 'TB', 'RB')).not.toBe(shortNameKey('Rachaad White', 'NO', 'RB'));
    expect(shortNameKey('R.White', null, 'RB')).toBe('');
  });

  it('finds an abbreviated beneficiary on the roster, and never claims "not rostered" without a match', () => {
    const index = buildRosterIndex([
      { playerId: 'sl-9', playerName: 'Rachaad White', position: 'RB', team: 'TB', leagueId: 'A', leagueName: 'League A' }
    ]);
    const ben = { player_id: '00-0038', player_name: 'R.White', team: 'TB', position: 'RB' };
    expect(beneficiaryAvailability(ben, LEAGUES, index, {}, {}).map((r) => r.status)).toEqual([
      'rostered',
      'not_checked'
    ]);
    const fa = { B: new Set([shortNameKey('Rachaad White', 'TB', 'RB')]) };
    expect(beneficiaryAvailability(ben, LEAGUES, index, {}, fa)[1].status).toBe('free_agent');
  });
});

describe('findCloseCalls', () => {
  it('flags a bench player within the gap, ignores Out/missing projections', () => {
    const w = week(
      [p('S1', 'WR', 12), p('S2', 'RB', 20)],
      [p('B1', 'WR', 11.2), p('B2', 'RB', 8), p('B3', 'WR', null), p('B4', 'TE', 9, { is_out: true })]
    );
    const calls = findCloseCalls('A', 'League A', w);
    expect(calls).toHaveLength(1);
    expect(calls[0].starter.player_name).toBe('S1');
    expect(calls[0].gap).toBeCloseTo(0.8);
  });
  it('preseason mode yields none', () => {
    expect(findCloseCalls('A', 'L', { ...week([], []), mode: 'preseason' })).toEqual([]);
  });
});

describe('links', () => {
  it('builds Advisor and Start/Sit hrefs', () => {
    expect(advisorHref('Who now?')).toBe('/dashboard/advisor?q=Who+now%3F');
    expect(startSitHref(['a', '', 'b'])).toBe('/dashboard/start-sit?players=a%2Cb');
    expect(startSitHref([''])).toBe('/dashboard/start-sit');
    expect(parsePlayerIds('a,b,,c,d,e')).toEqual(['a', 'b', 'c', 'd']);
    expect(parsePlayerIds('a,b,a')).toEqual(['a', 'b']);
  });
});
