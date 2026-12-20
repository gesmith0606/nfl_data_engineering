"""
Tests for web.api.services.news_service.

All tests use temporary directories and in-memory data so they run without
real sentiment pipeline output on disk.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

import pandas as pd
import pytest

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ---------------------------------------------------------------------------
# Helpers — build fixture data
# ---------------------------------------------------------------------------


def _make_silver_record(
    player_id: str = "00-0023459",
    player_name: str = "Patrick Mahomes",
    source: str = "rss_espn",
    title: str = "Mahomes limited in practice",
    sentiment_score: float = -0.3,
    published_at: str = "2026-04-07T09:00:00+00:00",
    is_questionable: bool = True,
    is_ruled_out: bool = False,
) -> Dict[str, Any]:
    return {
        "player_id": player_id,
        "player_name": player_name,
        "source": source,
        "title": title,
        "sentiment_score": sentiment_score,
        "sentiment_confidence": 0.8,
        "published_at": published_at,
        "category": "injury",
        "external_id": f"doc-{player_id[:4]}",
        "events": {
            "is_ruled_out": is_ruled_out,
            "is_inactive": False,
            "is_questionable": is_questionable,
            "is_suspended": False,
            "is_returning": False,
        },
    }


def _make_gold_sentiment_df(
    player_id: str = "00-0023459",
    player_name: str = "Patrick Mahomes",
    sentiment_multiplier: float = 0.92,
    is_ruled_out: bool = False,
    is_questionable: bool = True,
    doc_count: int = 3,
) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "player_id": player_id,
                "player_name": player_name,
                "season": 2026,
                "week": 1,
                "sentiment_multiplier": sentiment_multiplier,
                "sentiment_score_avg": -0.25,
                "doc_count": doc_count,
                "is_ruled_out": is_ruled_out,
                "is_inactive": False,
                "is_questionable": is_questionable,
                "is_suspended": False,
                "is_returning": False,
                "latest_signal_at": "2026-04-07T09:00:00+00:00",
                "signal_staleness_hours": 2.5,
            }
        ]
    )


# ---------------------------------------------------------------------------
# Fixtures — write temp files
# ---------------------------------------------------------------------------


@pytest.fixture()
def tmp_data_root(tmp_path: Path) -> Path:
    """Return a temporary directory tree mimicking data/silver/sentiment/."""
    return tmp_path


def _write_silver_file(
    root: Path,
    season: int,
    week: int,
    records: List[Dict[str, Any]],
) -> Path:
    week_dir = (
        root
        / "silver"
        / "sentiment"
        / "signals"
        / f"season={season}"
        / f"week={week:02d}"
    )
    week_dir.mkdir(parents=True, exist_ok=True)
    path = week_dir / "signals_20260407_120000.json"
    path.write_text(json.dumps({"records": records}), encoding="utf-8")
    return path


def _write_gold_file(root: Path, season: int, week: int, df: pd.DataFrame) -> Path:
    week_dir = root / "gold" / "sentiment" / f"season={season}" / f"week={week:02d}"
    week_dir.mkdir(parents=True, exist_ok=True)
    path = week_dir / "sentiment_multipliers_20260407_120000.parquet"
    df.to_parquet(path, index=False)
    return path


# ---------------------------------------------------------------------------
# Tests — get_player_news
# ---------------------------------------------------------------------------


class TestGetPlayerNews:
    def test_returns_empty_when_no_silver_files(self, tmp_data_root: Path) -> None:
        """Should return [] gracefully when no Silver data exists."""
        from web.api.services import news_service

        with (
            patch.object(
                news_service,
                "_SILVER_SIGNALS_DIR",
                tmp_data_root / "silver" / "sentiment" / "signals",
            ),
            patch.object(
                news_service,
                "_BRONZE_SENTIMENT_DIR",
                tmp_data_root / "bronze" / "sentiment",
            ),
        ):
            items = news_service.get_player_news("00-0023459", season=2026, week=1)

        assert items == []

    def test_returns_items_for_matching_player(self, tmp_data_root: Path) -> None:
        """Should return news items for the requested player_id."""
        from web.api.services import news_service

        records = [
            _make_silver_record(player_id="00-0023459"),
            _make_silver_record(player_id="00-0031408", player_name="Travis Kelce"),
        ]
        _write_silver_file(tmp_data_root, 2026, 1, records)

        with (
            patch.object(
                news_service,
                "_SILVER_SIGNALS_DIR",
                tmp_data_root / "silver" / "sentiment" / "signals",
            ),
            patch.object(
                news_service,
                "_BRONZE_SENTIMENT_DIR",
                tmp_data_root / "bronze" / "sentiment",
            ),
        ):
            items = news_service.get_player_news("00-0023459", season=2026, week=1)

        assert len(items) == 1
        assert items[0]["player_id"] == "00-0023459"
        assert items[0]["source"] == "rss_espn"
        assert items[0]["title"] == "Mahomes limited in practice"

    def test_respects_limit(self, tmp_data_root: Path) -> None:
        """Should not return more items than the limit parameter."""
        from web.api.services import news_service

        records = [
            _make_silver_record(player_id="00-0023459", title=f"Article {i}")
            for i in range(10)
        ]
        _write_silver_file(tmp_data_root, 2026, 1, records)

        with (
            patch.object(
                news_service,
                "_SILVER_SIGNALS_DIR",
                tmp_data_root / "silver" / "sentiment" / "signals",
            ),
            patch.object(
                news_service,
                "_BRONZE_SENTIMENT_DIR",
                tmp_data_root / "bronze" / "sentiment",
            ),
        ):
            items = news_service.get_player_news(
                "00-0023459", season=2026, week=1, limit=3
            )

        assert len(items) == 3

    def test_event_flags_mapped_correctly(self, tmp_data_root: Path) -> None:
        """Event flags from Silver records should appear in returned items."""
        from web.api.services import news_service

        record = _make_silver_record(
            player_id="00-0023459",
            is_questionable=True,
            is_ruled_out=False,
        )
        _write_silver_file(tmp_data_root, 2026, 1, [record])

        with (
            patch.object(
                news_service,
                "_SILVER_SIGNALS_DIR",
                tmp_data_root / "silver" / "sentiment" / "signals",
            ),
            patch.object(
                news_service,
                "_BRONZE_SENTIMENT_DIR",
                tmp_data_root / "bronze" / "sentiment",
            ),
        ):
            items = news_service.get_player_news("00-0023459", season=2026, week=1)

        assert len(items) == 1
        item = items[0]
        assert item["is_questionable"] is True
        assert item["is_ruled_out"] is False
        assert item["is_inactive"] is False

    def test_returns_empty_for_unknown_player(self, tmp_data_root: Path) -> None:
        """Should return [] when the player has no signals, not raise."""
        from web.api.services import news_service

        records = [_make_silver_record(player_id="00-0023459")]
        _write_silver_file(tmp_data_root, 2026, 1, records)

        with (
            patch.object(
                news_service,
                "_SILVER_SIGNALS_DIR",
                tmp_data_root / "silver" / "sentiment" / "signals",
            ),
            patch.object(
                news_service,
                "_BRONZE_SENTIMENT_DIR",
                tmp_data_root / "bronze" / "sentiment",
            ),
        ):
            items = news_service.get_player_news("UNKNOWN-PLAYER", season=2026, week=1)

        assert items == []

    def test_handles_malformed_json_file(self, tmp_data_root: Path) -> None:
        """Should skip malformed JSON files and return empty list."""
        from web.api.services import news_service

        signals_dir = (
            tmp_data_root
            / "silver"
            / "sentiment"
            / "signals"
            / "season=2026"
            / "week=01"
        )
        signals_dir.mkdir(parents=True, exist_ok=True)
        (signals_dir / "bad.json").write_text("NOT JSON {{{", encoding="utf-8")

        with (
            patch.object(
                news_service,
                "_SILVER_SIGNALS_DIR",
                tmp_data_root / "silver" / "sentiment" / "signals",
            ),
            patch.object(
                news_service,
                "_BRONZE_SENTIMENT_DIR",
                tmp_data_root / "bronze" / "sentiment",
            ),
        ):
            items = news_service.get_player_news("00-0023459", season=2026, week=1)

        assert items == []


# ---------------------------------------------------------------------------
# Tests — get_active_alerts
# ---------------------------------------------------------------------------


class TestGetActiveAlerts:
    def test_returns_empty_when_no_gold_data(self, tmp_data_root: Path) -> None:
        """Should return [] when Gold sentiment directory does not exist."""
        from web.api.services import news_service

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            alerts = news_service.get_active_alerts(season=2026, week=1)

        assert alerts == []

    def test_ruled_out_player_triggers_alert(self, tmp_data_root: Path) -> None:
        """A player flagged is_ruled_out should appear as a ruled_out alert."""
        from web.api.services import news_service

        df = _make_gold_sentiment_df(
            player_id="00-0023459",
            is_ruled_out=True,
            is_questionable=False,
            sentiment_multiplier=0.0,
        )
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            alerts = news_service.get_active_alerts(season=2026, week=1)

        assert len(alerts) == 1
        assert alerts[0]["alert_type"] == "ruled_out"
        assert alerts[0]["player_id"] == "00-0023459"

    def test_questionable_player_triggers_alert(self, tmp_data_root: Path) -> None:
        """A player flagged is_questionable should appear as a questionable alert."""
        from web.api.services import news_service

        df = _make_gold_sentiment_df(
            is_ruled_out=False,
            is_questionable=True,
            sentiment_multiplier=0.92,
        )
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            alerts = news_service.get_active_alerts(season=2026, week=1)

        assert len(alerts) == 1
        assert alerts[0]["alert_type"] == "questionable"

    def test_major_negative_sentiment_triggers_alert(self, tmp_data_root: Path) -> None:
        """A player with multiplier <= 0.85 triggers a major_negative alert."""
        from web.api.services import news_service

        df = _make_gold_sentiment_df(
            is_questionable=False,
            sentiment_multiplier=0.75,
        )
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            alerts = news_service.get_active_alerts(season=2026, week=1)

        assert len(alerts) == 1
        assert alerts[0]["alert_type"] == "major_negative"

    def test_neutral_player_produces_no_alert(self, tmp_data_root: Path) -> None:
        """A player with no flags and neutral multiplier should produce no alert."""
        from web.api.services import news_service

        df = _make_gold_sentiment_df(
            is_ruled_out=False,
            is_questionable=False,
            sentiment_multiplier=1.0,
        )
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            alerts = news_service.get_active_alerts(season=2026, week=1)

        assert alerts == []

    def test_ruled_out_sorted_before_questionable(self, tmp_data_root: Path) -> None:
        """ruled_out alerts should appear before questionable alerts."""
        from web.api.services import news_service

        df = pd.DataFrame(
            [
                {
                    "player_id": "00-QUES",
                    "player_name": "Questionable Player",
                    "season": 2026,
                    "week": 1,
                    "sentiment_multiplier": 0.92,
                    "sentiment_score_avg": -0.1,
                    "doc_count": 2,
                    "is_ruled_out": False,
                    "is_inactive": False,
                    "is_questionable": True,
                    "is_suspended": False,
                    "is_returning": False,
                    "latest_signal_at": "2026-04-07T09:00:00+00:00",
                    "signal_staleness_hours": 2.0,
                },
                {
                    "player_id": "00-OUT",
                    "player_name": "Ruled Out Player",
                    "season": 2026,
                    "week": 1,
                    "sentiment_multiplier": 0.0,
                    "sentiment_score_avg": -1.0,
                    "doc_count": 5,
                    "is_ruled_out": True,
                    "is_inactive": False,
                    "is_questionable": False,
                    "is_suspended": False,
                    "is_returning": False,
                    "latest_signal_at": "2026-04-07T09:00:00+00:00",
                    "signal_staleness_hours": 1.0,
                },
            ]
        )
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            alerts = news_service.get_active_alerts(season=2026, week=1)

        assert len(alerts) == 2
        assert alerts[0]["alert_type"] == "ruled_out"
        assert alerts[1]["alert_type"] == "questionable"


# ---------------------------------------------------------------------------
# Tests — get_player_sentiment
# ---------------------------------------------------------------------------


class TestGetPlayerSentiment:
    def test_returns_none_when_no_gold_data(self, tmp_data_root: Path) -> None:
        """Should return None when no Gold sentiment Parquet exists."""
        from web.api.services import news_service

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            result = news_service.get_player_sentiment(
                "00-0023459", season=2026, week=1
            )

        assert result is None

    def test_returns_sentiment_for_known_player(self, tmp_data_root: Path) -> None:
        """Should return a populated dict for a player present in Gold data."""
        from web.api.services import news_service

        df = _make_gold_sentiment_df(
            player_id="00-0023459",
            player_name="Patrick Mahomes",
            sentiment_multiplier=0.92,
            is_questionable=True,
            doc_count=3,
        )
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            result = news_service.get_player_sentiment(
                "00-0023459", season=2026, week=1
            )

        assert result is not None
        assert result["player_id"] == "00-0023459"
        assert result["player_name"] == "Patrick Mahomes"
        assert result["sentiment_multiplier"] == pytest.approx(0.92)
        assert result["doc_count"] == 3
        assert result["is_questionable"] is True
        assert result["season"] == 2026
        assert result["week"] == 1

    def test_returns_none_for_unknown_player(self, tmp_data_root: Path) -> None:
        """Should return None when player_id is not found in Gold data."""
        from web.api.services import news_service

        df = _make_gold_sentiment_df(player_id="00-0023459")
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            result = news_service.get_player_sentiment("UNKNOWN", season=2026, week=1)

        assert result is None

    def test_handles_nan_scores_gracefully(self, tmp_data_root: Path) -> None:
        """NaN in sentiment_score_avg should be returned as None, not crash."""
        from web.api.services import news_service

        df = _make_gold_sentiment_df(player_id="00-0023459")
        df["sentiment_score_avg"] = float("nan")
        _write_gold_file(tmp_data_root, 2026, 1, df)

        with patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ):
            result = news_service.get_player_sentiment(
                "00-0023459", season=2026, week=1
            )

        assert result is not None
        assert result["sentiment_score_avg"] is None


# ---------------------------------------------------------------------------
# Tests — event attribution in the feed / alerts (GIQ review P0-2)
# ---------------------------------------------------------------------------

_LAWRENCE = "00-0036971"
_EWERS = "00-0040234"
_WADDLE = "00-0037262"
_SEWELL = "00-0036916"
_EWERS_TITLE = (
    "Who is Quinn Ewers? Jaguars QB starting Week 15 after Trevor Lawrence concussion"
)
_EWERS_BODY = (
    "Quinn Ewers will be the Jacksonville Jaguars' Week 15 starting quarterback "
    "after Trevor Lawrence was ruled out due to a concussion. Get to know Ewers."
)


def _rule_signal(
    doc_id: str,
    player_name: str,
    player_id: Any,
    raw_excerpt: str,
    **flags: bool,
) -> Dict[str, Any]:
    """A Silver record shaped like the rule extractor's (week-15 2026 files)."""
    events = {
        "is_ruled_out": False,
        "is_inactive": False,
        "is_questionable": False,
        "is_suspended": False,
        "is_returning": False,
    }
    events.update(flags)
    return {
        "signal_id": f"{doc_id}-{player_name}",
        "doc_id": doc_id,
        "source": "rss",
        "season": 2026,
        "week": 15,
        "player_name": player_name,
        "player_id": player_id,
        "sentiment_score": -0.9 if flags.get("is_ruled_out") else 0.4,
        "sentiment_confidence": 0.7,
        "category": "injury",
        "events": events,
        "published_at": "2026-12-20T11:03:44+00:00",
        "model_version": "RuleExtractor",
        "extractor": "rule",
        "raw_excerpt": raw_excerpt[:500],
    }


