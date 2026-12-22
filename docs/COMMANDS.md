# Command reference

Full list of commands with their flags, defaults and gate verdicts. `CLAUDE.md` keeps the everyday
ones; read this when you need a flag, an ingestion/training/draft/waiver command, or the verdict
behind an opt-in flag. Moved verbatim from CLAUDE.md on 2026-12-22. Bare `*_GATE.md` / `*_RETRO.md`
names are files in `.planning/`.

```bash
# Environment (required before all operations)
source venv/bin/activate

# Testing
python -m pytest tests/ -v
python scripts/validate_project.py

# Bronze ingestion
python scripts/bronze_ingestion_simple.py --season 2024 --week 1 --data-type player_weekly
python scripts/bronze_ingestion_simple.py --season 2024 --data-type player_seasonal
python scripts/bronze_odds_ingestion.py --season 2020
# data-types: schedules, pbp, teams, player_weekly, snap_counts, injuries, rosters, player_seasonal, ngs, pfr_stats, qbr, depth_charts, draft_picks, combine, officials, odds

# Silver transformations
# Season lists below match PLAYER_DATA_SEASONS (src/config.py) — update both
# together when a new season is added, so these examples don't go stale.
python scripts/silver_player_transformation.py --seasons 2016 2017 2018 2019 2020 2021 2022 2023 2024 2025
python scripts/silver_team_transformation.py --seasons 2016 2017 2018 2019 2020 2021 2022 2023 2024 2025
python scripts/silver_market_transformation.py --season 2020
python scripts/silver_player_quality_transformation.py --seasons 2016 2017 2018 2019 2020 2021 2022 2023 2024 2025
python scripts/compute_graph_features.py --seasons 2016 2017 2018 2019 2020 2021 2022 2023 2024 2025  # Graph features
python scripts/bronze_college_ingestion.py --season 2025                        # College data from CFBD

# Gold: Fantasy projections
python scripts/generate_projections.py --preseason --season 2026 --scoring half_ppr
python scripts/generate_projections.py --week 1 --season 2026 --scoring ppr
python scripts/generate_projections.py --week 1 --season 2026 --scoring half_ppr --include-kickers
python scripts/generate_projections.py --week 1 --season 2026 --ml                      # Hybrid heuristic+ML routing (weekly only; no-op in preseason)
python scripts/generate_projections.py --week 1 --season 2026 --props-blend             # Blend toward prop-implied points (opt-in, RB-first)
python scripts/generate_projections.py --week 3 --season 2026 --early-season-prior      # Weeks 3-6 shrinkage toward prior-season PPG (opt-in, QB/RB/WR/TE — see EARLY_SEASON_PRIOR_GATE.md)
python scripts/generate_projections.py --week 1 --season 2026 --adp-prior               # Weeks 1-6 shrinkage toward draft-time-ADP-implied PPG via log(ADP)->PPG mapping (opt-in, QB/RB/WR/TE — HOLD verdict, 23% of gate bar walk-forward/67% sealed 2025, see ADP_EARLY_SEASON_GATE.md)
python scripts/generate_projections.py --week 3 --season 2026 --qb-starter-floor        # Starter-tier floor for depth-chart QB1s with backup-level trailing usage (opt-in — HOLD verdict, see QB_STARTER_FLOOR_GATE.md)
python scripts/generate_projections.py --week 3 --season 2026 --rb-tail-calibration     # RB <8pt boost (snap-share-rising) + 14+pt shrink toward position mean (opt-in — HOLD verdict, 79% of gate bar, see RB_TAIL_CALIBRATION_GATE.md)
python scripts/generate_projections.py --week 3 --season 2026 --wr-tiebreak             # WR near-tie (<=1.5pt) pairs nudged apart per trailing target-share slope (opt-in — HOLD verdict, 16% of gate bar, see WR_TIEBREAK_GATE.md)
python scripts/generate_projections.py --week 3 --season 2026 --ecr-anchor              # WR ordering blended toward weekly FantasyPros ECR, Thursday-leak excluded (opt-in — HOLD verdict on the shuffle-test criterion despite primary gate clearing 4.4x; no-op vs 2026 live data until a forward ECR source is wired; see WR_ECR_ORDINAL_GATE.md)
# Weekly mode projects week W from games 1..W-1 (fresh rolling, ON by default since 2026-09-23 — the W-1 Silver row's shift(1) rolling columns used to stop at game W-2); --no-fresh-rolling reproduces the old double lag. Players whose team was on bye in W-1 are projected from their latest row (they used to vanish from the board), and so are players who missed 1-3 team games but are still a depth-chart STARTER (injury returns, 2026-10-10: Jefferson/Lamar vanished; Out on the week's injury report still zeroes them; production-only, backtests pass no depth chart); --no-bye-returns reproduces the old drop of both (see WEEKLY_DOUBLE_LAG_GATE.md)
# Sleeper consensus anchor (WR+RB+TE+QB, blend, weight=0.5 each) is ON by default in weekly mode; --no-sleeper-anchor disables it (WR SHIPPED 2026-08-22, RB+TE SHIPPED 2026-09-23, QB SHIPPED 2026-10-21 — see SLEEPER_CONSENSUS_ANCHOR_GATE.md, SLEEPER_ANCHOR_QB_RB_TE_GATE.md, SEASON_2026_MIDSEASON_RETRO.md)
# Per-position dispersion shrink (toward each position's >=5pt startable-pool mean; k per position: QB/RB/TE 0.8, WR 1.0 = none, fitted leave-one-week-out on 2026 w1-9 2026-11-16, see PROJECTION_CALIBRATION_FIT_2026_11.md) is ON by default in weekly mode; --no-dispersion-shrink disables it, --dispersion-shrink-k K applies one K to every position (SHIPPED 2026-10-21 — corrects 2026 w1-6 over-dispersion: our top tiers over-projected +2 to +4 pts while sub-8 under-projected; w3-6 MAE 5.440 -> 5.390 alone, 5.364 with the QB anchor, closing 45% of the consensus gap. See SEASON_2026_MIDSEASON_RETRO.md)
python scripts/bronze_season_props_ingestion.py                                          # DK+FanDuel season player futures snapshot incl. rookie milestone ladders (no key needed)
python scripts/bronze_weekly_props_ingestion.py --days-ahead 8                           # DK+FanDuel weekly player props (pass/rush/rec yds+TDs, receptions, anytime TD), no key needed; --props-blend redundancy/cross-book source, see PROPS_DATA_PLAN.md Phase 2
python scripts/generate_projections.py --preseason --season 2026 --season-props-blend   # Blend toward season-line implied points (opt-in)
python scripts/generate_projections.py --preseason --season 2026 --vacated-opportunity  # Offseason churn boost (graph UC1, opt-in)
# Preseason consensus anchor is ON by default; --no-consensus-anchor disables it
python scripts/train_player_models.py --model-type xgb                                   # XGBoost models (default)
python scripts/train_residual_models.py --positions qb rb wr te                          # Residual training (Phase 54)
python scripts/train_bayesian_models.py --positions qb rb wr te                          # Bayesian posterior intervals (Phase 56)
python scripts/train_quantile_models.py --positions qb rb wr te                          # Quantile regression (Phase 57)
python scripts/draft_assistant.py --scoring half_ppr --teams 12 --my-pick 5
python scripts/draft_assistant.py --league la_liga --simulate                            # League preset: la_liga | feetball | mantis (config.LEAGUE_PRESETS)
python scripts/espn_league_import.py --league-id 1493260 --my-team                       # ESPN league/team import (cookies in .env; public leagues need none)
python scripts/refresh_adp.py --source espn --scoring standard                           # ESPN's own ADP -> data/adp/adp_espn_standard.csv (auto-used by --league la_liga / --platform espn)
python scripts/refresh_adp.py --source yahoo --cdp-url http://127.0.0.1:9333             # Yahoo ADP read from an open Draft Analysis tab in a --remote-debugging-port Chrome (page is JS-rendered)
python scripts/draft_value_report.py --league la_liga [--sources espn,ffc --csv]         # VALUES / BUSTS / BREAKOUTS / DEEP SLEEPERS per ADP source + cross-platform mispricing, each with the docs/DRAFT_DOCTRINE.md rule that fired
python scripts/backtest_draft_flags.py                                                   # Doctrine signal hit rates on 2021-25 (FFC ADP history vs Silver actuals): RB age>=27 + RB dead zone confirmed, TD-share proxy rejected, real xTD gap >= +3 = ceiling cap (beat 3% vs 15%)
python scripts/draft_sim_study.py --seeds 4                                              # Advisor drafts all 12 slots vs ADP bots, rosters scored by ESPN's OWN projections (non-circular): mean rank 4.3/12, +2.3 pts/wk vs field. Never quote the own-projection version (advisor wins by construction)
python scripts/draft_history_replay.py 2 [--sharp] [--anchor]                            # Point-in-time replay 2021-25, ACTUAL results, pooled rank/12: anchored 4.87 (ADP room) / 5.34 (sharp room) vs 5.64/6.30 unanchored -> the consensus anchor is load-bearing for DRAFTING; 2025 = residual news-blind year (NEWS guard covers it live). Unfiltered ghosts 9.94
python scripts/draft_live.py --platform espn --scoring standard --roster-format espn_default --my-team "The Oracle" --watch --queue   # ESPN LIVE co-pilot: reads the draft-room tab via Chrome DevTools (start Chrome with --remote-debugging-port=9222 --user-data-dir=<separate profile>), recs <1s per pick, --queue fills ESPN's Pick Queue from our board

# Sentiment pipeline
python scripts/ingest_sentiment_rss.py --weeks 1-18                                      # Ingest 5 RSS feeds (names dead ones, exits 1 when most are dead)
python scripts/ingest_sentiment_sleeper.py --weeks 1-18                                  # Ingest Sleeper trending players
python scripts/process_sentiment.py --seasons 2024 2025 --weeks 1-18                     # Process Bronze→Silver→Gold

# Gold: Game predictions
python scripts/train_ensemble.py                    # Train XGB+LGB+CB+Ridge ensemble
python scripts/train_ensemble.py --tune             # With Optuna hyperparameter tuning
python scripts/run_feature_selection.py             # CV-validated SHAP feature selection
python scripts/generate_predictions.py --ensemble   # Weekly predictions with edge detection
python scripts/backtest_predictions.py --ensemble   # ATS/O-U evaluation (its "CLV" line is the spread edge, NOT true CLV — see docs/PROJECT_STATUS.md)
python scripts/backtest_predictions.py --holdout    # Sealed 2024 holdout comparison
python scripts/ablation_market_features.py          # Market feature ablation on holdout

# Fantasy backtesting & ADP
python scripts/backtest_projections.py --seasons 2022,2023,2024 --scoring half_ppr  # default evaluation path includes the shipped Sleeper WR+RB+TE anchor; --no-sleeper-anchor evaluates the un-anchored baseline
python scripts/refresh_adp.py --season 2026
python scripts/set_lineups.py --league mantis --week 2                                    # Weekly lineup deltas: ours + Sleeper under league scoring, SWAP only when both agree by 3.0 (see .planning/LINEUP_TOOL_ENHANCEMENT.md)
python scripts/set_lineups.py --league la_liga                                            # ESPN: roster AND the lineup actually set are read live from the cookies, so no --roster-file and real deltas (not just a recommendation)
python scripts/set_lineups.py --league la_liga --espn-write                               # Print the ESPN slot moves for the printed SWAPs (DRY RUN); add --apply to file them over plain HTTPS, no browser
python scripts/set_lineups.py --league feetball                                       # Yahoo: roster AND the lineup actually set read live through the OAuth read grant (src/yahoo_league.py, via #163); add --roster-file data/draft/feetball_2026_roster.txt only when the grant is missing/expired, and then the SLOT column is a RECOMMENDATION with no deltas. Yahoo is read-only: apply the moves by hand
python scripts/league_context.py --league mantis                                       # BEFORE any waiver/trade advice: FAAB left per team, winning-bid levels, our adds/drops, dynasty values (Mantis); ESPN via cookies or --espn-json
python scripts/refresh_league_pools.py --league all --week 5                            # ESPN+Yahoo pool files in one command, no browser (ESPN cookies + Yahoo read API; roster, all-rostered/available, league rosters, DEF/K pool, ESPN league JSON); --source cdp = the older debug-port Chrome route
python scripts/waiver_preflight.py --build-board                                         # Waivers Step 0: board (built locally if the cron failed), last week's unresolved claims, Yahoo token, ESPN cookies, debug Chrome, Playwright login -> the read/file ROUTE per site
python scripts/tab_snippet.py espn --add X --add-id N --drop Y --drop-id N --bid 3 --week 10  # Chrome-tab filing route: prints the guarded submit JS for claude-in-chrome + writes the ledger row; `yahoo ...`, `record ...`
python scripts/waiver_wire.py --league mantis                                              # Tuesday waivers: FAs on OURS + Sleeper proj under league scoring, last-week actuals, trending adds, sentiment flags; ESPN/Yahoo take --roster-file + --rostered-file/--available-file (docs/WEEKLY_WAIVER_RUNBOOK.md)
python scripts/league_login.py                                                          # One-time manual ESPN+Yahoo login into the Playwright claims profile (~/.nfl-fantasy-browser, outside the repo); --check = headless OK / NOT LOGGED IN
python scripts/submit_claims.py --claims data/draft/claims_week6.yaml                    # Waiver claims: live Step-4b checks + table (DRY RUN); --submit files ESPN/Yahoo ONLY after George's OK in chat, then reads back; Mantis is checked and printed, never submitted by the script (filed by clicking in George's Chrome after his OK; see the weekly-waivers skill)
python scripts/check_pending_claims.py --league all                                       # Read-only: ESPN pending claims + period outcomes, Yahoo Transactions box, Mantis processed claims
python scripts/player_dossier.py data/draft/week3_candidates.txt                           # Per-candidate usage dossier (snap/target/air-yard/carry share, injuries around them, next matchup, trending adds)
python scripts/player_news.py "Roschon Johnson" --days 5                                  # Raw Bronze articles for a shortlist: read the news instead of counting Gold keyword flags
python scripts/audit_waiver_skill.py                                                      # Waiver skill health: 19 falsifiable checks (guards/pricing/coverage/sentiment/parity/outcomes/provenance), exit 1 on failure
python scripts/trade_scan.py feetball                                                      # ROS value (FantasyPros rank -> our preseason curve), every team's optimal lineup, win-win swaps; trade_eval.py prices a specific package from stdin
python scripts/stream_dst_k.py --pool data/draft/feetball_2026_dstk_pool.txt              # Weekly DEF/K streaming: site projection + Sleeper + Vegas implied totals (live odds / schedule lines / points-for-against form), 2-source SWAP rule, 3-week look-ahead with byes

# Web API
./web/run_dev.sh                                   # Run FastAPI dev server
uvicorn web.api.main:app --reload --port 8000     # Alternative: direct uvicorn

# Code quality
python -m black src/ tests/ scripts/
python -m flake8 src/ tests/ scripts/
```

