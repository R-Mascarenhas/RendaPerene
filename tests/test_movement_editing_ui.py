import pytest

from services.assets_service import AssetService


def _history_screen():
    from views.components.portfolio_activity import PortfolioActivityWidget
    PortfolioActivityWidget().render_history()


def _manual_screen():
    from views.components.manual_entry import ManualEntryWidget
    ManualEntryWidget().render("BBAS3")


def _manual_catalog_screen():
    from views.components.manual_entry import ManualEntryWidget
    ManualEntryWidget().render()


def widget(app, kind, label):
    return next(item for item in getattr(app, kind) if item.label == label)


@pytest.fixture
def app_test(monkeypatch):
    import streamlit.env_util
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(streamlit.env_util, "is_repl", lambda: False)
    return AppTest


def test_history_edits_purchase_and_refreshes_display(app_test, movement_table):
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    app = app_test.from_function(_history_screen, default_timeout=30).run()
    movement_table.send("begin", "transaction:1")
    app.run()
    assert not app.exception
    values = dict(movement_table.data["rows"][0]["values"], quantity=15)
    movement_table.send("save", "transaction:1", values)
    app.run()
    assert not app.exception
    assert not app.error
    assert AssetService.get_portfolio_activity().iloc[0]["quantity"] == 15
    assert app.success[0].value == "Movimentação atualizada com sucesso."


def test_history_mounts_real_component_for_portfolio_names_with_underscores(app_test):
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10)
    app = app_test.from_function(_history_screen, default_timeout=30)
    app.session_state["active_db"] = "my__portfolio.db"
    app.run()
    assert not app.exception


@pytest.mark.parametrize("stored_price,expected_price,expected_label", [
    (" 0,125000", 0.125, "R$ 0,125"),
    (" 1.234,560000 ", 1234.56, "R$ 1.234,56"),
    (0.125, 0.125, "R$ 0,125"),
])
def test_history_normalizes_legacy_decimal_comma_before_formatting(
    app_test, movement_table, stored_price, expected_price, expected_label,
):
    from contextlib import closing
    from core.database import db

    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10, 80, 0.125)
    with closing(db.get_personal_connection()) as conn:
        conn.execute("UPDATE dividends SET unit_price=?", (stored_price,))
        conn.commit()
    revision = AssetService.get_local_projection_revision()
    app = app_test.from_function(_history_screen, default_timeout=30).run()
    assert not app.exception
    row = movement_table.data["rows"][0]
    assert row["display"]["unit_price"] == expected_label
    assert row["values"]["unit_price"] == expected_price
    assert AssetService.get_local_projection_revision() == revision
    movement_table.send("begin", "dividend:1")
    app.run()
    values = dict(row["values"], date="2026-01-03")
    movement_table.send("save", "dividend:1", values)
    app.run()
    assert not app.exception
    assert movement_table.data["response"]["ok"]
    payment = AssetService.get_dividend_payments()[0]
    assert payment["date"] == "2026-01-03"
    assert payment["unit_price"] == expected_price


def test_cancel_discards_draft_without_writing(app_test, movement_table):
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10)
    app = app_test.from_function(_history_screen, default_timeout=30).run()
    movement_table.send("begin", "dividend:1")
    app.run()
    movement_table.send("cancel", "dividend:1", {"total_value": 20})
    app.run()
    assert not app.exception
    assert AssetService.get_dividend_payments()[0]["total_value"] == 10
    movement_table.send("begin", "dividend:1")
    app.run()
    assert movement_table.data["rows"][0]["values"]["total_value"] == 10


@pytest.mark.parametrize("stored_price", ["1,234.56", "invalid"])
def test_history_reports_invalid_legacy_number_without_guessing_a_value(app_test, stored_price):
    from contextlib import closing
    from core.database import db

    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10, 80, 0.125)
    with closing(db.get_personal_connection()) as conn:
        conn.execute("UPDATE dividends SET unit_price=?", (stored_price,))
        conn.commit()
    revision = AssetService.get_local_projection_revision()
    app = app_test.from_function(_history_screen, default_timeout=30).run()
    assert not app.exception
    assert app.warning[0].value == "Há um valor numérico inválido no histórico da carteira."
    assert AssetService.get_local_projection_revision() == revision


