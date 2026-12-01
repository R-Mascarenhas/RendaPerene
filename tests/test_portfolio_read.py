import datetime

import pandas as pd
import pytest

from core.daos.portfolio_dao import PortfolioDAO
from core.strings import DISPLAY_ADJ_PRICE, DISPLAY_AVG_PRICE, DISPLAY_YOC, DISPLAY_YOC_12
from core.utils.market_data import MarketData
from services.assets_service import AssetService
from services.portfolio_read_service import PortfolioReadService


class FakeQuotes:
    def get_batch_quotes(self, tickers):
        return {ticker: 30.0 for ticker in tickers}


class FakeAnalysis:
    def prefetch_tickers(self, tickers):
        pass

    def get_ticker_market_analysis(self, ticker, target_yield_pct=6.0):
        return {"current_price": 30.0, "ceiling_price": 40.0}


def reader():
    return PortfolioReadService(PortfolioDAO(), FakeQuotes(), FakeAnalysis(), MarketData)


def test_dividend_growth_compares_nonoverlapping_windows_and_includes_sold_assets(monkeypatch):
    remote_calls = []
    monkeypatch.setattr(
        FakeQuotes, "get_ticker_market_snapshot",
        lambda *args: remote_calls.append(args) or {}, raising=False,
    )
    AssetService.add_transaction("BBAS3", "2022-01-01", "BUY", 10, 20)
    AssetService.add_transaction("BBAS3", "2023-01-01", "SELL", 10, 20)
    for ticker, date, kind, value in [
        ("BBAS3", "2022-06-30", "DIVIDEND", 999),  # Before both windows.
        ("BBAS3", "2023-06-30", "DIVIDEND", 100),  # Previous window ends.
        ("BBAS3", "2023-07-01", "JCP", 50),  # Current window starts.
        ("BBAS3", "2024-06-10", "YIELD", 80),
        ("BBAS3", "2024-06-30", "DIVIDEND", 20),  # Included future payment this month.
        ("BBAS3", "2024-07-01", "DIVIDEND", 999),  # Excluded next month.
        ("CXSE3", "2023-01-01", "DIVIDEND", 100),
        ("CXSE3", "2024-01-01", "DIVIDEND", 50),
        ("ITSA4", "2023-01-01", "DIVIDEND", 100),
        ("WEGE3", "2024-01-01", "DIVIDEND", 100),
    ]:
        AssetService.add_dividend(ticker, date, kind, value)

    result = reader().read_dividend_growth(today_date=datetime.date(2024, 6, 10))
    rows = result.by_ticker.set_index("ticker")
    assert result.current_total == 300
    assert result.previous_total == 300
    assert result.growth_pct == 0
    assert result.by_ticker["ticker"].tolist() == ["ITSA4", "CXSE3", "WEGE3", "BBAS3"]
    assert rows["participation_pct"].sum() == pytest.approx(100)
    assert rows.loc["BBAS3", "growth_pct"] == 50
    assert rows.loc["CXSE3", "growth_pct"] == -50
    assert rows.loc["ITSA4", "growth_pct"] == -100
    assert pd.isna(rows.loc["WEGE3", "growth_pct"])
    assert remote_calls == []


@pytest.mark.parametrize("period", ["empty", "previous", "current", "future"])
def test_dividend_growth_handles_missing_receipts_and_comparison_base(period):
    dates = {"previous": "2023-01-01", "current": "2024-01-01", "future": "2025-01-01"}
    if period in dates:
        AssetService.add_dividend("BBAS3", dates[period], "DIVIDEND", 100)
    result = reader().read_dividend_growth(today_date=datetime.date(2024, 6, 10))
    assert result.current_total == (100 if period == "current" else 0)
    assert result.growth_pct == (-100 if period == "previous" else None)
    assert result.by_ticker.empty == (period in ("empty", "future"))
    if period == "previous":
        assert result.by_ticker["participation_pct"].tolist() == [0]


