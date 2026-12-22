# Filing waiver claims: the routes in detail

Read this at Step 6 of `../SKILL.md`, before building the claims file or touching a site. Nothing
here runs before George's explicit OK on the table. The full filing checklist, ledger and
claim-order notes are in `docs/WEEKLY_WAIVER_RUNBOOK.md` section 6.

| League | Route |
|---|---|
| La Liga (ESPN) | `submit_claims.py --submit` when preflight says the Playwright profile is logged in, else `tab_snippet.py espn` in Chrome |
| Feetball (Yahoo) | Click through Yahoo's own form (below) until the snippet is fixed |
| Mantis (Sleeper) | Click through sleeper.com in George's logged-in Chrome (below) |

## 1. Build the claims file with `--emit-claims`; do not type it

```bash
python scripts/waiver_wire.py --league <L> --week N --emit-claims data/draft/claims_week<N>.yaml
```

It writes the report's STARTS/BENCH+ rows with the computed `BID $N`, the next name off the drop
list and the model's reason. It refuses to overwrite an existing file, so give each league its own
path and paste the rows together. Edit freely, but state a reason whenever you move a bid off the
computed one.

The computed bid needs the demand history AND our remaining FAAB. Without both, the emitter writes
nothing and names the missing flag:

- **ESPN**: add `--espn-browser`.
- **Yahoo**: add `--yahoo-browser`, or use the route that needs **no Yahoo login**:
  `--transactions-file` (the Transactions page pasted as text) supplies the demand history and
  `--faab N` (the number George reads off his own page) supplies the budget:

```bash
python scripts/waiver_wire.py --league feetball --week N \
  --roster-file data/draft/feetball_2026_roster.txt \
  --available-file data/draft/feetball_2026_available.txt \
  --transactions-file <pasted.txt> --faab 42
```

The login (`league_login.py`) is behind bot detection and is George's hands only. Do not wait on it.

## 2. Dry run, then submit

```bash
python scripts/submit_claims.py --claims data/draft/claims_week<N>.yaml            # dry run
python scripts/submit_claims.py --claims data/draft/claims_week<N>.yaml --submit   # after George's OK
```

- Headless Playwright profile. If a league says logged out, George runs
  `python scripts/league_login.py` himself.
- The dry run repeats the Step 4b checks live and prints the table. Show it to George.
- `--submit` files every ESPN and Yahoo claim in the file, and uses the same Yahoo form code as the
  snippet that failed on 2026-12-22. Until that is fixed, pass `--submit` a file without the
  Feetball claims and file those by clicking.
- It never submits Mantis; it prints a checklist.
- Show the read-back (CONFIRMED / NOT FOUND per claim).
- After an `outcome UNKNOWN` line do not re-run `--submit`. Run
  `python scripts/check_pending_claims.py --league all` first.

## 3. Mantis: click through sleeper.com

George allows this after his OK on the claims (decided 2026-12-01 and 2026-12-08). Clicking the
site's own UI is the whole permission: **no scripted calls to Sleeper's private API**, which means no
`fetch`/GraphQL from the tab or a script (Sleeper Terms, 2026-10-06, §11.1).

1. In his logged-in Chrome, open the Mantis league on sleeper.com (league `1378522447686402048`).
   If it is logged out, he logs in; never enter his password.
2. For each approved claim choose the add, the drop and the FAAB bid in Sleeper's own dialog. Before
   confirming, check all three on screen against the approved row.
3. Read each claim back in the league's pending claims before the next one. Sleeper's public API
   hides pending claims, so the screen is the only proof.
4. If Chrome is unavailable, give George the printed checklist and say it is not filed.

`tab_snippet.py record` covers only `la_liga` and `feetball`, so Mantis has no ledger row: check the
pending list before filing, so a claim is never entered twice.

## 4. Yahoo: click through its own form

