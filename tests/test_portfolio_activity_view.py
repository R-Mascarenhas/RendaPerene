import pandas as pd
import pytest
import streamlit as st

from services.assets_service import AssetService


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("kind", ["DIVIDEND", "JCP", "YIELD"])
def test_receivable_activity_keeps_received_event_color(monkeypatch, theme, kind):
    import datetime

    from core.dividends import payment_event_label
    from views.components.chart_theme import ChartThemeAdapter
    from views.components.portfolio_activity import style_activity_row

    monkeypatch.setattr(ChartThemeAdapter, "current_theme_type", lambda: theme)
    today = datetime.date(2026, 1, 10)
    received = payment_event_label(kind, "2026-01-01", today)
    receivable = payment_event_label(kind, "2026-01-20", today)
    received_row = pd.Series({"Evento": received, "Ticker": "ABCD3"})
    receivable_row = pd.Series({"Evento": receivable, "Ticker": "ABCD3"})

    assert receivable.endswith(" - a receber")
    assert style_activity_row(receivable_row) == style_activity_row(received_row)


def test_activity_table_formats_values_and_empty_state(monkeypatch, movement_table):
    from views.components.portfolio_activity import PortfolioActivityWidget

    tables, messages = [], []
    monkeypatch.setattr(st, "subheader", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "caption", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "button", lambda *args, **kwargs: False)
    monkeypatch.setattr(st, "dataframe", lambda data, **kwargs: tables.append(data.data))
    monkeypatch.setattr(st, "info", messages.append)
    widget = PortfolioActivityWidget()
    widget.render()
    assert messages == ["Nenhuma movimentação registrada nesta carteira."]
    assert not tables

    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20, 2)
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 12)
    widget.render(limit=None)
    assert tables[0]["Data"].tolist() == ["02/01/2026", "01/01/2026"]
    assert tables[0]["Valor"].tolist() == ["R$ 12,00", "R$ 202,00"]
    assert tables[0]["Quantidade"].tolist() == ["10 (estimada)", "10"]


def test_activity_read_error_does_not_claim_empty_history(monkeypatch):
    from views.components.portfolio_activity import PortfolioActivityWidget

    messages, empty = [], []
    def fail(*args, **kwargs):
        raise RuntimeError("private database details")

    monkeypatch.setattr(AssetService, "get_portfolio_activity", fail)
    monkeypatch.setattr(st, "subheader", lambda *args, **kwargs: None)
    monkeypatch.setattr(st, "button", lambda *args, **kwargs: False)
    monkeypatch.setattr(st, "error", messages.append)
    monkeypatch.setattr(st, "info", empty.append)
    PortfolioActivityWidget().render()
    assert messages == ["Não foi possível carregar as movimentações. Tente novamente."]
    assert not empty


def test_dashboard_shows_activity_without_current_positions(monkeypatch):
    from views.dashboard_view import DashboardView
    from views.components.portfolio_activity import PortfolioActivityWidget
    from views.components.annual_planning import AnnualPlanningWidget
    from views.components.accumulation_goals import AccumulationGoalProgressWidget
    from views.components.charts import DashboardCharts
    from services.portfolio_read_service import PortfolioReadService
    from core.portfolio_read import PortfolioOverview

    rendered = []
    monkeypatch.setattr(PortfolioReadService, "read_portfolio", lambda **kw: PortfolioOverview(pd.DataFrame(), {}, pd.DataFrame(), {}, pd.DataFrame(), ()))
    monkeypatch.setattr(AnnualPlanningWidget, "render", lambda *args: None)
    monkeypatch.setattr(AccumulationGoalProgressWidget, "render", lambda *args: None)
    monkeypatch.setattr(DashboardCharts, "render_annual_dividends_chart", lambda *args: rendered.append("annual_dividends"))
    monkeypatch.setattr(DashboardCharts, "render_dividend_growth_chart", lambda *args: rendered.append("dividend_growth"))
    monkeypatch.setattr(PortfolioActivityWidget, "render", lambda *args, **kwargs: rendered.append(True))
    DashboardView().render()
    assert rendered == ["annual_dividends", "dividend_growth", True]


