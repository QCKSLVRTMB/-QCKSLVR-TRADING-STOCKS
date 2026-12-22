from __future__ import annotations
import streamlit as st
import pandas as pd
import math
from core import state
from core.market import fetch_moex_stocks, fetch_moex_indices, fetch_extreme_close, fetch_dividends_dohod
from core.ranking import calc_ranking
from core.calc import get_instrument

DEFAULT_SECTORS = [
    "Нефтегаз", "Финансовый", "Металлы и добыча", "Энергетика",
    "Телекомы", "Потребительский", "Химия", "Инновации",
    "Транспорт", "ИТ", "Строительство", "Разное",
]

SCENARIOS = [
    ("Тактическая докупка", "Только свободный кеш", "cash_only"),
    ("Перераспределение без кеша", "Стоимость акций, кеш не трогаем", "stocks_only"),
    ("Перераспределение с кешем", "Акции + свободный кеш", "stocks_plus_cash"),
    ("Приведение к структуре", "Полный ребаланс с целевым % кеша", "full_rebalance"),
]

SELL_ALLOWED_SCENARIOS = {"stocks_only", "stocks_plus_cash", "full_rebalance"}


def fmt_ru(v, decimals=2):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    if decimals == 0:
        return f"{int(v):,}".replace(",", " ")
    return f"{v:,.{decimals}f}".replace(",", " ").replace(".", ",")


def get_div_12m(ticker: str) -> float:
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


def _normalize_index_div_yield(raw: float) -> float:
    raw = float(raw)
    if 0 < raw < 1.5:
        return raw * 100
    return raw