On 2026-12-22 `tab_snippet.py yahoo` filed **nothing** for three claims with a drop on a full roster:
it returned `posts: 1, form_again: true` and the team page showed no claims. Until that is fixed:

1. Clicking bypasses the snippet's guards, so check by hand first: the drop is not in
   `data/draft/feetball_2026_keepers.txt`, and the add is not already pending on the team page or
   filed in the last 6 days in `data/draft/claims_ledger.jsonl`.
2. Open `https://football.fantasysports.yahoo.com/f1/658684/addplayer?apid=<id>` (Yahoo ids come from
   the player links on the Players page, `/players/<id>`).
3. Click the minus button beside the drop.
4. Type the bid.
5. Check that the button reads "Create claim to Add X, Drop Y" with the right names, then press it.
6. Read it back under Pending Transactions on the team page (`/f1/658684/10`).
7. Record the outcome with `tab_snippet.py record --league feetball` (command below).

**Open roster spot:** Yahoo shows two buttons, "Add X now, don't drop anyone" and "Create claim to
Add this player and drop another player". On a waiver player the no-drop button plus the bid box IS a
waiver claim (filed that way on 2026-12-01 and 2026-12-15, both read back as `Waiver N`). On a free
agent it adds him at once. A fallback filed with no drop behind a first claim that fills the last spot
fails on its own, which is what you want.

### How the Yahoo snippet is meant to work (for whoever fixes it)

Yahoo files a claim in two posts: hidden `stage=2`, then the same form back at `stage=3` with the bid
echoed, and posting that creates the claim. The snippet sends the confirm post itself, once, and only
when the reply is unmistakably the confirm page for the same request: stage went up by one, it still
posts to our team, it still offers the button we pressed, and the bid it shows is ours. It picks
between the two open-spot buttons by their text. Proven end to end on 2026-12-15 for a **no-drop**
claim only: Packers DEF $4 was cancelled and re-filed, came back `posts: 2, form_again: false`, and
showed as `Waiver 2`. A result with `form_again: true` is UNKNOWN: record it, never re-post, read the
team page.

## 5. ESPN: Chrome-tab route

For when preflight says Playwright and debug Chrome are both down (used for real on 2026-11-10; both
claims came back PENDING). Record every claim in `data/draft/claims_week<N>.yaml` first. Then, per
claim, print the project's own guarded JS (never hand-write filing code) and run it with
claude-in-chrome `javascript_tool` on `fantasy.espn.com/football/team?leagueId=1493260&teamId=1`:

```bash
python scripts/tab_snippet.py espn  --add "<name>" --add-id <espnId> --drop "<name>" --drop-id <espnId> --bid N --week <scoringPeriodId>
python scripts/tab_snippet.py record --league la_liga --add "<name>" --add-id <espnId> --bid N --verdict PENDING --msg "<what came back>"
```

- Printing a filing snippet writes the ledger's POSTING row; `record` writes the outcome. Pass
  `--add-id` to `record`: the 6-day block matches on it.
- `tab_snippet.py` refuses (exit 2, no JS) a drop that is one of our keepers, and any add the ledger
  shows filed in the last 6 days unless it is FAILED. Use `--force` only after the site shows the
  claim is truly gone.
- It does NOT run the Step 4b checks. Do them in the same tab first: the add's `kona_player_info`
  status is WAIVERS or FREEAGENT, and the drop's `onTeamId` is ours. (For Yahoo,
  `tab_snippet.py yahoo ... --check-only` posts nothing and lists `drops`; the drop must be in it.)
- ESPN ids and the current `scoringPeriodId` come from `kona_player_info` / `mStatus` in the same tab.
- Success is `transaction.status: PENDING`.

## 6. Reading big results from a tab

claude-in-chrome truncates a returned string at about 1 KB. Stash big reads on `window.__x` and return
them in `slice()`s (rosters are ~2.5 KB = 3 slices). Return compact `name|proj` text, not raw JSON.
