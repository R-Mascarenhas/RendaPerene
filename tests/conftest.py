import pytest


@pytest.fixture
def movement_table(monkeypatch):
    """Test adapter for the public table renderer; browser tests cover its controls."""
    from types import SimpleNamespace
    import pandas as pd
    import streamlit as st

    capture = SimpleNamespace(data=None, event=None, sequence=0)

    def send(kind, row_key, values=None):
        capture.sequence += 1
        capture.event = {
            "instance": capture.data["instance"], "sequence": capture.sequence,
            "kind": kind, "row_key": row_key, "values": values,
        }

    def render(data, key):
        capture.data = data
        labels = {"date": "Data", "event": "Evento", "ticker": "Ticker", "quantity": "Quantidade",
                  "unit_price": "Valor unitário", "fees": "Taxas", "total_value": "Valor"}
        frame = pd.DataFrame([{labels[key]: value for key, value in row["display"].items()}
                              for row in data["rows"]])
        st.dataframe(frame.style)
        event = capture.event
        capture.event = None
        return {"action": event}

    capture.send = send
    monkeypatch.setattr("views.components.movement_editor.render_movement_table", render)
    return capture

from core.daos.assets_catalog_dao import AssetsCatalogDAO
from core.daos.planning_dao import PlanningDAO
from core.daos.portfolio_dao import PortfolioDAO
from core.database import DatabaseManager, db
from core.utils.market_data import MarketData


@pytest.fixture(autouse=True)
def mock_db(monkeypatch, tmp_path):
    test_database = tmp_path / "test_portfolio.db"
    test_catalog = tmp_path / "test_assets.csv"
    test_db = DatabaseManager(test_database)
    test_db.init_personal_db()

    # Write a clean mock assets.csv for the tests
    test_csv_content = (
        "CÓDIGO,NOME,IMAGEM,CNPJ,SETOR ECONÔMICO,SUBSETOR ,SEGMENTO / ADM / PAÍS,TIPO,SEGMENTO\n"
        "BBAS3,Banco do Brasil,https://...,00.000.000/0001-91,Financeiro,Intermediários,Bancos,Ação,Bancos\n"
        "CXSE3,Caixa Seguridade,https://...,00.000.000/0001-92,Seguridade,Seguros,Seguridade,Ação,Seguros\n"
    )
    test_catalog.write_text(test_csv_content, encoding="utf-8-sig")
    catalog_repo = AssetsCatalogDAO(test_catalog)
    original_load_assets_catalog = MarketData.load_assets_catalog
    original_get_price_on_date = MarketData.get_price_on_date

    def mock_load_catalog():
        return catalog_repo.load_catalog()

    # Redirect global db instance to use the test database
    monkeypatch.setattr(db, "get_personal_connection", test_db.get_personal_connection)
    monkeypatch.setattr(db, "get_personal_database_path", test_db.get_personal_database_path)
    monkeypatch.setattr(MarketData, "load_assets_catalog", mock_load_catalog)
    monkeypatch.setattr(MarketData, "get_price_on_date", lambda *args: None)

    # Wire default test adapters at the test environment composition edge
    from services.assets_service import AssetService
    from services.portfolio_read_service import PortfolioReadService
    from services.goals_service import GoalService
    from services.market_analysis_service import MarketAnalysisService
    from services.planning_service import SimulationService
    from services.share_quantity_goal_service import ShareQuantityGoalService
    from core.utils.b3_parser import B3ExcelParserAdapter

    portfolio_repo = PortfolioDAO()
    market_analysis = MarketAnalysisService(MarketData, portfolio_repo)
    class PortfolioMarketFake:
        def get_batch_quotes(self, tickers):
            return {}

        def prefetch_tickers(self, tickers):
            pass

        def get_ticker_market_analysis(self, ticker, target_yield_pct=6.0):
            return {}

    PortfolioReadService.set_adapters(
        repository=portfolio_repo,
        quotes=PortfolioMarketFake(),
        analysis=PortfolioMarketFake(),
        catalog=MarketData,
    )
    AssetService.set_adapters(
        portfolio_repo=portfolio_repo,
        market_data_api=MarketData,
        market_analysis_api=market_analysis,
        excel_parser=B3ExcelParserAdapter(),
        read_provider=PortfolioReadService.get_default(),
    )
    SimulationService.set_adapters(portfolio_provider=PortfolioReadService.get_default())
    GoalService.set_adapters(
        settings_repo=PlanningDAO(),
        portfolio_provider=PortfolioReadService.get_default(),
        planning_provider=SimulationService.get_default(),
    )
    ShareQuantityGoalService.set_adapters(
        goal_repo=PlanningDAO(),
        settings_repo=PlanningDAO(),
        portfolio_provider=PortfolioReadService.get_default(),
        market_analysis_api=market_analysis,
        planning_provider=SimulationService.get_default(),
    )

    # Each test owns its background cache; no job may outlive monkeypatched sources.
    from core.background_market_data import BackgroundMarketData
    from core.market_data_cache import MarketDataCache
    import views.cached_market_data as cached_market_data

    monkeypatch.setitem(cached_market_data._cache_configuration, "path", None)

    background_instances = []

    def get_test_background_market_data():
        if not background_instances:
            background_instances.append(BackgroundMarketData(MarketData, MarketDataCache()))
        return background_instances[0]

    monkeypatch.setattr(cached_market_data, "get_background_market_data", get_test_background_market_data)

    yield {
        "catalog_path": test_catalog,
        "database_path": test_database,
        "original_load_assets_catalog": original_load_assets_catalog,
        "original_get_price_on_date": original_get_price_on_date,
    }
    for background in background_instances:
        try:
            assert background.cache.wait_idle(10), "Background source did not finish before test teardown"
        finally:
            background.cache.close()
