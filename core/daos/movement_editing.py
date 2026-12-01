"""Atomic editing of explicitly manual, unreconciled portfolio movements."""

import json
import math
import re
import sqlite3
from contextlib import closing


class MovementEditingRepository:
    """Internal implementation of the portfolio editing use cases."""

    @staticmethod
    def _read_legacy_number(value):
        """Normalize localized SQLite text at the read boundary without rewriting it."""
        if not isinstance(value, str):
            return value
        text = value.strip()
        if "," in text:
            if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:\.\d{3})+),\d+", text):
                raise ValueError("Há um valor numérico inválido no histórico da carteira.")
            text = text.replace(".", "").replace(",", ".")
        try:
            number = float(text)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Há um valor numérico inválido no histórico da carteira.") from None
        if not math.isfinite(number):
            raise ValueError("Há um valor numérico inválido no histórico da carteira.")
        return number

    @classmethod
    def _normalize_activity_numbers(cls, records):
        for column in ("quantity", "unit_price", "fees", "total_value"):
            records[column] = records[column].map(cls._read_legacy_number)
        return records

    @staticmethod
    def _movement_definition(source):
        if source == "transaction":
            return "transactions", (
                "date",
                "ticker",
                "transaction_type",
                "quantity",
                "unit_price",
                "fees",
            )
        if source == "dividend":
            return "dividends", (
                "date",
                "ticker",
                "dividend_type",
                "total_value",
                "quantity",
                "unit_price",
            )
        raise ValueError("Selecione uma movimentação válida.")

    @classmethod
    def _movement_snapshot(cls, conn, source, record_id, *, dividend_links=None):
        table, columns = cls._movement_definition(source)
        conn.row_factory = sqlite3.Row
        row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (record_id,)).fetchone()
        if row is None:
            raise ValueError("A movimentação não está mais disponível. Atualize o histórico.")
        if source == "transaction":
            linked = conn.execute(
                "SELECT 1 FROM b3_import_records WHERE transaction_id=? UNION ALL "
                "SELECT 1 FROM b3_manual_reconciliations WHERE transaction_id=?",
                (record_id, record_id),
            ).fetchone()
            editable = row["transaction_origin"] == "MANUAL" and not linked
        else:
            if dividend_links is None:
                dividend_links = cls._linked_dividend_ids(conn)
            linked = record_id in dividend_links
            editable = row["dividend_origin"] == "MANUAL" and not linked
        values = {column: row[column] for column in columns}
        for column in ("quantity", "unit_price", "fees", "total_value"):
            if column in values:
                values[column] = cls._read_legacy_number(values[column])
        return {
            "id": record_id,
            "source": source,
            "values": values,
            "revision": conn.execute("SELECT revision FROM portfolio_projection_state").fetchone()[
                0
            ],
            "editable": bool(editable),
            "reason": ""
            if editable
            else (
                "A edição completa está disponível apenas para lançamentos de origem manual "
                "comprovada, sem vínculo com importações ou conciliações."
            ),
        }

    @staticmethod
    def _linked_dividend_ids(conn):
        return {
            receipt_id
            for (origin,) in conn.execute(
                "SELECT source_record FROM b3_import_records WHERE event_kind='DIVIDEND'"
            )
            for receipt_id in json.loads(origin).get("receipt_ids", [])
        }

    def get_movement_for_edit(self, source, record_id):
        with closing(self.get_personal_connection()) as conn:
            conn.execute("BEGIN")
            return self._movement_snapshot(conn, source, record_id)

    def update_movement(self, source, record_id, values, expected_revision):
        table, columns = self._movement_definition(source)
        with closing(self.get_personal_connection()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._check_dividend_revision(conn, expected_revision)
            snapshot = self._movement_snapshot(conn, source, record_id)
            if not snapshot["editable"]:
                raise ValueError(snapshot["reason"])
            if snapshot["values"] == values:
                return True
            identity = columns[:4] if source == "dividend" else columns
            where = " AND ".join(f"{column}=?" for column in identity[:3])
            candidates = conn.execute(
                f"SELECT {', '.join(identity[3:])} FROM {table} WHERE {where} AND id<>?",
                (*[values[column] for column in identity[:3]], record_id),
            )
            expected_numbers = tuple(values[column] for column in identity[3:])
            if any(
                tuple(self._read_legacy_number(value) for value in candidate) == expected_numbers
                for candidate in candidates
            ):
                raise ValueError(
                    "Já existe uma movimentação com esses dados. Nenhuma alteração foi salva."
                )
            assignments = ", ".join(f"{column}=?" for column in columns)
            conn.execute(
                f"UPDATE {table} SET {assignments} WHERE id=?",
                (*[values[column] for column in columns], record_id),
            )
            conn.commit()
            return True
