"""Transient tax inputs shared by manual and Yahoo receipt forms."""

import streamlit as st

from core.dividends import calculate_payment_total, calculate_withholding
from core.utils.formatter import Formatter


def render_withholding_controls(prefix, *, is_jcp):
    if not is_jcp:
        return None
    mode = st.radio(
        "Valor informado do JCP",
        ["Valor bruto", "Valor líquido"],
        key=prefix + "_tax_mode",
    )
    if mode == "Valor líquido":
        st.caption("Informe o valor já líquido. Nenhum desconto adicional será aplicado.")
        return None
    return st.number_input(
        "IRRF (%)",
        min_value=0.0,
        max_value=99.99,
        value=17.5,
        step=0.5,
        key=prefix + "_withholding_rate",
    )


def render_withholding_preview(total, rate, *, quantity=None, unit_value=None):
    if rate is None:
        return
    try:
        if total is None:
            if quantity is None or unit_value is None:
                return
            total = calculate_payment_total(quantity, unit_value)
        receipt = calculate_withholding(total, rate)
    except ValueError as error:
        st.error(str(error))
        return
    preview = (
        f"Bruto: {Formatter.format_currency(receipt['gross_total'])} · "
        f"IRRF: {Formatter.format_currency(receipt['tax_total'])} · "
        f"Líquido: {Formatter.format_currency(receipt['total_value'])}"
    )
    st.caption(preview.replace("$", r"\$"))
