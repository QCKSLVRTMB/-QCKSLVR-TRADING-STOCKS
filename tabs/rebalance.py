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


def get_div_12m(ticker: str) -> float:
    """Единая функция получения дивидендов за 12м с учётом приоритетов.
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


def render_rebalance():
    st.subheader("Ребалансировка портфеля")
    st.markdown("Распределение целевого капитала по секторам и активам на основе их рейтинговых баллов.")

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
    index_div_yield = _raw_idx * 100 if 0 < _raw_idx < 1.5 else _raw_idx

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

    st.markdown("### 1. Настройка секторов")
    scenario = st.radio(
        "Сценарий распределения:",
        [
            "Без продажи (Перераспределить весь портфель + кеш)",
            "С продажей (Жесткое приведение к целевой структуре)",
            "Тактическая докупка (Распределить ТОЛЬКО текущий свободный кеш)",
        ],
        horizontal=False,
        help=(
            "1. Весь портфель пересчитывается, кеш докупает акции до целевых долей.\n"
            "2. Система может предложить продажу, чтобы достичь целевого % кеша.\n"
            "3. Идеально для усреднения: распределяется только доступный кеш, не трогая текущие позиции."
        ),
    )

    if "Без продажи" in scenario:
        base_budget = current_stocks_value + free_cash
        scenario_desc = "Весь портфель перераспределяется за счет докупки (долг не затрагивается)"
    elif "С продажей" in scenario:
        if equity <= 0:
            base_budget = 0.0
            scenario_desc = "Собственный капитал отрицательный — ребалансировка невозможна"
        else:
            base_budget = equity * (1 - target_cash_pct / 100.0)
            scenario_desc = f"Приведение к структуре с {target_cash_pct:.1f}% кеша от капитала"
    else:
        base_budget = free_cash
        scenario_desc = "Распределяем только доступные деньги, не трогая текущие позиции"

    info_lines = [
        f"Стоимость активов: {fmt_ru(current_stocks_value, 0)} ₽ | "
        f"Кеш: {fmt_ru(cash, 0)} ₽ ({cash_pct:.1f}%) | "
        f"Собственный капитал: {fmt_ru(equity, 0)} ₽",
    ]
    if margin_loan > 0:
        info_lines.append(f"Долг (плечо): {fmt_ru(margin_loan, 0)} ₽")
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
    st.caption("Тикеры автоматически загружаются из Excel-файла портфеля. Вы можете изменить их вручную.")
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
        selected = st.multiselect(
            f"Активы в секторе «{sector}»",
            options=all_tickers,
            default=default_tickers,
            key=f"tags_{sector}",
            label_visibility="collapsed",
        )
        st.session_state["rebal_tickers"][sector] = selected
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

            # ============================================================
            # ЕДИНАЯ ЛОГИКА ДИВИДЕНДНОЙ ДОХОДНОСТИ (как в portfolio.py)
            # ============================================================
            # Получаем div_12m через единую функцию с приоритетами
            div_12m = get_div_12m(t)

            # База для расчёта доходности: ТВХ если есть позиция, иначе рыночная цена
            price_for_yield = current_tvh if current_tvh > 0 else price
            div_yield = (div_12m / price_for_yield * 100) if price_for_yield > 0 else 0.0

            # Коэффициент корректировки: див.доходность / ставка ЦБ
            # 14% ЦБ, 7% див → 0.5 (сокращение позиции на 50%)
            # 14% ЦБ, 14% див → 1.0 (норма)
            # 14% ЦБ, 21% див → 1.5 (увеличение позиции на 50%)
            coefficient = div_yield / cb_rate if cb_rate > 0 and div_yield > 0 else 1.0

            # Скорректированная сумма
            adjusted_amount = planned_amount * coefficient

            # Целевые лоты по скорректированной сумме
            if price > 0 and adjusted_amount > 0:
                target_lots = int(math.floor(adjusted_amount / (price * lot_size)))
            else:
                target_lots = 0

            action_lots = target_lots - current_lots

            if action_lots > 0:
                action_str = f"Купить {action_lots}"
            elif action_lots < 0 and "С продажей" in scenario:
                action_str = f"Продать {abs(action_lots)}"
            else:
                action_str = "Держать"

            table_rows.append({
                "Сектор": sector,
                "Тикер": t,
                "Название": name_map.get(t, t),
                "Балл": score,
                "Планируемая сумма, ₽": planned_amount,
                "Див. 12м, ₽": div_12m,
                "Див. доходность, %": div_yield,
                "Коэфф. (див/цб)": coefficient,
                "Скорр. сумма, ₽": adjusted_amount,
                "Доля в секторе, %": share_in_sector,
                "Доля в портфеле, %": share_in_portfolio,
                "Текущие лоты": current_lots,
                "Целевые лоты": target_lots,
                "Действие": action_str,
            })

    if table_rows:
        planned_amounts = {}
        for r in table_rows:
            # Сохраняем скорректированную сумму как планируемую
            planned_amounts[r["Тикер"]] = float(r["Скорр. сумма, ₽"])
        state.set_global("rebalance_planned_amounts", planned_amounts)

    if not table_rows:
        st.info("Добавьте тикеры в секторы, чтобы увидеть расчет.")
        return

    df_result = pd.DataFrame(table_rows)
    df_result = df_result.sort_values("Доля в портфеле, %", ascending=False).reset_index(drop=True)

    def style_row(row):
        styles = [""] * len(row)
        score = float(row["Балл"])
        if score >= 700:
            styles[3] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif score >= 500:
            styles[3] = "background-color: #FFEB3B; color: black; font-weight: bold;"
        else:
            styles[3] = "background-color: #F44336; color: white; font-weight: bold;"

        # Див. доходность — цветная подсветка
        div_yield = row["Див. доходность, %"]
        div_idx = list(row.index).index("Див. доходность, %")
        if div_yield >= cb_rate:
            styles[div_idx] = "background-color: #4CAF50; color: white; font-weight: bold;"
        elif index_div_yield > 0 and div_yield >= index_div_yield:
            styles[div_idx] = "background-color: #2196F3; color: white; font-weight: bold;"
        else:
            styles[div_idx] = "background-color: #F44336; color: white; font-weight: bold;"

        # Коэффициент — цветная подсветка
        coeff = row["Коэфф. (див/цб)"]
        coeff_idx = list(row.index).index("Коэфф. (див/цб)")
        if coeff >= 1.0:
            styles[coeff_idx] = "color: #16a34a; font-weight: bold;"
        elif coeff >= 0.7:
            styles[coeff_idx] = "color: #d97706; font-weight: bold;"
        else:
            styles[coeff_idx] = "color: #dc2626; font-weight: bold;"

        act = str(row["Действие"])
        act_idx = list(row.index).index("Действие")
        if "Купить" in act:
            styles[act_idx] = "background-color: #C8E6C9; color: #1B5E20; font-weight: bold;"
        elif "Продать" in act:
            styles[act_idx] = "background-color: #FFCDD2; color: #B71C1C; font-weight: bold;"
        return styles

    styled_df = (
        df_result.style
        .apply(style_row, axis=1)
        .format({
            "Балл": "{:.0f}",
            "Планируемая сумма, ₽": lambda x: fmt_ru(x, 0),
            "Див. 12м, ₽": lambda x: fmt_ru(x, 2),
            "Див. доходность, %": "{:.2f}%",
            "Коэфф. (див/цб)": "{:.2f}",
            "Скорр. сумма, ₽": lambda x: fmt_ru(x, 0),
            "Доля в секторе, %": "{:.1f}%",
            "Доля в портфеле, %": "{:.2f}%",
            "Текущие лоты": "{:.0f}",
            "Целевые лоты": "{:.0f}",
        })
    )

    st.dataframe(styled_df, use_container_width=True, hide_index=True, height=40 + 35 * len(df_result) + 6)
    total_planned = float(df_result["Планируемая сумма, ₽"].sum())
    total_adjusted = float(df_result["Скорр. сумма, ₽"].sum())
    st.markdown(
        f"**Итого базовая сумма:** {fmt_ru(total_planned, 0)} ₽ | "
        f"**Итого скорректированная:** {fmt_ru(total_adjusted, 0)} ₽ из {fmt_ru(base_budget, 0)} ₽"
    )

    if "Тактическая" in scenario:
        if margin_loan > 0:
            st.info(
                f"Свободного кеша нет, используется плечо {fmt_ru(margin_loan, 0)} ₽. "
                f"Для выхода в безубыточное положение (кеш = 0) необходимо пополнить счет на {fmt_ru(margin_loan, 0)} ₽."
            )
        elif base_budget <= 0:
            st.info("Нет свободного кеша для тактической докупки.")
        else:
            st.info(
                f"После докупки доля кеша снизится. Для возврата к целевому {target_cash_pct:.1f}% "
                f"потребуется пополнить счет или высвободить средства при росте активов."
            )