def test_dividend_growth_leap_day_uses_calendar_months():
    AssetService.add_dividend("BBAS3", "2022-02-28", "DIVIDEND", 999)
    AssetService.add_dividend("BBAS3", "2023-02-28", "DIVIDEND", 100)
    AssetService.add_dividend("BBAS3", "2023-03-01", "DIVIDEND", 125)
    result = reader().read_dividend_growth(today_date=datetime.date(2024, 2, 29))
    assert result.previous_total == 100
    assert result.current_total == 125
    assert result.growth_pct == 25


def test_dividend_growth_uses_whole_months_and_rolls_over_in_january():
    for date, value in [
        ("2024-01-01", 100),
        ("2024-12-31", 100),
        ("2025-01-01", 150),
        ("2025-12-31", 150),
        ("2026-01-01", 999),
    ]:
        AssetService.add_dividend("BBAS3", date, "DIVIDEND", value)

    reads = reader()
    for day in (1, 18, 31):
        result = reads.read_dividend_growth(today_date=datetime.date(2025, 12, day))
        assert result.current_total == 300
        assert result.previous_total == 200
        assert result.growth_pct == 50
    january = reads.read_dividend_growth(today_date=datetime.date(2026, 1, 1))
    assert january.current_total == 1149
    assert january.previous_total == 250


def test_annual_dividends_preserve_sold_assets_gaps_and_payment_cutoff():
    AssetService.add_transaction("BBAS3", "2022-04-01", "BUY", 10, 20)
    AssetService.add_dividend("BBAS3", "2022-05-01", "DIVIDEND", 80.25)
    AssetService.add_dividend("BBAS3", "2022-06-01", "JCP", 19.75)
    AssetService.add_transaction("BBAS3", "2023-01-01", "SELL", 10, 25)
    AssetService.add_dividend("CXSE3", "2024-06-10", "YIELD", 150.5)
    AssetService.add_dividend("CXSE3", "2024-06-11", "DIVIDEND", 999)
    AssetService.add_dividend("CXSE3", "2025-01-01", "DIVIDEND", 999)

    result = reader().read_annual_dividends(today_date=datetime.date(2024, 6, 10))

    assert result.to_dict("list") == {
        "year": [2022, 2023, 2024],
        "received_dividends": [100, 0, 150.5],
    }


@pytest.mark.parametrize("sold_quantity", [5, 10])
def test_summary_preserves_receipts_after_partial_or_total_sale(sold_quantity):
    AssetService.add_transaction("BBAS3", "2023-01-01", "BUY", 10, 20)
    AssetService.add_dividend("BBAS3", "2023-11-30", "DIVIDEND", 10)
    AssetService.add_dividend("BBAS3", "2023-12-02", "JCP", 20)
    AssetService.add_dividend("BBAS3", "2024-06-01", "DIVIDEND", 30)
    AssetService.add_transaction("BBAS3", "2024-07-01", "SELL", sold_quantity, 25)
    AssetService.add_transaction("CXSE3", "2024-01-01", "BUY", 10, 20)
    AssetService.add_dividend("CXSE3", "2024-12-01", "YIELD", 40)
    AssetService.add_dividend("BBAS3", "2024-12-02", "DIVIDEND", 999)

    reads = reader()
    portfolio = reads.read_portfolio(today_date=datetime.date(2024, 12, 1))
    assert portfolio.summary["total_dividends"] == 100
    assert portfolio.summary["l12m_dividends"] == 90
    assert portfolio.summary["ytd_dividends"] == 70
    assert reads.read_annual_dividends(today_date=datetime.date(2024, 12, 1)).iloc[-1][
        "received_dividends"
    ] == portfolio.summary["ytd_dividends"]
    assert portfolio.summary["total_equity"] == (20 - sold_quantity) * 30
    assert portfolio.summary["overall_yoc"] == pytest.approx(
        23.333333333333 if sold_quantity == 5 else 20
    )
    assert portfolio.summary["overall_l12m_yoc"] == pytest.approx(
        21.666666666667 if sold_quantity == 5 else 20
    )


