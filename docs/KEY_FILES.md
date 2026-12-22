# Key files

What each module, script and workflow does, with the behaviour worth knowing before you edit it.
Read the rows for the area you are changing (grep for the filename). Moved verbatim from
CLAUDE.md on 2026-12-22.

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

## Committed data paths (TD-08 / TD-09 / TD-10): full history

**TD-08 (committed Bronze paths, since 2026-04-24):** `data/bronze/players/rosters/` and `data/bronze/depth_charts/` are version-controlled in git. The GHA runner needs them present for `PlayerNameResolver` to resolve names → player_ids during sentiment ingestion. Do NOT add these paths back to `.gitignore`.

**TD-09 (Railway build path, since 2026-04-27):** `data/bronze/schedules/` is also committed — `web/Dockerfile` does `COPY data/bronze/schedules/`, and uncommitted directory caused every Railway build to fail silently for ~3 weeks (Phase 66 → Phase 75 deploys all stuck on stale image). Any new path the Dockerfile copies MUST have a matching `!data/.../**/*.parquet` allowlist in `.gitignore`.

**TD-10 (player weekly actuals, since 2026-08-08):** `data/bronze/players/weekly/` is also committed (~1 MB/season, one file per season covering all regular+post-season weeks). The HF Spaces backend (`deploy/huggingface/Dockerfile`) `git clone`s this public repo rather than COPYing from a build context, so *any* Bronze path missing a `.gitignore` allowlist entry is silently absent in prod — this one had none, so `game_archive.get_player_game_log()` (and both `/api/games/player-log/{id}` and `/api/players/{id}/projection-history`) served `actual_points=null` for every week in production while working fine locally. Ingest via `python scripts/bronze_ingestion_simple.py --season <YYYY> --data-type player_weekly` — it is local-first by default (only uploads to S3 with an explicit `--s3` flag, which needs AWS creds this environment doesn't require), so no AWS credentials are needed to keep this path current. **Rule for future paths**: before adding a new Bronze/Silver/Gold directory that a router/service reads at request time, check whether `deploy/huggingface/Dockerfile` (clone-based) or `web/Dockerfile` (COPY-based) actually ships it — grep `.gitignore` for the path's `!data/...` allowlist, and add one (TD-08/09/10 pattern) if it's missing, rather than assuming "it's local so it's fine."

## Configuration: full details

- **AWS**: Region us-east-2 | Buckets: `nfl-raw`, `nfl-refined`, `nfl-trusted`
- **Scoring**: PPR (1.0/rec), Half-PPR (0.5/rec), Standard (0.0) — all: 0.1/yd, 6/TD, 0.04/pass yd
- **Roster formats**: `standard`, `superflex`, `2qb`, platform defaults, + per-league shapes `espn_la_liga` (2 FLEX), `yahoo_feetball` (3 WR), `sleeper_3flex_dst`/`sleeper_3flex` (3 FLEX, no K) — see `ROSTER_CONFIGS`/`LEAGUE_PRESETS` in config.py. VORP replacement levels derive from roster shape + team count when a roster format is passed (`draft_optimizer.replacement_ranks_for`)
- **MCPs**: aws-core, aws-s3, aws-docs, github, duckduckgo, duckdb, fetch, sleeper (neo4j configured/disabled)
- **Credentials**: `.env` file (never commit — already in .gitignore; pre-commit hook blocks key patterns)
- **Yahoo API (read-only, APPROVED 2026-10-28, app `rDgNjgPC`, scope `fspt-r`)**: `YAHOO_CLIENT_ID` + `YAHOO_CLIENT_SECRET` in each machine's `.env`; token pair in `data/yahoo_tokens.json` (gitignored — does NOT sync PC↔Mac; a pre-approval token 401s `additional_authorization_required`). Canonical copy in Bitwarden as `YAHOO_TOKENS`. Per-machine checklist: `docs/WEEKLY_WAIVER_RUNBOOK.md` → "Yahoo API access". Writes unavailable (claims use Yahoo's form)
- **ESPN league import (optional)**: `ESPN_S2` + `ESPN_SWID` in `.env` (DevTools > Application > Cookies on fantasy.espn.com, once per season — espn_s2 lives ~1 yr). Public leagues need no cookies. Live-draft capture remains NO-GO (Phase 89)
- **Deployment**: Frontend https://frontend-jet-seven-33.vercel.app | Backend https://gesmith0606-nfl-data-api.hf.space (HF Spaces bridge, Parquet fallback; Railway app is DEAD since the May 2026 trial expiry — do not point env vars at it)
- **Ops dashboard**: https://gesmith0606-nfl-data-api.hf.space/api/ops/dashboard — all workflow schedules + run history; snapshot rebuilt 6-hourly by freshness-monitor

## Data flow diagram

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
