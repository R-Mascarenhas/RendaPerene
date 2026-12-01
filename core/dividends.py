"""Confirmed payment dates and remote event dates are deliberately different inputs."""

import datetime
import hashlib
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext


def calculate_withholding(total_value, rate, *, quantity=None) -> dict:
    """Calculate one gross payment; only net fields belong in receipt persistence."""
    gross = Decimal(str(positive_number(total_value)))
    percentage = float(rate)
    if not math.isfinite(percentage) or not 0 <= percentage < 100:
        raise ValueError("Informe um IRRF entre 0% e menos de 100%.")
    with localcontext() as context:
        context.prec = max(28, gross.adjusted() + 10)
        gross = gross.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        tax = (gross * Decimal(str(percentage)) / 100).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        net = positive_number(gross - tax)
    return {
        "gross_total": float(gross),
        "tax_total": float(tax),
        "total_value": net,
        "unit_price": net / positive_number(quantity) if quantity is not None else None,
    }


def calculate_payment_total(quantity, unit_value) -> float:
    product = Decimal(str(positive_number(quantity))) * Decimal(str(positive_number(unit_value)))
    with localcontext() as context:
        context.prec = max(28, product.adjusted() + 3)
        return float(product.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class DividendEvent:
    ticker: str
    ex_date: str
    unit_value: float

    @property
    def source_key(self) -> str:
        return f"yahoo-dividend:{self.ticker}:{self.ex_date}"

    @property
    def value_fingerprint(self) -> str:
        return hashlib.sha256(str(float(self.unit_value)).encode()).hexdigest()

    def validate(self) -> None:
        from core.utils.ticker import normalize_b3_ticker

        if normalize_b3_ticker(self.ticker) != self.ticker:
            raise ValueError("Confira o ticker do provento.")
        datetime.date.fromisoformat(self.ex_date)
        positive_number(self.unit_value)


@dataclass(frozen=True)
class DividendPayment:
    date: str
    quantity: float
    unit_value: float
    existing_id: int | None = None
    withholding_rate: float | None = None

    def to_record(self) -> dict:
        try:
            date = datetime.date.fromisoformat(self.date).isoformat()
            quantity = positive_number(self.quantity)
            unit_value = positive_number(self.unit_value)
        except (ValueError, TypeError) as error:
            raise ValueError(
                "Informe data de pagamento, quantidade e valor por ação válidos."
            ) from error
        total = calculate_payment_total(quantity, unit_value)
        positive_number(total)
        if self.withholding_rate is not None and self.existing_id is None:
            receipt = calculate_withholding(total, self.withholding_rate, quantity=quantity)
            total = receipt["total_value"]
            unit_value = receipt["unit_price"]
        return {
            "date": date,
            "quantity": quantity,
            "unit_price": unit_value,
            "total_value": total,
            "existing_id": self.existing_id,
        }


def positive_number(value) -> float:
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError("Informe um valor positivo e finito.")
    return result


def payment_event_label(kind: str, date: str, today: datetime.date | None = None) -> str:
    label = {"DIVIDEND": "Dividendo", "JCP": "JCP", "YIELD": "Rendimento"}.get(kind, kind)
    if date > (today or datetime.date.today()).isoformat():
        label += " - a receber"
    return label
