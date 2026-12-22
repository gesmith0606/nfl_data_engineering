---
name: weekly-waivers
description: Weekly fantasy waiver recommendations for George's leagues (Mantis = Sleeper dynasty superflex TE-premium; La Liga = ESPN half-PPR; Feetball = Yahoo half-PPR). Reads league context first, then the waiver reports, gives claims with bids and drops, and files the agreed ones after George's OK. Use when the user says "waivers", "who should I pick up", "FAAB bids", "claims for this week", "get ready for waivers", or "submit my claims". NOT for lineups (scripts/set_lineups.py), drafts (draft-agent), or trades (scripts/trade_scan.py).
argument-hint: "[league: mantis | la_liga | feetball | all] [week]"
allowed-tools: Bash, Read, Write
---

Recommend waiver claims the way a sharp league-mate would: from the league outward, not from one
week's projections.

Read when needed:
- `references/filing.md`: at Step 6, before building the claims file or touching a site.
- `references/evidence.md`: before quoting a score or accuracy figure, changing a rule or tuned
  number, or answering "why".
- `docs/WEEKLY_WAIVER_RUNBOOK.md`: full checklist, manual pool refresh, Yahoo token set-up, ledger.

## Gate: no recommendation before the tools have run
Do not name a player, a bid or a drop until `league_context.py` AND `waiver_wire.py` have run for that
league in this session. If a command fails, say so and fix it; do not substitute your own read of the
raw data.

## The loop: recommend -> George confirms ONCE -> you file
One run = one table for all three leagues, one "yes", then you file. No mid-run detours: a dead route
is reported by Step 0 and worked around, not debugged with him. Infrastructure fixes go after the
claims are filed, or into a separate session.

**Only Mantis, La Liga and Feetball.** Never read a league that is not George's; `config.our_league`
raises for anything marked `owned: False`, and you never reach past that refusal.

`$ARGUMENTS` is `[league] [week]`. Default: `all`, the upcoming week. On Monday before MNF pass the
NEXT week explicitly; the resolver still says the current one.

## Step 0: Preflight (always first)
```bash
git pull
python scripts/waiver_preflight.py --build-board
```
- It checks the board, last week's claims, the pool files and the logins, then prints the ROUTE to
  read and file per site. Follow the printed routes; do not probe dead ones again. Two printed file
  routes are out of date: use Step 6 for **Mantis** and **Yahoo**.
- If `last_claims` is FAIL, resolve last week's outcomes first (`check_pending_claims.py`, or read the
  site). A claim that did not land changes this week's needs.

## Step 1: Data is current
Believe the warning `waiver_wire.py` prints when HEAD is 3+ days old. A missing board is built by
`--build-board` (~2 min), or by
`gh workflow run weekly-pipeline.yml --ref main -f season=2026 -f week=N`.

## Step 2: League context, before any recommendation
```bash
python scripts/league_context.py --league mantis
python scripts/league_context.py --league la_liga --espn-browser   # or ESPN cookies / --espn-json <file>
```
- Feetball: the Yahoo API is approved, read-only. Run `python scripts/yahoo_auth.py --check` first. On
  a 401 `additional_authorization_required` this machine's token is stale: restore it per the
  runbook's "Yahoo API access". Never tell George the API is unapproved, or fall back to browser
  workarounds, before that check. FAAB per team and Transactions still come from the site.
- Note our FAAB against every rival's, the room's median/p75 winning bid, and our recent adds and
  drops. Do not re-buy a player we just cut or repeat a churn pattern that failed.

## Step 3: Waiver reports
```bash
python scripts/refresh_league_pools.py --league all --week N    # no browser; preflight runs it when stale
python scripts/waiver_wire.py --league mantis --week N
python scripts/waiver_wire.py --league <la_liga|feetball> --week N \
  --roster-file data/draft/<league>_2026_roster.txt --rostered-file data/draft/<league>_2026_all_rostered.txt
python scripts/player_dossier.py <candidates.txt>               # usage, injuries around them, matchup
```
Never run a report on a roster file not refreshed today. For priced bids and `[demand]` add
`--espn-browser` (ESPN), or `--transactions-file` (the saved `/f1/658684/transactions` page text; page through "Next 25"
for more history) plus `--faab N` (Yahoo).

