"""What a news event did to the projections -- only from real dated boards.

A Gold weekly board is written many times a week (file name carries the UTC
generation time). For one news item we compare the newest board generated
before the item was published with the newest board generated after it, for
the subject and, on events that open playing time, the likely beneficiary.

Nothing is estimated here: when two dated boards do not exist the response
says so (``impact_status="not_estimated"`` plus a reason) and carries no
numbers. The beneficiary is an inference (best-projected teammate at the same
position), labelled as such -- not a depth-chart fact.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import pandas as pd
from pydantic import BaseModel, Field

from ..config import GOLD_PROJECTIONS_DIR

# src/ is importable via the web.api package bootstrap (web/api/__init__.py).
from board_selection import filename_timestamp, scoring_board

logger = logging.getLogger(__name__)

#: Events after which a teammate at the same position gains playing time.
VACATING_EVENTS = frozenset({"ruled_out", "inactive", "suspended"})
VALID_EVENTS = VACATING_EVENTS | {"questionable", "returning", "other"}


class ProjectionPoint(BaseModel):
    points: float
    as_of: str = Field(..., description="UTC generation time of the board")


class PlayerChange(BaseModel):
    player_id: str
    player_name: Optional[str] = None
    team: Optional[str] = None
    position: Optional[str] = None
    before: Optional[ProjectionPoint] = None
    after: Optional[ProjectionPoint] = None


class PlayerImpact(BaseModel):
    player_id: str
    season: int
    week: int
    scoring_format: str
    event: str
    event_at: Optional[str] = None
    impact_status: Literal["estimated", "not_estimated"]
    reason: Optional[str] = Field(
        None, description="Why no before/after exists, when not_estimated"
    )
    subject: PlayerChange
    beneficiary: Optional[PlayerChange] = None
    beneficiary_basis: Optional[str] = None


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        ts = pd.Timestamp(value)
    except (ValueError, TypeError):
        return None
    if pd.isna(ts):
        return None
    ts = ts.to_pydatetime()
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _read_board(path: Optional[Path]) -> Optional[pd.DataFrame]:
    if path is None:
        return None
    try:
        df = pd.read_parquet(path)
    except Exception as exc:  # unreadable board == no board
        logger.warning("impact: cannot read %s: %s", path, exc)
        return None
    if "recent_team" in df.columns and "team" not in df.columns:
        df = df.rename(columns={"recent_team": "team"})
    df["player_id"] = df["player_id"].astype(str)
    return df


def _point(df: Optional[pd.DataFrame], path: Optional[Path], pid: str):
    if df is None or path is None:
        return None
    rows = df[df["player_id"] == pid]
    if rows.empty or pd.isna(rows.iloc[0].get("projected_points")):
        return None
    ts = filename_timestamp(path)
    if ts is None:
        return None
    return ProjectionPoint(
        points=round(float(rows.iloc[0]["projected_points"]), 1), as_of=ts.isoformat()
    )


def _identity(df: Optional[pd.DataFrame], pid: str) -> Dict[str, Any]:
    if df is None:
        return {}
    rows = df[df["player_id"] == pid]
    if rows.empty:
        return {}
    r = rows.iloc[0]
    return {k: (None if pd.isna(r.get(k)) else str(r.get(k))) for k in
            ("player_name", "team", "position")}


def _likely_beneficiary(df: pd.DataFrame, subject: Dict[str, Any], pid: str):
    team, pos = subject.get("team"), subject.get("position")
    if not team or not pos or "team" not in df.columns:
        return None
    pool = df[(df["team"] == team) & (df["position"] == pos) & (df["player_id"] != pid)]
    if "is_bye_week" in pool.columns:
        pool = pool[~pool["is_bye_week"].fillna(False).astype(bool)]
    if "injury_status" in pool.columns:
        pool = pool[~pool["injury_status"].isin(["Out", "IR", "PUP", "NFI"])]
    pool = pool.dropna(subset=["projected_points"])
    pool = pool[pool["projected_points"] > 0].sort_values(
        "projected_points", ascending=False
    )
    return None if pool.empty else str(pool.iloc[0]["player_id"])


def get_player_impact(
    player_id: str,
    season: int,
    week: int,
    scoring_format: str = "half_ppr",
    event: str = "other",
    event_at: Optional[str] = None,
    projections_dir: Optional[Path] = None,
) -> PlayerImpact:
    """Before/after projection for one news event, or an explicit "not estimated"."""
    base = (projections_dir or GOLD_PROJECTIONS_DIR) / f"season={season}" / f"week={week}"
    when = _parse_time(event_at)
    latest = scoring_board(base, scoring_format) if base.exists() else None
    latest_df = _read_board(latest)

    def result(status, reason, subject, beneficiary=None, basis=None):
        return PlayerImpact(
            player_id=player_id, season=season, week=week,
            scoring_format=scoring_format, event=event,
            event_at=when.isoformat() if when else None,
            impact_status=status, reason=reason, subject=subject,
            beneficiary=beneficiary, beneficiary_basis=basis,
        )

    ident = _identity(latest_df, player_id)
    subject = PlayerChange(player_id=player_id, **ident)
    if latest_df is None:
        return result("not_estimated", "No projection board for this week yet.", subject)
    if when is None:
        return result("not_estimated", "The story has no publish time to compare against.", subject)

    before_path = scoring_board(base, scoring_format, as_of=when)
    latest_ts = filename_timestamp(latest) if latest else None
    after_is_later = latest_ts is not None and latest_ts > when
    after_path = latest if after_is_later else None
    before_df = _read_board(before_path)
    after_df = latest_df if after_is_later else None

    subject.before = _point(before_df, before_path, player_id)
    subject.after = _point(after_df, after_path, player_id)

    beneficiary = basis = None
    if event in VACATING_EVENTS:
        ben_id = _likely_beneficiary(latest_df, ident, player_id)
        if ben_id:
            beneficiary = PlayerChange(player_id=ben_id, **_identity(latest_df, ben_id))
            beneficiary.before = _point(before_df, before_path, ben_id)
            beneficiary.after = _point(after_df, after_path, ben_id)
            basis = (
                "Best-projected teammate at the same position on our latest board. "
                "An inference, not a confirmed depth-chart role."
            )

    have_pair = lambda c: c is not None and c.before is not None and c.after is not None  # noqa: E731
    if have_pair(subject) or have_pair(beneficiary):
        return result("estimated", None, subject, beneficiary, basis)
    if before_path is None:
        reason = "No projection board existed before this story, so there is no baseline."
    elif not after_is_later:
        reason = "No projection board has been generated since this story."
    else:
        reason = "This player is missing from the boards either side of the story."
    return result("not_estimated", reason, subject, beneficiary, basis)