def test_dashboard_displays_receipts_after_all_positions_are_sold():
    from streamlit.testing.v1 import AppTest

    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 10, 20)
    AssetService.add_dividend("BBAS3", "2026-02-01", "DIVIDEND", 80)
    AssetService.add_transaction("BBAS3", "2026-03-01", "SELL", 10, 25)
    app = AppTest.from_string('''
import datetime
from contextlib import ExitStack
from unittest.mock import patch
from services.portfolio_read_service import PortfolioReadService
from views.dashboard_view import DashboardView
read_portfolio = PortfolioReadService.read_portfolio
with ExitStack() as stack:
    stack.enter_context(patch.object(
        PortfolioReadService, "read_portfolio",
        side_effect=lambda **kwargs: read_portfolio(
            today_date=datetime.date(2026, 12, 1), **kwargs
        ),
    ))
    for target in (
        "views.components.annual_planning.AnnualPlanningWidget.render",
        "views.components.accumulation_goals.AccumulationGoalProgressWidget.render",
        "views.components.charts.DashboardCharts.render",
        "views.components.portfolio_activity.PortfolioActivityWidget.render",
    ):
        stack.enter_context(patch(target))
    stack.enter_context(patch(
        "services.planning_service.SimulationService.get_current_simulation", return_value=None
    ))
    DashboardView().render()
''').run(timeout=30)

    assert not app.exception
    metrics = {metric.label: metric.value for metric in app.metric}
    from core.strings import LABEL_DIVIDENDS_TOTAL, LABEL_DIVIDENDS_L12M, LABEL_DIVIDENDS_YTD
    for label in (LABEL_DIVIDENDS_TOTAL, LABEL_DIVIDENDS_L12M, LABEL_DIVIDENDS_YTD):
        assert metrics[label] == "R$ 80,00"


def test_recent_history_button_opens_operations_and_all_events(movement_table):
    from streamlit.testing.v1 import AppTest

    for day in range(1, 13):
        AssetService.add_dividend("BBAS3", f"2026-01-{day:02}", "DIVIDEND", 12)

    app = AppTest.from_string('''
import streamlit as st
from unittest.mock import patch
from core.constants import WIDGET_MAIN_NAVIGATION
from core.strings import TAB_DASHBOARD, TAB_ASSETS, TAB_PLANNING
from views.assets_view import AssetsView
from views.operations_view import OperationsView
from views.components.portfolio_activity import PortfolioActivityWidget

selected = st.segmented_control(
    "Navegação Principal", [TAB_DASHBOARD, TAB_ASSETS, TAB_PLANNING],
    default=TAB_DASHBOARD, key=WIDGET_MAIN_NAVIGATION,
)
if selected == TAB_DASHBOARD:
    PortfolioActivityWidget().render()
elif selected == TAB_ASSETS:
    with patch.object(OperationsView, "_render_unified_manual_form"), \\
         patch.object(OperationsView, "_render_b3_import_zone"), \\
         patch.object(OperationsView, "_render_pending_costs"):
        AssetsView().render()
''').run(timeout=15)

    assert not app.exception
    assert len(app.dataframe[0].value) == 10
    app.button(key="open_operations_history").click().run(timeout=15)
    assert not app.exception
    assert app.subheader[0].value == "Histórico de movimentações"
    assert len(app.dataframe[0].value) == 12
    assert app.dataframe[0].value.iloc[0]["Data"] == "12/01/2026"


def test_activity_table_shows_pending_cost_instead_of_zero(monkeypatch, movement_table):
    from views.components.portfolio_activity import PortfolioActivityWidget

    AssetService.process_b3_import(pd.DataFrame([{
        "Data": "01/01/2026", "Movimentação": "Aquisição", "Produto": "BBAS3",
        "Quantidade": 10, "Preço unitário": 0, "Valor da Operação": 0,
        "Entrada/Saída": "Crédito",
    }]))
    tables = []
    monkeypatch.setattr(st, "dataframe", lambda data, **kwargs: tables.append(data.data))
    PortfolioActivityWidget().render(limit=None)
    assert tables[0].iloc[0]["Valor"] == "Custo pendente"


def test_receipt_table_distinguishes_reported_estimated_and_unknown_quantities(monkeypatch, movement_table):
    from views.components.portfolio_activity import PortfolioActivityWidget

    AssetService.process_b3_import(pd.DataFrame([{
        "Data": "01/01/2026", "Movimentação": "Dividendo", "Produto": "BBAS3",
        "Quantidade": 0.5, "Preço unitário": 20, "Valor da Operação": 10,
        "Entrada/Saída": "Crédito",
    }]))
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10, unit_price=0.125)
    AssetService.add_dividend("CXSE3", "2026-01-03", "YIELD", 10)
    tables = []
    monkeypatch.setattr(st, "dataframe", lambda data, **kwargs: tables.append(data.data))
    PortfolioActivityWidget().render(limit=None)
    assert tables[0]["Quantidade"].tolist() == ["—", "80 (estimada)", "0,5"]
    estimated = next(row for row in movement_table.data["rows"] if row["display"]["event"] == "JCP")
    assert estimated["values"]["quantity"] is None
    imported = next(row for row in movement_table.data["rows"] if row["display"]["quantity"] == "0,5")
    assert not imported["editable"]
