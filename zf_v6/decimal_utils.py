"""Exact Decimal price representation aligned to broker tick size and decimal precision.

Never use binary float arithmetic for price triggers, RR ratios, FVG midpoints, OTE levels, or tick alignment.
"""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Fixed XAUUSD SL unit authorized by operator policy. Kept separate from
# SymbolSpec.pip_size so broker pip_position never changes SL dollar distances.
XAUUSD_SL_PIP_SIZE = Decimal("0.10")


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    digits: int
    tick_size: Decimal
    pip_size: Decimal
    min_volume: Decimal = Decimal("0.01")
    step_volume: Decimal = Decimal("0.01")

    @property
    def quant(self) -> Decimal:
        return Decimal("1").scaleb(-self.digits)

    @classmethod
    def from_digits(cls, symbol: str, digits: int, pip_position: int | None = None,
                    tick_size: str | float | Decimal | None = None) -> "SymbolSpec":
        ts = to_decimal(tick_size) if tick_size is not None else Decimal("1").scaleb(-digits)
        if ts <= 0:
            raise ValueError(f"tick_size must be > 0 for {symbol}")
        pip_pos = pip_position if pip_position is not None else max(0, digits - 1 if digits >= 3 else digits)
        ps = Decimal("1").scaleb(-pip_pos)
        return cls(symbol=symbol.upper(), digits=digits, tick_size=ts, pip_size=ps)

    @classmethod
    def from_dict(cls, data: dict) -> "SymbolSpec":
        return cls(
            symbol=str(data["symbol"]).upper(),
            digits=int(data["digits"]),
            tick_size=to_decimal(data["tick_size"]),
            pip_size=to_decimal(data["pip_size"]),
            min_volume=to_decimal(data.get("min_volume", "0.01")),
            step_volume=to_decimal(data.get("step_volume", "0.01")),
        )

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "digits": self.digits,
            "tick_size": fmt_price(self.tick_size, self.digits),
            "pip_size": str(self.pip_size.normalize()),
            "min_volume": str(self.min_volume.normalize()),
            "step_volume": str(self.step_volume.normalize()),
        }


def default_symbol_spec(symbol: str, digits: int = 2) -> SymbolSpec:
    """Fallback broker spec when live cTrader SYMBOL_BY_ID pipPosition is unavailable."""
    sym = symbol.upper()
    if sym in ("XAUUSD", "XAGUSD"):
        return SymbolSpec.from_digits(sym, digits, pip_position=1 if sym == "XAUUSD" else 2)
    if sym.startswith("BTC"):
        return SymbolSpec.from_digits(sym, digits, pip_position=0)
    if "JPY" in sym:
        return SymbolSpec.from_digits(sym, digits, pip_position=2)
    return SymbolSpec.from_digits(sym, digits, pip_position=max(0, digits - 1))


def to_decimal(value) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Invalid price value: {value!r}")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite decimal: {value!r}")
        return value
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid numeric value: {value!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Non-finite numeric value: {value!r}")
    return d


def is_tick_aligned(price: Decimal, spec: SymbolSpec) -> bool:
    """True when `price` is an exact integer multiple of `spec.tick_size`."""
    rem = price % spec.tick_size
    return rem == 0


def quantize_price(price: Decimal, spec: SymbolSpec) -> Decimal:
    """Round price to broker tick size and decimal digits."""
    ticks = (price / spec.tick_size).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return (ticks * spec.tick_size).quantize(spec.quant, rounding=ROUND_HALF_UP)


def validate_tick_price(value, spec: SymbolSpec, field_name: str, require_positive: bool = True) -> Decimal:
    d = to_decimal(value)
    if require_positive and d <= 0:
        raise ValueError(f"{field_name} must be > 0, got {d}")
    if not require_positive and d < 0:
        raise ValueError(f"{field_name} must be >= 0, got {d}")
    if d != 0 and not is_tick_aligned(d, spec):
        raise ValueError(
            f"{field_name}={d} is not aligned to {spec.symbol} tick_size={spec.tick_size} "
            f"(digits={spec.digits})"
        )
    return d.quantize(spec.quant, rounding=ROUND_HALF_UP) if d != 0 else Decimal("0").quantize(spec.quant)


def midpoint(a: Decimal, b: Decimal, spec: SymbolSpec | None = None) -> Decimal:
    m = (a + b) / Decimal("2")
    return quantize_price(m, spec) if spec else m


def fmt_price(price: Decimal | None, digits: int) -> str:
    if price is None:
        return "—"
    q = Decimal("1").scaleb(-digits)
    return f"{price.quantize(q, rounding=ROUND_HALF_UP):.{digits}f}"


def fmt_ratio(ratio: Decimal | None, places: int = 2) -> str:
    if ratio is None:
        return "—"
    q = Decimal("1").scaleb(-places)
    return f"1:{ratio.quantize(q, rounding=ROUND_HALF_UP):.{places}f}"
