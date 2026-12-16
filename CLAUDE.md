# CLAUDE.md

## Development Commands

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
python scripts/backtest_predictions.py --ensemble   # ATS/O-U evaluation (its "CLV" line is the spread edge, NOT true CLV — see Status)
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
python scripts/submit_claims.py --claims data/draft/claims_week6.yaml                    # Waiver claims: live Step-4b checks + table (DRY RUN); --submit files ESPN/Yahoo ONLY after George's OK in chat, then reads back; Mantis printed for manual entry (Sleeper ToS)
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

### Skills
```
/ingest 2024 1 player_weekly      # Bronze ingestion (Sleeper MCP for ADP/rosters)
/weekly-pipeline 2026 1 half_ppr  # Full Bronze→Silver→Gold chain
/validate-data 2024 10            # Business rules + DuckDB SQL on Parquet
/test                             # Full test suite
/draft-prep 2026 half_ppr 5 12    # Draft workflow (Sleeper + fetch MCPs)
/draft-live georgesmith 5         # Live draft co-pilot (Sleeper; polls picks, advises in-session)
/simplify                         # Code quality review of changed files
```

## Architecture

```
nfl-data-py + Sleeper API + FinnedAI odds
        ↓
Bronze (s3://nfl-raw/)     — 16 data types: PBP (140 cols), player stats, schedules,
                              snap counts, injuries, rosters, NGS, PFR, QBR, depth charts,
                              draft picks, combine, officials, teams, odds (2016-2021)
        ↓
Silver (s3://nfl-refined/) — 14 paths: player usage/advanced/historical/quality, team PBP
                              metrics/tendencies/SOS/situational/PBP-derived, game
                              context, referee, playoff context, market data (line movement)
        ↓
Gold   (s3://nfl-trusted/) — fantasy projections (PPR/Half-PPR/Standard) + game predictions
                              (v2.0 XGB+LGB+CB+Ridge ensemble, model-vs-close tracking)
        ↓
Draft Tool                 — ADP comparison, VORP, mock draft, auction, waiver wire
        ↓
[Deferred] Neo4j           — WR-CB matchup graphs, target share networks
```

S3 key pattern: `dataset/season=YYYY/week=WW/filename_YYYYMMDD_HHMMSS.parquet`
**Read rule**: always use `download_latest_parquet()` from `src/utils.py` — never scan full prefix.

**TD-08 (committed Bronze paths, since 2026-04-24):** `data/bronze/players/rosters/` and `data/bronze/depth_charts/` are version-controlled in git. The GHA runner needs them present for `PlayerNameResolver` to resolve names → player_ids during sentiment ingestion. Do NOT add these paths back to `.gitignore`.

**TD-09 (Railway build path, since 2026-04-27):** `data/bronze/schedules/` is also committed — `web/Dockerfile` does `COPY data/bronze/schedules/`, and uncommitted directory caused every Railway build to fail silently for ~3 weeks (Phase 66 → Phase 75 deploys all stuck on stale image). Any new path the Dockerfile copies MUST have a matching `!data/.../**/*.parquet` allowlist in `.gitignore`.

