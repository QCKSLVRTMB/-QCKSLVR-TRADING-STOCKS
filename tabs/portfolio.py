from __future__ import annotations

import streamlit as st
import pandas as pd
import math
from core import state
from core.market import fetch_moex_stocks, fetch_moex_indices, fetch_extreme_close, fetch_dividends_dohod
from core.ranking import calc_ranking
from core.calc import get_instrument


def fmt_ru(v, decimals=2):
    """Форматирование числа в русском стиле: 11 131,21"""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    if decimals == 0:
        return f"{int(v):,}".replace(",", " ")
    return f"{v:,.{decimals}f}".replace(",", " ").replace(".", ",")


def _normalize_index_div_yield(raw: float) -> float:
    raw = float(raw)
    if 0 < raw < 1.5:
        return raw * 100
    return raw


def get_div_12m(ticker: str) -> float:
    """Единая функция получения дивидендов за 12м с приоритетами.
    Приоритет: Отладка (overrides) → DSI 12м → future_dividends → dohod.ru
    """
    # 1. Overrides (файл "Отладка")
    overrides = state.g("ticker_overrides", {})
    if isinstance(overrides, dict) and ticker in overrides and overrides[ticker].get("div_12m"):
        return float(overrides[ticker]["div_12m"])

    # 2. DSI "всего 12м" (из Источников)
    div_12m_dsi = state.g("div_12m_from_dsi", {})
    if isinstance(div_12m_dsi, dict) and ticker in div_12m_dsi:
        return float(div_12m_dsi[ticker])

    # 3. future_dividends (из листа Дивиденды)
    future_divs = state.g("future_dividends", {})
    if isinstance(future_divs, dict) and ticker in future_divs:
        return float(future_divs[ticker])

    # 4. dohod.ru (последний приоритет)
    divs_data = fetch_dividends_dohod(ticker)
    return float(divs_data.get("div_12m", 0.0))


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

    # Определяем сценарий ребалансировки (для корректных действий)
    rebal_scenario = state.g("rebal_scenario", "Без продажи (Перераспределить весь портфель + кеш)")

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
        st.number_input(
            "Кеш / Долг (Рубли)",
            value=float(state.g("portfolio_cash", 0.0)),
            step=1000.0, format="%.2f",
            key="ui_cash_rub", on_change=_sync_cash_rub
        )
        st.number_input(
            "Кеш (%)",
            value=float(state.g("portfolio_cash_pct", 20.0)),
            step=1.0, format="%.1f",
            key="ui_cash_pct", on_change=_sync_cash_pct
        )
    else:
        c1, c2 = st.columns(2)
        with c1:
            st.number_input(
                "Кеш / Долг (Рубли)",
                value=float(state.g("portfolio_cash", 0.0)),
                step=1000.0, format="%.2f",
                key="ui_cash_rub", on_change=_sync_cash_rub
            )
        with c2:
            st.number_input(
                "Кеш (%)",
                value=float(state.g("portfolio_cash_pct", 20.0)),
                step=1.0, format="%.1f",
                key="ui_cash_pct", on_change=_sync_cash_pct
            )

    # Читаем базовые суммы из ребалансировки (без коэффициента!)
    planned_amounts = state.g("rebalance_planned_amounts", {})
    if not isinstance(planned_amounts, dict):
        planned_amounts = {}

    overrides = state.g("ticker_overrides", {})

    st.caption(
        f"Ставка ЦБ: **{cb_rate:.2f}%** | "
        f"Доходность индекса стаб.див: **{index_div_yield:.2f}%** | "
        f"Налог: **{tax_rate*100:.0f}%**"
    )

    # ============================================================
    # ПЕРВЫЙ ПРОХОД: считаем total_value для корректных долей
    # ============================================================
    total_value = 0.0
    total_cost = 0.0

    for _, r in df_port.iterrows():
        t = str(r["Тикер"]).strip()
        avg_price = float(r["ТВХ"])
        lots = int(float(r["Лотов"]))
        inst = get_instrument(t, df_stocks)
        current_price = inst.price if inst.price > 0 else avg_price
        lot_size = inst.lot_size if inst.lot_size > 0 else 1
        shares = lots * lot_size
        cost = avg_price * shares
        value = current_price * shares
        total_value += value
        total_cost += cost

    # ============================================================
    # ВТОРОЙ ПРОХОД: считаем все метрики с корректными долями
    # ============================================================
    rows = []
    total_gross_div = 0.0
    total_net_div = 0.0

    for _, r in df_port.iterrows():
        t = str(r["Тикер"]).strip()
        avg_price = float(r["ТВХ"])
        lots = int(float(r["Лотов"]))
        inst = get_instrument(t, df_stocks)
        current_price = inst.price if inst.price > 0 else avg_price
        lot_size = inst.lot_size if inst.lot_size > 0 else 1
        shares = lots * lot_size

        cost = avg_price * shares
        value = current_price * shares
        pl_rub = value - cost
        pl_pct = (current_price / avg_price - 1) * 100 if avg_price > 0 else 0.0

        # ЕДИНЫЙ источник div_12m (исправление ошибки 2)
        div_12m = get_div_12m(t)

        # База для div_yield: ТВХ если есть, иначе рыночная цена (исправление ошибки 3)
        price_for_yield = avg_price if avg_price > 0 else current_price
        div_yield_tvh = (div_12m / price_for_yield * 100) if price_for_yield > 0 else 0.0

        fut_div_per_share = state.g("future_dividends", {}).get(t, 0.0)
        gross_div = fut_div_per_share * shares
        net_div = gross_div * (1 - tax_rate)

        if div_yield_tvh >= cb_rate and pl_pct > 0:
            asset_color = "green"
        elif div_yield_tvh >= cb_rate and pl_pct <= 0:
            asset_color = "yellow"
        elif div_yield_tvh == 0 and pl_pct > 0:
            asset_color = "orange"
        else:
            asset_color = "red"

        ticker_score = score_map.get(t, 0)

        # Базовая сумма из ребалансировки (без коэффициента — исправление ошибки 1)
        base_planned = float(planned_amounts.get(t, 0.0))

        # Доля в портфеле считается ПОСЛЕ накопления total_value (исправление ошибки 5)
        share_in_portfolio = (value / total_value * 100) if total_value > 0 else 0.0

        # Коэффициент корректировки
        coefficient = div_yield_tvh / cb_rate if cb_rate > 0 and div_yield_tvh > 0 else 1.0

        # Скорректированная сумма
        adjusted_amount = base_planned * coefficient

        # Лоты на базовую планируемую сумму
        lots_on_planned = 0
        if base_planned > 0 and price_for_yield > 0:
            lots_on_planned = int(math.floor(base_planned / (price_for_yield * lot_size)))

        # Целевые лоты по скорректированной сумме
        target_lots = 0
        if current_price > 0 and adjusted_amount > 0:
            target_lots = int(math.floor(adjusted_amount / (current_price * lot_size)))

        # Загруженность
        load_pct = (lots / target_lots * 100) if target_lots > 0 else 0.0

        # Действия с учётом сценария (исправление ошибки 4)
        action_lots = target_lots - lots
        if base_planned > 0:
            if action_lots > 0:
                action_str = f"Купить {action_lots}"
            elif action_lots < 0 and "С продажей" in rebal_scenario:
                action_str = f"Продать {abs(action_lots)}"
            else:
                action_str = "Держать"
        else:
            action_str = "—"

        total_gross_div += gross_div
        total_net_div += net_div

        rows.append({
            "Название": inst.name,
            "Тикер": t,
            "Вид актива": asset_color,
            "Баллы": ticker_score,
            "Рыночная цена": current_price,
            "ТВХ": avg_price,
            "Лотов": lots,
            "Вложено, ₽": cost,
            "Текущая стоимость, ₽": value,
            "Доля в портфеле, %": share_in_portfolio,
            "Прибыль или убыток": pl_rub,
            "P/L %": pl_pct,
            "Дивиденды за 12 мес.": div_12m,
            "Див. доходность, %": div_yield_tvh,
            "Див брутто": gross_div,
            "Див нетто": net_div,
            "Планируемая сумма, ₽": base_planned,
            "Коэфф. (див/цб)": coefficient,
            "Скорр. сумма, ₽": adjusted_amount,
            "Лотов на план. сумму": lots_on_planned,
            "Целевые лоты": target_lots,
            "Загруженность, %": load_pct,
            "Действия": action_str,
        })

    df_res = pd.DataFrame(rows)

    cash = float(state.g("portfolio_cash", 0.0))
    equity = total_value + cash
    margin_loan = max(-cash, 0.0)
    div_yield_portfolio = (total_net_div / total_value * 100) if total_value > 0 else 0.0

    st.markdown("#### Итоги портфеля")
    i1, i2, i3, i4, i5 = st.columns(5)
    i1.metric("Собственный капитал", f"{fmt_ru(equity, 0)} ₽")
    i2.metric(
        "Долг (плечо)" if margin_loan > 0 else "Кеш",
        f"{fmt_ru(margin_loan, 0)} ₽" if margin_loan > 0 else f"{fmt_ru(cash, 0)} ₽"
    )
    i3.metric("Див. брутто (12м)", f"{fmt_ru(total_gross_div, 0)} ₽")
    i4.metric("Див. нетто (12м)", f"{fmt_ru(total_net_div, 0)} ₽")
    i5.metric("Див. доходность", f"{div_yield_portfolio:.2f}%")

    if margin_loan > 0:
        st.warning(
            f"Портфель использует плечо: долг {fmt_ru(margin_loan, 0)} ₽. "
            f"Стоимость активов {fmt_ru(total_value, 0)} ₽, собственный капитал {fmt_ru(equity, 0)} ₽. "
            f"В сценарии «Тактическая докупка» свободных средств нет — сначала погасите долг."
        )

    st.markdown("#### Позиции")

    def style_pl(row):
        styles = [""] * len(row)

        # Вид актива (колонка 2)
        color = row["Вид актива"]
        if color == "green":
            styles[2] = "background-color: #4CAF50; color: #4CAF50;"
        elif color == "yellow":
            styles[2] = "background-color: #FFEB3B; color: #FFEB3B;"
        elif color == "orange":
            styles[2] = "background-color: #FF9800; color: #FF9800;"
        elif color == "red":
            styles[2] = "background-color: #F44336; color: #F44336;"

        # Баллы (колонка 3)
        score = float(row["Баллы"])
        if score >= 700:
            styles[3] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif score >= 500:
            styles[3] = "background-color: #FFEB3B; color: black; font-weight: bold;"
        else:
            styles[3] = "background-color: #F44336; color: white; font-weight: bold;"

        # Прибыль или убыток (колонка 10) и P/L % (колонка 11)
        if row["Прибыль или убыток"] > 0:
            styles[10] = "color: #4CAF50; font-weight: bold;"
            styles[11] = "color: #4CAF50; font-weight: bold;"
        elif row["Прибыль или убыток"] < 0:
            styles[10] = "color: #F44336; font-weight: bold;"
            styles[11] = "color: #F44336; font-weight: bold;"

        # Див. доходность (колонка 13)
        div_yield = row["Див. доходность, %"]
        if div_yield >= cb_rate:
            styles[13] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif index_div_yield > 0 and div_yield >= index_div_yield:
            styles[13] = "background-color: #2196F3; color: white; font-weight: bold;"
        else:
            styles[13] = "background-color: #F44336; color: white; font-weight: bold;"

        # Загруженность (колонка 20)
        load = row["Загруженность, %"]
        load_idx = list(row.index).index("Загруженность, %")
        if load > 120:
            styles[load_idx] = "background-color: #F44336; color: white; font-weight: bold;"
        elif load >= 100:
            styles[load_idx] = "background-color: #FFEB3B; color: black; font-weight: bold;"
        elif load >= 90:
            styles[load_idx] = "background-color: #4CAF50; color: white; font-weight: bold;"

        # Действия (колонка 21)
        act = row["Действия"]
        act_idx = list(row.index).index("Действия")
        if "Купить" in act:
            styles[act_idx] = "background-color: #C8E6C9; color: #1B5E20; font-weight: bold;"
        elif "Продать" in act:
            styles[act_idx] = "background-color: #FFCDD2; color: #B71C1C; font-weight: bold;"

        return styles

    display_df = df_res[[
        "Название", "Тикер", "Вид актива", "Баллы", "Рыночная цена", "ТВХ", "Лотов",
        "Вложено, ₽", "Текущая стоимость, ₽", "Доля в портфеле, %",
        "Прибыль или убыток", "P/L %",
        "Дивиденды за 12 мес.", "Див. доходность, %", "Див брутто", "Див нетто",
        "Планируемая сумма, ₽", "Коэфф. (див/цб)", "Скорр. сумма, ₽",
        "Лотов на план. сумму", "Целевые лоты", "Загруженность, %", "Действия",
    ]].copy()

    styled_df = (
        display_df.style
        .apply(style_pl, axis=1)
        .format({
            "Вид актива": lambda x: "",
            "Баллы": "{:.0f}",
            "Рыночная цена": lambda x: fmt_ru(x),
            "ТВХ": lambda x: fmt_ru(x),
            "Лотов": "{:.0f}",
            "Вложено, ₽": lambda x: fmt_ru(x, 0),
            "Текущая стоимость, ₽": lambda x: fmt_ru(x, 0),
            "Доля в портфеле, %": "{:.2f}%",
            "Прибыль или убыток": lambda x: fmt_ru(x, 0),
            "P/L %": "{:+.2f}%",
            "Дивиденды за 12 мес.": lambda x: fmt_ru(x),
            "Див. доходность, %": "{:.2f}%",
            "Див брутто": lambda x: fmt_ru(x, 0),
            "Див нетто": lambda x: fmt_ru(x, 0),
            "Планируемая сумма, ₽": lambda x: fmt_ru(x, 0),
            "Коэфф. (див/цб)": "{:.2f}",
            "Скорр. сумма, ₽": lambda x: fmt_ru(x, 0),
            "Лотов на план. сумму": "{:.0f}",
            "Целевые лоты": "{:.0f}",
            "Загруженность, %": "{:.0f}%",
        })
    )

    st.dataframe(styled_df, use_container_width=True, hide_index=True, height=40 + 35 * len(df_res) + 6)
    st.caption(
        f"Всего позиций: {len(df_res)} | "
        f"Вложено: {fmt_ru(total_cost, 0)} ₽ | "
        f"Стоимость активов: {fmt_ru(total_value, 0)} ₽ | "
        f"Общий P/L: {fmt_ru(total_value - total_cost, 0)} ₽ | "
        f"Див. брутто: {fmt_ru(total_gross_div, 0)} ₽ | "
        f"Див. нетто: {fmt_ru(total_net_div, 0)} ₽"
    )
