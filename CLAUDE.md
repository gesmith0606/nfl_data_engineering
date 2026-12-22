# CLAUDE.md

Reference files. Open one when its line applies; they are not loaded by default.

| File | Read it when |
|---|---|
| `docs/COMMANDS.md` | you need a flag, or an ingestion, training, draft, lineup or waiver command not listed below |
| `docs/KEY_FILES.md` | you are about to edit a module or script: find its row (grep the filename) |
| `docs/PROJECT_STATUS.md` | you are about to quote a model result, revive a lever, or ask what shipped when |
| `docs/ARCHITECTURE.md` | you need more than the outline below |
| `.planning/STATE.md` | you need current work threads |

## Everyday commands

```bash
source venv/bin/activate          # required first; on Windows: source venv/Scripts/activate
python -m pytest tests/ -v
python scripts/validate_project.py
python -m black src/ tests/ scripts/ && python -m flake8 src/ tests/ scripts/

# Data: Bronze -> Silver -> Gold
python scripts/bronze_ingestion_simple.py --season 2026 --week 1 --data-type player_weekly   # local-first; S3 only with --s3
python scripts/silver_player_transformation.py --seasons 2025        # also silver_team_, silver_market_, silver_player_quality_
python scripts/generate_projections.py --week 1 --season 2026 --scoring half_ppr [--ml]
python scripts/generate_projections.py --preseason --season 2026 --scoring half_ppr
python scripts/generate_predictions.py --ensemble                    # game predictions
python scripts/backtest_projections.py --seasons 2022,2023,2024 --scoring half_ppr
python scripts/backtest_predictions.py --ensemble                    # its "CLV" line is the spread edge, NOT CLV
python scripts/check_verdicts.py                                     # KILL/HOLD verdicts still enforced?

# In season (leagues: mantis | la_liga | feetball)
python scripts/set_lineups.py --league mantis                        # skill: weekly-lineups
python scripts/waiver_preflight.py --build-board                     # skill: weekly-waivers
python scripts/league_context.py --league mantis                     # BEFORE any waiver or trade advice

./web/run_dev.sh                                                     # FastAPI dev server
```

When a season is added, update `PLAYER_DATA_SEASONS` (`src/config.py`) and the season lists in
`docs/COMMANDS.md` together.

**Project skills**: `/ingest`, `/weekly-pipeline`, `/validate-data`, `/test`, `/draft-prep`, `/draft-live`,
`/simplify`, `weekly-waivers`, `weekly-lineups`. Website design decisions:
`Skill("sketch-findings-nfl-data-engineering")`. Planned work uses GSD (`/gsd:*`); GSD and ECC notes are
in `docs/COMMANDS.md`.

### Projection defaults you must know

**ON by default in weekly mode** (flag that disables it):
- Sleeper consensus anchor, QB/RB/WR/TE at weight 0.5 (`--no-sleeper-anchor`). The default projection
  backtest includes it too.
- Per-position dispersion shrink, QB/RB/TE k=0.8, WR 1.0 = none (`--no-dispersion-shrink`)
- Fresh rolling: week W uses games 1..W-1 (`--no-fresh-rolling`)
- Bye and injury returns stay on the board (`--no-bye-returns`)
- Consensus fallback row for any skill player the consensus rates >= 5 (`--no-consensus-fallback`)
- Residual feature-coverage guard (`--no-coverage-guard`)

**ON in preseason mode**: consensus anchor (`--no-consensus-anchor`).

**Opt-in, HOLD verdict; do not turn on by default**: `--adp-prior`, `--qb-starter-floor`,
`--rb-tail-calibration`, `--wr-tiebreak`, `--ecr-anchor`. Other opt-ins: `--props-blend`,
`--early-season-prior`, `--season-props-blend`, `--vacated-opportunity`. `--ml` is weekly only.

## Architecture

```
nfl-data-py + Sleeper API + FinnedAI odds
  -> Bronze (s3://nfl-raw/)      16 raw data types: PBP, player stats, schedules, snaps, injuries, rosters, odds, ...
  -> Silver (s3://nfl-refined/)  14 paths: player usage/quality, team metrics, game context, market data
  -> Gold   (s3://nfl-trusted/)  fantasy projections + game predictions (XGB+LGB+CB+Ridge ensemble)
  -> Draft / waiver / lineup tools, FastAPI (web/api) + Next.js (web/frontend)
```
Neo4j graph features have a pandas fallback; Neo4j itself is deferred.

S3 key pattern: `dataset/season=YYYY/week=WW/filename_YYYYMMDD_HHMMSS.parquet`
**Read rule**: always use `download_latest_parquet()` from `src/utils.py`; never scan a full prefix.

**Entry points**: `src/config.py` (paths, scoring, rosters, `LEAGUE_PRESETS`), `src/nfl_data_adapter.py`
(all fetching), `src/projection_engine.py` (projections), `src/ml_projection_router.py` (ML routing),
`src/ensemble_training.py` and `src/prediction_backtester.py` (game models), `src/draft_optimizer.py`,
`web/api/main.py`, `.github/workflows/weekly-pipeline.yml` (Tuesday cron).

### Data paths that must stay committed (history: `docs/KEY_FILES.md`)

