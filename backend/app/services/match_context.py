from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Ball, Innings, Match, Player
from app.domain.cricket.scoring import Delivery, InningsScore
from app.services.match_format import DEMO_MATCH_ID, MAX_LEGAL_BALLS, MAX_WICKETS


BOWLER_CREDITED_WICKETS = frozenset(
    {"bowled", "caught", "hit_wicket", "lbw", "stumped"}
)
CITATION_KINDS = frozenset({"match", "innings", "player", "over", "ball"})


class MatchContextNotFoundError(LookupError):
    """Raised when the requested match does not exist."""


@dataclass(frozen=True)
class MatchSnapshot:
    match_id: str
    snapshot_seq: int
    data: dict[str, object]
    valid_refs: dict[str, frozenset[str]] = field(default_factory=dict)

    def validate_citations(
        self, raw_citations: object
    ) -> list[dict[str, str]]:
        """Keep only well-formed citations that exist in this snapshot."""
        if not isinstance(raw_citations, list):
            return []
        validated: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for item in raw_citations:
            if not isinstance(item, dict):
                continue
            kind = item.get("kind")
            ref = item.get("ref")
            if not isinstance(kind, str) or not isinstance(ref, str):
                continue
            normalized_kind = kind.strip().lower()
            normalized_ref = ref.strip()
            if normalized_kind not in CITATION_KINDS or not normalized_ref:
                continue
            allowed = self.valid_refs.get(normalized_kind, frozenset())
            if normalized_ref.lower() not in allowed:
                continue
            key = (normalized_kind, normalized_ref)
            if key in seen:
                continue
            seen.add(key)
            validated.append({"kind": normalized_kind, "ref": normalized_ref})
        return validated


def _format_overs(legal_balls: int) -> str:
    return f"{legal_balls // 6}.{legal_balls % 6}"


def _build_batter_entry(player: Player, innings_number: int) -> dict[str, object]:
    return {
        "player_id": player.id,
        "name": player.name,
        "team": player.team_name,
        "innings_number": innings_number,
        "runs": 0,
        "balls_faced": 0,
        "fours": 0,
        "sixes": 0,
        "strike_rate": 0.0,
        "out": False,
        "dismissal_type": None,
        "dismissed_by_bowler": None,
    }


def _build_bowler_entry(player: Player, innings_number: int) -> dict[str, object]:
    return {
        "player_id": player.id,
        "name": player.name,
        "team": player.team_name,
        "innings_number": innings_number,
        "legal_balls": 0,
        "overs": "0.0",
        "runs_conceded": 0,
        "wickets": 0,
        "economy_rate": 0.0,
        "wides": 0,
        "no_balls": 0,
    }


def _compute_result(
    innings_summaries: list[dict[str, object]],
) -> str | None:
    if len(innings_summaries) < 2:
        return None
    first = innings_summaries[0]
    second = innings_summaries[1]
    first_score = int(first["score"])
    second_score = int(second["score"])
    second_wickets = int(second["wickets"])
    second_legal_balls = int(second["legal_balls"])
    target = first_score + 1

    if second_score >= target:
        remaining = MAX_WICKETS - second_wickets
        unit = "wicket" if remaining == 1 else "wickets"
        return f"{second['batting_team']} won by {remaining} {unit}"

    if second_wickets >= MAX_WICKETS or second_legal_balls >= MAX_LEGAL_BALLS:
        if first_score > second_score:
            margin = first_score - second_score
            unit = "run" if margin == 1 else "runs"
            return f"{first['batting_team']} won by {margin} {unit}"
        if first_score == second_score:
            return "Match tied"
    return None


