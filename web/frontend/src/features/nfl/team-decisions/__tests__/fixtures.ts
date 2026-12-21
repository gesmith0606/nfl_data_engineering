import type { MyWeekPlayer, MyWeekResponse, MyWeekSlot, MyWeekWaiverTarget } from '@/lib/nfl/types';

export function player(
  id: string,
  name: string,
  position: string,
  team: string,
  points: number,
  extra: Partial<MyWeekPlayer> = {}
): MyWeekPlayer {
  return {
    sleeper_player_id: id,
    player_name: name,
    position,
    team,
    projected_points: points,
    floor: points - 5,
    ceiling: points + 6,
    injury_status: null,
    is_bye_week: false,
    is_out: false,
    ...extra
  };
}

export const slot = (s: string, p: MyWeekPlayer): MyWeekSlot => ({ ...p, slot: s });

export const target = (
  p: MyWeekPlayer,
  upgradesOver: string | null = null,
  upgradeSlot: string | null = null
): MyWeekWaiverTarget => ({ ...p, upgrades_over: upgradesOver, upgrade_slot: upgradeSlot });

/** A weekly My Week payload where the set lineup is already optimal. */
export function quietWeek(overrides: Partial<MyWeekResponse> = {}): MyWeekResponse {
  return {
    league_id: 'L1',
    user_id: 'U1',
    season: 2026,
    week: 16,
    mode: 'weekly',
    message: null,
    scoring_format_label: 'Half PPR (league)',
    roster_positions: ['QB', 'RB', 'WR', 'FLEX', 'BN'],
    optimal_starters: [
      slot('QB', player('q1', 'Josh Allen', 'QB', 'BUF', 24)),
      slot('RB', player('r1', 'Bijan Robinson', 'RB', 'ATL', 19)),
      slot('WR', player('w1', 'Puka Nacua', 'WR', 'LA', 17)),
      slot('FLEX', player('w2', 'Garrett Wilson', 'WR', 'NYJ', 13))
    ],
    bench: [player('r2', 'Tyjae Spears', 'RB', 'TEN', 6)],
    changes: {
      to_start: [],
      to_bench: [],
      current_points: 73,
      optimal_points: 73,
      net_gain: 0
    },
    waiver_targets: [target(player('f1', 'Kendre Miller', 'RB', 'NO', 5))],
    unmatched_player_ids: [],
    ...overrides
  };
}

/** Inactive starter + Questionable starter + close call + waiver upgrade. */
export function busyWeek(): MyWeekResponse {
  const base = quietWeek();
  const out = player('w9', 'Tee Higgins', 'WR', 'CIN', 0, { is_out: true, injury_status: 'Out' });
  const flex = player('w2', 'Garrett Wilson', 'WR', 'NYJ', 13);
  return quietWeek({
    optimal_starters: [
      base.optimal_starters[0],
      slot('RB', player('r1', 'Bijan Robinson', 'RB', 'ATL', 19, { injury_status: 'Questionable' })),
      base.optimal_starters[2],
      slot('FLEX', flex)
    ],
    bench: [player('r2', 'Tyjae Spears', 'RB', 'TEN', 12.4), out],
    changes: {
      to_start: [slot('FLEX', flex)],
      to_bench: [out],
      current_points: 60,
      optimal_points: 73,
      net_gain: 13
    },
    waiver_targets: [
      target(player('f1', 'Jauan Jennings', 'WR', 'SF', 15), 'Garrett Wilson', 'FLEX'),
      target(player('f2', 'Kendre Miller', 'RB', 'NO', 5))
    ]
  });
}
