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
    """Единая функция получения дивидендов за 12м с приоритетами."""
    overrides = state.g("ticker_overrides", {})
    if isinstance(overrides, dict) and ticker in overrides and overrides[ticker].get("div_12m"):
        return float(overrides[ticker]["div_12m"])
    div_12m_dsi = state.g("div_12m_from_dsi", {})
    if isinstance(div_12m_dsi, dict) and ticker in div_12m_dsi:
        return float(div_12m_dsi[ticker])
    future_divs = state.g("future_dividends", {})
    if isinstance(future_divs, dict) and ticker in future_divs:
        return float(future_divs[ticker])
    divs_data = fetch_dividends_dohod(ticker)
    return float(divs_data.get("div_12m", 0.0))


SCENARIO_DESCRIPTIONS = {
    "cash_only": (
        "Тактическая докупка",
        "Покупаем только на свободный кеш. Текущие позиции не трогаем. Продажи не рекомендуются."
    ),
    "stocks_only": (
        "Перераспределение без кеша",
        "Перераспределяем стоимость акций. Кеш не трогаем. Продажи избыточных позиций допускаются."
    ),
    "stocks_plus_cash": (
        "Перераспределение с кешем",
        "Перераспределяем акции + свободный кеш. Продажи допускаются."
    ),
    "full_rebalance": (
        "Приведение к структуре",
        "Полный ребаланс с учётом целевой доли кеша. Продажи избыточных позиций допускаются."
    ),
}

