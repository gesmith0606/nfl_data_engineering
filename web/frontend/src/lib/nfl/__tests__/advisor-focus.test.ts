import { describe, it, expect, beforeEach } from 'vitest';
import { ADVISOR_FOCUS_KEY, loadAdvisorFocus, updateAdvisorFocus } from '../advisor-focus';

const BASIS = {
  key: 'k1',
  week: 15,
  roster_snapshot: 'r',
  scoring_hash: 's',
  board_file: null,
  data_timestamp: null
};

describe('updateAdvisorFocus', () => {
  beforeEach(() => sessionStorage.clear());

  it('a league switch drops the previous player and comparison as well as week and basis', () => {
    sessionStorage.setItem(
      ADVISOR_FOCUS_KEY,
      JSON.stringify({
        league_id: 'A',
        week: 15,
        basis: BASIS,
        player: 'Josh Allen',
        comparison: ['Josh Allen', 'Lamar Jackson']
      })
    );
    updateAdvisorFocus({ league_id: 'B' });
    expect(loadAdvisorFocus()).toEqual({ league_id: 'B' });
  });

  it('a league switch keeps a player the patch supplies', () => {
    sessionStorage.setItem(ADVISOR_FOCUS_KEY, JSON.stringify({ league_id: 'A', player: 'Josh Allen' }));
    updateAdvisorFocus({ league_id: 'B', player: 'Lamar Jackson', comparison: ['Lamar Jackson'] });
    expect(loadAdvisorFocus()).toEqual({
      league_id: 'B',
      player: 'Lamar Jackson',
      comparison: ['Lamar Jackson']
    });
  });

  it('the same league keeps the player and merges the patch', () => {
    sessionStorage.setItem(ADVISOR_FOCUS_KEY, JSON.stringify({ league_id: 'A', player: 'Josh Allen' }));
    updateAdvisorFocus({ league_id: 'A', week: 16 });
    expect(loadAdvisorFocus()).toEqual({ league_id: 'A', player: 'Josh Allen', week: 16 });
  });
});