@pytest.mark.parametrize("with_transactions", [False, True])
def test_summary_preserves_receipts_without_open_positions(with_transactions):
    if with_transactions:
        AssetService.add_transaction("BBAS3", "2023-01-01", "BUY", 10, 20)
        AssetService.add_transaction("BBAS3", "2024-07-01", "SELL", 10, 25)
    AssetService.add_dividend("BBAS3", "2023-11-30", "DIVIDEND", 10)
    AssetService.add_dividend("BBAS3", "2023-12-02", "JCP", 20)
    AssetService.add_dividend("BBAS3", "2024-06-01", "DIVIDEND", 30)
    AssetService.add_dividend("BBAS3", "2024-12-02", "DIVIDEND", 999)
    portfolio = reader().read_portfolio(today_date=datetime.date(2024, 12, 1))

    assert portfolio.positions.empty
    assert portfolio.summary["total_dividends"] == 60
    assert portfolio.summary["l12m_dividends"] == 50
    assert portfolio.summary["ytd_dividends"] == 30
    assert portfolio.summary["total_equity"] == 0
    assert portfolio.summary["total_invested"] == 0
    assert not portfolio.summary["ratios_available"]
    assert pd.isna(portfolio.summary["overall_yoc"])
    assert pd.isna(portfolio.summary["overall_l12m_yoc"])


def test_summary_respects_start_date_and_payment_day_without_a_write():
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20)
    AssetService.add_dividend("BBAS3", "2023-12-02", "JCP", 20)
    AssetService.add_dividend("BBAS3", "2024-06-01", "DIVIDEND", 30)
    AssetService.add_dividend("BBAS3", "2024-12-02", "DIVIDEND", 40)
    reads = reader()
    before = reads.read_portfolio(
        today_date=datetime.date(2024, 12, 1), start_date="2024-01-01"
    )
    after = reads.read_portfolio(
        today_date=datetime.date(2024, 12, 2), start_date="2024-01-01"
    )
    for name in ("total_dividends", "l12m_dividends", "ytd_dividends"):
        assert before.summary[name] == 30
        assert after.summary[name] == 70


@pytest.mark.parametrize("records", ["empty", "future", "dividends", "pending", "transactions"])
def test_annual_dividends_do_not_require_positions_or_known_costs(records):
    if records == "future":
        AssetService.add_transaction("BBAS3", "2025-01-01", "BUY", 10, 20)
        AssetService.add_dividend("BBAS3", "2025-02-01", "DIVIDEND", 80)
    elif records == "dividends":
        AssetService.add_dividend("BBAS3", "2024-01-01", "DIVIDEND", 80)
    elif records == "transactions":
        AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20)
    elif records == "pending":
        AssetService.process_b3_import(pd.DataFrame([{
            "Movimentação": "Aquisição", "Data": "02/01/2024", "Produto": "BBAS3",
            "Quantidade": 100, "Preço unitário": None, "Valor da Operação": None,
            "Entrada/Saída": "Crédito",
        }]))
        AssetService.add_dividend("BBAS3", "2024-02-01", "DIVIDEND", 80)

    result = reader().read_annual_dividends(today_date=datetime.date(2024, 6, 10))

    if records in ("empty", "future"):
        assert result.empty
    else:
        assert result.to_dict("list") == {
            "year": [2024], "received_dividends": [0 if records == "transactions" else 80],
        }


def test_portfolio_replays_fees_sales_split_and_group_into_one_read():
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20, 10)
    AssetService.add_transaction("BBAS3", "2024-02-01", "SELL", 2, 25, 1)
    AssetService.add_transaction("BBAS3", "2024-03-01", "BUY", 8, 0)
    AssetService.add_transaction("BBAS3", "2024-04-01", "GROUP", 4, 0)
    result = reader().read_portfolio(today_date=datetime.date(2024, 6, 1))
    position = result.positions.iloc[0]
    assert position["quantity"] == 4
    assert position["average_price"] == pytest.approx(42)
    assert position["invested_amount"] == pytest.approx(168)
    assert position["current_value"] == 120
    assert result.summary["total_equity"] == 120
    assert not result.holdings.empty


