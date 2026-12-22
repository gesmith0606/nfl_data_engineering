# Weekly waivers: evidence and incident history

Background for `../SKILL.md`: why each rule exists, the backtest numbers behind it, and what was
tried and rejected. Read it before quoting a score or an accuracy figure, before changing a rule
or a tuned number, or when George asks "why". The instructions to follow are in SKILL.md; where
the two differ, SKILL.md wins. Numbers are as measured on the dates given. Text was moved from
SKILL.md on 2026-12-22, mostly verbatim. Bid-model sweeps and rejected bid ideas are in
`docs/WEEKLY_WAIVER_RUNBOOK.md` section 4.

## Audit scores (machinery vs advice)

```bash
python scripts/audit_waiver_skill.py          # 21 falsifiable checks, exit 1 on any failure
python scripts/audit_waiver_skill.py --offline # the 8 that need no league data
python scripts/backtest_recommendations.py --league mantis --top-k 3   # the advice score
```

It prints **two** numbers and you need both. **MACHINERY 100/100, ADVICE 50/100 as of
2026-10-27.** Machinery asks whether the tool has a property — a guard exists, a tag comes from
something published, the bid model beats a naive rule on bids somebody already made. Nineteen
of the twenty-one checks are that, and **not one of them can fail because a recommendation was
wrong**: week 8 2026 this audit read 100/100 while four recommendations in a row had to be
corrected by hand. One number let "the machinery is sound" be read as "the advice is good",
which it was never evidence for.

The advice checks score the board's own waiver-tier ranking against what those players then
did. It clears a shuffled ranking comfortably (+3.2 pts/wk vs a flat null) but **ties a
heuristic with no model behind it at all** — rank the same tier by last week's box score and
you do just as well (edge -0.05, MDE 1.03, n=6 weeks). So: the ranking is not noise, and it is
not yet worth the pipeline. Read the failing check as the finding it is, not as a broken test.

**Where it loses is only the very top** (`.planning/WAIVER_RANKING_FLAT_TOP.md`, both rooms,
2026 w2-7). At k=10/20/40 the board beats the box score by +0.36 to +0.51; at k=1 it loses. One
step down the tier it is calibrated (ranks 6-10 vs 11-20: claims +1.94, reality +1.88); at the
top it claims three times the gap that exists (ranks 1-5 vs 6-10: claims +1.12, reality +0.37).
So **the board's #1 waiver name is not meaningfully better than its #5-10** -- treat the top ten
as one candidate set and break the tie on role, snaps and news, which is what Steps 3c-3d do. It
is not a position (WR loses in Mantis and gains in La Liga) and not inactives (85% vs 84% played).

Only 2026 weeks 2-7 are eligible, because every 2024 and 2025 board on disk was written *after*
the games it covers. Regenerating them would not help — rosters, depth charts and injury
reports are overwritten in place, so a rebuilt board sees what the engine could not have seen.
The sample grows by one week a week.

An earlier 72->100 score for this skill was a judgement call on a rubric written by the agent
doing the work: a claim with no way to be wrong, i.e. the exact thing every invariant here
exists to prevent. A single 100/100 that could not move on bad advice was the same mistake
wearing a lab coat.

## The gate: no recommendation before the tools have run

Do not name a player, a bid or a drop until `league_context.py` AND `waiver_wire.py`
have run for that league in this session. Not a preference: on 2026-10-20 an hour of
hand-rolled analysis produced a bid sized off a Sleeper-wide add count, a TE compared
on PPR actuals against a half-PPR league, and a QB recommended two days before his
starter was due back — all three of which the two commands answer directly. If a
command fails, say so and fix it; do not substitute your own read of the raw data.

## One confirmation, no mid-run detours

2026-11-10: an hour went on Yahoo/Bitwarden setup before a single waiver decision; George:
"its been an hour and we have made no waiver wire decisions".

## Preflight

