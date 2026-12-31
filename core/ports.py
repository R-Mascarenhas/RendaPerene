from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

import pandas as pd

from core.b3_reconciliation import B3ImportContext, B3ImportRequest
from core.cloud_backup.models import CloudBackupArtifact, RemoteBackup
from core.dividends import DividendEvent
from core.planning import SimulationResult
from core.portfolio_read import (
    AssetRead,
    PortfolioHistory,
    PortfolioLedger,
    PortfolioOverview,
    PortfolioPlanning,
)
from core.update_checker import AvailableUpdate


class PortfolioBackupSourceError(RuntimeError):
    """Base error exposed by the portfolio backup source seam."""


class PortfolioBackupSelectionError(PortfolioBackupSourceError):
    """The requested source is outside the valid local portfolio inventory."""


class PortfolioBackupUnavailableError(PortfolioBackupSourceError):
    """The selected source was removed or replaced before it could be read."""


class PortfolioBackupIntegrityError(PortfolioBackupSourceError):
    """The source or generated SQLite snapshot failed its integrity check."""


class PortfolioBackupIdentityError(PortfolioBackupSourceError):
    """The generated snapshot does not contain a valid stable portfolio identity."""


@dataclass(frozen=True)
class PortfolioSnapshotIdentity:
    """Stable identity and schema version read from a validated SQLite snapshot."""

    portfolio_id: str
    schema_version: int


class PortfolioBackupReaderPort(Protocol):
    """Reader held open while a selected portfolio participates in one backup set."""

    def backup_to(self, destination: Path) -> PortfolioSnapshotIdentity: ...


class PortfolioBackupSourcePort(Protocol):
    """Lifecycle-aware source for one selected portfolio."""

    def prepare(self) -> None: ...

    def open_reader(self) -> AbstractContextManager[PortfolioBackupReaderPort]: ...


class PortfolioBackupSourceFactoryPort(Protocol):
    """Create pinned portfolio sources without exposing storage details to callers."""

    def create(
        self,
        filename: str,
        expected_generation: str | None,
    ) -> PortfolioBackupSourcePort: ...


class CloudBackupProviderPort(Protocol):
    """Authorized storage; an upload replaces only the artifact's installation copy."""

    def connect(self) -> str: ...

    def resume(self) -> str | None: ...

    def disconnect(self) -> None: ...

    def list_backups(self) -> tuple[RemoteBackup, ...]: ...

    def upload(self, artifact: CloudBackupArtifact) -> RemoteBackup: ...

    def download(self, backup: RemoteBackup) -> bytes: ...


class CredentialVaultPort(Protocol):
    """Approved operating-system storage for private OAuth credentials."""

    def ensure_available(self) -> None: ...

    def read(self) -> str | None: ...

    def write(self, credential: str) -> None: ...

    def delete(self) -> None: ...


class BrowserAuthorizationPort(Protocol):
    """Public authorization URLs scoped to the initiating application session."""

    def begin(self, owner: str) -> None: ...

    def open(self, url: str) -> bool: ...

    def pending_url(self, owner: str) -> str: ...

    def active(self, owner: str) -> bool: ...

    def cancelled(self) -> bool: ...

    def completed_revision(self, owner: str) -> int: ...

    def cancel(self, owner: str) -> None: ...

    def finish(self) -> None: ...


class hybridmethod:
    """Descriptor that acts as an instance method when called on an instance,
    and delegates to a default instance (class-level singleton) when called on the class.
    Perfect for keeping 100% backward compatibility in static views while enabling pure instantiable contexts.
    """

    def __init__(self, func):
        self.func = func

    def __get__(self, instance, owner):
        if instance is None:
            return self.func.__get__(owner.get_default(), owner)
        return self.func.__get__(instance, owner)


class PortfolioReadRepositoryPort(Protocol):
    """Load a coherent local ledger without exposing a database connection."""

    def load_ledger(self) -> "PortfolioLedger": ...


class PortfolioReadPort(Protocol):
    """Complete portfolio read use cases; results never require caller enrichment."""

    def read_portfolio(
        self, *, today_date=None, start_date=None, target_yield=6.0
    ) -> "PortfolioOverview": ...

    def read_asset(self, ticker: str, *, today_date=None, target_yield=6.0) -> "AssetRead": ...

    def read_history(self, start_date=None, include_pending_costs=False) -> "PortfolioHistory": ...

    def read_annual_dividends(self, *, today_date=None) -> pd.DataFrame: ...

    def read_planning(
        self, *, start_date=None, year=None, quantity_date=None, today_date=None
    ) -> "PortfolioPlanning": ...