@pytest.mark.parametrize("sold_quantity, pending", [(40, True), (100, False)])
def test_pending_cost_flags_follow_the_remaining_position_after_repurchase(
    sold_quantity, pending
):
    AssetService.process_b3_import(pd.DataFrame([{
        "Movimentação": "Aquisição",
        "Data": "02/01/2024",
        "Produto": "BBAS3",
        "Quantidade": 100,
        "Preço unitário": None,
        "Valor da Operação": None,
        "Entrada/Saída": "Crédito",
    }]))
    AssetService.add_transaction("BBAS3", "2024-01-03", "SELL", sold_quantity, 25)
    AssetService.add_transaction("BBAS3", "2024-01-04", "BUY", 5, 20)

    reads = reader()
    planning = reads.read_planning()
    portfolio = reads.read_portfolio()
    expected_tickers = ("BBAS3",) if pending else ()
    assert planning.pending_tickers == expected_tickers
    assert portfolio.pending_tickers == expected_tickers
    assert bool(planning.positions.iloc[0]["cost_pending"]) == pending
    assert bool(portfolio.positions.iloc[0]["cost_pending"]) == pending
    assert portfolio.summary["cost_pending"] == pending
    if pending:
        assert pd.isna(portfolio.summary["overall_return"])
        assert portfolio.holdings.iloc[0][DISPLAY_AVG_PRICE] == "Custo pendente"
    else:
        assert portfolio.positions.iloc[0]["quantity"] == 5
        assert portfolio.positions.iloc[0]["average_price"] == 20
        assert portfolio.summary["overall_return"] == pytest.approx(50)
        assert portfolio.holdings.iloc[0][DISPLAY_AVG_PRICE] == "R$ 20,00"
    assert len(AssetService.get_pending_costs()) == 1


def test_asset_receipts_and_planning_share_historical_ledger_rules():
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20, 10)
    AssetService.add_transaction("BBAS3", "2024-02-01", "BUY", 10, 0)
    AssetService.add_dividend("BBAS3", "2024-03-01", "DIVIDEND", 40)
    AssetService.add_dividend("BBAS3", "2024-04-01", "JCP", 15, quantity=5, unit_price=3)
    reads = reader()
    asset = reads.read_asset("BBAS3")
    assert asset.dividend_details["Unitário"].tolist() == [3, 2]
    assert asset.annual_dividends["2024"]["total_paid_per_share"] == 5
    assert asset.position["adjusted_price"] == pytest.approx(7.75)
    planning = reads.read_planning(start_date="2024-02-01", year=2024, quantity_date="2024-03-01")
    assert planning.prior_invested == 210
    assert planning.quantities["BBAS3"] == 20
    assert planning.ytd_contributions == 210
    history = reads.read_history("2024-01-01")
    assert history.evolution.iloc[-1]["cumulative_dividends"] == 55
    assert history.evolution.iloc[-1]["cumulative_invested"] == 210


def test_partial_sale_preserves_adjusted_price_and_yoc_of_remaining_shares():
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 100, 20)
    AssetService.add_dividend("BBAS3", "2024-02-01", "DIVIDEND", 400)
    reads = reader()
    date = datetime.date(2024, 6, 1)
    before = reads.read_asset("BBAS3", today_date=date).position
    AssetService.add_transaction("BBAS3", "2024-03-01", "SELL", 90, 30)
    after = reads.read_asset("BBAS3", today_date=date).position
    assert before["adjusted_price"] == 16
    assert after["adjusted_price"] == pytest.approx(before["adjusted_price"])
    assert after["monthly_l12m_yoc"] == pytest.approx(before["monthly_l12m_yoc"])
    portfolio = reads.read_portfolio(today_date=date)
    assert portfolio.positions.iloc[0]["total_yoc"] == pytest.approx(20)
    assert portfolio.positions.iloc[0]["l12m_yoc"] == pytest.approx(20)
    assert portfolio.summary["overall_yoc"] == pytest.approx(20)
    assert portfolio.summary["overall_l12m_yoc"] == pytest.approx(20)
    assert portfolio.holdings.iloc[0][DISPLAY_ADJ_PRICE] == "R$ 16,00"
    assert portfolio.holdings.iloc[0][DISPLAY_YOC] == "20.00%"
    assert portfolio.holdings.iloc[0][DISPLAY_YOC_12] == "20.00%"
    assert portfolio.summary["total_dividends"] == 400
    assert after["total_dividends"] == 400


