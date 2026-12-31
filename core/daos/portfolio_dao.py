import json
import unicodedata

import pandas as pd

from core.activity import ACTIVITY_EVENT_FIELDS, ACTIVITY_PAGE_SIZE, activity_event
from core.b3_reconciliation import B3ImportContext, B3ImportRequest, B3ReconciliationPolicy
from core.daos.dividend_sync import DividendSyncRepository
from core.daos.movement_editing import MovementEditingRepository
from core.database import db
from core.portfolio_read import PortfolioLedger

_ACTIVITY_SQL = """
    SELECT t.id, 'transaction' AS source, t.date, t.ticker,
           t.transaction_type AS event_type, t.quantity, t.unit_price,
           t.fees, t.cost_status, b.event_kind, b.source_record, NULL AS total_value
    FROM transactions t LEFT JOIN b3_import_records b ON b.transaction_id = t.id
    UNION ALL
    SELECT id, 'dividend', date, ticker, dividend_type, quantity, unit_price,
           NULL, NULL, NULL, NULL, total_value FROM dividends
"""


class PortfolioDAO(DividendSyncRepository, MovementEditingRepository):
    """Data Access Object (DAO) for managing SQLite database access on database/portfolio.db."""

    def __init__(self, db_manager=None):
        self.db = db_manager or db

    def get_personal_connection(self):
        """Delegates and returns an active SQLite database connection."""
        return self.db.get_personal_connection()

    def load_ledger(self) -> PortfolioLedger:
        """Read all financial records and their revision in one SQLite snapshot."""
        conn = self.get_personal_connection()
        try:
            conn.execute("BEGIN")
            revision = int(
                conn.execute("SELECT revision FROM portfolio_projection_state").fetchone()[0]
            )
            transactions = pd.read_sql_query(
                "SELECT t.id, t.date, t.ticker, t.transaction_type, t.quantity, t.unit_price, "
                "t.fees, t.cost_status, b.event_kind FROM transactions t "
                "LEFT JOIN b3_import_records b ON b.transaction_id=t.id ORDER BY t.date, t.id",
                conn,
            )
            dividends = pd.read_sql_query(
                "SELECT id, date, ticker, dividend_type, total_value, quantity, unit_price "
                "FROM dividends ORDER BY date, id",
                conn,
            )
            return PortfolioLedger(transactions, dividends, revision)
        finally:
            conn.close()

    def get_local_projection_revision(self) -> int:
        """Return the revision that keys discardable local portfolio projections."""
        conn = self.get_personal_connection()
        try:
            return int(
                conn.execute("SELECT revision FROM portfolio_projection_state").fetchone()[0]
            )
        finally:
            conn.close()

    def get_manual_trade_candidates(self, record: dict) -> list[dict]:
        """Return unlinked manual trades with matching identity and a plausible settlement gap."""
        matching_date = record["date"]
        minimum_gap, maximum_gap = B3ReconciliationPolicy.date_gap(record)
        conn = self.get_personal_connection()
        try:
            already_imported = self._find_imported_source(conn, record)
            if already_imported:
                return []
            rows = conn.execute(
                """
                SELECT id, date, ticker, transaction_type, quantity, unit_price, fees
                FROM transactions
                WHERE transaction_origin='MANUAL' AND ticker=? AND transaction_type=?
                  AND julianday(?) - julianday(date) BETWEEN ? AND ?
                  AND id NOT IN (
                      SELECT transaction_id FROM b3_import_records
                      WHERE transaction_id IS NOT NULL
                  )
                  AND id NOT IN (
                      SELECT transaction_id FROM b3_manual_reconciliations
                  )
                ORDER BY date, id
                """,
                (
                    record["ticker"],
                    record["transaction_type"],
                    matching_date,
                    minimum_gap,
                    maximum_gap,
                ),
            ).fetchall()
            columns = (
                "id",
                "date",
                "ticker",
                "transaction_type",
                "quantity",
                "unit_price",
                "fees",
            )
            return [dict(zip(columns, row, strict=True)) for row in rows]
        finally:
            conn.close()

    @staticmethod
    def _canonical_source_text(value) -> str:
        return (
            unicodedata.normalize("NFKD", str(value).strip())
            .encode("ascii", "ignore")
            .decode()
            .casefold()
        )

    @staticmethod
    def _find_imported_source(conn, record: dict):
        """Keep existing reconciliations idempotent when obsolete date metadata is removed."""
        existing = conn.execute(
            "SELECT transaction_id FROM b3_import_records WHERE source_key=?",
            (record["source_key"],),
        ).fetchone()
        if existing is not None:
            return existing
        source = json.loads(record["source_record"])

        def comparable(source_record):
            return {
                key: PortfolioDAO._canonical_source_text(value)
                if key in ("movement", "direction", "institution")
                else value
                for key, value in source_record.items()
                if key not in ("trade_date", "settlement_date")
            }

        expected_source = comparable(source)
        previous_sources = conn.execute(
            "SELECT transaction_id, source_record FROM b3_import_records WHERE status='RECONCILED'"
        ).fetchall()
        for transaction_id, previous_source in previous_sources:
            if comparable(json.loads(previous_source)) == expected_source:
                return (transaction_id,)
        return None

    def import_b3_transaction(self, request: B3ImportRequest, context: B3ImportContext) -> bool:
        """Persist source identity and ledger effect together under a SQLite write lock."""
        record = request.record
        conn = self.get_personal_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing_source = self._find_imported_source(conn, record)
            if existing_source:
                if existing_source[0] is not None:
                    context.consumed_transaction_ids.add(existing_source[0])
                return False
            if request.confirmed_manual_ids is not None:
                manual_ids = request.confirmed_manual_ids
                if not self._link_manual_trade_group(conn, record, manual_ids):
                    conn.rollback()
                    raise ValueError("A seleção manual não corresponde mais à linha B3.")
                conn.commit()
                return True
            ignored = record["transaction_type"] == "TRANSFER_OUT" or record.get(
                "matched_custody_transfer", False
            )
            if record["event_kind"] == "CUSTODY" and not ignored:
                history = pd.read_sql_query(
                    """
                    SELECT t.*, b.event_kind
                    FROM transactions t
                    LEFT JOIN b3_import_records b ON b.transaction_id = t.id
                    WHERE t.ticker = ? AND t.date < ?
                    ORDER BY t.date, t.id
                    """,
                    conn,
                    params=(record["ticker"], record["date"]),
                )
                ignored = B3ReconciliationPolicy.has_sufficient_cost_history(
                    history, record["quantity"]
                )
            transaction_id = None
            created = False
            reconciled_legacy = False
            reconciled_b3 = None
            if not ignored:
                values = tuple(
                    record[key]
                    for key in (
                        "date",
                        "ticker",
                        "transaction_type",
                        "quantity",
                        "unit_price",
                        "fees",
                    )
                )
                exact_query = """
                    SELECT id FROM transactions
                    WHERE date=? AND ticker=? AND transaction_type=? AND quantity=?
                      AND unit_price=? AND fees=?
                      AND id NOT IN (SELECT transaction_id FROM b3_import_records WHERE transaction_id IS NOT NULL)
                      AND id NOT IN (SELECT transaction_id FROM b3_manual_reconciliations)
                """
                if record["event_kind"] == "TRADE":
                    exact_query += " AND transaction_origin != 'MANUAL'"
                if record["cost_status"] == "PENDING":
                    exact_query += " AND transaction_origin NOT IN ('MANUAL', 'LEGACY')"
                existing = conn.execute(exact_query, values).fetchone()
                legacy_custody = None
                if record["event_kind"] == "CUSTODY" and record["cost_status"] == "PENDING":
                    legacy_custody = self._find_legacy_custody_transaction(conn, record, context)
                    if legacy_custody is not None:
                        existing = (legacy_custody,)
                        reconciled_legacy = True
                elif record["event_kind"] == "TRADE" and record["cost_status"] == "PENDING":
                    legacy_correction = self._find_legacy_parser_correction(conn, record)
                    if legacy_correction is not None:
                        existing = (legacy_correction,)
                        reconciled_legacy = True
                reconciled_b3 = self._find_reconcilable_b3_transaction(conn, record, context)
                if reconciled_b3 is not None:
                    existing = (reconciled_b3[0],)
                    conn.execute(
                        "UPDATE transactions SET transaction_origin='B3' WHERE id=? AND transaction_origin='LEGACY'",
                        (reconciled_b3[0],),
                    )
                if existing:
                    transaction_id = existing[0]
                    if record["cost_status"] == "PENDING":
                        conn.execute(
                            "UPDATE transactions SET transaction_origin='B3' WHERE id=? AND transaction_origin='LEGACY'",
                            (transaction_id,),
                        )
                    if reconciled_b3 is not None and (
                        reconciled_b3[1] == "PENDING"
                        or (reconciled_b3[1] == "KNOWN" and reconciled_b3[2])
                    ):
                        conn.execute(
                            "UPDATE transactions SET unit_price=?, fees=?, cost_status=? WHERE id=?",
                            (
                                record["unit_price"],
                                record["fees"],
                                record["cost_status"],
                                transaction_id,
                            ),
                        )
                        if not (reconciled_b3[1] == "KNOWN" and reconciled_b3[2]):
                            conn.execute(
                                "UPDATE b3_import_records SET source_key=?, source_record=?, event_kind=?, status=? WHERE transaction_id=?",
                                (
                                    record["source_key"],
                                    record["source_record"],
                                    record["event_kind"],
                                    "IMPORTED",
                                    transaction_id,
                                ),
                            )
                        # Keep the original known identity so older exports remain idempotent.
                    elif legacy_custody is None and reconciled_b3 is None:
                        conn.execute(
                            "UPDATE transactions SET cost_status=? WHERE id=?",
                            (record["cost_status"], transaction_id),
                        )
                else:
                    cursor = conn.execute(
                        """INSERT INTO transactions
                        (date, ticker, transaction_type, quantity, unit_price, fees,
                         cost_status, transaction_origin)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            *values,
                            record["cost_status"],
                            "B3",
                        ),
                    )
                    transaction_id = cursor.lastrowid
                    created = True
            if reconciled_legacy:
                conn.execute(
                    "UPDATE transactions SET transaction_origin='B3' WHERE id=?",
                    (transaction_id,),
                )
                updated = conn.execute(
                    "UPDATE b3_import_records SET source_key=?, source_record=?, event_kind=?, status=? WHERE transaction_id=?",
                    (
                        record["source_key"],
                        record["source_record"],
                        record["event_kind"],
                        "IMPORTED",
                        transaction_id,
                    ),
                ).rowcount
                if updated == 0:
                    conn.execute(
                        "INSERT INTO b3_import_records (source_key, source_record, event_kind, transaction_id, status) VALUES (?, ?, ?, ?, ?)",
                        (
                            record["source_key"],
                            record["source_record"],
                            record["event_kind"],
                            transaction_id,
                            "IMPORTED",
                        ),
                    )
            elif reconciled_b3 is None:
                conn.execute(
                    "INSERT INTO b3_import_records (source_key, source_record, event_kind, transaction_id, status) VALUES (?, ?, ?, ?, ?)",
                    (
                        record["source_key"],
                        record["source_record"],
                        record["event_kind"],
                        transaction_id,
                        "IGNORED" if ignored else "IMPORTED",
                    ),
                )
            conn.commit()
            if reconciled_b3 is not None:
                context.consumed_transaction_ids.add(reconciled_b3[0])
            return created
        finally:
            conn.close()

    @staticmethod
    def _link_manual_trade_group(conn, record: dict, manual_ids: tuple[int, ...]) -> bool:
        """Validate and link a B3 aggregate to its original manual trade rows atomically."""
        if not manual_ids or len(set(manual_ids)) != len(manual_ids):
            return False
        placeholders = ",".join("?" for _ in manual_ids)
        rows = conn.execute(
            f"""SELECT id, date, ticker, transaction_type, quantity, unit_price,
                       transaction_origin
                FROM transactions WHERE id IN ({placeholders})""",
            manual_ids,
        ).fetchall()
        if len(rows) != len(manual_ids):
            return False
        columns = (
            "id",
            "date",
            "ticker",
            "transaction_type",
            "quantity",
            "unit_price",
            "transaction_origin",
        )
        manual_records = [dict(zip(columns, row, strict=True)) for row in rows]
        if not B3ReconciliationPolicy.matches_manual_group(record, manual_records):
            return False
        if conn.execute(
            f"""SELECT transaction_id FROM b3_manual_reconciliations
                WHERE transaction_id IN ({placeholders})
                UNION ALL
                SELECT transaction_id FROM b3_import_records
                WHERE transaction_id IN ({placeholders})
                LIMIT 1""",
            manual_ids * 2,
        ).fetchone():
            return False
        conn.execute(
            """INSERT INTO b3_import_records
               (source_key, source_record, event_kind, transaction_id, status)
               VALUES (?, ?, ?, NULL, 'RECONCILED')""",
            (record["source_key"], record["source_record"], record["event_kind"]),
        )
        conn.executemany(
            "INSERT INTO b3_manual_reconciliations (source_key, transaction_id) VALUES (?, ?)",
            [(record["source_key"], transaction_id) for transaction_id in manual_ids],
        )
        return True

    @staticmethod
    def _find_legacy_custody_transaction(
        conn, record: dict, context: B3ImportContext
    ) -> int | None:
        """Finds an already-provenanced custody entry with a superseded source key."""
        source = json.loads(record["source_record"])
        candidates = conn.execute(
            """
            SELECT t.id, b.source_record
            FROM transactions t
            JOIN b3_import_records b ON b.transaction_id = t.id
            WHERE t.date = ? AND t.ticker = ? AND t.transaction_type = 'BUY'
              AND t.quantity = ? AND t.unit_price > 0 AND b.event_kind = 'CUSTODY'
            ORDER BY t.id
            """,
            (record["date"], record["ticker"], record["quantity"]),
        ).fetchall()
        for candidate_id, old_source_json in candidates:
            if candidate_id in context.consumed_transaction_ids:
                continue
            old_source = json.loads(old_source_json)
            stable_fields = ("date", "ticker", "quantity", "direction", "institution")
            if all(
                (
                    old_source.get(field) == source.get(field)
                    if field == "quantity"
                    else PortfolioDAO._canonical_source_text(old_source.get(field, ""))
                    == PortfolioDAO._canonical_source_text(source.get(field, ""))
                )
                for field in stable_fields
            ):
                return candidate_id
        return None

    @staticmethod
    def _find_reconcilable_b3_transaction(
        conn, record: dict, context: B3ImportContext
    ) -> tuple[int, str, bool] | None:
        """Finds a B3 transaction whose stable source fields still match."""
        source = json.loads(record["source_record"])
        candidates = conn.execute(
            """
            SELECT t.id, t.cost_status, t.unit_price, t.fees, b.source_record
            FROM transactions t
            JOIN b3_import_records b ON b.transaction_id = t.id
            WHERE t.date = ? AND t.ticker = ? AND t.transaction_type = ?
              AND t.quantity = ? AND t.cost_status IN ('PENDING', 'CORRECTED', 'KNOWN')
              AND b.event_kind = ?
            ORDER BY t.id
            """,
            (
                record["date"],
                record["ticker"],
                record["transaction_type"],
                record["quantity"],
                record["event_kind"],
            ),
        ).fetchall()
        stable_fields = ("date", "ticker", "movement", "direction", "institution")
        matches = []
        for candidate_id, cost_status, unit_price, fees, old_source_json in candidates:
            if candidate_id in context.consumed_transaction_ids:
                continue
            old_source = json.loads(old_source_json)
            same_occurrence = (
                "occurrence" not in old_source
                or "occurrence" not in source
                or old_source["occurrence"] == source["occurrence"]
            )
            same_current_cost = (
                abs(unit_price - record["unit_price"]) < 1e-9 and abs(fees - record["fees"]) < 1e-9
            )
            same_reported_total = (
                old_source.get("price", 0) == 0
                and source.get("price", 0) > 0
                and abs(old_source.get("value", 0) - source.get("value", 0)) < 1e-9
            )
            if (
                cost_status == "KNOWN"
                and record["cost_status"] == "KNOWN"
                and not same_current_cost
                and not same_reported_total
                and not same_occurrence
            ):
                continue
            if all(
                PortfolioDAO._canonical_source_text(old_source.get(field, ""))
                == PortfolioDAO._canonical_source_text(source.get(field, ""))
                for field in stable_fields
            ) and old_source.get("quantity") == source.get("quantity"):
                matches.append(
                    {
                        "id": candidate_id,
                        "status": cost_status,
                        "same_occurrence": same_occurrence,
                        "same_current_cost": same_current_cost,
                        "same_reported_total": same_reported_total,
                        "same_corrected_cost": cost_status == "CORRECTED" and same_current_cost,
                    }
                )
        if record["cost_status"] == "KNOWN":
            exact_known = [
                match
                for match in matches
                if match["status"] == "KNOWN"
                and match["same_current_cost"]
                and match["same_occurrence"]
            ]
            if len(exact_known) == 1:
                return exact_known[0]["id"], exact_known[0]["status"], False
            known_price_population = [
                match
                for match in matches
                if match["status"] == "KNOWN"
                and match["same_reported_total"]
                and match["same_occurrence"]
            ]
            if len(known_price_population) == 1:
                return (
                    known_price_population[0]["id"],
                    known_price_population[0]["status"],
                    True,
                )
            # A changed known cost has no stable identity in a partial export:
            # occurrence numbers are recomputed for each import. Keep the new
            # trade instead of overwriting an existing one without evidence.
            exact_correction = [
                match
                for match in matches
                if match["same_corrected_cost"] and match["same_occurrence"]
            ]
            if len(exact_correction) == 1:
                return exact_correction[0]["id"], exact_correction[0]["status"], False
            corrected_cost = [match for match in matches if match["same_corrected_cost"]]
            if len(corrected_cost) == 1:
                return corrected_cost[0]["id"], corrected_cost[0]["status"], False
            pending_occurrence = [
                match
                for match in matches
                if match["status"] == "PENDING" and match["same_occurrence"]
            ]
            if len(pending_occurrence) == 1:
                return pending_occurrence[0]["id"], pending_occurrence[0]["status"], False
            pending = [match for match in matches if match["status"] == "PENDING"]
            if len(pending) == 1:
                return pending[0]["id"], pending[0]["status"], False
        occurrence_matches = [
            match
            for match in matches
            if match["same_occurrence"]
            and not (
                match["status"] == "KNOWN"
                and record["cost_status"] == "KNOWN"
                and not match["same_current_cost"]
                and not match["same_reported_total"]
            )
        ]
        if len(occurrence_matches) == 1:
            return occurrence_matches[0]["id"], occurrence_matches[0]["status"], False
        return None

    @staticmethod
    def _find_legacy_parser_correction(conn, record: dict) -> int | None:
        """Finds a transaction produced by a known correction in the old B3 parser."""
        legacy_signature = {
            "date": "2021-04-30",
            "ticker": "CXSE3",
            "transaction_type": "BUY",
            "quantity": 340,
            "unit_price": 9.67,
        }
        if any(
            record[field] != legacy_signature[field]
            for field in legacy_signature
            if field != "unit_price"
        ):
            return None
        candidates = conn.execute(
            """
            SELECT t.id
            FROM transactions t
            WHERE t.date = ? AND t.ticker = ? AND t.transaction_type = ?
              AND t.quantity = ? AND t.unit_price = ? AND t.fees = 0
              AND t.transaction_origin = 'LEGACY'
              AND NOT EXISTS (
                  SELECT 1 FROM b3_import_records b WHERE b.transaction_id = t.id
              )
            ORDER BY t.id
            """,
            (
                record["date"],
                record["ticker"],
                record["transaction_type"],
                record["quantity"],
                legacy_signature["unit_price"],
            ),
        ).fetchall()
        return candidates[0][0] if len(candidates) == 1 else None

    def get_pending_costs(self) -> pd.DataFrame:
        conn = self.get_personal_connection()
        try:
            return pd.read_sql_query(
                "SELECT t.id, t.date, t.ticker, t.quantity, b.source_record FROM transactions t JOIN b3_import_records b ON b.transaction_id=t.id WHERE t.cost_status='PENDING' ORDER BY t.date, t.id",
                conn,
            )
        finally:
            conn.close()

    def resolve_pending_cost(self, transaction_id: int, unit_price: float, fees: float) -> bool:
        conn = self.get_personal_connection()
        try:
            cursor = conn.execute(
                "UPDATE transactions SET unit_price=?, fees=?, cost_status='CORRECTED' WHERE id=? AND cost_status='PENDING'",
                (unit_price, fees, transaction_id),
            )
            conn.commit()
            return cursor.rowcount == 1
        finally:
            conn.close()

    def ignore_pending_cost(self, transaction_id: int, expected_revision: int) -> bool:
        """Discard a pending B3 ledger effect while retaining its import identity."""
        conn = self.get_personal_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            revision = conn.execute("SELECT revision FROM portfolio_projection_state").fetchone()[0]
            if revision != expected_revision:
                raise ValueError(
                    "A carteira mudou. Atualize a página e revise a entrada novamente."
                )
            pending = conn.execute(
                """
                SELECT t.id FROM transactions t
                JOIN b3_import_records b ON b.transaction_id=t.id
                WHERE t.id=? AND t.cost_status='PENDING' AND t.transaction_origin='B3'
                  AND NOT EXISTS (
                      SELECT 1 FROM b3_manual_reconciliations m WHERE m.transaction_id=t.id
                  )
                """,
                (transaction_id,),
            ).fetchone()
            if pending is None:
                return False
            conn.execute(
                "UPDATE b3_import_records SET transaction_id=NULL, status='IGNORED' "
                "WHERE transaction_id=?",
                (transaction_id,),
            )
            conn.execute("DELETE FROM transactions WHERE id=?", (transaction_id,))
            conn.execute("UPDATE portfolio_projection_state SET revision=revision+1 WHERE id=1")
            conn.commit()
            return True
        finally:
            conn.close()

    def find_transaction(
        self,
        date: str,
        ticker: str,
        transaction_type: str,
        quantity: int,
        unit_price: float,
        fees: float,
    ) -> bool:
        """Returns True if a matching transaction exists in the database."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT id FROM transactions
                WHERE date = ? AND ticker = ? AND transaction_type = ? AND quantity = ? AND unit_price = ? AND fees = ?
            """,
                (date, ticker, transaction_type, quantity, unit_price, fees),
            )
            return cursor.fetchone() is not None
        finally:
            conn.close()

    def insert_transaction(
        self,
        date: str,
        ticker: str,
        transaction_type: str,
        quantity: int,
        unit_price: float,
        fees: float,
    ) -> bool:
        """Inserts a new transaction into the transactions table."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                INSERT INTO transactions
                (date, ticker, transaction_type, quantity, unit_price, fees,
                 transaction_origin)
                VALUES (?, ?, ?, ?, ?, ?, 'MANUAL')
            """,
                (date, ticker, transaction_type, quantity, unit_price, fees),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def find_dividend(self, date: str, ticker: str, dividend_type: str, total_value: float) -> bool:
        """Returns True if a matching dividend receipt exists in the database."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT id FROM dividends
                WHERE date = ? AND ticker = ? AND dividend_type = ? AND total_value = ?
            """,
                (date, ticker, dividend_type, total_value),
            )
            return cursor.fetchone() is not None
        finally:
            conn.close()

    def insert_dividend(
        self,
        date: str,
        ticker: str,
        dividend_type: str,
        total_value: float,
        quantity: float | None = None,
        unit_price: float | None = None,
    ) -> bool:
        """Insert a receipt or atomically complete its missing metadata on reimport."""
        conn = self.get_personal_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            changed, _ = self._upsert_dividend_receipt(
                conn,
                date,
                ticker,
                dividend_type,
                total_value,
                quantity,
                unit_price,
                origin="MANUAL",
            )
            conn.commit()
            return changed
        except Exception:
            return False
        finally:
            conn.close()

    @staticmethod
    def _upsert_dividend_receipt(
        conn, date, ticker, kind, total, quantity, unit_price, *, origin="LEGACY"
    ):
        existing = conn.execute(
            "SELECT id, quantity, unit_price FROM dividends "
            "WHERE date=? AND ticker=? AND dividend_type=? AND total_value=?",
            (date, ticker, kind, total),
        ).fetchall()
        if existing:
            if len(existing) != 1:
                return False, None
            receipt_id, stored_quantity, stored_price = existing[0]
            if (
                stored_quantity is not None and quantity is not None and stored_quantity != quantity
            ) or (
                stored_price is not None and unit_price is not None and stored_price != unit_price
            ):
                return False, None
            cursor = conn.execute(
                "UPDATE dividends SET quantity=COALESCE(quantity, ?), "
                "unit_price=COALESCE(unit_price, ?) WHERE id=? AND "
                "((quantity IS NULL AND ? IS NOT NULL) OR "
                "(unit_price IS NULL AND ? IS NOT NULL))",
                (quantity, unit_price, receipt_id, quantity, unit_price),
            )
            return cursor.rowcount > 0, receipt_id
        cursor = conn.execute(
            "INSERT INTO dividends (date,ticker,dividend_type,total_value,quantity,unit_price,dividend_origin) "
            "VALUES (?,?,?,?,?,?,?)",
            (date, ticker, kind, total, quantity, unit_price, origin),
        )
        return True, cursor.lastrowid

    def get_quantity_on_date(self, ticker: str, date_str: str, conn=None) -> int:
        """Returns the sum of quantities owned of a specific ticker on or before a given date."""
        ticker = ticker.upper().strip()
        local_conn = conn if conn is not None else self.get_personal_connection()
        cursor = local_conn.cursor()
        try:
            cursor.execute(
                """
                SELECT transaction_type, quantity
                FROM transactions
                WHERE ticker = ? AND date <= ?
                ORDER BY date ASC, id ASC
            """,
                (ticker, date_str),
            )
            rows = cursor.fetchall()
            qty = 0
            for t_type, q in rows:
                if t_type == "BUY":
                    qty += q
                elif t_type == "SELL":
                    qty = max(0, qty - q)
                elif t_type == "GROUP":
                    qty = q
            return qty
        finally:
            if conn is None:
                local_conn.close()

    def get_transactions_by_ticker(self, ticker: str) -> pd.DataFrame:
        """Returns all transactions for a ticker as a DataFrame."""
        ticker = ticker.upper().strip()
        conn = self.get_personal_connection()
        try:
            return pd.read_sql_query(
                "SELECT t.date, CASE WHEN b.event_kind='CUSTODY' THEN 'TRANSFER_IN' ELSE t.transaction_type END AS transaction_type, t.quantity, t.unit_price, t.fees, t.cost_status, b.event_kind FROM transactions t LEFT JOIN b3_import_records b ON b.transaction_id=t.id WHERE t.ticker = ? ORDER BY t.date, t.id",
                conn,
                params=(ticker,),
            )
        finally:
            conn.close()

    def get_transactions_by_ticker_desc(self, ticker: str) -> pd.DataFrame:
        """Returns all transactions for a specific asset ordered by date descending."""
        ticker = ticker.upper().strip()
        conn = self.get_personal_connection()
        try:
            return pd.read_sql_query(
                "SELECT date as Data, "
                "CASE WHEN EXISTS (SELECT 1 FROM b3_import_records b WHERE b.transaction_id=transactions.id AND b.event_kind='CUSTODY') THEN 'Transferência recebida' "
                "     WHEN transaction_type='BUY' THEN 'Compra' "
                "     WHEN transaction_type='SELL' THEN 'Venda' "
                "     ELSE 'Grupamento' END as Operação, "
                "quantity as Quantidade, unit_price as [Valor Unitário], "
                "CASE WHEN transaction_type='SELL' "
                "     THEN (quantity * unit_price - fees) "
                "     ELSE (quantity * unit_price + fees) END as [Valor Total], "
                "CASE WHEN cost_status='PENDING' THEN 'Custo pendente' WHEN cost_status='CORRECTED' THEN 'Regularizado' ELSE 'Informado' END AS [Situação do custo] "
                "FROM transactions WHERE ticker = ? ORDER BY date DESC",
                conn,
                params=(ticker,),
            )
        finally:
            conn.close()

    def get_dividends_by_ticker(self, ticker: str) -> pd.DataFrame:
        """Returns all dividends for a ticker as a DataFrame."""
        ticker = ticker.upper().strip()
        conn = self.get_personal_connection()
        try:
            return pd.read_sql_query(
                "SELECT date as Data, CASE WHEN dividend_type='DIVIDEND' THEN 'Dividendo' WHEN dividend_type='JCP' THEN 'JCP' ELSE 'Rendimento' END as Tipo, total_value as Total, quantity, unit_price FROM dividends WHERE ticker = ? ORDER BY date DESC",
                conn,
                params=(ticker,),
            )
        finally:
            conn.close()

    def get_years_with_dividends(self) -> list:
        """Returns a sorted list of unique years in dividends table."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT DISTINCT strftime('%Y', date) as yr FROM dividends WHERE date IS NOT NULL ORDER BY yr DESC"
            )
            return [row[0] for row in cursor.fetchall() if row[0] is not None]
        finally:
            conn.close()

    def get_asset_years_with_dividends(self, ticker: str) -> list:
        """Returns unique dividend years for a specific ticker."""
        ticker = ticker.upper().strip()
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT DISTINCT strftime('%Y', date) as yr FROM dividends WHERE ticker = ? AND date IS NOT NULL ORDER BY yr DESC",
                (ticker,),
            )
            return [row[0] for row in cursor.fetchall() if row[0] is not None]
        finally:
            conn.close()

    def get_annual_dividend_types_sum(self, year: str) -> list:
        """Returns aggregated SUM of dividend types for a specific year."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT dividend_type, SUM(total_value)
                FROM dividends
                WHERE strftime('%Y', date) = ?
                GROUP BY dividend_type
            """,
                (year,),
            )
            return cursor.fetchall()
        finally:
            conn.close()

    def get_asset_annual_dividend_types_sum(self, ticker: str, year: str) -> list:
        """Returns aggregated SUM of dividend types for a specific ticker and year."""
        ticker = ticker.upper().strip()
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT dividend_type, SUM(total_value)
                FROM dividends
                WHERE ticker = ? AND strftime('%Y', date) = ?
                GROUP BY dividend_type
            """,
                (ticker, year),
            )
            return cursor.fetchall()
        finally:
            conn.close()

    def get_tracked_assets(self) -> list:
        """Returns watchlist tickers from tracked_market_assets."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT ticker FROM tracked_market_assets ORDER BY ticker ASC")
            return [row[0] for row in cursor.fetchall()]
        finally:
            conn.close()

    def insert_tracked_asset(self, ticker: str) -> bool:
        """Inserts or replaces a tracked asset in the database."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "INSERT OR REPLACE INTO tracked_market_assets (ticker) VALUES (?)",
                (ticker.upper().strip(),),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def delete_tracked_asset(self, ticker: str) -> bool:
        """Removes a tracked asset from tracked_market_assets."""
        conn = db.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "DELETE FROM tracked_market_assets WHERE ticker = ?", (ticker.upper().strip(),)
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def insert_dividend_correction(self, ticker: str, year: int, total_value: float) -> bool:
        """Inserts or replaces a manual dividend correction."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "INSERT OR REPLACE INTO dividend_corrections (ticker, year, total_value) VALUES (?, ?, ?)",
                (ticker.upper().strip(), int(year), float(total_value)),
            )
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    def get_dividend_corrections(self, ticker: str) -> dict:
        """Returns registered dividend corrections for a specific ticker."""
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT year, total_value FROM dividend_corrections WHERE ticker = ? ORDER BY year DESC",
                (ticker.upper().strip(),),
            )
            return {row[0]: row[1] for row in cursor.fetchall()}
        finally:
            conn.close()

    def get_activity_records(self, limit: int | None = None) -> pd.DataFrame:
        """Read both activity sources in one snapshot of the active portfolio."""
        conn = self.get_personal_connection()
        try:
            records = pd.read_sql_query(
                _ACTIVITY_SQL + " ORDER BY date DESC, source DESC, id DESC LIMIT ?",
                conn,
                params=(-1 if limit is None else limit,),
            )
            return self._normalize_activity_numbers(records)
        finally:
            conn.close()

    def get_activity_tickers(self) -> list[str]:
        """Include every recorded ticker, including assets with no remaining position."""
        conn = self.get_personal_connection()
        try:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT ticker FROM transactions UNION SELECT ticker FROM dividends ORDER BY ticker"
                )
            ]
        finally:
            conn.close()

    def get_activity_page_records(self, page, start_date, end_date, event, ticker) -> dict:
        """Count and read a bounded page in the same SQLite read snapshot."""
        clauses, params = [], []
        for column, operator, value in (
            ("date", ">=", start_date),
            ("date", "<=", end_date),
            ("ticker", "=", ticker),
        ):
            if value is not None:
                clauses.append(f"{column} {operator} ?")
                params.append(value)
        if event is not None:
            clauses.append(
                "activity_event(source, event_type, event_kind, source_record, "
                "cost_status, unit_price, fees) = ?"
            )
            params.append(event)
        query = f"SELECT * FROM ({_ACTIVITY_SQL})"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        conn = self.get_personal_connection()
        try:
            conn.create_function(
                "activity_event",
                7,
                lambda *values: activity_event(
                    {
                        field: self._read_legacy_number(value)
                        if field in ("unit_price", "fees")
                        else value
                        for field, value in zip(ACTIVITY_EVENT_FIELDS, values, strict=True)
                    }
                ),
                deterministic=True,
            )
            conn.execute("BEGIN")
            total = conn.execute(f"SELECT COUNT(*) FROM ({query})", params).fetchone()[0]
            pages = max(1, (total + ACTIVITY_PAGE_SIZE - 1) // ACTIVITY_PAGE_SIZE)
            page = min(page, pages)
            records = pd.read_sql_query(
                query + " ORDER BY date DESC, source DESC, id DESC LIMIT ? OFFSET ?",
                conn,
                params=(*params, ACTIVITY_PAGE_SIZE, (page - 1) * ACTIVITY_PAGE_SIZE),
            )
            records = self._normalize_activity_numbers(records)
            dividend_links = self._linked_dividend_ids(conn)
            snapshots = {
                f"{row['source']}:{row['id']}": self._movement_snapshot(
                    conn, row["source"], int(row["id"]), dividend_links=dividend_links
                )
                for row in records.to_dict("records")
            }
            return {
                "records": records,
                "total": total,
                "page": page,
                "pages": pages,
                "edit_snapshots": snapshots,
            }
        finally:
            conn.close()

    def get_all_transactions(self) -> pd.DataFrame:
        """Returns all transactions in the database."""
        conn = self.get_personal_connection()
        try:
            return pd.read_sql_query(
                "SELECT t.date, t.ticker, t.transaction_type, t.quantity, t.unit_price, t.fees, t.cost_status, b.event_kind FROM transactions t LEFT JOIN b3_import_records b ON b.transaction_id=t.id ORDER BY t.date, t.id",
                conn,
            )
        finally:
            conn.close()

    def get_total_dividends_by_ticker(self, ticker: str) -> float:
        """Returns total dividends sum for a specific ticker."""
        ticker = ticker.upper().strip()
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT SUM(total_value) FROM dividends WHERE ticker = ?", (ticker,))
            res = cursor.fetchone()
            return res[0] if res and res[0] is not None else 0.0
        finally:
            conn.close()

    def get_dividends_by_ticker_since_date(self, ticker: str, limit_date: str) -> float:
        """Returns dividends sum since a specific date for a ticker."""
        ticker = ticker.upper().strip()
        conn = self.get_personal_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT SUM(total_value) FROM dividends WHERE ticker = ? AND date >= ?",
                (ticker, limit_date),
            )
            res = cursor.fetchone()
            return res[0] if res and res[0] is not None else 0.0
        finally:
            conn.close()

    def get_all_dividends(self) -> pd.DataFrame:
        """Returns all dividends in the database."""
        conn = self.get_personal_connection()
        try:
            return pd.read_sql_query("SELECT date, dividend_type, total_value FROM dividends", conn)
        finally:
            conn.close()

    def initialize_tables(self, conn) -> None:
        """Creates tables, runs migrations, and seeds defaults for the Portfolio/Transaction domain."""
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                ticker TEXT NOT NULL,
                transaction_type TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                unit_price REAL NOT NULL,
                fees REAL DEFAULT 0.0,
                transaction_origin TEXT NOT NULL DEFAULT 'LEGACY'
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS dividends (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                ticker TEXT NOT NULL,
                dividend_type TEXT NOT NULL,
                total_value REAL NOT NULL
            )
        """)

        dividend_columns = {row[1] for row in cursor.execute("PRAGMA table_info(dividends)")}
        if "dividend_origin" not in dividend_columns:
            cursor.execute(
                "ALTER TABLE dividends ADD COLUMN dividend_origin TEXT NOT NULL DEFAULT 'LEGACY'"
            )
        for column in ("quantity", "unit_price"):
            if column not in dividend_columns:
                cursor.execute(f"ALTER TABLE dividends ADD COLUMN {column} REAL")

        columns = {row[1] for row in cursor.execute("PRAGMA table_info(transactions)")}
        if "cost_status" not in columns:
            cursor.execute(
                "ALTER TABLE transactions ADD COLUMN cost_status TEXT NOT NULL DEFAULT 'KNOWN'"
            )
        if "transaction_origin" not in columns:
            cursor.execute(
                "ALTER TABLE transactions ADD COLUMN transaction_origin TEXT NOT NULL DEFAULT 'LEGACY'"
            )
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS b3_import_records (
                source_key TEXT PRIMARY KEY,
                source_record TEXT NOT NULL,
                event_kind TEXT NOT NULL,
                transaction_id INTEGER UNIQUE,
                status TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS b3_manual_reconciliations (
                source_key TEXT NOT NULL,
                transaction_id INTEGER NOT NULL UNIQUE,
                PRIMARY KEY (source_key, transaction_id)
            )
        """)
        cursor.execute("""
            UPDATE transactions SET transaction_origin='MANUAL'
            WHERE transaction_origin='B3' AND id IN (
                SELECT m.transaction_id
                FROM b3_manual_reconciliations m
                JOIN b3_import_records b ON b.source_key=m.source_key
                WHERE b.status='RECONCILED' AND b.event_kind='TRADE'
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tracked_market_assets (
                ticker TEXT PRIMARY KEY
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS dividend_corrections (
                ticker TEXT NOT NULL,
                year INTEGER NOT NULL,
                total_value REAL NOT NULL,
                PRIMARY KEY (ticker, year)
            )
        """)

        # Pre-seed BBAS3 and BBDC3 values if empty to keep out-of-the-box accuracy without Python hardcoding
        cursor.execute("SELECT COUNT(*) FROM dividend_corrections")
        if cursor.fetchone()[0] == 0:
            cursor.execute(
                "INSERT OR REPLACE INTO dividend_corrections (ticker, year, total_value) VALUES ('BBAS3', 2023, 2.29)"
            )
            cursor.execute(
                "INSERT OR REPLACE INTO dividend_corrections (ticker, year, total_value) VALUES ('BBAS3', 2024, 2.61)"
            )
            cursor.execute(
                "INSERT OR REPLACE INTO dividend_corrections (ticker, year, total_value) VALUES ('BBDC3', 2023, 1.54)"
            )
            cursor.execute(
                "INSERT OR REPLACE INTO dividend_corrections (ticker, year, total_value) VALUES ('BBDC3', 2024, 1.01)"
            )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_projection_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
            )
            """
        )
        cursor.execute("INSERT OR IGNORE INTO portfolio_projection_state (id) VALUES (1)")

        cursor.executescript(
            """
            CREATE TRIGGER IF NOT EXISTS portfolio_projection_revision_after_transaction_insert
            AFTER INSERT ON transactions
            BEGIN
                UPDATE portfolio_projection_state SET revision = revision + 1 WHERE id = 1;
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_projection_revision_after_transaction_update
            AFTER UPDATE ON transactions
            BEGIN
                UPDATE portfolio_projection_state SET revision = revision + 1 WHERE id = 1;
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_projection_revision_after_dividend_insert
            AFTER INSERT ON dividends
            BEGIN
                UPDATE portfolio_projection_state SET revision = revision + 1 WHERE id = 1;
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_projection_revision_after_dividend_update
            AFTER UPDATE ON dividends
            BEGIN
                UPDATE portfolio_projection_state SET revision = revision + 1 WHERE id = 1;
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_projection_revision_after_tracked_asset_insert
            AFTER INSERT ON tracked_market_assets
            BEGIN
                UPDATE portfolio_projection_state SET revision = revision + 1 WHERE id = 1;
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_projection_revision_after_tracked_asset_delete
            AFTER DELETE ON tracked_market_assets
            BEGIN
                UPDATE portfolio_projection_state SET revision = revision + 1 WHERE id = 1;
            END;
            CREATE TRIGGER IF NOT EXISTS portfolio_projection_revision_after_dividend_correction
            AFTER INSERT ON dividend_corrections
            BEGIN
                UPDATE portfolio_projection_state SET revision = revision + 1 WHERE id = 1;
            END;
            """
        )


# Register schema self-registration provider
db.register_schema(PortfolioDAO())