## Project skills

```
/ingest 2024 1 player_weekly      # Bronze ingestion (Sleeper MCP for ADP/rosters)
/weekly-pipeline 2026 1 half_ppr  # Full Bronze→Silver→Gold chain
/validate-data 2024 10            # Business rules + DuckDB SQL on Parquet
/test                             # Full test suite
/draft-prep 2026 half_ppr 5 12    # Draft workflow (Sleeper + fetch MCPs)
/draft-live georgesmith 5         # Live draft co-pilot (Sleeper; polls picks, advises in-session)
/simplify                         # Code quality review of changed files
```

## ECC Plugin (Everything Claude Code)

Installed via `/plugin install everything-claude-code@everything-claude-code`.
Rules (common + Python) installed in `.claude/rules/`. Full repo at `~/repos/everything-claude-code/` — `git pull` to update.

**Key ECC commands**: `/plan`, `/tdd`, `/code-review`, `/build-fix`, `/e2e`, `/security-scan`, `/verify`, `/learn`, `/compact`
**ECC rules active in `.claude/rules/`**: coding-style, git-workflow, testing, performance, patterns, hooks, agents, security, development-workflow (Python)

## GSD (Get Shit Done) v1.34.2

Installed locally via `npx get-shit-done-cc@latest --claude --local`. Full repo at `~/repos/get-shit-done/` — `git pull` to update.

**Core workflow**: `/gsd:new-project` → `/gsd:discuss-phase N` → `/gsd:plan-phase N` → `/gsd:execute-phase N` → `/gsd:verify-work N`
**Quick tasks**: `/gsd:quick` — ad-hoc tasks with GSD guarantees (atomic commits, state tracking)
**Brownfield**: `/gsd:map-codebase` — analyze existing code before planning new work
**Utilities**: `/gsd:progress`, `/gsd:pause-work`, `/gsd:resume-work`, `/gsd:debug`
**Update**: `npx get-shit-done-cc@latest`

## Reference Repos

These repos are cloned locally for reference, updates, and reuse across projects:
- `~/repos/everything-claude-code/` — ECC guides, skills, rules, examples. See `the-shortform-guide.md` and `the-longform-guide.md` for advanced patterns.
- `~/repos/get-shit-done/` — GSD source, docs, and user guide at `docs/USER-GUIDE.md`.