Read the report in this order:
1. **`-- INPUTS NOT READ --`**: what the run guessed. Say so before quoting any number it touches.
2. **`-- Claim targets --`**: one list, ordered by gain to MY lineup over the next four weeks, plus
   dynasty value on Mantis. It orders claims by what they do for the lineup; do not promise it picks
   better players. #1 is not meaningfully better than #5-10: treat the top ten as one set and break
   ties on role, snaps and news.
3. **FIT** (STARTS / BENCH+ / depth / no help), a weekly verdict against my roster. **Redraft (La
   Liga, Feetball): never recommend a "no help" player, however hot.** Dynasty: advisory only, since
   an asset buy often reads "no help" this week.
4. **RENTAL / ENDING**, before the points. `ENDING<-NAME` means that team-mate is returning and the
   role is going away now. It predicts snaps, not next-week points.
5. **SNAP over ADDS.** Adds are belief, snap share is fact. Where they disagree believe SNAP. ADDS
   counts all of Sleeper: never price a claim off it.
6. **Roster mechanics** (Step 4), then `-- Sanity --` (Step 4c).

Find out WHY a player is trending (who is hurt, with what, for how long) before recommending him.
Commit the run records in `data/waivers/reports/`; `scripts/waiver_scorecard.py` scores them later.

## Step 3b: Every slot the league has
Cover every slot in `roster_positions`: Mantis has no K or DEF, La Liga has D/ST only, Feetball has both.
Refresh the pool from the league site first (format in the script's docstring; the API refresh leaves
Yahoo's SITE projections blank), then:
```bash
python scripts/stream_dst_k.py --pool data/draft/<league>_2026_dstk_pool.txt --week N
```
It flags SWAP/KEEP on a two-source rule and looks three weeks ahead for byes. A DEF-for-DEF swap costs
no roster spot.

## Step 3c: LOOK UP BEFORE ADVISING (mandatory, before any table)
The local feed runs once a day and reads injuries and practice notes only. It misses holdouts,
retirement hints, trade requests, benchings and anything since the morning. Clear every line of the
report's **`-- LOOK UP BEFORE ADVISING --`** block with a web search (**extended mode, today's date in
the query**):
1. **`ADDS BEHIND MY PLAYER`**: a 100k+ add who shares team and position with a player of ours. Search
   OUR player first, by name, for today.
2. **`ADDS, NO NEWS`**: find out whose role he inherits and why now. The RENTAL tag is only a guess.
3. **`MY STARTERS, NO NEWS`**: search each one once per run, in every league, for off-field news as
   well as health.

`news-thin` (under 10 flags league-wide) means a thin feed, not a quiet week. `N = 0` flags means
*unknown*: say so. Report what you found and what is unconfirmed. George should hear it from you first;
how to weigh it is his call.

## Step 3d: Read the news for the shortlist
For the 3-5 candidates it comes down to, read the articles; do not count flags:
```bash
python scripts/player_news.py "Roschon Johnson" "Dalton Schultz" --days 5
```
No articles is not good news; it is no news.

## Step 4: Decide
**Every league: start from MY roster.** Would he start, or cover a real bye or injury hole? If he ranks
below our own bench at his position, pass (Mantis asset buys excepted).

**Mantis (dynasty): value over points**
- Rank by dynasty value + age + a real path to a role. A fill-in for a starter out 1-3 weeks is a
  rental: $0-5 or skip.
- Never drop a young (<=24) player with a role path for a one-week streamer. Drop the lowest dynasty
  value with no role first (old backups).
- Stream a QB only when Lamar/Dak/the QB3 cannot cover a week.
- Use the 3 taxi slots for rookies and 2nd-years; swap out the lowest-value, falling one.

**La Liga / Feetball (redraft)**
- Judge on rest-of-season role and this week's two-source BLEND. One-source edges are coin flips.
- George prefers RB/WR depth over a second TE.
- Typical winning bids: ESPN $3-4; Yahoo $0-3 ($5 wins non-consensus adds).
- **Feetball is a KEEPER league.** Before proposing any drop read
  `data/draft/feetball_2026_keepers.txt` (2026: Luther Burden III, Colston Loveland). Keepers are never
  drop candidates, and young players on cheap slots carry keeper value. Only then weigh the drop
  against the pickup's projected edge.

**Drops and roster mechanics**
- Read the "Roster mechanics" block before naming a drop: open active slots, IR/taxi use, which injury
  statuses this league's IR accepts, and IR-eligible players on our bench (moving one frees a slot).