**TD-10 (player weekly actuals, since 2026-08-08):** `data/bronze/players/weekly/` is also committed (~1 MB/season, one file per season covering all regular+post-season weeks). The HF Spaces backend (`deploy/huggingface/Dockerfile`) `git clone`s this public repo rather than COPYing from a build context, so *any* Bronze path missing a `.gitignore` allowlist entry is silently absent in prod — this one had none, so `game_archive.get_player_game_log()` (and both `/api/games/player-log/{id}` and `/api/players/{id}/projection-history`) served `actual_points=null` for every week in production while working fine locally. Ingest via `python scripts/bronze_ingestion_simple.py --season <YYYY> --data-type player_weekly` — it is local-first by default (only uploads to S3 with an explicit `--s3` flag, which needs AWS creds this environment doesn't require), so no AWS credentials are needed to keep this path current. **Rule for future paths**: before adding a new Bronze/Silver/Gold directory that a router/service reads at request time, check whether `deploy/huggingface/Dockerfile` (clone-based) or `web/Dockerfile` (COPY-based) actually ships it — grep `.gitignore` for the path's `!data/...` allowlist, and add one (TD-08/09/10 pattern) if it's missing, rather than assuming "it's local so it's fine."

## Key Files

| File | Purpose |
|------|---------|
| `src/config.py` | S3 paths, SCORING_CONFIGS, ROSTER_CONFIGS, PLAYER_DATA_SEASONS, SILVER paths |
| `src/nfl_data_adapter.py` | NFLDataAdapter — unified data fetching with local-first reads |
| `src/nfl_data_integration.py` | NFLDataFetcher — legacy facade delegating to NFLDataAdapter + canonical validate_data() |
| `src/player_analytics.py` | Usage metrics, opp rankings, rolling avgs, Vegas implied totals |
| `src/team_analytics.py` | Team PBP metrics, tendencies, SOS, situational splits (1834 lines) |
| `src/player_advanced_analytics.py` | Advanced player profiles, target shares, efficiency metrics |
| `src/game_context.py` | Game context features, referee tendencies, playoff context, defense |
| `src/historical_profiles.py` | Career trajectories, combine measurables, draft capital |
| `src/market_analytics.py` | Line movement features, magnitude buckets, per-team reshape |
| `src/graph_db.py` | Neo4j connection, dual-path (Neo4j/pandas fallback), query execution |
| `src/graph_participation.py` | PBP player participation parsing, offense/defense edge creation |
| `src/graph_wr_matchup.py` | WR-CB separation metrics, conversion rates from tracking |
| `src/graph_rb_matchup.py` | RB-LB tackle distance, lead blocker lineage |
| `src/graph_te_matchup.py` | TE-Safety depth, split detection, coverage rates |
| `src/graph_ol_lineup.py` | OL combo continuity, PFF grades, run blocking assessments |
| `src/graph_scheme.py` | Formation classification, motion frequency, receiver spacing |
| `src/graph_injury_cascade.py` | Target/opportunity redistribution via injury events |
| `src/graph_qb_wr_chemistry.py` | QB-WR pair EPA, completion rate, target share, games together, TD rate (5 features) |
| `src/graph_game_script.py` | Game flow usage (trailing/leading), garbage time, clock killer, volatility, script boost (6 features) |
| `src/graph_red_zone.py` | Red zone target/carry share, TD rate, vs general usage, team RZ trips, TD regression, opp TD rate (7 features) |
| `src/graph_feature_extraction.py` | Aggregate graph metrics (39 features) per player-week |
| `src/college_data_adapter.py` | CFBD API integration for college player stats, prospect profiles, coaching trees |
| `src/college_prospect_features.py` | Prospect feature engineering (scheme familiarity, conference adjustment, comps) |
| `src/graph_college_networks.py` | College teammate detection, coaching tree lineage, prospect comparison networks |
| `src/graph_vacated_opportunity.py` | Offseason roster churn (UC1) — vacated target/carry share, depth-chart claims, preseason boost via `--vacated-opportunity` |
| `src/graph_familiarity.py` | Cross-team familiarity (UC2) — lagged expected-QB map, cold-start flag, reunion pair histories; in hybrid candidate pool (gate verdict: HOLD, ship models unchanged) |
| `src/graph_correlation.py` | Player correlation network (UC3) — stability-gated CORRELATES edges (QB stacks, game stacks), lineup stack insights, `/api/players/{id}/correlations` |
| `src/game_archive.py` | Historical game results + player fantasy stats aggregation and querying |
| `src/lineup_builder.py` | Website team-lineup builder (`/api/lineups`): newest depth-chart SNAPSHOT at or before the week's first kickoff (not the newest row per player), files chosen by the timestamp in their name, bye teams and Out/IR/Doubtful players are non-starters (next man up starts; `injury_status` carries why), `starter_confidence` = trailing 3-week snap share x P(plays), and `df.attrs['degraded_reasons']` -> the API's `degraded` flag when it fell back (old snapshot, no schedule, no injury data) |
| `src/feature_engineering.py` | 310+ col feature vector assembly from 10 Silver sources |
| `src/feature_selector.py` | SHAP importance + correlation filtering, CV-validated cutoff |
| `src/ensemble_training.py` | XGB+LGB+CB+Ridge stacking, walk-forward CV, OOF predictions |
| `src/model_training.py` | Walk-forward CV framework, single-model training (legacy) |
| `src/prediction_backtester.py` | ATS/O-U evaluation, holdout validation, profit analysis. `evaluate_model_vs_close` (formerly `evaluate_clv`, renamed 2026-10-25) = `predicted_margin - spread_line` (spread edge vs the close, **not** CLV); true CLV = `evaluate_line_capture` (open vs close) |
| `src/scoring_calculator.py` | Fantasy points — single dict + vectorized DataFrame |
| `src/projection_engine.py` | Weekly/preseason projections; bye week, rookie fallback, Vegas multiplier; injury layer: official report over live Sleeper tags, and before Friday's report (< 40 graded official rows) a Sleeper `Out` tag on a non-IR/PUP/NFI/Sus player the week's consensus still projects >= 5 becomes `Out (unconfirmed)` at 0.4x (`injury_unconfirmed` column) instead of a zero — 38% of such players played (n=86), see `.planning/STALE_OUT_TAG_2026_11_17.md` |
| `src/hybrid_projection.py` | Hybrid heuristic+ML approach; trains ML on residuals (Phase 53) |
| `src/unified_evaluation.py` | Production heuristic for backtest evaluation (Phase 54) |
| `src/bayesian_projection.py` | Bayesian hierarchical model for posterior intervals (Phase 56) |
| `src/quantile_models.py` | LightGBM quantile regression for floor/ceiling (Phase 57) |
| `src/player_name_resolver.py` | Fuzzy name→ID matching for sentiment extraction |
| `src/ml_projection_router.py` | Position-specific ML/heuristic routing; hybrid residuals (v4.1-p4) |
| `src/sentiment/processing/extractor.py` | Claude Haiku text extraction for sentiment signals |
| `src/sentiment/processing/pipeline.py` | Bronze→Silver sentiment processing pipeline |
| `src/sentiment/aggregation/weekly.py` | Silver→Gold weekly sentiment aggregation |
| `src/draft_optimizer.py` | DraftBoard, AuctionDraftBoard, MockDraftSimulator, DraftAdvisor |
| `src/utils.py` | Shared utils incl. `get_latest_s3_key`, `download_latest_parquet` |
| `scripts/bronze_ingestion_simple.py` | Bronze CLI — all 16 data types via registry |
| `scripts/bronze_odds_ingestion.py` | Bronze odds CLI — FinnedAI JSON → Parquet (2016-2021) |
| `scripts/bronze_season_props_ingestion.py` | Bronze season player futures CLI — DraftKings + FanDuel season O/U lines + rookie milestone ladders → Parquet (no API key; curl_cffi) |
| `scripts/bronze_weekly_props_ingestion.py` | Bronze weekly player props CLI — DraftKings + FanDuel per-game props (pass/rush/rec yds+TDs, receptions, anytime TD) → Parquet, same schema as the Odds API weekly capture (no API key; curl_cffi; DK category discovery dynamic — yardage markets not yet posted as of 2026-08-16, needs-week-1-verification) |
| `src/season_prop_implied.py` | Season lines → implied season points: O/U inversion, rookie milestone ladder fits, cross-book median, preseason blend, draft-board attach |
| `scripts/bronze_college_ingestion.py` | Bronze college CLI — CFBD API → Parquet (2016-2025) |
| `scripts/ingest_fp_ecr_history.py` | Bronze/Silver DynastyProcess FP-ECR history CLI — historical weekly FantasyPros consensus rankings 2020-2024 → `data/{bronze,silver}/fp_ecr*` (local-only, GPL-3.0/FP-scraped provenance; never committed — see `.planning/FP_ECR_HISTORY_COVERAGE.md`) |
| `scripts/silver_player_transformation.py` | Silver player CLI — usage metrics, rolling averages |
| `scripts/silver_team_transformation.py` | Silver team CLI — PBP metrics, tendencies, SOS, situational |
| `scripts/silver_game_context_transformation.py` | Silver game context CLI — weather, referee, playoff, defense |
| `scripts/silver_advanced_transformation.py` | Silver advanced profiles CLI — NGS/PFR/QBR merge |
| `scripts/silver_market_transformation.py` | Silver market CLI — line movement features from Bronze odds |
| `scripts/silver_player_quality_transformation.py` | Silver player quality CLI — QB EPA, injury impact |
| `scripts/compute_graph_features.py` | Graph feature CLI — compute 22 metrics from PBP participation |
| `scripts/graph_ingestion.py` | Neo4j ingestion script — bulk load graph from parquet files |
| `scripts/train_ensemble.py` | Ensemble training CLI — XGB+LGB+CB+Ridge with optional Optuna |
| `scripts/run_feature_selection.py` | Feature selection CLI — SHAP + correlation, CV-validated |
| `scripts/generate_predictions.py` | Prediction CLI — weekly lines with edge detection vs Vegas |
| `scripts/backtest_predictions.py` | Prediction backtest CLI — ATS/O-U, holdout comparison ("CLV" line = spread edge, not true CLV) |
| `scripts/ablation_market_features.py` | Ablation CLI — P30 baseline vs market features on holdout |
| `scripts/generate_projections.py` | Gold CLI — `--week` or `--preseason` |
| `src/consensus_fallback.py` | Every skill player the Sleeper consensus rates >=5 gets a board row: when the engine has no basis (returning from an absence, week-2/3 debut, spot starter) the row carries the consensus number and `projection_source="consensus_fallback"`. Default-ON weekly, `--no-consensus-fallback` disables. 2026 w1-9 dropped 34/1,294 eligible player-weeks without it |
| `scripts/season_scorecard.py` | Season scorecard — per week x position MAE/bias/Spearman of the published board vs Sleeper vs trailing-3, eligible-but-missing count, band coverage, SD ratio; writes tracked `output/grading/season=YYYY/scorecard.{csv,md}`; `--board-subdir projections_shadow/<tag>` scores a replay |
| dead levers (2026-11-16) | WR route-slope + TPRR collapses and the graph ranking nudge are OFF (`USE_WR_ROUTE_SLOPE_COLLAPSE`, `USE_WR_TPRR_COLLAPSE`, `ranking_score.USE_RANKING_SCORE`): route participation does not exist in-season (0 rows on every 2026 run) and the nudge fired on 0 players live. The RB snap-collapse used to look its signal up at the target week, which has no snaps on a Tuesday, so it never fired live; it now reads the pre-week signal. Audit and numbers: `.planning/PROJECTION_CALIBRATION_FIT_2026_11.md`; candidate-signal gates: `.planning/PROJECTION_SIGNALS_GATE_2026_11.md` |
| `src/residual_coverage.py` / `scripts/measure_residual_feature_coverage.py` | Serve-time feature-coverage guard for the residual models: skips a position's residual (rows read `projection_source='heuristic'`, `residual_skip_reason='coverage_guard'`, prints a `::warning::`) when its feature matrix is < 70% as populated as at training; reference shares (QB .847 RB .839 WR .833 TE .815, 2023-25) live in the tracked sidecar `src/residual_feature_coverage.json`, not in `models/`. `--no-coverage-guard` disables, `backtest_projections.py --residual-coverage-ratio` opts a backtest in. `projection_source='hybrid'` now means a correction actually ran on that row (`residual_correction_applied`) |
| `scripts/draft_assistant.py` | Interactive draft CLI — snake, auction, simulation, waiver wire |
| `scripts/draft_live.py` | Live draft co-pilot CLI (v8.0; ESPN live v8.3) — polls a live Sleeper/Yahoo/ESPN draft, snapshot/`--watch`/`--manual`/`--queue`, drives `LiveDraftEngine`; recs scored by cost-of-waiting to your next pick. `--pick-order-file` loads an explicit custom order (traded picks + keeper slots, e.g. `data/draft/feetball_2026_pick_order.txt`) so turn detection / next pick / picks remaining ignore snake arithmetic; `--keepers-file` now also applies in `--manual` mode |
| `src/draft_pick_order.py` | Custom pick-order parser (`R<n>: team, team(K), ...` per round; slot = round-1 position) → `PickSlot` tuple on `DraftState.pick_order`; `apply_pick_order` re-derives platform picks' slot/round from it |
| `src/draft_models.py` | Platform-neutral `PickEvent` / `DraftState` (v8.0 live draft) |
| `src/sleeper_draft.py` | Sleeper draft parsing + active-draft resolution (v8.0) |
| `src/sleeper_player_map.py` | Sleeper player_id → projection mapping, cached registry (v8.0) |
| `src/draft_adapter.py` | `DraftAdapter` protocol + `SleeperAdapter` (v8.0; Yahoo/ESPN are separate adapter modules) |
| `src/live_draft_engine.py` | `LiveDraftEngine` — pick diff, board/roster sync, slot math, recs, key moments (v8.0) |
| `src/yahoo_oauth.py` | Yahoo OAuth2 token manager (stdlib; env creds `YAHOO_CLIENT_ID`/`YAHOO_CLIENT_SECRET`, tokens → `data/yahoo_tokens.json`) |
| `src/yahoo_draft.py` | Yahoo `draft_results` parsing → neutral models (v8.0 Phase 88) |
| `src/yahoo_adapter.py` | `YahooAdapter` (v8.0; conforms to `DraftAdapter`) |
| `src/espn_adapter.py` | `EspnAdapter` — LIVE via the draft-room page (v8.3): REST stays NO-GO (mDraftDetail empty mid-draft), so picks/clock/owners are parsed from the page text over Chrome DevTools; `enqueue()` fills ESPN's Pick Queue |
| `src/espn_draft_page.py` | Pure parser of the ESPN draft app's `body.innerText` → `DraftState` (offline-testable) + `ChromeDraftPage` CDP client (`websocket-client`, no Playwright) |
| `src/draft_value.py` | Draft value engine — VALUE/BUST/BREAKOUT/DEEP-SLEEPER labels with doctrine-rule reasons (VBD-rank vs room ADP, RB age cliff, RB top-5 regression, vacated opportunity, positive TD regression); features from Sleeper registry, Silver usage N-1, UC1 vacancy |
| `src/yahoo_adp_page.py` | Yahoo ADP parser (Draft Analysis page text over CDP) → shared ADP schema; `refresh_adp.py --source yahoo` |
| `scripts/draft_value_report.py` | Cross-platform mispricing report (per ADP source + "value on 2+ sources" + platform disagreements) |
| `scripts/backtest_draft_flags.py` | Doctrine signal back-test on FFC ADP history 2021-25 vs Silver actuals (bust = ≥10 positional spots below ADP) |
| `docs/FEETBALL_2026_DRAFT_NIGHT_RUNBOOK.md` | Yahoo Feetball draft-night checklist (Sep 7 2026): pre-flight, the manual-mode co-pilot command with `--pick-order-file` + `--keepers-file`, verified startup lines, house rules |
| `docs/DRAFT_DOCTRINE.md` | The draft agent's rulebook: 35 sourced, codable rules + house rules + back-test verdicts; `.claude/agents/draft-agent.md` is the subagent that follows it |
| `src/espn_league.py` | ESPN league/team import via ESPN_S2+ESPN_SWID cookies (lm-api-reads v3): settings, teams, rosters, post-draft PickEvents — live-draft NO-GO stands |
| `scripts/espn_league_import.py` | ESPN import CLI — league summary, rosters, `--my-team`, `--draft`, `--out` raw JSON |
| `src/roster_optimizer.py` | Fantasy optimal-lineup + drop-candidate ranking; preset or exact Sleeper `roster_positions` (v8.0 Phase 90-91) |
| `src/lineup_setter.py` | Weekly lineup setter logic (pure): OURS (weekly Gold, or preseason pace when the weekly board is thin) + Sleeper weekly projection, both re-scored under the league's live `scoring_settings`; ONE estimate per player (Sleeper's projection under league scoring; ours blended at `OURS_WEIGHT`=0, fitted on the replay by actual points) with an injury discount (Questionable 71% to play, position penalties), SWAP by P(bench outscores starter) >= 0.52 (fitted on weeks 1-5 of the 2026 replay; LEAN band off: it lost points), CHECK STATUS for an unconfirmed Sleeper Out tag; the original both-sources-agree-by-3.0 rule survives as `legacy=True`, the replay baseline; lock/bye/injury flags. Injury note = official nflverse report for the week (game status + DNP>LP>FP practice trail from the daily `data/bronze/players/injuries/` snapshots, committed by `daily-sentiment.yml`) over Sleeper's tag, which carries the LAST game's ruling (labelled `from wk2 game, not a wk3 ruling` + news age); a SWAP benching a starter on an unconfirmed Sleeper Out/Doubtful becomes CHECK STATUS |
| `scripts/set_lineups.py` | Weekly lineup CLI — `--league mantis|la_liga|feetball [--week N] [--swap-p 0.52] [--lean-p]`; prints MUST FIX first (any starter on bye/Out/IR/Doubtful/no team, any empty slot, each with the best eligible replacement; fills SUPER_FLEX, K and DEF), then the lineup with both sources and only the deltas vs the lineup set (never reads `*_derived` boards; picks the board by the filename timestamp, and says CONSENSUS ONLY instead of falling back to preseason pace when the weekly board is missing/thin). **Sleeper and ESPN read the roster AND the live lineup** (ESPN via `ESPN_S2`/`ESPN_SWID`, so no `--roster-file`), which is what lets the SWAP rule fire for ESPN at all; Yahoo cannot be written to at all (read-only API by vendor policy, 2026-10-26) so it needs `--roster-file` and can only RECOMMEND. `--espn-write` diffs our lineup against ESPN's and prints the slot moves (dry run), `--apply` files them over plain HTTPS with no browser — it files **only MUST FIX moves and SWAPs at P >= 0.60**, never LEAN / CHECK STATUS, so the writer can never act on something the report declined to recommend out loud. Sleeper writes are barred by ToS §11.1 |
| `scripts/replay_lineups.py` | Lineup test bench: replays every roster-week of a finished Sleeper league (frozen fixture `tests/fixtures/lineup_replay/`, or `--collect` from local data + Sleeper's public API) and scores the lineup set / old rule / current tool / Sleeper-only / ours-only / hindsight / carried-over lineups in ACTUAL points. Mantis wks 1-9: set 1543.2, hindsight 1762.2 (George); league-wide carried-over lineups 11,451 -> 13,014 after MUST FIX |
| `scripts/snapshot_gameday_inputs.py` | Saves dated copies of Sleeper's weekly projections + player statuses (injury tags) to `data/bronze/gameday_inputs/`; run on game-day mornings so replays use what was known at the time (run by `.github/workflows/gameday-snapshot.yml` (9x/week)) |
| `scripts/waiver_wire.py` | Tuesday waiver report per league preset — two projection sources under the league's scoring, last-week actuals, Sleeper trending adds, Gold sentiment flags; exact FA pools via `--rostered-file` (ESPN) / `--available-file` (Yahoo); see `docs/WEEKLY_WAIVER_RUNBOOK.md` |
| `src/league_context.py` / `scripts/league_context.py` | League context for advice: every team's FAAB, winning-bid median/p75, our moves, and (dynasty presets) FantasyCalc values + age; `waiver_wire.py` shows DYN/AGE for `"dynasty": True` presets. Skill: `weekly-waivers` |
| `src/waiver_claims.py` / `src/waiver_sites.py` | Waiver claims: claims YAML, live checks (add on waivers/FA, drop ours, keeper, FAAB), ESPN `lm-api-writes` WAIVER body, Yahoo add/drop-form check, pending/outcome parsers (ESPN claim stays PENDING; outcome = PROCESS/CANCEL row via `relatedTransactionId`). Sites drives in-page fetches in a debug-port Chrome (cookies/crumb never leave the browser); Sleeper read-only (public API hides pending claims; 2026-10-06 ToS bans scripting the private API). The Yahoo API is read-only by vendor policy (2026-10-26) so Yahoo uses the site's own form |
| `src/fantasy_browser.py` | Playwright persistent profile (`$FANTASY_BROWSER_PROFILE`), lazy headless Chrome; `BrowserPage.evaluate()` runs the `src/waiver_sites.py` snippets same-origin |
| `scripts/submit_claims.py` / `scripts/check_pending_claims.py` | `data/draft/claims_week<N>.yaml` -> table (dry run) -> `--submit` (never retried on an unclear outcome) -> read-back CONFIRMED/NOT FOUND; runbook §6 |
| `src/waiver_news_gaps.py` | The waiver report's `LOOK UP BEFORE ADVISING` block: 100k+ Sleeper adds with no local article, flagged first when the player shares a team and position with one of ours (`ADDS BEHIND MY PLAYER`, gate check `add-spike`), plus own starters with no article in 5 days. Built after week 15 2026, when a retirement hint from a rostered RB1 reached no local source |
| `scripts/player_dossier.py` | Waiver-candidate dossier from Bronze weekly + snaps + injuries + schedule (usage shares, same-position injuries, next matchup, trending adds) |
| `scripts/trade_scan.py` / `scripts/trade_eval.py` | Trade scanner: FantasyPros ROS rank mapped to our preseason points curve, greedy optimal lineup per team (`data/draft/<league>_2026_league_rosters.txt`, Mantis live), win-win swap search + stdin package pricing |
| `src/streaming.py` / `scripts/stream_dst_k.py` | DEF/K streaming: implied team totals from odds snapshots (median across books) or nflverse schedule lines (home-perspective sign), points-for/against form for unposted weeks, `swap_verdict` two-source rule; pool files `data/draft/<league>_2026_dstk_pool.txt` |
| `src/league_scoring.py` | Re-score projections under a league's custom Sleeper `scoring_settings` (full PPR, TE premium, 6pt pass TD, etc.) (v8.0 Phase 91) |
| `scripts/sleeper_board.py` | UC1 sleeper board — consensus-unranked players ranked by vacated-opportunity absorption |
| `scripts/build_correlations.py` | UC3 CLI — rebuild stability-gated correlation edges → data/gold/correlations/ |
| `scripts/backtest_projections.py` | Fantasy backtest — MAE/RMSE/bias per position |
| `scripts/refresh_adp.py` | Fetch ADP from Sleeper API → data/adp_latest.csv |
| `scripts/check_pipeline_health.py` | S3 freshness + size checks across all layers |
| `scripts/check_data_completeness.py` | Data-existence invariant gate — declarative manifest of required Bronze/Gold paths, `--local`/`--ci` modes, see `.planning/DATA_COMPLETENESS_AUDIT.md` |
| `scripts/ingest_sentiment_rss.py` | RSS feed ingestion (5 feeds) for sentiment signals |
| `scripts/ingest_sentiment_sleeper.py` | Sleeper trending players ingestion for sentiment |
| `scripts/process_sentiment.py` | Sentiment pipeline CLI (ingest+extract+aggregate) |
| `scripts/train_bayesian_models.py` | Bayesian model training CLI — posterior intervals |
| `scripts/train_quantile_models.py` | Quantile regression training CLI — floor/ceiling |
| `web/api/main.py` | FastAPI app — 14 routers + health/version, CORS, optional X-API-Key auth, generic 500 handler |
| `web/api/routers/projections.py` | Projection endpoints (weekly, preseason, kickers) |
| `web/api/routers/predictions.py` | Prediction endpoints (edges, odds, CLV) |
| `web/api/routers/players.py` | Player query endpoints (history, matchups) |
| `web/api/routers/lineups.py` | Lineup builder endpoint (GET /api/lineups) |
| `web/api/routers/games.py` | Game archive endpoints (results, player stats, historical lookup) |
| `web/api/routers/rankings.py` | External rankings endpoints (Sleeper/FantasyPros/ESPN compare, multi-compare) |
| `web/api/routers/news.py` | News/sentiment endpoints (player alerts, sentiment signals) |
| `web/api/services/projection_service.py` | Projection business logic, S3 reads |
| `web/api/services/prediction_service.py` | Prediction business logic, ensemble dispatch |
| `web/api/services/news_service.py` | News data service (Gold/Silver/Bronze reads) |
| `web/api/config.py` | API configuration, S3 client setup |
| `docker-compose.yml` | Neo4j 5.x service definition |
| `.github/workflows/weekly-pipeline.yml` | Tuesday cron; auto-opens GitHub issue on failure |
| `scripts/resolve_pipeline_week.py` | Weekly-cron target (season, week) = the UPCOMING regular-season week per the committed schedule parquet (replaced the "Thursday on/after Sep 5" calendar rule that resolved 2026-09-08 to 2025 wk18 and never produced 2026 Week 1); dispatch inputs / `PIPELINE_WEEK_OVERRIDE` still win |

## Configuration

- **AWS**: Region us-east-2 | Buckets: `nfl-raw`, `nfl-refined`, `nfl-trusted`
- **Scoring**: PPR (1.0/rec), Half-PPR (0.5/rec), Standard (0.0) — all: 0.1/yd, 6/TD, 0.04/pass yd
- **Roster formats**: `standard`, `superflex`, `2qb`, platform defaults, + per-league shapes `espn_la_liga` (2 FLEX), `yahoo_feetball` (3 WR), `sleeper_3flex_dst`/`sleeper_3flex` (3 FLEX, no K) — see `ROSTER_CONFIGS`/`LEAGUE_PRESETS` in config.py. VORP replacement levels derive from roster shape + team count when a roster format is passed (`draft_optimizer.replacement_ranks_for`)
- **MCPs**: aws-core, aws-s3, aws-docs, github, duckduckgo, duckdb, fetch, sleeper (neo4j configured/disabled)
- **Credentials**: `.env` file (never commit — already in .gitignore; pre-commit hook blocks key patterns)
- **Yahoo API (read-only, APPROVED 2026-10-28, app `rDgNjgPC`, scope `fspt-r`)**: `YAHOO_CLIENT_ID` + `YAHOO_CLIENT_SECRET` in each machine's `.env`; token pair in `data/yahoo_tokens.json` (gitignored — does NOT sync PC↔Mac; a pre-approval token 401s `additional_authorization_required`). Canonical copy in Bitwarden as `YAHOO_TOKENS`. Per-machine checklist: `docs/WEEKLY_WAIVER_RUNBOOK.md` → "Yahoo API access". Writes unavailable (claims use Yahoo's form)
- **ESPN league import (optional)**: `ESPN_S2` + `ESPN_SWID` in `.env` (DevTools > Application > Cookies on fantasy.espn.com, once per season — espn_s2 lives ~1 yr). Public leagues need no cookies. Live-draft capture remains NO-GO (Phase 89)
- **Deployment**: Frontend https://frontend-jet-seven-33.vercel.app | Backend https://gesmith0606-nfl-data-api.hf.space (HF Spaces bridge, Parquet fallback; Railway app is DEAD since the May 2026 trial expiry — do not point env vars at it)
- **Ops dashboard**: https://gesmith0606-nfl-data-api.hf.space/api/ops/dashboard — all workflow schedules + run history; snapshot rebuilt 6-hourly by freshness-monitor

