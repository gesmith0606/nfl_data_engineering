# Fantasy team management intelligence

Proposed implementation plan • 2026 season • Mantis (Sleeper), La Liga (ESPN), Feetball (Yahoo)

George wants to approve researched claims without having to rediscover the best pickups,
correct the bids or protect valuable drops himself. Start with waivers. Keep production
recommendations unchanged while testing alternatives. This plan authorizes no live moves.

## First handoff to Claude

Start with P0. Deliver a reproducible, read-only replay, a coverage table by league and
week, and a ranked list of costly misses with evidence. Bring those results and the diff
back for review before tuning weights. If a week cannot be reconstructed, identify the
missing inputs and start capturing them prospectively. Do not invent historical data.

## Evidence and open questions

- The December waiver audit passed 19/19 machinery checks and 1/2 advice checks.
  Run `python scripts/audit_waiver_skill.py` to refresh. Track the failed advice check
  separately from the overall score.
- In the latest saved Week 15 reports, 24/24 Mantis, 24/24 Feetball and 23/24 La Liga
  targets had zero `gain4`. Check roster strength, scoring, candidate coverage and tie
  breaking before attributing the zeros to a bug. Mantis can still rank by dynasty value.
- [The ranker](../src/waiver_rank.py) repeats a weekly estimate across available games,
  handles Out/IR explicitly only in the first week and compares the roster with the
  candidate added before subtracting a drop. [The report](../scripts/waiver_wire.py)
  filters the candidate pool before ranking. Trace where a missed player disappeared.
- Latest saved Week 13 ESPN and Yahoo target lists and Week 15 Yahoo targets lacked
  computed bids. The Week 15 Mantis pricing fit stopped at Week 10. Compare report
  timestamps with [Week 13](../data/draft/claims_week13.yaml) and
  [Week 15](../data/draft/claims_week15.yaml) claim notes, including the Chiefs override.
  The final agreed amount alone cannot establish the original model recommendation.
- [Historical Mantis scorecard](../data/waivers/scorecard/mantis_2026.md) shows $475
  paid across eight wins against $19 total hindsight clearing cost under its $1
  convention. Seven were uncontested. This predates the November rework. Separate
  versions and evaluate losses too. Never use hindsight clearing prices as bid inputs.
- [Previous ranking experiment](WAIVER_RANKING_2026-11-16.md) found no consistent
  held-out lift from simple boosts. Test role changes against the existing blend.

## Refinements after the first inventory (Claude, 2026-12-20)

Findings that change the plan. Each is reproducible from files on disk.

- **Week 15 zeros are mostly real, not a bug.** The counts reproduce from the saved
  records (24/24 Mantis, 24/24 Feetball, 23/24 La Liga). In every league the best free
  agent at each position projected below the starters, and weeks 15-18 have no byes.
  Three ranker limits do show on those boards, and move to P1:
  1. On a zero-gain redraft board the tie-break is raw blend, so 13/24 La Liga and
     14/24 Feetball targets were QBs who cannot start in a one-QB lineup.
  2. `window_gain` repeats one point estimate for four weeks and assumes every starter
     plays, so insurance is worth zero by construction, and a 0.1-point gap decides
     "no help" (Feetball TE 6.7 vs 6.8).
  3. DEF and K are excluded, yet every week 15 claim and one week 13 La Liga claim
     was a defense stream, valued outside the ranker by `stream_dst_k.py`.
- **There is no archive before week 12.** `data/waivers/reports/` is untracked. Records
  exist for weeks 7, 12, 13, 15; every week 7 record was written on Dec 16 or Dec 20 by
  a rerun (`audit_waiver_skill.py` shells out to `waiver_wire.py --week N`, which always
  writes a record), so it is a reconstruction with later data. Any record generated
  after its week's waiver run is a reconstruction and is never graded as advice.
- **The ledger cannot be joined on its own.** Rows have no week and no priority, cover
  ESPN and Yahoo only, and repeat on retries. The week comes from the timestamp.
- **Human edits exist only as YAML comments** (Chiefs $12, Otton $0 to $5, the Mason
  Taylor drop), and whole leagues' claims are comment-only. The model's own bid for
  those claims is not recoverable where the record of that run has no bids.
- **Point-in-time inputs are patchy.** Boards: weeks 1-8, 11-13, 15. Dated Sleeper
  projections: weeks 11-15. ESPN/Yahoo pools: a handful of dated versions in git.
  Sleeper's transaction log is the only complete outcome source.

Consequences for scope:

- P0 gains a capture task (below). Without it the 2027 replay has the same holes.
- Mantis is the only league where misses can be attributed end to end this season.
  ESPN and Yahoo get coverage and outcome rows; most stages there stay UNKNOWN.
- P1 "price competition" can be validated on Mantis only. For ESPN and Yahoo it stays
  a labelled fallback until a season of captured outcomes exists.

## P0 — Reconstruct decisions and restore reliable inputs

- [ ] **Capture going forward (added).** Records say whether they were written for a
  live decision or a rerun, and reruns (the audit, any `--week` in the past) never land
  beside live advice. Ledger rows carry season, week and priority. Claims YAML carries
  the model's bid and the edit reason as fields (`model_bid`, `edited_by`, `reason`),
  not comments. Each record stores the free-agent pool it ranked from. Decide with
  George whether records are committed (they hold league names and rival bids).

- [ ] Inventory `data/waivers/reports/`, `data/draft/claims_ledger.jsonl`, weekly YAML,
  platform outcomes, timestamped boards, news and roster snapshots. Use confirmed
  corrections from available conversations only when attributable. Keep private
  material local. Reuse [recording](../src/waiver_record.py),
  [replay](../src/waiver_replay.py) and [scoring](../src/waiver_scorecard.py).
