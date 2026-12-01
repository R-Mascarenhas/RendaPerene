"""Manual receipt controls with an editable suggestion from the current holding."""

import sqlite3

import streamlit as st

from core.utils.formatter import Formatter
from services.assets_service import AssetService
from views.components.dividend_withholding import render_withholding_preview


def render_manual_dividend_fields(prefix, initial=None, *, ticker=None, withholding_rate=None):
    initial = initial or {}
    detailed = initial.get("quantity") is not None or initial.get("unit_price") is not None
    mode = st.radio(
        "Informar provento por",
        ["Somente valor total", "Quantidade e valor unitário"],
        index=int(detailed),
        key=prefix + "_receipt_mode",
    )
    quantity = unit_price = None
    if mode == "Somente valor total":
        total = st.number_input(
            "Valor total bruto (R$)"
            if withholding_rate is not None
            else "Valor Total Recebido (R$)",
            min_value=0.01,
            value=float(initial.get("total_value", 10.0)),
            step=0.01,
            key=prefix + "_income",
        )
        st.caption("Sem quantidade informada, o histórico poderá mostrar uma estimativa.")
        render_withholding_preview(total, withholding_rate)
        return total, quantity, unit_price

    quantity_key = prefix + "_receipt_quantity"
    selection_key = prefix + "_receipt_quantity_ticker"
    error_key = prefix + "_receipt_quantity_error"
    if st.session_state.get(selection_key) != ticker or quantity_key not in st.session_state:
        suggested = initial.get("quantity")
        st.session_state[error_key] = None
        if suggested is None:
            try:
                suggested = AssetService.get_current_share_quantity(ticker)
            except (ValueError, sqlite3.Error, RuntimeError):
                st.session_state[error_key] = (
                    "Não foi possível consultar a posição atual. Informe a quantidade remunerada manualmente."
                )
        st.session_state[quantity_key] = (
            int(suggested)
            if suggested is not None and float(suggested).is_integer() and suggested > 0
            else None
        )
        st.session_state[selection_key] = ticker

    quantity = st.number_input(
        "Quantidade de ações remuneradas",
        min_value=1,
        value=None,
        step=1,
        format="%d",
        key=quantity_key,
        help="Preenchida com a posição atual do ativo. Ajuste para a quantidade efetivamente remunerada pelo provento, se for diferente.",
    )
    if quantity is None and st.session_state.get(error_key):
        st.caption(st.session_state[error_key])
    unit_price = st.number_input(
        "Valor unitário do provento (R$)",
        min_value=0.0000000001,
        value=initial.get("unit_price"),
        step=0.0001,
        format="%.10f",
        key=prefix + "_receipt_price",
        help="Informe o valor bruto por ação, antes do IRRF."
        if withholding_rate is not None
        else "Informe o valor líquido por ação, já recebido ou a receber.",
    )
    calculated = None
    if quantity is not None and unit_price is not None:
        try:
            calculated = AssetService.prepare_manual_dividend(
                quantity=quantity, unit_price=unit_price
            )["total_value"]
            st.caption(f"Total calculado: {Formatter.format_currency(calculated)}")
        except ValueError as error:
            st.error(str(error))
    adjust = st.checkbox(
        "Ajustar valor total bruto"
        if withholding_rate is not None
        else "Ajustar valor total recebido",
        value=initial.get("total_value") is not None and initial["total_value"] != calculated,
        key=prefix + "_receipt_adjust",
        help="Informe o total bruto antes do IRRF, incluindo diferenças de arredondamento."
        if withholding_rate is not None
        else "Use para registrar o total efetivamente recebido, incluindo diferenças de arredondamento ou retenções.",
    )
    total = None
    if adjust:
        total = st.number_input(
            "Valor total bruto (R$)"
            if withholding_rate is not None
            else "Valor Total Recebido (R$)",
            min_value=0.01,
            value=float(initial.get("total_value", calculated or 0.01)),
            step=0.01,
            key=prefix + "_receipt_total",
        )
    render_withholding_preview(total if total is not None else calculated, withholding_rate)
    return total, quantity, unit_price
