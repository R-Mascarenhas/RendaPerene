import pytest

from core.dividends import DividendPayment, calculate_withholding
from core.dividends import DividendEvent
from services.assets_service import AssetService


@pytest.mark.parametrize("rate, tax, net", [(17.5, 1.0, 4.69), (15, .85, 4.84), (0, 0, 5.69)])
def test_tax_is_rounded_per_payment(rate, tax, net):
    result = calculate_withholding(300 * .018974809, rate, quantity=300)
    assert result["gross_total"] == 5.69
    assert result["tax_total"] == tax
    assert result["total_value"] == net
    assert result["unit_price"] * 300 == pytest.approx(net)


@pytest.mark.parametrize("rate", [-1, 100, float("nan"), float("inf")])
def test_invalid_rate_is_rejected(rate):
    with pytest.raises(ValueError):
        calculate_withholding(10, rate)


def test_payment_persists_only_net_and_direct_net_is_not_taxed_again():
    gross = DividendPayment("2026-12-01", 300, .018974809, withholding_rate=17.5)
    record = gross.to_record()
    assert record["total_value"] == 4.69
    assert record["unit_price"] == pytest.approx(4.69 / 300)
    assert set(record) == {"date", "quantity", "unit_price", "total_value", "existing_id"}
    assert DividendPayment("2026-12-01", 300, 4.69 / 300).to_record() == record


def test_manual_calculation_keeps_default_net_semantics():
    gross = AssetService.prepare_manual_dividend(quantity=300, unit_price=.018974809, withholding_rate=17.5)
    assert gross["total_value"] == 4.69
    assert gross["unit_price"] == pytest.approx(4.69 / 300)
    assert AssetService.prepare_manual_dividend(4.69)["total_value"] == 4.69


def test_confirmed_jcp_retains_only_net_amount_and_detects_remote_changes():
    from core.daos.portfolio_dao import PortfolioDAO

    AssetService.add_transaction("BBDC4", "2026-01-01", "BUY", 300, 10)
    event = DividendEvent("BBDC4", "2026-11-22", .018974809)
    AssetService.confirm_dividend(event, "JCP", [
        DividendPayment("2026-12-01", 300, event.unit_value, withholding_rate=17.5),
    ], AssetService.get_local_projection_revision())
    payment = AssetService.get_dividend_payments()[0]
    assert payment["total_value"] == 4.69
    assert payment["unit_price"] == pytest.approx(4.69 / 300)
    source = PortfolioDAO().get_dividend_reviews()[event.source_key]
    assert "unit_value" not in source
    assert "withholding_rate" not in source
    assert source["value_fingerprint"] == event.value_fingerprint
    class ChangedProvider:
        def get_events(self, ticker, start_date):
            return [DividendEvent("BBDC4", "2026-11-22", .02)]
    assert AssetService(dividend_provider=ChangedProvider()).get_dividend_suggestions()["changed"] == ["BBDC4"]


def test_irrf_cannot_be_applied_to_other_payment_types():
    with pytest.raises(ValueError, match="JCP"):
        AssetService.prepare_dividend_payments(
            DividendEvent("BBDC4", "2026-11-22", .1), "DIVIDEND",
            [DividendPayment("2026-12-01", 300, .1, withholding_rate=17.5)],
        )


def test_installments_round_tax_individually():
    rows = AssetService.prepare_dividend_payments(
        DividendEvent("BBDC4", "2026-11-22", .14), "JCP",
        [DividendPayment(day, 100, .07, withholding_rate=17.5)
         for day in ["2026-12-01", "2027-01-01"]],
    )
    assert [row["total_value"] for row in rows] == [5.77, 5.77]


@pytest.mark.parametrize("remote_value, changed", [(.07, []), (.08, ["BBDC4"])])
def test_legacy_review_values_remain_readable(remote_value, changed):
    import json
    from contextlib import closing
    from core.daos.portfolio_dao import PortfolioDAO

    AssetService.add_transaction("BBDC4", "2026-01-01", "BUY", 300, 10)
    event = DividendEvent("BBDC4", "2026-11-22", .07)
    AssetService.ignore_dividend(event, AssetService.get_local_projection_revision())
    with closing(PortfolioDAO().get_personal_connection()) as conn:
        conn.execute("UPDATE b3_import_records SET source_record=? WHERE source_key=?", (
            json.dumps({"ticker": "BBDC4", "ex_date": "2026-11-22", "unit_value": .07, "receipt_ids": []}),
            event.source_key,
        ))
        conn.commit()
    class Provider:
        def get_events(self, ticker, start_date):
            return [DividendEvent("BBDC4", "2026-11-22", remote_value)]
    result = AssetService(dividend_provider=Provider()).get_dividend_suggestions()
    assert result["suggestions"] == []
    assert result["changed"] == changed
