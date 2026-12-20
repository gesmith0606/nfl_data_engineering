# NFL data engineering audit

**20 December 2026 · Read-only review of `38c51a81` and the existing working tree**

The project turns NFL statistics, injuries and outside projections into fantasy projections, game predictions and lineup recommendations. This review assumes a personal lineup tool, scheduled GitHub Actions and a public read-heavy site backed by a build-time copy of the repository. It concentrates on whether a user sees the right week, player, scoring format and pregame information.

**Priority** — Restore reliable publication and schedule data first. Only then use the scorecard to decide which model changes to ship.

## Implementation and review checklist

Use the finding numbers below to connect each change to its regression test. Source links point to the audited commit. Finding 5 was reproduced with local lineup edits present.

- [ ] **Restore publication (1–4).** Verify the input week, all three scoring formats, schedule coverage and the snapshot served after a Sunday refresh.
- [ ] **Protect lineup decisions (5, 8).** Test locked and unlocked FLEX cases, empty slots and injury updates that move projections outside their ranges.
- [ ] **Correct grading and monitoring (6, 7, 9).** Check exact scoring formats, per-game kickoff cutoffs and the deadline for each dataset. Use the [39 scorecard exceptions](scorecard-exceptions.csv) to compare results.
- [ ] **Reassess calibration.** After regrading, check QB and RB errors and interval coverage before changing the model.

## Must fix

### 1. The weekly job runs before its inputs arrive