@pytest.mark.parametrize("detailed", [False, True])
def test_manual_gross_jcp_saves_the_net_total(app_test, detailed):
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 300, 20)
    app = app_test.from_function(_manual_screen, default_timeout=30).run()
    widget(app, "selectbox", "Tipo de Lançamento").select("JCP (Recebimento)").run()
    assert widget(app, "number_input", "IRRF (%)").value == 17.5
    if detailed:
        widget(app, "radio", "Informar provento por").set_value("Quantidade e valor unitário").run()
        widget(app, "number_input", "Valor unitário do provento (R$)").set_value(.018974809).run()
    else:
        widget(app, "number_input", "Valor total bruto (R$)").set_value(5.69).run()
    assert any(r"Líquido: R\$ 4,69" in item.value for item in app.caption)
    widget(app, "button", "Registrar Lançamento").click().run()
    assert not app.exception
    payment = AssetService.get_dividend_payments()[0]
    assert payment["total_value"] == 4.69
    if detailed:
        assert payment["unit_price"] == pytest.approx(4.69 / 300)


@pytest.mark.parametrize("total_override", [None, 9.25])
def test_manual_receipt_records_explicit_quantity_and_unit_value(app_test, total_override):
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 100, 20)
    app = app_test.from_function(_manual_screen, default_timeout=30).run()
    widget(app, "selectbox", "Tipo de Lançamento").select("JCP (Recebimento)").run()
    widget(app, "radio", "Valor informado do JCP").set_value("Valor líquido").run()
    widget(app, "radio", "Informar provento por").set_value("Quantidade e valor unitário").run()
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value == 100
    widget(app, "number_input", "Quantidade de ações remuneradas").set_value(80).run()
    widget(app, "number_input", "Valor unitário do provento (R$)").set_value(0.125).run()
    if total_override is not None:
        widget(app, "checkbox", "Ajustar valor total recebido").check().run()
        widget(app, "number_input", "Valor Total Recebido (R$)").set_value(total_override).run()
    widget(app, "button", "Registrar Lançamento").click().run()
    assert not app.exception
    assert not app.error
    payment = AssetService.get_dividend_payments()[0]
    assert payment["quantity"] == 80
    assert payment["unit_price"] == 0.125
    assert payment["total_value"] == (10 if total_override is None else total_override)
    activity = AssetService.get_portfolio_activity().iloc[0]
    assert activity["quantity_status"] == "reported"


@pytest.mark.parametrize("entry_type", [
    "Dividendo (Recebimento)", "JCP (Recebimento)", "Rendimento (FII/Outros)",
])
def test_manual_receipt_suggests_current_holding_regardless_of_payment_date(app_test, entry_type):
    import datetime

    today = datetime.date.today()
    AssetService.add_transaction("BBAS3", (today - datetime.timedelta(days=3)).isoformat(), "BUY", 100, 20)
    AssetService.add_transaction("BBAS3", (today - datetime.timedelta(days=2)).isoformat(), "SELL", 20, 21)
    AssetService.add_transaction("BBAS3", (today - datetime.timedelta(days=1)).isoformat(), "BUY", 5, 0)
    AssetService.add_transaction("BBAS3", (today + datetime.timedelta(days=1)).isoformat(), "BUY", 50, 20)
    app = app_test.from_function(_manual_screen, default_timeout=30).run()
    widget(app, "selectbox", "Tipo de Lançamento").select(entry_type).run()
    if "JCP" in entry_type:
        widget(app, "radio", "Valor informado do JCP").set_value("Valor líquido").run()
    widget(app, "date_input", "Data do Negócio/Pagamento").set_value(today - datetime.timedelta(days=10)).run()
    widget(app, "radio", "Informar provento por").set_value("Quantidade e valor unitário").run()
    assert not app.exception
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value == 85
    widget(app, "number_input", "Valor unitário do provento (R$)").set_value(0.2).run()
    widget(app, "button", "Registrar Lançamento").click().run()
    assert not app.exception
    receipt = AssetService.get_dividend_payments()[0]
    assert receipt["quantity"] == 85
    assert receipt["total_value"] == 17