def _write_rosters(root: Path, live: bool = True) -> None:
    """Season roster partition (stale: April, Ewers on MIA) + live file.

    Mirrors the committed data: ``rosters/season=2026`` is from April 2026
    and still has Ewers on MIA; the daily Sleeper ``rosters_live`` file has
    him on JAX.
    """
    players = root / "bronze" / "players"
    season_dir = players / "rosters" / "season=2026"
    season_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "player_id": _LAWRENCE,
                "player_name": "Trevor Lawrence",
                "team": "JAX",
                "position": "QB",
            },
            {
                "player_id": _EWERS,
                "player_name": "Quinn Ewers",
                "team": "MIA",
                "position": "QB",
            },
            {
                "player_id": _WADDLE,
                "player_name": "Jaylen Waddle",
                "team": "MIA",
                "position": "WR",
            },
            {
                "player_id": _SEWELL,
                "player_name": "Penei Sewell",
                "team": "DET",
                "position": "OT",
            },
        ]
    ).to_parquet(season_dir / "rosters_20260430_174712.parquet", index=False)
    if live:
        live_dir = players / "rosters_live" / "season=2026"
        live_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(
            [
                {"name_key": "trevor lawrence", "team": "JAX", "status": "Active"},
                {"name_key": "quinn ewers", "team": "JAX", "status": "Active"},
            ]
        ).to_parquet(live_dir / "sleeper_rosters_20261220_121306.parquet", index=False)


