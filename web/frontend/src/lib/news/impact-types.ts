/** Response of GET /api/news/player-impact/{id} (web/api/services/news_impact_service.py). */
export interface ProjectionPoint {
  points: number;
  /** UTC generation time of the projection board. */
  as_of: string;
}

export interface PlayerChange {
  player_id: string;
  player_name: string | null;
  team: string | null;
  position: string | null;
  before: ProjectionPoint | null;
  after: ProjectionPoint | null;
}

export interface PlayerImpact {
  player_id: string;
  season: number;
  week: number;
  scoring_format: string;
  event: string;
  event_at: string | null;
  impact_status: "estimated" | "not_estimated";
  reason: string | null;
  subject: PlayerChange;
  beneficiary: PlayerChange | null;
  beneficiary_basis: string | null;
}
