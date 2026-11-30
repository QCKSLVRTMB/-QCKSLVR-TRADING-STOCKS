from __future__ import annotations
import pandas as pd
import numpy as np
import streamlit as st
from datetime import datetime
from core import charts, state
from core.calc import get_instrument, calculate_volume_profile, get_volume_colors
from core.config import INTERVALS, TOOLS
from core.market import fetch_moex_candles, fetch_dividends_dohod
from ui.theme import seg


def snap_points(pts, df):
    if not pts or df.empty: return pts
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
                sub_df = df.iloc[start:end+1]
                if is_high: exact_idx = (sub_df['High'] - p_float).abs().idxmin()
                else: exact_idx = (sub_df['Low'] - p_float).abs().idxmin()
                snapped.append([str(exact_idx), p_float])
            else:
                snapped.append([str(p_str), p_float])
    return snapped


def _calc_clusters_by_zigzag(ticker, zigzag_pts, tf_name, interval, overlap_pct):
    """Считает кластеры по зигзагу: диапазон от первой до последней точки."""
    if len(zigzag_pts) < 2:
        return []
    # Сортируем по времени
    zigzag_sorted = sorted(zigzag_pts, key=lambda p: pd.to_datetime(p[0]))
    t_start = pd.to_datetime(zigzag_sorted[0][0])
    t_end = pd.to_datetime(zigzag_sorted[-1][0])
    days_needed = min((datetime.now() - t_start).days + 10, 730)
    df_tf = fetch_moex_candles(ticker, interval=interval, days_back=days_needed)
    if df_tf.empty:
        return []
    all_colors = get_volume_colors(df_tf, tf_name)
    mask = (df_tf.index >= t_start) & (df_tf.index <= t_end)
    df_slice = df_tf[mask]
    colors_slice = np.array(all_colors)[mask]
    if df_slice.empty:
        return []
    return calculate_volume_profile(df_slice, tf_name=tf_name, threshold_pct=overlap_pct, colors=colors_slice)


def _calc_clusters_by_channel(ticker, channel_pts, interval, overlap_pct):
    """Считает кластеры по каналу: от третьей точки канала до текущего момента."""
    if len(channel_pts) != 3:
        return []
    cluster_start_time = pd.to_datetime(channel_pts[2][0])
    days_needed = min((datetime.now() - cluster_start_time).days + 10, 730)
    df_h1 = fetch_moex_candles(ticker, interval=interval, days_back=days_needed)
    if df_h1.empty:
        return []
    all_colors = get_volume_colors(df_h1, "H1")
    mask = df_h1.index >= cluster_start_time
    df_slice = df_h1[mask]
    colors_slice = np.array(all_colors)[mask]
    if df_slice.empty:
        return []
    return calculate_volume_profile(df_slice, tf_name="H1", threshold_pct=overlap_pct, colors=colors_slice)