## NFL Business Rules

- Valid seasons: 1999–2026 | Weeks: 1–18 regular season
- 32 teams | Down: 1–4 | Distance: 1–99 | Yard line: 0–100
- Projected points always ≥ 0 for skill positions (QB/RB/WR/TE)
- Player training data: 2016–2025 (`PLAYER_DATA_SEASONS` in config.py)

## Development Patterns

- **DataFrames** for all processing | **Parquet** for storage | always partition by `season/week`
- Validate at layer boundaries with `NFLDataFetcher.validate_data()`
- Error handling required for: NFL API timeouts, S3 operations, missing columns
- Type hints + Google-style docstrings on all functions
- Fetch data via `NFLDataAdapter` (`src/nfl_data_adapter.py`) — the only module allowed to import nfl_data_py
- Agent workflow for significant changes: see `.claude/AGENT_FRAMEWORK.md`

## Status

**Done**: v1.0 Bronze Expansion (16 data types, PBP 140 cols) → v1.1 Bronze Backfill (2016-2025 historical, 517 files, 93 MB) → v1.2 Silver Expansion (team/player/game analytics) → v1.3 Prediction Data Foundation (337-col feature vector) → v1.4 ML Game Prediction (XGBoost, walk-forward CV, edge detection) → v2.0 Prediction Model Improvement (XGB+LGB+CB+Ridge ensemble, 53.0% ATS, +$3.09 on sealed 2024 holdout — HISTORICAL, not the current record; see "Game-prediction record" below) → v2.1 Market Data (Bronze odds, Silver line movement, model-vs-close tracking (misnamed CLV), ablation framework) → v2.2 Full Odds + Market Ablation (SHIP market features, 120-feature SHAP ensemble, sealed 2025 holdout) → v3.0 Graph Features & Web API (Neo4j dual-path, 22 graph features from PBP participation, kickers, FastAPI backend, 7 endpoints) → v3.1 Hybrid Residual Models (Phase 51-53: graph features research, Ridge/ElasticNet ablation, 2016-2025 data expansion, hybrid heuristic+ML approach adopted, 4.91 MAE) → v3.2 Website MVP (Vercel deployment, Next.js frontend, 7 API endpoints) → v4.0 Residual Model Research Complete (Phase 54: unified evaluation pipeline, 466-feature residual degrades all positions, 42-feature WR/TE hybrid best, QB/RB heuristic-only optimal, 1155 tests) → v4.1 Production Refinement (Phase 55-57: LGB/Bayesian/Quantile residuals researched, Ridge 60f+graph SHIPPED QB/RB XGB SHIP WR/TE Ridge Hybrid, 5.05 MAE, 66 graph features, Vercel frontend LIVE, Railway backend LIVE, 1379 tests) → v4.2 Model Upgrade (2026-06-10: matchup factor revived via lagged defensive strength, TD regression, per-position recency — heuristic 4.78→4.71 MAE, sealed-2025 confirmed; feature leakage audit fixed same-week NGS/team/graph leaks explaining WFCV-vs-production divergence; TE hybrid SHIPPED 3.52→3.36 on sealed 2025, WR/RB heuristic-only; ensemble v3.0 CV-selected mean meta 51.96→52.92% OOF ATS + calibrated cover/over probabilities) → v4.3 Audit & WR Ship (2026-06-12: THREE Vegas bugs fixed — nflverse spread_line sign inversion swapped implied totals fav/dog since inception, backtests never applied the Vegas multiplier, Vegas branch discarded ceiling shrinkage + QB bias correction in live prod; per-position VEGAS_BETA shipped QB 0.25/others 0; WR hybrid SHIPPED via blend-consistent retrain — sealed-2025 gap −0.148 vs Sleeper; injury-aware eval + TPRR collapse + --ml route_df fix landed same day → FINAL: overall matched gap −0.086, WE BEAT SLEEPER CONSENSUS OVERALL (QB −0.39/Spearman parity, WR −0.075, TE −0.43; RB +0.26 only deficit); conformal quantile bands active (--conformal-bands, ~80% coverage, factors auto-computed at save); true-CLV line-capture plumbing landed; FTN charting pipeline built (HOLD verdict); see .planning/MODEL_AUDIT_2026_06_12.md) → v8.1 Production Launch (2026-07-07: League Sync + Draft Prep, 6-hourly freshness-monitor workflow, sentiment enrichment ACTIVE in prod, deploy-web automation fixed, repo cleanup −460 MB, 2,869 tests passing, HF Spaces backend stable) → v8.2 Model Enrichment + Repo Hardening (2026-07-08→10: preseason consensus anchor ALL positions ON-by-default — Spearman ≥.95 QB/RB/WR/TE/K, stale-team suffix-join fix; prop-implied projections machinery + opt-in --props-blend RB-first with pre-registered Sept gate; graph use cases COMPLETE — UC1 vacated-opportunity opt-in boost PR #39, UC2 familiarity HOLD PR #40, UC3 correlation network + stacks API PR #41; ops pipeline-status dashboard /api/ops/dashboard PR #38; rankings snapshot archive + kicker dedup + top-stories LLM enrichment fixes; website sentiment integration LIVE (ANTHROPIC_API_KEY synced to HF runtime via deploy-web, verified 2026-07-18); repo audit remediation — NFLDataAdapter is single nfl_data_py ingress with NFLDataFetcher as delegating facade, pytest testpaths excludes live AWS probes, generic 500 handler, DB-pool TTL backoff, lineups degraded flag, warning debt 12,361→8 + CI warning budget 50, .gitignore deduped, docs consolidated; 3,009 tests)

**Midseason model correction (2026-10-21)**: graded w1-6 with the official harness for the first time this season (output/grading/ is gitignored, so the Tuesday cron's reports only ever existed as CI artifacts — nothing was tracked). We were +0.169 MAE behind Sleeper over w3-6, driven almost entirely by QB (+0.630, rank-corr 0.207 vs 0.434 — flipped from our best position in 2025 at -0.39 to our worst). Shipped two calibrations: the QB Sleeper anchor (blend w=0.5) and a new per-position dispersion shrink (k=0.8). Combined: 5.440 -> 5.364 MAE, gap +0.169 -> +0.093. Still open: anchor coverage eroding 93% -> 79% (w3 -> w6) with the guard only firing below 50%; 21 rows per week where the anchor leaves projected_points outside its own floor/ceiling on the --ml path (pre-existing); TE anchor weight 0.5 -> 0.75 unshipped.

**Game-prediction record — CURRENT position (measured 2026-10-23, CLV claim retracted 2026-10-24)**: 2026 wk1-6, 93 settled games, predictions generated retrospectively: **ATS 41-46-6 (47.1%, ROI −10.03%), O/U 41-52 (44.1%, ROI −15.84%)** against a 52.38% break-even — both losing. **There is no CLV evidence.** The "+0.37 CLV / 52.7% beating the close" in the 2026-10-23 write-ups is `evaluate_model_vs_close` (then named `evaluate_clv`) = `predicted_margin - spread_line`, the spread edge against the closing line only (no opening price, no line movement): a home lean, in a season where home teams/favourites covered 39 of 87. True CLV is `evaluate_line_capture` alone. **Its ELITE 2.4 gate was unfalsifiable and is now fixed (2026-10-25)**: the harness re-assigned the pick side against the open proxy, so a model with ZERO edge scored +2.277 mean capture against the +0.3 bar. The proxy itself is sound (1 inverted quote in 45,398); the "open" was just the first snapshot ever captured, a median 109 days before kickoff, so close−open was the summer-to-gameday move. **Now**: pick side comes from the published board (`_attach_published_picks`, never re-derived), the open is bounded to the betting week (`open_within_days=7` — costs no sample, all 93 settled 2026 games keep an open), and the gate reads **+0.3 at n≥150** (at n=100 the MDE is 0.370, larger than the threshold it was set for). **Week 10 is unreachable**: n counts published-board picks at ~14/week, so the 150th lands at the end of the 2026 regular season at the earliest. First honest reading — 2026 w7, **−1.071 pts on 14 picks** (the stale wiring had said +1.26). Also fixed: the weekly grading report's capture section had **never run** — it looked for `week=7` while boards are written `week=07`. See `.planning/OPEN_PROXY_VALIDATION_2026_10_25.md`. n=93 (SE ≈5.2pp) is no verdict on the spread model either way. The 2026 O/U record reproduces exactly from the Vegas total line plus one constant — the totals model is near-constant (std 0.49) and contributed nothing to a pick. The 53.0% ATS / +$3.09 sealed-2024 figures above are historical and must not be quoted as current. Derivation: `.planning/CLV_PICK_RULE_AUDIT_2026_10_24.md` (also `HANDOFF_2026_10_23.md` correction 6, `PREDICTION_BACKTEST_PHANTOM_GAMES.md`).

**Unenforced KILL verdict (found 2026-10-25, now ENFORCED)**: `.planning/TOTALS_VERDICT.md` ruled **KILL** on 2026-06-10 ("Remove the game-totals betting surface from production"). Four months later the served week-7 board still carried `ou_pick` / `over_prob`, and the whole 2026 O/U record was a fade of extreme Vegas totals. **Enforced 2026-10-25**: `ou_pick` is blanked at every boundary — generator (`generate_predictions.OU_PICK_RETIRED`), API router, `sync_gold_to_db`, `load_data` — so the four months of boards already on disk cannot serve a side either; `predicted_total` / `vegas_total` / `total_edge` / `over_prob` stay as market-tracking content, labelled as such in the UI, exactly as the verdict asked. `confidence_tier` is now the spread tier alone (it was `max(spread, total)`, so a retired totals edge could badge a game "high confidence"). Note `prediction_backtester` still *grades* an O/U record off `total_edge`, so a backtest will keep printing the 44.1% line-fade figure — do not quote it as a strategy result. **Rule this cost us:** a verdict nobody wires into code is not a decision. When a `.planning/` doc rules KILL or HOLD on a production surface, the change that removes or gates that surface ships with it — or a tracked issue does. The same applies to a pre-registered gate: before ruling on one, score a deliberately skill-free model against it (ELITE 2.4 would have shipped on a no-edge model at +2.277 vs a +0.3 bar).

**In progress**: Site-fix sprint 2026-08-01 (Phase 81 audit): 6 of 11 dashboard routes were broken in prod — draft-room crash (P0, PR #73) + 5 unresolved-Suspense void routes (games/rankings/players/lineups/matchups; branch fix/dashboard-suspended-routes); PRs pending USER merge (#72 advisor tools, #73 P0, polish + remediation branches) — see .planning/STATE.md thread 5 and the Phase 81 audit doc | August dress rehearsal — scope narrowed 2026-07-30: all 8 workflows have evidence-green runs (see .planning/WORKFLOW_READINESS.md addendum); remaining ~Aug 3-7 checks are weekly-pipeline --ml against live preseason data + sunday-refresh non-no-op injury path. HF-Space staleness incident (issue #71) fixed 07-30 via daily 14:30 UTC deploy-web cron (bot data commits never fire push triggers — GITHUB_TOKEN suppression) | Billing go-live is user-owned (docs/BILLING_LAUNCH.md) and is the launch critical path | In-season gates (Sept+): line-capture verdict by w10 (mean >+0.3, n≥150), prop-implied eval once Sunday snapshots accumulate

**Planned**: RB gap +0.26 vs consensus — levers: --props-blend in-season gate (machinery BUILT 2026-07-08, eval once Sunday snapshots accumulate) + --season-props-blend preseason blend toward DK season-futures implied points (BUILT 2026-08-02, opt-in; Tuesday capture cron; forward gate vs 2026 season-end actuals — see PROP_IMPLIED_DECISION.md addendum) + live-season learnings (matchup features HOLD per re-gate; PFF decision ~Nov, must beat free ceiling ~+0.01 WR MAE by ≥3x) | v5.0 Sentiment multiplier wiring | v5.1 Perfect implementation (Neo4j Aura, PFF subscription) | v5.2 Live data sync | Offseason: packaging normalization (installable package, delete config alias guard) + projection_engine/god-module splits

## Design Findings

- **Sketch findings for nfl_data_engineering** (design decisions, CSS patterns, visual direction — website redesign, broadcast overlay direction) → `Skill("sketch-findings-nfl-data-engineering")`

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
