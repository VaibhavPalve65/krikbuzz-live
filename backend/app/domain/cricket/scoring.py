from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


ExtraType = Literal["wide", "no_ball", "bye", "leg_bye"]
DismissalType = Literal[
    "bowled",
    "caught",
    "hit_ball_twice",
    "hit_wicket",
    "lbw",
    "obstructing_field",
    "run_out",
    "stumped",
]
_EXTRA_TYPES = {"wide", "no_ball", "bye", "leg_bye"}
_ILLEGAL_EXTRA_TYPES = {"wide", "no_ball"}
_DISMISSAL_TYPES = {
    "bowled",
    "caught",
    "hit_ball_twice",
    "hit_wicket",
    "lbw",
    "obstructing_field",
    "run_out",
    "stumped",
}
_NO_BALL_DISMISSAL_TYPES = {"hit_ball_twice", "obstructing_field", "run_out"}
_WIDE_DISMISSAL_TYPES = {
    "hit_wicket",
    "obstructing_field",
    "run_out",
    "stumped",
}


class DeliveryValidationError(ValueError):
    """Raised when a delivery violates the scoring rules."""


@dataclass(frozen=True, slots=True)
class Delivery:
    """A validated scoring input for one delivery.

    ``extra_runs`` is the team-run contribution from extras only. Batter runs
    remain separate, and total runs are always derived from both values.
    """

    batter_runs: int = 0
    extra_runs: int = 0
    extra_type: ExtraType | None = None
    wicket: bool = False
    wicket_type: DismissalType | None = None

    @property
    def total_runs(self) -> int:
        return self.batter_runs + self.extra_runs

    @property
    def is_legal(self) -> bool:
        return self.extra_type not in _ILLEGAL_EXTRA_TYPES

    def validate(self) -> None:
        """Validate this delivery without changing any score state."""
        _validate_non_negative_int("batter_runs", self.batter_runs)
        _validate_non_negative_int("extra_runs", self.extra_runs)

        if self.extra_type not in _EXTRA_TYPES | {None}:
            raise DeliveryValidationError(
                f"unsupported extra_type: {self.extra_type!r}"
            )

        if not isinstance(self.wicket, bool):
            raise DeliveryValidationError("wicket must be a boolean")
        if self.wicket and self.wicket_type is None:
            raise DeliveryValidationError("wicket=True requires wicket_type")
        if not self.wicket and self.wicket_type is not None:
            raise DeliveryValidationError("wicket=False must not have wicket_type")
        if self.wicket_type is not None and self.wicket_type not in _DISMISSAL_TYPES:
            raise DeliveryValidationError(
                f"unsupported wicket_type: {self.wicket_type!r}"
            )

        if self.extra_type is None and self.extra_runs != 0:
            raise DeliveryValidationError(
                "extra_runs require an extra_type"
            )
        if self.extra_type in {"wide", "no_ball"} and self.extra_runs < 1:
            raise DeliveryValidationError(
                f"{self.extra_type} must contribute at least one extra run"
            )
        if self.extra_type in {"wide", "bye", "leg_bye"} and self.batter_runs != 0:
            raise DeliveryValidationError(
                f"{self.extra_type} cannot include batter runs"
            )
        if (
            self.extra_type == "no_ball"
            and self.wicket_type is not None
            and self.wicket_type not in _NO_BALL_DISMISSAL_TYPES
        ):
            raise DeliveryValidationError(
                f"{self.wicket_type} is not permitted on a no-ball"
            )
        if (
            self.extra_type == "wide"
            and self.wicket_type is not None
            and self.wicket_type not in _WIDE_DISMISSAL_TYPES
        ):
            raise DeliveryValidationError(
                f"{self.wicket_type} is not permitted on a wide"
            )

        if self.total_runs < 0:
            raise DeliveryValidationError("total_runs cannot be negative")


def _validate_non_negative_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DeliveryValidationError(f"{name} must be an integer")
    if value < 0:
        raise DeliveryValidationError(f"{name} cannot be negative")


def validate_delivery(delivery: Delivery) -> None:
    """Validate a delivery input before it is added to an innings."""
    if not isinstance(delivery, Delivery):
        raise DeliveryValidationError("delivery must be a Delivery instance")
    delivery.validate()


@dataclass(slots=True)
class InningsScore:
    """Mutable score state for one innings, independent of persistence."""

    total_runs: int = 0
    batter_runs: int = 0
    extra_runs: int = 0
    legal_balls: int = 0
    wickets: int = 0

    def add_delivery(self, delivery: Delivery) -> None:
        """Validate and apply one delivery to the innings score."""
        validate_delivery(delivery)

        self.batter_runs += delivery.batter_runs
        self.extra_runs += delivery.extra_runs
        self.total_runs += delivery.total_runs
        if delivery.is_legal:
            self.legal_balls += 1
        if delivery.wicket:
            self.wickets += 1

        self._assert_invariants()

    @property
    def completed_overs(self) -> int:
        """Number of fully completed six-ball overs."""
        return self.legal_balls // 6

    @property
    def overs(self) -> str:
        """Conventional cricket overs notation, such as ``10.3``."""
        return f"{self.completed_overs}.{self.legal_balls % 6}"

    @property
    def overs_decimal(self) -> float:
        """Legal deliveries expressed as decimal overs."""
        return self.legal_balls / 6

    @property
    def run_rate(self) -> float:
        """Runs per over based only on legal deliveries bowled."""
        if self.legal_balls == 0:
            return 0.0
        return self.total_runs / self.overs_decimal

    def _assert_invariants(self) -> None:
        if self.total_runs != self.batter_runs + self.extra_runs:
            raise RuntimeError("total_runs invariant violated")
        if min(
            self.total_runs,
            self.batter_runs,
            self.extra_runs,
            self.legal_balls,
            self.wickets,
        ) < 0:
            raise RuntimeError("score invariant violated: negative state")