- [ ] Link each league, season, waiver period, player ID and claim priority to a run
  and revision. Preserve the initial recommendation, human edit and reason, submitted
  claim, result, rival bids where visible and subsequent performance. Deduplicate
  retries. Distinguish passes, failed submissions, invalidated fallbacks and actual losses.
- [ ] Replay using only information observable at decision time. Retain source times,
  model version and missing-input reasons. Separate archived recommendations from
  reconstructions. Exclude later projection revisions, late injury news and results
  from features. Use the eligible free-agent pool at that deadline, including names
  omitted from the shortlist. Mark unknown availability explicitly.
- [ ] Trace transaction ingestion through `scripts/league_context.py` and
  `scripts/waiver_wire.py` for all three leagues. Check week, freshness, remaining
  budgets, minimum bid, tie rules and platform visibility. Distinguish unavailable
  history from zero demand. Label fallback estimates and suppress unsupported win odds.
- [ ] For each miss, identify the first failure in availability, news, projection,
  shortlist, ranking, drop choice, pricing or submission. Show the evidence available
  then, the best feasible alternative and the effect on the lineup. Grade the original
  and edited choices independently. A correction is evidence to investigate.

**Review gate.** Reconcile counts against platform records where available. Include
fixtures for missing history, a late article, a duplicate submission and an overridden
bid. Reproduce the Week 15 counts from a pinned snapshot or explain differences.
Report sample sizes, unknowns and which failure types cost the most.

## P1 — Improve the decisions in shadow mode

### Discover opportunities from news and usage

- [ ] Turn dated reporting into events with source, publication and observation times,
  affected players, confidence, expected duration and superseding updates. Cover
  injuries, returns, first-team reps, committees, role losses and coaching changes.
  Use an LLM for extraction where useful. Keep scoring deterministic and inspectable.
- [ ] Connect events to teammates through depth charts and existing injury cascade
  logic. Check snaps, carries, routes when available, targets, red-zone work, coaching
  history and props. Record missing data. Avoid counting syndicated stories twice.
- [ ] Let credible role changes surface players before projection filters. Investigate
  unexplained add spikes with dated sources. Show the previous estimate, new estimate,
  supporting evidence and uncertainty. Test a low-projected backup promoted after
  injury, a returning starter reversing the boost and an unexplained spike.

### Price competition separately from player value

- [ ] Estimate the probability of any rival and the bid distribution conditional on
  competition. Use league budgets, roster needs, injuries, activity, spending by
  position, playoff status and visible losing bids. Pool sparse manager histories
  toward league estimates. Hidden bids are unknown. Validate each platform separately.
- [ ] Compare legal bid amounts including $0 where allowed and passing. Weigh win
  probability, marginal value over the next fallback and future value of remaining
  FAAB. Respect budget, waiver priority and tie rules. Show recommended bid, maximum
  justified spend, likely competitors and uncertainty. Test early season versus
  elimination week, an uncontested stream and a contested starter.

### Evaluate complete roster moves

- [ ] **From the week 15 diagnosis (added).** On a board where nothing raises the
  lineup, list only names that could start at an open or flex-eligible slot, and say
  "nothing helps" rather than fill 24 rows by projection. Value insurance with a
  probability that the starter misses time, not a point estimate. Put DEF and K
  streams in the same approval table, priced by `stream_dst_k.py`.

- [ ] Compare the best legal lineup after each feasible add/drop against holding,
  including empty slots, IR, byes, locks, league scoring and remaining fantasy weeks.
  Value injury insurance, upside, dynasty or keeper cost and playoff matchups separately.
  Verify current settings for each league. Consider blocking only when the likely
  opponent benefit justifies the roster cost.
- [ ] Optimize claim order, shared drops, alternative targets and budget across
  possible outcomes. Include a pass. Test a valuable handcuff, a no-drop claim,
  two alternatives sharing a drop and a zero-gain board.
- [ ] Present one approval table with priority, add, drop, purpose, expected lineup
  change, supporting news, bid, ceiling, fallback and risks. Keep filing separate
  and preserve explicit approval for specific live moves.

## P2 — Model uncertainty and measure improvement

- [ ] Forecast weekly role scenarios such as starter, committee and reserve, with
  probabilities summing to one, expected return dates and downside/upside. Compare
  with the repeated-week baseline over 1, 2 and 4 weeks. Label incomplete windows.
- [ ] Reconcile claims after each waiver run and grade outcomes weekly. Track
  missed useful players at a fixed shortlist size, realized legal lineup gain over
  holding, drop regret, bid calibration, excess spend where observable, worthwhile
  losses, news misses and human intervention rate. Separate bench points from
  starter value and long-term dynasty outcomes from short-term points.
- [ ] Freeze definitions and promotion criteria after P0, before evaluating later
  weeks. Use chronological holdouts, identical pools and league-specific scoring.
  Compare current production, simple baselines, each change alone and the combined
  policy. Report uncertainty, sample sizes and regressions by league. If history is
  too thin, continue prospective shadow runs. Keep a rollback path.

## P3 — Unify team management

Share validated forecasts, roster constraints and valuations with lineup and trade
tools. Retain separate approval for each action. Defer new feeds and complex models
until failure analysis demonstrates a concrete need.

## Review package for Codex

Include the diff, reproduction commands from the activated project environment,
focused test results, before/after scorecards by league, representative wins and
failures, unresolved coverage gaps and any proposed default changes. Review point-in-time
integrity, legal roster moves, price calibration and evidence of improvement first.
