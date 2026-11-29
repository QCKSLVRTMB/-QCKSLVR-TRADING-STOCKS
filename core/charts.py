def draw_div_yield_scale(fig, div_12m, current_price, cb_rate, index_div_yield, x_left, x_right):
    """Рисует шкалу дивидендной доходности с шагом 0.25% в диапазоне ЦБ ± 1.0%.

    - Серые пунктирные линии: уровни доходности 13.00%, 13.25%, ..., 15.00%
    - Красная сплошная: ставка ЦБ
    - Синяя сплошная: индекс стабильных дивидендов (если попадает в диапазон)
    - Зелёная пунктирная: текущая цена с фактической доходностью
    """
    if not div_12m or div_12m <= 0 or current_price <= 0:
        return

    shapes, annots = [], []

    # Генерируем уровни: ЦБ ± 1.0%, шаг 0.25%
    yields = []
    y = cb_rate - 1.0
    while y <= cb_rate + 1.0 + 1e-9:
        yields.append(round(y, 2))
        y += 0.25

    # Рисуем все уровни шкалы
    for yield_pct in yields:
        price_at_yield = div_12m / (yield_pct / 100)
        if price_at_yield <= 0:
            continue

        is_cb = abs(yield_pct - cb_rate) < 0.01
        is_index = index_div_yield > 0 and abs(yield_pct - index_div_yield) < 0.01

        if is_cb:
            # Ставка ЦБ — красная сплошная, крупнее
            color, dash, width = "#D32F2F", "solid", 2
            label = f"ЦБ {yield_pct:.2f}%"
            bgcolor = "rgba(211, 47, 47, 0.9)"
            font_size = 10
        elif is_index:
            # Индекс стаб.див — синяя сплошная, крупнее
            color, dash, width = "#1976D2", "solid", 2
            label = f"Инд.ст.див {yield_pct:.2f}%"
            bgcolor = "rgba(25, 118, 210, 0.9)"
            font_size = 10
        else:
            # Промежуточные уровни — серые тонкие пунктирные
            color, dash, width = "rgba(158, 158, 158, 0.55)", "dot", 1
            label = f"{yield_pct:.2f}%"
            bgcolor = "rgba(120, 120, 120, 0.75)"
            font_size = 8

        shapes.append(_sh(x_left, price_at_yield, x_right, price_at_yield, color, dash=dash, width=width))
        annots.append(dict(
            xref="x", yref="y", x=x_right, y=price_at_yield,
            text=label,
            showarrow=False, xanchor="right",
            bgcolor=bgcolor, font=dict(color="white", size=font_size)
        ))

    # Текущая цена — зелёная пунктирная (поверх шкалы)
    shapes.append(_sh(x_left, current_price, x_right, current_price, "#4CAF50", dash="dash", width=2))
    current_yield = div_12m / current_price * 100
    annots.append(dict(
        xref="x", yref="y", x=x_right, y=current_price,
        text=f"Цена: {current_yield:.2f}%",
        showarrow=False, xanchor="right",
        bgcolor="rgba(76, 175, 80, 0.9)", font=dict(color="white", size=10)
    ))

    _add_shapes(fig, shapes)
    _add_annots(fig, annots)
