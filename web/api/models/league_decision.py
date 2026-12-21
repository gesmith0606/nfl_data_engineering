"""Models for the shared, read-only league decision result.

My Week, the Waiver Targets tab and the Advisor answer from one result per
(league, roster snapshot, scoring, season, week, board timestamp). These
models carry that identity plus the provenance a reader needs to trust it:
the data source, the inputs that were missing and why any fallback ran.
Nothing here files a claim or sets a lineup.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class DecisionBasis(BaseModel):
    """Identity and provenance of one league decision result."""

    key: str = Field(
        ...,
        description=(
            "Stable id of the result: hash of league, roster snapshot, scoring, "
            "season, week and board file. Equal keys mean the same answer."
        ),
    )
    platform: str = Field("sleeper", description="League platform")
    league_id: str
    season: int
    week: Optional[int] = None
    scoring_format_label: str = ""
    scoring_hash: str = Field(..., description="Hash of the league scoring settings")
    roster_snapshot: str = Field(
        ..., description="Hash of every league roster (players + set lineups)"
    )
    source: str = Field(
        ...,
        description=(
            "'weekly_board' (GIQ weekly Gold board re-scored for the league) "
            "or 'none' (no weekly board — no weekly answer)"
        ),
    )
    decision_rule: str = Field(
        "",
        description="How the lineup/waiver answer is derived from the source",
    )
    board_file: Optional[str] = Field(
        None, description="Weekly board file the answer came from"
    )
    data_timestamp: Optional[str] = Field(
        None,
        description="Board publication time as written in its file name (ISO, no zone)",
    )
    missing_inputs: List[str] = Field(
        default_factory=list,
        description=(
            "Inputs the answer needed but did not have, e.g. 'weekly_board', "
            "'current_week', 'projection:<sleeper_id>'"
        ),
    )
    fallback_reason: Optional[str] = Field(
        None, description="Why a fallback ran, when one did"
    )


class PlatformCapability(BaseModel):
    """One feature of one platform as this site supports it today."""

    feature: str
    status: str = Field(
        ..., description="'supported', 'partial', 'unsupported' or 'unknown'"
    )
    detail: str = ""


class PlatformCapabilities(BaseModel):
    """What the site can read for a platform (it never writes)."""

    platform: str
    capabilities: List[PlatformCapability]


class BidGuidance(BaseModel):
    """FAAB bid guidance. ``available`` is False until a bid is calibrated."""

    available: bool = False
    amount: Optional[int] = None
    reason: str = ""


class PlayerVerdict(BaseModel):
    """'Would he start for me?' answered from the shared decision result."""

    query: str
    status: str = Field(
        ...,
        description=(
            "'starter', 'slot_unfilled' (in the optimal lineup only because "
            "no healthy player can fill every slot; he is on bye or "
            "Out/IR/PUP/NFI/Suspended/Doubtful — never a start "
            "recommendation), 'bench', 'free_agent', 'rostered_elsewhere', "
            "'not_found', 'ambiguous' or 'unavailable'"
        ),
    )
    player_name: Optional[str] = None
    sleeper_player_id: Optional[str] = None
    position: Optional[str] = None
    slot: Optional[str] = Field(
        None,
        description=(
            "Optimal slot when a starter or slot_unfilled; for a free agent, "
            "the slot he would take in the lineup re-solved with him added"
        ),
    )
    currently_started: Optional[bool] = Field(
        None, description="Whether the set Sleeper lineup starts him (own roster)"
    )
    projected_points: Optional[float] = None
    floor: Optional[float] = None
    ceiling: Optional[float] = None
    injury_status: Optional[str] = None
    is_bye_week: bool = False
    compared_to: Optional[str] = Field(
        None,
        description=(
            "Free agent who would start: the starter he displaces. Otherwise "
            "the weakest optimal starter at his position"
        ),
    )
    compared_points: Optional[float] = None
    explanation: str = ""
    candidates: List[str] = Field(
        default_factory=list, description="Matching names when ambiguous"
    )


class LeagueDecisionResponse(BaseModel):
    """GET /api/league/{league_id}/decision — the shared result for the Advisor."""

    league_id: str
    user_id: str
    basis: DecisionBasis
    available: bool
    message: Optional[str] = None
    player: Optional[PlayerVerdict] = None
    bid: BidGuidance
    capabilities: PlatformCapabilities