- **TD-08**: `data/bronze/players/rosters/` and `data/bronze/depth_charts/` are in git because the GitHub
  Actions runner needs them to resolve player names. Do NOT add them back to `.gitignore`.
- **TD-09**: `data/bronze/schedules/` is in git because `web/Dockerfile` copies it. Any path a Dockerfile
  copies MUST have a matching `!data/.../**/*.parquet` allowlist in `.gitignore`, or builds fail silently.
- **TD-10**: `data/bronze/players/weekly/` is in git because the HF Spaces backend `git clone`s this repo.
- **Before a router or service reads a new Bronze/Silver/Gold directory**, check that
  `deploy/huggingface/Dockerfile` (clone) or `web/Dockerfile` (COPY) ships it: grep `.gitignore` for its
  allowlist and add one if missing. A path missing there works locally and is silently absent in prod.
- **Never commit** `data/{bronze,silver}/fp_ecr*` (GPL-3.0 / FantasyPros-scraped data, local only).

## Configuration

- **AWS**: region us-east-2; buckets `nfl-raw`, `nfl-refined`, `nfl-trusted`. No AWS credentials are needed
  for local work.
- **Credentials**: `.env`, never committed (gitignored; a pre-commit hook blocks key patterns).
- **Yahoo API**: read-only, approved 2026-10-28. `YAHOO_CLIENT_ID` + `YAHOO_CLIENT_SECRET` in each machine's
  `.env`; token pair in `data/yahoo_tokens.json` (gitignored, does NOT sync between PC and Mac). Canonical
  copy: Bitwarden `YAHOO_TOKENS`. On a 401 follow `docs/WEEKLY_WAIVER_RUNBOOK.md`, "Yahoo API access". No
  write access: claims use Yahoo's own form.
- **ESPN**: `ESPN_S2` + `ESPN_SWID` in `.env`, refreshed once per season from the fantasy.espn.com cookies.
  Public leagues need none. The REST API cannot capture a live draft; `draft_live.py` reads the draft-room
  page instead.
- **Sleeper**: public API is read-only. Its Terms bar scripted calls to the private API.
- **Scoring**: PPR 1.0/rec, Half-PPR 0.5, Standard 0; all 0.1/yd, 6/TD, 0.04/pass yd.
- **Roster formats**: `standard`, `superflex`, `2qb` and per-league shapes, in `ROSTER_CONFIGS` /
  `LEAGUE_PRESETS`. VORP replacement levels derive from roster shape + team count.
- **MCPs**: aws-core, aws-s3, aws-docs, github, duckduckgo, duckdb, fetch, sleeper (neo4j disabled).
- **Deployment**: frontend https://frontend-jet-seven-33.vercel.app; backend
  https://gesmith0606-nfl-data-api.hf.space (HF Spaces). **Railway is DEAD** since May 2026: do not point
  env vars at it.
- **Ops dashboard**: https://gesmith0606-nfl-data-api.hf.space/api/ops/dashboard (workflow schedules, runs).
- **Billing go-live** is George's to do (`docs/BILLING_LAUNCH.md`).

## NFL business rules

- Seasons 1999–2026; weeks 1–18 regular season; 32 teams
- Down 1–4; distance 1–99; yard line 0–100
- Projected points always >= 0 for skill positions (QB/RB/WR/TE)
- Player training data: 2016–2025 (`PLAYER_DATA_SEASONS`)

## Development patterns

- DataFrames for processing, Parquet for storage, always partitioned by `season/week`
- Validate at layer boundaries with `NFLDataFetcher.validate_data()`
- Handle errors for NFL API timeouts, S3 operations and missing columns
- Type hints + Google-style docstrings on all functions
- Fetch data via `NFLDataAdapter`, the only module allowed to import nfl_data_py
- Agent workflow for significant changes: `.claude/AGENT_FRAMEWORK.md`

## Claims you must not get wrong

### Game-prediction record

- **Last measured 2026-10-23** (2026 weeks 1-6, 93 settled games): ATS 41-46-6 (47.1%), O/U 41-52 (44.1%),
  against a 52.38% break-even. Both losing, and n=93 is no verdict on the spread model either way.
- **53.0% ATS / +$3.09 is the sealed 2024 holdout: historical. Never quote it as current.**
- **There is no CLV evidence.** The harness's "CLV" line (`evaluate_model_vs_close`) is
  `predicted_margin - spread_line`, the spread edge against the close. True CLV is
  `evaluate_line_capture` alone; its gate is mean +0.3 at n >= 150, not reachable before the end of the 2026
  regular season.
- **`ou_pick` is retired** (KILL, `.planning/TOTALS_VERDICT.md`) and blanked at every boundary; do not bring
  it back. A backtest still prints an O/U record: never quote it as a strategy result.
- `confidence_tier` is the spread tier alone.

### Verdicts and gates

- **A KILL or HOLD ships with the code change that enforces it**, plus its `.planning/verdicts.json` entry
  (`docs/VERDICT_REGISTRY.md`), or a tracked issue. A verdict nobody wires into code is not a decision.
- **Before trusting any gate, score a deliberately skill-free model against it.** One gate here would have
  passed a model with zero edge.
- Draft simulations: never quote the version scored by our own projections; the advisor wins it by
  construction.
- `projection_source='hybrid'` means an ML correction actually ran on that row.
