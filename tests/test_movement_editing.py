import pytest

from services.assets_service import AssetService
from services.portfolio_read_service import PortfolioReadService


def draft_of(source="transaction"):
    row = next(row for row in AssetService.get_activity_page()["movements"] if row["source"] == source)
    return AssetService.get_movement_for_edit(source, row["id"])


def save(draft, **changes):
    return AssetService.update_movement(
        draft["source"], draft["id"], dict(draft["values"], **changes), draft["revision"]
    )


def test_manual_purchase_edit_recalculates_position_without_creating_another_record():
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20, 2)
    record = AssetService.get_activity_page()["movements"][0]
    draft = AssetService.get_movement_for_edit(record["source"], record["id"])
    assert draft["editable"]
    values = dict(draft["values"], quantity=20, unit_price=15, fees=4)
    assert AssetService.update_movement("transaction", record["id"], values, draft["revision"])
    activity = AssetService.get_portfolio_activity(limit=None)
    assert len(activity) == 1
    assert activity.iloc[0]["value"] == 304
    position = PortfolioReadService.read_planning().positions.iloc[0]
    assert position["quantity"] == 20
    assert position["average_price"] == pytest.approx(15.2)


def test_manual_dividend_edit_sets_reported_quantity_and_preserves_total_override():
    AssetService.add_dividend("BBAS3", "2026-01-02", "DIVIDEND", 10)
    draft = draft_of("dividend")
    assert save(draft, ticker="CXSE3", date="2026-02-03", dividend_type="JCP",
                quantity=80, unit_price=0.125, total_value=9.25)
    activity = AssetService.get_portfolio_activity().iloc[0]
    assert activity["ticker"] == "CXSE3"
    assert activity["date"] == "2026-02-03"
    assert activity["event"] == "JCP"
    assert activity["quantity_status"] == "reported"
    assert activity["quantity"] == 80
    assert activity["value"] == 9.25
    assert PortfolioReadService.read_asset("CXSE3").dividend_details.iloc[0]["Unitário"] == 0.125


def test_manual_dividend_calculates_total_in_cents_and_keeps_unit_precision():
    assert AssetService.add_dividend("BBAS3", "2026-01-02", "JCP",
                                     quantity=3, unit_price=0.125)
    receipt = AssetService.get_dividend_payments()[0]
    assert receipt["total_value"] == 0.38
    assert receipt["unit_price"] == 0.125
    assert AssetService.get_portfolio_activity().iloc[0]["quantity_status"] == "reported"


@pytest.mark.parametrize("quantity", [0.5, 80.25])
def test_manual_dividend_rejects_fractional_share_quantity(quantity):
    with pytest.raises(ValueError, match="inteira"):
        AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10, quantity, 0.125)
    assert AssetService.get_dividend_payments() == []


@pytest.mark.parametrize("kind,quantity,price,expected_quantity,expected_average", [
    ("SELL", 3, 30, 7, 20),
    ("BUY", 5, 0, 15, 200 / 15),
    ("GROUP", 5, 0, 5, 40),
])
def test_edit_of_sale_split_and_group_preserves_transaction_semantics(
    kind, quantity, price, expected_quantity, expected_average,
):
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    AssetService.add_transaction("BBAS3", "2026-01-02", kind, 2, price)
    draft = draft_of()
    assert save(draft, quantity=quantity)
    position = PortfolioReadService.read_planning().positions.iloc[0]
    assert position["quantity"] == expected_quantity
    assert position["average_price"] == pytest.approx(expected_average)


@pytest.mark.parametrize("source", ["transaction", "dividend"])
def test_duplicate_edit_is_rejected_without_changing_data(source):
    if source == "transaction":
        for quantity in (10, 20):
            AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", quantity, 20)
        changes = {"quantity": 10}
    else:
        for total in (10, 20):
            AssetService.add_dividend("BBAS3", "2026-01-01", "JCP", total)
        changes = {"total_value": 10}
    draft = draft_of(source)
    with pytest.raises(ValueError, match="Já existe"):
        save(draft, **changes)
    assert len(AssetService.get_portfolio_activity(limit=None)) == 2
    assert AssetService.get_local_projection_revision() == draft["revision"]