@pytest.mark.parametrize("sold, expected_adjusted, expected_yoc", [(50, 17, 15), (100, 19, 5)])
def test_sale_then_repurchase_only_carries_dividends_of_retained_shares(
    sold, expected_adjusted, expected_yoc
):
    AssetService.add_transaction("BBAS3", "2023-01-01", "BUY", 100, 20)
    AssetService.add_dividend("BBAS3", "2023-02-01", "DIVIDEND", 400)
    AssetService.add_transaction("BBAS3", "2024-01-01", "SELL", sold, 30, 5)
    AssetService.add_transaction("BBAS3", "2024-02-01", "BUY", sold, 20)
    AssetService.add_dividend("BBAS3", "2024-03-01", "DIVIDEND", 100)
    portfolio = reader().read_portfolio(today_date=datetime.date(2024, 6, 1))
    position = portfolio.positions.iloc[0]
    assert position["adjusted_price"] == pytest.approx(expected_adjusted)
    assert position["total_yoc"] == pytest.approx(expected_yoc)
    assert position["l12m_yoc"] == pytest.approx(5)
    assert position["total_dividends"] == 500
    assert portfolio.summary["total_dividends"] == 500


def test_partial_sales_and_corporate_actions_preserve_dividend_allocation():
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 100, 20)
    AssetService.add_dividend("BBAS3", "2024-02-01", "DIVIDEND", 400)
    AssetService.add_transaction("BBAS3", "2024-03-01", "SELL", 50, 30)
    AssetService.add_transaction("BBAS3", "2024-04-01", "BUY", 50, 0)
    AssetService.add_transaction("BBAS3", "2024-05-01", "GROUP", 50, 0)
    AssetService.add_dividend("BBAS3", "2024-06-01", "DIVIDEND", 100)
    AssetService.add_transaction("BBAS3", "2024-07-01", "SELL", 25, 30)
    AssetService.add_dividend("BBAS3", "2025-01-01", "DIVIDEND", 999)
    portfolio = reader().read_portfolio(today_date=datetime.date(2024, 12, 1))
    position = portfolio.positions.iloc[0]
    assert position["quantity"] == 25
    assert position["invested_amount"] == 500
    assert position["adjusted_price"] == pytest.approx(14)
    assert position["total_yoc"] == pytest.approx(30)
    assert position["l12m_yoc"] == pytest.approx(30)
    assert position["total_dividends"] == 500


@pytest.mark.parametrize("empty_table", ["transactions", "dividends"])
@pytest.mark.parametrize("start_date", [None, "2024-01-01"])
def test_history_preserves_totals_when_one_ledger_table_has_an_empty_numeric_date_column(empty_table, start_date):
    if empty_table == "transactions":
        AssetService.add_dividend("BBAS3", "2024-03-01", "DIVIDEND", 40)
    else:
        AssetService.add_transaction("BBAS3", "2024-03-01", "BUY", 10, 20, 10)
    ledger = PortfolioDAO().load_ledger()
    getattr(ledger, empty_table)["date"] = pd.Series(dtype="float64")

    class Repository:
        def load_ledger(self):
            return ledger

    reads = PortfolioReadService(Repository(), FakeQuotes(), FakeAnalysis(), MarketData)
    history = reads.read_history(start_date)
    march = history.evolution.loc[history.evolution["month_str"] == "2024-03"].iloc[0]
    assert march["cumulative_invested"] == (0 if empty_table == "transactions" else 210)
    assert march["cumulative_dividends"] == (40 if empty_table == "transactions" else 0)
    assert march["monthly_dividend"] == (40 if empty_table == "transactions" else 0)