class PortfolioPort(Protocol):
    """Outbound Port interface defining portfolio ledger operations (DIP compliant)."""

    def import_b3_transaction(self, request: B3ImportRequest, context: B3ImportContext) -> bool: ...

    def get_movement_for_edit(self, source: str, record_id: int) -> dict: ...

    def update_movement(
        self, source: str, record_id: int, values: dict, expected_revision: int
    ) -> bool: ...

    def get_manual_trade_candidates(self, record: dict) -> list[dict]: ...

    def get_pending_costs(self) -> pd.DataFrame: ...

    def resolve_pending_cost(self, transaction_id: int, unit_price: float, fees: float) -> bool: ...

    def ignore_pending_cost(self, transaction_id: int, expected_revision: int) -> bool: ...

    def find_transaction(
        self,
        date: str,
        ticker: str,
        transaction_type: str,
        quantity: int,
        unit_price: float,
        fees: float,
    ) -> bool: ...

    def insert_transaction(
        self,
        date: str,
        ticker: str,
        transaction_type: str,
        quantity: int,
        unit_price: float,
        fees: float,
    ) -> bool: ...

    def find_dividend(
        self, date: str, ticker: str, dividend_type: str, total_value: float
    ) -> bool: ...

    def insert_dividend(
        self,
        date: str,
        ticker: str,
        dividend_type: str,
        total_value: float,
        quantity: float | None = None,
        unit_price: float | None = None,
    ) -> bool: ...

    def get_quantity_on_date(self, ticker: str, date_str: str) -> int: ...

    def get_tracked_assets(self) -> list: ...

    def insert_tracked_asset(self, ticker: str) -> bool: ...

    def delete_tracked_asset(self, ticker: str) -> bool: ...

    def insert_dividend_correction(self, ticker: str, year: int, total_value: float) -> bool: ...

    def get_dividend_corrections(self, ticker: str) -> dict: ...

    def get_activity_records(self, limit: int | None = None) -> pd.DataFrame: ...

    def get_activity_page_records(
        self,
        page: int,
        start_date: str | None,
        end_date: str | None,
        event: str | None,
        ticker: str | None,
    ) -> dict: ...

    def get_activity_tickers(self) -> list[str]: ...

    def get_local_projection_revision(self) -> int: ...

    def load_ledger(self) -> PortfolioLedger: ...

    def get_dividend_reviews(self) -> dict: ...

    def save_dividend_review(self, event, kind, payments, expected_revision) -> bool: ...

    def dividend_b3_key(self, record) -> str: ...

    def find_b3_dividend_candidates(
        self, record, *, allow_automatic_match: bool = True
    ) -> list[dict]: ...

    def import_b3_dividend(self, record, choices, batch_sources=()) -> bool: ...

    def reschedule_dividend(self, receipt_id: int, date: str, expected_revision: int) -> bool: ...


class DividendProvider(Protocol):
    """Remote ex-date events, never evidence of a portfolio cash receipt."""

    def get_events(self, ticker: str, start_date: str) -> list[DividendEvent]: ...


class AssetsCatalogPort(Protocol):
    """Outbound Port interface defining assets static catalog access (DIP compliant)."""

    def load_catalog(self) -> pd.DataFrame: ...


class MarketDataPort(Protocol):
    """Outbound Port interface defining market integration and quotation lookup (DIP compliant)."""

    def get_batch_quotes(self, tickers: list) -> dict: ...

    def get_last_price(self, ticker: str) -> float: ...

    def get_price_on_date(self, ticker: str, day: date) -> float | None: ...

    def get_ticker_intraday_history(
        self, ticker: str, period: str = "1d", interval: str = "5m"
    ) -> pd.DataFrame: ...

    def get_ticker_history(
        self, ticker: str, period: str = "1y", interval: str = "1d"
    ) -> pd.DataFrame: ...

    def get_ticker_market_snapshot(self, ticker: str, reference_year: int) -> dict: ...

    def load_assets_catalog(self) -> pd.DataFrame: ...

    def get_current_ipca_l12m(self) -> float: ...

    def get_current_selic(self) -> float: ...

    def get_current_minimum_wage(self) -> float: ...


class RemoteMarketDataPort(MarketDataPort, Protocol):
    """Remote source can reject failed indicator reads instead of returning defaults."""

    def get_current_ipca_l12m(self, *, strict: bool = False) -> float: ...

    def get_current_selic(self, *, strict: bool = False) -> float: ...

    def get_current_minimum_wage(self, *, strict: bool = False) -> float: ...