[Weekly workflow](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/.github/workflows/weekly-pipeline.yml#L15) · [External feed](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/.github/workflows/weekly-external-projections.yml#L8) · [Comparison logic](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/sanity_check_projections.py#L3690)

The weekly job starts Tuesday at 09:00 UTC. The same week's external feed is scheduled for 14:00 UTC. Six of the eight scheduled runs for Weeks 8–15 stopped at the star-ranking check. Weeks 8, 9, 10, 12 and 14 have no committed weekly board. The [Week 15 failure](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/49505841629) explicitly used Week 14 consensus and had no current fallback snapshot. The [later rerun](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/49702361088) used Week 15 data, added five fallback players and passed that check. The logs establish a timing problem in Week 15. They do not establish a single cause for every miss.

**Fix** — Publish the same-week external feed before generating the board. If the early Tuesday timing matters, move the feed earlier or fetch it in the same job. Verify season, week and capture time before the comparison. Retry missing inputs and alert if the deadline passes. Keep the existing checks on a valid comparison. Test with a stale prior-week snapshot followed by a fresh same-week one.

| Scheduled run | Outcome of star-ranking check |
| --- | --- |
| [Week 8](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/40480134979) | Tyler Warren and Lamar Jackson outside the top 20 |
| [Week 9](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/41609243168) | Lamar Jackson outside the top 20 |
| [Week 10](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/42788899388) | Mike Evans outside the top 20 |
| [Week 11](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/44053584171) | Passed |
| [Week 12](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/45363178170) | Tee Higgins outside the top 20 |
| [Week 13](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/46615105119) | Passed |
| [Week 14](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/48027165240) | Drake London outside the top 20 |
| [Week 15](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/49505841629) | George Kittle and Sam LaPorta outside the top 20 |

### 2. Missing season values break two formats and reach the API

[Projection writer](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/generate_projections.py#L2446) · [Scoring conversion](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/src/scoring_derivation.py#L113) · [API normalization](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/web/api/services/projection_service.py#L706) · [Workflow error handling](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/.github/workflows/weekly-pipeline.yml#L491)

In `projections_half_ppr_20261216_023816.parquet`, 391 of 396 rows have a null season. The five populated rows are fallback players. Thirteen rows also have zeros in both projection date fields because the injury and bye rules zero every column starting with `proj_`. The conversion uses the first row's season and raises `ValueError` on both committed Week 15 boards. The successful workflow logged this error and continued. The local API serializer returned season 0 for 391 players. PPR and standard were unavailable.

**Fix** — Stamp the requested season and week on every row after all merges. Exclude identifiers from stat resets. Normalize archived rows using the partition, reject conflicts, and pass the partition keys to the converter. Rebuild both formats from the repaired half-PPR board. Verify all three files share a timestamp and keys before declaring full success. The [completeness check](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/check_data_completeness.py#L390) currently accepts any single Parquet file.

### 3. A fresh checkout can crash on player game logs

[Archive reader](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/src/game_archive.py#L512) · [Schedule fallback](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/src/nfl_data_adapter.py#L423) · [Reference workflow](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/.github/workflows/weekly-reference-refresh.yml#L86)

Schedule ingestion returned HTTP 404 on [Dec 1](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/46603994348), [Dec 8](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/48016169641) and [Dec 15](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/49493928245). A mirror fallback was added after those runs. The committed Nov 24 schedule still has no results for 45 games in Weeks 12–14 while committed player stats extend through Week 14. Using that schedule, `get_player_game_log("00-0034857", 2026)` raised `ValueError` converting a missing score to an integer. The untracked Dec 15 schedule hides this locally. It also lists two Week 16 games on Saturday that the committed file lists on Sunday, which matters for lineup locks.

**Fix** — Refresh the committed schedule through the existing fallback. Check both scores with `pd.notna` before converting, retain the player's statistics and mark the game result unknown while scores are pending. Alert when completed player weeks lack game results. Test against a schedule that lags player stats by one week.

### 4. Sunday changes miss the automated website deployment

[Sunday refresh](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/.github/workflows/sunday-refresh.yml#L24) · [Deploy triggers](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/.github/workflows/deploy-web.yml#L11) · [Image build](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/deploy/huggingface/Dockerfile#L32)

The scheduled deploy starts at 14:30 UTC, before the 15:35 and 16:45 Sunday refreshes. The workflow documents that its bot pushes do not trigger another deploy. On Dec 6 the [deploy](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/47661662628) started at 14:34 UTC. The refreshes committed at 15:38 and 16:50. The next recorded [deploy](https://github.com/gesmith0606/nfl_data_engineering/actions/runs/47843558546) was Monday at 14:34 UTC. A successful refresh therefore does not guarantee that the site has the inactive list before kickoff.

**Fix** — Trigger a backend refresh when a Sunday job publishes changed data, and check the served projection filename against the expected snapshot. Stop suppressing failed pushes in the [backend refresh](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/.github/workflows/deploy-web.yml#L249). A healthy HTTP response can come from the previous image.

### 5. Lineup repair can leave a legal starting slot empty

[Repair logic](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/src/lineup_setter.py#L1111) · [Existing assignment solver](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/src/lineup_setter.py#L1043) · [ESPN move translation](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/set_lineups.py#L1155)

A synthetic roster with a bye-week RB, an unlocked 15-point RB in FLEX and a 10-point WR on the bench produced an empty RB slot and advice to pick someone up. Moving the FLEX player to RB and starting the WR in FLEX fills both slots for 25 points. The repair function excludes all current starters from the candidate pool. Separately, an empty slot with a valid replacement disappears from the ESPN move list because `MustFix.as_delta()` requires two players.

**Fix** — Reuse the assignment solver on the affected unlocked slots and their eligible starters and bench players. Preserve locked players, unconfirmed-status rules and existing discretionary swap thresholds. Generate the move list from the starting and final slot maps, or explicitly flag unsupported moves. Test an unlocked FLEX, a locked FLEX and an empty starter. No live league was accessed.

### 6. Graders silently substitute another scoring format

[Season scorecard](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/season_scorecard.py#L62) · [Weekly grader](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/weekly_grading_report.py#L165) · [API selection rule](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/web/api/services/projection_service.py#L116)

The pattern `*ppr*` matches `half_ppr`. The weekly grader also accepts any format if its search comes up empty. Both readers returned 396 Week 15 rows for PPR and the weekly grader returned 396 for standard. The API correctly reported both missing. In an in-memory conversion with corrected identifiers, 325 player values changed by up to 4.20 points per format. This is a reader defect. The published half-PPR scorecard does not use those alternative formats.

**Fix** — Share the exact filename and source-timestamp checks across readers. If a requested format is missing, record the exclusion. Test missing PPR, missing standard and an older derived board beside a newer source.

### 7. The scorecard can grade forecasts published after kickoff

[Snapshot selection](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/season_scorecard.py#L62) · [Sunday updates](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/sunday_projection_refresh.py#L981) · [Player-level evidence](scorecard-exceptions.csv)

The scorecard reads the newest file for an entire week. Of 1,411 matched player-weeks, 318 came from a file timestamped after the player's kickoff. For 279 the value was unchanged, 18 changed and 21 had no earlier committed weekly file. In Week 13 K. Walker went from 0.00 to 15.68 after his Thursday game. The later number appears in the grade. This shows a timing error, without implying that the model used actual results.

**Fix** — Freeze players once their games start. Select the last available pre-kickoff forecast for each player on both sides of the comparison, record capture times and report exclusions. Test a Thursday game followed by Sunday updates. Keep historical replays separate from published forecasts.

### 8. Sunday injury changes can leave impossible ranges

[Injury update](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/sunday_projection_refresh.py#L389) · [Final write](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/scripts/sunday_projection_refresh.py#L1003)

The Week 13 Tuesday file had no point estimates outside their ranges. Both Sunday files had eight. T. Shough was Out with 0.00 points and a range of 4.26–23.21. The refresh changes points and projected statistics but only reconstructs ranges for a subset of newly restored players.

**Fix** — Recalculate or adjust ranges for every changed player while preserving calibrated ranges on unchanged rows. Zero both endpoints for unavailable players. Check `floor <= points <= ceiling` on each format before writing.

## Should fix

### 9. Freshness checks can report the wrong dataset

[Health scan](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/web/api/routers/health_freshness.py#L215) · [Projection metadata](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/web/api/services/projection_service.py#L502) · [Prediction metadata](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/web/api/services/prediction_service.py#L235)

The in-season check selected the Dec 17 preseason file instead of the Dec 16 weekly board. A daily preseason update can hide a missing weekly publication. The same 26-hour limit marks weekly game predictions stale well before the next scheduled run. API metadata also reports filesystem modification times, which change on checkout.

**Fix** — Resolve the expected week and scoring format, measure against each job's scheduled deadline, and reuse the existing filename timestamp helper for API metadata. Test a fresh clone with a new preseason file and an old weekly board.

## Accuracy baseline before fixes

The published 2026 half-PPR sample covers Weeks 1–7, 11 and 13. The gap is project mean absolute error (MAE) minus Sleeper MAE. A positive gap favors Sleeper. Coverage is the share of actual scores inside the projected range, with a target of about 80%.

| Position | Matched player-weeks | Project MAE | Sleeper MAE | Gap | Coverage |
| --- | ---: | ---: | ---: | ---: | ---: |
| QB | 252 | 6.35 | 5.97 | +0.386 | 67% |
| RB | 384 | 5.50 | 5.22 | +0.280 | 54% |
| WR | 547 | 5.30 | 5.24 | +0.065 | 47% |
| TE | 228 | 4.87 | 4.71 | +0.165 | 46% |
| **Overall** | **1,411** | **5.47** | **5.28** | **+0.197** | **52%** |

## Measurement and scope

The [scorecard](https://github.com/gesmith0606/nfl_data_engineering/blob/38c51a81104ef3a21e9187e4ee90e90c9dc8ed6f/output/grading/season=2026/scorecard.md) reproduces at 5.474 mean absolute error for the project and 5.277 for Sleeper. Lower is better. Across the 1,390 rows with an earlier weekly file, replacing just the project's latest estimate with its last archived pregame estimate moved error from 5.464 to 5.479. The average effect is small, though individual changes were large. This measures timing sensitivity on the original sample. A full regrade would also apply a cutoff to Sleeper and recompute eligibility.

The CSV uses timestamps in committed half-PPR filenames as UTC, and scheduled kickoff times as US Eastern converted to UTC. Both the committed and newer local schedules produced the same counts. Generation timestamps do not establish when a build reached users. The comparison holds eligibility and Sleeper values fixed. It does not reconstruct historical deployment times or certify every external source's capture time.

**Checks run** — Python tests with `-m 'not network'` yielded 5,700 passed, four skipped, six expected failures and 13 warnings. All 393 frontend tests passed. Local data completeness passed 109 checks. Artifact-only model freshness passed 44 checks with seven warnings. Six core imports and four CLI syntax checks passed. The local completeness run includes untracked files, so its passing result cannot establish what a fresh checkout contains.

The working tree included existing lineup edits and local data. The local branch was 16 data commits behind the cached remote. No project files, live lineups, workflows, deployments or repository settings were changed. The review sampled the main data, grading, lineup, API and delivery paths. It did not load-test production, exercise live transactions, retrain models, or review every experiment.
