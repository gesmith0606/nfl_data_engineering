# GIQ product roadmap

**Proposed · December 2026** — This document describes product priorities. It does
not change the deployed app, scoring models or league settings.

## NFL Pulse

Make NFL Pulse the default public dashboard. In a minute, a visitor should be
able to answer three questions. What changed around the NFL? Who is producing?
Which players are managers picking up, and why?

Keep the broadcast styling. Give returning managers a **My Teams** summary
above the feed with their next deadline and the decisions still open. Visitors
without a connected league get the full NFL view immediately.

### First release

Show the NFL week, scoring format and scope at the top. Give each section its
own time window, source and last successful update. A daily news filter should
never silently change the meaning of a season leaderboard.

| Section | Show first | Where a click leads |
| --- | --- | --- |
| Top stories and injury watch | A short list of distinct developments, affected players, report times and sources. Reserve the breaking banner for confirmed, time-sensitive changes. | Original report, player news and depth chart |
| Sentiment | Most positive, most negative and most discussed players. Show mention counts and a supporting headline for the selected day, week or month. | Supporting articles and player history |
| Waiver activity | Most added players on Sleeper over 24 hours, with position, team, counts and a dated explanation when available. | Player profile, comparison and league availability where verified |
| League leaders | Actual season fantasy points by position and scoring format. Label the last completed week included. | Game log and weekly performance |
| This week | Upcoming matchups and projection changes where comparable snapshots exist. | Matchup, projections and Start/Sit |

Use two columns on desktop. On mobile, stack urgent news, adds, sentiment and
leaders in that order. Show a few rows per section with a clear path to the full
list. Keep operational metrics such as passing test counts off the manager view.

### Example of a pickup worth investigating

Suppose a backup RB enters the most-added list on Tuesday. Show the Sleeper
count and capture time. If a team report confirms the starter missed practice,
link it and show the backup's recent workload. A missed practice alone does
not establish that the starter is out. If the news feed offers no explanation,
label the spike **Reason unknown** and offer a news search. Keep pickup
popularity separate from a recommendation to spend FAAB.

### Data and implementation plan

| Existing source | Next step |
| --- | --- |
| [News routes](../web/api/routers/news.py) and [Sentiment Pulse](../web/frontend/src/features/nfl/components/sentiment-pulse.tsx) | Reuse top stories and sentiment rankings. Deduplicate syndicated stories. Require comparable windows and sufficient coverage before labeling a player a mover. |
| [Sleeper ingestion](../scripts/ingest_sentiment_sleeper.py) | Expose the stored 24-hour add counts through a read-only API. Verify that the deployed backend receives the snapshots. Capture drops separately and review position filters before promising K or DST coverage. |
| [Games routes](../web/api/routers/games.py) | Start with `/api/games/leaders`. Add last completed week, last three and last five games, then passing, rushing, receiving, defense, opportunity, red-zone and team stats. Show games played alongside per-game values. |
| [Weekly report](../web/frontend/src/features/nfl/components/weekly-report-view.tsx) and [watchlist](../web/frontend/src/features/nfl/components/watchlist-panel.tsx) | Reuse injury and matchup summaries. Carry the user's scoring selection into linked views. Keep actuals and forecasts visually distinct. |
| [Freshness checks](../web/api/routers/health_freshness.py) | Show freshness per source. Distinguish missing, stale, degraded and genuinely empty results. Keep healthy sections usable if another source fails. |

For pickup changes, compare consecutive non-overlapping 24-hour windows from
the same provider. A player absent from a capped list has an unknown count.
Show **New to list** when appropriate. Suppress percentage changes when the
previous count is missing or zero. Never sum overlapping snapshots.

### Follow-up releases

- **Personal filters** — All NFL, My Players, My Leagues and Watchlist. Show
  availability separately for each connected league. Keep unknown availability
  explicit when a roster sync fails.
- **Activity and opportunity** — Add fastest risers, most dropped, position
  filters and streaming candidates. Pair changes in sentiment and adds with
  snap share, targets, carries, red-zone work and injuries. Flag potential
  breakouts, overlooked opportunities, regression risks and injury beneficiaries.
  Show the evidence and test each rule on prior weeks before using it for advice.
- **Weekly priorities** — Lead with results and injuries Monday, waiver research
  Tuesday, claim outcomes and practice updates Wednesday, kickoff decisions
  Thursday, injury designations Friday, contingencies Saturday and inactives
  Sunday. Switch to free agency, draft, depth charts and ADP in the offseason.

### Release checks

- A signed-out mobile visitor can reach a source article, a trending player
  and a season leader without connecting a team or scrolling horizontally.
- A scoring change matches the underlying leaderboard for the same season and
  position. An unfinished game stays out of completed-week totals.
- Test a missing prior snapshot, a player outside the top list, an unresolved
  player ID, duplicate stories, a stale feed and a failed league sync.
- A manager can distinguish a league-specific free agent from a popular NFL
  pickup and see when that availability was checked.

## Broader product priorities

Keep the main navigation focused on **NFL Pulse**, **My Teams**, **Research**,
**Tools** and **Track Record**. Extend existing views where possible.

| Order | View | Decision it should support |
| --- | --- | --- |
| 1 | My Teams | Across Sleeper, ESPN and Yahoo, surface lineup changes, injury exposure, waiver priorities and the next lock time in league scoring. |
| 1 | Waiver planner | Compare a pickup against the actual drop, lineup gain, FAAB history, fallback claims and upcoming streaming needs. Follow the [team management plan](../.planning/TEAM_MANAGEMENT_INTELLIGENCE.md). |
| 1 | Player trends | Compare the last 3, 5 or 8 games with the season. Pair workload and efficiency with GIQ versus consensus differences and supporting evidence. |
| 2 | Team pages and matchup explorer | Trace a player's matchup through depth charts, personnel, pace, opponent tendencies, injuries, weather and implied totals. |
| 2 | Data explorer | Filter historical stats, inspect metric definitions and freshness, plot relationships, save queries and export results. |
| 2 | Recommendation report card | Freeze advice, eligible alternatives, scoring and timestamps before kickoff. Report outcomes, points gained or lost, sample size and missed coverage by decision type. |
| 3 | Sunday game center | Preserve FLEX options and show eligible late replacements before earlier games lock. Add live scoring only with a reliable feed. |
| 3 | Scenario simulator | Estimate workload changes when a starter sits or a QB changes. Label assumptions and validate estimates against historical absences. |
| 3 | League power rankings and playoff simulator | Compare actual and all-play records, schedule strength and remaining scenarios. Validate league rules and probability calibration before publishing odds. |

## Trust checks before expanding recommendations

Reproduce these observations against the current deployment before opening fixes.

- **Start/Sit** — Compare a pair with one missing projection against a pair
  with both available. Identify the missing player and preserve valid data
  when the week is published.
- **Confidence** — Show the point advantage directly. Reserve win probabilities
  for calibrated estimates. Publish observed floor-to-ceiling coverage alongside
  the intended coverage.
- **Accuracy** — Separate live results from backtests, show missing weeks and
  distinguish unpublished forecasts from pending outcomes. Use the same period
  and scoring labels on the dashboard and detailed scorecard.