def _write_bronze_rss(root: Path, items: List[Dict[str, Any]]) -> None:
    season_dir = root / "bronze" / "sentiment" / "rss" / "season=2026"
    season_dir.mkdir(parents=True, exist_ok=True)
    (season_dir / "rss_test_20261220_121251.json").write_text(
        json.dumps({"items": items}), encoding="utf-8"
    )


@pytest.fixture()
def attribution_data(tmp_data_root: Path):
    """Stale (pre-fix) week-15 signals for the two-QB article + a correction.

    Stored exactly as the old extractor wrote them: Ewers, Lawrence AND a
    "Jacksonville Jaguars" pseudo-player all ``is_ruled_out``; the injury
    report article carries only unresolved possessive fragments.
    """
    from web.api.services import news_service

    excerpt = f"{_EWERS_TITLE}\n\n{_EWERS_BODY}"
    report_title = (
        "NFL Week 15 injury report: Lions' Jahmyr Gibbs back in action, "
        "Rams' Myles Garrett questionable"
    )
    correction = "Trevor Lawrence cleared, will start Week 16"
    records = [
        _rule_signal("doc-ewers", "Quinn Ewers", _EWERS, excerpt, is_ruled_out=True),
        _rule_signal(
            "doc-ewers", "Trevor Lawrence", _LAWRENCE, excerpt, is_ruled_out=True
        ),
        _rule_signal(
            "doc-ewers", "Jacksonville Jaguars", None, excerpt, is_ruled_out=True
        ),
        _rule_signal(
            "doc-report", "Lions' Jahmyr", None, report_title, is_questionable=True
        ),
        _rule_signal(
            "doc-report", "Rams' Myles", None, report_title, is_questionable=True
        ),
        _rule_signal(
            "doc-fix", "Trevor Lawrence", _LAWRENCE, correction, is_returning=True
        ),
    ]
    _write_silver_file(tmp_data_root, 2026, 15, records)
    _write_rosters(tmp_data_root)
    _write_bronze_rss(
        tmp_data_root,
        [
            {
                "external_id": "doc-ewers",
                "title": _EWERS_TITLE,
                "body_text": _EWERS_BODY,
                "url": "https://example.com/ewers",
                "source": "rss_yahoo_nfl",
                "published_at": "2026-12-20T11:03:44+00:00",
                "resolved_player_ids": [_EWERS, _LAWRENCE],
                # The article's team hint is the OPPONENT, as seen live.
                "team_hint": "HOU",
            },
            {
                "external_id": "doc-report",
                "title": report_title,
                "body_text": "",
                "url": "https://example.com/report",
                "source": "rss_cbs_nfl",
                "published_at": "2026-12-19T05:29:27+00:00",
                "resolved_player_ids": [],
                "team_hint": "DET",
            },
            {
                "external_id": "doc-fix",
                "title": correction,
                "body_text": "",
                "url": "https://example.com/fix",
                "source": "rss_espn",
                "published_at": "2026-12-21T09:00:00+00:00",
                "resolved_player_ids": [_LAWRENCE],
                "team_hint": "HOU",
            },
        ],
    )
    patches = [
        patch.object(
            news_service,
            "_SILVER_SIGNALS_DIR",
            tmp_data_root / "silver" / "sentiment" / "signals",
        ),
        patch.object(
            news_service,
            "_SILVER_ENRICHED_DIR",
            tmp_data_root / "silver" / "sentiment" / "signals_enriched",
        ),
        patch.object(
            news_service,
            "_BRONZE_SENTIMENT_DIR",
            tmp_data_root / "bronze" / "sentiment",
        ),
        patch.object(
            news_service, "_GOLD_SENTIMENT_DIR", tmp_data_root / "gold" / "sentiment"
        ),
    ]
    for p in patches:
        p.start()
    yield tmp_data_root
    for p in patches:
        p.stop()


