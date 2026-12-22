// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { POST } from '../route';
import { resetChatLimiter } from '@/lib/rate-limit/chat-limiter';
import { getSubscriptionStatus } from '@/lib/billing/subscription';
import { streamText } from 'ai';

// Phase 83 TOOL-01/TOOL-02 — exercises getProjectionComparison and
// getMatchupAdvantages the same way premium-gate.test.ts exercises the route:
// `tool()` is mocked to the identity function so the definitions passed to
// `streamText` are the real tool objects, then `streamText` is mocked to
// capture them so each tool's `execute` can be called directly against a
// stubbed `fetch`.
vi.mock('@/lib/billing/subscription', () => ({
  getSubscriptionStatus: vi.fn()
}));

vi.mock('ai', () => ({
  streamText: vi.fn(),
  convertToModelMessages: vi.fn(async () => []),
  stepCountIs: vi.fn(() => 'stop-when'),
  tool: vi.fn((definition: unknown) => definition)
}));

vi.mock('@ai-sdk/google', () => ({
  google: vi.fn(() => 'gemini-model')
}));

vi.mock('@ai-sdk/groq', () => ({
  createGroq: vi.fn(() => () => 'groq-model')
}));

const mockGetSubscriptionStatus = vi.mocked(getSubscriptionStatus);
const mockStreamText = vi.mocked(streamText);

function chatRequest() {
  return new Request('https://frontend-jet-seven-33.vercel.app/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ messages: [] })
  });
}

type AdvisorTool = { execute: (args: never) => Promise<Record<string, unknown>> };
type ToolMap = Record<string, AdvisorTool>;

/** Drives POST() once and captures the real `tools` object passed to streamText. */
async function getTools(): Promise<ToolMap> {
  let captured: ToolMap | undefined;
  mockStreamText.mockImplementationOnce((config: unknown) => {
    captured = (config as { tools: ToolMap }).tools;
    return { toUIMessageStreamResponse: () => new Response('stream') } as never;
  });
  const res = await POST(chatRequest());
  if (res.status !== 200 || !captured) {
    throw new Error(`streamText was not invoked (status ${res.status})`);
  }
  return captured;
}

