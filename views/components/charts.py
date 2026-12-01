import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from core.constants import (
    CUMULATIVE_DIVIDENDS,
    CUMULATIVE_INVESTED,
    CURRENT_VALUE,
    INVESTED_AMOUNT,
    MONTH_DISPLAY,
    MONTH_STR,
    MONTHLY_DIVIDEND,
    MONTHS_PT,
    PLANNED_DIVIDENDS,
    PLANNED_INVESTED,
    PLANNING_START_DATE,
    SECTOR,
    TICKER,
)
from core.strings import (
    MSG_HISTORIC_CONTRIBUTIONS_TITLE,
    MSG_HISTORIC_EVOLUTION_TITLE,
)
from core.utils.formatter import Formatter
from services.planning_service import SimulationService
from services.portfolio_read_service import PortfolioReadService
from views.components.chart_theme import ChartThemeAdapter


class DashboardCharts:
    """Displays all interactive Plotly figures on the Dashboard."""

    def render(self, portfolio):
        df_positions = portfolio.positions
        if not df_positions.empty:
            if df_positions[CURRENT_VALUE].notna().all():
                self._render_top_charts(portfolio)
            else:
                st.caption("Os gráficos de composição do patrimônio aguardam cotações completas.")
            self._render_evolution_chart()
        st.markdown("---")
        annual_column, growth_column = st.columns(2)
        with annual_column:
            self.render_annual_dividends_chart()
        with growth_column:
            self.render_dividend_growth_chart()
        if not df_positions.empty:
            self._render_monthly_contributions_chart()

    def render_annual_dividends_chart(self):
        st.subheader("Proventos por ano — recebido x planejado")
        receipts = PortfolioReadService.read_annual_dividends()
        annual = SimulationService.prepare_annual_dividend_comparison(receipts)
        if annual.empty:
            st.info("Nenhum histórico disponível para exibir os proventos por ano.")
            return

        st.caption(
            "Valores de cada ano, sem acumular anos anteriores. O recebido considera os pagamentos "
            "registrados até hoje; o planejado segue o planejamento atual e inclui a meta do ano inteiro."
        )
        if annual[PLANNED_DIVIDENDS].isna().any():
            st.caption(
                "Planejado indisponível nos anos sem projeção válida do planejamento atual. "
                "Os recebimentos históricos continuam visíveis."
            )
        details = [
            [
                Formatter.format_currency(row["received_dividends"]),
                Formatter.format_currency(row[PLANNED_DIVIDENDS])
                if pd.notna(row[PLANNED_DIVIDENDS])
                else "Não disponível",
                f"{row['attainment_pct']:.2f}%".replace(".", ",")
                if pd.notna(row["attainment_pct"])
                else "Não disponível",
            ]
            for row in annual.to_dict("records")
        ]
        hover = (
            "<b>%{x}</b><br>Recebido: %{customdata[0]}"
            "<br>Planejado: %{customdata[1]}<br>Meta atingida: %{customdata[2]}<extra></extra>"
        )
        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                x=annual["year"],
                y=annual[PLANNED_DIVIDENDS],
                name="Proventos planejados",
                width=0.72,
                marker_color=ChartThemeAdapter.LIGHT_GREEN,
                customdata=details,
                hovertemplate=hover,
            )
        )
        fig.add_trace(
            go.Bar(
                x=annual["year"],
                y=annual["received_dividends"],
                name="Proventos recebidos",
                width=0.4,
                marker_color=ChartThemeAdapter.GREEN,
                customdata=details,
                hovertemplate=hover,
            )
        )
        fig.update_layout(barmode="overlay")
        fig.update_xaxes(title_text="Ano", type="category")
        fig.update_yaxes(
            title_text="Proventos (R$)",
            tickformat=ChartThemeAdapter.CURRENCY_TICK_FORMAT,
            rangemode="tozero",
        )
        fig = ChartThemeAdapter.apply_theme(fig)
        fig.update_layout(
            hovermode="closest",
            legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "left", "x": 0},
        )
        st.plotly_chart(fig, width="stretch")

    def render_dividend_growth_chart(self):
        st.subheader("Crescimento da renda em proventos — últimos 12 meses")
        growth = PortfolioReadService.read_dividend_growth()
        if growth.by_ticker.empty:
            st.info(
                "Nenhum recebimento disponível nos últimos 24 meses para comparar os proventos."
            )
            return

        value = (
            f"{growth.growth_pct:+.2f}%".replace(".", ",")
            if growth.growth_pct is not None
            else "Sem base de comparação"
        )
        st.metric("Crescimento da renda em relação aos 12 meses anteriores", value)
        st.caption(
            "Participação de cada ticker nos proventos do mês atual e dos 11 anteriores, "
            "comparados aos 12 meses anteriores a esse período. Inclui pagamentos futuros "
            "já cadastrados dentro do mês atual, dividendos, JCP e rendimentos, "
            "mesmo de ativos já vendidos. A renda inclui o efeito das compras e vendas."
        )
        if growth.current_total == 0:
            st.caption("Nenhum provento no período atual; as participações são zero.")

        rows = growth.by_ticker
        details = []
        for row in rows.to_dict("records"):
            change = row["growth_pct"]
            if pd.isna(change):
                description = "Sem base de comparação nos 12 meses anteriores"
            elif change == 0:
                description = "Os proventos não variaram (0,00%) nos últimos 12 meses"
            else:
                direction = "cresceram" if change > 0 else "diminuíram"
                percentage = f"{abs(change):.2f}%".replace(".", ",")
                description = f"Os proventos {direction} {percentage} nos últimos 12 meses"
            details.append(
                [
                    f"{row['participation_pct']:.2f}%".replace(".", ","),
                    f"{description}, "
                    f"totalizando {Formatter.format_currency(row['current_total'])}.",
                ]
            )
        fig = go.Figure(
            go.Bar(
                x=rows["participation_pct"],
                y=rows["ticker"],
                orientation="h",
                marker_color=ChartThemeAdapter.GREEN,
                text=[detail[0] for detail in details],
                textposition="auto",
                customdata=details,
                hovertemplate=("<br>%{customdata[1]}<extra></extra>"),
            )
        )
        # Zero-length bars need a visible hover target for discontinued receipts.
        zero_indices = [index for index, value in enumerate(rows["current_total"]) if value == 0]
        if zero_indices:
            fig.add_trace(
                go.Scatter(
                    x=[0] * len(zero_indices),
                    y=rows.iloc[zero_indices]["ticker"],
                    mode="markers",
                    marker={"color": ChartThemeAdapter.GREEN, "size": 9},
                    cliponaxis=False,
                    showlegend=False,
                    customdata=[details[index] for index in zero_indices],
                    hovertemplate=fig.data[0].hovertemplate,
                )
            )
        fig.update_layout(showlegend=False)
        fig.update_xaxes(title_text="Participação nos proventos (%)", rangemode="tozero")
        fig.update_yaxes(
            title_text="",
            categoryorder="array",
            categoryarray=rows["ticker"].tolist(),
            autorange="reversed",
        )
        fig = ChartThemeAdapter.apply_theme(fig)
        fig.update_layout(height=max(400, len(rows) * 32 + 120), hovermode="closest")
        st.plotly_chart(fig, width="stretch")

    def _render_top_charts(self, portfolio):
        df_positions = portfolio.positions
        chart_col1, chart_col2, chart_col3 = st.columns(3)
        with chart_col1:
            df_sectors = portfolio.sectors

            fig_sectors = px.pie(
                df_sectors,
                names=SECTOR,
                values=CURRENT_VALUE,
                title="Divisão do Patrimônio por Setor",
                hole=0.4,
                custom_data=["Detalhes"],
            )
            fig_sectors.update_traces(
                textposition="inside",
                textinfo="percent+label",
                hovertemplate="<b>%{label}</b><br>Valor Total: R$ %{value:,.2f} (%{percent})<br><br><b>Ativos:</b><br>%{customdata[0]}<extra></extra>",
            )
            st.plotly_chart(ChartThemeAdapter.apply_theme(fig_sectors), width="stretch")

        with chart_col2:
            df_chart_evol = df_positions[[TICKER, INVESTED_AMOUNT, CURRENT_VALUE]].copy()
            df_chart_evol = df_chart_evol.rename(
                columns={INVESTED_AMOUNT: "Investido", CURRENT_VALUE: "Atual"}
            )
            df_chart_evol = df_chart_evol.sort_values(by="Investido", ascending=False)

            fig_evol = px.bar(
                df_chart_evol,
                x=TICKER,
                y=["Investido", "Atual"],
                barmode="group",
                title="Evolução por ativo",
                labels={"value": "Valores (R$)", TICKER: "", "variable": "Legenda"},
                color_discrete_sequence=[ChartThemeAdapter.BLUE, ChartThemeAdapter.GREEN],
            )
            fig_evol.update_traces(
                hovertemplate="<b>%{x}</b><br>Valor: R$ %{y:,.2f}<extra></extra>"
            )
            fig_evol.update_yaxes(tickformat=ChartThemeAdapter.CURRENCY_TICK_FORMAT)
            st.plotly_chart(ChartThemeAdapter.apply_theme(fig_evol), width="stretch")

        with chart_col3:
            df_chart_yoc = df_positions[df_positions["total_yoc"] > 0].sort_values(
                by="total_yoc", ascending=True
            )
            if not df_chart_yoc.empty:
                fig_proventos = px.bar(
                    df_chart_yoc,
                    x="total_yoc",
                    y=TICKER,
                    orientation="h",
                    title="Eficiência por Ativo (Yield on Cost Total)",
                    labels={"total_yoc": "Yield on Cost (%)", TICKER: ""},
                    color="total_yoc",
                    color_continuous_scale=ChartThemeAdapter.YIELD_COLOR_SCALE,
                )
                fig_proventos.update_traces(
                    hovertemplate="<b>%{y}</b><br>Yield on Cost: %{x:.2f}%<extra></extra>"
                )
                fig_proventos.update_xaxes(tickformat=".2f")
                fig_proventos = ChartThemeAdapter.apply_theme(fig_proventos)
                fig_proventos.update_layout(hovermode="y unified")
                st.plotly_chart(fig_proventos, width="stretch")

    def _render_evolution_chart(self):
        st.markdown("---")
        config = SimulationService.get_configuration()
        start_date = config.get(PLANNING_START_DATE) if config else None
        df_evolution = PortfolioReadService.read_history(start_date).evolution
        df_evolution = SimulationService.prepare_historical_evolution(df_evolution)

        if not df_evolution.empty:
            st.subheader(MSG_HISTORIC_EVOLUTION_TITLE)

            df_evolution = df_evolution.sort_values(by=MONTH_STR).reset_index(drop=True)
            df_evolution[MONTH_DISPLAY] = df_evolution[MONTH_STR].apply(Formatter.format_month_year)

            # Dual-timeline multi-axis figure
            fig_multi = make_subplots(specs=[[{"secondary_y": True}]])

            # 1. Real Invested Capital (Solid Blue)
            fig_multi.add_trace(
                go.Scatter(
                    x=df_evolution[MONTH_DISPLAY],
                    y=df_evolution[CUMULATIVE_INVESTED],
                    name="Valor Investido",
                    mode="lines+markers",
                    line=dict(color=ChartThemeAdapter.BLUE, width=3),
                    marker=dict(size=6),
                    hovertemplate="Valor Investido: R$ %{y:,.2f}<extra></extra>",
                ),
                secondary_y=False,
            )

            # 2. Planned Capital / Target (Dashed Blue)
            fig_multi.add_trace(
                go.Scatter(
                    x=df_evolution[MONTH_DISPLAY],
                    y=df_evolution[PLANNED_INVESTED],
                    name="Planejado (Meta)",
                    mode="lines",
                    line=dict(color=ChartThemeAdapter.BLUE, width=2, dash="dash"),
                    hovertemplate="Planejado (Meta): R$ %{y:,.2f}<extra></extra>",
                ),
                secondary_y=False,
            )

            # 3. Real Total Dividends Received (Solid Green)
            fig_multi.add_trace(
                go.Scatter(
                    x=df_evolution[MONTH_DISPLAY],
                    y=df_evolution[CUMULATIVE_DIVIDENDS],
                    name="Total de Proventos",
                    mode="lines+markers",
                    line=dict(color=ChartThemeAdapter.GREEN, width=3),
                    marker=dict(size=6),
                    hovertemplate="Total de Proventos: R$ %{y:,.2f}<extra></extra>",
                ),
                secondary_y=False,
            )

            # 4. Planned Dividends (Dashed Green)
            fig_multi.add_trace(
                go.Scatter(
                    x=df_evolution[MONTH_DISPLAY],
                    y=df_evolution[PLANNED_DIVIDENDS],
                    name="Proventos Planejados",
                    mode="lines",
                    line=dict(color=ChartThemeAdapter.GREEN, width=2, dash="dash"),
                    hovertemplate="Proventos Planejados: R$ %{y:,.2f}<extra></extra>",
                ),
                secondary_y=False,
            )

            bar_labels = [
                f"R$ {val:,.0f}".replace(",", ".") if val > 0 else ""
                for val in df_evolution[MONTHLY_DIVIDEND]
            ]

            # 5. Monthly Dividends received (Translucent Yellow Bar)
            fig_multi.add_trace(
                go.Bar(
                    x=df_evolution[MONTH_DISPLAY],
                    y=df_evolution[MONTHLY_DIVIDEND],
                    name="Proventos (Mês)",
                    marker_color=ChartThemeAdapter.YELLOW_FILL,
                    text=bar_labels,
                    textposition="outside",
                    textfont=dict(size=12, color=ChartThemeAdapter.YELLOW, family="sans-serif"),
                    hovertemplate="Proventos (Mês): R$ %{y:,.2f}<extra></extra>",
                ),
                secondary_y=True,
            )

            fig_multi.update_layout(
                title_text="Histórico de Evolução Patrimonial: Real vs. Planejado",
                uniformtext=dict(minsize=12, mode="show"),
            )

            fig_multi.update_yaxes(
                title_text="Valores Acumulados (R$)",
                tickformat=ChartThemeAdapter.CURRENCY_TICK_FORMAT,
                secondary_y=False,
            )
            fig_multi.update_yaxes(
                title_text="Proventos Mensais Recebidos (R$)",
                tickformat=ChartThemeAdapter.CURRENCY_TICK_FORMAT,
                secondary_y=True,
            )
            month_labels = df_evolution[MONTH_DISPLAY].tolist()
            max_month_labels = 48
            if len(month_labels) > max_month_labels:
                last_index = len(month_labels) - 1
                month_labels = [
                    month_labels[round(index * last_index / (max_month_labels - 1))]
                    for index in range(max_month_labels)
                ]

            fig_multi.update_xaxes(
                type="category",
                tickangle=-45,
                tickmode="array",
                tickvals=month_labels,
            )

            st.plotly_chart(ChartThemeAdapter.apply_theme(fig_multi), width="stretch")

    def _render_monthly_contributions_chart(self):
        st.markdown("---")
        config = SimulationService.get_configuration()
        start_date = config.get(PLANNING_START_DATE) if config else None
        df_contribs = PortfolioReadService.read_history(start_date).monthly_contributions
        if not df_contribs.empty:
            st.subheader(MSG_HISTORIC_CONTRIBUTIONS_TITLE)

            df_contribs["Mês"] = df_contribs["month"].map(MONTHS_PT)
            df_contribs = df_contribs.sort_values(by=["month"])

            meses_completos = list(MONTHS_PT.values())
            anos_ordenados = sorted(df_contribs["year"].unique().tolist())

            fig_contribs = px.bar(
                df_contribs,
                x="Mês",
                y="amount",
                color="year",
                barmode="group",
                title="Aportes Líquidos Mensais",
                labels={"amount": "Aporte Líquido (R$)", "Mês": "Mês", "year": "Ano"},
                category_orders={"year": anos_ordenados},
            )

            fig_contribs.update_traces(
                hovertemplate="Ano: %{data.name}<br>Aporte líquido: R$ %{y:,.2f}<extra></extra>"
            )
            fig_contribs.update_xaxes(categoryorder="array", categoryarray=meses_completos)
            fig_contribs.update_yaxes(tickformat=ChartThemeAdapter.CURRENCY_TICK_FORMAT)

            st.plotly_chart(ChartThemeAdapter.apply_theme(fig_contribs), width="stretch")