def _feed_by_doc(**kwargs: Any) -> Dict[str, Dict[str, Any]]:
    from web.api.services import news_service

    items = news_service.get_news_feed(
        season=2026,
        week=15,
        source=None,
        team=None,
        player_id=kwargs.get("player_id"),
    )
    return {i["doc_id"]: i for i in items}


class TestEventAttribution:
    def test_two_signal_article_shows_the_named_players_own_flag(
        self, attribution_data: Path
    ) -> None:
        item = _feed_by_doc()["doc-ewers"]
        assert item["player_name"] == "Trevor Lawrence"
        assert item["player_id"] == _LAWRENCE
        assert item["is_ruled_out"] is True
        assert "Ruled Out" in item["event_flags"]

    def test_stale_cross_attributed_flag_is_not_shown(
        self, attribution_data: Path
    ) -> None:
        item = _feed_by_doc(player_id=_EWERS)["doc-ewers"]
        assert item["player_name"] == "Quinn Ewers"
        assert item["is_ruled_out"] is False
        assert "Ruled Out" not in item["event_flags"]

    def test_unresolved_name_shows_no_status_badge(
        self, attribution_data: Path
    ) -> None:
        item = _feed_by_doc()["doc-report"]
        assert item["player_name"] not in ("Lions' Jahmyr", "Rams' Myles")
        assert item["is_questionable"] is False
        assert "Questionable" not in item["event_flags"]
        assert item["source"] == "rss_cbs_nfl"
        assert item["published_at"] == "2026-12-19T05:29:27+00:00"

    def test_unresolved_signal_alone_never_carries_status(self) -> None:
        from web.api.services import news_service

        rec = _rule_signal("d", "Lions' Jahmyr", None, "x", is_questionable=True)
        item = news_service._build_news_item_from_silver(rec)
        assert item["is_questionable"] is False
        assert item["event_flags"] == []
        assert item["team"] is None

    def test_team_is_the_players_team_not_the_opponent(
        self, attribution_data: Path
    ) -> None:
        feed = _feed_by_doc()
        assert feed["doc-ewers"]["team"] == "JAX"
        assert feed["doc-fix"]["team"] == "JAX"

    def test_correction_article_carries_returning_not_old_flag(
        self, attribution_data: Path
    ) -> None:
        item = _feed_by_doc()["doc-fix"]
        assert item["player_id"] == _LAWRENCE
        assert item["is_returning"] is True
        assert item["is_ruled_out"] is False
        assert "Ruled Out" not in item["event_flags"]

    def test_alerts_drop_gold_status_no_silver_signal_supports(
        self, attribution_data: Path
    ) -> None:
        from web.api.services import news_service

        gold = pd.concat(
            [
                _make_gold_sentiment_df(
                    player_id=_EWERS,
                    player_name="Quinn Ewers",
                    sentiment_multiplier=0.0,
                    is_ruled_out=True,
                    is_questionable=False,
                ),
                _make_gold_sentiment_df(
                    player_id=_LAWRENCE,
                    player_name="Trevor Lawrence",
                    sentiment_multiplier=0.0,
                    is_ruled_out=True,
                    is_questionable=False,
                ),
            ],
            ignore_index=True,
        )
        _write_gold_file(attribution_data, 2026, 15, gold)
        alerts = {a["player_name"]: a for a in news_service.get_active_alerts(2026, 15)}
        assert alerts["Trevor Lawrence"]["alert_type"] == "ruled_out"
        # Ewers' only ruled-out came from Lawrence's clause; the zeroed
        # multiplier is an artifact of that flag, so no alert at all.
        assert "Quinn Ewers" not in alerts