def build_match_snapshot(
    session: Session,
    match_id: str,
    *,
    up_to_seq: int | None = None,
) -> MatchSnapshot:
    """Build a strictly grounded snapshot from persisted match data only.

    Explicitly reads only matches, innings, players, and balls. Fan chat
    messages and predictions are never included.
    """
    match = session.scalar(select(Match).where(Match.id == match_id))
    if match is None:
        raise MatchContextNotFoundError(f"match {match_id!r} does not exist")

    innings_rows = list(
        session.scalars(
            select(Innings)
            .where(Innings.match_id == match_id)
            .order_by(Innings.innings_number)
        )
    )
    player_rows = list(
        session.scalars(
            select(Player)
            .where(Player.match_id == match_id)
            .order_by(Player.id)
        )
    )
    players_by_id = {player.id: player for player in player_rows}

    ball_query = select(Ball).where(Ball.match_id == match_id)
    if up_to_seq is not None:
        ball_query = ball_query.where(Ball.seq <= up_to_seq)
    balls = list(session.scalars(ball_query.order_by(Ball.seq)))

    snapshot_seq = balls[-1].seq if balls else 0

    balls_by_innings: dict[int, list[Ball]] = {inn.id: [] for inn in innings_rows}
    for ball in balls:
        if ball.innings_id in balls_by_innings:
            balls_by_innings[ball.innings_id].append(ball)

    is_demo_match = match.id == DEMO_MATCH_ID
    if is_demo_match:
        eligible_innings = innings_rows
        if up_to_seq is not None:
            latest_ball_innings_id = balls[-1].innings_id if balls else None
            if latest_ball_innings_id is not None:
                latest_ball_innings = next(
                    (
                        inn
                        for inn in innings_rows
                        if inn.id == latest_ball_innings_id
                    ),
                    None,
                )
                if latest_ball_innings is not None:
                    eligible_innings = [
                        inn
                        for inn in innings_rows
                        if inn.innings_number <= latest_ball_innings.innings_number
                    ]
            else:
                eligible_innings = [
                    inn for inn in innings_rows if inn.innings_number == 1
                ]
        if eligible_innings:
            latest_innings_number = eligible_innings[-1].innings_number
            cycle_start = (
                latest_innings_number - 1
                if latest_innings_number % 2 == 0
                else latest_innings_number
            )
            scoped_innings_rows = [
                inn
                for inn in eligible_innings
                if cycle_start <= inn.innings_number <= latest_innings_number
            ]
        else:
            scoped_innings_rows = []
    else:
        scoped_innings_rows = innings_rows

    innings_summaries: list[dict[str, object]] = []
    batting_stats: list[dict[str, object]] = []
    bowling_stats: list[dict[str, object]] = []
    over_summaries: list[dict[str, object]] = []
    ball_events: list[dict[str, object]] = []
    wickets_log: list[dict[str, object]] = []

    valid_innings_refs: set[str] = set()
    valid_over_refs: set[str] = set()
    valid_ball_refs: set[str] = set()
    valid_player_refs: set[str] = set()

    for player in player_rows:
        valid_player_refs.add(player.name.lower())
        valid_player_refs.add(str(player.id))
        valid_player_refs.add(f"player:{player.id}")

    scores_by_innings_number: dict[int, int] = {}

    for inn in scoped_innings_rows:
        inn_balls = balls_by_innings.get(inn.id, [])
        if (
            not is_demo_match
            and up_to_seq is not None
            and inn.innings_number > 1
            and not inn_balls
        ):
            continue

        valid_innings_refs.add(f"innings:{inn.innings_number}")
        valid_innings_refs.add(str(inn.innings_number))

        score = InningsScore()
        extras_breakdown = {"wide": 0, "no_ball": 0, "bye": 0, "leg_bye": 0}
        batters: dict[int, dict[str, object]] = {}
        bowlers: dict[int, dict[str, object]] = {}
        overs: dict[int, dict[str, object]] = {}

        for ball in inn_balls:
            delivery = Delivery(
                batter_runs=ball.batter_runs,
                extra_runs=ball.extra_runs,
                extra_type=ball.extra_type,
                wicket=ball.wicket_type is not None,
                wicket_type=ball.wicket_type,
            )
            score.add_delivery(delivery)

            if ball.extra_type in extras_breakdown:
                extras_breakdown[ball.extra_type] += ball.extra_runs

            batter = players_by_id[ball.batter_id]
            bowler = players_by_id[ball.bowler_id]
            dismissed = (
                players_by_id[ball.dismissed_player_id]
                if ball.dismissed_player_id is not None
                else None
            )

            batter_stat = batters.setdefault(
                batter.id, _build_batter_entry(batter, inn.innings_number)
            )
            batter_stat["runs"] = int(batter_stat["runs"]) + ball.batter_runs
            if ball.extra_type != "wide":
                batter_stat["balls_faced"] = int(batter_stat["balls_faced"]) + 1
            if ball.batter_runs == 4:
                batter_stat["fours"] = int(batter_stat["fours"]) + 1
            elif ball.batter_runs == 6:
                batter_stat["sixes"] = int(batter_stat["sixes"]) + 1

            bowler_stat = bowlers.setdefault(
                bowler.id, _build_bowler_entry(bowler, inn.innings_number)
            )
            if ball.is_legal:
                bowler_stat["legal_balls"] = int(bowler_stat["legal_balls"]) + 1
            if ball.extra_type in ("wide", "no_ball"):
                bowler_stat["runs_conceded"] = (
                    int(bowler_stat["runs_conceded"])
                    + ball.batter_runs
                    + ball.extra_runs
                )
            else:
                bowler_stat["runs_conceded"] = (
                    int(bowler_stat["runs_conceded"]) + ball.batter_runs
                )
            if ball.extra_type == "wide":
                bowler_stat["wides"] = int(bowler_stat["wides"]) + ball.extra_runs
            elif ball.extra_type == "no_ball":
                bowler_stat["no_balls"] = int(bowler_stat["no_balls"]) + ball.extra_runs

            if dismissed is not None and ball.wicket_type is not None:
                dismissed_stat = batters.setdefault(
                    dismissed.id, _build_batter_entry(dismissed, inn.innings_number)
                )
                dismissed_stat["out"] = True
                dismissed_stat["dismissal_type"] = ball.wicket_type
                if ball.wicket_type in BOWLER_CREDITED_WICKETS:
                    dismissed_stat["dismissed_by_bowler"] = bowler.name
                    bowler_stat["wickets"] = int(bowler_stat["wickets"]) + 1

                wickets_log.append(
                    {
                        "seq": ball.seq,
                        "innings_number": inn.innings_number,
                        "over_number": ball.over_number,
                        "delivery_number": ball.delivery_number,
                        "dismissed_player": dismissed.name,
                        "wicket_type": ball.wicket_type,
                        "bowler": bowler.name,
                    }
                )

            over_stat = overs.setdefault(
                ball.over_number,
                {
                    "innings_number": inn.innings_number,
                    "over_number": ball.over_number,
                    "runs": 0,
                    "wickets": 0,
                    "legal_balls": 0,
                    "extras": 0,
                    "bowlers": [],
                },
            )
            over_stat["runs"] = int(over_stat["runs"]) + ball.total_runs
            over_stat["extras"] = int(over_stat["extras"]) + ball.extra_runs
            if ball.is_legal:
                over_stat["legal_balls"] = int(over_stat["legal_balls"]) + 1
            if ball.wicket_type is not None:
                over_stat["wickets"] = int(over_stat["wickets"]) + 1
            bowler_names = over_stat["bowlers"]
            if isinstance(bowler_names, list) and bowler.name not in bowler_names:
                bowler_names.append(bowler.name)

            valid_over_refs.add(
                f"innings:{inn.innings_number}:over:{ball.over_number}".lower()
            )
            valid_over_refs.add(f"over:{ball.over_number}")

            valid_ball_refs.add(f"seq:{ball.seq}")
            valid_ball_refs.add(f"ball:{ball.seq}")
            valid_ball_refs.add(str(ball.seq))
            valid_ball_refs.add(
                f"innings:{inn.innings_number}:{ball.over_number}.{ball.delivery_number}".lower()
            )

            ball_events.append(
                {
                    "seq": ball.seq,
                    "innings_number": inn.innings_number,
                    "over_number": ball.over_number,
                    "delivery_number": ball.delivery_number,
                    "batter": batter.name,
                    "bowler": bowler.name,
                    "batter_runs": ball.batter_runs,
                    "extra_runs": ball.extra_runs,
                    "extra_type": ball.extra_type,
                    "total_runs": ball.total_runs,
                    "is_legal": ball.is_legal,
                    "wicket_type": ball.wicket_type,
                    "dismissed_player": dismissed.name if dismissed else None,
                }
            )

        for entry in batters.values():
            faced = int(entry["balls_faced"])
            runs = int(entry["runs"])
            entry["strike_rate"] = round((runs * 100.0) / faced, 2) if faced else 0.0
            batting_stats.append(entry)

        for entry in bowlers.values():
            legal = int(entry["legal_balls"])
            conceded = int(entry["runs_conceded"])
            entry["overs"] = _format_overs(legal)
            entry["economy_rate"] = (
                round(conceded / (legal / 6.0), 2) if legal else 0.0
            )
            bowling_stats.append(entry)

        for over_num in sorted(overs):
            over_summaries.append(overs[over_num])

        is_chase_innings = (
            inn.innings_number % 2 == 0
            if is_demo_match
            else inn.innings_number == 2
        )
        previous_innings_score = (
            scores_by_innings_number.get(inn.innings_number - 1)
            if is_chase_innings
            else None
        )

        summary: dict[str, object] = {
            "innings_id": inn.id,
            "innings_number": inn.innings_number,
            "batting_team": inn.batting_team,
            "bowling_team": inn.bowling_team,
            "status": (
                inn.status
                if up_to_seq is None
                else (
                    "completed"
                    if score.wickets >= MAX_WICKETS
                    or score.legal_balls >= MAX_LEGAL_BALLS
                    or (
                        is_chase_innings
                        and previous_innings_score is not None
                        and score.total_runs >= previous_innings_score + 1
                    )
                    else "live"
                )
            ),
            "score": score.total_runs,
            "batter_runs": score.batter_runs,
            "extra_runs": score.extra_runs,
            "wickets": score.wickets,
            "legal_balls": score.legal_balls,
            "overs": score.overs,
            "run_rate": round(score.run_rate, 2),
            "extras_breakdown": extras_breakdown,
        }
        scores_by_innings_number[inn.innings_number] = score.total_runs
        if is_chase_innings and previous_innings_score is not None:
            target = previous_innings_score + 1
            runs_needed = max(0, target - score.total_runs)
            balls_remaining = max(0, MAX_LEGAL_BALLS - score.legal_balls)
            required_run_rate = (
                round(runs_needed / (balls_remaining / 6.0), 2)
                if runs_needed > 0 and balls_remaining > 0
                else None
            )
            summary["target"] = target
            summary["runs_needed"] = runs_needed
            summary["balls_remaining"] = balls_remaining
            summary["required_run_rate"] = required_run_rate

        innings_summaries.append(summary)

    result = None if is_demo_match else _compute_result(innings_summaries)
    effective_status = (
        "live"
        if is_demo_match
        else (
            match.status
            if up_to_seq is None
            else ("completed" if result is not None else "live")
        )
    )

    data: dict[str, object] = {
        "match": {
            "id": match.id,
            "name": match.name,
            "status": effective_status,
            "snapshot_seq": snapshot_seq,
            "result": result,
            "innings_overs_limit": MAX_LEGAL_BALLS // 6,
            "max_wickets": MAX_WICKETS,
        },
        "innings": innings_summaries,
        "players": [
            {
                "id": p.id,
                "name": p.name,
                "team": p.team_name,
                "role": p.role,
            }
            for p in player_rows
        ],
        "batting_stats": batting_stats,
        "bowling_stats": bowling_stats,
        "overs": over_summaries,
        "wickets": wickets_log,
        "balls": ball_events,
    }

    valid_refs = {
        "match": frozenset({match.id.lower()}),
        "innings": frozenset(valid_innings_refs),
        "player": frozenset(valid_player_refs),
        "over": frozenset(valid_over_refs),
        "ball": frozenset(valid_ball_refs),
    }

    return MatchSnapshot(
        match_id=match.id,
        snapshot_seq=snapshot_seq,
        data=data,
        valid_refs=valid_refs,
    )
