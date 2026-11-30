from __future__ import annotations
import pandas as pd
import numpy as np
import streamlit as st
import streamlit.components.v1 as components
import math
from datetime import datetime
from core import charts, state
from core.calc import get_instrument, calculate_volume_profile, get_volume_colors
from core.config import INTERVALS, TOOLS
from core.market import fetch_moex_candles, fetch_dividends_dohod
from ui.theme import seg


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


def snap_points(pts, df):
    if not pts or df.empty:
        return pts
    snapped = []
    for p_str, p_val in pts:
        try:
            t = pd.to_datetime(p_str)
            p_float = float(p_val)
        except (ValueError, TypeError):
            snapped.append([p_str, p_val])
            continue
        tol = 1e-4 * max(abs(p_float), 1.0)
        mask_high = (df['High'] - p_float).abs() <= tol
        mask_low = (df['Low'] - p_float).abs() <= tol
        matching_indices = df.index[mask_high | mask_low]
        if len(matching_indices) > 0:
            idx = matching_indices.get_indexer([t], method='nearest')[0]
            snapped.append([str(matching_indices[idx]), p_float])
        else:
            idx = df.index.get_indexer([t], method='nearest')[0]
            if idx >= 0:
                bar = df.iloc[idx]
                is_high = abs(p_float - bar['High']) <= abs(p_float - bar['Low'])
                start = max(0, idx - 1000)
                end = min(len(df) - 1, idx + 1000)
                sub_df = df.iloc[start:end + 1]
                if is_high:
                    exact_idx = (sub_df['High'] - p_float).abs().idxmin()
                else:
                    exact_idx = (sub_df['Low'] - p_float).abs().idxmin()
                snapped.append([str(exact_idx), p_float])
            else:
                snapped.append([str(p_str), p_float])
    return snapped


