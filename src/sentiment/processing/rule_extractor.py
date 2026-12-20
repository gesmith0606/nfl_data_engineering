"""Rule-based text extraction for NFL sentiment signals.

Uses regex patterns to extract player status, roster moves, usage
changes, weather risk, and sentiment from news articles and Reddit
posts. No external API required -- works offline with zero cost.

This extractor is the PRIMARY model-facing signal source per
Phase 61 CONTEXT D-02. The optional Claude Haiku extractor in
``extractor.py`` is demoted to website-only enrichment (D-04).

Event schema (LOCKED for Plan 61-03 consumption)
------------------------------------------------
The extractor emits structured boolean flags via ``PlayerSignal``
(see ``src/sentiment/processing/extractor.py``). The full event
vocabulary is:

Injury events (5)::

    is_ruled_out     — officially ruled out for a game
    is_inactive      — on the inactive list
    is_questionable  — questionable / game-time decision
    is_suspended     — league or team suspension
    is_returning     — returning from injury or suspension

Transaction events (4)::

    is_traded        — changed teams via trade
    is_released      — released, waived, cut
    is_signed        — signed contract, extension, inked deal
    is_activated     — activated from IR/PUP/suspension
                       (also sets is_returning for backward compat)

Usage events (2)::

    is_usage_boost   — named starter, workhorse, lead back,
                       primary target, promoted, increased role
    is_usage_drop    — benched, demoted, splitting carries,
                       limited snaps, timeshare, committee

Weather events (1)::

    is_weather_risk  — blizzard, high winds >= 25 mph, game in
                       doubt, freezing rain, heavy rain

Draft-season events (7, Plan 72-01)::

    is_drafted               — player was selected in the NFL Draft
    is_rumored_destination   — speculation that names a specific team
    is_coaching_change       — head coach / coordinator hire-or-fire
    is_trade_buzz            — soft trade speculation (no team named)
    is_holdout               — skipping minicamp / OTAs / training camp
    is_cap_cut               — release driven by salary-cap moves
    is_rookie_buzz           — pre-draft prospect hype / draft-board surge

Design principles
-----------------
* HIGH PRECISION > recall (T-61-02-01): prefer false negatives
  over false positives. Ambiguous phrases ("considered in trade
  talks") do NOT fire the flag. Adversarial phrasing is blocked
  by word-boundary anchors and bounded quantifiers.
* No unbounded ``.*`` inside alternations (T-61-02-02): all
  numeric/repeating patterns use bounded quantifiers to prevent
  catastrophic regex backtracking.
* Confidence ceiling ``_RULE_CONFIDENCE = 0.7`` applies to every
  rule-produced signal; Claude may go higher.
* Category vocabulary must stay inside ``_VALID_CATEGORIES``
  from ``extractor.py``:
  {injury, usage, trade, weather, motivation, legal, general}.

Public API
----------
>>> extractor = RuleExtractor()
>>> signals = extractor.extract(doc)
>>> [s.player_name for s in signals]
['Patrick Mahomes']
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.sentiment.aggregation.team_weekly import TEAM_NAME_TO_ABBR
from src.sentiment.processing.extractor import PlayerSignal

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Pattern definitions
# ---------------------------------------------------------------------------

# Each entry: (compiled_regex, sentiment, category, event_flags_dict).
# Event flags must match PlayerSignal fields; see module docstring
# for the canonical event vocabulary locked for Plan 61-03.

_PatternEntry = Tuple[re.Pattern, float, str, Dict[str, bool]]


# Fixed-width lookbehinds rejecting a negated recovery phrase: "not
# cleared", "not been cleared", "not been fully cleared", "isn't back".
_NOT_NEGATED = "".join(
    f"(?<!{re.escape(w)})"
    for w in (
        "not ",
        "n't ",
        "never ",
        "not yet ",
        "not been ",
        "not fully ",
        "yet to be ",
        "not been fully ",
        "not yet been ",
        "n't been ",
        "n't been fully ",
    )
)


def _compile_patterns() -> List[_PatternEntry]:
    """Build the ordered list of pattern rules.

    Pattern priority is controlled by list order: the first regex
    that matches the document wins. More specific patterns must
    therefore appear before more general ones (e.g. ``re-signed``
    must not accidentally match a ``released`` pattern — handled by
    anchoring on ``\\bsigned\\s+`` and pairing with re-sign variants
    under ``_transaction``).

    Returns:
        List of (regex, sentiment, category, events) tuples.
    """
    entries: List[_PatternEntry] = []

    # -- Transaction patterns (Plan 61-02) --
    # Activation must be declared BEFORE injury patterns so that a
    # headline like "Kelce activated from injured reserve" fires the
    # positive activation flag rather than the negative IR flag.
    # Ordered: activation → released → signed → traded. Each entry
    # sets a specific transaction flag; activations also set
    # ``is_returning`` for backward compatibility with consumers that
    # predate the event expansion.
    _transaction = [
        # Activation from IR/PUP/suspension — most specific, first
        (
            r"activated\s+from\s+(?:IR|injured\s+reserve|PUP|suspension)",
            0.4,
            {"is_activated": True, "is_returning": True},
        ),
        # Release / waiver — before "signed" so "waived" does not
        # collide with "re-signed" semantics
        (
            r"released|waived|cut\s+by|designated\s+for\s+release",
            -0.5,
            {"is_released": True},
        ),
        # Signed / extension — anchored on word-boundary + explicit
        # preposition + bounded contract-length phrase to avoid
        # catching "re-signed" (which prefixes with re-) or bare
        # "signed" in unrelated phrases. Also matches "inked a deal"
        # and "agrees to terms".
        (
            r"\bsigned\s+(?:with|a\s+(?:one|two|three|four|five)[\s-]year)"
            r"|agrees?\s+to\s+terms"
            r"|contract\s+extension"
            r"|inked\s+a\s+deal"
            r"|claimed\s+off\s+waivers",
            0.2,
            {"is_signed": True},
        ),
        # Trade — requires deterministic trade phrasing. Speculation
        # phrases like "considered in trade talks" are deliberately
        # NOT matched (precision > recall per T-61-02-01).
        (
            r"traded\s+to"
            r"|deal\s+sends"
            r"|acquired\s+(?:via\s+trade|in\s+trade)"
            r"|dealt\s+to"
            r"|trade\s+(?:sends|acquires)",
            -0.2,
            {"is_traded": True},
        ),
    ]
    for pat, sent, evts in _transaction:
        entries.append((re.compile(pat, re.IGNORECASE), sent, "trade", evts))

    # -- Injury patterns --
    # Declared AFTER transactions so that "activated from IR" fires
    # the activation branch rather than the "injured reserve" branch.
    _injury = [
        # Severe negative
        (
            r"ruled\s+out|will\s+not\s+play|out\s+for\s+(?:the\s+)?(?:season|game|week)",
            -0.9,
            {"is_ruled_out": True},
        ),
        (
            r"placed\s+on\s+IR|injured\s+reserve|out\s+for\s+season",
            -0.9,
            {"is_ruled_out": True},
        ),
        (r"inactive|is\s+inactive", -0.7, {"is_inactive": True}),
        # Moderate negative
        (r"doubtful|unlikely\s+to\s+play", -0.6, {}),
        (r"did\s+not\s+practice|DNP|sat\s+out", -0.4, {}),
        (
            r"questionable|game[\s-]time\s+decision|50[\s-]50",
            -0.3,
            {"is_questionable": True},
        ),
        (r"limited\s+participant|limited\s+practice|limited\s+in", -0.1, {}),
        # Suspension — sets is_suspended explicitly so rules can fire
        # it without needing the Claude events dict. Matches both
        # numeric ("suspended 4 games") and word ("suspended four
        # games") game counts, plus "by the league/team" and
        # "indefinitely" variants. Bounded quantifier prevents
        # catastrophic backtracking (T-61-02-02).
        (
            r"suspended\s+(?:"
            r"by\s+the\s+(?:league|team)"
            r"|\d{1,2}\s+games?"
            r"|(?:one|two|three|four|five|six|eight|ten|twelve)\s+games?"
            r"|indefinitely"
            r")"
            r"|serving\s+a\s+suspension",
            -0.8,
            {"is_suspended": True},
        ),
        # Positive — recovery / return-to-action
        (r"return(?:ed)?\s+to\s+practice|coming\s+back", 0.4, {"is_returning": True}),
        # Cleared to play / back in action. Anchored on explicit
        # play/protocol phrasing so "cleared waivers" (a transaction)
        # never fires it.
        # Negated forms ("has still not been fully cleared to return",
        # "isn't back in action") are excluded by the fixed-width
        # lookbehinds in _NOT_NEGATED.
        (
            _NOT_NEGATED + r"\b(?:fully\s+)?cleared\s+(?:to\s+(?:play|return|practice)"
            r"|from\s+(?:the\s+)?(?:concussion\s+)?protocol)"
            r"|" + _NOT_NEGATED + r"\bcleared,?\s+(?:and\s+)?will\s+(?:start|play)"
            r"|" + _NOT_NEGATED + r"\bback\s+in\s+action",
            0.4,
            {"is_returning": True},
        ),
        (
            r"full\s+participant|full\s+practice|fully\s+healthy",
            0.3,
            {"is_returning": True},
        ),
    ]
    for pat, sent, evts in _injury:
        entries.append((re.compile(pat, re.IGNORECASE), sent, "injury", evts))

    # -- Role change / usage patterns --
    # Priority order: strong-signal usage phrases first (workhorse,
    # primary target, lead back), then the original role pattern set.
    # All entries set is_usage_boost or is_usage_drop so Plan 61-03's
    # apply_event_adjustments can key on structured flags rather than
    # continuous sentiment (D-03).
    _role = [
        # Strong usage-boost phrases (new in 61-02)
        (
            r"named\s+starter"
            r"|earned\s+starting"
            r"|expected\s+to\s+start"
            r"|will\s+start"
            r"|workhorse(?:\s+back)?"
            r"|lead\s+back"
            r"|primary\s+target"
            r"|bell[\s-]cow",
            0.5,
            {"is_usage_boost": True},
        ),
        # Promotion / increased workload (existing, augmented)
        (
            r"increased\s+role"
            r"|expanded\s+role"
            r"|more\s+touches"
            r"|promoted\s+to\s+starter"
            r"|promoted",
            0.3,
            {"is_usage_boost": True},
        ),
        # Strong usage-drop phrases (new in 61-02)
        # Bounded quantifier on \d{1,2} prevents catastrophic
        # backtracking (T-61-02-02).
        (
            r"splitting\s+carries"
            r"|timeshare"
            r"|committee\s+back"
            r"|limited\s+snaps"
            r"|limited\s+to\s+\d{1,2}\s+snaps"
            r"|saw\s+only"
            r"|rotational",
            -0.3,
            {"is_usage_drop": True},
        ),
        # Bench / demotion (existing, augmented with 'demoted to backup')
        (
            r"benched"
            r"|demoted(?:\s+to\s+backup)?"
            r"|losing\s+(?:starting\s+)?(?:job|snaps)"
            r"|losing\s+starting"
            r"|decreased\s+role"
            r"|reduced\s+workload",
            -0.6,
            {"is_usage_drop": True},
        ),
    ]
    for pat, sent, evts in _role:
        entries.append((re.compile(pat, re.IGNORECASE), sent, "usage", evts))

    # -- Weather patterns (Plan 61-02) --
    # Only fire is_weather_risk for extreme conditions that realistically
    # affect pass/rush volume or accuracy. Benign mentions ("light rain
    # on Wednesday practice") deliberately do NOT match.
    # Bounded \d{2,} quantifier prevents catastrophic regex backtracking
    # (T-61-02-02); the threshold of two-digit wind speeds starts at 10
    # mph, which with the "sustained/gusts" anchor filters out casual
    # wind mentions.
    _weather = [
        (
            r"blizzard|ice\s+storm|snowstorm|white[\s-]out\s+conditions",
            -0.4,
            {"is_weather_risk": True},
        ),
        (
            r"high\s+winds"
            r"|wind\s+gusts"
            r"|(?:sustained|gusts?)\s+(?:of\s+|up\s+to\s+)?\d{2,}\s*mph"
            r"|winds?\s+(?:over|above|of)\s+\d{2,}",
            -0.3,
            {"is_weather_risk": True},
        ),
        (
            r"game\s+(?:in\s+doubt|could\s+be\s+postponed|may\s+be\s+moved)"
            r"|weather\s+delay",
            -0.3,
            {"is_weather_risk": True},
        ),
        (
            r"heavy\s+rain|monsoon|torrential|freezing\s+rain",
            -0.2,
            {"is_weather_risk": True},
        ),
    ]
    for pat, sent, evts in _weather:
        entries.append((re.compile(pat, re.IGNORECASE), sent, "weather", evts))

    # -- Draft-season patterns (Plan 72-01) --
    # 7 high-precision keyword patterns for the new draft-season event
    # flags. The Claude path is the primary producer for these events
    # (it can disambiguate context that bare keywords cannot), so the
    # rule path is a low-confidence zero-cost fallback. Signals that
    # ONLY fire draft-season flags are confidence-capped at
    # ``_DRAFT_SEASON_CONFIDENCE`` (0.5) inside ``RuleExtractor.extract``.
    #
    # Bounded quantifiers + word-boundary anchors per T-72-01-02
    # (no unbounded ``.*`` inside alternations — prevents catastrophic
    # backtracking on adversarial Bronze text).
    _draft_season = [
        # is_drafted — confirmed selection in the NFL Draft.
        (
            r"\bdrafted\s+(?:by|to)\s+the\s+\w{3,20}\b",
            0.4,
            "general",
            {"is_drafted": True},
        ),
        # is_rumored_destination — speculation that names a specific team
        # (different from generic is_trade_buzz which does not name one).
        (
            r"\b(?:rumored\s+to\s+land|rumored\s+destination" r"|could\s+land\s+in)\b",
            0.0,
            "trade",
            {"is_rumored_destination": True},
        ),
        # is_coaching_change — head-coach / coordinator hire-or-fire.
        (
            r"\b(?:hired\s+as|fired"
            r"|new\s+(?:head\s+coach|coordinator)"
            r"|coaching\s+change)\b",
            -0.1,
            "general",
            {"is_coaching_change": True},
        ),
        # is_trade_buzz — soft trade speculation (no team named).
        (
            r"\b(?:trade\s+rumor"
            r"|rumored\s+to\s+be\s+(?:traded|dealt|moved)"
            r"|trade\s+speculation)\b",
            -0.1,
            "trade",
            {"is_trade_buzz": True},
        ),
        # is_holdout — player skipping minicamp/OTAs/training camp.
        (
            r"\bhold(?:ing\s+)?out\b",
            -0.3,
            "trade",
            {"is_holdout": True},
        ),
        # is_cap_cut — release driven by salary-cap considerations.
        (
            r"\b(?:cap\s+(?:cut|casualty)" r"|salary[\s-]?cap\s+(?:cut|release))\b",
            -0.4,
            "trade",
            {"is_cap_cut": True},
        ),
        # is_rookie_buzz — pre-draft prospect hype / draft-board surge.
        (
            r"\b(?:rookie\s+buzz"
            r"|first[\s-]round\s+(?:hype|prospect)"
            r"|sleeper\s+rookie)\b",
            0.4,
            "motivation",
            {"is_rookie_buzz": True},
        ),
    ]
    for pat, sent, cat, evts in _draft_season:
        entries.append((re.compile(pat, re.IGNORECASE), sent, cat, evts))

    # -- General sentiment patterns --
    _positive = [
        (r"game[\s-]changing|monster\s+game", 0.5, {}),
        (
            r"breakout|career\s+game|dominant(?:\s+performance)?|elite|explosive",
            0.4,
            {},
        ),
    ]
    for pat, sent, evts in _positive:
        entries.append((re.compile(pat, re.IGNORECASE), sent, "general", evts))

    _negative = [
        (r"fumble\s+issues|drop\s+problems", -0.4, {}),
        (r"struggling|ineffective|concern|disappointing|bust|droppable", -0.3, {}),
    ]
    for pat, sent, evts in _negative:
        entries.append((re.compile(pat, re.IGNORECASE), sent, "general", evts))

    return entries


_PATTERNS: List[_PatternEntry] = _compile_patterns()

# Regex for extracting candidate player names from text (Title Case two-word).
# Handles hyphenated names (Amon-Ra), Mc/Mac prefixes (McCaffrey, McVay),
# St. prefix (St. Brown), apostrophes (O'Brien), suffixes (Jr., III) and
# two-initial first names (A.J. Brown, T.J. Watt).
_NAME_PATTERN = re.compile(
    r"\b((?:[A-Z]\.[A-Z]\.|[A-Z][a-z']{1,15}(?:[.-][A-Z][a-z']{0,15})*"
    r"(?:\.[A-Z]\.?)?)\s"
    r"(?:St\.\s)?(?:Mc|Mac)?[A-Z][a-z']{1,20}(?:-[A-Z][a-z']{1,15})?"
    r"(?:\s(?:Jr|Sr|II|III|IV|V)\.?)?)\b"
)

# Rule-based confidence ceiling
_RULE_CONFIDENCE = 0.7

# Lower confidence ceiling for the 7 draft-season patterns added in
# Plan 72-01. The Claude path is the primary producer for these events
# (it has full-context disambiguation that bare keywords cannot match);
# rule-only matches are flagged as low-confidence so downstream
# aggregators can de-prioritise them. Capped at 0.5 per CONTEXT D-01.
_DRAFT_SEASON_CONFIDENCE = 0.5

# Max chars to scan outward from a player-name mention when growing its
# sentence window (see ``RuleExtractor._sentence_window``). A real sentence
# boundary (. ! ? or newline) almost always turns up well inside this span;
# it only exists to bound the scan on a pathological punctuation-free blob.
# ponytail: fixed delimiter set + char cap, not a real sentence tokenizer --
# good enough to stop one player's event bleeding onto another's.
_WINDOW_CEILING = 500
_SENTENCE_DELIMS = ".!?\n"

# Player-status events. A status is a claim about ONE player, so in a
# sentence that names several players it attaches only to the player in
# the same clause as the trigger (see ``RuleExtractor._status_scopes``).
_STATUS_FLAGS = frozenset(
    {
        "is_ruled_out",
        "is_inactive",
        "is_questionable",
        "is_suspended",
        "is_returning",
        "is_activated",
    }
)

# Clause boundaries inside one sentence: punctuation that separates
# clauses, and connectors that introduce another subject ("Ewers starts
# AFTER Lawrence was ruled out"). Splitting is only ever consulted when a
# sentence names more than one player, and a clause naming nobody is
# merged back into the clause before it (so "Garrett listed as
# questionable" stays whole), which keeps single-player sentences exactly
# as they were. A clause that ends right after its name ("Riq Woolen,"
# / "Malik Nabers and") is a list item and shares the predicate of the
# clause that follows ("Riq Woolen, Dallas Goedert ruled out").
_CONNECTOR_WORDS = (
    "after|while|as|with|but|because|since|when|whereas|although"
    "|though|following|replacing|before|and"
)
_CLAUSE_BREAK = re.compile(
    r"[;:,\u2013\u2014&]|\s-\s|\b(?:" + _CONNECTOR_WORDS + r")\b",
    re.IGNORECASE,
)
_CONNECTOR = re.compile(r"\b(?:" + _CONNECTOR_WORDS + r")\b", re.IGNORECASE)

# What may follow a list item's name before the next clause: punctuation,
# a conjunction, or a position abbreviation ("DT Peter Woods, OT Josh
# Ezeudu inactive").
_LIST_FILLER = re.compile(r"^(?:[\s,&]|\band\b|\bor\b|\b[A-Z]{1,4}\b)*$")

# Team names / cities are not players. A candidate equal to a team alias
# ("Jacksonville Jaguars", "Green Bay") or to the start of one ("Los
# Angeles" of "Los Angeles Rams") is dropped.
_TEAM_ALIASES = frozenset(TEAM_NAME_TO_ABBR)
_TEAM_ALIAS_PREFIXES = frozenset(
    " ".join(alias.split()[:k])
    for alias in TEAM_NAME_TO_ABBR
    for k in range(2, len(alias.split()))
)

_NAME_SUFFIXES = frozenset({"Jr", "Sr", "II", "III", "IV", "V"})

# Team nicknames ("Bills", "Jaguars"): a candidate ending in one ("The
# Bills", "Angeles Chargers") is a team reference, never a player.
_TEAM_NICKNAMES = frozenset(
    {alias.split()[-1] for alias in TEAM_NAME_TO_ABBR if len(alias.split()) > 1}
    | {"Bucs"}
)

# Capitalised words that open a title-case run but are never a first name
# ("The Patriots", "With Jahmyr Gibbs", "Monday Night Football").
_LEADING_NON_NAMES = frozenset(
    {
        "The",
        "With",
        "Who",
        "Why",
        "How",
        "When",
        "After",
        "Before",
        "Is",
        "Will",
        "Report",
        "Source",
        "Sources",
        "Week",
        "Night",
        "New",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    }
)

# A Title-case word right after a clause break, read as that clause's
# subject when it is not a known non-person word (see ``_other_mentions``).
_CLAUSE_SUBJECT = re.compile(r"\s*([A-Z][a-z'\-]{1,20})\b")
_NOT_A_SUBJECT = frozenset(
    {
        "Week",
        "Sunday",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "January",
        "February",
        "September",
        "October",
        "November",
        "December",
        "The",
        "He",
        "His",
        "She",
        "They",
        "Their",
        "It",
        "This",
        "That",
        "Coach",
        "Head",
    }
)


def _is_sentence_end(text: str, i: int) -> bool:
    """Return True when ``text[i]`` ends a sentence.

    A period after a lone capital is an initial ("A.J. Brown", "T.J.
    Watt"), not a sentence end, so a player named with initials stays in
    the same sentence as the rest of the headline.

    Args:
        text: Full text.
        i: Index of the character to test.

    Returns:
        Whether the character is a sentence delimiter.
    """
    ch = text[i]
    if ch not in _SENTENCE_DELIMS:
        return False
    if ch == "." and i >= 1 and text[i - 1].isupper():
        return not (i == 1 or not text[i - 2].isalpha())
    return True


def _mask_asides(sentence: str, keep: int) -> str:
    """Blank out parenthetical asides, offsets preserved.

    When ``keep`` falls inside an aside, everything EXCEPT that aside is
    blanked instead, so a player named in a parenthetical only sees it.

    Args:
        sentence: One sentence.
        keep: Offset of the mention being scored.

    Returns:
        A same-length copy of ``sentence`` with spaces over masked text.
    """
    spans: List[Tuple[int, int]] = []
    stack: List[int] = []
    for i, ch in enumerate(sentence):
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            a = stack.pop()
            if not stack:
                spans.append((a, i + 1))
    for a, b in spans:
        if a <= keep < b:
            return (
                " " * a
                + " "
                + sentence[a + 1 : b - 1]
                + " "
                + " " * (len(sentence) - b)
            )
    chars = list(sentence)
    for a, b in spans:
        chars[a:b] = " " * (b - a)
    return "".join(chars)


def _anonymous_lead(lead: str) -> bool:
    """Return True when a clause lead-in names no one who could own a status.

    Capitalised words are allowed only when they are team names, status
    leads, non-name openers or position abbreviations ("The Seahawks
    ruled out right tackle", "Ruled out:"). Anything else may be an
    unrecognised subject, so the lead-in's trigger is left unattributed.

    Args:
        lead: Text from the clause start to its first name.

    Returns:
        Whether a trigger in ``lead`` may go to the following name.
    """
    for word in re.findall(r"[A-Z][A-Za-z'\-]*", lead):
        bare = _strip_possessive(word)
        if (
            bare in _TEAM_ALIASES
            or bare in _LEADING_NON_NAMES
            or bare in _STATUS_LEADS
            or bare in _NOT_A_SUBJECT
            or (bare.isupper() and len(bare) <= 4)
        ):
            continue
        return False
    return True


def _starts_status_phrase(text: str, pos: int) -> bool:
    """Return True when a status pattern matches starting at ``pos``.

    Args:
        text: Sentence text.
        pos: Offset of a capitalised word.

    Returns:
        Whether the word opens a status phrase ("Questionable for Week
        14", "Full participant", "Cleared to play").
    """
    return (
        any(
            regex.match(text, pos)
            for regex, _s, _c, events in _PATTERNS
            if any(events.get(f) for f in _STATUS_FLAGS)
        )
        or text[pos:].split(" ", 1)[0].rstrip(".,:;") in _STATUS_LEADS
    )


# Capitalised headline words that lead a status predicate rather than name
# a subject ("Brock Purdy: Now questionable", "Mike Evans: Listed as
# questionable", "Drew Lock: Lands on IR").
_STATUS_LEADS = frozenset(
    {
        "Now",
        "Listed",
        "Officially",
        "Deemed",
        "Ready",
        "Practices",
        "Practicing",
        "Cleared",
        "Upgraded",
        "Upgrades",
        "Downgraded",
        "Lands",
        "Placed",
        "Still",
        "Avoids",
        "Could",
        "Expected",
        "Out",
        "Ruled",
        "Questionable",
        "Doubtful",
        "Inactive",
        "Active",
        "Full",
        "Limited",
        "Returns",
        "Back",
    }
)


def _is_possessive(token: str) -> bool:
    """Return True for a possessive token ("Lions'", "Rams's", "Kelce's").

    Args:
        token: One whitespace-delimited word.

    Returns:
        Whether the token ends in a possessive apostrophe.
    """
    return token.endswith("'") or token.endswith("'s")


def _strip_possessive(name: str) -> str:
    """Drop a trailing possessive from a name ("Isiah Pacheco's" -> "Isiah Pacheco").

    Args:
        name: Candidate name.

    Returns:
        The name without a trailing ``'s`` or ``'``.
    """
    if name.endswith("'s"):
        return name[:-2]
    if name.endswith("'"):
        return name[:-1]
    return name


def _surname(name: str) -> str:
    """Return the last non-suffix token of a name ("Kenneth Walker III" -> "Walker").

    Args:
        name: Candidate name.

    Returns:
        The surname, or an empty string when none can be found.
    """
    tokens = [t.rstrip(".") for t in name.split()]
    while tokens and tokens[-1] in _NAME_SUFFIXES:
        tokens.pop()
    return tokens[-1] if len(tokens) > 1 else ""


# Set of draft-season event flag keys (Plan 72-01). Used by
# ``RuleExtractor.extract`` to decide whether a given best-match's
# events dict should be capped at ``_DRAFT_SEASON_CONFIDENCE``.
_DRAFT_SEASON_FLAGS = frozenset(
    {
        "is_drafted",
        "is_rumored_destination",
        "is_coaching_change",
        "is_trade_buzz",
        "is_holdout",
        "is_cap_cut",
        "is_rookie_buzz",
    }
)


# ---------------------------------------------------------------------------
# Extractor class
# ---------------------------------------------------------------------------


class RuleExtractor:
    """Rule-based extractor producing PlayerSignal objects from plain text.

    Uses regex patterns to detect injury statuses, roster moves, role
    changes, and general sentiment. Always available (no external
    dependency).

    The output format matches ``ClaudeExtractor.extract()`` exactly so
    the two can be used interchangeably in the pipeline.

    Example:
        >>> ext = RuleExtractor()
        >>> signals = ext.extract({"title": "Kelce ruled out", "body_text": "..."})
        >>> signals[0].is_ruled_out
        True
    """

    @property
    def is_available(self) -> bool:
        """Always returns True -- no external dependency required.

        Returns:
            True.
        """
        return True

    def extract(self, doc: Dict[str, Any]) -> List[PlayerSignal]:
        """Extract player sentiment signals from a Bronze document.

        Combines the document's ``title`` and ``body_text`` fields, scans
        for regex pattern matches, and returns one ``PlayerSignal`` per
        detected player-pattern combination.

        Args:
            doc: Bronze document dict with ``title`` and/or ``body_text``.

        Returns:
            List of ``PlayerSignal`` objects (may be empty).
        """
        title = doc.get("title", "") or ""
        body = doc.get("body_text", "") or ""
        combined = f"{title}\n\n{body}".strip()

        if not combined:
            return []

        # Find all candidate player names
        candidate_names = self._extract_names(combined)
        if not candidate_names:
            return []

        # Fast path: if nothing in the whole document matches any pattern,
        # no per-player window can match either.
        if not self._find_matches(combined):
            return []

        # For each player, pick the best (highest-priority) matching pattern
        # found within THAT player's own sentence(s) -- not the whole
        # document. Multi-player articles are the norm ("Mahomes is
        # questionable. Kelce has been ruled out.") and matching against
        # the whole document stamped one player's event onto every player
        # in the text.
        signals: List[PlayerSignal] = []
        seen_players: set = set()

        for name in candidate_names:
            if name in seen_players:
                continue
            seen_players.add(name)

            windows = self._player_windows(combined, name)
            # Status events (ruled out, questionable, ...) are matched only
            # in this player's own clause when a sentence names several
            # players: "Ewers will start after Lawrence was ruled out" must
            # not mark Ewers out. Other events keep sentence scope.
            status_scopes = self._status_scopes(combined, name, candidate_names)
            local_matches = self._find_matches_scoped(windows, status_scopes)
            if not local_matches:
                continue

            # Find the best match: first match wins (patterns are priority-ordered)
            best = local_matches[0]
            sentiment, category, events = best

            # Confidence cap (Plan 72-01): when the best-match's events
            # dict ONLY fires draft-season flags (and no legacy 12-flag
            # event), apply the lower ceiling so aggregators can
            # de-prioritise rule-only draft-season signals. If a legacy
            # flag is also set, the higher 0.7 ceiling stands so we do
            # not regress existing pattern confidence.
            event_keys = {k for k, v in events.items() if v}
            only_draft_season = bool(event_keys) and event_keys.issubset(
                _DRAFT_SEASON_FLAGS
            )
            confidence = (
                _DRAFT_SEASON_CONFIDENCE if only_draft_season else _RULE_CONFIDENCE
            )

            signal = PlayerSignal(
                player_name=name,
                sentiment=sentiment,
                confidence=confidence,
                category=category,
                # Injury events
                is_ruled_out=events.get("is_ruled_out", False),
                is_inactive=events.get("is_inactive", False),
                is_questionable=events.get("is_questionable", False),
                is_suspended=events.get("is_suspended", False),
                is_returning=events.get("is_returning", False),
                # Transaction events (Plan 61-02)
                is_traded=events.get("is_traded", False),
                is_released=events.get("is_released", False),
                is_signed=events.get("is_signed", False),
                is_activated=events.get("is_activated", False),
                # Usage events (Plan 61-02)
                is_usage_boost=events.get("is_usage_boost", False),
                is_usage_drop=events.get("is_usage_drop", False),
                # Weather events (Plan 61-02)
                is_weather_risk=events.get("is_weather_risk", False),
                # Draft-season events (Plan 72-01)
                is_drafted=events.get("is_drafted", False),
                is_rumored_destination=events.get("is_rumored_destination", False),
                is_coaching_change=events.get("is_coaching_change", False),
                is_trade_buzz=events.get("is_trade_buzz", False),
                is_holdout=events.get("is_holdout", False),
                is_cap_cut=events.get("is_cap_cut", False),
                is_rookie_buzz=events.get("is_rookie_buzz", False),
                raw_excerpt=combined[:500],
            )
            signals.append(signal)

        return signals

    def misattributed_status(self, doc: Dict[str, Any]) -> Dict[str, frozenset]:
        """Status flags sentence scope would give a player but clause scope denies.

        This is the signature of the multi-player attribution bug fixed in
        ``extract`` ("Ewers will start after Lawrence was ruled out" used
        to mark both out). Read-time consumers use it to suppress such
        flags on signals stored before the fix, without rewriting data.

        Args:
            doc: Bronze document dict with ``title`` and/or ``body_text``.

        Returns:
            Dict of candidate name -> frozenset of status flags whose
            trigger is in that player's sentence but not in their clause.
        """
        title = doc.get("title", "") or ""
        body = doc.get("body_text", "") or ""
        combined = f"{title}\n\n{body}".strip()
        names = self._extract_names(combined) if combined else []
        result: Dict[str, frozenset] = {}
        for name in names:
            windows = self._player_windows(combined, name)
            scopes = self._status_scopes(combined, name, names)
            denied: set = set()
            supported: set = set()
            for regex, _sent, _cat, events in _PATTERNS:
                flags = {f for f in _STATUS_FLAGS if events.get(f)}
                if not flags:
                    continue
                if any(regex.search(c) for c in scopes):
                    supported |= flags
                elif any(regex.search(w) for w in windows):
                    denied |= flags
            denied -= supported
            if denied:
                result[name] = frozenset(denied)
        return result

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _extract_names(self, text: str) -> List[str]:
        """Extract candidate player names from text.

        Args:
            text: Combined title + body text.

        A leading possessive or team token is skipped and matching resumes
        at the next word ("Lions' Jahmyr Gibbs" -> "Jahmyr Gibbs"), a
        trailing possessive is stripped ("Isiah Pacheco's" ->
        "Isiah Pacheco"), and team names / cities are dropped
        ("Jacksonville Jaguars").

        Args:
            text: Combined title + body text.

        Returns:
            Deduplicated list of name strings.
        """
        seen: set = set()
        result: List[str] = []
        pos = 0
        while True:
            m = _NAME_PATTERN.search(text, pos)
            if m is None:
                break
            name = m.group(1)
            first = name.split(" ", 1)[0]
            bare_first = _strip_possessive(first)
            prefix_like = (
                _is_possessive(first)
                or bare_first in _TEAM_ALIASES
                or bare_first in _LEADING_NON_NAMES
            )
            if prefix_like:
                next_word = m.start(1) + len(first) + 1
                if _NAME_PATTERN.match(text, next_word):
                    # A prefix of another name ("Rams' Myles Garrett",
                    # "Jaguars Trevor Lawrence", "With Jahmyr Gibbs"):
                    # retry from the next word.
                    pos = next_word
                    continue
                if bare_first not in _TEAM_ALIASES or _is_possessive(first):
                    # "The Patriots", "Kelce's Chiefs": not a name.
                    pos = m.end(1)
                    continue
                # A city that is also a first name ("Dallas Goedert"): keep.
            pos = m.end(1)
            name = _strip_possessive(name)
            if (
                name in _TEAM_ALIASES
                or name in _TEAM_ALIAS_PREFIXES
                or name.split()[-1] in _TEAM_NICKNAMES
            ):
                continue
            if name not in seen:
                seen.add(name)
                result.append(name)
        return result

    def _find_matches_scoped(
        self,
        windows: List[str],
        status_scopes: List[str],
    ) -> List[Tuple[float, str, Dict[str, bool]]]:
        """Find pattern matches with clause scope for status patterns.

        Same priority-ordered semantics as ``_find_matches_in_windows``,
        except a pattern that sets a player-status flag (``_STATUS_FLAGS``)
        only counts when it appears in one of ``status_scopes`` (the
        player's own clause(s)); every other pattern keeps sentence scope.

        Args:
            windows: Sentence-scoped text slices for one player's mentions.
            status_scopes: Clause-scoped slices where a status event may
                be attributed to this player (may be empty).

        Returns:
            List of (sentiment, category, events) tuples, in
            pattern-priority order.
        """
        matches: List[Tuple[float, str, Dict[str, bool]]] = []
        for regex, sentiment, category, events in _PATTERNS:
            is_status = any(events.get(f) for f in _STATUS_FLAGS)
            scope = status_scopes if is_status else windows
            if any(regex.search(chunk) for chunk in scope):
                matches.append((sentiment, category, events))
        return matches

    def _status_scopes(
        self, text: str, name: str, candidate_names: List[str]
    ) -> List[str]:
        """Return the text slices in which a status event belongs to ``name``.

        For every sentence mentioning ``name``: when no other player is
        mentioned in that sentence the whole sentence is returned (the
        pre-existing behaviour). Otherwise ``_own_scope`` applies the
        clause rule (see there).

        Other players are recognised by full name, by the bare surname of
        another candidate ("... after Lawrence was ruled out"), or as a
        capitalised word right after a connector ("starts after Lawrence").
        Team names are never other players.

        Args:
            text: Combined title + body text.
            name: The candidate player being scored.
            candidate_names: Every candidate name found in ``text``.

        Returns:
            List of text slices where this player's status may be read.
        """
        others = [n for n in candidate_names if n != name]
        scopes: List[str] = []
        for m in re.finditer(re.escape(name), text):
            left, right = self._sentence_bounds(text, m.start(), m.end())
            sentence = text[left:right]
            own = (m.start() - left, m.end() - left)
            mentions = self._other_mentions(sentence, own, name, others)
            if not mentions:
                scopes.append(sentence)
                continue
            scope = self._own_scope(sentence, own, mentions)
            if scope:
                scopes.append(scope)
        return scopes

    @staticmethod
    def _other_mentions(
        sentence: str,
        own: Tuple[int, int],
        name: str,
        others: List[str],
    ) -> List[Tuple[int, int]]:
        """Spans of other players' mentions inside ``sentence``.

        Args:
            sentence: One sentence of text.
            own: (start, end) of the scored player's mention in ``sentence``.
            name: The scored player's name (its surname is not "other").
            others: The other candidate names in the document.

        Returns:
            Sorted (start, end) spans of mentions of any other player.
        """
        own_surname = _surname(name)
        spans: List[Tuple[int, int]] = [own]
        found: List[Tuple[int, int]] = []

        def _add(s: int, e: int) -> None:
            if not any(s < oe and e > os_ for os_, oe in spans):
                spans.append((s, e))
                found.append((s, e))

        for other in sorted(others, key=len, reverse=True):
            for m in re.finditer(re.escape(other), sentence):
                _add(m.start(), m.end())
        for other in others:
            surname = _surname(other)
            if (
                not surname
                or surname == own_surname
                or surname in _TEAM_ALIASES
                or surname in _TEAM_NICKNAMES
            ):
                continue
            for m in re.finditer(r"\b" + re.escape(surname) + r"\b", sentence):
                _add(m.start(), m.end())
        # A capitalised word right after a connector ("... after Lawrence
        # was ruled out") is another subject even when that player was
        # never named in full. Only connector WORDS qualify: after a colon
        # or comma a capital usually opens a predicate ("Deebo Samuel:
        # Questionable for Week 14"), and a word that itself starts a
        # status phrase is never a subject.
        for brk in _CONNECTOR.finditer(sentence):
            m = _CLAUSE_SUBJECT.match(sentence, brk.end())
            if m is None:
                continue
            word = _strip_possessive(m.group(1))
            if (
                word in _NOT_A_SUBJECT
                or word in _TEAM_ALIASES
                or word in _LEADING_NON_NAMES
                or _starts_status_phrase(sentence, m.start(1))
            ):
                continue
            _add(m.start(1), m.end(1))
        return sorted(found)

    @staticmethod
    def _own_scope(
        sentence: str, own: Tuple[int, int], others: List[Tuple[int, int]]
    ) -> str:
        """Text in which a status trigger belongs to the scored mention.

        Rule, for a sentence naming several players:

        * A parenthetical is an aside: a mention outside it ignores the
          aside's text and names ("Trevor Lawrence (backup: Quinn Ewers)
          ruled out" -> Lawrence); a mention inside it sees only the aside.
        * The rest is split into clauses on ``_CLAUSE_BREAK``; a clause
          naming nobody joins the clause before it.
        * Within a clause, a trigger belongs to the nearest name BEFORE it,
          so the scope runs from this mention to the next name in the
          clause ("Mike Macdonald confirms Jadarian Price is out" -> Price).
          A trigger before every name in its clause belongs to no one.
        * A clause with nothing but list filler after its last name
          ("Riq Woolen," / "Malik Nabers and") is a list item: its last
          name shares the predicate of the next non-list clause.

        Args:
            sentence: One sentence naming several players.
            own: (start, end) of the scored player's mention.
            others: Spans of other players' mentions.

        Returns:
            The scope text (blank-padded where asides were masked), or an
            empty string when nothing can be attributed to this mention.
        """
        view = _mask_asides(sentence, own[0])
        mentions = sorted([own] + [sp for sp in others if not view[sp[0]].isspace()])
        cuts = [0] + [m.start() for m in _CLAUSE_BREAK.finditer(view)]
        cuts.append(len(view))

        clauses: List[List[Any]] = []  # [start, end, [mention spans]]
        pending: Optional[int] = None
        for a, b in zip(cuts, cuts[1:]):
            if a == b:
                continue
            inside = [sp for sp in mentions if a <= sp[0] < b]
            if not inside:
                if clauses:
                    clauses[-1][1] = b
                elif pending is None:
                    pending = a
                continue
            if pending is not None:
                a, pending = pending, None
            clauses.append([a, b, inside])

        def _is_list_item(clause: List[Any]) -> bool:
            tail = view[clause[2][-1][1] : clause[1]]
            return bool(_LIST_FILLER.match(tail))

        for i, (a, b, inside) in enumerate(clauses):
            if own not in inside:
                continue
            start = own[0]
            if inside[0] == own:
                # First name of its clause: a trigger before it in the
                # clause is its own ("The Seahawks ruled out Abraham
                # Lucas"), back through a list it closes ("... Lucas and
                # cornerback Nehemiah Pritchett"), when that lead-in names
                # no unknown subject.
                k = i
                while k > 0 and _is_list_item(clauses[k - 1]):
                    k -= 1
                lead = view[clauses[k][0] : clauses[k][2][0][0]]
                if _anonymous_lead(lead):
                    start = clauses[k][0]
            later = [sp for sp in inside if sp[0] > own[0]]
            if later:
                return view[start : later[0][0]]
            end = b
            j = i
            while j < len(clauses) and _is_list_item(clauses[j]):
                j += 1
                if j < len(clauses):
                    end = clauses[j][1]
            return view[start:end]
        return ""

    def _find_matches(self, text: str) -> List[Tuple[float, str, Dict[str, bool]]]:
        """Find all pattern matches in the text.

        Args:
            text: Combined title + body text.

        Returns:
            List of (sentiment, category, events) tuples for each match,
            in pattern-priority order.
        """
        matches: List[Tuple[float, str, Dict[str, bool]]] = []
        for regex, sentiment, category, events in _PATTERNS:
            if regex.search(text):
                matches.append((sentiment, category, events))
        return matches

    def _find_matches_in_windows(
        self, windows: List[str]
    ) -> List[Tuple[float, str, Dict[str, bool]]]:
        """Find pattern matches across a player's scoped text window(s).

        Same priority-ordered semantics as ``_find_matches``, except a
        pattern only counts if it appears in one of ``windows`` (the
        sentence(s) mentioning this specific player) rather than anywhere
        in the whole document. Checked per-window instead of on a joined
        string so a match can't be manufactured by two windows' text
        butting up against each other.

        Args:
            windows: Sentence-scoped text slices for one player's mentions.

        Returns:
            List of (sentiment, category, events) tuples, in
            pattern-priority order.
        """
        matches: List[Tuple[float, str, Dict[str, bool]]] = []
        for regex, sentiment, category, events in _PATTERNS:
            if any(regex.search(window) for window in windows):
                matches.append((sentiment, category, events))
        return matches

    def _player_windows(self, text: str, name: str) -> List[str]:
        """Return the sentence(s) mentioning ``name`` within ``text``.

        A player can be named more than once (title + body); every
        mention contributes its own sentence window so a pattern near
        any occurrence of the name is found.

        Args:
            text: Combined title + body text.
            name: A candidate player name as returned by ``_extract_names``.

        Returns:
            List of sentence-scoped text windows, one per mention.
        """
        return [
            self._sentence_window(text, m.start(), m.end())
            for m in re.finditer(re.escape(name), text)
        ]

    def _sentence_window(self, text: str, start: int, end: int) -> str:
        """Expand a [start, end) span out to its enclosing sentence.

        Grows left and right from the span until hitting a sentence
        delimiter (``.``, ``!``, ``?``, or newline), capped at
        ``_WINDOW_CEILING`` chars each direction.

        Args:
            text: Full text the span was found in.
            start: Start offset of the span (e.g. a name match).
            end: End offset of the span.

        Returns:
            The substring of ``text`` covering the enclosing sentence(s).
        """
        left, right = self._sentence_bounds(text, start, end)
        return text[left:right]

    @staticmethod
    def _sentence_bounds(text: str, start: int, end: int) -> Tuple[int, int]:
        """Offsets of the sentence enclosing a [start, end) span.

        See ``_sentence_window`` for the delimiter and ceiling rules.

        Args:
            text: Full text the span was found in.
            start: Start offset of the span.
            end: End offset of the span.

        Returns:
            (left, right) offsets such that ``text[left:right]`` is the
            enclosing sentence, delimiter included.
        """
        left_limit = max(0, start - _WINDOW_CEILING)
        right_limit = min(len(text), end + _WINDOW_CEILING)

        left = start
        while left > left_limit and not _is_sentence_end(text, left - 1):
            left -= 1

        right = end
        while right < right_limit and not _is_sentence_end(text, right):
            right += 1
        if right < len(text):
            right += 1  # include the delimiter itself for pattern context

        return left, right

    def extract_batch(
        self, docs: List[Dict[str, Any]]
    ) -> Dict[str, List[PlayerSignal]]:
        """Extract signals from a list of Bronze documents.

        Args:
            docs: List of Bronze JSON document dicts.

        Returns:
            Dict mapping ``external_id`` to list of ``PlayerSignal``.
        """
        results: Dict[str, List[PlayerSignal]] = {}
        for doc in docs:
            doc_id = str(doc.get("external_id", id(doc)))
            results[doc_id] = self.extract(doc)
        return results
