# Season scorecard - 2026 half_ppr

Published board vs Sleeper (consensus) vs trailing-3-game average, matched player-weeks (played, consensus >= 5, on our board). Gap = ours - Sleeper MAE (positive = we are worse).

Week 8, 9, 10, 12, 14: no published board - excluded from every number below.

- Week 8: no board file
- Week 9: no board file
- Week 10: no board file
- Week 12: no board file
- Week 14: no board file

Week 16: not graded yet - excluded from every number below.

- Week 16: no results yet

Kickoff cutoff: each player is graded on the last board and the last Sleeper snapshot captured before his own kickoff (board = filename timestamp, UTC; Sleeper = `projected_at`; kickoffs = schedule ET -> UTC).

Excluded player-weeks (not graded on a later file): 22 - no board before kickoff: 22. Listed in `scorecard_excluded*.csv`; capture times of every graded row in `scorecard_player_weeks*.csv`.

## By position (all weeks pooled)

| Pos | n elig | missing | fallback | n | MAE ours | MAE Sleeper | MAE t3 | gap | gap (no fallback) | gap (miss=0) | rho ours | rho Sleeper | rho t3 | band cov | SD ratio |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 287 | 7 | 4 | 280 | 6.39 | 5.94 | 6.82 | +0.446 | +0.461 | +0.595 | 0.212 | 0.357 | 0.203 | 0.66 | 1.17 |
| RB | 442 | 14 | 2 | 428 | 5.51 | 5.15 | 5.95 | +0.364 | +0.367 | +0.526 | 0.484 | 0.543 | 0.440 | 0.57 | 1.07 |
| WR | 621 | 15 | 6 | 606 | 5.34 | 5.25 | 5.73 | +0.088 | +0.080 | +0.225 | 0.345 | 0.388 | 0.302 | 0.50 | 0.86 |
| TE | 258 | 5 | 1 | 253 | 4.77 | 4.60 | 5.19 | +0.167 | +0.168 | +0.259 | 0.254 | 0.261 | 0.160 | 0.50 | 1.36 |
| ALL | 1608 | 41 | 13 | 1567 | 5.48 | 5.24 | 5.90 | +0.240 | +0.240 | +0.379 | 0.324 | 0.387 | 0.276 | 0.55 | 1.01 |

## By week (all positions)

| Week | n elig | missing | fallback rows | MAE ours | MAE Sleeper | MAE t3 | gap | gap (no fallback) | gap (miss=0) |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 153 | 8 | 0 | 6.30 | 6.03 | 6.36 | +0.272 | +0.272 | +0.540 |
| 2 | 174 | 1 | 0 | 5.55 | 5.43 | 6.27 | +0.124 | +0.124 | +0.176 |
| 3 | 176 | 8 | 0 | 5.04 | 5.02 | 5.45 | +0.021 | +0.021 | +0.257 |
| 4 | 172 | 4 | 0 | 5.35 | 5.29 | 5.88 | +0.062 | +0.062 | +0.239 |
| 5 | 165 | 9 | 0 | 5.89 | 5.48 | 6.62 | +0.411 | +0.411 | +0.757 |
| 6 | 142 | 1 | 0 | 5.50 | 5.32 | 5.53 | +0.183 | +0.183 | +0.224 |
| 7 | 141 | 1 | 0 | 5.23 | 5.09 | 5.24 | +0.146 | +0.146 | +0.228 |
| 11 | 148 | 4 | 4 | 4.72 | 4.52 | 5.48 | +0.199 | +0.181 | +0.361 |
| 13 | 157 | 3 | 6 | 5.76 | 5.20 | 6.34 | +0.552 | +0.580 | +0.636 |
| 15 | 180 | 2 | 3 | 5.49 | 5.06 | 5.74 | +0.435 | +0.442 | +0.379 |

## Week x position

