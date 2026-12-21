"""Advice scorecard: synthetic fixtures, evidence accounting, skill-free inputs."""

import numpy as np
import pandas as pd
import pytest

from src import advice_scorecard as sc


def dec(**kw):
    base = dict(league="L", week="1", add="A", result="won", agreed_bid="5",
                model_bid="5", edit_notes="", edit_reason="", p4="10",
                submitted_bid_grade="", model_bid_source="record (archived)")  # fmt: skip
    base.update(kw)
    return base


def test_uncontested_claim_is_zero_overpay_at_floor():
    d = pd.DataFrame([dec(submitted_bid_grade="at clearing")])
    m = sc.spend_above_clearing(d)
    assert m.n == 1 and m.detail["total"] == 0


def test_lost_bid_counted_and_worthwhile_via_misses():
    d = pd.DataFrame([dec(result="lost to higher bid", add="Star"),
                      dec(result="lost to higher bid", add="Dud", p4="2"),
                      dec(result="lost to higher bid", add="Ghost", p4="")])  # fmt: skip
    misses = pd.DataFrame([dict(league="L", player="Star", week="1")])
    m = sc.worthwhile_lost_bids(d, misses)
    assert (m.n, m.missing) == (2, 1)
    assert m.detail["worthwhile"] == 1


def test_lost_bid_miss_for_other_week_is_missing_evidence():
    # the misses table keeps one (best) week per player: a claim in week 1
    # is not covered by a miss recorded for week 5
    d = pd.DataFrame([dec(result="lost to higher bid", add="Star", week="1")])
    misses = pd.DataFrame([dict(league="L", player="Star", week="5")])
    m = sc.worthwhile_lost_bids(d, misses)
    assert (m.n, m.missing) == (0, 1)


def test_lost_bid_without_misses_table_is_missing_not_negative():
    d = pd.DataFrame([dec(result="lost to higher bid", add="Dud", p4="2")])
    for misses in (None,):
        m = sc.worthwhile_lost_bids(d, misses)
        assert (m.n, m.missing) == (0, 1)


def test_unknown_outcome_excluded_not_a_success():
    d = pd.DataFrame([dec(result="won", submitted_bid_grade="overpay $3"),
                      dec(result="won", submitted_bid_grade="")])  # fmt: skip
    m = sc.spend_above_clearing(d)
    assert (m.n, m.missing, m.detail["total"]) == (1, 1, 3)


def test_override_with_and_without_reason():
    d = pd.DataFrame([
        dec(model_bid="1", agreed_bid="9", edit_reason="rival need"),
        dec(model_bid="1", agreed_bid="9", edit_notes="George's call"),
        dec(model_bid="1", agreed_bid="9"),
        dec(model_bid="4", agreed_bid="4"),
        dec(model_bid="", agreed_bid="4"),  # unknown: no model bid, no notes
    ])  # fmt: skip
    m = sc.overrides(d)
    assert (m.n, m.missing) == (4, 1)
    assert m.detail == dict(overrides=3, reason_field=1, reason_prose_only=1,
                            reason_missing=1)  # fmt: skip
    assert "lower override rate alone" in m.note


def test_reconstructed_or_absent_advice_is_not_an_override():
    d = pd.DataFrame([
        dec(model_bid="1", agreed_bid="9", model_bid_source="record (reconstruction)"),
        dec(model_bid="1", agreed_bid="9", model_bid_source=""),
        dec(model_bid="1", agreed_bid="9", model_bid_source="record (archived)"),
        dec(model_bid="1", agreed_bid="9", model_bid_source="claims YAML"),
    ])  # fmt: skip
    m = sc.overrides(d)
    assert (m.n, m.missing) == (2, 2)
    assert m.detail["overrides"] == 2


def lineups(rows):
    return pd.DataFrame(rows, columns=sc.LINEUP_COLS)


def test_illegal_lineup_excluded_and_unknown_legality_missing():
    f = lineups([("L", 1, 1, 100, 110, True), ("L", 1, 2, 100, 200, False),
                 ("L", 2, 1, 100, 120, None)])  # fmt: skip
    m = sc.lineup_improvement(f)
    assert (m.n, m.missing) == (1, 1)
    assert m.detail["illegal_excluded"] == 1 and m.detail["total"] == 10


def test_no_data_renders_n0_not_zero():
    m = sc.lineup_improvement(lineups([]))
    assert m.value() == "no data (n=0)"
    assert sc.shortlist_misses(pd.DataFrame()).value() == "no data (n=0)"
    assert "not measurable yet" in sc.drop_regret().value()
    assert "UI event" in sc.time_to_review().value()


def test_shortlist_unknown_not_counted_as_miss():
    mi = pd.DataFrame(dict(league="L", player=list("abc"),
                           in_record=["False", "True", ""]))  # fmt: skip
    m = sc.shortlist_misses(mi)
    assert (m.n, m.missing, m.detail["never_listed"]) == (2, 1, 1)


def test_mismatched_week_sets_refused_or_flagged():
    a = lineups([("L", 1, 1, 1, 1, True), ("L", 2, 1, 1, 1, True)])
    b = lineups([("L", 2, 1, 1, 1, True), ("L", 3, 1, 1, 1, True)])
    with pytest.raises(ValueError):
        sc.compare_lineups(a, b)
    ca, cb, flag = sc.compare_lineups(a, b, allow_subset=True)
    assert len(ca) == len(cb) == 1 and flag.startswith("FLAG")
    with pytest.raises(ValueError):  # disjoint: nothing to compare
        sc.compare_lineups(a, lineups([("M", 9, 1, 1, 1, True)]), allow_subset=True)


def test_skill_free_advice_is_not_flattered():
    rng = np.random.default_rng(0)
    set_pts = rng.normal(110, 15, 300)
    # advice identical to the lineup actually set
    same = lineups(
        [("L", w % 9 + 1, i, p, p, True) for i, (w, p) in enumerate(enumerate(set_pts))]
    )
    m = sc.lineup_improvement(same)
    assert m.detail["total"] == 0 and m.detail["better"] == 0
    assert not m.detail["distinguishable_from_zero"]
    # advice chosen at random: zero-mean noise around the set lineup
    rand = lineups(
        [
            ("L", w % 9 + 1, i, p, p + rng.normal(0, 8), True)
            for i, (w, p) in enumerate(enumerate(set_pts))
        ]
    )
    m = sc.lineup_improvement(rand)
    assert not m.detail["distinguishable_from_zero"]
    assert "NOT distinguishable" in m.summary


def test_min_bid_advice_shows_lost_claims_beside_zero_spend():
    d = pd.DataFrame([dec(submitted_bid_grade="at clearing"),
                      dec(result="lost to higher bid")])  # fmt: skip
    m = sc.spend_above_clearing(d)
    assert m.detail["total"] == 0 and m.detail["lost_claims"] == 1
    assert "1 lost claims" in m.summary


def test_render_has_baseline_framing_and_every_metric():
    text = sc.render(sc.build_metrics(None, None, None))
    assert "baselines, not targets" in text and "no pass/fail" in text
    assert text.count("no data (n=0)") == 5
