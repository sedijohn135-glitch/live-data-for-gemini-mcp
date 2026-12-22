"""Fail-closed IC Markets cTrader tick-size verification.

The broker's integer tickSize is expressed in the same 1e-5 quote units used
by SPOT_EVENT. Decimal tickSize payloads are accepted as direct price units.
Metadata alone is insufficient: several distinct decoded quotes must also
prove the inferred price increment. No environment variable can force proof.
"""
from decimal import Decimal, InvalidOperation
from functools import reduce
from math import gcd


QUOTE_SCALE = Decimal("100000")
_MIN_QUOTES = 4
_MAX_RETAINED_QUOTES = 256


def _plain(value: Decimal) -> str:
    return format(value, "f")


def _metadata_error(
    *,
    digits: int,
    raw_tick_size,
    pip_position,
    pip_position_from_broker: bool,
) -> tuple[Decimal | None, str | None]:
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        return None, "INVALID_BROKER_DIGITS"
    if not pip_position_from_broker:
        return None, "BROKER_PIP_POSITION_MISSING"
    if (
        isinstance(pip_position, bool)
        or not isinstance(pip_position, int)
        or not 0 <= pip_position <= digits
    ):
        return None, "INVALID_BROKER_PIP_POSITION"

    expected = Decimal(1).scaleb(-digits)
    if raw_tick_size is None:
        # IC Markets may omit tickSize while supplying valid digits/pipPosition.
        # This is only a candidate until live quote GCD proves the increment.
        return expected, None
    if isinstance(raw_tick_size, bool):
        return None, "INVALID_BROKER_TICK_SIZE"

    try:
        if isinstance(raw_tick_size, int):
            tick_size = Decimal(raw_tick_size) / QUOTE_SCALE
        elif isinstance(raw_tick_size, str) and raw_tick_size.strip().isdigit():
            tick_size = Decimal(raw_tick_size.strip()) / QUOTE_SCALE
        else:
            tick_size = Decimal(str(raw_tick_size).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None, "INVALID_BROKER_TICK_SIZE"

    if tick_size <= 0:
        return None, "INVALID_BROKER_TICK_SIZE"

    scaled = tick_size * QUOTE_SCALE
    if scaled != scaled.to_integral_value():
        return None, "TICK_SIZE_INCOMPATIBLE_WITH_SPOT_DECODER"

    if tick_size != expected:
        return None, (
            "TICK_SIZE_DIGITS_MISMATCH:"
            f"tick={_plain(tick_size)},digits={digits},expected={_plain(expected)}"
        )
    return tick_size, None


class TickSizeVerifier:
    """Accumulate exact integer quote evidence for one broker symbol."""

    def __init__(
        self,
        spec: dict,
        *,
        digits: int,
        raw_tick_size,
        pip_position,
        pip_position_from_broker: bool,
    ) -> None:
        self.spec = spec
        self.quote_units: set[int] = set()
        self.tick_size, self.failure = _metadata_error(
            digits=digits,
            raw_tick_size=raw_tick_size,
            pip_position=pip_position,
            pip_position_from_broker=pip_position_from_broker,
        )
        self.tick_size_source = (
            "BROKER_TICK_SIZE" if raw_tick_size is not None else "DERIVED_FROM_BROKER_DIGITS"
        )
        self.spec["tick_size_source"] = self.tick_size_source
        self.tick_units = (
            int(self.tick_size * QUOTE_SCALE) if self.tick_size is not None else None
        )
        if self.tick_size is not None:
            self.spec["tick_size"] = _plain(self.tick_size)
        self.spec["tick_size_verified"] = False
        self.spec["tick_size_quote_samples"] = 0
        self.spec["tick_size_observed_gcd"] = None
        if self.failure:
            self.spec["tick_size_verification_status"] = "METADATA_REJECTED"
            self.spec["tick_size_verification_reason"] = self.failure
        else:
            self.spec["tick_size_verification_status"] = "AWAITING_QUOTE_EVIDENCE"
            self.spec["tick_size_verification_reason"] = (
                "need at least four distinct tick-aligned quote values"
            )

    def _reject(self, reason: str) -> None:
        self.failure = reason
        self.spec["tick_size_verified"] = False
        self.spec["tick_size_verification_status"] = "QUOTE_EVIDENCE_REJECTED"
        self.spec["tick_size_verification_reason"] = reason

    def observe(self, bid, ask) -> dict:
        """Observe exact decoded BID/ASK strings; never manufactures verification."""
        if self.failure or self.spec.get("tick_size_verified"):
            return self.spec

        try:
            for value in (bid, ask):
                if value is None:
                    continue
                price = Decimal(str(value))
                units_decimal = price * QUOTE_SCALE
                if units_decimal != units_decimal.to_integral_value():
                    self._reject("QUOTE_EXCEEDS_SPOT_DECODER_PRECISION")
                    return self.spec
                units = int(units_decimal)
                if units <= 0:
                    self._reject("NON_POSITIVE_QUOTE_DURING_VERIFICATION")
                    return self.spec
                if self.tick_units is None or units % self.tick_units != 0:
                    self._reject(
                        "QUOTE_NOT_ALIGNED_TO_BROKER_TICK_SIZE:"
                        f"price={_plain(price)},tick={self.spec.get('tick_size')}"
                    )
                    return self.spec
                self.quote_units.add(units)
        except (InvalidOperation, ValueError, TypeError):
            self._reject("INVALID_QUOTE_DURING_VERIFICATION")
            return self.spec

        if len(self.quote_units) > _MAX_RETAINED_QUOTES:
            self.quote_units = set(sorted(self.quote_units)[-128:])

        self.spec["tick_size_quote_samples"] = len(self.quote_units)
        if len(self.quote_units) < _MIN_QUOTES:
            return self.spec

        ordered = sorted(self.quote_units)
        deltas = [later - earlier for earlier, later in zip(ordered, ordered[1:])]
        observed_gcd = reduce(gcd, deltas)
        self.spec["tick_size_observed_gcd"] = _plain(
            Decimal(observed_gcd) / QUOTE_SCALE
        )

        if observed_gcd < self.tick_units or observed_gcd % self.tick_units != 0:
            self._reject(
                "OBSERVED_QUOTE_GCD_CONTRADICTS_BROKER_TICK_SIZE:"
                f"gcd_units={observed_gcd},tick_units={self.tick_units}"
            )
        elif observed_gcd == self.tick_units:
            self.spec["tick_size_verified"] = True
            self.spec["tick_size_verification_status"] = "VERIFIED_FROM_BROKER_AND_QUOTES"
            self.spec["tick_size_verification_reason"] = (
                f"{self.tick_size_source} validated by decoded quote GCD"
            )
        else:
            self.spec["tick_size_verification_reason"] = (
                "quotes are aligned but have not yet proven the minimum tick increment"
            )
        return self.spec
