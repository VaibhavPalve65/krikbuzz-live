import pytest

from app.domain.cricket import (
    Delivery,
    DeliveryValidationError,
    InningsScore,
    validate_delivery,
)


DISMISSAL_TYPES = [
    "bowled",
    "caught",
    "hit_ball_twice",
    "hit_wicket",
    "lbw",
    "obstructing_field",
    "run_out",
    "stumped",
]


def test_ordinary_dot_ball() -> None:
    score = InningsScore()

    score.add_delivery(Delivery())

    assert score.total_runs == 0
    assert score.batter_runs == 0
    assert score.extra_runs == 0
    assert score.legal_balls == 1
    assert score.wickets == 0
    assert score.overs == "0.1"


@pytest.mark.parametrize("runs", [1, 2, 3, 4, 6])
def test_batter_runs(runs: int) -> None:
    score = InningsScore()

    score.add_delivery(Delivery(batter_runs=runs))

    assert score.total_runs == runs
    assert score.batter_runs == runs
    assert score.extra_runs == 0
    assert score.legal_balls == 1


def test_wide_adds_extras_but_not_a_legal_ball() -> None:
    score = InningsScore()

    score.add_delivery(Delivery(extra_runs=1, extra_type="wide"))

    assert score.total_runs == 1
    assert score.batter_runs == 0
    assert score.extra_runs == 1
    assert score.legal_balls == 0


def test_no_ball_adds_extras_and_batter_runs_but_not_a_legal_ball() -> None:
    score = InningsScore()

    score.add_delivery(
        Delivery(batter_runs=4, extra_runs=1, extra_type="no_ball")
    )

    assert score.total_runs == 5
    assert score.batter_runs == 4
    assert score.extra_runs == 1
    assert score.legal_balls == 0


@pytest.mark.parametrize("extra_type", ["bye", "leg_bye"])
def test_byes_count_as_legal_extras(extra_type: str) -> None:
    score = InningsScore()

    score.add_delivery(Delivery(extra_runs=2, extra_type=extra_type))

    assert score.total_runs == 2
    assert score.batter_runs == 0
    assert score.extra_runs == 2
    assert score.legal_balls == 1


def test_wicket_increments_only_for_actual_dismissal() -> None:
    score = InningsScore()

    score.add_delivery(Delivery(batter_runs=0, wicket=True, wicket_type="bowled"))

    assert score.wickets == 1
    assert score.legal_balls == 1


@pytest.mark.parametrize("dismissal_type", DISMISSAL_TYPES)
def test_normal_deliveries_permit_every_supported_dismissal(
    dismissal_type: str,
) -> None:
    validate_delivery(Delivery(wicket=True, wicket_type=dismissal_type))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "dismissal_type",
    ["hit_ball_twice", "obstructing_field", "run_out"],
)
def test_no_ball_permits_only_supported_dismissals(dismissal_type: str) -> None:
    validate_delivery(
        Delivery(
            extra_runs=1,
            extra_type="no_ball",
            wicket=True,
            wicket_type=dismissal_type,  # type: ignore[arg-type]
        )
    )


@pytest.mark.parametrize(
    "dismissal_type",
    ["hit_wicket", "obstructing_field", "run_out", "stumped"],
)
def test_wide_permits_only_supported_dismissals(dismissal_type: str) -> None:
    validate_delivery(
        Delivery(
            extra_runs=1,
            extra_type="wide",
            wicket=True,
            wicket_type=dismissal_type,  # type: ignore[arg-type]
        )
    )


@pytest.mark.parametrize(
    "extra_type,dismissal_type",
    [
        ("no_ball", dismissal_type)
        for dismissal_type in DISMISSAL_TYPES
        if dismissal_type not in {"hit_ball_twice", "obstructing_field", "run_out"}
    ]
    + [
        ("wide", dismissal_type)
        for dismissal_type in DISMISSAL_TYPES
        if dismissal_type not in {"hit_wicket", "obstructing_field", "run_out", "stumped"}
    ],
)
def test_forbidden_dismissal_combinations_are_rejected(
    extra_type: str, dismissal_type: str
) -> None:
    delivery = Delivery(
        extra_runs=1,
        extra_type=extra_type,  # type: ignore[arg-type]
        wicket=True,
        wicket_type=dismissal_type,  # type: ignore[arg-type]
    )

    with pytest.raises(DeliveryValidationError):
        validate_delivery(delivery)