describe('advisor tools — Phase 83 (TOOL-01/TOOL-02)', () => {
  const originalGoogleKey = process.env.GOOGLE_GENERATIVE_AI_API_KEY;

  beforeEach(() => {
    resetChatLimiter();
    // POST looks up the current week; keep that off the network.
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ season: 2026, week: 16 })));
    vi.clearAllMocks();
    process.env.GOOGLE_GENERATIVE_AI_API_KEY = 'test-key';
    mockGetSubscriptionStatus.mockResolvedValue({
      billingEnabled: false,
      signedIn: false,
      premium: false,
      hasAccess: true
    });
  });

  afterEach(() => {
    if (originalGoogleKey === undefined) delete process.env.GOOGLE_GENERATIVE_AI_API_KEY;
    else process.env.GOOGLE_GENERATIVE_AI_API_KEY = originalGoogleKey;
    vi.unstubAllGlobals();
  });

  describe('weekly boards with short names', () => {
    const BOARD = [
      { player_id: '00-1', player_name: 'J.Allen', team: 'BUF', position: 'QB', projected_points: 25.4 }
    ];
    const DIRECTORY: Record<string, object[]> = {
      'Josh Allen': [{ player_id: '00-1', player_name: 'Josh Allen', team: 'BUF', position: 'QB' }],
      'Lamar Jackson': [{ player_id: '00-2', player_name: 'Lamar Jackson', team: 'BAL', position: 'QB' }]
    };
    const base = { season: 2026, week: 16, scoring: 'half_ppr' };

    beforeEach(() => {
      vi.stubGlobal(
        'fetch',
        vi.fn(async (input: string) => {
          const url = new URL(input);
          const body = url.pathname.endsWith('/players/search')
            ? (DIRECTORY[url.searchParams.get('q') ?? ''] ?? [])
            : { projections: BOARD, rows: BOARD, source_labels: {} };
          return new Response(JSON.stringify(body), { status: 200 });
        })
      );
    });

    it('finds a player by full name', async () => {
      const tools = await getTools();
      const one = await tools.getPlayerProjection.execute({ ...base, playerName: 'Josh Allen' } as never);
      expect(one).toMatchObject({ found: true, player_name: 'J.Allen' });
      const cmp = await tools.getProjectionComparison.execute({
        ...base,
        player_name: 'Josh Allen'
      } as never);
      expect(cmp).toMatchObject({ found: true, player_name: 'J.Allen' });
    });

    it('separates a player without a projection from an unknown name', async () => {
      const tools = await getTools();
      const ask = (playerName: string) =>
        tools.getPlayerProjection.execute({ ...base, playerName } as never);
      expect((await ask('Lamar Jackson')).message).toMatch(/Lamar Jackson \(QB, BAL\) has no week 16/);
      expect((await ask('Nobody Real')).message).toMatch(/"Nobody Real" not found/);
    });

    it('uses the comparison row that has the external numbers', async () => {
      const row = { player_id: '00-1', team: 'BUF', position: 'QB', ours: 25.4 };
      const rows = [
        { ...row, player_name: 'J.Allen', sleeper: null, delta_vs_ours: null },
        { ...row, player_name: 'Joshua Allen', sleeper: 22.8, delta_vs_ours: -2.5 }
      ];
      const fetchSpy = vi.fn(async (url: string) =>
        new Response(
          JSON.stringify(
            url.includes('/players/search') ? DIRECTORY['Josh Allen'] : { rows, source_labels: {} }
          ),
          { status: 200 }
        )
      );
      vi.stubGlobal('fetch', fetchSpy);
      const tools = await getTools();
      const out = await tools.getProjectionComparison.execute({
        ...base,
        player_name: 'Josh Allen'
      } as never);
      expect(out).toMatchObject({ sleeper: 22.8, delta_vs_ours: -2.5 });
      expect(fetchSpy.mock.calls.map(([url]) => url).join(' ')).toContain('limit=1000');
    });

    it('compares by full name and explains the missing side', async () => {
      const tools = await getTools();
      const out = await tools.compareStartSit.execute({
        ...base,
        player1: 'Josh Allen',
        player2: 'Lamar Jackson'
      } as never);
      expect(out.player1).toMatchObject({ name: 'J.Allen', projected_points: 25.4 });
      expect(out.player2).toMatchObject({ error: expect.stringMatching(/no week 16 projection/) });
    });
  });

  it('tells the model which week it is, and never guesses one', async () => {
    const systemWith = async (response: Response) => {
      vi.stubGlobal('fetch', vi.fn(async () => response));
      await getTools();
      return (mockStreamText.mock.lastCall![0] as unknown as { system: string }).system;
    };
    expect(await systemWith(Response.json({ season: 2026, week: 16 }))).toContain('Current week: 16.');
    expect(await systemWith(new Response('', { status: 503 }))).toContain('Current week: unknown.');
  });

  it('forbids tool calls on the last step, so the reply is never blank', async () => {
    await getTools();
    const { prepareStep } = mockStreamText.mock.calls[0][0] as unknown as {
      prepareStep: (o: { stepNumber: number }) => object;
    };
    expect(prepareStep({ stepNumber: 3 })).toEqual({});
    expect(prepareStep({ stepNumber: 4 })).toEqual({ toolChoice: 'none' });
  });

  describe('getProjectionComparison', () => {
    it('returns the matched player\'s per-source comparison', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(
          async () =>
            new Response(
              JSON.stringify({
                rows: [
                  {
                    player_name: 'Justin Jefferson',
                    position: 'WR',
                    team: 'MIN',
                    ours: 18.4,
                    espn: 20.1,
                    sleeper: 19.5,
                    yahoo: 17.9,
                    delta_vs_ours: 1.37
                  }
                ],
                source_labels: {
                  espn: 'ESPN',
                  sleeper: 'Sleeper',
                  yahoo: 'Yahoo via FantasyPros consensus'
                }
              }),
              { status: 200 }
            )
        )
      );

      const result = await tools.getProjectionComparison.execute({
        player_name: 'jefferson',
        season: 2026,
        week: 5,
        scoring: 'half_ppr'
      } as never);

      expect(result.found).toBe(true);
      expect(result.player_name).toBe('Justin Jefferson');
      expect(result.team).toBe('MIN');
      expect(result.espn).toBe(20.1);
      expect(result.sleeper).toBe(19.5);
      expect(result.delta_vs_ours).toBeCloseTo(1.37);
      expect(result.resolved_week_auto).toBe(false);
    });

    it('reports not-found for a player missing from the comparison table', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(
          async () =>
            new Response(
              JSON.stringify({
                rows: [
                  {
                    player_name: 'Someone Else',
                    position: 'RB',
                    team: 'KC',
                    ours: 10,
                    espn: 11,
                    sleeper: 9,
                    yahoo: 10,
                    delta_vs_ours: 0
                  }
                ],
                source_labels: {}
              }),
              { status: 200 }
            )
        )
      );

      const result = await tools.getProjectionComparison.execute({
        player_name: 'nobody matches this string',
        season: 2026,
        week: 5,
        scoring: 'half_ppr'
      } as never);

      expect(result.found).toBe(false);
      expect(result.message).toMatch(/not found/i);
    });

    it('reports empty comparison data without erroring', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(
          async () => new Response(JSON.stringify({ rows: [], source_labels: {} }), { status: 200 })
        )
      );

      const result = await tools.getProjectionComparison.execute({
        player_name: 'jefferson',
        season: 2026,
        week: 5,
        scoring: 'half_ppr'
      } as never);

      expect(result.found).toBe(false);
      expect(result.message).toMatch(/no external-projection comparison data/i);
    });

    it('surfaces a clear message when the backend is unreachable', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => {
          throw new Error('fetch failed: ECONNREFUSED');
        })
      );

      const result = await tools.getProjectionComparison.execute({
        player_name: 'jefferson',
        season: 2026,
        week: 5,
        scoring: 'half_ppr'
      } as never);

      expect(result.found).toBe(false);
      expect(result.message).toMatch(/backend.*unavailable|unavailable/i);
    });
  });

  describe('getMatchupAdvantages', () => {
    const defenseMetricsPayload = {
      team: 'KC',
      season: 2026,
      requested_week: 5,
      source_week: 5,
      fallback: false,
      overall_def_rating: 74,
      def_sos_rank: 12,
      positional: [
        { position: 'QB', avg_pts_allowed: 18.2, rank: 10, rating: 70 },
        { position: 'RB', avg_pts_allowed: 22.1, rank: 28, rating: 90 },
        { position: 'WR', avg_pts_allowed: 30.4, rank: 15, rating: 68 },
        { position: 'TE', avg_pts_allowed: 10.1, rank: 3, rating: 55 }
      ]
    };

    it('returns per-position defensive ranks for a valid team, normalizing case', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response(JSON.stringify(defenseMetricsPayload), { status: 200 }))
      );

      const result = await tools.getMatchupAdvantages.execute({
        team: 'kc',
        week: 5,
        season: 2026
      } as never);

      expect(result.found).toBe(true);
      expect(result.team).toBe('KC');
      expect(result.team_name).toBe('Kansas City Chiefs');
      expect(result.overall_def_rating).toBe(74);
      expect(result.by_position).toHaveLength(4);
      // Rank 28 (RB) is the highest rank number = easiest matchup to target.
      expect(result.best_position_to_target).toBe('RB');
    });

    it('rejects an unrecognized team abbreviation without calling the backend', async () => {
      const tools = await getTools();
      const fetchSpy = vi.fn();
      vi.stubGlobal('fetch', fetchSpy);

      const result = await tools.getMatchupAdvantages.execute({
        team: 'ZZZ',
        week: 5,
        season: 2026
      } as never);

      expect(result.found).toBe(false);
      expect(result.message).toMatch(/not a recognized nfl team/i);
      expect(fetchSpy).not.toHaveBeenCalled();
    });

    it('surfaces the backend 404 for a team missing from silver data', async () => {
      const tools = await getTools();
      vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 404 })));

      const result = await tools.getMatchupAdvantages.execute({
        team: 'KC',
        week: 5,
        season: 2026
      } as never);

      expect(result.found).toBe(false);
      expect(typeof result.message).toBe('string');
    });

    it('surfaces a clear message when the backend is unreachable', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => {
          throw new Error('fetch failed: ECONNREFUSED');
        })
      );

      const result = await tools.getMatchupAdvantages.execute({
        team: 'KC',
        week: 5,
        season: 2026
      } as never);

      expect(result.found).toBe(false);
      expect(result.message).toMatch(/backend.*unavailable|unavailable/i);
    });
  });

  // Manager-tools wiring: evaluateTrade / getRosRankings / recommendStartSit /
  // getMatchupGrid call the new /api/tools/* backend endpoints. Covered at the
  // definition level (schema present) plus one happy-path execute() per tool,
  // matching the minimal-mock style already used above.
  describe('manager tools', () => {
    const PICKER_POOL = [
      { player_id: 'p1', player_name: 'Player A' },
      { player_id: 'p2', player_name: 'Player B' }
    ];
    it('are all registered with an input schema', async () => {
      const tools = await getTools();
      for (const name of [
        'evaluateTrade',
        'getRosRankings',
        'recommendStartSit',
        'getMatchupGrid'
      ]) {
        expect(tools).toHaveProperty(name);
        expect((tools[name] as unknown as { inputSchema: unknown }).inputSchema).toBeDefined();
      }
    });

    it('evaluateTrade resolves names to ids and returns the trade verdict', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(async (url: string) => {
          if (url.includes('/api/tools/ros')) {
            return new Response(JSON.stringify({ players: PICKER_POOL }), { status: 200 });
          }
          return new Response(
            JSON.stringify({
              from_week: 5,
              side_a: { players: [], total_ros_points: 100, unmatched_player_ids: [] },
              side_b: { players: [], total_ros_points: 120, unmatched_player_ids: [] },
              delta_ros_points: 20,
              verdict: 'You win this trade — you gain 20.0 projected rest-of-season points.',
              fairness_pct: 16.7
            }),
            { status: 200 }
          );
        })
      );

      const result = await tools.evaluateTrade.execute({
        give: ['Player A'],
        receive: ['Player B'],
        season: 2026,
        scoring: 'half_ppr'
      } as never);

      expect(result.found).toBe(true);
      expect(result.delta_ros_points).toBe(20);
      expect(result.verdict).toMatch(/win/i);
    });

    it('evaluateTrade reports unresolved player names without calling the trade endpoint', async () => {
      const tools = await getTools();
      const fetchSpy = vi.fn(async () => new Response(JSON.stringify({ players: [] }), { status: 200 }));
      vi.stubGlobal('fetch', fetchSpy);

      const result = await tools.evaluateTrade.execute({
        give: ['Nobody Matches'],
        receive: ['Player B'],
        season: 2026,
        scoring: 'half_ppr'
      } as never);

      expect(result.found).toBe(false);
      expect(result.message).toMatch(/could not find/i);
      expect(fetchSpy).not.toHaveBeenCalledWith(
        expect.stringContaining('/api/tools/trade'),
        expect.anything()
      );
    });

    it('getRosRankings returns rest-of-season rankings', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(
          async () =>
            new Response(
              JSON.stringify({
                from_week: 5,
                weeks_remaining: 14,
                players: [
                  {
                    player_id: 'p1',
                    player_name: 'Mock RB',
                    team: 'KC',
                    position: 'RB',
                    ros_points: 150.2,
                    projected_season_points: 220.5,
                    vorp: 45.1,
                    position_rank: 3
                  }
                ]
              }),
              { status: 200 }
            )
        )
      );

      const result = await tools.getRosRankings.execute({
        season: 2026,
        scoring: 'half_ppr',
        limit: 25
      } as never);

      expect(result.found).toBe(true);
      expect(result.rankings).toHaveLength(1);
      expect(result.weeks_remaining).toBe(14);
    });

    it('recommendStartSit resolves names, calls compare, and returns the recommendation', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(async (url: string) => {
          if (url.includes('/api/tools/ros')) {
            return new Response(JSON.stringify({ players: PICKER_POOL }), { status: 200 });
          }
          return new Response(
            JSON.stringify({
              players: [
                {
                  player_id: 'p1',
                  player_name: 'Mock Player',
                  team: 'KC',
                  position: 'RB',
                  projected_points: 14.2,
                  projected_floor: 8.1,
                  projected_ceiling: 20.3,
                  injury_status: null,
                  opp_rank_vs_position: 28,
                  ros_points: 150.2,
                  recommended: true
                }
              ],
              reason: 'Start Mock Player — highest projection (14.2 pts) this week.'
            }),
            { status: 200 }
          );
        })
      );

      const result = await tools.recommendStartSit.execute({
        playerNames: ['Player A', 'Player B'],
        season: 2026,
        week: 5,
        scoring: 'half_ppr'
      } as never);

      expect(result.found).toBe(true);
      expect(result.reason).toMatch(/start/i);
    });

    it('recommendStartSit names a current-season player who has no projection', async () => {
      const tools = await getTools();
      const fetchSpy = vi.fn(async (url: string) =>
        url.includes('/api/tools/ros')
          ? new Response(
              JSON.stringify({
                players: [
                  { player_id: '00-1', player_name: 'A.J. Brown' },
                  { player_id: '00-2', player_name: 'Lamar Jackson' }
                ]
              }),
              { status: 200 }
            )
          : new Response(
              JSON.stringify({
                players: [{ player_id: '00-1', player_name: 'A.Brown', recommended: false }],
                reason: 'No comparison',
                missing_player_ids: ['00-2']
              }),
              { status: 200 }
            )
      );
      vi.stubGlobal('fetch', fetchSpy);

      const result = await tools.recommendStartSit.execute({
        playerNames: ['AJ Brown', 'lamar jackson'],
        season: 2026,
        week: 16,
        scoring: 'half_ppr'
      } as never);

      expect(result.players_without_projection).toEqual(['Lamar Jackson']);
      const urls = fetchSpy.mock.calls.map(([u]) => String(u));
      expect(urls.some((u) => u.includes('/api/tools/ros?season=2026'))).toBe(true);
      expect(urls.some((u) => u.includes('ids=00-1%2C00-2'))).toBe(true);
    });

    it('getMatchupGrid returns the defense-vs-position grid sorted by rank', async () => {
      const tools = await getTools();
      vi.stubGlobal(
        'fetch',
        vi.fn(
          async () =>
            new Response(
              JSON.stringify({
                season: 2026,
                week: 5,
                cells: [
                  { team: 'KC', position: 'RB', avg_pts_allowed: 22.1, rank: 28 },
                  { team: 'BAL', position: 'RB', avg_pts_allowed: 10.4, rank: 1 }
                ]
              }),
              { status: 200 }
            )
        )
      );

      const result = await tools.getMatchupGrid.execute({} as never);

      expect(result.found).toBe(true);
      const cells = result.cells as Array<{ rank: number }>;
      expect(cells[0].rank).toBe(1);
    });
  });
});
