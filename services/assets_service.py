import datetime
import json
import logging
import math
from bisect import bisect_left, bisect_right
from collections import Counter
from decimal import Decimal
from itertools import groupby, islice

import pandas as pd

from core.activity import ACTIVITY_EVENTS, activity_event
from core.b3_reconciliation import B3ImportContext, B3ReconciliationPolicy
from core.daos.portfolio_dao import PortfolioDAO
from core.dividends import calculate_payment_total, calculate_withholding, payment_event_label
from core.ports import (
    DividendProvider,
    ExcelParserPort,
    MarketAnalysisPort,
    MarketDataPort,
    PortfolioPort,
    PortfolioReadPort,
    hybridmethod,
)
from core.strings import MODEL_IPCA_SPREAD, MODEL_SELIC
from core.utils.market_data import MarketData
from core.utils.ticker import normalize_b3_ticker
from services._dividend_sync import DividendSync
from services.valuation_service import ValuationService

logger = logging.getLogger(__name__)
_MAX_B3_SUBSET_STATES = 65_536


class AssetService:
    """Own portfolio writes, B3 import, operation history, watchlist and catalog use cases."""

    def __init__(  # noqa: PLR0913 - independently injected portfolio and market adapters
        self,
        portfolio_repo: PortfolioPort = None,
        market_data_api: MarketDataPort = None,
        market_analysis_api: MarketAnalysisPort = None,
        excel_parser: ExcelParserPort = None,
        read_provider: PortfolioReadPort = None,
        dividend_provider: DividendProvider = None,
    ):
        self._portfolio_repo = portfolio_repo or PortfolioDAO()
        self._market_data_api = market_data_api or MarketData
        self._market_analysis_api = market_analysis_api
        self._excel_parser = excel_parser
        self._read_provider = read_provider
        self._dividend_provider = dividend_provider

    @property
    def _reads(self):
        if self._read_provider is not None:
            return self._read_provider
        from services.portfolio_read_service import PortfolioReadService

        return PortfolioReadService(
            self._portfolio_repo,
            self._market_data_api,
            self._market_analysis_api,
            self._market_data_api,
        )

    # Default instance for backwards compatibility in presentation layers
    _default_instance = None

    @classmethod
    def get_default(cls):
        if cls._default_instance is None:
            cls._default_instance = cls()
        return cls._default_instance

    @classmethod
    def set_adapters(  # noqa: PLR0913 - composition root configures independent adapters
        cls,
        portfolio_repo: PortfolioPort = None,
        market_data_api: MarketDataPort = None,
        market_analysis_api: MarketAnalysisPort = None,
        excel_parser: ExcelParserPort = None,
        read_provider: PortfolioReadPort = None,
        dividend_provider: DividendProvider = None,
    ):
        """Dynamic dependency injection mechanism for testing and custom environment mocks."""
        inst = cls.get_default()
        if read_provider is not None:
            inst._read_provider = read_provider
        if portfolio_repo is not None:
            inst._portfolio_repo = portfolio_repo
        if market_data_api is not None:
            inst._market_data_api = market_data_api
        if market_analysis_api is not None:
            inst._market_analysis_api = market_analysis_api
        if excel_parser is not None:
            inst._excel_parser = excel_parser
        if dividend_provider is not None:
            inst._dividend_provider = dividend_provider

    @hybridmethod
    def get_dividend_suggestions(self, ticker=None):
        return DividendSync(self._portfolio_repo, self._dividend_provider).suggestions(ticker)

    @hybridmethod
    def prepare_dividend_search(self, ticker=None):
        return DividendSync(self._portfolio_repo, self._dividend_provider).prepare_search(ticker)

    @hybridmethod
    def refresh_dividend_review(self, result):
        return DividendSync(self._portfolio_repo, self._dividend_provider).refresh_review(result)

    @hybridmethod
    def prepare_dividend_payments(self, event, kind, payments):
        return DividendSync.prepare(event, kind, payments)

    @hybridmethod
    def confirm_dividend(self, event, kind, payments, expected_revision):
        return DividendSync(self._portfolio_repo, self._dividend_provider).confirm(
            event,
            kind,
            payments,
            expected_revision,
        )

    @hybridmethod
    def ignore_dividend(self, event, expected_revision):
        return DividendSync(self._portfolio_repo, self._dividend_provider).ignore(
            event,
            expected_revision,
        )

    @hybridmethod
    def get_local_projection_revision(self) -> int:
        """Return the current portfolio revision for temporary local projections."""
        return self._portfolio_repo.get_local_projection_revision()

    @hybridmethod
    def get_dividend_payments(self, ticker=None):
        receipts = self._portfolio_repo.load_ledger().dividends
        if ticker is not None:
            receipts = receipts.loc[receipts["ticker"].eq(normalize_b3_ticker(ticker))]
        return receipts.iloc[::-1].to_dict("records")

    @hybridmethod
    def reschedule_dividend(self, receipt_id, date, expected_revision):
        try:
            normalized = datetime.date.fromisoformat(date).isoformat()
        except (ValueError, TypeError) as error:
            raise ValueError("Informe uma data de pagamento válida.") from error
        if isinstance(receipt_id, bool) or not isinstance(receipt_id, int) or receipt_id <= 0:
            raise ValueError("Selecione um provento cadastrado.")
        return self._portfolio_repo.reschedule_dividend(receipt_id, normalized, expected_revision)

    @staticmethod
    def _validate_movement_identity(source, record_id):
        if source not in ("transaction", "dividend") or (
            isinstance(record_id, bool) or not isinstance(record_id, int) or record_id <= 0
        ):
            raise ValueError("Selecione uma movimentação válida.")

    @staticmethod
    def _movement_number(value, label, *, allow_zero=False):
        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"Informe {label} válido.") from None
        if (
            isinstance(value, bool)
            or not math.isfinite(number)
            or (number < 0 if allow_zero else number <= 0)
        ):
            raise ValueError(f"Informe {label} válido.")
        return number

    @hybridmethod
    def prepare_manual_dividend(
        self, total_value=None, quantity=None, unit_price=None, *, withholding_rate=None
    ):
        """Validate explicit receipt metadata and calculate an optional total in cents."""
        quantity = (
            self._movement_number(quantity, "uma quantidade") if quantity is not None else None
        )
        if quantity is not None and not quantity.is_integer():
            raise ValueError("Informe uma quantidade inteira de ações para o provento manual.")
        if quantity is not None:
            quantity = int(quantity)
        unit_price = (
            self._movement_number(unit_price, "um valor unitário")
            if unit_price is not None
            else None
        )
        if total_value is None:
            if quantity is None or unit_price is None:
                raise ValueError("Informe o total ou a quantidade e o valor unitário do provento.")
            total_value = calculate_payment_total(quantity, unit_price)
        receipt = {
            "total_value": self._movement_number(total_value, "um valor total"),
            "quantity": quantity,
            "unit_price": unit_price,
        }
        if withholding_rate is not None:
            taxed = calculate_withholding(total_value, withholding_rate, quantity=quantity)
            receipt.update(total_value=taxed["total_value"], unit_price=taxed["unit_price"])
        return receipt

    @hybridmethod
    def get_movement_for_edit(self, source, record_id):
        self._validate_movement_identity(source, record_id)
        return self._portfolio_repo.get_movement_for_edit(source, record_id)

    @hybridmethod
    def update_movement(self, source, record_id, values, expected_revision):
        """Validate one complete draft; the repository rechecks origin and revision atomically."""
        self._validate_movement_identity(source, record_id)
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("Atualize o histórico antes de editar a movimentação.")
        try:
            day = datetime.date.fromisoformat(str(values.get("date"))).isoformat()
        except (TypeError, ValueError):
            raise ValueError("Informe uma data válida.") from None
        normalized = {"date": day, "ticker": normalize_b3_ticker(values.get("ticker", ""))}
        if source == "dividend":
            kind = values.get("dividend_type")
            if kind not in ("DIVIDEND", "JCP", "YIELD"):
                raise ValueError("Selecione um tipo de provento válido.")
            normalized["dividend_type"] = kind
            normalized.update(
                self.prepare_manual_dividend(
                    values.get("total_value"), values.get("quantity"), values.get("unit_price")
                )
            )
        else:
            kind = values.get("transaction_type")
            if kind not in ("BUY", "SELL", "GROUP"):
                raise ValueError("Selecione um tipo de movimentação válido.")
            quantity = self._movement_number(values.get("quantity"), "uma quantidade")
            if not quantity.is_integer():
                raise ValueError("Informe uma quantidade inteira de ações.")
            price = self._movement_number(
                values.get("unit_price"), "um preço unitário", allow_zero=True
            )
            fees = self._movement_number(values.get("fees"), "um valor de taxas", allow_zero=True)
            if kind == "GROUP" and (price != 0 or fees != 0):
                raise ValueError("Grupamentos não têm preço ou taxas.")
            if kind == "SELL" and price == 0:
                raise ValueError("Informe um preço unitário positivo para a venda.")
            if kind == "BUY" and price == 0 and fees != 0:
                raise ValueError("Desdobros e bonificações não têm taxas.")
            if not math.isfinite(quantity * price + fees) or quantity > 2**63 - 1:
                raise ValueError("Quantidade ou valor fora do limite permitido.")
            normalized.update(
                transaction_type=kind, quantity=int(quantity), unit_price=price, fees=fees
            )
        return self._portfolio_repo.update_movement(
            source, record_id, normalized, expected_revision
        )

    @hybridmethod
    def add_transaction(
        self,
        ticker: str,
        date: str,
        transaction_type: str,
        quantity: int,
        unit_price: float,
        fees: float = 0.0,
    ) -> bool:
        """Inserts a Buy (BUY), Sell (SELL), or Group (GROUP) asset transaction into the personal database, avoiding duplicates."""
        ticker = normalize_b3_ticker(ticker)
        if transaction_type in ("Compra", "BUY"):
            transaction_type = "BUY"
        elif transaction_type in ("Venda", "SELL"):
            transaction_type = "SELL"
        elif transaction_type in ("Grupamento", "GROUP"):
            transaction_type = "GROUP"

        if quantity <= 0:
            return False  # Quantity must be strictly positive

        if self._portfolio_repo.find_transaction(
            date, ticker, transaction_type, quantity, unit_price, fees
        ):
            return False  # Skipped duplicate

        success = self._portfolio_repo.insert_transaction(
            date, ticker, transaction_type, quantity, unit_price, fees
        )
        if success:
            logger.info("portfolio.transaction_saved")
            logger.debug(
                "portfolio.transaction_context type=%s",
                transaction_type,
            )
        if success and transaction_type == "SELL":
            try:
                df_positions = self._reads.read_planning().positions
                if df_positions.empty or ticker not in df_positions["ticker"].values:
                    # Seamlessly transition a zeroed out owned stock to manual tracking so it stays on radar but is removable
                    self.add_tracked_market_asset(ticker)
            except Exception as error:
                logger.warning(
                    "portfolio.auto_tracking_failed error_type=%s",
                    type(error).__name__,
                )
        return success

    @hybridmethod
    def add_dividend(
        self,
        ticker: str,
        date: str,
        dividend_type: str,
        total_value: float | None = None,
        quantity: float | None = None,
        unit_price: float | None = None,
    ) -> bool:
        """Save a receipt or complete its missing B3 metadata without duplicating its total."""
        ticker = ticker.strip().upper()
        if dividend_type in ("Dividendo", "DIVIDEND"):
            dividend_type = "DIVIDEND"
        elif dividend_type in ("JCP", "JCP"):
            dividend_type = "JCP"
        elif dividend_type in ("Rendimento", "YIELD"):
            dividend_type = "YIELD"

        receipt = self.prepare_manual_dividend(total_value, quantity, unit_price)
        success = self._portfolio_repo.insert_dividend(
            date,
            ticker,
            dividend_type,
            receipt["total_value"],
            receipt["quantity"],
            receipt["unit_price"],
        )
        if success:
            logger.info("portfolio.dividend_saved")
            logger.debug(
                "portfolio.dividend_context type=%s",
                dividend_type,
            )
        return success

    @hybridmethod
    def process_b3_import(
        self,
        df: pd.DataFrame,
        progress_callback=None,
        manual_trade_links: dict[str, int | list[int]] | None = None,
        dividend_links: dict[str, int | None] | None = None,
        expected_revision: int | None = None,
    ) -> tuple[int, int]:
        """Processes a DataFrame imported from B3, routing and translating row categories to English."""
        if self._excel_parser is None:
            raise RuntimeError("No ExcelParserPort adapter was injected into AssetService.")

        transactions_df, dividends_df = self._excel_parser.parse_b3_excel(
            df, progress_callback=progress_callback
        )
        if (
            expected_revision is not None
            and expected_revision != self.get_local_projection_revision()
        ):
            raise ValueError("A carteira mudou. Revise a importação B3 novamente.")
        dividend_choices = self._prepare_b3_dividend_choices(dividends_df, dividend_links or {})

        processed_transactions = 0
        processed_dividends = 0
        context = B3ImportContext.from_records(
            transactions_df.to_dict("records"), manual_trade_links
        )

        # Record standardized transactions
        if not transactions_df.empty:
            transactions_df = transactions_df.sort_values("date", kind="stable")
        for _, row in transactions_df.iterrows():
            if row.get("source_key"):
                record = row.to_dict()
                if not record.get("source_record"):
                    continue
                success = self._portfolio_repo.import_b3_transaction(
                    context.request(record), context
                )
                if (
                    success
                    and row["transaction_type"] == "SELL"
                    and self._portfolio_repo.get_quantity_on_date(row["ticker"], row["date"]) == 0
                ):
                    self.add_tracked_market_asset(row["ticker"])
            else:
                success = self.add_transaction(
                    ticker=row["ticker"],
                    date=row["date"],
                    transaction_type=row["transaction_type"],
                    quantity=row["quantity"],
                    unit_price=row["unit_price"],
                    fees=row["fees"],
                )
            if success:
                processed_transactions += 1

        # Record standardized dividends
        batch_dividend_sources = set()
        for _, row in dividends_df.iterrows():
            record = self._b3_dividend_record(row)
            success = self._portfolio_repo.import_b3_dividend(
                record,
                dividend_choices,
                batch_dividend_sources,
            )
            if success:
                processed_dividends += 1
                batch_dividend_sources.add(self._portfolio_repo.dividend_b3_key(record))

        logger.info(
            "b3_import.completed transactions=%s dividends=%s",
            processed_transactions,
            processed_dividends,
        )
        return processed_transactions, processed_dividends

    def _b3_dividend_record(self, row):
        record = dict(row)
        for field in ("quantity", "unit_price"):
            record[field] = self._positive_number(record.get(field))
        return record

    @hybridmethod
    def find_b3_dividend_candidates(self, df):
        if self._excel_parser is None:
            raise RuntimeError("No ExcelParserPort adapter was injected into AssetService.")
        _, dividends = self._excel_parser.parse_b3_excel(df)
        return self._dividend_candidates_for_frame(dividends)

    def _dividend_candidates_for_frame(self, dividends):
        candidates, _ = self._b3_dividend_review_plan(dividends)
        return candidates

    def _b3_dividend_review_plan(self, dividends):
        revision = self._portfolio_repo.get_local_projection_revision()
        candidates = []
        automatic_choices = {}
        records = [self._b3_dividend_record(row) for row in dividends.to_dict("records")]
        match_fields = ("ticker", "date", "dividend_type", "total_value")
        identities = [tuple(record[field] for field in match_fields) for record in records]
        counts = Counter(identities)
        for record, identity in zip(records, identities, strict=True):
            payments = self._portfolio_repo.find_b3_dividend_candidates(
                record, allow_automatic_match=counts[identity] == 1
            )
            key = self._portfolio_repo.dividend_b3_key(record)
            if not payments and counts[identity] == 1:
                payments = self._portfolio_repo.find_b3_dividend_candidates(
                    record, allow_automatic_match=False
                )
                exact = [
                    payment
                    for payment in payments
                    if tuple(payment[field] for field in match_fields) == identity
                ]
                if len(exact) == 1:
                    automatic_choices[key] = {
                        "id": exact[0]["id"],
                        "expected": exact[0],
                        "automatic": True,
                    }
                    continue
            if payments:
                candidates.append(
                    {
                        "source_key": key,
                        "b3": record,
                        "payments": payments,
                    }
                )
        reserved_ids = {choice["id"] for choice in automatic_choices.values()}
        review = []
        for candidate in candidates:
            candidate["payments"] = [
                payment for payment in candidate["payments"] if payment["id"] not in reserved_ids
            ]
            if candidate["payments"]:
                review.append(candidate)
            else:
                automatic_choices[candidate["source_key"]] = {"id": None, "expected": None}
        if self._portfolio_repo.get_local_projection_revision() != revision:
            raise ValueError("A carteira mudou. Revise a importação B3 novamente.")
        return review, automatic_choices

    def _prepare_b3_dividend_choices(self, dividends, links):
        candidates, result = self._b3_dividend_review_plan(dividends)
        selected_ids = [value for value in links.values() if value is not None]
        selected_ids.extend(choice["id"] for choice in result.values() if choice["id"] is not None)
        if len(selected_ids) != len(set(selected_ids)):
            raise ValueError("Cada pagamento pode corresponder a apenas uma linha B3.")
        for candidate in candidates:
            key = candidate["source_key"]
            if key not in links:
                raise ValueError("Confirme se o pagamento B3 já foi cadastrado antes de importar.")
            selected = links[key]
            expected = next((row for row in candidate["payments"] if row["id"] == selected), None)
            if selected is not None and expected is None:
                raise ValueError("O pagamento escolhido mudou. Revise a importação B3.")
            result[key] = {"id": selected, "expected": expected}
        return result

    @hybridmethod
    def find_b3_manual_trade_candidates(self, df: pd.DataFrame) -> list[dict]:
        """Find reviewable manual trade candidates without changing the portfolio."""
        if self._excel_parser is None:
            raise RuntimeError("No ExcelParserPort adapter was injected into AssetService.")
        transactions, _ = self._excel_parser.parse_b3_excel(df)
        candidates = []
        search_inputs = []
        for record in transactions.to_dict("records"):
            if record.get("event_kind") != "TRADE" or record.get("cost_status") != "KNOWN":
                continue
            source = json.loads(record["source_record"])
            manual_records = self._portfolio_repo.get_manual_trade_candidates(record)
            groups = self._find_matching_manual_groups(manual_records, record, source)
            if groups:
                candidates.append(
                    {
                        "source_key": record["source_key"],
                        "b3": {
                            "date": record["date"],
                            "ticker": record["ticker"],
                            "transaction_type": record["transaction_type"],
                            "quantity": record["quantity"],
                            "unit_price": record["unit_price"],
                            "value": source.get("value"),
                            "institution": source.get("institution", ""),
                        },
                        "manual_candidates": [
                            group["transactions"][0]
                            for group in groups
                            if len(group["transactions"]) == 1
                        ],
                        "manual_groups": groups,
                    }
                )
                search_inputs.append((manual_records, record, source))
        self._preserve_disjoint_manual_groups(candidates, search_inputs)
        return candidates

    @staticmethod
    def _find_matching_manual_groups(manual_records, record, source):
        return list(
            islice(AssetService._iter_matching_manual_groups(manual_records, record, source), 25)
        )

    @staticmethod
    def _raise_b3_search_limit():
        raise ValueError(
            "Há muitos lançamentos manuais para comparar com segurança. "
            "A importação foi interrompida antes de gravar qualquer linha. "
            "Revise os lançamentos desse ativo antes de tentar novamente."
        )

    @staticmethod
    def _consume_b3_search_work(work_budget):
        if work_budget is not None:
            work_budget[0] -= 1
            if work_budget[0] < 0:
                AssetService._raise_b3_search_limit()

    @staticmethod
    def _preserve_disjoint_manual_groups(candidates, search_inputs):
        """Keep a jointly feasible choice in each bounded list of overlapping suggestions."""
        parents = list(range(len(candidates)))

        def root(index):
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        owners = {}
        for index, (manual_records, _, _) in enumerate(search_inputs):
            for row in manual_records:
                previous = owners.setdefault(row["id"], index)
                parents[root(index)] = root(previous)
        components = {}
        for index in range(len(candidates)):
            components.setdefault(root(index), []).append(index)
        work_budget = [_MAX_B3_SUBSET_STATES * 8]
        for indices in components.values():
            if len(indices) < 2:
                continue
            indices.sort(key=lambda index: len(candidates[index]["manual_groups"]))
            pool = {row["id"]: row for index in indices for row in search_inputs[index][0]}
            if sum(int(row["quantity"]) for row in pool.values()) < sum(
                int(search_inputs[index][1]["quantity"]) for index in indices
            ):
                continue
            assignment = []
            used_ids = set()
            for index in indices:
                group = next(
                    (
                        group
                        for group in candidates[index]["manual_groups"]
                        if used_ids.isdisjoint(group["ids"])
                    ),
                    None,
                )
                if group is None:
                    assignment = []
                    break
                assignment.append(group)
                used_ids.update(group["ids"])
            if not assignment:
                used_ids = set()

                def available_groups(index):
                    rows, record, source = search_inputs[index]
                    remaining = [row for row in rows if row["id"] not in used_ids]
                    if sum(int(row["quantity"]) for row in remaining) < int(record["quantity"]):
                        return iter(())
                    return AssetService._iter_matching_manual_groups(
                        remaining, record, source, work_budget
                    )

                # Stream full searches only when the displayed lists cannot form an assignment.
                # Exhaustion means no joint match; exhausting the work budget raises explicitly.
                searches = [available_groups(indices[0])]
                while searches:
                    AssetService._consume_b3_search_work(work_budget)
                    group = next(searches[-1], None)
                    if group is None:
                        searches.pop()
                        if assignment:
                            used_ids.difference_update(assignment.pop()["ids"])
                        continue
                    assignment.append(group)
                    used_ids.update(group["ids"])
                    if len(assignment) == len(indices):
                        break
                    searches.append(available_groups(indices[len(assignment)]))
            if len(assignment) != len(indices):
                continue
            for index, group in zip(indices, assignment, strict=True):
                existing = candidates[index]["manual_groups"]
                candidates[index]["manual_groups"] = [
                    group,
                    *(item for item in existing if item["ids"] != group["ids"]),
                ][:25]
                candidates[index]["manual_candidates"] = [
                    item["transactions"][0]
                    for item in candidates[index]["manual_groups"]
                    if len(item["transactions"]) == 1
                ]

    @staticmethod
    def _iter_matching_manual_groups(manual_records, record, source, work_budget=None):
        """Match bounded half-subsets; abort rather than report an incomplete search as unmatched."""
        ordered = sorted(manual_records, key=lambda item: (item["date"], item["id"]))
        quantity = int(record["quantity"])
        lower_value, upper_value = B3ReconciliationPolicy.search_value_bounds(record, source)

        def subsets(rows):
            states = [(0, Decimal(0), ())]
            visited_states = 0
            for item in rows:
                item_quantity = int(item["quantity"])
                item_value = item_quantity * Decimal(str(item["unit_price"]))
                previous_count = len(states)
                for index in range(previous_count):
                    AssetService._consume_b3_search_work(work_budget)
                    visited_states += 1
                    if visited_states > _MAX_B3_SUBSET_STATES:
                        AssetService._raise_b3_search_limit()
                    selected_quantity, selected_value, selected = states[index]
                    combined_quantity = selected_quantity + item_quantity
                    if combined_quantity > quantity:
                        continue
                    if len(states) >= _MAX_B3_SUBSET_STATES:
                        AssetService._raise_b3_search_limit()
                    states.append(
                        (combined_quantity, selected_value + item_value, (*selected, item))
                    )
            return states

        inspected_pairs = 0
        for _, dated_records in groupby(ordered, key=lambda item: item["date"]):
            rows = [item for item in dated_records if int(item["quantity"]) <= quantity]
            middle = len(rows) // 2
            left_states = subsets(rows[:middle])
            right_by_quantity = {}
            for selected_quantity, selected_value, selected in subsets(rows[middle:]):
                right_by_quantity.setdefault(selected_quantity, []).append(
                    (selected_value, selected)
                )
            right_values = {}
            for selected_quantity, selections in right_by_quantity.items():
                selections.sort(key=lambda selection: selection[0])
                right_values[selected_quantity] = [selection[0] for selection in selections]
            for selected_quantity, selected_value, selected in left_states:
                complementary_quantity = quantity - selected_quantity
                selections = right_by_quantity.get(complementary_quantity, [])
                values = right_values.get(complementary_quantity, [])
                start = bisect_left(values, lower_value - selected_value)
                end = bisect_right(values, upper_value - selected_value)
                for index in range(start, end):
                    AssetService._consume_b3_search_work(work_budget)
                    inspected_pairs += 1
                    if inspected_pairs > _MAX_B3_SUBSET_STATES:
                        AssetService._raise_b3_search_limit()
                    transactions = [*selected, *selections[index][1]]
                    if not B3ReconciliationPolicy.matches_manual_group(record, transactions):
                        continue
                    total_value = sum(
                        int(tx["quantity"]) * float(tx["unit_price"]) for tx in transactions
                    )
                    average = total_value / quantity
                    yield {
                        "ids": [int(tx["id"]) for tx in transactions],
                        "transactions": transactions,
                        "quantity": quantity,
                        "weighted_unit_price": average,
                        "total_value": total_value,
                    }

    @hybridmethod
    def get_pending_costs(self) -> pd.DataFrame:
        pending = self._portfolio_repo.get_pending_costs()
        for field in ("movement", "institution"):
            pending[field] = pending["source_record"].map(
                lambda source: json.loads(source).get(field, "")
            )
        return pending

    @hybridmethod
    def get_pending_tickers(self) -> str:
        pending_costs = self.get_pending_costs()
        if pending_costs.empty:
            return ""
        active_positions = self._reads.read_planning().positions
        active_pending = set(active_positions.loc[active_positions["cost_pending"], "ticker"])
        return ", ".join(sorted(set(pending_costs["ticker"]) & active_pending))

    @hybridmethod
    def regularize_cost(
        self, transaction_id: int, value: float, *, value_is_total: bool = False, fees: float = 0.0
    ) -> bool:
        if not math.isfinite(value) or value <= 0 or not math.isfinite(fees) or fees < 0:
            raise ValueError(
                "Informe um custo positivo e taxas não negativas, com valores finitos."
            )
        pending = self.get_pending_costs()
        selected = pending[pending["id"] == transaction_id]
        if selected.empty:
            return False
        quantity = int(selected.iloc[0]["quantity"])
        price = value / quantity if value_is_total else value
        if not math.isfinite(price * quantity + fees):
            raise ValueError("O custo total informado excede o limite permitido.")
        return self._portfolio_repo.resolve_pending_cost(transaction_id, price, fees)

    @hybridmethod
    def ignore_pending_cost(self, transaction_id: int, expected_revision: int) -> bool:
        """Ignore a pending B3 entry without allowing reimport to restore it."""
        return self._portfolio_repo.ignore_pending_cost(transaction_id, expected_revision)

    @hybridmethod
    def get_owned_tickers(self) -> list[str]:
        """Returns tickers with a positive current position."""
        df_positions = self._reads.read_planning().positions
        if df_positions.empty or "ticker" not in df_positions.columns:
            return []
        if "quantity" not in df_positions.columns:
            return df_positions["ticker"].tolist()
        return df_positions.loc[df_positions["quantity"] > 0, "ticker"].tolist()

    @hybridmethod
    def get_current_share_quantity(self, ticker: str | None) -> int | None:
        """Suggest today's whole positive holding for a new manual dividend receipt."""
        if not ticker:
            return None
        quantity = self._portfolio_repo.get_quantity_on_date(
            normalize_b3_ticker(ticker), datetime.date.today().isoformat()
        )
        number = self._positive_number(quantity)
        return int(quantity) if number is not None and number.is_integer() else None

    @staticmethod
    def _positive_number(value) -> float | None:
        """Accept usable numeric metadata without converting missing values to zero."""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) and number > 0 else None

    def _receipt_unit_value(
        self, ticker, date, total, quantity=None, unit_price=None
    ) -> float | None:
        """Prefer reported prices, then reported quantities, then the legacy historical basis."""
        price = self._positive_number(unit_price)
        if price is not None:
            return price
        total = self._positive_number(total)
        if total is None:
            return None
        basis = self._positive_number(quantity)
        if basis is None:
            basis = self._positive_number(self._portfolio_repo.get_quantity_on_date(ticker, date))
        return self._positive_number(total / basis) if basis is not None else None

    @hybridmethod
    def get_portfolio_activity(self, limit: int | None = 10) -> pd.DataFrame:
        """Return recent financial activities without changing portfolio calculations.

        Dates descend; same-day ties use transactions before dividends, then newest ID.
        A None limit returns the full history. Read failures propagate to the caller.
        """
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
        ):
            raise ValueError("Activity limit must be a non-negative integer or None")
        records = self._portfolio_repo.get_activity_records(limit)
        return self._prepare_activity(records)

    @hybridmethod
    def get_activity_filter_options(self) -> dict:
        """Expose recorded tickers without loading or calculating historical activities."""
        return {"tickers": self._portfolio_repo.get_activity_tickers(), "events": ACTIVITY_EVENTS}

    @hybridmethod
    def get_activity_page(
        self,
        page: int = 1,
        start_date=None,
        end_date=None,
        event=None,
        ticker=None,
    ) -> dict:
        """Read one filtered page; date bounds include both endpoints."""
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("A página deve ser um inteiro positivo.")
        dates = []
        for value in (start_date, end_date):
            if value is None:
                dates.append(None)
                continue
            try:
                dates.append(datetime.date.fromisoformat(str(value)).isoformat())
            except (TypeError, ValueError):
                raise ValueError("Informe uma data válida.") from None
        start_date, end_date = dates
        if start_date and end_date and start_date > end_date:
            raise ValueError("A data inicial deve ser anterior ou igual à data final.")
        if event is not None and event not in ACTIVITY_EVENTS:
            raise ValueError("Selecione um evento válido.")
        if ticker is not None:
            ticker = normalize_b3_ticker(ticker)
        result = self._portfolio_repo.get_activity_page_records(
            page,
            start_date,
            end_date,
            event,
            ticker,
        )
        records = result.pop("records")
        snapshots = result.pop("edit_snapshots", {})
        result["activity"] = self._prepare_activity(records)
        result["movements"] = [
            {
                **snapshots.get(f"{record['source']}:{record['id']}", {}),
                "id": int(record["id"]),
                "source": record["source"],
                **activity,
            }
            for record, activity in zip(
                records.to_dict("records"), result["activity"].to_dict("records"), strict=True
            )
        ]
        return result

    def _prepare_activity(self, records: pd.DataFrame) -> pd.DataFrame:
        """Calculate values and receipt estimates only for the records being displayed."""
        activities = []
        for row in records.to_dict("records"):
            event = activity_event(row)
            value_status = "known"
            quantity = row["quantity"]
            quantity_status = "reported"
            if row["source"] == "dividend":
                event = payment_event_label(row["event_type"], row["date"])
                value = row["total_value"]
                quantity = self._positive_number(quantity)
                if quantity is None:
                    price = self._receipt_unit_value(
                        row["ticker"], row["date"], value, unit_price=row["unit_price"]
                    )
                    quantity = self._positive_number(value / price) if price is not None else None
                    quantity_status = "estimated" if quantity is not None else "unavailable"
            elif row["event_kind"] == "CUSTODY":
                value = None
                value_status = "not_applicable"
            elif row["cost_status"] == "PENDING":
                value = None
                value_status = "pending"
            elif (
                row["event_type"] == "GROUP"
                or row["event_kind"] == "CORPORATE"
                or (
                    row["event_type"] == "BUY"
                    and pd.isna(row["event_kind"])
                    and row["unit_price"] == 0
                    and row["fees"] == 0
                )
            ):
                value = 0.0
            else:
                gross = row["quantity"] * row["unit_price"]
                value = gross - row["fees"] if row["event_type"] == "SELL" else gross + row["fees"]
            activities.append(
                {
                    "date": row["date"],
                    "event": event,
                    "ticker": row["ticker"],
                    "quantity": quantity,
                    "quantity_status": quantity_status,
                    "value": value,
                    "value_status": value_status,
                }
            )
        return pd.DataFrame(
            activities,
            columns=[
                "date",
                "event",
                "ticker",
                "quantity",
                "quantity_status",
                "value",
                "value_status",
            ],
        )

    @hybridmethod
    def get_asset_metadata(self, ticker: str) -> dict:
        """Return catalog metadata or neutral display metadata for an uncatalogued ticker."""
        ticker = ticker.strip().upper()
        catalog = self._market_data_api.load_assets_catalog()
        return self._resolve_asset_metadata(catalog, ticker)

    @staticmethod
    def _resolve_asset_metadata(catalog: pd.DataFrame, ticker: str) -> dict:
        if not catalog.empty and ticker in catalog.index:
            row = catalog.loc[ticker]
            if isinstance(row, pd.DataFrame):
                row = row.iloc[0]
            return {
                "name": str(row.get("NOME", "Nome não disponível")),
                "image": str(row.get("IMAGEM", "")) if pd.notna(row.get("IMAGEM")) else "",
                "cnpj": str(row.get("CNPJ", "N/D")) if pd.notna(row.get("CNPJ")) else "N/D",
                "sector": str(row.get("SETOR ECONÔMICO", "Outros"))
                if pd.notna(row.get("SETOR ECONÔMICO"))
                else "Outros",
                "sub_sector": str(row.get("SUBSETOR", "")) if pd.notna(row.get("SUBSETOR")) else "",
                "segment": str(row.get("SEGMENTO / ADM / PAÍS", ""))
                if pd.notna(row.get("SEGMENTO / ADM / PAÍS"))
                else "",
                "asset_type": str(row.get("TIPO", "Ação")) if pd.notna(row.get("TIPO")) else "Ação",
            }
        return {
            "name": f"Ativo não catalogado ({ticker})",
            "image": "",
            "cnpj": "N/D",
            "sector": "Não informado",
            "sub_sector": "Não informado",
            "segment": "Não informado",
            "asset_type": "Não informado",
        }

    @hybridmethod
    def get_asset_catalog_entries(
        self, catalog: pd.DataFrame | None = None
    ) -> list[tuple[str, str]]:
        """Return unique catalog tickers and names sorted for UI consumers."""
        if catalog is None:
            catalog = self._market_data_api.load_assets_catalog()
        if catalog.empty:
            return []

        catalog = catalog.loc[~catalog.index.duplicated(keep="first")]
        names = (
            catalog["NOME"].tolist()
            if "NOME" in catalog.columns
            else ["Nome não disponível"] * len(catalog)
        )
        entries = [
            (str(ticker), str(name)) for ticker, name in zip(catalog.index, names, strict=True)
        ]
        return sorted(entries, key=lambda entry: entry[0])

    @hybridmethod
    def get_bazin_target_context(
        self,
        model: str,
        *,
        classic_target_yield: float = 6.0,
        target_spread: float = 3.0,
    ) -> dict:
        """Resolve the active Bazin target and the macro rate shown by the UI."""
        reference_rate = None
        if model == MODEL_SELIC:
            reference_rate = self._market_data_api.get_current_selic()
            target_yield = ValuationService.calculate_target_yield(model, selic_rate=reference_rate)
        elif model == MODEL_IPCA_SPREAD:
            reference_rate = self._market_data_api.get_current_ipca_l12m()
            target_yield = ValuationService.calculate_target_yield(
                model, ipca_rate=reference_rate, target_spread=target_spread
            )
        else:
            target_yield = ValuationService.calculate_target_yield(
                model, classic_target_yield=classic_target_yield
            )
        return {"target_yield": target_yield, "reference_rate": reference_rate}

    @hybridmethod
    def get_asset_market_analysis(self, ticker: str, target_yield: float = 6.0) -> dict:
        """Return catalog metadata and Bazin valuation data for any catalog ticker."""
        ticker = ticker.strip().upper()
        details = self._market_analysis_api.get_ticker_market_analysis(
            ticker, target_yield_pct=target_yield
        )
        if not details:
            return {}

        details["metadata"] = self.get_asset_metadata(ticker)
        return details

    @hybridmethod
    def get_tracked_market_assets(self, include_owned: bool = True) -> list:
        """Returns the list of tracked tickers from the database, automatically merged with owned stocks."""
        db_tracked = self._portfolio_repo.get_tracked_assets()

        try:
            df_positions = self._reads.read_planning().positions
            if not df_positions.empty:
                # Include owned stocks and uncatalogued positions whose type is unknown.
                owned_stocks = df_positions[
                    df_positions["asset_type"]
                    .str.strip()
                    .str.lower()
                    .isin(["ação", "acao", "ações", "acoes", "não informado"])
                ]["ticker"].tolist()
            else:
                owned_stocks = []
        except Exception:
            owned_stocks = []

        if not include_owned:
            # Return database tracked assets minus any currently owned stocks
            return sorted(list(set(db_tracked) - set(owned_stocks)))

        # Merge and deduplicate while keeping alphabetical order
        all_tickers = sorted(list(set(db_tracked + owned_stocks)))
        return all_tickers

    @hybridmethod
    def add_tracked_market_asset(self, ticker: str) -> bool:
        """Adds a ticker to the watchlist in the database."""
        return self._portfolio_repo.insert_tracked_asset(ticker)

    @hybridmethod
    def remove_tracked_market_asset(self, ticker: str) -> bool:
        """Removes a ticker from the watchlist in the database."""
        return self._portfolio_repo.delete_tracked_asset(ticker)

    @hybridmethod
    def save_dividend_correction(self, ticker: str, year: int, total_value: float) -> bool:
        """Saves or updates a manual dividend correction inside the SQLite database."""
        return self._portfolio_repo.insert_dividend_correction(ticker, year, total_value)

    @hybridmethod
    def get_dividend_corrections(self, ticker: str) -> dict:
        """Returns all custom dividend corrections registered for a specific ticker."""
        try:
            return self._portfolio_repo.get_dividend_corrections(ticker)
        except Exception:
            return {}

    @hybridmethod
    def get_market_analysis_data(
        self, tracked_tickers: list[str], target_yield: float
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """
        Aggregates real-time Yahoo Finance indicators and local metadata
        for tracked watchlist tickers, returning a tuple of (df_display, df_market).
        """
        from core.constants import (
            CEILING_PRICE,
            CURRENT_DY,
            CURRENT_PRICE,
            MARKET_AVG_DIV_5Y,
            MARKET_AVG_DY_5Y,
            MARKET_DIVIDENDS_5Y,
            MARKET_HIGH_52W,
            MARKET_LOW_52W,
            MARKET_NAME,
            MARKET_PB,
            MARKET_PE,
            MARKET_ROE,
            NAME,
        )
        from core.strings import (
            DISPLAY_AVG_5Y,
            DISPLAY_CEILING,
            DISPLAY_COMPANY,
            DISPLAY_DY_AVG_5Y,
            DISPLAY_DY_CURRENT,
            DISPLAY_P_L,
            DISPLAY_P_VP,
            DISPLAY_QUOTE,
            DISPLAY_ROE,
            DISPLAY_TICKER,
        )

        catalog = self._market_data_api.load_assets_catalog()
        market_rows = []
        prefetch = getattr(self._market_analysis_api, "prefetch_tickers", None)
        if callable(prefetch):
            prefetch(tracked_tickers)
        for t in tracked_tickers:
            details = self._market_analysis_api.get_ticker_market_analysis(
                t, target_yield_pct=target_yield
            )
            metadata = self._resolve_asset_metadata(catalog, t)

            if details:
                current_year = datetime.date.today().year
                last_5_years = [current_year - i for i in range(1, 6)]

                row_data = {
                    DISPLAY_TICKER: t,
                    DISPLAY_COMPANY: details.get(MARKET_NAME, metadata.get(NAME, t))
                    if not catalog.empty and t in catalog.index
                    else metadata["name"],
                    DISPLAY_QUOTE: details.get(CURRENT_PRICE, 0.0),
                    DISPLAY_CEILING: details.get(CEILING_PRICE, 0.0),
                    DISPLAY_P_VP: details.get(MARKET_PB, 0.0),
                    DISPLAY_P_L: details.get(MARKET_PE, 0.0),
                    DISPLAY_DY_CURRENT: details.get(CURRENT_DY, 0.0),
                    DISPLAY_ROE: details.get(MARKET_ROE, 0.0),
                    MARKET_LOW_52W: details.get(MARKET_LOW_52W, 0.0),
                    MARKET_HIGH_52W: details.get(MARKET_HIGH_52W, 0.0),
                    MARKET_AVG_DIV_5Y: details.get(MARKET_AVG_DIV_5Y, 0.0),
                    MARKET_AVG_DY_5Y: details.get(MARKET_AVG_DY_5Y, 0.0),
                }

                for yr in last_5_years:
                    row_data[f"Div {yr}"] = details.get(MARKET_DIVIDENDS_5Y, {}).get(yr, 0.0)

                market_rows.append(row_data)

        if not market_rows:
            return pd.DataFrame(), pd.DataFrame()

        df_market = pd.DataFrame(market_rows)

        df_display = pd.DataFrame()
        df_display[DISPLAY_TICKER] = df_market[DISPLAY_TICKER]
        df_display[DISPLAY_COMPANY] = df_market[DISPLAY_COMPANY]
        df_display[DISPLAY_QUOTE] = df_market[DISPLAY_QUOTE]
        df_display[DISPLAY_CEILING] = df_market[DISPLAY_CEILING]

        current_year = datetime.date.today().year
        last_5_years = [current_year - i for i in range(1, 6)]
        for yr in last_5_years:
            df_display[f"Div {yr}"] = df_market[f"Div {yr}"]

        df_display[DISPLAY_AVG_5Y] = df_market[MARKET_AVG_DIV_5Y]
        df_display[DISPLAY_DY_AVG_5Y] = df_market[MARKET_AVG_DY_5Y]
        df_display[DISPLAY_P_VP] = df_market[DISPLAY_P_VP]
        df_display[DISPLAY_P_L] = df_market[DISPLAY_P_L]
        df_display[DISPLAY_DY_CURRENT] = df_market[DISPLAY_DY_CURRENT]
        df_display[DISPLAY_ROE] = df_market[DISPLAY_ROE]

        return df_display, df_market