def render_rebalance():
    st.subheader("Ребалансировка портфеля")
    st.markdown("Распределение целевого капитала по секторам и активам на основе рейтинга.")

    df_stocks = fetch_moex_stocks()
    df_indices = fetch_moex_indices()
    if df_stocks.empty:
        st.warning("Нет данных MOEX.")
        return

    df_stocks = df_stocks[df_stocks["PRICE"] > 0].copy()
    extreme_date = state.g("extreme_date")
    positions = state.g("portfolio_data", [])

    cb_rate = float(state.g("cb_rate", 14.0))
    _raw_idx = float(state.g("index_div_yield", 0.0) or 0.0)
    index_div_yield = _normalize_index_div_yield(state.g("index_div_yield", 0.0))

    with st.spinner("Расчет баллов акций..."):
        imoex_ext, _ = fetch_extreme_close("IMOEX", extreme_date, market="index")
        imoex_row = df_indices[df_indices["SECID"] == "IMOEX"]
        imoex_curr = float(imoex_row["CURRENTVALUE"].values[0]) if not imoex_row.empty else 0.0
        w_forms = state.g("w_formations")
        df_ranked = calc_ranking(
            df_stocks, w_forms, cb_rate, extreme_date, imoex_ext, imoex_curr,
            portfolio_data=positions,
        )
        score_map = dict(zip(df_ranked["SECID"], df_ranked["total_score"]))
        name_map = dict(zip(df_ranked["SECID"], df_ranked["SHORTNAME"]))
        # Сила актива
        strength_map = {}
        if "relative_strength" in df_ranked.columns:
            strength_map = dict(zip(df_ranked["SECID"], df_ranked["relative_strength"]))
        elif "strength" in df_ranked.columns:
            strength_map = dict(zip(df_ranked["SECID"], df_ranked["strength"]))

    cash = float(state.g("portfolio_cash", 0.0))
    cash_pct = float(state.g("portfolio_cash_pct", 0.0))
    target_cash_pct = float(state.g("cash_reserve", 20.0))

    current_stocks_value = 0.0
    for p in positions:
        inst = get_instrument(p["Тикер"], df_stocks)
        price = float(inst.price) if float(inst.price) > 0 else float(p["ТВХ"])
        lot_size = float(inst.lot_size) if float(inst.lot_size) > 0 else 1.0
        current_stocks_value += price * float(p["Лотов"]) * lot_size

    free_cash = max(cash, 0.0)
    margin_loan = max(-cash, 0.0)
    equity = current_stocks_value + cash

    st.markdown("### 1. Сценарий распределения")
    scenario_labels = [f"{s[0]} — {s[1]}" for s in SCENARIOS]
    scenario_keys = [s[2] for s in SCENARIOS]

    RADIO_KEY = "rebal_scenario_radio"
    if RADIO_KEY not in st.session_state:
        current_scenario = state.g("rebal_scenario", "cash_only")
        current_idx = scenario_keys.index(current_scenario) if current_scenario in scenario_keys else 0
        st.session_state[RADIO_KEY] = scenario_labels[current_idx]

    selected_label = st.radio(
        "Выберите режим:",
        scenario_labels,
        key=RADIO_KEY,
        horizontal=False,
    )
    selected_key = scenario_keys[scenario_labels.index(selected_label)]
    state.set_global("rebal_scenario", selected_key)

    if selected_key == "cash_only":
        base_budget = free_cash
        scenario_desc = f"Покупаем только на свободный кеш ({fmt_ru(free_cash, 0)} ₽). Текущие позиции не трогаем."
    elif selected_key == "stocks_only":
        base_budget = current_stocks_value
        scenario_desc = f"Перераспределяем стоимость акций ({fmt_ru(current_stocks_value, 0)} ₽). Кеш не трогаем."
    elif selected_key == "stocks_plus_cash":
        base_budget = current_stocks_value + free_cash
        scenario_desc = f"Перераспределяем акции + кеш ({fmt_ru(base_budget, 0)} ₽). Продажи допускаются."
    else:
        if equity <= 0:
            base_budget = 0.0
            scenario_desc = "Собственный капитал отрицательный — ребалансировка невозможна"
        else:
            base_budget = equity * (1 - target_cash_pct / 100.0)
            scenario_desc = f"Приводим к структуре с {target_cash_pct:.1f}% кеша. База: {fmt_ru(base_budget, 0)} ₽."

    info_lines = [
        f"Стоимость акций: {fmt_ru(current_stocks_value, 0)} ₽ | "
        f"Кеш: {fmt_ru(cash, 0)} ₽ ({cash_pct:.1f}%) | "
        f"Собственный капитал: {fmt_ru(equity, 0)} ₽",
    ]
    if margin_loan > 0:
        info_lines.append(f"⚠ Долг (плечо): {fmt_ru(margin_loan, 0)} ₽")
    info_lines.append(f"**Режим:** {scenario_desc}")
    info_lines.append(f"**База для распределения:** {fmt_ru(base_budget, 0)} ₽")
    st.info("\n".join(info_lines))

    if "rebal_sectors" not in st.session_state:
        saved = state.g("rebal_sectors_data", None)
        if saved:
            st.session_state["rebal_sectors"] = pd.DataFrame(saved)
        else:
            st.session_state["rebal_sectors"] = pd.DataFrame(
                [{"Сектор": s, "Доля, %": 0.0} for s in DEFAULT_SECTORS]
            )

    edited_sectors = st.data_editor(
        st.session_state["rebal_sectors"],
        num_rows="dynamic",
        use_container_width=True,
        key="rebal_sectors_editor_v3",
        column_config={
            "Сектор": st.column_config.TextColumn("Название сектора", required=True),
            "Доля, %": st.column_config.NumberColumn(
                "Целевая доля, %", min_value=0.0, max_value=100.0, step=1.0, format="%.1f%%"
            ),
        },
    )
    st.session_state["rebal_sectors"] = edited_sectors
    state.set_global("rebal_sectors_data", edited_sectors.to_dict("records"))

    total_pct = float(edited_sectors["Доля, %"].sum())
    if total_pct > 100.0:
        st.markdown(
            f"<div style='background-color: #ffcccc; padding: 10px; border-radius: 5px; color: red; font-weight: bold;'>"
            f"Ошибка: Сумма долей секторов равна {total_pct:.1f}%. Сумма не должна превышать 100%.</div>",
            unsafe_allow_html=True,
        )

    st.markdown("### 2. Выбор активов (тикеров)")
    st.caption("Тикеры загружаются из портфеля. Можно изменить вручную.")
    all_tickers = sorted(df_stocks["SECID"].unique().tolist())

    if "rebal_tickers" not in st.session_state:
        saved = state.g("rebal_tickers_data", None)
        if saved:
            st.session_state["rebal_tickers"] = saved
        else:
            st.session_state["rebal_tickers"] = {}

    if not any(st.session_state["rebal_tickers"].values()):
        for p in positions:
            sec = str(p.get("Сектор", "Разное")).strip()
            if sec not in st.session_state["rebal_tickers"]:
                st.session_state["rebal_tickers"][sec] = []
            if p["Тикер"] not in st.session_state["rebal_tickers"][sec]:
                st.session_state["rebal_tickers"][sec].append(p["Тикер"])

    for _, row in edited_sectors.iterrows():
        sector = str(row["Сектор"]).strip()
        pct = float(row["Доля, %"])
        if not sector:
            continue
        sector_budget = base_budget * (pct / 100.0)
        st.markdown(f"**{sector}** (Бюджет: {fmt_ru(sector_budget, 0)} ₽)")
        default_tickers = st.session_state["rebal_tickers"].get(sector, [])
        if f"tags_{sector}" not in st.session_state:
            st.session_state[f"tags_{sector}"] = default_tickers
        selected_tickers = st.multiselect(
            f"Активы в секторе «{sector}»",
            options=all_tickers,
            default=default_tickers,
            key=f"tags_{sector}",
            label_visibility="collapsed",
        )
        st.session_state["rebal_tickers"][sector] = selected_tickers
        state.set_global("rebal_tickers_data", st.session_state["rebal_tickers"])

    st.markdown("### 3. Итоговая таблица действий")
    table_rows = []

    for _, row in edited_sectors.iterrows():
        sector = str(row["Сектор"]).strip()
        pct = float(row["Доля, %"])
        if not sector:
            continue
        tickers = st.session_state["rebal_tickers"].get(sector, [])
        if not tickers:
            continue
        sector_budget = base_budget * (pct / 100.0)
        sector_scores = {t: float(score_map.get(t, 0)) for t in tickers}
        total_sector_score = sum(sector_scores.values())

        for t in tickers:
            score = sector_scores[t]
            if total_sector_score > 0:
                planned_amount = sector_budget * (score / total_sector_score)
                share_in_sector = (score / total_sector_score) * 100.0
            else:
                planned_amount = sector_budget / len(tickers) if len(tickers) > 0 else 0.0
                share_in_sector = 100.0 / len(tickers) if len(tickers) > 0 else 0.0

            share_in_portfolio = (planned_amount / current_stocks_value) * 100.0 if current_stocks_value > 0 else 0.0

            current_lots = 0
            current_tvh = 0.0
            for p in positions:
                if str(p["Тикер"]).strip() == t:
                    current_lots = int(float(p["Лотов"]))
                    current_tvh = float(p["ТВХ"])
                    break

            inst = get_instrument(t, df_stocks)
            price = float(inst.price) if float(inst.price) > 0 else current_tvh
            lot_size = float(inst.lot_size) if float(inst.lot_size) > 0 else 1.0

            div_12m = get_div_12m(t)
            price_for_yield = current_tvh if current_tvh > 0 else price
            div_yield = (div_12m / price_for_yield * 100) if price_for_yield > 0 else 0.0

            # Сила актива
            ticker_strength = strength_map.get(t, 0.0)

            # Вид актива
            if div_yield >= cb_rate:
                asset_color = "green"
            elif div_yield >= index_div_yield:
                asset_color = "yellow"
            elif div_yield == 0:
                asset_color = "orange"
            else:
                asset_color = "red"

            coefficient = div_yield / cb_rate if cb_rate > 0 and div_yield > 0 else 1.0
            adjusted_amount = planned_amount * coefficient

            # План лотов по ТВХ
            plan_lots = 0
            if planned_amount > 0 and price_for_yield > 0:
                plan_lots = planned_amount / (price_for_yield * lot_size)

            # Лоты по доходности (с коэффициентом)
            lots_by_yield = 0
            if plan_lots > 0 and coefficient > 0:
                lots_by_yield = round(plan_lots * coefficient)

            # Инвестировано (по текущей позиции)
            invested = current_tvh * current_lots * lot_size if current_tvh > 0 else 0.0

            # PnL
            pl_rub = 0.0
            pl_pct = 0.0
            if current_lots > 0 and current_tvh > 0 and price > 0:
                pl_rub = (price - current_tvh) * current_lots * lot_size
                pl_pct = (price / current_tvh - 1) * 100

            # Рекомендуемая цена
            rec_max_price = (div_12m / cb_rate * 100) if cb_rate > 0 and div_12m > 0 else 0.0

            # Целевые лоты
            target_lots = lots_by_yield

            # Действия
            action_lots = target_lots - current_lots
            if selected_key == "cash_only":
                if action_lots > 0:
                    action_str = str(action_lots)
                else:
                    action_str = "0"
            elif selected_key in SELL_ALLOWED_SCENARIOS:
                action_str = str(action_lots)
            else:
                action_str = "0"

            table_rows.append({
                "Название": name_map.get(t, t),
                "Тикер": t,
                "Сектор": sector,
                "План лотов": plan_lots,
                "Доля в портфеле, %": share_in_portfolio,
                "Доля в секторе, %": share_in_sector,
                "Сумма покупки, ₽": planned_amount,
                "Рекомендуемая цена": rec_max_price,
                "ТВХ": current_tvh,
                "Лотов": current_lots,
                "Инвестировано, ₽": invested,
                "Див. дох. за 12мес., ₽": div_12m,
                "Дивидендная доходность, %": div_yield,
                "Сила актива": ticker_strength,
                "Вид актива": asset_color,
                "Коэффициент": coefficient,
                "Лотов по доходности": lots_by_yield,
                "PnL, ₽": pl_rub,
                "PnL, %": pl_pct,
                "Баллы": score,
                "Действия": action_str,
            })

    if table_rows:
        planned_amounts = {}
        for r in table_rows:
            planned_amounts[r["Тикер"]] = float(r["Сумма покупки, ₽"])
        state.set_global("rebalance_planned_amounts", planned_amounts)
        state.set_global("rebalance_meta", {
            "cb_rate": cb_rate,
            "index_div_yield": index_div_yield,
            "scenario": selected_key,
            "base_budget": base_budget,
        })

    if not table_rows:
        st.info("Добавьте тикеры в секторы, чтобы увидеть расчет.")
        return

    df_result = pd.DataFrame(table_rows)
    df_result = df_result.sort_values("Доля в портфеле, %", ascending=False).reset_index(drop=True)

    def style_row(row):
        styles = [""] * len(row)
        col_idx = {col: i for i, col in enumerate(row.index)}

        # Баллы
        score = float(row["Баллы"])
        if score >= 700:
            styles[col_idx["Баллы"]] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif score >= 500:
            styles[col_idx["Баллы"]] = "background-color: #FFEB3B; color: black; font-weight: bold;"
        else:
            styles[col_idx["Баллы"]] = "background-color: #F44336; color: white; font-weight: bold;"

        # Див. доходность
        div_yield = row["Дивидендная доходность, %"]
        if div_yield >= cb_rate:
            styles[col_idx["Дивидендная доходность, %"]] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif index_div_yield > 0 and div_yield >= index_div_yield:
            styles[col_idx["Дивидендная доходность, %"]] = "background-color: #2196F3; color: white; font-weight: bold;"
        else:
            styles[col_idx["Дивидендная доходность, %"]] = "background-color: #F44336; color: white; font-weight: bold;"

        # Коэффициент
        coeff = row["Коэффициент"]
        if coeff >= 1.0:
            styles[col_idx["Коэффициент"]] = "color: #16a34a; font-weight: bold;"
        elif coeff >= 0.7:
            styles[col_idx["Коэффициент"]] = "color: #d97706; font-weight: bold;"
        else:
            styles[col_idx["Коэффициент"]] = "color: #dc2626; font-weight: bold;"

        # Сила актива
        strength = row["Сила актива"]
        if strength > 0:
            styles[col_idx["Сила актива"]] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif strength < 0:
            styles[col_idx["Сила актива"]] = "background-color: #F44336; color: white; font-weight: bold;"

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

        # PnL
        if row["PnL, ₽"] > 0:
            styles[col_idx["PnL, ₽"]] = "color: #4CAF50; font-weight: bold;"
            styles[col_idx["PnL, %"]] = "color: #4CAF50; font-weight: bold;"
        elif row["PnL, ₽"] < 0:
            styles[col_idx["PnL, ₽"]] = "color: #F44336; font-weight: bold;"
            styles[col_idx["PnL, %"]] = "color: #F44336; font-weight: bold;"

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

    display_df = df_result[[
        "Название", "Тикер", "Сектор",
        "План лотов", "Доля в портфеле, %", "Доля в секторе, %",
        "Сумма покупки, ₽", "Рекомендуемая цена",
        "ТВХ", "Лотов", "Инвестировано, ₽",
        "Див. дох. за 12мес., ₽", "Дивидендная доходность, %",
        "Сила актива", "Вид актива", "Коэффициент",
        "Лотов по доходности",
        "PnL, ₽", "PnL, %",
        "Баллы",
        "Действия",
    ]].copy()

    styled_df = (
        display_df.style
        .apply(style_row, axis=1)
        .format({
            "Вид актива": lambda x: "",
            "План лотов": "{:.1f}",
            "Доля в портфеле, %": "{:.2f}%",
            "Доля в секторе, %": "{:.1f}%",
            "Сумма покупки, ₽": lambda x: fmt_ru(x, 2),
            "Рекомендуемая цена": "{:.2f}",
            "ТВХ": "{:.2f}",
            "Лотов": "{:.0f}",
            "Инвестировано, ₽": lambda x: fmt_ru(x, 2),
            "Див. дох. за 12мес., ₽": "{:.2f}",
            "Дивидендная доходность, %": "{:.2f}%",
            "Сила актива": "{:+.2f}%",
            "Коэффициент": "{:.2f}",
            "Лотов по доходности": "{:.0f}",
            "PnL, ₽": lambda x: fmt_ru(x, 2),
            "PnL, %": "{:+.2f}%",
            "Баллы": "{:.0f}",
        })
    )

    st.dataframe(styled_df, use_container_width=True, hide_index=True, height=40 + 35 * len(df_result) + 6)
    total_planned = float(df_result["Сумма покупки, ₽"].sum())
    total_adjusted = float(df_result["Сумма покупки, ₽"].sum())  # базовая сумма
    st.markdown(
        f"**Итого базовая сумма:** {fmt_ru(total_planned, 0)} ₽ из {fmt_ru(base_budget, 0)} ₽"
    )