One screen: git freshness, the week's Gold board (built locally when the Tuesday cron
failed), last week's unresolved claims, Yahoo API token, ESPN cookies, the ESPN/Yahoo pool
files (`pools`: refreshed here over the APIs when older than 12h — they sat three weeks stale
through weeks 13 and 15), debug Chrome, and the Playwright login — then the ROUTE to use per
site for reading and for filing. A failed Bronze pull no longer stops the board build (it
builds on the copy on disk and says so). The ESPN file route is `submit_claims.py` only when
the Playwright profile is logged in — `--espn-http` posts over HTTPS but still pre-checks
through that profile, so without it the route is the Chrome tab. Follow the
routes it prints; do not probe the dead ones again. If `last_claims` is FAIL, resolve last
week's outcomes first (`check_pending_claims.py`, or read the site): a claim that did not
land changes this week's needs (week 9: Allgeier/Minshew never landed and the week-10 plan
had to be rebuilt around it).

## Only our three leagues

`LEAGUE_PRESETS` holds exactly those three. A league that is not George's must never be
read directly: a whole session's waiver advice was once written for a stranger's team
whose Sleeper name resembles his. `config.our_league` raises for anything marked
`owned: False`; never reach past that refusal.

## Stale checkouts and the missing board

`git pull` — always, first, before reading anything. The Tuesday cron commits the
upcoming week's Gold board and last week's Bronze actuals, so a checkout that has not
moved in days is reading stale numbers and may be missing tooling outright (a 7-week-old
one on 2026-10-20 produced "the pipeline is dead" and "we never built claim automation",
both false). `waiver_wire.py` prints a warning when HEAD is 3+ days old; believe it. Missing board -> Step 0's `--build-board` builds it locally in ~2 min (the cron's
sanity gate falsely failed weeks 8-10 by comparing against the PREVIOUS week's consensus;
fixed 2026-11-10, so `gh workflow run weekly-pipeline.yml --ref main -f season=2026 -f week=N`
is the other option once that fix is on main).

## Pool files and the roster count

Refresh the ESPN/Yahoo pool files first — one command, **no browser**:
`python scripts/refresh_league_pools.py --league all --week N` reads ESPN over the `.env`
cookies and Yahoo over the read-only API (every team, so Feetball gets an exact
`all_rostered` file too), and also writes the ESPN league JSON for
`league_context.py --league la_liga --espn-json data/external/espn/la_liga_2026_league.json`.
Preflight `--build-board` already runs it when the files are stale. The Yahoo API has no
site projection, so the Feetball DEF/K pool has blank SITE values in this mode;
`--source cdp` (debug-port Chrome) is the older route and still carries them. Never run a
report on a roster file you have not refreshed today. Then run `scripts/waiver_wire.py`
per league with `--roster-file data/draft/<league>_2026_roster.txt --rostered-file
data/draft/<league>_2026_all_rostered.txt`. **Read the "Roster mechanics" line for ESPN/Yahoo
too**: it now counts K and D/ST and leaves IR players out, so `1 open` means the claim needs
NO drop (week 15: Feetball had a free spot the old count hid, and two claims were planned
with a drop Yahoo never asked for).

## Dynasty: value before points

Reading past the dynasty value to the weekly table produced a 2026-10-21 recommendation of the
lowest-value asset on the board (Roschon Johnson, dyn 539, role borrowed from an injured
team-mate) over a 23-year-old starting QB at dyn 1271 in a superflex league (Jalon Daniels:
`no help`, dyn 1271, age 23, the correct Mantis add). The old separate "dynasty targets" list was
replaced on 2026-11-16 by the single `-- Claim targets --` list, which adds dynasty value to the order.

## RENTAL / ENDING tag

Read the RENTAL/ENDING tag before the points: `ENDING<-NAME` means the week's news says that team-mate is returning, so the role is going away now.
That is measured, not asserted: a returning blocker costs the fill-in a median **10
percentage points of snap share** against roughly flat when he stays out (n=46 vs 34,
2026 wks 1-5). It barely moves next-week POINTS, so treat it as a role signal, not a
scoring one — re-check with `scripts/validate_rental_tag.py`.