- `1 open` means the claim needs NO drop.
- An "Out" player cannot use a free IR slot unless `reserve_allow_out` is set (Mantis: not set).
- On ESPN and Yahoo the block is partial. `IR accepts: unknown` means confirm on the site in Step 4b.
- Anyone in the **current** lineup is off the drop list (gated as `start-drop`).

**Bids: use the report's `BID $N`** and deviate only with a reason you state.
- It is built from what this room paid for HIM, then which rivals are thin at his position with money
  and a bidding record, then the room's median. It caps at a quarter of our remaining budget.
- `[demand]` is the first check: `unclaimed`, `held $N wkN`, or `cut wkN (was $N), free Nwk`. The room
  median/p75 is the price of a CONTESTED player, a fallback only when he has no history. If he sits
  free while producing, ask what the other managers know before paying up.
- Mantis bids show the chance to win (`BID $2 (wins ~83%; $2 for 80%; worth $123)`). Pick a price from
  that line or pass; never inflate "to be safe", since a lost bid costs nothing. The dynasty weight and
  bid dials are George's choices, not fits.
- ESPN/Yahoo bids use the older model, and Yahoo has no rival model: check rivals' needs yourself.
- An ENDING role is worth $1. A `depth` player gets the room-median floor at most.
- Check rivals' remaining budgets and keep ~25% of the original budget for a real starter injury.

## Step 4b: Confirm every add and drop LIVE (mandatory, never skip)
Pool files go stale within hours. Right before presenting, check on the site that each ADD is still
unrostered and each DROP is on our roster:
- Sleeper: `/league/<id>/rosters`; search `players` + `taxi` + `reserve` of all teams.
- ESPN: `kona_player_info` with `filterStatus FREEAGENT,WAIVERS`, and `mRoster` for drops. Read
  `mSettings` slot counts before suggesting IR moves (La Liga has 0 IR slots).
- Yahoo: Players page `status=A` (`W (date)` = on waivers) and our team page.

Show a table (player -> live status -> source). Label anything unverified UNVERIFIED, never available.

## Step 4c: The sanity gate
`waiver_wire.py` ends with `-- Sanity -- N critical, N warnings`, clean or not, and exits 1 on any
CRITICAL. If you cannot see that line you are reading filtered output, not a pass. To run it alone:
`python scripts/sanity_check_waivers.py --league <league> --week N`.
**If it fails, fix the cause; do not present the report with a note.** `add-spike` and `news-thin`
warnings mean Step 3c is not finished.

## Step 5: ONE table, ONE question
Per league: our FAAB against the room, then each claim as `player — bid — drop — why`, then tempting
names not to claim and why, then what to re-check before the run (practice reports, MNF). Waivers clear
Wednesday morning in all three leagues. Number every claim and roster move (IR moves too) across the
leagues and end with ONE question: which numbers to file. Say which route files each. His "yes" / "go
ahead, not #3" is the OK for Step 6; do not ask again per claim.

## Step 6: File, only after George's explicit OK
**Read `references/filing.md` first.** Never file on your own or from a cron.
1. Build `data/draft/claims_week<N>.yaml` with `waiver_wire.py --emit-claims`; never hand-type a bid.
2. Dry run `python scripts/submit_claims.py --claims data/draft/claims_week<N>.yaml` and show George the
   table. `--submit` only after his yes to that table.
3. **La Liga:** `--submit`, or `tab_snippet.py espn` in Chrome when preflight says so.
4. **Feetball:** click through Yahoo's own add/drop form. The Yahoo snippet, which `--submit` shares,
   filed nothing for claims with a drop on 2026-12-22, so leave Feetball out of the `--submit` file.
5. **Mantis:** click through sleeper.com's own UI in George's logged-in Chrome. `submit_claims.py` never
   submits it, and scripted calls to Sleeper's private API are off limits.
6. Read every claim back on the site and show CONFIRMED / NOT FOUND per claim.

**Never re-post an unclear outcome** (`UNKNOWN`, `form_again: true`, a timeout): a retry can spend FAAB
twice. Run `python scripts/check_pending_claims.py --league all` or read the team page first.

## Is this skill any good?
`python scripts/audit_waiver_skill.py` (`--offline` needs no league data) scores MACHINERY and ADVICE
separately. Quote both; sound machinery is not good advice, and a failing advice check is a finding, not
a broken test. `python scripts/backtest_claim_outcomes.py --league <L> --pool` compares our claims with
the room's: quote the pooled number and the median.