def test_manual_receipt_refreshes_quantity_for_selected_asset_and_preserves_user_input(app_test, monkeypatch):
    import datetime
    from core.utils.market_data import MarketData

    monkeypatch.setattr("views.components.manual_entry.MarketData.load_assets_catalog", lambda: MarketData.load_assets_catalog())

    day = datetime.date.today().isoformat()
    AssetService.add_transaction("BBAS3", day, "BUY", 100, 20)
    AssetService.add_transaction("CXSE3", day, "BUY", 40, 10)
    app = app_test.from_function(_manual_catalog_screen, default_timeout=30).run()
    widget(app, "selectbox", "Tipo de Lançamento").select("JCP (Recebimento)").run()
    widget(app, "radio", "Informar provento por").set_value("Quantidade e valor unitário").run()
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value is None
    widget(app, "selectbox", "Selecione o Ativo").select("BBAS3 - Banco do Brasil").run()
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value == 100
    widget(app, "number_input", "Quantidade de ações remuneradas").set_value(80).run()
    widget(app, "number_input", "Valor unitário do provento (R$)").set_value(0.125).run()
    AssetService.add_transaction("BBAS3", day, "BUY", 20, 20)
    app.run()
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value == 80
    widget(app, "selectbox", "Selecione o Ativo").select("CXSE3 - Caixa Seguridade").run()
    assert not app.exception
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value == 40


def test_manual_receipt_keeps_quantity_empty_without_a_current_holding(app_test):
    app = app_test.from_function(_manual_screen, default_timeout=30).run()
    widget(app, "selectbox", "Tipo de Lançamento").select("JCP (Recebimento)").run()
    widget(app, "radio", "Informar provento por").set_value("Quantidade e valor unitário").run()
    assert not app.exception
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value is None


def test_manual_receipt_allows_manual_quantity_when_current_holding_lookup_fails(app_test, monkeypatch):
    def fail(*args):
        raise RuntimeError("unavailable")

    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 100, 20)
    monkeypatch.setattr(AssetService, "get_current_share_quantity", fail)
    app = app_test.from_function(_manual_screen, default_timeout=30).run()
    widget(app, "selectbox", "Tipo de Lançamento").select("JCP (Recebimento)").run()
    widget(app, "radio", "Informar provento por").set_value("Quantidade e valor unitário").run()
    assert not app.exception
    assert widget(app, "number_input", "Quantidade de ações remuneradas").value is None
    assert any("Não foi possível consultar a posição atual" in item.value for item in app.caption)
    widget(app, "number_input", "Quantidade de ações remuneradas").set_value(80).run()
    widget(app, "number_input", "Valor unitário do provento (R$)").set_value(0.125).run()
    widget(app, "button", "Registrar Lançamento").click().run()
    assert not app.exception
    assert AssetService.get_dividend_payments()[0]["quantity"] == 80


def test_editing_explicit_quantity_recalculates_dividend_total(app_test, movement_table):
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10, 80, 0.125)
    app = app_test.from_function(_history_screen, default_timeout=30).run()
    movement_table.send("begin", "dividend:1")
    app.run()
    values = dict(movement_table.data["rows"][0]["values"], quantity=100, total_value=None)
    movement_table.send("save", "dividend:1", values)
    app.run()
    assert not app.exception
    assert not app.error
    assert AssetService.get_dividend_payments()[0]["total_value"] == 12.5


def test_stale_editor_keeps_draft_and_reports_conflict(app_test, movement_table):
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    app = app_test.from_function(_history_screen, default_timeout=30).run()
    movement_table.send("begin", "transaction:1")
    app.run()
    original = dict(movement_table.data["rows"][0]["values"])
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10)
    movement_table.send("save", "transaction:1", dict(original, quantity=15))
    app.run()
    assert not app.exception
    assert "carteira mudou" in movement_table.data["response"]["message"]
    transaction = AssetService.get_portfolio_activity().query("event == 'Compra'").iloc[0]
    assert transaction["quantity"] == 10


def test_switching_portfolio_discards_editor_drafts_and_success_notice(monkeypatch):
    import streamlit as st
    from core.utils.session import SessionManager

    state = {
        "active_db": "first.db",
        "movement_editor_first.db_generation_draft": {"ticker": "BBAS3"},
        "movement_editor_first.db_generation_field_quantity": 15,
        "movement_edit_success": True,
    }
    monkeypatch.setattr(st, "session_state", state)
    assert SessionManager.switch_portfolio("second.db")
    assert state == {"active_db": "second.db"}
