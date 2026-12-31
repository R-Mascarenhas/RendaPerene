import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from core.constants import SESSION_ACTIVE_DATABASE_GENERATION
from services.assets_service import AssetService

PENDING_COST_APP = (
    "from views.operations_view import OperationsView\n"
    "OperationsView()._render_pending_costs()\n"
)


def pending_cost_app():
    AssetService.process_b3_import(pd.DataFrame([{
        "Movimentação": "Aquisição", "Data": "02/01/2024", "Produto": "TEST3",
        "Quantidade": 10, "Preço unitário": None, "Valor da Operação": None,
        "Entrada/Saída": "Crédito",
    }]))
    return AppTest.from_string(PENDING_COST_APP).run(timeout=20)


def test_ignore_requires_popup_confirmation_and_cancel_keeps_entry():
    app = pending_cost_app()
    assert not app.exception
    app.button(key="pending_cost_ignore").click().run(timeout=20)
    assert not app.exception
    assert len(AssetService.get_pending_costs()) == 1
    assert app.button(key="pending_cost_ignore_confirm").label == "Confirmar e ignorar"
    app.button(key="pending_cost_ignore_cancel").click().run(timeout=20)
    assert not app.exception
    assert len(AssetService.get_pending_costs()) == 1

    app.button(key="pending_cost_ignore").click().run(timeout=20)
    app.button(key="pending_cost_ignore_confirm").click().run(timeout=20)
    assert not app.exception
    assert AssetService.get_pending_costs().empty
    refreshed = AppTest.from_string(PENDING_COST_APP).run(timeout=20)
    assert not refreshed.exception
    assert not refreshed.button


def test_regularization_still_works_with_ignore_button_present():
    app = pending_cost_app()
    next(button for button in app.button if button.label == "Regularizar custo").click().run(timeout=20)
    assert not app.exception
    assert AssetService.get_pending_costs().empty


@pytest.mark.parametrize("change", ["ledger", "portfolio", "generation"])
def test_ignore_confirmation_rejects_changes_since_popup_opened(change):
    app = pending_cost_app()
    app.button(key="pending_cost_ignore").click().run(timeout=20)
    if change == "ledger":
        AssetService.add_transaction("MOCK3", "2024-01-03", "BUY", 5, 10)
    elif change == "portfolio":
        app.session_state["active_db"] = "other.db"
    else:
        app.session_state[SESSION_ACTIVE_DATABASE_GENERATION] = "replacement"

    app.button(key="pending_cost_ignore_confirm").click().run(timeout=20)

    assert not app.exception
    assert app.error
    assert len(AssetService.get_pending_costs()) == 1
