# Weekly waiver runbook (in-season Tuesdays)

Leagues: **Mantis** (Sleeper, `Gforceee`, superflex TE-premium dynasty), **La Liga** (ESPN
`teamId=1`, half-PPR, 2 FLEX, no K), **Feetball** (Yahoo `/f1/658684/10`, half-PPR, 3 WR).
Those three are the whole list. `waiver_wire.py` / `set_lineups.py` /
`league_context.py` refuse any league marked `owned: False` (`config.our_league`);
don't work around that, it is load-bearing — advice was once written for a stranger's
team before anyone noticed.

## 1. Data is current?
- Tuesday cron (`weekly-pipeline.yml`, 09:20 UTC) must have committed
  `data/gold/projections/season=2026/week=N/` for the UPCOMING week and
  `data/bronze/players/weekly/season=2026/` (last week's actuals). `git pull` first.
- If the board is missing: `gh workflow run weekly-pipeline.yml --ref main -f season=2026 -f week=N`.
- Weekly-mode OURS runs low on stars early in the season — always read the BLEND column.

## 1b. League context before any recommendation
```bash
python scripts/league_context.py --league mantis     # FAAB left per team, winning-bid levels, our moves, dynasty values
python scripts/league_context.py --league la_liga    # ESPN cookies in .env, or --espn-json <saved league JSON>
```
Mantis is dynasty: judge claims on dynasty value + age + path to a role (see the
`weekly-waivers` skill), not one week's projection. By week 3 of 2026 we had spent
$602 of $1000 (league median $42) on backup-QB/RB streamers — don't repeat it.

## 2. Refresh the exact free-agent pools
**One command, no browser** (ESPN over the `.env` cookies, Yahoo over the read-only API;
`waiver_preflight.py --build-board` runs it for you when the files are over 12h old):
```bash
python scripts/refresh_league_pools.py --league all --week N
```
`--source cdp` is the older route (Chrome started with `--remote-debugging-port=9222
--user-data-dir=<profile>`, logged into ESPN + Yahoo, one tab open on each site); it is the
only one that carries Yahoo's own DEF/K projections.
Writes every `data/draft/{la_liga,feetball}_2026_*` pool file below plus the gitignored
`data/external/espn/la_liga_2026_league.json` for `league_context.py --espn-json`.
Manual fallback (no debug Chrome) — read the sites with claude-in-chrome as below.

### Manual fallback (claude-in-chrome)
- **ESPN**: League Rosters page → all 178 rostered names → `data/draft/la_liga_2026_all_rostered.txt`;
  my team page → `data/draft/la_liga_2026_roster.txt`. (API works from the logged-in tab:
  `lm-api-reads.fantasy.espn.com/.../leagues/1493260?view=mRoster&view=mTeam`, `kona_player_info`
  with `filterStatus FREEAGENT,WAIVERS` gives ESPN's own projections + %rostered.)
- **Yahoo**: Players page `status=A` sorted by week proj (QB/RB/WR/TE pages, 25 per page) →
  `data/draft/feetball_2026_available.txt`; team page → `feetball_2026_roster.txt`;
  `status=T` (taken) → `feetball_2026_league_rosters.txt` for the trade scanner.
- **Sleeper**: nothing to do, rosters are read live.

## 3. Run
```bash
python scripts/waiver_wire.py --league mantis
python scripts/waiver_wire.py --league la_liga  --roster-file data/draft/la_liga_2026_roster.txt  --rostered-file  data/draft/la_liga_2026_all_rostered.txt
python scripts/waiver_wire.py --league feetball --roster-file data/draft/feetball_2026_roster.txt --available-file data/draft/feetball_2026_available.txt
python scripts/player_dossier.py data/draft/weekN_candidates.txt   # usage / injuries / matchup per candidate
python scripts/set_lineups.py --league mantis                        # Sleeper lineups (ESPN/Yahoo: compare by hand)
python scripts/trade_scan.py feetball|la_liga|mantis                 # ROS value, optimal lineups, win-win swaps
python scripts/stream_dst_k.py --pool data/draft/feetball_2026_dstk_pool.txt   # DEF/K streaming (also la_liga)
```

## 3b. Team defense and kicker (La Liga: DEF only; Feetball: DEF + K; Mantis: neither)
- Pull the pool from each site in Chrome with the site's own week projection:
  - **ESPN**: `kona_player_info` with `filterSlotIds [16]` (D/ST), `filterStatus FREEAGENT,WAIVERS`,
    plus my D/ST from `mRoster` -> `data/draft/la_liga_2026_dstk_pool.txt`.
  - **Yahoo**: Players page `status=A&pos=DEF` and `pos=K` with `stat1=S_PW_<week>`, plus my
    K/DEF from the team page -> `data/draft/feetball_2026_dstk_pool.txt`.
  - Format: `MINE|DEF|PHI|8.8`, `MINE|K|Cameron Dicker|8.5`, `DEF|NYG|7.9`, `K|Eddy Pineiro|10.0`.
- Run `python scripts/stream_dst_k.py --pool data/draft/<league>_2026_dstk_pool.txt`.
  Sources: SITE projection, Sleeper, and Vegas (opponent implied total for DEF, own implied for K;
  live odds this week, schedule lines or points-for/against form for the 2-week look-ahead).
  SWAP only when projection and Vegas both clear the bar; also check byes in the look-ahead.
- Defenses/kickers usually clear at $0-1 — don't spend real FAAB on them.

## 4. Bid norms (see vault `fantasy-faab-bid-history-2026`)

**Price the player before the room.** `waiver_wire.py` prints a `[demand]` bracket per
free agent — `unclaimed`, `held $N wkN`, or `cut wkN (was $N), free Nwk`. That is what
these managers have paid for *him*, and it is the first anchor. The medians below
describe a CONTESTED player and apply only when he has no history. 2026-10-21: Jalon
Daniels read `cut wk4 (was $1), free 3wk` after three straight 13-point starts while
the Mantis median said $12; $1 won him. A player sitting free while producing is
information — ask what the other nine managers know before paying a premium.

Measured from each league's own transaction log (`league_context.py`), through week 7
of 2026 — re-measure rather than trusting these:

- Mantis ($1000, n=49): median winning bid **$12**, p75 **$55**, max $450. The max is
  real (a $450 RB claim in wk3), so the tail is fat; the middle is not.
- La Liga ($100, n=39): median **$4**, p75 **$10**, max $81. Two teams empty their
  budget each year — by week 7 2026 both were already at $0 and could not bid at all.
- Feetball ($100): the room bids $0-3. $5 wins anything that is not a consensus hot add.

Remaining budget is not the same as willingness to spend: in La Liga the three teams
with full budgets through week 7 had spent $0, $0 and $1 all season. Read the
transaction counts, not just the money left.

Re-measure with `python scripts/backtest_bid_model.py --league mantis`. It replays
every paid waiver add, pricing each from only what was knowable before that week,
against two baselines.

```
  rule          n  median err   mean err  within $5
  model        51          7$      47.3        45%
  median       51         22$      47.6         4%
  minimum      51         10$      47.9        43%
```

It fails (exit 1) when the model loses to either naive rule, and
`--max-median-error N` adds a bound so drift is caught by a check rather than by a
bad claim.

**Read the decision view first.** Absolute error measures distance to the winning
price, which conflates "we misjudged him" with "we correctly refused to overpay" —
declining a $450 claim is not a $443 error, and that is the whole of the ~$47 mean.

```
  wins    20  median overpay $3  total FAAB wasted $46
  losses  31  median winning price $50  (7 went for $100+, 9 for $20 or less)
```

Across a whole season the advice wins 20 of 51 contested claims for **$46 of wasted
FAAB in total**, and the 31 it loses went for a median of $50. That is a deliberate
posture, not an error rate. The one soft spot worth watching: 9 of those losses went
for $20 or less, so there is a cheap band where the model is a little too frugal.

### Verdict: do NOT bump the unclaimed floor to chase them (HOLD, 2026-10-22)

Swept a targeted bump — raise the floor only for players with no history in this room,
leaving players we cut at $1:

| unclaimed floor | wins | FAAB wasted | losses | of those, <=$20 |
|---|---|---|---|---|
| **$4 (shipped)** | **20** | **$46** | **31** | **9** |
| $8 | 21 | $106 | 30 | 8 |
| $12 | 25 | $174 | 26 | 4 |
| $16 | 26 | $254 | 25 | 3 |
| $20 | 27 | $341 | 24 | 2 |
| $25 | 29 | $457 | 22 | 2 |

Every marginal win costs **$26-42 in extra waste** — for players the room itself
priced at $20 or less. At a $12 floor you would spend $128 more to acquire roughly
$60-100 of player. The cheap band is real and not worth closing; leave the floor
where it is unless the room's prices change. Note that
bidding $1 every time is a strong baseline in this room — the model has to earn its
place against that, not against the median rule.

### Verdict: do NOT escalate for dynasty value (HOLD, 2026-10-22)

Tested on all 51 real Mantis winning bids. The seven bids over $100 went to
young high-value assets (median dyn 1197, age 24 vs 915/26 below $100), which
looks like a rule — but correlation between bid and dynasty value is only
**+0.20** on n=50, and escalating on it made the backtest worse at every
threshold tried:

| variant | median error | mean error |
|---|---|---|
| baseline (shipped) | **$6** | **$46.8** |
| dyn p75, 3x median | $14 | $47.5 |
| dyn p75, 6x median | $14 | $51.1 |
| dyn p60, 4x median | $42 | $55.1 |
| dyn p50, 4x median | $43 | $56.8 |

Two more hypotheses were tested the same day and also rejected:

| hypothesis | correlation with winning bid |
|---|---|
| dynasty value | +0.20 (n=50) |
| week of season | +0.05 (n=51) |
| bidder's prior spend | -0.09 (n=51) |
| last week's fantasy points | -0.01 (n=51) |

That last one is the most telling. The seven bids over $100 went to players
whose **median prior-week score was 4.7 — identical to the players who went
for under $100**. They were not breakout chases; they were speculative buys.
A classifier on a big recent game reaches 13% precision at best.

Replicated in a second league: Mahomo's gives the same correlation (-0.02,
n=15), and its priciest adds also scored *less* the prior week than the cheap
ones (7.4 vs 9.5). Two independent rooms, same answer — the tail is not a
measurement problem we can solve with the data in this repo.

Nothing we record predicts a $450 bid, because it depends on how badly one
manager wants one player. The report surfaces the room's historical max as
context ("but this room has gone as high as $450") and leaves the override to
you.

### What DID move the needle: the no-rival floor (2026-10-22)

Swept against the same 51 bids. A player with no history and no credible rival
used to be priced at a third of the room median; a fifth is better:

| floor | median err | wasted FAAB | claims lost |
|---|---|---|---|
| room median | $22 | — | — |
| /3 (was) | $6 | $96 over 17 claims | 30 |
| **/5 (now)** | $7 | **$46 over 16 claims** | 31 |

Half the waste for one more lost claim, and overpaying was the failure mode
worth fixing. Caveat on the "claims lost" column: the backtest prices every
historical add with no credible-rival information, so it measures the floor's
behaviour, not the full model — live, the rivals term raises the bid.

## 4a. Is the RENTAL/ENDING tag real? (VALIDATED, 2026-10-22)

The tag shipped on reasoning. `python scripts/validate_rental_tag.py` tests its actual
claim against the season's record: reconstruct every RENTAL situation from the official
injury report, split by whether the blocker was still Out the next week, and compare
what happened to the fill-in.

2026 weeks 1-5, fill-ins with a real week-W role (>=20% snaps):

| outcome | blocker RETURNED (n=46) | blocker STAYED OUT (n=34) |
|---|---|---|
| median snap-share change | **-10.5pp** | **-0.8pp** |
| lost >=10pp of snaps | 52% | 32% |
| median points change | +0.0 | -0.9 |

**Read the snap-share row, not the points row.** The tag asserts the role reverts, and
it does — about ten percentage points of snap share, against roughly flat when the
blocker stays out. Points barely separate the groups because scoring depends on far
more than usage; a tag that predicts the role is doing its job even when next week's
points are a coin flip. Re-run it when the season ends to confirm it holds on a full
sample.

## 4b. Sanity gate

`python scripts/sanity_check_waivers.py --league <league>` runs the report and asserts
the invariants in `src/waiver_sanity.py`, exiting 1 on any CRITICAL. Every check is a
mistake that reached the user this season rather than the pipeline:

| check | the correction it encodes |
|---|---|
| `bye` | a player on bye rated STARTS/BENCH+ |
| `ending-role` | real money on a role whose starter is returning (Daniels, $8) |
| `faab-cap` | a bid over a quarter of the budget (Miller, $55 of $392) |
| `room-max` | a bid above anything this room has ever paid |
| `no-demand` | pricing with no `[demand]` history — the median-guessing failure |
| `board-age` | a stale board with four starters projecting healthy |
| `roster-mechanics` | a drop named without knowing the slot or IR rules |

## 5. Waiver clear times
- Sleeper Mantis: Wednesday morning; unclaimed players become instant free agents afterwards.
- ESPN La Liga and Yahoo Feetball: Wednesday ~3am ET.

## 5b. Lineups — all three leagues now
```bash
python scripts/set_lineups.py --league mantis                                  # live roster + deltas
python scripts/set_lineups.py --league la_liga  --roster-file data/draft/la_liga_2026_roster.txt
python scripts/set_lineups.py --league feetball --roster-file data/draft/feetball_2026_roster.txt
```
Mantis reads the live roster, so its SLOT column is **what you have set** and the deltas are
real. ESPN and Yahoo publish no lineup without a login, so there the SLOT column is **what we
recommend** — compare it against your own screen. K and DEF cannot be allocated (our player
registry has no entries for them); `stream_dst_k.py` covers those. Every run also reports last
week's points left on the bench.

## 6. File the claims (one confirmed command)
1. **Generate** the claims file rather than typing it — one command per league:
   ```bash
   python scripts/waiver_wire.py --league mantis --week N --emit-claims data/draft/claims_week<N>.yaml
   ```
   It writes the STARTS/BENCH+ rows with the report's own computed `BID $N`, the next name off
   its drop list, and the reason the model gave, skipping bye players and anything rated no
   help; an open active slot produces a claim with no `drop`. It never overwrites an existing
   file, so the second league's run needs its own path (then paste the rows together).
   On ESPN and Yahoo add `--espn-browser` / `--yahoo-browser`: the computed bid needs the
   demand history AND our remaining FAAB, both of which only the logged-in site read supplies.
   Without the flag the emitter writes nothing and names the flag. On Yahoo, where the login is bot-blocked, pass `--transactions-file` (the Transactions page pasted as text) plus `--faab N` instead: that needs no login at all. Those two platforms have no
   rival model (only Sleeper exposes every rival's roster and budget), so their bids are a
   room-median floor and the reason says so — check who else needs the spot yourself.
   A hand-typed bid is the one number here that never came out of the pipeline, which is why
   it was the thing most often wrong. Edit freely afterwards — but state a reason whenever you
   move a bid off the computed one.

1. The shape it writes, for editing by hand:
   ```yaml
   claims:
     - {league: la_liga,  add: Jaguars D/ST, drop: Bears D/ST, bid: 1, priority: 1}
     - {league: feetball, add: Bo Nix, drop: Cairo Santos, bid: 3}
     - {league: mantis,   add: Braelon Allen, drop: Emanuel Wilson, bid: 55}
   ```
   `bid` is required; `priority` defaults to file order within a league; omit `drop` for an open spot.
   D/STs match on the nickname (`Jaguars`, `Jaguars D/ST`, `Jaguars DEF` are the same). Two
   players with the same name are never guessed between: add `add_id:` / `drop_id:` (the site's
   player id, printed in the error).
1. **ESPN without Chrome (new, opt-in):** add `--espn-http` and the claim goes over plain
   HTTPS with the `ESPN_S2`/`ESPN_SWID` cookies from `.env` instead of through the logged-in
   browser tab — same three guards (SWID present, we own the teamId, the add is still at its
   dry-run status), same return shape. It has only been exercised against stubs, so **file one
   real claim with it under supervision before trusting it**; the browser remains the default.
   It is NOT browserless end to end: the pre-check and the read-back still go through the
   Playwright profile, so with that profile logged out it blocks (2026-12-01, ESPN 401) and the
   route is the Chrome tab (`tab_snippet.py espn`). Preflight prints the route that works.

2. Dry run (sends nothing):
   `python scripts/submit_claims.py --claims data/draft/claims_week<N>.yaml`.
   Every claim is checked live (the weekly-waivers Step 4b rule, automated): the add is on
   waivers, the drop is ours and not a keeper (a configured keepers file that is missing or empty
   blocks the league), the bid fits the FAAB left, no claim for the add is already pending (so a
   re-run never files it twice), and Yahoo's own add/drop form posts to our team, offers the drop
   and files a "Create claim". A free agent (adds immediately, cannot be cancelled) is blocked
   unless `--allow-free-agent` is passed. Any `x` line blocks the whole run.
3. Show George the table. **Only after his explicit OK in chat**, run the same command with
   `--submit`. ESPN + Yahoo claims are filed in priority order. In the browser, right before each
   post, ESPN checks the logged-in account owns our team and Yahoo re-checks the form still files a
   claim for our team (waivers clearing at 3am must not turn a claim into an immediate add). An
   unclear result (timeout, 5xx, Yahoo re-serving its form) stops the run, lists what was NOT
   ATTEMPTED and is never retried (no site has idempotency: a retry can spend FAAB twice); then
   every league is re-read and each filed claim is marked CONFIRMED / NOT FOUND. Exit 0 only when
   everything filed is confirmed; exit 2 otherwise - run `check_pending_claims.py` before anything
   else.
4. Mantis is printed as a checklist; the script never submits it. After George's OK, file it by
   clicking through sleeper.com's own UI in his logged-in Chrome (allowed since 2026-12-01; see
   `.claude/skills/weekly-waivers/references/filing.md`). Scripted calls stay off limits: Sleeper's
   public API is read-only and hides pending claims, and its Terms (updated 2026-10-06,
   §11.1-11.3) ban scripted access to the private API the app uses.
5. Any time, read-only: `python scripts/check_pending_claims.py --league all` - ESPN pending
   claims + this period's outcomes, Yahoo's team-page Transactions box (claims and pending
   trades), Mantis' processed claims.

Notes:
- **Browser**: ESPN + Yahoo run headless in a dedicated Playwright profile
  (`$FANTASY_BROWSER_PROFILE`, default `~/.nfl-fantasy-browser`, outside the repo - never commit
  or share it; it drives the installed Chrome). Log in once by hand with
  `python scripts/league_login.py` (visible window; the script never sees a password), and again
  whenever `python scripts/league_login.py --check` says NOT LOGGED IN. `--headed` on either
  claims script shows the window; only one run can hold the profile at a time. Cookies, Yahoo's
  form crumb and the ESPN member id stay in the browser; the expired `.env` ESPN cookies are not
  needed.
- **Claims ledger**: every POST is logged to `data/draft/claims_ledger.jsonl` (gitignored,
  machine-local) BEFORE it is sent; for 6 days the same add is blocked unless its last row is
  FAILED, even if the site hides pending claims (Yahoo's pending-claim markup is still
  uncaptured). Delete a line only after `check_pending_claims.py` shows the claim is gone.
- **Claim order**: no API to reorder claims was found for ESPN (Yahoo's is on the official API
  we can't use), so claims are filed in priority order - eyeball the order in the ESPN Clubhouse
  / Yahoo team page. Pending bids are not reserved: if bids add up past the FAAB left, a later
  claim fails once earlier ones win (the dry run warns).
- **ESPN outcomes**: `FAILED_INVALIDPLAYERSOURCE` = the player went elsewhere or an earlier
  claim already used the drop (wk5: Commanders D/ST executed, so the Jaguars claim with the same
  Bears drop failed). A free-agent add executes immediately and cannot be cancelled.
- **Yahoo**: READ access (`fspt-r`) was APPROVED 2026-10-28 for app `rDgNjgPC`; writes are not
  available (new apps cannot get write scope), so the tool posts Yahoo's own add/drop form. See
  "Yahoo API access" below for the per-machine token setup. The team page's
  pending-claim markup was not captured yet (nothing was pending) - check the first real Yahoo
  claim's read-back by eye, then lock the parser with a fixture.
- **Terms of use**: ESPN (Disney ToU §2.B.x) and Yahoo (ToS §2.4) also prohibit automated
  access, as do the existing pool-refresh reads. Whether to `--submit` is George's call.

## Yahoo API access (read-only) — per-machine setup

Read access (`fspt-r`) was approved 2026-10-28 for YDN app **NFL Draft Co-Pilot** (App ID
`rDgNjgPC`). Writes stay unavailable, so claims still go through Yahoo's own form (§6).

**Why it breaks on a "new" machine (2026-11-03 incident, ~1 hour lost):** the token pair lives in
`data/yahoo_tokens.json`, which is gitignored, so it never syncs between the PC and the MacBook.
A token granted BEFORE the approval (or without `scope=fspt-r`) still refreshes fine and then 401s
every call with `additional_authorization_required`. Refreshing never adds a scope — only a new
grant or a copy of a good token fixes it.

Checklist, in order — do this BEFORE Step 3 on any machine:
1. `python scripts/yahoo_auth.py --check` — lists the leagues and the Feetball roster if the token
   is good.
2. If it 401s, restore the token from Bitwarden: the working token pair is stored as the secret
   **`YAHOO_TOKENS`** (assumed to be the JSON of `data/yahoo_tokens.json` — confirm the shape the
   first time it is resolved, and fix this line if not). Resolve it with
   `node ~/.claude/scripts/resolve-secret.js YAHOO_TOKENS > data/yahoo_tokens.json`
   (needs Bitwarden reachable on that machine: `bws` token in the keychain via `kcadd
   BWS_ACCESS_TOKEN`, or `bw login` once then `bwu`). Never print it.
3. No Bitwarden on this machine: re-grant with `python scripts/yahoo_auth.py` (redirect `oob`,
   scope `fspt-r` by default; click Allow, paste the code into the terminal, never into chat).
   Afterwards store the new token back into `YAHOO_TOKENS` so the other machine can use it.
4. `YAHOO_CLIENT_ID` / `YAHOO_CLIENT_SECRET` must be in each machine's `.env` (not synced either).

## Chrome-tab fallback (no Playwright login, no debug Chrome)
`scripts/waiver_preflight.py` names this route when both browser routes are down. Reads: run
the ESPN `kona_player_info` / `mRoster` and Yahoo Players-page fetches in a claude-in-chrome tab
and write the pool files (`la_liga_2026_{roster,all_rostered}.txt`, Yahoo via
`src.league_pools.yahoo_pool_files`). Filing: `scripts/tab_snippet.py` prints the SAME guarded
snippets `submit_claims.py` runs and writes the ledger rows — the full procedure and the Yahoo
caveats (the snippet filed nothing for claims with a drop on 2026-12-22: click through Yahoo's
form instead) are in `.claude/skills/weekly-waivers/references/filing.md`.