@pytest.mark.parametrize(
    "delivery",
    [
        Delivery(wicket=True),
        Delivery(wicket=False, wicket_type="bowled"),
        Delivery(wicket=True, wicket_type="unknown"),  # type: ignore[arg-type]
    ],
)
def test_wicket_type_presence_and_known_type_are_required(
    delivery: Delivery,
) -> None:
    with pytest.raises(DeliveryValidationError):
        validate_delivery(delivery)


@pytest.mark.parametrize(
    "extra_type,dismissal_type",
    [
        ("no_ball", dismissal_type)
        for dismissal_type in DISMISSAL_TYPES
        if dismissal_type not in {"hit_ball_twice", "obstructing_field", "run_out"}
    ]
    + [
        ("wide", dismissal_type)
        for dismissal_type in DISMISSAL_TYPES
        if dismissal_type not in {"hit_wicket", "obstructing_field", "run_out", "stumped"}
    ],
)
def test_invalid_dismissals_do_not_mutate_innings_score(
    extra_type: str, dismissal_type: str
) -> None:
    score = InningsScore(
        total_runs=3, batter_runs=2, extra_runs=1, legal_balls=2, wickets=1
    )
    before = (
        score.total_runs,
        score.batter_runs,
        score.extra_runs,
        score.legal_balls,
        score.wickets,
    )
    delivery = Delivery(
        extra_runs=1,
        extra_type=extra_type,  # type: ignore[arg-type]
        wicket=True,
        wicket_type=dismissal_type,  # type: ignore[arg-type]
    )

    with pytest.raises(DeliveryValidationError):
        score.add_delivery(delivery)

    assert (
        score.total_runs,
        score.batter_runs,
        score.extra_runs,
        score.legal_balls,
        score.wickets,
    ) == before


def test_mixed_deliveries_preserve_totals_and_legality() -> None:
    score = InningsScore()
    deliveries = [
        Delivery(batter_runs=1),
        Delivery(extra_runs=1, extra_type="wide"),
        Delivery(batter_runs=4, extra_runs=1, extra_type="no_ball"),
        Delivery(extra_runs=2, extra_type="bye"),
        Delivery(extra_runs=1, extra_type="leg_bye"),
        Delivery(wicket=True, wicket_type="caught"),
    ]

    for delivery in deliveries:
        score.add_delivery(delivery)

    assert score.total_runs == 10
    assert score.batter_runs == 5
    assert score.extra_runs == 5
    assert score.legal_balls == 4
    assert score.wickets == 1


def test_over_transition_uses_legal_balls_only() -> None:
    score = InningsScore()

    for _ in range(6):
        score.add_delivery(Delivery(batter_runs=1))
    score.add_delivery(Delivery(extra_runs=1, extra_type="wide"))
    score.add_delivery(Delivery(batter_runs=2))

    assert score.legal_balls == 7
    assert score.overs == "1.1"
    assert score.overs_decimal == pytest.approx(7 / 6)


def test_run_rate_uses_legal_balls_including_partial_overs() -> None:
    score = InningsScore()

    for _ in range(3):
        score.add_delivery(Delivery(batter_runs=2))

    assert score.run_rate == pytest.approx(12.0)


def test_run_rate_is_zero_before_any_legal_delivery() -> None:
    score = InningsScore(total_runs=5, batter_runs=5)

    assert score.run_rate == 0.0


@pytest.mark.parametrize(
    "delivery",
    [
        Delivery(batter_runs=-1),
        Delivery(extra_runs=-1, extra_type="wide"),
        Delivery(extra_runs=1),
        Delivery(extra_type="wide"),
        Delivery(batter_runs=1, extra_runs=1, extra_type="bye"),
        Delivery(wicket_type="bowled"),
        Delivery(extra_runs=1, extra_type="unknown"),  # type: ignore[arg-type]
    ],
)
def test_invalid_delivery_inputs_are_rejected(delivery: Delivery) -> None:
    with pytest.raises(DeliveryValidationError):
        validate_delivery(delivery)


def test_invalid_delivery_does_not_change_score() -> None:
    score = InningsScore()

    with pytest.raises(DeliveryValidationError):
        score.add_delivery(Delivery(batter_runs=-1))

    assert score.total_runs == 0
    assert score.legal_balls == 0
    assert score.wickets == 0
