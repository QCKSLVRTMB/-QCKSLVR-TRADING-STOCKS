from __future__ import annotations

import streamlit as st
import pandas as pd
import math
from core import state
from core.market import fetch_moex_stocks, fetch_moex_indices, fetch_extreme_close, fetch_many_dividends
from core.ranking import calc_ranking
from core.calc import get_instrument


def _normalize_index_div_yield(raw: float) -> float:
    raw = float(raw)
    if 0 < raw < 1.5:
        return raw * 100
    return raw


def render_portfolio(df_stocks: pd.DataFrame):
    st.subheader("Портфель")
    port_data = state.g("portfolio_data", [])
    if not port_data:
        st.info("Портфель пуст. Загрузите Excel-файл в боковом меню.")
        return

    df_port = pd.DataFrame(port_data)
    df_stocks_filtered = df_stocks[df_stocks["PRICE"] > 0].copy()
    extreme_date = state.g("extreme_date")
    cb_rate = float(state.g("cb_rate", 14.0))
    tax_rate = float(state.g("tax_rate", 13.0)) / 100.0
    index_div_yield = _normalize_index_div_yield(state.g("index_div_yield", 0.0))

    with st.spinner("Расчёт рейтинга акций портфеля..."):
        df_indices = fetch_moex_indices()
        imoex_ext, _ = fetch_extreme_close("IMOEX", extreme_date, market="index")
        imoex_row = df_indices[df_indices["SECID"] == "IMOEX"]
        imoex_curr = imoex_row["CURRENTVALUE"].values[0] if not imoex_row.empty else 0.0
        w_forms = state.g("w_formations")
        df_ranked = calc_ranking(
            df_stocks_filtered, w_forms, cb_rate, extreme_date, imoex_ext, imoex_curr,
            portfolio_data=port_data,
        )
        score_map = dict(zip(df_ranked["SECID"], df_ranked["total_score"]))

    stocks_value_tvh = 0.0
    for p in port_data:
        inst = get_instrument(p["Тикер"], df_stocks)
        lot_size = inst.lot_size if inst.lot_size > 0 else 1
        stocks_value_tvh += float(p["ТВХ"]) * float(p["Лотов"]) * lot_size

    def _sync_cash_pct():
        pct = st.session_state["ui_cash_pct"]
        total = stocks_value_tvh / (1 - pct / 100) if pct < 100 else stocks_value_tvh
        cash = total - stocks_value_tvh
        st.session_state["ui_cash_rub"] = float(cash)
        state.set_global("portfolio_cash_pct", pct)
        state.set_global("portfolio_cash", cash)
        state.autosave()

    def _sync_cash_rub():
        cash = st.session_state["ui_cash_rub"]
        total = stocks_value_tvh + cash
        pct = (cash / total * 100) if total != 0 else 0
        st.session_state["ui_cash_pct"] = float(pct)
        state.set_global("portfolio_cash_pct", pct)
        state.set_global("portfolio_cash", cash)
        state.autosave()

    if "ui_cash_pct" not in st.session_state:
        file_cash = state.g("portfolio_cash_file", 0.0)
        total = stocks_value_tvh + file_cash
        pct = (file_cash / total * 100) if total != 0 else 20.0
        st.session_state["ui_cash_pct"] = float(pct)
        st.session_state["ui_cash_rub"] = float(file_cash)

    st.markdown("#### Баланс счета")
    mobile = state.g("mobile_view")
    if mobile:
        st.number_input("Кеш / Долг (Рубли)", value=float(state.g("portfolio_cash", 0.0)), step=1000.0, format="%.2f", key="ui_cash_rub", on_change=_sync_cash_rub)
        st.number_input("Кеш (%)", value=float(state.g("portfolio_cash_pct", 20.0)), step=1.0, format="%.1f", key="ui_cash_pct", on_change=_sync_cash_pct)
    else:
        c1, c2 = st.columns(2)
       
