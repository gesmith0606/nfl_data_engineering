"""
Tests for the rule-based text extractor (src/sentiment/processing/rule_extractor.py).

Covers:
- Injury pattern detection (ruled_out, questionable, doubtful, limited, full, dnp, ir, returning)
- Roster move patterns (traded, released, signed, starter, benched)
- Sentiment patterns (positive, negative)
- Sentiment scoring and confidence capping
- Multi-pattern documents
- No-match documents returning empty list
- PlayerSignal format consistency with Claude extractor
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from typing import List
from unittest.mock import MagicMock, patch

# Ensure project root is on sys.path
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from src.sentiment.processing.extractor import PlayerSignal


class TestRuleExtractorAvailability(unittest.TestCase):
    """RuleExtractor.is_available should always return True."""

    def test_is_available_always_true(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        ext = RuleExtractor()
        self.assertTrue(ext.is_available)


class TestInjuryPatterns(unittest.TestCase):
    """Injury pattern detection tests."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_ruled_out(self) -> None:
        doc = {
            "title": "Patrick Mahomes ruled out for Sunday",
            "body_text": "Chiefs QB Patrick Mahomes has been ruled out.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        signal = signals[0]
        self.assertLess(signal.sentiment, -0.5)
        self.assertTrue(signal.is_ruled_out)
        self.assertEqual(signal.category, "injury")

    def test_questionable(self) -> None:
        doc = {
            "title": "Travis Kelce questionable with knee",
            "body_text": "Travis Kelce is listed as questionable.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        signal = signals[0]
        self.assertLess(signal.sentiment, 0)
        self.assertTrue(signal.is_questionable)
        self.assertEqual(signal.category, "injury")

    def test_doubtful(self) -> None:
        doc = {
            "title": "Davante Adams doubtful",
            "body_text": "Davante Adams is doubtful for the game.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertLess(signals[0].sentiment, -0.3)

    def test_full_participant(self) -> None:
        doc = {
            "title": "Josh Allen full participant",
            "body_text": "Josh Allen was a full participant in practice.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertGreater(signals[0].sentiment, 0)

    def test_dnp(self) -> None:
        doc = {
            "title": "Tyreek Hill did not practice",
            "body_text": "Tyreek Hill DNP on Wednesday.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertLess(signals[0].sentiment, 0)

    def test_limited_practice(self) -> None:
        doc = {
            "title": "Saquon Barkley limited in practice",
            "body_text": "Saquon Barkley was a limited participant.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertLess(signals[0].sentiment, 0)

    def test_ir_placement(self) -> None:
        doc = {
            "title": "Joe Burrow placed on IR",
            "body_text": "Bengals placed Joe Burrow on injured reserve.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertLess(signals[0].sentiment, -0.5)

    def test_returning_from_ir(self) -> None:
        doc = {
            "title": "Christian McCaffrey activated from IR",
            "body_text": "Christian McCaffrey return to practice.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertGreater(signals[0].sentiment, 0)
        self.assertTrue(signals[0].is_returning)


class TestRosterPatterns(unittest.TestCase):
    """Roster move pattern detection tests."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_traded(self) -> None:
        doc = {
            "title": "Amari Cooper traded to Bills",
            "body_text": "Deal sends Amari Cooper to Buffalo.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertEqual(signals[0].category, "trade")

    def test_released(self) -> None:
        doc = {
            "title": "Ezekiel Elliott released by Cowboys",
            "body_text": "Cowboys released Ezekiel Elliott.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertLess(signals[0].sentiment, 0)
        self.assertEqual(signals[0].category, "trade")

    def test_signed(self) -> None:
        doc = {
            "title": "Dalvin Cook signed with Jets",
            "body_text": "Dalvin Cook agrees to terms with the Jets.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertGreater(signals[0].sentiment, 0)
        self.assertEqual(signals[0].category, "trade")

    def test_named_starter(self) -> None:
        doc = {
            "title": "Bryce Young named starter",
            "body_text": "Bryce Young will start for the Panthers.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertGreater(signals[0].sentiment, 0)
        self.assertEqual(signals[0].category, "usage")

    def test_benched(self) -> None:
        doc = {
            "title": "Russell Wilson benched",
            "body_text": "Russell Wilson is losing starting job.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertLess(signals[0].sentiment, 0)
        self.assertEqual(signals[0].category, "usage")


class TestSentimentPatterns(unittest.TestCase):
    """General positive/negative sentiment detection tests."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_positive_breakout(self) -> None:
        doc = {
            "title": "Amon-Ra St. Brown breakout game",
            "body_text": "Dominant performance by Amon-Ra St. Brown.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertGreater(signals[0].sentiment, 0)

    def test_negative_struggling(self) -> None:
        doc = {
            "title": "Derrick Henry struggling",
            "body_text": "Derrick Henry has been disappointing.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        self.assertLess(signals[0].sentiment, 0)


class TestConfidenceCapping(unittest.TestCase):
    """Rule-based confidence should be capped at 0.7."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_confidence_capped(self) -> None:
        doc = {
            "title": "Patrick Mahomes ruled out",
            "body_text": "Patrick Mahomes has been ruled out.",
        }
        signals = self.extractor.extract(doc)
        for signal in signals:
            self.assertLessEqual(signal.confidence, 0.7)

    def test_confidence_positive(self) -> None:
        doc = {
            "title": "Josh Allen full practice",
            "body_text": "Josh Allen was a full participant.",
        }
        signals = self.extractor.extract(doc)
        for signal in signals:
            self.assertGreater(signal.confidence, 0)
            self.assertLessEqual(signal.confidence, 0.7)


class TestNoMatch(unittest.TestCase):
    """Documents with no recognizable patterns return empty list."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_empty_text(self) -> None:
        doc = {"title": "", "body_text": ""}
        signals = self.extractor.extract(doc)
        self.assertEqual(signals, [])

    def test_no_patterns(self) -> None:
        doc = {
            "title": "NFL schedule released",
            "body_text": "The NFL has released the 2026 schedule.",
        }
        signals = self.extractor.extract(doc)
        self.assertEqual(signals, [])


class TestMultiPattern(unittest.TestCase):
    """Documents with multiple patterns/players produce multiple signals."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_multi_player_text(self) -> None:
        doc = {
            "title": "Injury report: multiple players",
            "body_text": (
                "Patrick Mahomes is questionable. "
                "Travis Kelce has been ruled out. "
                "Isiah Pacheco is a full participant."
            ),
        }
        signals = self.extractor.extract(doc)
        # Should have signals for multiple players
        self.assertGreaterEqual(len(signals), 2)

        # Check different player names are represented
        names = {s.player_name for s in signals}
        self.assertGreaterEqual(len(names), 2)

    def test_multi_player_text_per_player_event_attribution(self) -> None:
        """Each player must get THEIR OWN event, not the doc's top match.

        Regression test: extract() used to run pattern matching against
        the whole combined document and then stamp the single
        highest-priority match onto every player found in the text. In
        "Mahomes is questionable. Kelce has been ruled out.", that bug
        tagged BOTH players is_ruled_out (sentiment -0.9), which zeroes
        the fantasy projection multiplier for both downstream. Mahomes
        should be questionable (not ruled out); Kelce should be ruled out.
        """
        doc = {
            "title": "Injury report: multiple players",
            "body_text": (
                "Patrick Mahomes is questionable. " "Travis Kelce has been ruled out."
            ),
        }
        signals = self.extractor.extract(doc)
        by_name = {s.player_name: s for s in signals}
        self.assertIn("Patrick Mahomes", by_name)
        self.assertIn("Travis Kelce", by_name)

        mahomes = by_name["Patrick Mahomes"]
        self.assertTrue(mahomes.is_questionable)
        self.assertFalse(mahomes.is_ruled_out)

        kelce = by_name["Travis Kelce"]
        self.assertTrue(kelce.is_ruled_out)
        self.assertFalse(kelce.is_questionable)


class TestSubjectBinding(unittest.TestCase):
    """A status event belongs to its clause's subject, not every name nearby.

    Two players in one sentence used to share whatever pattern the sentence
    matched. The two real 2026 week-15 cases below both zeroed a player who
    was healthy (Ewers: the starter; Evans: questionable only).
    """

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def _by_name(self, title: str, body: str = "") -> dict:
        signals = self.extractor.extract({"title": title, "body_text": body})
        return {s.player_name: s for s in signals}

    def test_yahoo_ewers_starts_because_lawrence_is_out(self) -> None:
        # Yahoo RSS 9a267c92-b454-394f-9c45-b23cd56c0892, verbatim.
        by_name = self._by_name(
            "Who is Quinn Ewers? Jaguars QB starting Week 15 after Trevor "
            "Lawrence concussion",
            "Quinn Ewers will be the Jacksonville Jaguars' Week 15 starting "
            "quarterback after Trevor Lawrence was ruled out due to a "
            "concussion. Get to know Ewers.",
        )
        self.assertTrue(by_name["Trevor Lawrence"].is_ruled_out)
        ewers = by_name.get("Quinn Ewers")
        self.assertFalse(ewers is not None and ewers.is_ruled_out)

    def test_pft_evans_questionable_lenoir_ruled_out(self) -> None:
        # PFT headline, 2026-12-17, verbatim.
        by_name = self._by_name(
            "Mike Evans questionable, Deommodore Lenoir ruled out for "
            "Thursday night",
            "The 49ers have released their final injury report for Thursday "
            "night's game against the Chargers.",
        )
        evans = by_name["Mike Evans"]
        self.assertTrue(evans.is_questionable)
        self.assertFalse(evans.is_ruled_out)
        lenoir = by_name["Deommodore Lenoir"]
        self.assertTrue(lenoir.is_ruled_out)

    def test_reversed_lawrence_out_so_ewers_starts(self) -> None:
        by_name = self._by_name("Trevor Lawrence is ruled out, so Quinn Ewers starts")
        self.assertTrue(by_name["Trevor Lawrence"].is_ruled_out)
        ewers = by_name.get("Quinn Ewers")
        self.assertFalse(ewers is not None and ewers.is_ruled_out)

    def test_reversed_ewers_starts_with_lawrence_ruled_out(self) -> None:
        by_name = self._by_name("Quinn Ewers will start with Trevor Lawrence ruled out")
        self.assertTrue(by_name["Trevor Lawrence"].is_ruled_out)
        ewers = by_name["Quinn Ewers"]
        self.assertFalse(ewers.is_ruled_out)
        self.assertTrue(ewers.is_usage_boost)

    def test_reversed_lenoir_ruled_out_semicolon_evans_questionable(self) -> None:
        by_name = self._by_name(
            "Deommodore Lenoir has been ruled out; Mike Evans is questionable"
        )
        self.assertTrue(by_name["Deommodore Lenoir"].is_ruled_out)
        self.assertFalse(by_name["Deommodore Lenoir"].is_questionable)
        self.assertTrue(by_name["Mike Evans"].is_questionable)
        self.assertFalse(by_name["Mike Evans"].is_ruled_out)

    def test_single_player_sentence_still_extracts(self) -> None:
        by_name = self._by_name(
            "Mike Evans, who hurt his hamstring Sunday, has been ruled out."
        )
        self.assertTrue(by_name["Mike Evans"].is_ruled_out)


class TestPlayerSignalFormat(unittest.TestCase):
    """Verify signals match the PlayerSignal dataclass from extractor.py."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_signal_is_player_signal_instance(self) -> None:
        doc = {
            "title": "Patrick Mahomes ruled out",
            "body_text": "Patrick Mahomes is ruled out for Sunday.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        for signal in signals:
            self.assertIsInstance(signal, PlayerSignal)

    def test_signal_has_all_fields(self) -> None:
        doc = {
            "title": "Josh Allen questionable",
            "body_text": "Josh Allen is questionable with an ankle.",
        }
        signals = self.extractor.extract(doc)
        self.assertTrue(len(signals) > 0)
        signal = signals[0]
        # Check all expected fields exist
        self.assertIsInstance(signal.player_name, str)
        self.assertIsInstance(signal.sentiment, float)
        self.assertIsInstance(signal.confidence, float)
        self.assertIsInstance(signal.category, str)
        self.assertIsInstance(signal.is_ruled_out, bool)
        self.assertIsInstance(signal.is_inactive, bool)
        self.assertIsInstance(signal.is_questionable, bool)
        self.assertIsInstance(signal.is_suspended, bool)
        self.assertIsInstance(signal.is_returning, bool)

    def test_to_dict_works(self) -> None:
        doc = {
            "title": "Patrick Mahomes ruled out",
            "body_text": "Mahomes ruled out.",
        }
        signals = self.extractor.extract(doc)
        if signals:
            d = signals[0].to_dict()
            self.assertIn("player_name", d)
            self.assertIn("sentiment", d)
            self.assertIn("events", d)


class TestClauseAttribution(unittest.TestCase):
    """A status event belongs to the player in the trigger's own clause.

    Regression for GIQ review P0-2: "Quinn Ewers will start after Trevor
    Lawrence was ruled out" marked BOTH quarterbacks ruled out (plus a
    "Jacksonville Jaguars" pseudo-player), and the News feed showed
    "Quinn Ewers · Ruled Out".
    """

    EWERS_DOC = {
        "title": (
            "Who is Quinn Ewers? Jaguars QB starting Week 15 after "
            "Trevor Lawrence concussion"
        ),
        "body_text": (
            "Quinn Ewers will be the Jaguars' starting quarterback in Week 15 "
            "after Trevor Lawrence was ruled out with a concussion."
        ),
    }

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def _by_name(self, doc: dict) -> dict:
        return {s.player_name: s for s in self.extractor.extract(doc)}

    def test_two_quarterback_article(self) -> None:
        by_name = self._by_name(self.EWERS_DOC)
        self.assertIn("Trevor Lawrence", by_name)
        self.assertTrue(by_name["Trevor Lawrence"].is_ruled_out)
        if "Quinn Ewers" in by_name:
            self.assertFalse(by_name["Quinn Ewers"].is_ruled_out)
        self.assertFalse(any("Jaguars" in n for n in by_name))

    def test_two_quarterback_article_real_body(self) -> None:
        """The stored week-15 body text: team possessive inside the sentence."""
        doc = {
            "title": self.EWERS_DOC["title"],
            "body_text": (
                "Quinn Ewers will be the Jacksonville Jaguars' Week 15 starting "
                "quarterback after Trevor Lawrence was ruled out due to a "
                "concussion. Get to know Ewers."
            ),
        }
        by_name = self._by_name(doc)
        self.assertTrue(by_name["Trevor Lawrence"].is_ruled_out)
        self.assertFalse(getattr(by_name.get("Quinn Ewers"), "is_ruled_out", False))
        self.assertNotIn("Jacksonville Jaguars", by_name)

    def test_later_correction_is_returning_not_ruled_out(self) -> None:
        by_name = self._by_name(
            {"title": "Trevor Lawrence cleared, will start Week 16", "body_text": ""}
        )
        lawrence = by_name["Trevor Lawrence"]
        self.assertTrue(lawrence.is_returning)
        self.assertFalse(lawrence.is_ruled_out)

    def test_cleared_waivers_is_not_returning(self) -> None:
        by_name = self._by_name(
            {"title": "Trevor Lawrence cleared waivers on Tuesday", "body_text": ""}
        )
        self.assertFalse(getattr(by_name.get("Trevor Lawrence"), "is_returning", False))

    def test_injury_report_headline(self) -> None:
        doc = {
            "title": (
                "NFL Week 15 injury report: Lions' Jahmyr Gibbs back in action, "
                "Rams' Myles Garrett questionable"
            ),
            "body_text": "",
        }
        by_name = self._by_name(doc)
        self.assertTrue(by_name["Myles Garrett"].is_questionable)
        self.assertFalse(by_name["Jahmyr Gibbs"].is_questionable)
        self.assertNotIn("Lions' Jahmyr", by_name)
        self.assertNotIn("Rams' Myles", by_name)
        self.assertFalse(any("'" in n for n in by_name))

    def test_one_status_each_across_sentences_still_works(self) -> None:
        # Same shape as TestMultiPattern's regression (candidates are
        # two-word names, so the sentence uses full names).
        by_name = self._by_name(
            {
                "title": "x",
                "body_text": (
                    "Patrick Mahomes is questionable. Travis Kelce has been ruled out."
                ),
            }
        )
        self.assertTrue(by_name["Patrick Mahomes"].is_questionable)
        self.assertFalse(by_name["Patrick Mahomes"].is_ruled_out)
        self.assertTrue(by_name["Travis Kelce"].is_ruled_out)

    def test_surname_only_second_player_is_still_another_subject(self) -> None:
        by_name = self._by_name(
            {
                "title": "Quinn Ewers starts after Lawrence was ruled out",
                "body_text": "",
            }
        )
        self.assertFalse(getattr(by_name.get("Quinn Ewers"), "is_ruled_out", False))

    def test_coordinated_subjects_share_the_predicate(self) -> None:
        """'A and B were ruled out' / 'A, B ruled out': both are out."""
        for body in (
            "Patrick Mahomes and Travis Kelce were ruled out.",
            "Patrick Mahomes, Travis Kelce ruled out.",
        ):
            by_name = self._by_name({"title": "x", "body_text": body})
            for name in ("Patrick Mahomes", "Travis Kelce"):
                self.assertTrue(by_name[name].is_ruled_out, body)

    def test_team_subject_ruling_out_a_list_of_players(self) -> None:
        by_name = self._by_name(
            {
                "title": "Seahawks rule out two, list DT Jarran Reed as doubtful",
                "body_text": (
                    "The Seahawks ruled out right tackle Abraham Lucas (ankle) "
                    "and cornerback Nehemiah Pritchett (hamstring) for Sunday's "
                    "game against the Giants."
                ),
            }
        )
        self.assertTrue(by_name["Abraham Lucas"].is_ruled_out)
        self.assertTrue(by_name["Nehemiah Pritchett"].is_ruled_out)

    def test_lead_in_naming_an_unknown_subject_is_left_unattributed(self) -> None:
        """'Reporter Smith ruled out ...' style lead-in: unknown beats a guess."""
        by_name = self._by_name(
            {
                "title": "x",
                "body_text": (
                    "Per Schefter ruled out: Patrick Mahomes; Travis Kelce will start."
                ),
            }
        )
        for name in ("Patrick Mahomes", "Travis Kelce"):
            self.assertFalse(getattr(by_name.get(name), "is_ruled_out", False))

    def test_single_player_sentence_keeps_status(self) -> None:
        for title in (
            "Travis Kelce (Achilles) ruled out",
            "Travis Kelce was ruled out after Sunday's game",
            "Travis Kelce ruled out with a knee injury",
            "Myles Garrett listed as questionable for Sunday",
        ):
            signals = self.extractor.extract({"title": title, "body_text": ""})
            self.assertEqual(len(signals), 1, title)
            s = signals[0]
            self.assertTrue(s.is_ruled_out or s.is_questionable, title)

    def test_misattributed_status_flags_stale_cross_attribution(self) -> None:
        denied = self.extractor.misattributed_status(self.EWERS_DOC)
        self.assertIn("is_ruled_out", denied.get("Quinn Ewers", frozenset()))
        self.assertNotIn("Trevor Lawrence", denied)


_STATUS = (
    "is_ruled_out",
    "is_inactive",
    "is_questionable",
    "is_suspended",
    "is_returning",
    "is_activated",
)


class TestAttributionRegressions(unittest.TestCase):
    """Real committed headlines that an earlier version of the clause rule
    broke (Codex review of fix/news-injury-attribution)."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def _by_name(self, title: str, body: str = "") -> dict:
        """Signals by name; also asserts the read-time re-check agrees."""
        doc = {"title": title, "body_text": body}
        by_name = {s.player_name: s for s in self.extractor.extract(doc)}
        denied = self.extractor.misattributed_status(doc)
        for name, signal in by_name.items():
            held = {f for f in _STATUS if getattr(signal, f)}
            self.assertFalse(held & denied.get(name, frozenset()), (title, name))
        return by_name

    def test_team_nickname_is_not_another_players_surname(self) -> None:
        by_name = self._by_name(
            "Bills OLB Greg Rousseau is officially inactive vs. Bears",
            "The Bills will be without Greg Rousseau on Sunday.",
        )
        self.assertTrue(by_name["Greg Rousseau"].is_inactive)
        self.assertNotIn("The Bills", by_name)

    def test_status_after_headline_colon(self) -> None:
        by_name = self._by_name(
            "Deebo Samuel: Questionable for Week 14",
            "Nick Wagoner of ESPN reports Samuel is questionable.",
        )
        self.assertTrue(by_name["Deebo Samuel"].is_questionable)
        by_name = self._by_name(
            "Jordan Addison: Full participant in Tuesday's walkthrough"
        )
        self.assertTrue(by_name["Jordan Addison"].is_returning)

    def test_negated_clearance_is_not_returning(self) -> None:
        doc = {
            "title": "Michael Penix update",
            "body_text": "Michael Penix has still not been fully cleared to return.",
        }
        for s in self.extractor.extract(doc):
            self.assertFalse(s.is_returning)

    def test_city_first_name_is_a_player(self) -> None:
        by_name = self._by_name(
            "Dallas Goedert ruled out, won't return vs. Seahawks on Saturday"
        )
        self.assertTrue(by_name["Dallas Goedert"].is_ruled_out)

    def test_parenthetical_player_does_not_take_the_outer_predicate(self) -> None:
        by_name = {
            s.player_name: s
            for s in self.extractor.extract(
                {
                    "title": "Trevor Lawrence (backup: Quinn Ewers) ruled out for Sunday",
                    "body_text": "",
                }
            )
        }
        self.assertTrue(by_name["Trevor Lawrence"].is_ruled_out)
        self.assertFalse(getattr(by_name.get("Quinn Ewers"), "is_ruled_out", False))

    def test_list_headlines_keep_every_player(self) -> None:
        by_name = self._by_name("Riq Woolen, Dallas Goedert ruled out for Eagles")
        self.assertTrue(by_name["Riq Woolen"].is_ruled_out)
        self.assertTrue(by_name["Dallas Goedert"].is_ruled_out)
        by_name = self._by_name(
            "NY Giants news: Cam Skattebo out Sunday, Malik Nabers and Abdul "
            "Carter questionable, more"
        )
        self.assertTrue(by_name["Malik Nabers"].is_questionable)
        self.assertTrue(by_name["Abdul Carter"].is_questionable)
        self.assertFalse(getattr(by_name.get("Cam Skattebo"), "is_questionable", False))
        by_name = self._by_name(
            "Mike Evans questionable, Deommodore Lenoir ruled out for Thursday night"
        )
        self.assertTrue(by_name["Mike Evans"].is_questionable)
        self.assertFalse(by_name["Mike Evans"].is_ruled_out)
        self.assertTrue(by_name["Deommodore Lenoir"].is_ruled_out)


class TestNameCandidates(unittest.TestCase):
    """Team names and possessive fragments never become player names."""

    def setUp(self) -> None:
        from src.sentiment.processing.rule_extractor import RuleExtractor

        self.extractor = RuleExtractor()

    def test_team_possessive_prefix_is_skipped(self) -> None:
        names = self.extractor._extract_names(
            "Lions' Jahmyr Gibbs back in action, Rams' Myles Garrett questionable"
        )
        self.assertEqual(names, ["Jahmyr Gibbs", "Myles Garrett"])

    def test_team_names_are_dropped(self) -> None:
        names = self.extractor._extract_names(
            "The Jacksonville Jaguars' Week 15 starter. Los Angeles Rams "
            "and Kansas City face off."
        )
        self.assertNotIn("Jacksonville Jaguars", names)
        self.assertNotIn("Los Angeles", names)
        self.assertNotIn("Kansas City", names)

    def test_trailing_possessive_is_stripped(self) -> None:
        names = self.extractor._extract_names("but Isiah Pacheco's ankle is a concern")
        self.assertEqual(names, ["Isiah Pacheco"])

    def test_initials_first_name(self) -> None:
        names = self.extractor._extract_names(
            "A.J. Brown out for season, Trevor Lawrence in concussion protocol"
        )
        self.assertEqual(names, ["A.J. Brown", "Trevor Lawrence"])
        by_name = {
            s.player_name: s
            for s in self.extractor.extract(
                {
                    "title": (
                        "NFL news, live updates: A.J. Brown out for season, "
                        "Trevor Lawrence in concussion protocol"
                    )
                }
            )
        }
        self.assertTrue(by_name["A.J. Brown"].is_ruled_out)
        self.assertFalse(getattr(by_name.get("Trevor Lawrence"), "is_ruled_out", False))


if __name__ == "__main__":
    unittest.main()