def test_cached_ledger_reopens_and_invalidates_after_writes(monkeypatch, tmp_path):
    import views.cached_market_data as cache

    monkeypatch.setitem(cache._cache_configuration, "path", tmp_path / "screens.db")
    repository = cache.StreamlitCachedPortfolioRepository()
    cache.StreamlitCachedPortfolioRepository._load_ledger.clear()
    reads = PortfolioReadService(repository, FakeQuotes(), FakeAnalysis(), MarketData)
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20)
    first = reads.read_portfolio()
    # Recover from disk after the in-memory Streamlit cache is lost.
    cache.StreamlitCachedPortfolioRepository._load_ledger.clear()
    original_load = repository._repository.load_ledger
    monkeypatch.setattr(repository._repository, "load_ledger", lambda: pytest.fail("disk snapshot should be reused"))
    reopened = reads.read_portfolio()
    assert reopened.summary == first.summary
    assert reopened.positions.iloc[0]["quantity"] == 10
    monkeypatch.setattr(repository._repository, "load_ledger", original_load)
    AssetService.add_transaction("BBAS3", "2024-02-01", "BUY", 5, 10)
    updated = reads.read_portfolio()
    assert updated.positions.iloc[0]["quantity"] == 15
    assert updated.summary["total_equity"] == 450
    assert first.positions.iloc[0]["quantity"] == 10


def test_history_from_reopened_disk_cache_preserves_dates_and_financial_totals(monkeypatch, tmp_path):
    import views.cached_market_data as cache

    monkeypatch.setitem(cache._cache_configuration, "path", tmp_path / "screens.db")
    repository = cache.StreamlitCachedPortfolioRepository()
    cache.StreamlitCachedPortfolioRepository._load_ledger.clear()
    reads = PortfolioReadService(repository, FakeQuotes(), FakeAnalysis(), MarketData)
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20, 10)
    AssetService.add_dividend("BBAS3", "2024-03-01", "DIVIDEND", 40)
    first = reads.read_history("2024-01-01")
    cache.StreamlitCachedPortfolioRepository._load_ledger.clear()
    monkeypatch.setattr(repository._repository, "load_ledger", lambda: pytest.fail("disk snapshot should be reused"))

    reopened = reads.read_history("2024-01-01")

    pd.testing.assert_frame_equal(reopened.evolution, first.evolution)
    pd.testing.assert_frame_equal(reopened.monthly_contributions, first.monthly_contributions)
    assert reopened.evolution.iloc[-1]["cumulative_invested"] == 210
    assert reopened.evolution.iloc[-1]["cumulative_dividends"] == 40
    ledger = repository.load_ledger()
    assert ledger.transactions.iloc[0]["date"] == "2024-01-01"
    assert ledger.dividends.iloc[0]["date"] == "2024-03-01"


def test_quote_updates_do_not_require_local_cache_invalidation():
    from views.cached_market_data import StreamlitCachedPortfolioRepository

    class ChangingQuotes:
        price = 25

        def get_batch_quotes(self, tickers):
            return {ticker: self.price for ticker in tickers}

    quotes = ChangingQuotes()
    reads = PortfolioReadService(StreamlitCachedPortfolioRepository(), quotes, FakeAnalysis(), MarketData)
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20)
    assert reads.read_portfolio().summary["total_equity"] == 250
    quotes.price = 35
    assert reads.read_asset("BBAS3").market["current_price"] == 35
    assert reads.read_portfolio().summary["total_equity"] == 350


