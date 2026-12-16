"""What the waiver report must send the advisor to look up before advising.

Week 15 2026: Sean Tucker was the most-added player on Sleeper (1.3M adds) the
morning Bucky Irving -- George's Mantis RB1 -- posted what read as a retirement
hint. The local feed had no article on either player (the story was off-field
and broke after the daily ingest), Sleeper showed no injury tag, and the report
labelled Tucker a rental for a different team-mate. Nothing pointed at Irving,
and the claims table went out without him.

The report cannot know what happened. It CAN know that the market moved and the
local news does not say why, and that the mover plays the same position on the
same team as a man on our roster. Those two facts are this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Mapping, Sequence, Tuple

#: Adds (48h, Sleeper-wide) at which a free agent counts as a market move.
MIN_ADDS = 100_000
#: Under this many Gold sentiment flags league-wide, the keyword feed is thin.
NEWS_THIN = 10

ADDS_BEHIND_MINE = "ADDS BEHIND MY PLAYER"
ADDS_NO_NEWS = "ADDS, NO NEWS"
STARTERS_NO_NEWS = "MY STARTERS, NO NEWS"


@dataclass(frozen=True)
class NewsGap:
    """One thing the local news cannot explain."""

    kind: str
    name: str
    pos: str = ""
    team: str = ""
    adds: int = 0
    articles: int = 0
    mates: Tuple[str, ...] = ()


def find_gaps(
    free_agents: Iterable[Mapping[str, Any]],
    my_rows: Sequence[Mapping[str, Any]],
    started: Iterable[str],
    article_count: Callable[[str], int],
    min_adds: int = MIN_ADDS,
) -> List[NewsGap]:
    """Trending free agents and own starters the local articles say nothing about.

    Args:
        free_agents: Report rows (``name``/``pos``/``team``/``adds``) for players
            available in this league.
        my_rows: The same rows for my roster.
        started: Sleeper ids of the players in my lineup.
        article_count: ``name -> local articles in the look-back window``.
        min_adds: Sleeper-wide adds that make a free agent a market move.

    Returns:
        Gaps, most urgent first: a spike behind one of my own players, then a
        spike with no article at all, then one line for my silent starters.
    """
    behind: List[NewsGap] = []
    silent: List[NewsGap] = []
    hot = sorted(
        (r for r in free_agents if int(r.get("adds") or 0) >= min_adds),
        key=lambda r: -int(r.get("adds") or 0),
    )
    for r in hot:
        mates = tuple(
            str(m["name"])
            for m in my_rows
            if m.get("team") == r.get("team") and m.get("pos") == r.get("pos")
        )
        n = article_count(str(r["name"]))
        gap = NewsGap(
            ADDS_BEHIND_MINE if mates else ADDS_NO_NEWS,
            str(r["name"]),
            str(r.get("pos") or ""),
            str(r.get("team") or ""),
            int(r.get("adds") or 0),
            n,
            mates,
        )
        if mates:
            behind.append(gap)
        elif n == 0:
            silent.append(gap)
    lineup = set(map(str, started))
    quiet = tuple(
        str(m["name"])
        for m in my_rows
        if str(m.get("sid")) in lineup and article_count(str(m["name"])) == 0
    )
    out = behind + silent
    if quiet:
        out.append(NewsGap(STARTERS_NO_NEWS, ", ".join(quiet), mates=quiet))
    return out


def render(gaps: Sequence[NewsGap], days: int) -> List[str]:
    """Printable ``LOOK UP BEFORE ADVISING`` block; empty when there are no gaps."""
    if not gaps:
        return []
    lines = [
        "\n-- LOOK UP BEFORE ADVISING (web search, extended mode, today's date; the "
        "local feed is ingested once a day and misses off-field news) --"
    ]
    for g in gaps:
        if g.kind == STARTERS_NO_NEWS:
            lines.append(
                f"  {g.kind}: no local article in {days}d for {len(g.mates)} of your "
                f"starters ({g.name}) -- search each one: contract, discipline, "
                "retirement and trade talk never reach the injury tags"
            )
            continue
        why = (
            f"same team and position as YOUR {', '.join(g.mates)}: search them first"
            if g.mates
            else "whose role is he inheriting, and why now?"
        )
        lines.append(
            f"  {g.kind}: {g.name} {g.pos} {g.team} {g.adds // 1000}k adds, "
            f"{g.articles} local article(s) in {days}d -> {why}"
        )
    return lines