def render_trade_planner(ticker: str, df_stocks: pd.DataFrame):
    inst = get_instrument(ticker, df_stocks)
    tdata = state.ticker(ticker)
    mobile = state.g("mobile_view")

    portfolio_data_list = state.g("portfolio_data", [])
    port_item = next((p for p in portfolio_data_list if p.get("Тикер") == ticker), None)

    with st.spinner("Загрузка дивидендов..."):
        divs = fetch_dividends_dohod(ticker)
        div_12m = divs.get("div_12m", 0.0)

    st.subheader(f"{ticker} — {inst.name}")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Цена", f"{inst.price:.2f} ₽", f"{inst.change_pct:+.2f}%" if hasattr(inst, 'change_pct') else None)
    c2.metric("Лот", f"{inst.lot_size} шт.")
    c3.metric("Стоимость лота", f"{inst.lot_value:.2f} ₽")
    c4.metric("Листинг", f"{inst.list_level} ур.")

    st.markdown("#### Текущие метрики (из портфеля)")
    m1, m2, m3, m4 = st.columns(4)
    if port_item:
        try:
            tvh = float(port_item["ТВХ"])
            lots = int(port_item["Лотов"])
        except (ValueError, TypeError):
            tvh, lots = 0.0, 0
        pl_pct = (inst.price / tvh - 1) * 100 if tvh > 0 else 0.0
        yield_tvh = (div_12m / tvh * 100) if tvh > 0 else 0.0
    else:
        tvh, lots = 0.0, 0
        pl_pct, yield_tvh = 0.0, 0.0
    yield_market = (div_12m / inst.price * 100) if inst.price > 0 else 0.0

    m1.metric("P/L (курсовая)", f"{pl_pct:+.2f}%" if port_item else "—")
    m2.metric("Див. доходность (по рынку)", f"{yield_market:.2f}%" if div_12m > 0 else "—")
    m3.metric("Див. доходность (по ТВХ)", f"{yield_tvh:.2f}%" if (div_12m > 0 and port_item) else "—")
    m4.metric("Выплата на акцию (12м)", f"{div_12m:.2f} ₽" if div_12m > 0 else "—")

    st.markdown("#### Параметры сделки")
    c_sl, c_tp = st.columns(2)
    with c_sl:
        buy_level = st.number_input("Уровень покупок", value=float(tdata.get("buy_level") or 0.0), step=float(inst.min_step), format=f"%.{inst.decimals}f", key=f"buy_{ticker}")
        tdata["buy_level"] = float(buy_level) if buy_level > 0 else None
    with c_tp:
        sell_level = st.number_input("Уровень продаж", value=float(tdata.get("sell_level") or 0.0), step=float(inst.min_step), format=f"%.{inst.decimals}f", key=f"sell_{ticker}")
        tdata["sell_level"] = float(sell_level) if sell_level > 0 else None

    st.markdown("#### Расчет усреднения (ТВХ)")
    if "entries" not in tdata: tdata["entries"] = []
    rows = []
    if port_item:
        rows.append({"Цена": float(port_item["ТВХ"]), "Лотов": int(port_item["Лотов"]), "Комментарий": "Из портфеля", "Lock": True})
    for e in tdata["entries"]:
        try:
            rows.append({"Цена": float(e["price"]), "Лотов": int(e["qty"]), "Комментарий": str(e.get("note", "")), "Lock": False})
        except (ValueError, TypeError):
            pass
    df_entries = pd.DataFrame(rows) if rows else pd.DataFrame(columns=["Цена", "Лотов", "Комментарий", "Lock"])
    edited = st.data_editor(
        df_entries, num_rows="dynamic", use_container_width=True, hide_index=True,
        column_config={
            "Цена": st.column_config.NumberColumn(format=f"%.{inst.decimals}f", step=inst.min_step),
            "Лотов": st.column_config.NumberColumn(step=1),
            "Комментарий": st.column_config.TextColumn(),
            "Lock": None
        }
    )
    old_tvh_line = float(port_item["ТВХ"]) if port_item else 0.0
    new_avg_line = 0.0
    if not edited.empty and "Цена" in edited.columns and "Лотов" in edited.columns:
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
        calc_df = edited.dropna(subset=["Цена", "Лотов"]).copy()
        calc_df["Цена"] = pd.to_numeric(calc_df["Цена"], errors="coerce")
        calc_df["Лотов"] = pd.to_numeric(calc_df["Лотов"], errors="coerce")
        calc_df = calc_df.dropna(subset=["Цена", "Лотов"])
        total_lots = calc_df["Лотов"].sum()
        total_cost = (calc_df["Цена"] * calc_df["Лотов"] * inst.lot_size).sum()
        if total_lots > 0 and total_cost > 0:
            avg_price = total_cost / (total_lots * inst.lot_size)
            new_avg_line = avg_price
            st.markdown("##### Результат усреднения")
            r1, r2, r3 = st.columns(3)
            r1.metric("Средняя цена (ТВХ)", f"{avg_price:.2f} ₽")
            new_yield = (div_12m / avg_price * 100) if (avg_price > 0 and div_12m > 0) else 0.0
            r2.metric("Див. доходность (после усреднения)", f"{new_yield:.2f}%")
            if sell_level > 0:
                r3.metric("Доходность до продажи", f"{(sell_level / avg_price - 1) * 100:.2f}%")
            elif buy_level > 0:
                r3.metric("Риск до покупки", f"{(1 - buy_level / avg_price) * 100:.2f}%")

    # ============================================================
    # Графики рынка — 5 toggle в два ряда
    # ============================================================
    st.markdown("#### Графики рынка")
    c_tog1, c_tog2, c_tog3 = st.columns(3)
    with c_tog1:
        show_clusters_w = st.toggle("Кластеры (W)", value=tdata.get("show_clusters_w", False), key=f"clu_w_{ticker}")
        tdata["show_clusters_w"] = show_clusters_w
    with c_tog2:
        show_clusters_d1 = st.toggle("Кластеры (D1)", value=tdata.get("show_clusters_d1", False), key=f"clu_d1_{ticker}")
        tdata["show_clusters_d1"] = show_clusters_d1
    with c_tog3:
        show_clusters_h1 = st.toggle("Кластеры (H1)", value=tdata.get("show_clusters_h1", False), key=f"clu_h1_{ticker}")
        tdata["show_clusters_h1"] = show_clusters_h1

    c_tog4, c_tog5 = st.columns(2)
    with c_tog4:
        show_custom_clusters = st.toggle("Диапазон кластеров (W)", value=tdata.get("show_custom_clusters", False), key=f"clu_custom_{ticker}")
        tdata["show_custom_clusters"] = show_custom_clusters
    with c_tog5:
        show_div_scale = st.toggle("Шкала див. доходности", value=tdata.get("show_div_scale", False), key=f"div_scale_{ticker}")
        tdata["show_div_scale"] = show_div_scale

    # Параметры для шкалы дивидендной доходности
    cb_rate = float(state.g("cb_rate", 14.0))
    _raw_idx = float(state.g("index_div_yield", 0.0) or 0.0)
    index_div_yield = _raw_idx * 100 if 0 < _raw_idx < 1.5 else _raw_idx

    # ============================================================
    # Расчет кластеров
    # ============================================================
    w_clusters_data = []       # Фиолетовые, по каналу W
    d1_clusters_data = []      # Зелёные, по зигзагу D1
    h1_clusters_data = []      # Красные, по зигзагу H1
    custom_clusters_data = []  # Синие, по custom range W

    any_clusters = show_clusters_w or show_clusters_d1 or show_clusters_h1 or show_custom_clusters
    if any_clusters:
        overlap_pct = st.slider("Порог отсечения кластеров", 10, 100, tdata.get("cluster_threshold", 50), 5, key=f"clu_bins_{ticker}")
        tdata["cluster_threshold"] = int(overlap_pct)

        # W кластеры — фиолетовые, по каналу W
        if show_clusters_w:
            w_ch = tdata["charts"]["W"].get("channel", [])
            if len(w_ch) == 3:
                w_clusters_data = _calc_clusters_by_channel(ticker, w_ch, interval=60, overlap_pct=overlap_pct)
                if not w_clusters_data:
                    st.caption("В зоне канала W нет аномальных объёмов H1.")
            else:
                st.caption("Нарисуйте канал на W для расчета кластеров.")

        # D1 кластеры — зелёные, по зигзагу D1 (отвязано от канала)
        if show_clusters_d1:
            d1_zig = tdata["charts"]["D1"].get("zigzag", [])
            if len(d1_zig) >= 2:
                d1_clusters_data = _calc_clusters_by_zigzag(ticker, d1_zig, tf_name="D1", interval=24, overlap_pct=overlap_pct)
                if not d1_clusters_data:
                    st.caption("В диапазоне зигзага D1 нет аномальных объёмов.")
            else:
                st.caption("Нарисуйте зигзаг на D1 (мин. 2 точки) для расчета кластеров.")

        # H1 кластеры — красные, по зигзагу H1 (от первой до последней точки)
        if show_clusters_h1:
            h1_zig = tdata["charts"]["H1"].get("zigzag", [])
            if len(h1_zig) >= 2:
                h1_clusters_data = _calc_clusters_by_zigzag(ticker, h1_zig, tf_name="H1", interval=60, overlap_pct=overlap_pct)
                if not h1_clusters_data:
                    st.caption("В диапазоне зигзага H1 нет аномальных объёмов.")
            else:
                st.caption("Нарисуйте зигзаг на H1 (мин. 2 точки) для расчета кластеров.")

        # Custom range кластеры — синие, по cluster_range на W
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
                        custom_clusters_data = calculate_volume_profile(df_slice, tf_name="H1", threshold_pct=overlap_pct, colors=colors_slice)
                if not custom_clusters_data:
                    st.caption("В выбранном диапазоне нет аномальных объёмов H1.")

    chart_tabs = st.tabs([cfg["label"] for cfg in INTERVALS.values()])
    for tab, (tf_name, cfg) in zip(chart_tabs, INTERVALS.items()):
        with tab:
            _render_tf_chart(
                ticker, tf_name, cfg, inst, tdata, mobile,
                old_tvh_line, new_avg_line, buy_level, sell_level,
                w_clusters_data, d1_clusters_data, h1_clusters_data, custom_clusters_data,
                show_div_scale=show_div_scale,
                div_12m=div_12m,
                cb_rate=cb_rate,
                index_div_yield=index_div_yield,
            )
    state.autosave()