def test_cached_reads_do_not_cross_portfolios_or_restored_generations(monkeypatch, tmp_path):
    import views.cached_market_data as cache
    from core.application_paths import ApplicationPaths
    from core.database import DatabaseManager

    monkeypatch.setitem(cache._cache_configuration, "path", tmp_path / "screens.db")
    generation = ["first"]
    monkeypatch.setattr(ApplicationPaths, "database_generation", lambda _: generation[0])
    db_a = DatabaseManager(tmp_path / "a.db")
    db_b = DatabaseManager(tmp_path / "b.db")
    db_a.init_personal_db()
    db_b.init_personal_db()
    repo_a, repo_b = PortfolioDAO(db_a), PortfolioDAO(db_b)
    repo_a.insert_transaction("2024-01-01", "BBAS3", "BUY", 10, 20, 0)
    repo_b.insert_transaction("2024-01-01", "CXSE3", "BUY", 5, 10, 0)
    reads_a = PortfolioReadService(cache.StreamlitCachedPortfolioRepository(repo_a), FakeQuotes(), FakeAnalysis(), MarketData)
    reads_b = PortfolioReadService(cache.StreamlitCachedPortfolioRepository(repo_b), FakeQuotes(), FakeAnalysis(), MarketData)
    assert reads_a.read_portfolio().positions.iloc[0]["ticker"] == "BBAS3"
    assert reads_b.read_portfolio().positions.iloc[0]["ticker"] == "CXSE3"
    # A restored file can have the same revision as the previous file.
    replacement = repo_a.load_ledger()
    replacement.transactions.loc[:, "ticker"] = "NEW4"
    monkeypatch.setattr(repo_a, "load_ledger", lambda: replacement)
    generation[0] = "restored"
    assert reads_a.read_portfolio().positions.iloc[0]["ticker"] == "NEW4"


def test_empty_portfolio_returns_usable_named_results():
    reads = reader()
    assert reads.read_portfolio().positions.empty
    assert reads.read_portfolio().summary == {}
    assert reads.read_asset("BBAS3").transactions.empty
    assert reads.read_asset("BBAS3").annual_dividends == {}
    assert reads.read_history().evolution.empty
    assert reads.read_planning().total_invested == 0


def test_portfolio_read_is_coherent_when_a_write_commits_between_queries(monkeypatch):
    repository = PortfolioDAO()
    with repository.get_personal_connection() as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    connection.close()
    AssetService.add_transaction("BBAS3", "2024-01-01", "BUY", 10, 20)
    original_query = pd.read_sql_query
    inserted = []

    def interleave_write(sql, connection, *args, **kwargs):
        if "FROM dividends ORDER BY" in sql and not inserted:
            inserted.append(True)
            AssetService.add_dividend("BBAS3", "2024-01-02", "DIVIDEND", 20)
        return original_query(sql, connection, *args, **kwargs)

    monkeypatch.setattr(pd, "read_sql_query", interleave_write)
    reads = reader()
    first = reads.read_portfolio()
    assert inserted == [True]
    assert first.summary["total_dividends"] == 0
    assert first.positions.iloc[0]["total_dividends"] == 0
    assert reads.read_portfolio().summary["total_dividends"] == 20


def test_annual_dividend_totals_include_legacy_receipt_types():
    AssetService.add_dividend("BBAS3", "2024-01-02", "OTHER", 20)
    AssetService.add_dividend("BBAS3", "2024-02-02", "YIELD", 30)
    annual = reader().read_asset("BBAS3").annual_dividends["2024"]
    assert annual["yields"] == 50
    assert annual["total"] == 50
    assert annual["pivot"].iloc[2]["Valor (R$)"] == 50
    assert annual["pivot"].iloc[3]["Valor (R$)"] == 50


def test_holdings_consume_public_market_analysis_with_current_portfolio_corrections():
    from services.market_analysis_service import MarketAnalysisService
    from views.cached_market_data import StreamlitCachedPortfolioRepository

    class RemoteSnapshot:
        def get_ticker_market_snapshot(self, ticker, reference_year):
            dividends = {reference_year - offset: 2 for offset in range(1, 6)}
            return {"current_price": 30, "dividends_5y": dividends, "dividends_history": dividends,
                    "annual_closing_prices": dict.fromkeys(dividends, 30)}

    repository = PortfolioDAO()
    analysis = MarketAnalysisService(RemoteSnapshot(), repository)
    reads = PortfolioReadService(StreamlitCachedPortfolioRepository(repository), FakeQuotes(), analysis, MarketData)
    AssetService.add_transaction("CXSE3", "2024-01-01", "BUY", 10, 20)
    assert reads.read_portfolio().ceilings["CXSE3"] == pytest.approx(33.333333333)
    AssetService.save_dividend_correction("CXSE3", datetime.date.today().year - 1, 10)
    updated = reads.read_portfolio()
    assert updated.ceilings["CXSE3"] == pytest.approx(60)
    assert updated.positions.iloc[0]["invested_amount"] == 200