def render_metrics_table(title, rows):
    """Рендерит таблицу метрик через st.components.v1.html().
    
    rows: список кортежей (label, value, tooltip, color_class)
    color_class: 'ok', 'warn', 'bad', 'neutral'
    """
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            margin: 0;
            padding: 8px 0;
            background: transparent;
        }}
        h3 {{
            font-size: 16px;
            font-weight: 600;
            margin: 0 0 8px 0;
            color: #0f172a;
        }}
        table {{
            width: 100%;
            border-collapse: collapse;
            font-size: 14px;
        }}
        th {{
            text-align: left;
            padding: 8px 12px;
            color: #64748b;
            font-weight: 500;
            border-bottom: 2px solid #e2e8f0;
        }}
        th:last-child {{
            text-align: right;
        }}
        td {{
            padding: 10px 12px;
            border-bottom: 1px solid #f1f5f9;
            color: #334155;
        }}
        td:last-child {{
            text-align: right;
            font-weight: 600;
        }}
        .val-ok {{ color: #16a34a; }}
        .val-warn {{ color: #d97706; }}
        .val-bad {{ color: #dc2626; }}
        .val-neutral {{ color: #0f172a; }}
    </style>
    </head>
    <body>
        <h3>{title}</h3>
        <table>
            <thead>
                <tr>
                    <th>Параметр</th>
                    <th>Значение</th>
                </tr>
            </thead>
            <tbody>
    """
    for label, value, tooltip, color_class in rows:
        html += f"""
                <tr title="{tooltip}">
                    <td>{label}</td>
                    <td class="val-{color_class}">{value}</td>
                </tr>
        """
    html += """
            </tbody>
        </table>
    </body>
    </html>
    """
    height = 60 + len(rows) * 42
    components.html(html, height=height, scrolling=False)


def render_trade_planner(ticker: str, df_stocks: pd.DataFrame):
    inst = get_instrument(ticker, df_stocks)
    tdata = state.ticker(ticker)
    mobile = state.g("mobile_view")

    st.subheader(f"{ticker} — {inst.name}")

    # ============================================================
    # 1. БАЗОВЫЕ МЕТРИКИ ИНСТРУМЕНТА
    # ============================================================
    base_rows = [
        ("Цена", f"{fmt_ru(inst.price)} ₽", "Текущая рыночная цена акции", "neutral"),
        ("Лот", f"{inst.lot_size} шт.", "Количество акций в одном лоте", "neutral"),
        ("Стоимость лота", f"{fmt_ru(inst.lot_value)} ₽", "Стоимость одного лота по текущей цене", "neutral"),
        ("Листинг", f"{inst.list_level} ур.", "Уровень листинга на бирже (1 — высший)", "neutral"),
    ]
    render_metrics_table("Инструмент", base_rows)

    # ============================================================
    # 2. ДАННЫЕ ИЗ ПОРТФЕЛЯ И РЕБАЛАНСИРОВКИ
    # ============================================================
    portfolio_data_list = state.g("portfolio_data", [])
    port_item = next((p for p in portfolio_data_list if p.get("Тикер") == ticker), None)

    with st.spinner("Загрузка дивидендов..."):
        divs = fetch_dividends_dohod(ticker)
        div_12m = divs.get("div_12m", 0.0)

    overrides = state.g("ticker_overrides", {})
    if isinstance(overrides, dict) and ticker in overrides and overrides[ticker].get("div_12m"):
        div_12m = overrides[ticker]["div_12m"]
    if not div_12m:
        div_12m_dsi = state.g("div_12m_from_dsi", {})
        if isinstance(div_12m_dsi, dict) and ticker in div_12m_dsi:
            div_12m = div_12m_dsi[ticker]

    cb_rate = float(state.g("cb_rate", 14.0))
    _raw_idx = float(state.g("index_div_yield", 0.0) or 0.0)
    index_div_yield = _raw_idx * 100 if 0 < _raw_idx < 1.5 else _raw_idx

    planned_amounts = state.g("rebalance_planned_amounts", {})
    if not isinstance(planned_amounts, dict):
        planned_amounts = {}
    planned_amount = float(planned_amounts.get(ticker, 0.0))

    # Текущая позиция из портфеля
    if port_item:
        try:
            current_lots = int(float(port_item["Лотов"]))
            current_tvh = float(port_item["ТВХ"])
        except (ValueError, TypeError):
            current_lots, current_tvh = 0, 0.0
    else:
        current_lots, current_tvh = 0, 0.0

    lot_size = inst.lot_size if inst.lot_size > 0 else 1
    current_cost = current_tvh * current_lots * lot_size if current_tvh > 0 else 0.0

    # ============================================================
    # 3. РАСЧЁТ УСРЕДНЕНИЯ (сначала, чтобы использовать в таблицах)
    # ============================================================
    st.markdown("### Расчёт усреднения (ТВХ)")

    if "entries" not in tdata:
        tdata["entries"] = []

    # Инициализация таблицы сделок
    rows = []
    if port_item:
        rows.append({
            "Цена": current_tvh,
            "Лотов": current_lots,
            "Комментарий": "Из портфеля",
            "Lock": True
        })
    for e in tdata["entries"]:
        try:
            rows.append({
                "Цена": float(e["price"]),
                "Лотов": int(e["qty"]),
                "Комментарий": str(e.get("note", "")),
                "Lock": False
            })
        except (ValueError, TypeError):
            pass

    df_entries = pd.DataFrame(rows) if rows else pd.DataFrame(
        columns=["Цена", "Лотов", "Комментарий", "Lock", "Сумма"]
    )

    # Добавляем столбец "Сумма" = Цена × Лотов × lot_size
    if not df_entries.empty:
        df_entries["Сумма"] = df_entries["Цена"] * df_entries["Лотов"] * lot_size

    edited = st.data_editor(
        df_entries,
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        column_config={
            "Цена": st.column_config.NumberColumn(
                format=f"%.{inst.decimals}f", step=inst.min_step
            ),
            "Лотов": st.column_config.NumberColumn(step=1),
            "Комментарий": st.column_config.TextColumn(),
            "Lock": None,
            "Сумма": st.column_config.NumberColumn(
                format=f"%.{inst.decimals}f", disabled=True
            )
        }
    )

    # Пересчёт усреднения
    new_avg_line = 0.0
    total_buy_lots = 0
    total_sell_lots = 0
    total_buy_cost = 0.0
    sell_profits = []
    has_new_entries = False

    if not edited.empty and "Цена" in edited.columns and "Лотов" in edited.columns:
        # Пересчитываем сумму после редактирования
        if "Сумма" in edited.columns:
            edited["Сумма"] = edited["Цена"] * edited["Лотов"] * lot_size

        # Сохраняем только новые (не locked) сделки
        tdata["entries"] = []
        for _, r in edited.iterrows():
            if r.get("Lock") is True:
                continue
            p_val = r.get("Цена")
            q_val = r.get("Лотов")
            if pd.isna(p_val) or pd.isna(q_val):
                continue
            try:
                p_float = float(p_val)
                q_int = int(q_val)
            except (ValueError, TypeError):
                continue
            tdata["entries"].append({
                "price": p_float,
                "qty": q_int,
                "note": str(r.get("Комментарий", ""))
            })
            has_new_entries = True

        # КЛЮЧЕВОЕ ИСПРАВЛЕНИЕ: исключаем locked строки из расчёта
        # locked строки — это исходная позиция из портфеля, её нельзя считать новой покупкой
        calc_df = edited[edited.get("Lock", False) != True].dropna(subset=["Цена", "Лотов"]).copy()
        calc_df["Цена"] = pd.to_numeric(calc_df["Цена"], errors="coerce")
        calc_df["Лотов"] = pd.to_numeric(calc_df["Лотов"], errors="coerce")
        calc_df = calc_df.dropna(subset=["Цена", "Лотов"])

        buys = calc_df[calc_df["Лотов"] > 0]
        sells = calc_df[calc_df["Лотов"] < 0]

        total_buy_lots = int(buys["Лотов"].sum()) if not buys.empty else 0
        total_buy_cost = (buys["Цена"] * buys["Лотов"] * lot_size).sum() if not buys.empty else 0.0
        total_sell_lots = int(abs(sells["Лотов"].sum())) if not sells.empty else 0

        # Прибыль от продаж
        for _, sell_row in sells.iterrows():
            sell_lots = abs(int(sell_row["Лотов"]))
            sell_price = float(sell_row["Цена"])
            if current_tvh > 0:
                profit = (sell_price - current_tvh) * sell_lots * lot_size
                sell_profits.append({
                    "price": sell_price,
                    "lots": sell_lots,
                    "profit": profit
                })

        # Новое ТВХ только по новым покупкам
        if total_buy_lots > 0 and total_buy_cost > 0:
            new_avg_line = total_buy_cost / (total_buy_lots * lot_size)

    # ============================================================
    # 4. ЭФФЕКТИВНЫЕ ЗНАЧЕНИЯ ПОСЛЕ УСРЕДНЕНИЯ
    # ============================================================
    effective_lots = current_lots + total_buy_lots - total_sell_lots
    if effective_lots < 0:
        effective_lots = 0

    if has_new_entries and total_buy_lots > 0 and effective_lots > 0:
        effective_tvh = (current_cost + total_buy_cost) / (effective_lots * lot_size)
    else:
        effective_tvh = current_tvh

    effective_value = inst.price * effective_lots * lot_size
    effective_cost = effective_tvh * effective_lots * lot_size if effective_tvh > 0 else 0.0
    effective_pl = effective_value - effective_cost if (port_item or has_new_entries) else 0.0
    effective_pl_pct = (inst.price / effective_tvh - 1) * 100 if effective_tvh > 0 else 0.0
    effective_div_yield = (div_12m / effective_tvh * 100) if effective_tvh > 0 else 0.0

    # Коэффициент корректировки по дивидендной доходности
    coefficient = effective_div_yield / cb_rate if cb_rate > 0 and effective_div_yield > 0 else 1.0
    adjusted_amount = planned_amount * coefficient

    # Целевые лоты по скорректированной сумме
    target_lots = 0
    if inst.price > 0 and adjusted_amount > 0:
        target_lots = int(math.floor(adjusted_amount / (inst.price * lot_size)))

    # Загруженность
    load_pct = (effective_lots / target_lots * 100) if target_lots > 0 else 0.0

    # Действия
    action_lots = target_lots - effective_lots
    if planned_amount > 0:
        if action_lots > 0:
            action_str = f"Купить {action_lots}"
            action_color = "ok"
        elif action_lots < 0:
            action_str = f"Продать {abs(action_lots)}"
            action_color = "bad"
        else:
            action_str = "Держать"
            action_color = "neutral"
    else:
        action_str = "—"
        action_color = "neutral"

    # ============================================================
    # 5. ТАБЛИЦА "ПОРТФЕЛЬНАЯ ПОЗИЦИЯ" (с учётом усреднения)
    # ============================================================
    if port_item or has_new_entries:
        portfolio_rows = [
            ("Лотов", f"{effective_lots}", f"Текущие лоты{f' + {total_buy_lots} покупок' if total_buy_lots > 0 else ''}{f' - {total_sell_lots} продаж' if total_sell_lots > 0 else ''}", "neutral"),
            ("ТВХ", f"{fmt_ru(effective_tvh)} ₽", f"Средневзвешенная цена{' после усреднения' if has_new_entries and total_buy_lots > 0 else ''}", "neutral"),
            ("Стоимость", f"{fmt_ru(effective_value, 0)} ₽", "Текущая рыночная стоимость позиции", "neutral"),
            ("P/L", f"{fmt_ru(effective_pl, 0)} ₽ ({effective_pl_pct:+.2f}%)", "Курсовая прибыль/убыток", "ok" if effective_pl > 0 else "bad" if effective_pl < 0 else "neutral"),
            ("Див. доходность (ТВХ)", f"{effective_div_yield:.2f}%", f"Дивидендная доходность по {'новому' if has_new_entries and total_buy_lots > 0 else ''} ТВХ", "ok" if effective_div_yield >= cb_rate else "warn" if effective_div_yield >= index_div_yield else "bad"),
        ]
        if has_new_entries:
            if total_buy_lots > 0:
                portfolio_rows.append(("Новых покупок", f"+{total_buy_lots} лот(ов)", "Дополнительные лоты к покупке", "neutral"))
            if total_sell_lots > 0:
                portfolio_rows.append(("Продаж", f"-{total_sell_lots} лот(ов)", "Лоты к продаже", "bad"))
        render_metrics_table("Портфельная позиция", portfolio_rows)
    else:
        st.info("Позиция не загружена в портфель.")

    # ============================================================
    # 6. ТАБЛИЦА "ПЛАН РЕБАЛАНСИРОВКИ" (с учётом усреднения)
    # ============================================================
    if load_pct > 120:
        load_color = "bad"
        load_tooltip = f"Перегружена ({load_pct:.0f}% > 120%)"
    elif load_pct >= 100:
        load_color = "warn"
        load_tooltip = f"Норма с запасом ({load_pct:.0f}%)"
    elif load_pct >= 90:
        load_color = "ok"
        load_tooltip = f"Норма ({load_pct:.0f}%)"
    else:
        load_color = "neutral"
        load_tooltip = f"Недогруз ({load_pct:.0f}% < 90%)"

    rebalance_rows = [
        ("Планируемая сумма", f"{fmt_ru(planned_amount, 0)} ₽", "Базовая сумма из таблицы ребалансировки", "neutral"),
        ("Коэфф. (див/цб)", f"{coefficient:.2f}", f"Коэффициент корректировки: див.доходность / ставка ЦБ ({effective_div_yield:.2f}% / {cb_rate:.2f}%)", "ok" if coefficient >= 1.0 else "warn" if coefficient >= 0.7 else "bad"),
        ("Скорр. сумма", f"{fmt_ru(adjusted_amount, 0)} ₽", f"Планируемая сумма × коэффициент = {fmt_ru(planned_amount, 0)} × {coefficient:.2f}", "neutral"),
        ("Целевые лоты", f"{target_lots}", "Количество лотов по скорректированной сумме и текущей цене", "neutral"),
        ("Загруженность", f"{load_pct:.0f}%", load_tooltip, load_color),
        ("Действия", action_str, f"Рекомендация: {'докупить' if action_lots > 0 else 'сократить' if action_lots < 0 else 'удерживать'} позицию", action_color),
    ]
    render_metrics_table("План ребалансировки", rebalance_rows)

    # ============================================================
    # 7. РЕЗУЛЬТАТ УСРЕДНЕНИЯ (подробности)
    # ============================================================
    if has_new_entries:
        st.markdown("##### Результат усреднения")
        r1, r2, r3 = st.columns(3)
        if total_buy_lots > 0:
            r1.metric("Новое ТВХ (только покупки)", f"{fmt_ru(new_avg_line)} ₽")
            new_yield = (div_12m / new_avg_line * 100) if (new_avg_line > 0 and div_12m > 0) else 0.0
            r2.metric("Див. доходность (новое ТВХ)", f"{new_yield:.2f}%")
        else:
            r1.metric("Новое ТВХ", "—")
            r2.metric("Див. доходность", "—")
        r3.metric("Лотов после операций", f"{effective_lots}")

        if sell_profits:
            st.markdown("##### Прибыль от продаж")
            total_profit = sum(p["profit"] for p in sell_profits)
            for sp in sell_profits:
                st.caption(
                    f"Продажа {sp['lots']} лот(ов) по {fmt_ru(sp['price'])} ₽: "
                    f"прибыль {fmt_ru(sp['profit'], 0)} ₽"
                )
            st.success(f"**Итого прибыль от продаж: {fmt_ru(total_profit, 0)} ₽**")

    # ============================================================
    # 8. ПАРАМЕТРЫ СДЕЛКИ
    # ============================================================
    st.markdown("### Параметры сделки")

    c_sl, c_tp = st.columns(2)
    with c_sl:
        buy_level = st.number_input(
            "Уровень покупок",
            value=float(tdata.get("buy_level") or 0.0),
            step=float(inst.min_step),
            format=f"%.{inst.decimals}f",
            key=f"buy_{ticker}",
            help="Ценовой уровень для размещения заявок на покупку"
        )
        tdata["buy_level"] = float(buy_level) if buy_level > 0 else None
    with c_tp:
        sell_level = st.number_input(
            "Уровень продаж",
            value=float(tdata.get("sell_level") or 0.0),
            step=float(inst.min_step),
            format=f"%.{inst.decimals}f",
            key=f"sell_{ticker}",
            help="Ценовой уровень для размещения заявок на продажу"
        )
        tdata["sell_level"] = float(sell_level) if sell_level > 0 else None

    # ============================================================
    # 9. ГРАФИКИ РЫНКА
    # ============================================================
    st.markdown("### Графики рынка")

    c_tog1, c_tog2, c_tog3 = st.columns(3)
    with c_tog1:
        show_clusters_h1 = st.toggle(
            "Кластеры (H1)",
            value=tdata.get("show_clusters_h1", False),
            key=f"clu_h1_{ticker}",
            help="Отобразить кластеры аномальных объёмов на часовом таймфрейме"
        )
        tdata["show_clusters_h1"] = show_clusters_h1
    with c_tog2:
        show_clusters_d1 = st.toggle(
            "Кластеры (D1)",
            value=tdata.get("show_clusters_d1", False),
            key=f"clu_d1_{ticker}",
            help="Отобразить кластеры аномальных объёмов на дневном таймфрейме"
        )
        tdata["show_clusters_d1"] = show_clusters_d1
    with c_tog3:
        show_custom_clusters = st.toggle(
            "Диапазон кластеров (W)",
            value=tdata.get("show_custom_clusters", False),
            key=f"clu_custom_{ticker}",
            help="Отобразить кластеры по пользовательскому диапазону"
        )
        tdata["show_custom_clusters"] = show_custom_clusters

    show_div_scale = st.toggle(
        "Шкала див. доходности",
        value=tdata.get("show_div_scale", False),
        key=f"div_scale_{ticker}",
        help="Отобразить шкалу дивидендной доходности слева от графика"
    )
    tdata["show_div_scale"] = show_div_scale

    clusters_h1_data = []
    clusters_d1_data = []
    custom_clusters_data = []

    if show_clusters_h1 or show_clusters_d1 or show_custom_clusters:
        overlap_pct = st.slider(
            "Порог отсечения кластеров",
            10, 100,
            tdata.get("cluster_threshold", 50),
            5,
            key=f"clu_bins_{ticker}",
            help="Минимальный процент объёма для отображения кластера"
        )
        tdata["cluster_threshold"] = int(overlap_pct)

        if show_clusters_h1:
            d1_zig = tdata["charts"]["D1"].get("zigzag", [])
            if len(d1_zig) >= 4:
                last_4 = d1_zig[-4:]
                t_start = pd.to_datetime(last_4[0][0])
                t_end = pd.to_datetime(last_4[-1][0])
                days_needed = min((datetime.now() - t_start).days + 10, 730)
                df_h1 = fetch_moex_candles(ticker, interval=60, days_back=days_needed)
                if not df_h1.empty:
                    all_colors = get_volume_colors(df_h1, "H1")
                    mask = (df_h1.index >= t_start) & (df_h1.index <= t_end)
                    df_slice = df_h1[mask]
                    colors_slice = np.array(all_colors)[mask]
                    if not df_slice.empty:
                        clusters_h1_data = calculate_volume_profile(
                            df_slice, tf_name="H1",
                            threshold_pct=overlap_pct, colors=colors_slice
                        )
            else:
                st.caption("Нарисуйте зигзаг на D1 (минимум 4 точки) для расчёта кластеров H1.")

        if show_clusters_d1:
            d1_zig = tdata["charts"]["D1"].get("zigzag", [])
            if len(d1_zig) >= 4:
                last_4 = d1_zig[-4:]
                t_start = pd.to_datetime(last_4[0][0])
                t_end = pd.to_datetime(last_4[-1][0])
                days_needed = min((datetime.now() - t_start).days + 10, 730)
                df_d1 = fetch_moex_candles(ticker, interval=24, days_back=days_needed)
                if not df_d1.empty:
                    all_colors = get_volume_colors(df_d1, "D1")
                    mask = (df_d1.index >= t_start) & (df_d1.index <= t_end)
                    df_slice = df_d1[mask]
                    colors_slice = np.array(all_colors)[mask]
                    if not df_slice.empty:
                        clusters_d1_data = calculate_volume_profile(
                            df_slice, tf_name="D1",
                            threshold_pct=overlap_pct, colors=colors_slice
                        )
            else:
                st.caption("Нарисуйте зигзаг на D1 (минимум 4 точки) для расчёта кластеров D1.")

        if show_custom_clusters:
            cr_pts = tdata["charts"]["W"].get("cluster_range", [])
            if len(cr_pts) == 2:
                t1 = pd.to_datetime(cr_pts[0][0])
                t2 = pd.to_datetime(cr_pts[1][0])
                t_start, t_end = min(t1, t2), max(t1, t2)
                days_needed = min((datetime.now() - t_start).days + 10, 730)
                df_h1 = fetch_moex_candles(ticker, interval=60, days_back=days_needed)
                if not df_h1.empty:
                    all_colors = get_volume_colors(df_h1, "H1")
                    mask = (df_h1.index >= t_start) & (df_h1.index <= t_end)
                    df_slice = df_h1[mask]
                    colors_slice = np.array(all_colors)[mask]
                    if not df_slice.empty:
                        custom_clusters_data = calculate_volume_profile(
                            df_slice, tf_name="H1",
                            threshold_pct=overlap_pct, colors=colors_slice
                        )

    # ============================================================
    # 10. ОТРИСОВКА ГРАФИКОВ ПО ТАЙМФРЕЙМАМ
    # ============================================================
    chart_tabs = st.tabs([cfg["label"] for cfg in INTERVALS.values()])
    for tab, (tf_name, cfg) in zip(chart_tabs, INTERVALS.items()):
        with tab:
            _render_tf_chart(
                ticker, tf_name, cfg, inst, tdata, mobile,
                effective_tvh, new_avg_line, buy_level, sell_level,
                clusters_h1_data, clusters_d1_data, custom_clusters_data,
                show_div_scale=show_div_scale,
                div_12m=div_12m,
                cb_rate=cb_rate,
                index_div_yield=index_div_yield,
            )

    state.autosave()


def _render_tf_chart(
    ticker, tf_name, cfg, inst, tdata, mobile,
    old_tvh, new_avg, buy_level, sell_level,
    clusters_h1_data, clusters_d1_data, custom_clusters_data,
    show_div_scale=False, div_12m=0.0, cb_rate=14.0, index_div_yield=0.0
):
    chart_data = tdata["charts"][tf_name]

    if tf_name == "W":
        available_tools = ["channel", "fib_w", "cluster_range"]
    elif tf_name == "D1":
        available_tools = ["channel", "zigzag", "fib_d1", "cluster_range"]
    else:
        available_tools = ["zigzag", "fib_h1"]

    tool_labels = {"cluster_range": "Диапазон кластеров"}

    c1, c2 = st.columns([1, 1])
    with c1:
        tool = seg(
            "Инструмент", available_tools,
            key=f"tool_{ticker}_{tf_name}",
            default=available_tools[0],
            fmt=lambda x: tool_labels.get(x, TOOLS.get(x, x))
        ) or available_tools[0]
    with c2:
        cc1, cc2 = st.columns(2)
        show_tools = cc1.toggle(
            "Разметка",
            value=chart_data.get("show_tools", True),
            key=f"tools_{ticker}_{tf_name}"
        )
        chart_data["show_tools"] = bool(show_tools)
        show_position = cc1.toggle(
            "Позиция",
            value=chart_data.get("show_position", True),
            key=f"pos_{ticker}_{tf_name}"
        )
        chart_data["show_position"] = bool(show_position)
        show_info = cc2.toggle(
            "Информация",
            value=chart_data.get("show_info", True),
            key=f"info_{ticker}_{tf_name}"
        )
        chart_data["show_info"] = bool(show_info)

    if tf_name == "W":
        target_tool = tool if tool in ["channel", "cluster_range"] else "fib"
    elif tf_name == "D1":
        target_tool = tool if tool in ["channel", "zigzag", "cluster_range"] else "fib"
    else:
        target_tool = "zigzag" if tool == "zigzag" else "fib"

    if target_tool not in chart_data:
        chart_data[target_tool] = []

    b1, b2 = st.columns(2)
    if b1.button("Отменить", key=f"undo_{ticker}_{tf_name}", use_container_width=True):
        if chart_data.get(target_tool):
            chart_data[target_tool].pop()
            state.autosave(force=True)
            st.rerun()
    if b2.button("Очистить", key=f"clr_{ticker}_{tf_name}", use_container_width=True):
        chart_data[target_tool] = []
        state.autosave(force=True)
        st.rerun()

    df = fetch_moex_candles(ticker, cfg["interval"], cfg["days_back"])
    if df.empty:
        st.warning("Нет данных MOEX.")
        return

    w_ch = tdata["charts"]["W"].get("channel", [])
    d1_zig = tdata["charts"]["D1"].get("zigzag", [])

    zoom_start = None
    if tf_name == "D1" and len(w_ch) == 3:
        zoom_start = w_ch[2][0]
    elif tf_name == "H1" and len(d1_zig) >= 4:
        zoom_start = d1_zig[-4][0]

    default_bars = 200
    if zoom_start:
        try:
            z_time = pd.to_datetime(zoom_start)
            filtered_df = df.loc[z_time:]
            view = df.tail(default_bars).copy() if len(filtered_df) < 10 else filtered_df.copy()
        except Exception:
            view = df.tail(default_bars).copy()
    else:
        view = df.tail(default_bars).copy()

    chart_key = f"chart_{ticker}_{tf_name}"
    click = charts.capture_click(chart_key)
    pts = chart_data.get(target_tool, [])

    if click:
        x, y = click
        y = float(inst.round_price(y))
        bar = view.iloc[view.index.get_indexer([pd.to_datetime(x)], method='nearest')[0]]
        new_pts = pts.copy()
        max_pts = 3 if tool == "channel" else (
            2 if tool in ["fib_w", "fib_d1", "fib_h1", "cluster_range"] else None
        )

        if max_pts is None or len(new_pts) < max_pts:
            if tool == "channel":
                if len(new_pts) == 0:
                    new_pts.append([str(bar.name), float(y)])
                elif len(new_pts) == 1:
                    first_time = pd.to_datetime(new_pts[0][0])
                    second_time = pd.to_datetime(bar.name)
                    t_start, t_end = min(first_time, second_time), max(first_time, second_time)
                    view_period = view.loc[t_start:t_end]
                    if not view_period.empty:
                        try:
                            y0_float = float(new_pts[0][1])
                        except (ValueError, TypeError):
                            y0_float = float(y)
                        is_up = y > y0_float
                        if is_up:
                            y_start = float(view.loc[t_start, 'Low'])
                            y_end = float(view.loc[t_end, 'Low'])
                            t_mid = view_period['High'].idxmax()
                            y_mid = float(view_period.loc[t_mid, 'High'])
                        else:
                            y_start = float(view.loc[t_start, 'High'])
                            y_end = float(view.loc[t_end, 'High'])
                            t_mid = view_period['Low'].idxmin()
                            y_mid = float(view_period.loc[t_mid, 'Low'])
                        new_pts = [
                            [str(t_start), float(y_start)],
                            [str(t_mid), float(y_mid)],
                            [str(t_end), float(y_end)]
                        ]
            elif tool == "cluster_range":
                if len(new_pts) == 0:
                    new_pts.append([str(bar.name), float(bar['Low'])])
                elif len(new_pts) == 1:
                    new_pts.append([str(bar.name), float(bar['High'])])
            elif "zigzag" in tool:
                if new_pts and pd.to_datetime(new_pts[-1][0]) == bar.name:
                    try:
                        last_y = float(new_pts[-1][1])
                    except (ValueError, TypeError):
                        last_y = 0.0
                    new_pts[-1] = [
                        str(bar.name),
                        float(bar['Low']) if last_y == bar['High'] else float(bar['High'])
                    ]
                elif not new_pts:
                    current_price = float(view.iloc[-1]['Close'])
                    snapped_y = float(bar['Low']) if (
                        float(bar['High']) + float(bar['Low'])
                    ) / 2 < current_price else float(bar['High'])
                    new_pts.append([str(bar.name), float(snapped_y)])
                elif len(new_pts) == 1:
                    try:
                        y0_float = float(new_pts[0][1])
                    except (ValueError, TypeError):
                        y0_float = float(y)
                    snapped_y = float(bar['High']) if y > y0_float else float(bar['Low'])
                    new_pts.append([str(bar.name), float(snapped_y)])
                else:
                    is_last_high = False
                    try:
                        is_last_high = float(new_pts[-1][1]) == view.loc[
                            pd.to_datetime(new_pts[-1][0]), 'High'
                        ]
                    except Exception:
                        pass
                    snapped_y = float(bar['Low']) if is_last_high else float(bar['High'])
                    new_pts.append([str(bar.name), float(snapped_y)])
            else:
                if len(new_pts) == 0:
                    new_pts.append([
                        str(bar.name),
                        float(bar['High']) if abs(y - float(bar['High'])) < abs(
                            y - float(bar['Low'])
                        ) else float(bar['Low'])
                    ])
                elif len(new_pts) == 1:
                    try:
                        y0_float = float(new_pts[0][1])
                    except (ValueError, TypeError):
                        y0_float = float(y)
                    if y > y0_float:
                        new_pts[0] = [
                            new_pts[0][0],
                            float(view.loc[pd.to_datetime(new_pts[0][0]), 'Low'])
                        ]
                        new_pts.append([str(bar.name), float(bar['High'])])
                    else:
                        new_pts[0] = [
                            new_pts[0][0],
                            float(view.loc[pd.to_datetime(new_pts[0][0]), 'High'])
                        ]
                        new_pts.append([str(bar.name), float(bar['Low'])])

        if new_pts != pts:
            chart_data[target_tool] = new_pts
            state.autosave(force=True)
            st.rerun()

    # Сборка данных для отрисовки
    w_ch_s = tdata["charts"]["W"].get("channel", [])
    w_fib_s = tdata["charts"]["W"].get("fib", [])
    w_cr_s = tdata["charts"]["W"].get("cluster_range", [])
    d1_ch_s = tdata["charts"]["D1"].get("channel", [])
    d1_zig_s = tdata["charts"]["D1"].get("zigzag", [])
    d1_fib_s = tdata["charts"]["D1"].get("fib", [])
    d1_cr_s = tdata["charts"]["D1"].get("cluster_range", [])
    h1_zig_s = tdata["charts"]["H1"].get("zigzag", [])
    h1_fib_s = tdata["charts"]["H1"].get("fib", [])

    if tf_name == "W":
        w_ch_s = snap_points(w_ch_s, view)
        w_fib_s = snap_points(w_fib_s, view)
        w_cr_s = snap_points(w_cr_s, view)
    elif tf_name == "D1":
        d1_ch_s = snap_points(d1_ch_s, view)
        d1_zig_s = snap_points(d1_zig_s, view)
        d1_fib_s = snap_points(d1_fib_s, view)
        d1_cr_s = snap_points(d1_cr_s, view)
    elif tf_name == "H1":
        h1_zig_s = snap_points(h1_zig_s, view)
        h1_fib_s = snap_points(h1_fib_s, view)

    fig = charts.build_figure(
        view, tf_name=tf_name,
        title=f"{ticker} — {tf_name}",
        decimals=inst.decimals, mobile=mobile, show_info=show_info
    )

    time_buffer = pd.Timedelta(days=10) if tf_name in ["D1", "W"] else pd.Timedelta(hours=12)
    x_left = view.index[0]
    x_right = view.index[-1] + time_buffer

    # Кластеры
    if clusters_h1_data:
        charts.draw_clusters(fig, clusters_h1_data, x_left, x_right, color="red")
    if clusters_d1_data:
        charts.draw_clusters(fig, clusters_d1_data, x_left, x_right, color="green")
    if custom_clusters_data:
        charts.draw_clusters(fig, custom_clusters_data, x_left, x_right, color="blue")

    # Шкала дивидендной доходности
    if show_div_scale:
        charts.draw_div_yield_scale(
            fig, div_12m, inst.price, cb_rate, index_div_yield,
            x_left, x_right, view
        )

    if show_tools:
        if w_ch_s:
            charts.draw_channel(fig, w_ch_s, x_right, color="purple")
        if w_fib_s:
            charts.draw_fib(fig, w_fib_s, x_left, x_right, "purple", "0.5 W")
        if w_cr_s and len(w_cr_s) == 2:
            charts.draw_zigzag(fig, w_cr_s, "#00BCD4", "Диапазон W")
        if d1_ch_s:
            charts.draw_channel(fig, d1_ch_s, x_right, color="blue")
        if d1_zig_s:
            charts.draw_zigzag(fig, d1_zig_s, "#26a69a", "Тенденция (D1)")
        if d1_fib_s:
            charts.draw_fib(fig, d1_fib_s, x_left, x_right, "blue", "0.5 D1")
        if d1_cr_s and len(d1_cr_s) == 2:
            charts.draw_zigzag(fig, d1_cr_s, "#00BCD4", "Диапазон D1")
        if h1_zig_s and tf_name in ["D1", "H1"]:
            charts.draw_zigzag(fig, h1_zig_s, "#ef5350", "Зигзаг (H1)")
        if h1_fib_s and tf_name == "H1":
            charts.draw_fib(fig, h1_fib_s, x_left, x_right, "green", "0.5 H1")

    if show_position:
        charts.draw_trade_visuals(
            fig, old_tvh, new_avg, buy_level, sell_level,
            x_left, x_right, inst.decimals
        )

    st.plotly_chart(
        fig, use_container_width=True, key=chart_key,
        on_select="rerun", selection_mode="points",
        config=charts.PLOT_CONFIG
    )
    st.caption(
        f"Диапазон отображения: {view.index[0].strftime('%d.%m.%Y %H:%M')} – "
        f"{view.index[-1].strftime('%d.%m.%Y %H:%M')} · Баров: {len(view)}"
    )