class CacheRecordPort(Protocol):
    """Validated, decoded cache record with portable freshness metadata."""

    value: Any
    stale: bool
    age_seconds: float
    remaining_seconds: float


class ScreenCachePort(Protocol):
    """Optional discardable persistence for prepared data and remote snapshots."""

    def get(self, namespace: str, key: tuple) -> CacheRecordPort | None: ...

    def put(self, namespace: str, key: tuple, value: Any, *, ttl: float) -> bool: ...

    def expire_many(self, namespace: str, keys: list[tuple]) -> None: ...


class DividendCorrectionPort(Protocol):
    """Persistence seam for portfolio-specific annual dividend corrections."""

    def get_dividend_corrections(self, ticker: str) -> dict[int, float]: ...


class MarketAnalysisPort(Protocol):
    """Public seam for final portfolio-aware market analysis."""

    def get_ticker_market_analysis(self, ticker: str, target_yield_pct: float = 6.0) -> dict: ...

    def prefetch_tickers(self, tickers: list[str]) -> None: ...


class DividendSearchSourcePort(Protocol):
    """Session-thread inputs for a snapshot-only dividend search worker."""

    def get_local_projection_revision(self) -> int: ...

    def prepare_dividend_search(self, ticker: str | None = None) -> Callable[[], dict]: ...

    def refresh_dividend_review(self, result: dict) -> dict: ...


class PlanningConfigPort(Protocol):
    """Outbound Port interface defining planning configuration and persistence operations (DIP compliant)."""

    def get_configuration(self) -> dict | None: ...

    def save_bazin_configuration(
        self,
        *,
        ceiling_model_selection: str | None = None,
        bazin_target_yield: float | None = None,
        bazin_target_spread: float | None = None,
    ) -> None: ...

    def save_configuration(
        self,
        birth_date: str,
        retirement_age: int,
        desired_income_mw: float,
        annual_interest_rate: float,
        mw_value: float,
        initial_equity_input: float,
        desired_income_type: str = "MULTIPLIER",
        desired_income_fixed: float = 10000.0,
        ceiling_model_selection: str = "Bazin Clássico",
        bazin_target_yield: float = 6.0,
        bazin_target_spread: float = 3.0,
        planning_start_date: str = None,
        initial_equity_auto: bool = False,
        initial_equity_manual_override: bool = False,
    ) -> None: ...

    def get_min_transaction_date(self) -> str | None: ...


class AccumulationGoalPort(Protocol):
    """Outbound port for per-asset accumulation goal persistence."""

    def list_accumulation_goals(self) -> list[dict]: ...

    def upsert_accumulation_goal(
        self,
        ticker: str,
        start_quantity: float,
        target_quantity: float,
        target_mode: str,
        target_percentage: float | None,
        allocation_weight: float,
        average_dividend_5y: float,
        is_active: bool = True,
    ) -> None: ...

    def upsert_accumulation_goals(self, goals: list[dict]) -> None: ...

    def delete_accumulation_goal(self, ticker: str) -> bool: ...


class GoalSettingsPort(Protocol):
    """Outbound port for portfolio-wide investment goal preferences."""

    def get_goal_settings(self) -> dict[str, bool]: ...

    def set_goal_enabled(self, goal_type: str, enabled: bool) -> None: ...


class TableSchemaPort(Protocol):
    """Outbound Port interface defining database table schema self-registration and initialization (DIP compliant)."""

    def initialize_tables(self, conn: Any) -> None:
        """Creates tables, runs necessary retrocompatibility schema migrations, and seeds defaults on the connection."""
        ...


class ExcelParserPort(Protocol):
    """Outbound Port interface defining file/spreadsheet ingestion and parsing operations (DIP compliant)."""

    def parse_b3_excel(
        self, df: pd.DataFrame, progress_callback: Any = None
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Parses raw B3 investment account excel spreadsheet rows, returning a standardized (transactions_df, dividends_df) tuple in English."""
        ...


class PortfolioProviderPort(PortfolioReadPort, Protocol):
    """Portfolio reads consumed by retirement and goal modules."""


class PlanningProviderPort(Protocol):
    """Outbound Port interface defining required simulation and planning operations (DIP compliant)."""

    def get_current_simulation(self) -> SimulationResult | None: ...

    def get_planned_annual_dividends(self, year: int | None = None) -> float: ...

    def get_updated_required_contribution(self) -> float: ...


class UpdateCheckerPort(Protocol):
    """Outbound port for checking a compatible published application release."""

    def check(self, installed_version: str) -> AvailableUpdate | None: ...
