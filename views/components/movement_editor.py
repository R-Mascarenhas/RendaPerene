"""Render and coordinate row edits in the local activity table."""

import datetime
import sqlite3
import threading
import uuid
import weakref
from pathlib import Path

import streamlit as st
from streamlit.runtime import get_instance

from core.constants import SESSION_ACTIVE_DATABASE_GENERATION
from core.utils.formatter import Formatter
from services.assets_service import AssetService
from views.components.chart_theme import ChartThemeAdapter
from views.components.goal_editor_state import invalidate_goal_editor_state

_renderers = weakref.WeakKeyDictionary()
_renderer_lock = threading.Lock()


def render_movement_table(data, key):
    """Mount the locally bundled table using the active Streamlit runtime."""
    runtime = get_instance()
    with _renderer_lock:
        if runtime not in _renderers:
            directory = Path(__file__).parent
            _renderers[runtime] = st.components.v2.component(
                "movement_history",
                js=(directory / "movement_table.js").read_text(encoding="utf-8"),
                css=(directory / "movement_table.css").read_text(encoding="utf-8"),
            )
    return _renderers[runtime](data=data, key=key, on_action_change=lambda: None)


class MovementEditorWidget:
    """Keep original row snapshots in Python and revalidate every submitted draft."""

    def render(self, movements, context):
        database = st.session_state.get("active_db", "portfolio.db")
        generation = st.session_state.get(SESSION_ACTIVE_DATABASE_GENERATION, "")
        prefix = f"movement_editor_{database}_{generation}_"
        state_key = prefix + "table"
        state = st.session_state.get(state_key)
        if state is None or state["context"] != context:
            state = {
                "context": context,
                "instance": uuid.uuid4().hex,
                "sequence": 0,
                "rows": {},
                "draft": None,
                "response": None,
            }
            st.session_state[state_key] = state
        current = {f"{row['source']}:{row['id']}": row for row in movements}
        result = render_movement_table(
            {
                "instance": state["instance"],
                "rows": [self._present_row(key, row) for key, row in current.items()],
                "response": state["response"],
            },
            key="movement_history_" + state["instance"],
        )
        event = result.get("action")
        if not isinstance(event, dict) or event.get("instance") != state["instance"]:
            state["rows"] = current
            return
        sequence = event.get("sequence")
        if type(sequence) is not int or sequence <= state["sequence"]:
            state["rows"] = current
            return
        state["sequence"] = sequence
        response = {"sequence": sequence, "row_key": event.get("row_key"), "ok": True}
        try:
            self._apply_action(state, event)
        except ValueError as error:
            response.update(ok=False, message=str(error))
        except (sqlite3.Error, RuntimeError):
            response.update(
                ok=False, message="Não foi possível salvar a movimentação. Tente novamente."
            )
        state["response"] = response
        state["rows"] = current
        st.rerun()

    @staticmethod
    def _apply_action(state, event):
        row_key = event.get("row_key")
        kind = event.get("kind")
        if kind == "cancel":
            state["draft"] = None
            return
        if kind == "begin":
            row = state["rows"].get(row_key)
            if row is None or not row.get("editable"):
                raise ValueError("Esta movimentação não está disponível para edição.")
            snapshot = AssetService.get_movement_for_edit(row["source"], row["id"])
            if snapshot["revision"] != row["revision"]:
                raise ValueError("A carteira mudou. Cancele a edição e tente novamente.")
            if not snapshot["editable"]:
                raise ValueError(snapshot["reason"])
            state["draft"] = snapshot
            return
        draft = state["draft"]
        if kind != "save" or draft is None or row_key != f"{draft['source']}:{draft['id']}":
            raise ValueError("Cancele a edição e selecione novamente a movimentação.")
        values = event.get("values")
        if not isinstance(values, dict):
            raise ValueError("Informe os dados da movimentação.")
        AssetService.update_movement(draft["source"], draft["id"], values, draft["revision"])
        invalidate_goal_editor_state()
        state["draft"] = None
        st.session_state["movement_edit_success"] = True

    @staticmethod
    def _present_row(key, row):
        """Format display values separately from the original editable receipt metadata."""
        background, foreground = ChartThemeAdapter.activity_row_colors(row["event"])
        quantity = "—"
        if row["quantity_status"] != "unavailable" and row["quantity"] is not None:
            quantity = f"{row['quantity']:.10f}".rstrip("0").rstrip(".").replace(".", ",")
            if row["quantity_status"] == "estimated":
                quantity += " (estimada)"
        value = {"pending": "Custo pendente", "not_applicable": "—"}.get(row["value_status"])
        if value is None:
            value = Formatter.format_currency(row["value"])
        values = row.get("values", {})
        price = values.get("unit_price")
        price_label = "—" if price is None else Formatter.format_currency(price, decimal_places=10)
        if price is not None:
            prefix, separator, decimals = price_label.rpartition(",")
            price_label = prefix + separator + decimals.rstrip("0").ljust(2, "0")
        return {
            "key": key,
            "source": row["source"],
            "values": values,
            "editable": row.get("editable", False),
            "reason": row.get("reason", ""),
            "background": background,
            "foreground": foreground,
            "display": {
                "date": datetime.date.fromisoformat(row["date"]).strftime("%d/%m/%Y"),
                "event": row["event"],
                "ticker": row["ticker"],
                "quantity": quantity,
                "unit_price": price_label,
                "fees": "—"
                if row["source"] == "dividend"
                else Formatter.format_currency(values.get("fees", 0)),
                "total_value": value,
            },
        }