SELL_ALLOWED = {"stocks_only", "stocks_plus_cash", "full_rebalance"}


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

    rebal_scenario = state.g("rebal_scenario", "cash_only")
    scenario_title, scenario_desc = SCENARIO_DESCRIPTIONS.get(
        rebal_scenario, ("Неизвестный режим", "")
    )
    sell_allowed = rebal_scenario in SELL_ALLOWED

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
        # Сила актива — относительная сила к IMOEX (берём из df_ranked)
        strength_map = {}
        if "relative_strength" in df_ranked.columns:
            strength_map = dict(zip(df_ranked["SECID"], df_ranked["relative_strength"]))
        elif "strength" in df_ranked.columns:
            strength_map = dict(zip(df_ranked["SECID"], df_ranked["strength"]))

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

    planned_amounts = state.g("rebalance_planned_amounts", {})
    if not isinstance(planned_amounts, dict):
        planned_amounts = {}

    # Доли из таблицы секторов (для столбца "Доля в портфеле")
    rebal_sectors_data = state.g("rebal_sectors_data", [])
    rebal_tickers_data = state.g("rebal_tickers_data", {})
    ticker_share_map = {}
    if rebal_sectors_data and rebal_tickers_data:
        for sec_row in rebal_sectors_data:
            sec = str(sec_row.get("Сектор", "")).strip()
            sec_pct = float(sec_row.get("Доля, %", 0.0))
            tickers_in_sec = rebal_tickers_data.get(sec, [])
            if tickers_in_sec:
                # Распределяем долю сектора равномерно между тикерами
                # (точнее было бы по баллам, но для простоты — равномерно)
                per_ticker = sec_pct / len(tickers_in_sec)
                for t in tickers_in_sec:
                    ticker_share_map[t] = per_ticker

    st.caption(
        f"Ставка ЦБ: **{cb_rate:.2f}%** | "
        f"Доходность индекса стаб.див: **{index_div_yield:.2f}%** | "
        f"Налог: **{tax_rate*100:.0f}%**"
    )

    # Первый проход — считаем total_value для корректных долей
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

    # Второй проход — считаем все метрики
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

        div_12m = get_div_12m(t)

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
        ticker_strength = strength_map.get(t, 0.0)

        base_planned = float(planned_amounts.get(t, 0.0))

        # Доля в портфеле из таблицы ребалансировки
        share_in_portfolio = ticker_share_map.get(t, 0.0)

        # Коэффициент корректировки
        coefficient = div_yield_tvh / cb_rate if cb_rate > 0 and div_yield_tvh > 0 else 1.0

        # Скорректированная сумма
        adjusted_amount = base_planned * coefficient

        # Рекомендуемая макс. цена (при которой див.доходность = ставке ЦБ)
        rec_max_price = (div_12m / cb_rate * 100) if cb_rate > 0 and div_12m > 0 else 0.0

        # План лотов — максимальное количество лотов по цене ТВХ на сумму покупки
        plan_lots = 0
        if base_planned > 0 and avg_price > 0:
            plan_lots = base_planned / (avg_price * lot_size)

        # Инвестировано = ТВХ × лоты × lot_size
        invested = avg_price * lots * lot_size

        # Загруженность = факт / план × 100
        load_pct = 0.0
        if plan_lots > 0:
            load_pct = (lots / plan_lots) * 100

        # Лоты по доходности (с коэффициентом)
        lots_by_yield = 0
        if plan_lots > 0 and coefficient > 0:
            lots_by_yield = round(plan_lots * coefficient)

        # Действия = лоты по доходности - факт
        action_lots = lots_by_yield - lots
        if base_planned > 0:
            if action_lots > 0:
                action_str = str(action_lots)
            elif action_lots < 0 and sell_allowed:
                action_str = str(action_lots)
            else:
                action_str = "0"
        else:
            action_str = "—"

        total_gross_div += gross_div
        total_net_div += net_div

        rows.append({
            "Название": inst.name,
            "Тикер": t,
            "Сектор": str(r.get("Сектор", "Разное")),
            "План<br>лотов": plan_lots,
            "Доля в<br>портфеле, %": share_in_portfolio,
            "Сумма<br>покупки, ₽": base_planned,
            "Рекомендуемая<br>цена": rec_max_price,
            "ТВХ": avg_price,
            "Лотов": lots,
            "Инвестировано,<br>₽": invested,
            "Загружен-<br>ность, %": load_pct,
            "Див. дох.<br>за 12мес., ₽": div_12m,
            "Дивидендная<br>доходность, %": div_yield_tvh,
            "Действия": action_str,
            "Сила<br>актива": ticker_strength,
            "Вид актива": asset_color,
            "Лотов по<br>доходности": lots_by_yield,
            "PnL, ₽": pl_rub,
            "PnL, %": pl_pct,
            "Дивиденды<br>брутто, ₽": gross_div,
            "Дивиденды<br>нетто, ₽": net_div,
            "Баллы": ticker_score,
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
            f"Стоимость активов {fmt_ru(total_value, 0)} ₽, собственный капитал {fmt_ru(equity, 0)} ₽."
        )

    st.markdown("#### Позиции")

    def style_pl(row):
        styles = [""] * len(row)
        col_idx = {col: i for i, col in enumerate(row.index)}

        # Вид актива
        color = row["Вид актива"]
        if color == "green":
            styles[col_idx["Вид актива"]] = "background-color: #4CAF50; color: #4CAF50;"
        elif color == "yellow":
            styles[col_idx["Вид актива"]] = "background-color: #FFEB3B; color: #FFEB3B;"
        elif color == "orange":
            styles[col_idx["Вид актива"]] = "background-color: #FF9800; color: #FF9800;"
        elif color == "red":
            styles[col_idx["Вид актива"]] = "background-color: #F44336; color: #F44336;"

        # Баллы
        score = float(row["Баллы"])
        if score >= 700:
            styles[col_idx["Баллы"]] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif score >= 500:
            styles[col_idx["Баллы"]] = "background-color: #FFEB3B; color: black; font-weight: bold;"
        else:
            styles[col_idx["Баллы"]] = "background-color: #F44336; color: white; font-weight: bold;"

        # PnL
        if row["PnL, ₽"] > 0:
            styles[col_idx["PnL, ₽"]] = "color: #4CAF50; font-weight: bold;"
            styles[col_idx["PnL, %"]] = "color: #4CAF50; font-weight: bold;"
        elif row["PnL, ₽"] < 0:
            styles[col_idx["PnL, ₽"]] = "color: #F44336; font-weight: bold;"
            styles[col_idx["PnL, %"]] = "color: #F44336; font-weight: bold;"

        # Див. доходность
        div_yield = row["Дивидендная<br>доходность, %"]
        if div_yield >= cb_rate:
            styles[col_idx["Дивидендная<br>доходность, %"]] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif index_div_yield > 0 and div_yield >= index_div_yield:
            styles[col_idx["Дивидендная<br>доходность, %"]] = "background-color: #2196F3; color: white; font-weight: bold;"
        else:
            styles[col_idx["Дивидендная<br>доходность, %"]] = "background-color: #F44336; color: white; font-weight: bold;"

        # Загруженность
        load = row["Загружен-<br>ность, %"]
        if load > 120:
            styles[col_idx["Загружен-<br>ность, %"]] = "background-color: #F44336; color: white; font-weight: bold;"
        elif load >= 100:
            styles[col_idx["Загружен-<br>ность, %"]] = "background-color: #FFEB3B; color: black; font-weight: bold;"
        elif load >= 90:
            styles[col_idx["Загружен-<br>ность, %"]] = "background-color: #4CAF50; color: white; font-weight: bold;"

        # Сила актива (сравнение с IMOEX)
        strength = row["Сила<br>актива"]
        if strength > 0:
            styles[col_idx["Сила<br>актива"]] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif strength < 0:
            styles[col_idx["Сила<br>актива"]] = "background-color: #F44336; color: white; font-weight: bold;"

        # Действия
        act = str(row["Действия"])
        try:
            act_num = int(act)
            if act_num > 0:
                styles[col_idx["Действия"]] = "background-color: #C8E6C9; color: #1B5E20; font-weight: bold;"
            elif act_num < 0:
                styles[col_idx["Действия"]] = "background-color: #FFCDD2; color: #B71C1C; font-weight: bold;"
        except (ValueError, TypeError):
            pass

        return styles

    display_df = df_res[[
        "Название", "Тикер", "Сектор",
        "План<br>лотов", "Доля в<br>портфеле, %", "Сумма<br>покупки, ₽",
        "Рекомендуемая<br>цена", "ТВХ", "Лотов", "Инвестировано,<br>₽",
        "Загружен-<br>ность, %",
        "Див. дох.<br>за 12мес., ₽", "Дивидендная<br>доходность, %",
        "Действия", "Сила<br>актива", "Вид актива",
        "Лотов по<br>доходности",
        "PnL, ₽", "PnL, %",
        "Дивиденды<br>брутто, ₽", "Дивиденды<br>нетто, ₽",
        "Баллы",
    ]].copy()

    styled_df = (
        display_df.style
        .apply(style_pl, axis=1)
        .format({
            "Вид актива": lambda x: "",
            "План<br>лотов": "{:.1f}",
            "Доля в<br>портфеле, %": "{:.2f}%",
            "Сумма<br>покупки, ₽": lambda x: fmt_ru(x, 2),
            "Рекомендуемая<br>цена": "{:.2f}",
            "ТВХ": "{:.2f}",
            "Лотов": "{:.0f}",
            "Инвестировано,<br>₽": lambda x: fmt_ru(x, 2),
            "Загружен-<br>ность, %": "{:.2f}%",
            "Див. дох.<br>за 12мес., ₽": "{:.2f}",
            "Дивидендная<br>доходность, %": "{:.2f}%",
            "Сила<br>актива": "{:+.2f}%",
            "Лотов по<br>доходности": "{:.0f}",
            "PnL, ₽": lambda x: fmt_ru(x, 2),
            "PnL, %": "{:+.2f}%",
            "Дивиденды<br>брутто, ₽": lambda x: fmt_ru(x, 2),
            "Дивиденды<br>нетто, ₽": lambda x: fmt_ru(x, 2),
            "Баллы": "{:.0f}",
        })
    )

    st.dataframe(styled_df, use_container_width=True, hide_index=True, height=40 + 35 * len(df_res) + 6)
    st.caption(
        f"Всего позиций: {len(df_res)} | "
        f"Вложено: {fmt_ru(total_cost, 2)} ₽ | "
        f"Стоимость активов: {fmt_ru(total_value, 2)} ₽ | "
        f"Общий P/L: {fmt_ru(total_value - total_cost, 2)} ₽ | "
        f"Див. брутто: {fmt_ru(total_gross_div, 2)} ₽ | "
        f"Див. нетто: {fmt_ru(total_net_div, 2)} ₽"
    )

    # Справка о режиме ребалансировки
    st.markdown("---")
    st.markdown("#### Режим ребалансировки")
    sell_status = "Продажи **допускаются**" if sell_allowed else "Продажи **не допускаются**"
    st.info(
        f"**{scenario_title}**\n\n"
        f"{scenario_desc}\n\n"
        f"{sell_status}."
    )
    st.caption(
        f"Сценарий выбран на вкладке «Ребалансировка». "
        f"Чтобы изменить режим, перейдите на вкладку «Ребалансировка»."
    )