def test_stale_draft_does_not_overwrite_a_saved_change():
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    draft = draft_of()
    assert save(draft, quantity=15)
    with pytest.raises(ValueError, match="carteira mudou"):
        save(draft, quantity=30)
    assert AssetService.get_portfolio_activity().iloc[0]["quantity"] == 15


@pytest.mark.parametrize("changes", [
    {"date": "invalid"}, {"ticker": ""}, {"transaction_type": "invalid"},
    {"quantity": 0}, {"quantity": 0.5}, {"quantity": float("inf")},
    {"unit_price": -1}, {"fees": float("nan")},
    {"transaction_type": "GROUP", "unit_price": 10},
])
def test_invalid_transaction_edit_does_not_change_the_record(changes):
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    draft = draft_of()
    with pytest.raises(ValueError):
        save(draft, **changes)
    assert AssetService.get_movement_for_edit("transaction", draft["id"]) == draft


def test_b3_import_and_manual_receipt_reconciled_with_b3_are_not_editable():
    import pandas as pd

    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10)
    statement = pd.DataFrame([{
        "Movimentação": "Juros Sobre Capital Próprio", "Data": "02/01/2026",
        "Produto": "BBAS3", "Quantidade": 80, "Preço unitário": 0.125,
        "Valor da Operação": 10, "Entrada/Saída": "Crédito",
    }, {
        "Movimentação": "Compra", "Data": "01/01/2026",
        "Produto": "CXSE3", "Quantidade": 10, "Preço unitário": 20,
        "Valor da Operação": 200, "Entrada/Saída": "Crédito",
    }])
    AssetService.process_b3_import(statement)
    for source in ("dividend", "transaction"):
        draft = draft_of(source)
        assert not draft["editable"]
        with pytest.raises(ValueError, match="origem manual"):
            save(draft, date="2026-01-03")


def test_confirmed_yahoo_payment_is_not_edited_as_a_manual_payment():
    from core.dividends import DividendEvent, DividendPayment

    AssetService.confirm_dividend(
        DividendEvent("BBAS3", "2026-01-01", 0.125), "JCP",
        [DividendPayment("2026-01-02", 80, 0.125)], AssetService.get_local_projection_revision(),
    )
    assert not draft_of("dividend")["editable"]


def test_migration_keeps_unprovenanced_receipts_blocked_and_preserves_values(tmp_path):
    import sqlite3
    from core.database import DatabaseManager
    from core.daos.portfolio_dao import PortfolioDAO

    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE dividends (id INTEGER PRIMARY KEY, date TEXT NOT NULL, "
                     "ticker TEXT NOT NULL, dividend_type TEXT NOT NULL, total_value REAL NOT NULL)")
        conn.execute("INSERT INTO dividends VALUES (1, '2026-01-02', 'BBAS3', 'JCP', 10)")
    manager = DatabaseManager(path)
    manager.init_personal_db()
    manager.init_personal_db()
    service = AssetService(portfolio_repo=PortfolioDAO(manager))
    draft = service.get_movement_for_edit("dividend", 1)
    assert not draft["editable"]
    assert draft["values"]["total_value"] == 10
    assert service.add_dividend("CXSE3", "2026-01-02", "JCP", 15)
    assert service.get_movement_for_edit("dividend", 2)["editable"]


def test_manual_trade_reconciled_after_opening_draft_cannot_be_edited():
    import pandas as pd

    AssetService.add_transaction("BBAS3", "2026-10-02", "BUY", 100, 20, 7.5)
    draft = draft_of()
    frame = pd.DataFrame([{
        "Movimentação": "Compra", "Data": "06/10/2026", "Produto": "BBAS3",
        "Quantidade": 100, "Preço unitário": 20, "Valor da Operação": 2000,
        "Entrada/Saída": "Crédito", "Instituição": "Corretora Teste",
    }])
    candidate = AssetService.find_b3_manual_trade_candidates(frame)[0]
    AssetService.process_b3_import(
        frame, manual_trade_links={candidate["source_key"]: [draft["id"]]},
    )
    assert not AssetService.get_movement_for_edit("transaction", draft["id"])["editable"]
    with pytest.raises(ValueError):
        save(draft, unit_price=30)
    assert AssetService.get_portfolio_activity().iloc[0]["value"] == 2007.5