- **ENDING has two independent sources**, either sufficient: the week's news flag, and the
  blocker's own **DNP->LP->FP practice trail** from the official report. The second exists
  because the first is keyword-grade — and week 7 proved they catch different players:
  Charbonnet had the flag with a flat `('FP',)` trail, Beaux Collins had `('LP','FP')` and no
  flag at all, so Jahan Dotson's role ending was invisible until the trail was read. A single
  `FP` is NOT a return — he never left.
- A role the week's news says is **ENDING is priced at $1 by `suggest_bid` itself**, above
  every other pricing rule — you are not buying the usage you are looking at. `ending-role`
  remains the backstop. (Live week 7: George Holani was bid $4 behind
  `Charbonnet(returning)`; the gate caught it, which means the price model should have.)

## DEF and K were forgotten

Read `roster_positions` from the report's "Roster mechanics" block and cover EVERY slot,
not just the skill positions. Mantis has no K and no DEF; La Liga has a
D/ST but no K; Feetball has both. On 2026-10-20 La Liga's D/ST was streamed and
Feetball's K and DEF were forgotten entirely until George asked.

## Which rules are measured, and which are preferences

- Never drop a young (≤24) player with a role path for a one-week streamer. The drop list
  **no longer offers one** in Mantis or Feetball (`drop_order(keeps_players=True)`), and
  `young-drop` stays as the backstop if anything routes around it. A young player nobody
  is adding stays droppable, or this would protect every rookie forever.
- **Which rules are measured, and which are preferences.** Measured: the bid model (median
  error $7 vs 51 real bids), the RENTAL tag (-10.5pp snap share, n=46/34). Also measured:
  `young-drop`'s <=24 cutoff — **VALIDATED +0.96 PPG** (`validate_young_drop.py`): across
  2022-24, a <=24 player whose snap share rose 10pp went on to a median 5.16 PPG the FOLLOWING
  season vs 4.20 for an older riser, consistent in sign all three years (n=97 vs 116). Don't
  "refute" it with a points-after-the-drop sweep — that is the wrong mechanism and its sign
  flips across adjacent cutoffs.

## Roster mechanics

The block prints open active slots, IR/taxi use, which `injury_status` values this league's IR
actually accepts, and any IR-eligible player sitting on your bench. On ESPN and Yahoo it is
partial by design: active slots come from the roster shape and the names in the roster file,
while `IR accepts: unknown on <platform>` means confirm on the site. Only Sleeper reads live
settings, so only Mantis gets real IR/taxi rules. A free IR slot is not usable by an "Out"
player unless `reserve_allow_out` is set (Mantis 2026 does not set it), and a bench player who
*is* eligible frees an active slot for free. Both were got wrong on 2026-10-20.

## Bids

`BID $N` is computed from the three things that actually set a price, in this order: what this
room paid for HIM, which rivals are thin at his position AND have both money and a bidding
record, and only then the room's median.

Backtested in **both rooms we can read**: Mantis median error $7 vs the median rule's $22
  (n=51), La Liga $4 vs $4 (n=16). It was WORSE than the naive rule in La Liga until the
  no-rival floor became per-room — `bid_floor_divisor`, measured by
  `backtest_bid_model.py --league <L>`, is 1 there and the default 5 in Mantis. A price model
  tuned in one market has an unknown generalisation; re-run the sweep if a room's habits shift.

On 2026-10-21 Jalon Daniels read `cut wk4 (was $1), free 3wk` after three straight 13-point
starts while the room median said $12; three bids that session were sized off the median and
all three were too high. A player sitting free while producing is information: ask what the
other managers know before paying a premium.

**La Liga / Feetball:** rest-of-season role and this week's two-source
BLEND; ESPN typical winning claim $3-4, Yahoo room bids $0-3 ($5 wins non-consensus
adds). One-source edges are coin flips. George prefers RB/WR depth over a second TE.