| Week | Pos | n | missing | MAE ours | MAE Sleeper | MAE t3 | bias ours | rho ours | rho Sleeper |
|---|---|---|---|---|---|---|---|---|---|
| 1 | QB | 26 | 1 | 6.33 | 6.45 | 6.51 | -1.43 | 0.337 | 0.492 |
| 1 | RB | 38 | 3 | 7.64 | 6.94 | 7.71 | -2.40 | 0.496 | 0.642 |
| 1 | WR | 57 | 4 | 5.66 | 5.42 | 5.29 | +0.00 | 0.220 | 0.324 |
| 1 | TE | 24 | 0 | 5.66 | 5.56 | 6.60 | -0.36 | -0.007 | -0.030 |
| 2 | QB | 30 | 0 | 8.19 | 7.63 | 8.77 | -3.39 | 0.074 | 0.090 |
| 2 | RB | 48 | 1 | 3.94 | 4.13 | 5.20 | -0.12 | 0.610 | 0.611 |
| 2 | WR | 72 | 0 | 5.61 | 5.46 | 5.77 | -1.47 | 0.299 | 0.450 |
| 2 | TE | 23 | 0 | 5.28 | 5.12 | 6.81 | -2.43 | 0.173 | 0.164 |
| 3 | QB | 28 | 2 | 5.54 | 5.59 | 6.33 | -0.61 | 0.036 | 0.117 |
| 3 | RB | 48 | 1 | 5.11 | 4.96 | 5.58 | +0.85 | 0.533 | 0.530 |
| 3 | WR | 68 | 3 | 4.71 | 4.80 | 5.22 | -1.04 | 0.335 | 0.325 |
| 3 | TE | 24 | 2 | 5.30 | 5.12 | 4.84 | +1.15 | 0.273 | 0.153 |
| 4 | QB | 31 | 1 | 5.52 | 4.42 | 5.42 | +2.07 | 0.192 | 0.440 |
| 4 | RB | 45 | 0 | 6.06 | 6.49 | 6.06 | -0.94 | 0.496 | 0.412 |
| 4 | WR | 64 | 2 | 5.33 | 5.26 | 6.18 | -0.70 | 0.215 | 0.267 |
| 4 | TE | 28 | 1 | 4.07 | 4.40 | 5.45 | -0.87 | 0.315 | 0.098 |
| 5 | QB | 28 | 1 | 6.52 | 6.04 | 7.83 | -0.10 | 0.365 | 0.627 |
| 5 | RB | 46 | 1 | 6.02 | 5.56 | 6.04 | -0.10 | 0.481 | 0.502 |
| 5 | WR | 56 | 5 | 5.48 | 5.19 | 6.41 | +0.09 | 0.539 | 0.543 |
| 5 | TE | 26 | 2 | 5.84 | 5.32 | 6.80 | +0.30 | 0.276 | 0.319 |
| 6 | QB | 26 | 0 | 6.08 | 5.14 | 5.15 | +3.01 | 0.238 | 0.551 |
| 6 | RB | 37 | 1 | 5.76 | 5.61 | 6.15 | +0.74 | 0.426 | 0.429 |
| 6 | WR | 54 | 0 | 5.01 | 5.27 | 5.08 | -0.39 | 0.221 | 0.223 |
| 6 | TE | 24 | 0 | 5.58 | 5.17 | 6.00 | +0.86 | 0.048 | 0.106 |
| 7 | QB | 27 | 0 | 5.43 | 5.53 | 5.83 | +0.44 | 0.512 | 0.498 |
| 7 | RB | 38 | 1 | 5.42 | 5.00 | 5.19 | -2.39 | 0.446 | 0.525 |
| 7 | WR | 47 | 0 | 5.65 | 5.51 | 5.31 | -0.34 | 0.518 | 0.476 |
| 7 | TE | 28 | 0 | 4.08 | 4.08 | 4.60 | -1.14 | 0.395 | 0.287 |
| 11 | QB | 25 | 1 | 5.44 | 5.39 | 6.55 | -0.22 | 0.236 | 0.381 |
| 11 | RB | 39 | 3 | 5.10 | 4.89 | 6.09 | +0.69 | 0.595 | 0.617 |
| 11 | WR | 56 | 0 | 4.78 | 4.29 | 5.46 | +0.69 | 0.465 | 0.586 |
| 11 | TE | 24 | 0 | 3.21 | 3.56 | 3.42 | +0.57 | 0.475 | 0.629 |
| 13 | QB | 28 | 0 | 7.43 | 6.72 | 9.18 | +0.55 | -0.051 | 0.010 |
| 13 | RB | 41 | 2 | 5.21 | 3.80 | 6.59 | +0.72 | 0.367 | 0.600 |
| 13 | WR | 61 | 1 | 5.68 | 5.86 | 5.93 | -0.18 | 0.379 | 0.391 |
| 13 | TE | 24 | 0 | 4.92 | 4.17 | 3.64 | +0.88 | 0.257 | 0.564 |
| 15 | QB | 31 | 1 | 7.11 | 6.39 | 6.46 | -0.89 | 0.185 | 0.366 |
| 15 | RB | 48 | 1 | 5.29 | 4.41 | 5.29 | -0.54 | 0.392 | 0.563 |
| 15 | WR | 71 | 0 | 5.51 | 5.43 | 6.44 | +0.08 | 0.255 | 0.291 |
| 15 | TE | 28 | 0 | 4.00 | 3.74 | 3.93 | +1.37 | 0.336 | 0.319 |

## Graded rows by projection_source

| week | consensus_fallback | heuristic | hybrid |
|---|---|---|---|
| 1 | 0 | 0 | 145 |
| 2 | 0 | 0 | 173 |
| 3 | 0 | 0 | 168 |
| 4 | 0 | 0 | 168 |
| 5 | 0 | 0 | 156 |
| 6 | 0 | 0 | 141 |
| 7 | 0 | 0 | 140 |
| 11 | 4 | 0 | 140 |
| 13 | 6 | 19 | 129 |
| 15 | 3 | 24 | 151 |

Definitions: MAE/bias pool matched rows. rho = mean of within (week, position) Spearman, groups of >= 10 (`src/consensus_metrics.py`). `gap (miss=0)` scores eligible players with no board row as 0. `consensus_fallback` rows carry Sleeper's own number, so `gap` flatters us by their share; `gap (no fallback)` drops them from both sides. band cov = share with floor <= actual <= ceiling. SD ratio = SD(ours)/SD(Sleeper) on matched rows. t3 columns skip players with no prior game (n_t3 in the CSV).