def _render_tf_chart(
    ticker, tf_name, cfg, inst, tdata, mobile,
    old_tvh, new_avg, buy_level, sell_level,
    w_clusters_data, d1_clusters_data, h1_clusters_data, custom_clusters_data,
    show_div_scale=False, div_12m=0.0, cb_rate=14.0, index_div_yield=0.0
):
    chart_data = tdata["charts"][tf_name]
    if tf_name == "W":
        available_tools = ["channel", "fib_w", "cluster_range"]
    elif tf_name == "D1":
        available_tools = ["channel", "zigzag", "fib_d1"]
    else:
        available_tools = ["zigzag", "fib_h1"]

    tool_labels = {"cluster_range": "Диапазон кластеров"}

    c1, c2 = st.columns([1, 1])
    with c1:
        tool = seg("Инструмент", available_tools, key=f"tool_{ticker}_{tf_name}", default=available_tools[0], fmt=lambda x: tool_labels.get(x, TOOLS.get(x, x))) or available_tools[0]
    with c2:
        cc1, cc2 = st.columns(2)
        show_tools = cc1.toggle("Разметка", value=chart_data.get("show_tools", True), key=f"tools_{ticker}_{tf_name}")
        chart_data["show_tools"] = bool(show_tools)
        show_position = cc1.toggle("Позиция", value=chart_data.get("show_position", True), key=f"pos_{ticker}_{tf_name}")
        chart_data["show_position"] = bool(show_position)
        show_info = cc2.toggle("Информация", value=chart_data.get("show_info", True), key=f"info_{ticker}_{tf_name}")
        chart_data["show_info"] = bool(show_info)

    if tf_name == "W":
        target_tool = tool if tool in ["channel", "cluster_range"] else "fib"
    elif tf_name == "D1":
        target_tool = tool if tool in ["channel", "zigzag"] else "fib"
    else:
        target_tool = "zigzag" if tool == "zigzag" else "fib"

    if target_tool not in chart_data: chart_data[target_tool] = []

    b1, b2 = st.columns(2)
    if b1.button("Отменить", key=f"undo_{ticker}_{tf_name}", use_container_width=True):
        if chart_data.get(target_tool): chart_data[target_tool].pop(); state.autosave(force=True); st.rerun()
    if b2.button("Очистить", key=f"clr_{ticker}_{tf_name}", use_container_width=True):
        chart_data[target_tool] = []; state.autosave(force=True); st.rerun()

    df = fetch_moex_candles(ticker, cfg["interval"], cfg["days_back"])
    if df.empty:
        st.warning("Нет данных MOEX.")
        return

    w_ch = tdata["charts"]["W"].get("channel", [])
    d1_zig = tdata["charts"]["D1"].get("zigzag", [])

    zoom_start = None
    if tf_name == "D1" and len(w_ch) == 3: zoom_start = w_ch[2][0]
    elif tf_name == "H1" and len(d1_zig) >= 4: zoom_start = d1_zig[-4][0]

    # Для W и D1 — отрисовка от даты экстремума
    extreme_date_str = state.g("extreme_date", "24.07.2026")
    try:
        extreme_dt = pd.to_datetime(extreme_date_str, dayfirst=True)
    except Exception:
        extreme_dt = None

    default_bars = 200
    if zoom_start:
        try:
            z_time = pd.to_datetime(zoom_start)
            filtered_df = df.loc[z_time:]
            view = df.tail(default_bars).copy() if len(filtered_df) < 10 else filtered_df.copy()
        except Exception:
            view = df.tail(default_bars).copy()
    elif tf_name in ["W", "D1"] and extreme_dt is not None and extreme_dt <= df.index[-1]:
        view = df[df.index >= extreme_dt].copy()
        if view.empty or len(view) < 5:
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
        max_pts = 3 if tool == "channel" else (2 if tool in ["fib_w", "fib_d1", "fib_h1", "cluster_range"] else None)

        if max_pts is None or len(new_pts) < max_pts:
            if tool == "channel":
                if len(new_pts) == 0: new_pts.append([str(bar.name), float(y)])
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
                            y_start, y_end = float(view.loc[t_start, 'Low']), float(view.loc[t_end, 'Low'])
                            t_mid = view_period['High'].idxmax(); y_mid = float(view_period.loc[t_mid, 'High'])
                        else:
                            y_start, y_end = float(view.loc[t_start, 'High']), float(view.loc[t_end, 'High'])
                            t_mid = view_period['Low'].idxmin(); y_mid = float(view_period.loc[t_mid, 'Low'])
                        new_pts = [[str(t_start), float(y_start)], [str(t_mid), float(y_mid)], [str(t_end), float(y_end)]]
            elif tool == "cluster_range":
                if len(new_pts) == 0: new_pts.append([str(bar.name), float(bar['Low'])])
                elif len(new_pts) == 1: new_pts.append([str(bar.name), float(bar['High'])])
            elif "zigzag" in tool:
                if new_pts and pd.to_datetime(new_pts[-1][0]) == bar.name:
                    try:
                        last_y = float(new_pts[-1][1])
                    except (ValueError, TypeError):
                        last_y = 0.0
                    new_pts[-1] = [str(bar.name), float(bar['Low']) if last_y == bar['High'] else float(bar['High'])]
                elif not new_pts:
                    current_price = float(view.iloc[-1]['Close'])
                    snapped_y = float(bar['Low']) if (float(bar['High'])+float(bar['Low']))/2 < current_price else float(bar['High'])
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
                        is_last_high = float(new_pts[-1][1]) == view.loc[pd.to_datetime(new_pts[-1][0]), 'High']
                    except Exception:
                        pass
                    snapped_y = float(bar['Low']) if is_last_high else float(bar['High'])
                    new_pts.append([str(bar.name), float(snapped_y)])
            else:  # fib
                if len(new_pts) == 0:
                    new_pts.append([str(bar.name), float(bar['High']) if abs(y-float(bar['High']))<abs(y-float(bar['Low'])) else float(bar['Low'])])
                elif len(new_pts) == 1:
                    try:
                        y0_float = float(new_pts[0][1])
                    except (ValueError, TypeError):
                        y0_float = float(y)
                    if y > y0_float:
                        new_pts[0] = [new_pts[0][0], float(view.loc[pd.to_datetime(new_pts[0][0]), 'Low'])]
                        new_pts.append([str(bar.name), float(bar['High'])])
                    else:
                        new_pts[0] = [new_pts[0][0], float(view.loc[pd.to_datetime(new_pts[0][0]), 'High'])]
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
    elif tf_name == "H1":
        h1_zig_s = snap_points(h1_zig_s, view)
        h1_fib_s = snap_points(h1_fib_s, view)

    # D1-зигзаг виден на всех таймфреймах
    if tf_name != "D1":
        d1_zig_s = snap_points(d1_zig_s, view)

    fig = charts.build_figure(view, tf_name=tf_name, title=f"{ticker} — {tf_name}", decimals=inst.decimals, mobile=mobile, show_info=show_info)

    time_buffer = pd.Timedelta(days=10) if tf_name in ["D1", "W"] else pd.Timedelta(hours=12)
    x_left = view.index[0]
    x_right = view.index[-1] + time_buffer

    # Кластеры с цветами по таймфреймам
    if w_clusters_data: charts.draw_clusters(fig, w_clusters_data, x_left, x_right, color="purple")
    if d1_clusters_data: charts.draw_clusters(fig, d1_clusters_data, x_left, x_right, color="green")
    if h1_clusters_data: charts.draw_clusters(fig, h1_clusters_data, x_left, x_right, color="red")
    if custom_clusters_data: charts.draw_clusters(fig, custom_clusters_data, x_left, x_right, color="blue")

    # Шкала дивидендной доходности
    if show_div_scale:
        charts.draw_div_yield_scale(fig, div_12m, inst.price, cb_rate, index_div_yield, x_left, x_right, view)

    if show_tools:
        # W — фиолетовый
        if w_ch_s: charts.draw_channel(fig, w_ch_s, x_right, color="purple")
        if w_fib_s: charts.draw_fib(fig, w_fib_s, x_left, x_right, "purple", "0.5 W")
        if w_cr_s and len(w_cr_s) == 2: charts.draw_zigzag(fig, w_cr_s, "#7B1FA2", "Диапазон W")
        # D1 — зелёный
        if d1_ch_s: charts.draw_channel(fig, d1_ch_s, x_right, color="green")
        if d1_zig_s: charts.draw_zigzag(fig, d1_zig_s, "#26a69a", "Тенденция (D1)")
        if d1_fib_s: charts.draw_fib(fig, d1_fib_s, x_left, x_right, "green", "0.5 D1")
        # H1 — красный зигзаг, зелёный fib
        if h1_zig_s and tf_name in ["D1", "H1"]: charts.draw_zigzag(fig, h1_zig_s, "#ef5350", "Зигзаг (H1)")
        if h1_fib_s and tf_name == "H1": charts.draw_fib(fig, h1_fib_s, x_left, x_right, "green", "0.5 H1")

    if show_position:
        charts.draw_trade_visuals(fig, old_tvh, new_avg, buy_level, sell_level, x_left, x_right, inst.decimals)

    st.plotly_chart(fig, use_container_width=True, key=chart_key, on_select="rerun", selection_mode="points", config=charts.PLOT_CONFIG)
    st.caption(f"Диапазон отображения: {view.index[0].strftime('%d.%m.%Y %H:%M')} – {view.index[-1].strftime('%d.%m.%Y %H:%M')} · Баров: {len(view)}")