ESPN now has the **same rival model as Sleeper** — its payload carries every team's
roster, injury statuses and FAAB spent, so "thin here, holding money, and a proven bidder" is
answerable there too (`espn_rivals`). Yahoo still has none and says so in the reason.
A `depth` verdict caps the bid at the room-median floor regardless of contest: the model prices
what it takes to WIN a player, not what he is worth to us, and wiring ESPN's rivals immediately
produced $14 — a quarter of the FAAB — on 20 depth players. `python scripts/waiver_wire.py
--league <L> --week N --emit-claims data/draft/claims_week<N>.yaml` writes the STARTS/BENCH+
rows with the report's own computed `BID $N`, the next name off its drop list, and the reason
the model gave, and it refuses to overwrite an existing file. A hand-typed bid is the one
number in this pipeline that never came out of the pipeline, which is why it was the thing
most often wrong.

## What the local news feed misses

The local feed is ingested once a day (12:00 UTC) from five sources and reads injuries and
practice notes. It does **not** see a contract standoff, a retirement hint, a sideline
blow-up, a trade request or a benching — and anything after the morning ingest is invisible
until tomorrow. Week 15 2026: Bucky Irving (George's Mantis RB1) posted apparent retirement
hints on a Tuesday morning; zero local articles, no Sleeper tag, and a claims table went out
without a word about him. George: *"this is the type of stuff you need to be thinking about."*

1. **`ADDS BEHIND MY PLAYER`** — a free agent with 100k+ adds who shares a team AND position
   with a player on our roster. Search OUR player first, by name, for today. This is the line
   that would have caught Irving (Sean Tucker, 1.3M adds, tagged a Gainwell rental). The gate
   repeats it as `add-spike`.
2. **`ADDS, NO NEWS`** — a 100k+ add with no local article. Find out whose role he inherits
   and why now. An adds number is a market that knows something; the RENTAL tag is the tool's
   guess at who, and it guessed the wrong team-mate that week.
3. **`MY STARTERS, NO NEWS`** — every starter with no local article in five days. Search each
   one once per run, in every league, for off-field news as well as health.

Also treat the header count as a signal: `news-thin` fires under 10 flags league-wide. Three
flags in a playoff week is a thin feed, not a quiet week.

Report what you found and what is still unconfirmed, then size the move to George's read —
he judged the Irving posts a contract-year money play, and that call is his to make. Your job
is that he hears about it from you, first, with the facts.

## Reading the news, and ADDS vs SNAP

Gold sentiment reduces an article to keyword flags and the header shows only a COUNT. The
articles are in Bronze with ids attached, so for a shortlist, read them. Comprehension-grade
extraction *in the pipeline* needs a funded `ANTHROPIC_API_KEY`; comprehension at **advice
time** needs only this, because you are the language model.

Week 7 showed why: Schultz returned `[pft] TE Dalton Schultz... return to practice Thursday`,
a third independent confirmation of his `returning` flag and DNP>LP trail. Roschon Johnson
returned **0 articles in 5 days** on 1,355k adds — nobody is writing about the player the
market is buying. **Silence is not good news; it is no news.**

**ADDS is belief; SNAP is fact.** Every row now carries last week's offensive snap share and
its change (`snap 40% +1`). A big `adds` number on a flat or falling share is hype, not a role —
week 7 had Roschon Johnson at **1,355k adds on a flat 40%** and Dalton Schultz at **40% (-12)**
behind a quad DNP. This is the column that answers "isn't he a backup?", which was the very
first correction this skill ever needed. Where they disagree, believe SNAP.

## News sources and flag counts

**Four live news sources**, audited 2026-10-23: `rss` (5 feeds), `pft`, `sleeper`, `rotowire`
— ~149 articles a run. **Reddit is gone** (403 to unauthenticated reads since 2024) and is now
explicitly DISABLED rather than erroring daily; revive it via the Arctic Shift archive if ever
wanted. Extraction is **keyword rules, not comprehension** — `ENABLE_LLM_ENRICHMENT` with a
funded `ANTHROPIC_API_KEY` is the single biggest upgrade left to this skill.

The header states `NEWS = Gold sentiment, N flags for week W`. **`N` is small by design**
(24 in week 7, league-wide), so most rows carry no NEWS and that is normal. `N = 0` is not:
the extractor fails open to keyword rules while its cron still reports success, so zero
flags means *unknown*, and the gate warns (`news-source`). Say so rather than implying the
week was quiet.

## Is the process working?

**Know whether this process is actually working.** `python scripts/backtest_claim_outcomes.py
--league mantis|la_liga` scores every add-minus-drop in the room over the weeks after the move and
compares our median gain against our leaguemates'. **Quote the pooled number** (`--pool`), not one
league: our own claim count per season is tiny, so a single season is directional at best.
Pooled across redraft (La Liga 2024/2025/2026, n=13 ours vs 88 room) the verdict is **BEATING
THE ROOM** — median +23.0pt vs +16.0pt, 69% vs 57% win rate, and **half the FAAB per point**
($0.2 vs $0.4). Mantis alone reads BEHIND (+1.6 vs +6.3), but it is dynasty and six weeks in,
where points over the following weeks is an incomplete measure of an asset buy — the script
says so and leaves dynasty out of the pool rather than averaging two different questions.
Always quote the median: our Mantis mean (+20.2pt) is one Brissett at +84.7pt.

## The sanity gate

Exits 1 on any CRITICAL. Each check is a correction that had to be made by hand this
season: nothing on a bye recommended, no real money on a role the news says is ENDING,
no bid over a quarter of the budget or above the room's own record, every bid backed by
`[demand]` history, a fresh board, roster mechanics present, and (since week 15) `add-spike`
and `news-thin` — both WARN, both mean "you have not finished Step 3c". **If it fails, fix the
cause — do not present the report with a note.** Gold projections have been gated since
v7.0; this is the same idea for advice.

## The 2026-11-16 waiver rework

- **Every `waiver_wire.py` run is recorded** to `data/waivers/reports/<league>/season=/week=/report_<stamp>.json`
  (candidates with rank and score components, bids with reasons, board file, input freshness, and the list of
  inputs the run did not read). Commit them. `python scripts/waiver_scorecard.py --league mantis --weeks 2-7 9`
  scores what happened: points over the next 1/2/4 weeks for each add vs the player dropped, the board's #1 and the
  best free agent at the position; price paid vs clearing price (runner-up bid + 1).
- **Read the `-- INPUTS NOT READ --` block first.** It lists, above every list, what the run guessed instead of read
  (no weekly board, pool guessed from ADP, unknown dynasty value, stale news, no demand history). Say what it says
  before quoting any number it touches. `-- Inputs -- every input was read` means none.
- **One list per league**, ordered by the gain to MY lineup over the next four weeks, byes included, plus dynasty
  value in points on Mantis. The claims file is the top of that list, each with its drop. A one-week blend is no
  longer the order. The dynasty weight (`--dyn-points`) and the bid dials (`--usd-per-point`, `--usd-per-dyn`) are
  George's decisions, not fits: quote them as such.
- **Sleeper bids are clearing-price bids** (`BID $2 (wins ~83%; $2 for 80%; worth $123)`): the chance the bid beats
  every rival, what it takes to be fairly sure, and the ceiling. Most claims have no rival; 73% of Mantis' winning
  bids were uncontested and $19 would have won the eight that cost $475. A lost bid costs nothing, so never inflate
  a bid "to be safe": pick the price from the table, or pass. ESPN/Yahoo bids still use the older model.
- **What was tested and did NOT work** (`scripts/backtest_ranking.py`, `.planning/WAIVER_RANKING_2026-11-16.md`):
  consensus-base trust rule, bye-aware weights and the snap-share-jump boost did not beat the one-week blend on
  held-out weeks, and no variant lifts four-week points by 2.0. Do not promise that the list picks better players;
  say it orders claims by what they do for the lineup.
