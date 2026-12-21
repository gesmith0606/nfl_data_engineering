"""Measure whether the advice helped, from the replay outputs that already exist.

P6 of ``.planning/GIQ_WEB_APP_REVIEW.md``. Pure functions over the waiver
replay tables (``decisions.csv`` / ``misses.csv`` from
``scripts/waiver_decision_replay.py``) and lineup replay records
(``scripts/replay_lineups.py``). Read-only; nothing here sets a target.

Rules every metric obeys:

* it carries ``n`` (units with a known outcome), ``missing`` (units whose
  outcome is unknown, counted apart and never folded into a rate), the advice
  version, and the leagues/weeks it covers;
* ``n == 0`` renders as ``no data (n=0)``, never 0 or a rate;
* a metric the replay cannot compute says ``not measurable yet`` and names the
  missing field, it is never approximated.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import pandas as pd

from src.waiver_decisions import GRADEABLE_MODEL_SOURCES

UNLABELLED = "unlabelled (replay outputs record no advice version)"


@dataclass
class Metric:
    """One measured quantity with its evidence accounting."""

    name: str
    version: str
    n: int = 0
    missing: int = 0
    summary: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)
    scope: str = ""
    not_measurable: str = ""  # the exact missing field, when set
    note: str = ""

    def value(self) -> str:
        if self.not_measurable:
            return f"not measurable yet: needs {self.not_measurable}"
        if self.n == 0:
            return "no data (n=0)"
        return self.summary


def _scope(frame: Optional[pd.DataFrame]) -> str:
    if frame is None or len(frame) == 0:
        return "none"
    if "league" not in frame or "week" not in frame:
        return "unspecified"
    leagues = sorted(set(frame["league"].astype(str)))
    weeks = sorted({int(w) for w in frame["week"]})
    return f"leagues={','.join(leagues)} weeks={weeks[0]}-{weeks[-1]} ({len(weeks)})"


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _text(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df:
        return pd.Series([""] * len(df), index=df.index)
    return df[col].fillna("").astype(str)


# ------------------------------------------------------------------ waivers


def shortlist_misses(misses: pd.DataFrame, version: str = UNLABELLED) -> Metric:
    """Players who mattered (hindsight) and were not on an archived shortlist.

    ``in_record`` is known only where an archived pre-cutoff record exists;
    blank means unknown and is excluded. The misses table only holds players
    at or above the replay's own hindsight-gain bar, and a longer shortlist
    lowers this rate by construction, so read it with shortlist size.
    """
    m = Metric("shortlist misses", version)
    if misses is None or len(misses) == 0:
        return m
    flag = _text(misses, "in_record").str.lower()
    known = misses[flag.isin(["true", "false"])]
    m.n, m.missing = len(known), len(misses) - len(known)
    m.scope = _scope(known)
    if m.n:
        absent = int((_text(known, "in_record").str.lower() == "false").sum())
        m.detail = dict(never_listed=absent, listed=m.n - absent)
        m.summary = f"{absent}/{m.n} mattering players never on the shortlist"
    m.note = (
        "shortlist size not recorded; a longer list lowers this by itself. "
        "Only players at/above the replay's hindsight-gain bar are tracked."
    )
    return m


def overrides(decisions: pd.DataFrame, version: str = UNLABELLED) -> Metric:
    """Human-filed claims that departed from the model, and whether a reason was kept."""
    m = Metric("human overrides", version)
    if decisions is None or len(decisions) == 0:
        return m
    d = decisions
    agreed, model = _num(d.get("agreed_bid")), _num(d.get("model_bid"))
    # only advice that existed before the waiver run counts as advice seen; a
    # reconstruction (rebuilt later) or an absent source is unknown
    model = model.where(_text(d, "model_bid_source").isin(GRADEABLE_MODEL_SOURCES))
    notes = _text(d, "edit_notes").str.strip() != ""
    human = agreed.notna() | notes
    d = d[human]
    agreed, model, notes = agreed[human], model[human], notes[human]
    bid_differs = model.notna() & agreed.notna() & (model != agreed)
    bid_same = model.notna() & agreed.notna() & (model == agreed)
    over = bid_differs | notes
    known = over | bid_same
    m.n, m.missing = int(known.sum()), int((~known).sum())
    m.scope = _scope(d[known])
    if m.n:
        ov = d[over]
        field_reason = int((_text(ov, "edit_reason").str.strip() != "").sum())
        prose = int(((_text(ov, "edit_reason").str.strip() == "") & notes[over]).sum())
        none = int(over.sum()) - field_reason - prose
        m.detail = dict(
            overrides=int(over.sum()),
            reason_field=field_reason,
            reason_prose_only=prose,
            reason_missing=none,
        )
        m.summary = (
            f"{int(over.sum())}/{m.n} overridden; reason as field {field_reason}, "
            f"prose only {prose}, none {none}"
        )
    m.note = (
        "a lower override rate alone does not show better decisions: it can "
        "mean less scrutiny. Rate shown with reasons, not as a score."
    )
    return m


_OVERPAY = re.compile(r"overpay \$(\d+)")


def spend_above_clearing(decisions: pd.DataFrame, version: str = UNLABELLED) -> Metric:
    """Dollars paid above the observed clearing cost on won waiver claims."""
    m = Metric("spend above clearing cost", version)
    if decisions is None or len(decisions) == 0:
        return m
    res = _text(decisions, "result")
    won = decisions[res.str.startswith("won") & ~res.str.startswith("won (free")]
    lost = int(res.str.startswith("lost").sum())
    grade = _text(won, "submitted_bid_grade")
    over = grade.map(
        lambda g: (
            int(_OVERPAY.search(g).group(1))
            if _OVERPAY.search(g)
            else (0 if g == "at clearing" else None)
        )
    )
    known = over.notna()
    m.n, m.missing = int(known.sum()), int((~known).sum())
    m.scope = _scope(won[known])
    if m.n:
        total = int(over[known].sum())
        m.detail = dict(total=total, mean=total / m.n, lost_claims=lost)
        m.summary = (
            f"${total} over clearing across {m.n} priced wins "
            f"(mean ${total / m.n:.2f}); {lost} lost claims in the same replay"
        )
    m.note = (
        "wins only: bidding the minimum scores zero here and loses claims, so "
        "read it beside worthwhile lost bids. Free-agent adds have no price."
    )
    return m


def worthwhile_lost_bids(
    decisions: pd.DataFrame, misses: pd.DataFrame, version: str = UNLABELLED
) -> Metric:
    """Lost claims whose player turned out to matter (in the misses table).

    Worthwhile = the player appears in the misses table (hindsight gain at the
    replay's own bar) in the claim's own week. Unknown: no misses table, a
    miss recorded only for another week, or no actuals for the player.
    """
    m = Metric("worthwhile lost bids", version)
    if decisions is None or len(decisions) == 0:
        return m
    res = _text(decisions, "result")
    lost = decisions[res.str.startswith("lost")]
    if len(lost) == 0:
        return m
    # misses.csv keeps one row per player and league: the highest-gain week.
    # It speaks for a claim only when that week is the claim's week.
    miss_weeks: Dict[Tuple[str, str], set] = {}
    have_table = misses is not None
    if have_table and len(misses):
        for lg, pl, wk in zip(
            misses["league"].astype(str), _text(misses, "player"), _num(misses["week"])
        ):
            miss_weeks.setdefault((lg, pl), set()).add(wk)
    key = list(zip(lost["league"].astype(str), _text(lost, "add")))
    weeks = _num(lost["week"]).tolist()
    has_actuals = _num(lost.get("p4")).notna().tolist()
    worthwhile, known = [], []
    for k, wk, a in zip(key, weeks, has_actuals):
        seen = miss_weeks.get(k)
        if seen and wk in seen:
            worthwhile.append(True)
            known.append(True)
        elif seen:  # miss recorded for another week: claim week uncovered
            worthwhile.append(False)
            known.append(False)
        else:  # no miss row: a negative only against a table and real actuals
            worthwhile.append(False)
            known.append(have_table and a)
    m.n, m.missing = sum(known), len(known) - sum(known)
    m.scope = _scope(lost[pd.Series(known, index=lost.index)])
    if m.n:
        w = sum(1 for wi, k in zip(worthwhile, known) if k and wi)
        m.detail = dict(worthwhile=w, not_worthwhile=m.n - w)
        m.summary = f"{w}/{m.n} lost claims were for a player who mattered"
    m.note = (
        "bar = the replay's own hindsight gain at the claim week; unknown = no "
        "misses table, a miss for another week only, or no actuals."
    )
    return m


def drop_regret(version: str = UNLABELLED) -> Metric:
    return Metric(
        "drop regret",
        version,
        not_measurable=(
            "points of the dropped player after the drop "
            "(decisions.csv records only agreed_drop / platform_drop names)"
        ),
    )


def time_to_review(version: str = UNLABELLED) -> Metric:
    return Metric(
        "time to review claims / resolve lineup alerts",
        version,
        not_measurable=(
            "timestamps of when advice was shown and when it was acted on "
            "(needs UI event capture; not derivable offline)"
        ),
    )


# ------------------------------------------------------------------ lineups

LINEUP_COLS = ["league", "week", "rid", "set_points", "advice_points", "legal"]


def lineup_frame(records: Iterable[Mapping[str, Any]], league: str) -> pd.DataFrame:
    """Adapt ``replay_lineups`` records.

    ``legal`` is True only when the advised lineup has no empty slot
    (``empty_tool == 0``); the replay records nothing finer, so a lineup that
    fields a locked player is not caught. None when the field is absent.
    """
    rows = []
    for r in records:
        legal = None if "empty_tool" not in r else r["empty_tool"] == 0
        rows.append(
            dict(
                league=league,
                week=r["week"],
                rid=r["rid"],
                set_points=r.get("set"),
                advice_points=r.get("tool"),
                legal=legal,
            )
        )
    return pd.DataFrame(rows, columns=LINEUP_COLS)


def lineup_improvement(lineups: pd.DataFrame, version: str = UNLABELLED) -> Metric:
    """Actual points of the advised lineup minus the lineup actually set, legal only."""
    m = Metric("legal lineup improvement", version)
    if lineups is None or len(lineups) == 0:
        return m
    df = lineups
    legal = df["legal"].map(lambda v: None if pd.isna(v) else bool(v))
    s, a = _num(df["set_points"]), _num(df["advice_points"])
    complete = s.notna() & a.notna() & legal.notna()
    illegal = int((complete & (legal == False)).sum())  # noqa: E712
    use = complete & (legal == True)  # noqa: E712
    m.n, m.missing = int(use.sum()), int((~complete).sum())
    m.scope = _scope(df[use])
    if m.n:
        gain = (a - s)[use].round(6)
        mean = float(gain.mean())
        se = float(gain.std(ddof=1) / math.sqrt(m.n)) if m.n > 1 else float("nan")
        better, worse = int((gain > 0).sum()), int((gain < 0).sum())
        distinct = bool(m.n > 1 and abs(mean) > 2 * se)
        m.detail = dict(
            mean=mean, total=float(gain.sum()), se=se, better=better, worse=worse,
            same=m.n - better - worse, illegal_excluded=illegal,
            distinguishable_from_zero=distinct,
        )  # fmt: skip
        m.summary = (
            f"mean {mean:+.2f} pts/roster-week (total {gain.sum():+.1f}, SE {se:.2f}); "
            f"better {better}, worse {worse}, same {m.n - better - worse}; "
            f"{illegal} illegal excluded; "
            f"{'distinguishable' if distinct else 'NOT distinguishable'} from zero"
        )
    m.note = "same weeks, same rosters on both sides; legal = no empty slot only."
    return m


def compare_lineups(
    a: pd.DataFrame, b: pd.DataFrame, allow_subset: bool = False
) -> Tuple[pd.DataFrame, pd.DataFrame, str]:
    """Return two lineup frames restricted to a common (league, week) set.

    Refuses (ValueError) when the sets differ, unless ``allow_subset`` is set,
    in which case both are cut to the intersection and the message says so.
    """
    ka = set(zip(a["league"], a["week"]))
    kb = set(zip(b["league"], b["week"]))
    if ka == kb:
        return a, b, ""
    common = ka & kb
    msg = f"league/week sets differ: only-A {sorted(ka - kb)}, only-B {sorted(kb - ka)}"
    if not allow_subset or not common:
        raise ValueError(msg)

    def cut(f: pd.DataFrame) -> pd.DataFrame:
        return f[[k in common for k in zip(f["league"], f["week"])]]

    return cut(a), cut(b), f"FLAG: compared on the intersection only; {msg}"


# ------------------------------------------------------------------ report


def build_metrics(
    decisions: Optional[pd.DataFrame],
    misses: Optional[pd.DataFrame],
    lineups: Optional[pd.DataFrame],
    version: str = UNLABELLED,
) -> List[Metric]:
    return [
        shortlist_misses(misses, version),
        overrides(decisions, version),
        lineup_improvement(lineups, version),
        drop_regret(version),
        spend_above_clearing(decisions, version),
        worthwhile_lost_bids(decisions, misses, version),
        time_to_review(version),
    ]


def render(metrics: Sequence[Metric]) -> str:
    lines = [
        "# Advice scorecard (baselines, not targets)",
        "",
        "Current values only: no thresholds, no pass/fail. A lower override "
        "rate alone does not show better decisions. Unknown outcomes are "
        "counted as missing and excluded from every rate. Rows cover different "
        "league/week sets (see scope): compare a row only with the same row "
        "from another run over the same scope.",
        "",
        "| metric | advice version | n | missing | scope | value |",
        "|---|---|---|---|---|---|",
    ]
    for x in metrics:
        n = "-" if x.not_measurable else x.n
        miss = "-" if x.not_measurable else x.missing
        lines.append(
            f"| {x.name} | {x.version} | {n} | {miss} | {x.scope or '-'} "
            f"| {x.value()} |"
        )
    notes = [f"- {x.name}: {x.note}" for x in metrics if x.note]
    return "\n".join(lines + ["", "Notes", *notes]) + "\n"