_WADDLE_TITLE = "Jaylen Waddle questionable, could see limited snaps vs. Jets"


class TestAttributionAcrossSurfaces:
    """Codex review of fix/news-injury-attribution: findings 6-11."""

    def _fresh_ewers_article(self, root: Path) -> None:
        """What the CURRENT extractor writes for the two-QB article: only a
        Lawrence signal, while Bronze resolves both quarterbacks."""
        excerpt = f"{_EWERS_TITLE}\n\n{_EWERS_BODY}"
        _write_silver_file(
            root,
            2026,
            15,
            [
                _rule_signal(
                    "doc-ewers",
                    "Trevor Lawrence",
                    _LAWRENCE,
                    excerpt,
                    is_ruled_out=True,
                )
            ],
        )

    def test_requested_player_without_signal_keeps_an_unflagged_item(
        self, attribution_data: Path
    ) -> None:
        from web.api.services import news_service

        self._fresh_ewers_article(attribution_data)
        item = _feed_by_doc(player_id=_EWERS)["doc-ewers"]
        assert item["player_id"] == _EWERS
        assert item["player_name"] == "Quinn Ewers"
        assert item["event_flags"] == []
        assert item["sentiment"] is None
        news = news_service.get_player_news(_EWERS, season=2026, week=15)
        assert [n["doc_id"] for n in news] == ["doc-ewers"]
        assert news[0]["is_ruled_out"] is False

    def test_requested_player_signals_are_ranked_not_first_found(
        self, attribution_data: Path
    ) -> None:
        _write_silver_file(
            attribution_data,
            2026,
            15,
            [
                _rule_signal("doc-waddle", "Jaylen Waddle", _WADDLE, _WADDLE_TITLE),
                _rule_signal(
                    "doc-waddle",
                    "Jaylen Waddle",
                    _WADDLE,
                    _WADDLE_TITLE,
                    is_questionable=True,
                ),
            ],
        )
        _write_bronze_rss(
            attribution_data,
            [
                {
                    "external_id": "doc-waddle",
                    "title": _WADDLE_TITLE,
                    "body_text": "",
                    "source": "rss_espn",
                    "published_at": "2026-12-19T10:00:00+00:00",
                    "resolved_player_ids": [_WADDLE],
                }
            ],
        )
        general = _feed_by_doc()["doc-waddle"]
        filtered = _feed_by_doc(player_id=_WADDLE)["doc-waddle"]
        assert general["event_flags"] == filtered["event_flags"] == ["Questionable"]

    def test_team_uses_live_roster_over_stale_season_roster(
        self, attribution_data: Path
    ) -> None:
        item = _feed_by_doc(player_id=_EWERS)["doc-ewers"]
        assert item["team"] == "JAX"  # roster file says MIA (April), live JAX

    def test_stale_roster_without_live_coverage_shows_no_team(
        self, attribution_data: Path
    ) -> None:
        import shutil

        shutil.rmtree(attribution_data / "bronze" / "players" / "rosters_live")
        # Roster MIA vs the article's JAX hint: sources disagree -> no team.
        rec = {
            "external_id": "doc-x",
            "title": "Quinn Ewers to start",
            "team_hint": "JAX",
            "resolved_player_ids": [_EWERS],
        }
        from web.api.services import news_service

        roster = news_service._RosterLookup(2026)
        item = news_service._build_news_item_from_bronze(rec, None, roster)
        assert item["team"] is None
        # Live file present but missing a fantasy-position player -> no team.
        _write_rosters(attribution_data, live=True)
        roster = news_service._RosterLookup(2026)
        assert roster.team(_WADDLE, None) is None
        # Non-fantasy position: season roster when the article agrees.
        assert roster.team(_SEWELL, "DET") == "DET"
        assert roster.team(_SEWELL, "MIN") is None

    def test_sentiment_rankings_drop_rejected_status(
        self, attribution_data: Path
    ) -> None:
        from datetime import datetime, timezone

        from web.api.services import news_service

        records = news_service._load_silver_records(
            news_service._find_silver_files(2026, 15)
        )
        for rec in records:
            rec["_published_dt"] = datetime(2026, 12, 20, tzinfo=timezone.utc)
        with patch.object(
            news_service, "_load_recent_signal_records", return_value=records
        ):
            ranks = news_service.get_sentiment_rankings("day")
        fallers = {e["player_name"]: e for e in ranks["fallers"]}
        assert "Quinn Ewers" not in fallers
        assert "Ruled Out" in fallers["Trevor Lawrence"]["event_flags"]
        assert fallers["Trevor Lawrence"]["team"] == "JAX"

    def test_surviving_alert_drops_rejected_override_multiplier(
        self, attribution_data: Path
    ) -> None:
        from web.api.services import news_service

        excerpt = f"{_EWERS_TITLE}\n\n{_EWERS_BODY}"
        _write_silver_file(
            attribution_data,
            2026,
            15,
            [
                _rule_signal(
                    "doc-ewers", "Quinn Ewers", _EWERS, excerpt, is_ruled_out=True
                ),
                _rule_signal(
                    "doc-q",
                    "Quinn Ewers",
                    _EWERS,
                    "Quinn Ewers is questionable with an ankle injury.",
                    is_questionable=True,
                ),
            ],
        )
        _write_gold_file(
            attribution_data,
            2026,
            15,
            _make_gold_sentiment_df(
                player_id=_EWERS,
                player_name="Quinn Ewers",
                sentiment_multiplier=0.0,
                is_ruled_out=True,
                is_questionable=True,
            ),
        )
        alerts = {a["player_name"]: a for a in news_service.get_active_alerts(2026, 15)}
        assert alerts["Quinn Ewers"]["alert_type"] == "questionable"
        assert alerts["Quinn Ewers"]["sentiment_multiplier"] is None

    def test_roster_is_resolved_once_per_feed_request(
        self, attribution_data: Path
    ) -> None:
        from web.api.services import news_service

        real = news_service._RosterLookup
        with patch.object(news_service, "_RosterLookup", side_effect=real) as spy:
            _feed_by_doc()
        assert spy.call_count == 1
