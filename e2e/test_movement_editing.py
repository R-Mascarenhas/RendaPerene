"""Exercise the local table and its real Streamlit event bridge with isolated data."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.e2e


@pytest.fixture
def history_page(page, tmp_path):
    database_path = tmp_path / "ledger.db"
    script = tmp_path / "history.py"
    script.write_text(
        """
import os
import pandas as pd
import streamlit as st
st.set_page_config(layout="wide")
from core.database import DatabaseManager
from core.daos.portfolio_dao import PortfolioDAO
from core.utils.b3_parser import B3ExcelParserAdapter
from services.assets_service import AssetService
from views.components.portfolio_activity import PortfolioActivityWidget

manager = DatabaseManager(os.environ["MOVEMENT_TEST_DATABASE"])
manager.init_personal_db()
AssetService.set_adapters(portfolio_repo=PortfolioDAO(manager), excel_parser=B3ExcelParserAdapter())
st.session_state["active_db"] = "test.db"
if not AssetService.get_portfolio_activity(limit=None).shape[0]:
    AssetService.add_transaction("BBAS3", "2026-01-01", "BUY", 100, 20, 2)
    AssetService.add_dividend("BBAS3", "2026-01-02", "JCP", 10, 80, 0.125)
    AssetService.process_b3_import(pd.DataFrame([{
        "Data": "03/01/2026", "Movimentação": "Dividendo", "Produto": "CXSE3",
        "Quantidade": 0.5, "Preço unitário": 20, "Valor da Operação": 10,
        "Entrada/Saída": "Crédito",
    }]))
PortfolioActivityWidget().render_history()
""",
        encoding="utf-8",
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment = os.environ.copy()
    environment.update(MOVEMENT_TEST_DATABASE=str(database_path), PYTHONPATH=str(ROOT))
    with (tmp_path / "streamlit.log").open("w") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(script),
                "--server.headless=true",
                "--server.address=127.0.0.1",
                f"--server.port={port}",
                "--browser.gatherUsageStats=false",
                "--server.fileWatcherType=none",
            ],
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError((tmp_path / "streamlit.log").read_text())
                try:
                    with urlopen(url + "/_stcore/health", timeout=1) as response:
                        if response.status == 200:
                            break
                except (OSError, URLError):
                    time.sleep(0.1)
            else:
                raise TimeoutError("The isolated Streamlit test server did not start")
            page.context.route(
                "**/*",
                lambda route: (
                    route.continue_() if route.request.url.startswith(url + "/") else route.abort()
                ),
            )
            page.set_default_timeout(15000)
            page.goto(url)
            table = page.get_by_role("table", name="Histórico de movimentações editável")
            expect(table.or_(page.get_by_test_id("stException"))).to_be_visible(timeout=60000)
            expect(page.get_by_test_id("stException")).to_have_count(0)
            yield page, database_path
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_inline_purchase_save_and_cancel(history_page):
    page, database_path = history_page

    row = page.locator('tr[data-row-key="transaction:1"]')
    row.get_by_role("button", name="Editar Quantidade", exact=False).click()
    expect(row.get_by_role("button", name="Salvar", exact=True)).to_be_enabled()
    row.get_by_role("spinbutton", name="Quantidade", exact=False).fill("120")
    page.screenshot(path=str(database_path.with_suffix(".png")), full_page=True)
    row.get_by_role("button", name="Salvar", exact=True).click()
    expect(page.get_by_text("Movimentação atualizada com sucesso.", exact=True)).to_be_visible()
    expect(row.get_by_role("button", name="Editar Quantidade", exact=False)).to_contain_text("120")
    service = service_for(database_path)
    assert service.get_portfolio_activity().query("event == 'Compra'").iloc[0]["value"] == 2402
    row.get_by_role("button", name="Editar Quantidade", exact=False).click()
    expect(row.get_by_role("button", name="Salvar", exact=True)).to_be_enabled()
    row.get_by_role("spinbutton", name="Quantidade", exact=False).fill("130")
    row.get_by_role("button", name="Cancelar", exact=True).click()
    expect(row.get_by_role("button", name="Editar Quantidade", exact=False)).to_contain_text("120")
    assert service.get_portfolio_activity().query("event == 'Compra'").iloc[0]["quantity"] == 120


def service_for(database_path):
    from core.daos.portfolio_dao import PortfolioDAO
    from core.database import DatabaseManager
    from services.assets_service import AssetService

    return AssetService(portfolio_repo=PortfolioDAO(DatabaseManager(database_path)))


def test_inline_receipt_rejects_fractional_quantity_and_preserves_imported_fraction(history_page):
    page, database_path = history_page
    imported = page.locator('tr[data-row-key="dividend:2"]')
    expect(imported.get_by_role("button")).to_have_count(0)
    expect(imported).to_contain_text("0,5")
    row = page.locator('tr[data-row-key="dividend:1"]')
    row.get_by_role("button", name="Editar Quantidade", exact=False).click()
    expect(row.get_by_role("button", name="Salvar", exact=True)).to_be_enabled()
    quantity = row.get_by_role("spinbutton", name="Quantidade", exact=False)
    quantity.fill("80.5")
    row.get_by_role("button", name="Salvar", exact=True).click()
    expect(page.get_by_role("alert")).to_contain_text("inteira")
    expect(quantity).to_have_value("80.5")
    assert service_for(database_path).get_dividend_payments("BBAS3")[0]["quantity"] == 80
    quantity.fill("100")
    row.get_by_role("button", name="Salvar", exact=True).click()
    expect(page.get_by_text("Movimentação atualizada com sucesso.", exact=True)).to_be_visible()
    receipt = service_for(database_path).get_dividend_payments("BBAS3")[0]
    assert receipt["quantity"] == 100
    assert receipt["total_value"] == 12.5


def test_inline_conflict_keeps_values_and_requires_reopening(history_page):
    page, database_path = history_page
    row = page.locator('tr[data-row-key="dividend:1"]')
    row.get_by_role("button", name="Editar Valor total", exact=False).click()
    expect(row.get_by_role("button", name="Salvar", exact=True)).to_be_enabled()
    total = row.get_by_role("spinbutton", name="Valor total", exact=False)
    total.fill("15")
    service = service_for(database_path)
    service.add_dividend("BBAS3", "2026-01-04", "JCP", 3)
    row.get_by_role("button", name="Salvar", exact=True).click()
    expect(page.get_by_role("alert")).to_contain_text("carteira mudou")
    expect(total).to_have_value("15")
    assert service.get_dividend_payments("BBAS3")[-1]["total_value"] == 10
    row.get_by_role("button", name="Cancelar", exact=True).click()
    expect(row.get_by_role("button", name="Editar Valor total", exact=False)).to_contain_text(
        "10,00"
    )