@pytest.mark.parametrize("source", ["transaction", "dividend"])
def test_unchanged_save_preserves_revision_and_origin(source):
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10)
    draft = draft_of(source)
    assert save(draft)
    assert AssetService.get_movement_for_edit(source, draft["id"]) == draft


@pytest.mark.parametrize("changes", [
    {"total_value": -1}, {"quantity": 0}, {"unit_price": float("nan")},
    {"dividend_type": "BUY"}, {"quantity": True},
])
def test_invalid_dividend_edit_preserves_receipt_and_revision(changes):
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10)
    draft = draft_of("dividend")
    with pytest.raises(ValueError):
        save(draft, **changes)
    assert AssetService.get_movement_for_edit("dividend", draft["id"]) == draft


def test_two_concurrent_editors_cannot_overwrite_each_other():
    from concurrent.futures import ThreadPoolExecutor

    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    draft = draft_of()

    def attempt(quantity):
        try:
            return save(draft, quantity=quantity)
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [15, 30]))
    assert sorted(results) == [False, True]
    assert AssetService.get_portfolio_activity().iloc[0]["quantity"] in (15, 30)


def test_history_reads_legacy_localized_trade_values_without_rewriting_them():
    from contextlib import closing
    from core.database import db

    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20, 2)
    with closing(db.get_personal_connection()) as conn:
        conn.execute("UPDATE transactions SET unit_price=?, fees=?", (" 1.234,56", "1,25"))
        conn.commit()
    revision = AssetService.get_local_projection_revision()
    page = AssetService.get_activity_page()
    assert page["movements"][0]["values"]["unit_price"] == 1234.56
    assert page["movements"][0]["values"]["fees"] == 1.25
    assert page["activity"].iloc[0]["value"] == pytest.approx(12346.85)
    assert AssetService.get_portfolio_activity().iloc[0]["value"] == pytest.approx(12346.85)
    assert AssetService.get_local_projection_revision() == revision
    with closing(db.get_personal_connection()) as conn:
        assert conn.execute("SELECT unit_price, fees FROM transactions").fetchone() == (" 1.234,56", "1,25")


def test_history_filter_classifies_legacy_localized_zero_cost_event_consistently():
    from contextlib import closing
    from core.database import db

    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 0)
    with closing(db.get_personal_connection()) as conn:
        conn.execute("UPDATE transactions SET unit_price=?, fees=?", (" 0,000000", "0,00"))
        conn.commit()
    assert AssetService.get_portfolio_activity().iloc[0]["event"] == "Desdobro / Bonificação"
    page = AssetService.get_activity_page(event="Desdobro / Bonificação")
    assert page["total"] == 1
    assert page["activity"].iloc[0]["value"] == 0


@pytest.mark.parametrize("source", ["transaction", "dividend"])
def test_edit_still_rejects_duplicates_with_localized_values_in_existing_rows(source):
    from contextlib import closing
    from core.database import db

    if source == "transaction":
        AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 1)
        AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 2)
        sql = "UPDATE transactions SET unit_price=? WHERE id=1"
        changes = {"unit_price": 1}
    else:
        AssetService.add_dividend("BBAS3", "2026-01-01", "JCP", 1)
        AssetService.add_dividend("BBAS3", "2026-01-01", "JCP", 2)
        sql = "UPDATE dividends SET total_value=? WHERE id=1"
        changes = {"total_value": 1}
    with closing(db.get_personal_connection()) as conn:
        conn.execute(sql, (" 1,00",))
        conn.commit()
    draft = draft_of(source)
    with pytest.raises(ValueError, match="Já existe"):
        save(draft, **changes)
    assert AssetService.get_local_projection_revision() == draft["revision"]
