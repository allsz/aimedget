"""
Skin Mínima do Clima (protótipo `mockups/minimal-skins.html`): só a temperatura grande no centro, na cor do app.

No hover (`CardState.hover`):
- o ícone da condição aparece no canto de cima à direita (26 px), subindo 5 px ("01 Sobe e aparece", 280 ms);
- número + ° deslizam meia largura da letra para a esquerda e a letra C/F aparece na linha de base, de modo que os
  três fiquem centrados juntos (378 ms, cubic-bezier(.45,.05,.25,1));
- a cidade aparece no canto de cima à esquerda, descendo 4 px.

Formato livre: o desenho tem largura e altura próprias (`shape`); o número cresce e encolhe com o cartão (280 x 252
= 96 px). O fundo é `theme.widget_bg` (regra de cor dos widgets).
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from app.core.i18n import t
from app.core.typography import set_text_opacity
from app.ui_components.minimal_type import min_font
from app.widgets.weather import motion as mo
from app.widgets.weather.card_state import EASE_RISE, EASE_SHIFT, CardState
from app.widgets.weather.minimal_icons import kind_for, paint_minimal_icon

DEFAULT_SHAPE = (280.0, 252.0)
RADIUS = 27.0
TEMP_PX = 96.0               # 280 x 252
TEMP_LIFT = 3.0              # o bloco do número fica 3 px acima do centro (margin-top -6 do protótipo)
UNIT_PX = 24.0
UNIT_GAP = 2.0
UNIT_FROM_X = -6.0
UNIT_ALPHA = 0.72
UNIT_BOTTOM_EM = 0.17        # a letra fica .17em acima do pé do número
CITY_X, CITY_TOP, CITY_PX, CITY_LINE = 22.0, 23.0, 12.5, 17.5
CITY_FROM_Y = -4.0
ICON_SIZE, ICON_TOP, ICON_RIGHT = 26.0, 18.0, 20.0
ICON_RISE = 5.0
ICON_SWAP_SCALE = 0.88


def temp_fit(w: float, h: float) -> float:
    return max(0.5, min(2.0, min(w / DEFAULT_SHAPE[0], h / DEFAULT_SHAPE[1])))


def hover_values(state: CardState, now: float) -> tuple[float, float]:
    """(ícone/cidade, deslize/letra), lineares 0..1."""
    if state.preview_hover:
        return 1.0, 1.0
    return state.hover.icon.value(now), state.hover.shift.value(now)


def _muted(theme_text: QColor, dark: bool) -> QColor:
    c = QColor(theme_text)
    c.setAlphaF(0.68 if dark else 0.56)
    return c


def paint_minimal_card(p: QPainter, rect: QRectF, shape: tuple[float, float], state: CardState, now: float,
                       theme):
    w, h = float(shape[0]), float(shape[1])
    s = rect.width() / w if w > 0 else 1.0
    bg = QColor(theme.widget_bg)
    ink = QColor(theme.text)
    dark = bool(theme.is_dark)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.translate(rect.topLeft())
    p.scale(s, s)
    card = QPainterPath()
    card.addRoundedRect(QRectF(0.0, 0.0, w, h), RADIUS, RADIUS)
    p.fillPath(card, bg)
    p.setClipPath(card)

    pi, ps = hover_values(state, now)
    _paint_temperature(p, state, now, w, h, ink, ps)
    _paint_city(p, state, now, ink, dark, pi, w)
    if pi > 0.0:
        _paint_icon(p, state, now, w, ink, pi)

    p.setClipping(False)
    if bg.lightnessF() < 0.06:   # fundo preto (OLED): o anel separa o cartão da tela
        ring = QColor(ink)
        ring.setAlphaF(0.20)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(ring, 1.0 / s))
        inset = 0.5 / s
        p.drawRoundedRect(QRectF(inset, inset, w - 2 * inset, h - 2 * inset), RADIUS, RADIUS)
    p.restore()


def _paint_temperature(p: QPainter, state: CardState, now: float, w: float, h: float, ink: QColor, ps: float):
    big = min_font(TEMP_PX, 500, display=True, spacing_em=-0.02)
    deg_font = min_font(TEMP_PX, 500, display=True)
    unit_font = min_font(UNIT_PX, 500)
    message = bool(state.message)
    num = "—" if message else state.temp.text
    num_w = big.width(num)
    deg_w = 0.0 if message else deg_font.width("°")
    unit_text, unit_dy, unit_a = state.unit_text.state(now)
    uw = unit_font.width(unit_text or "C") + UNIT_GAP
    shift = -uw / 2.0 * EASE_SHIFT(ps) if not message else 0.0

    fit = temp_fit(w, h)
    p.save()
    p.translate(w / 2.0, h / 2.0 - TEMP_LIFT * fit)
    p.scale(fit, fit)
    left = -(num_w + deg_w) / 2.0 + shift
    baseline = (big.ascent - big.descent) / 2.0
    p.setPen(ink)
    if message:
        set_text_opacity(p, 1.0)
        big.draw(p, num, left, baseline)
    else:
        x = left
        for i, ch in enumerate(num):
            dy, a = state.temp.char_state(i, now) if i < len(state.temp.starts) else (0.0, 1.0)
            set_text_opacity(p, a)
            big.draw(p, ch, x, baseline + dy)
            x += big.width(num[:i + 1]) - big.width(num[:i])
        set_text_opacity(p, 1.0)
        deg_font.draw(p, "°", left + num_w, baseline)
        # Letra C/F: aparece no hover, encostada à direita do °, na linha de base do número
        a = UNIT_ALPHA * mo.EASE_OUT(ps) * unit_a
        if a > 0.003 and unit_text:
            box_bottom = TEMP_PX / 2.0
            ub = box_bottom - UNIT_BOTTOM_EM * UNIT_PX - ((UNIT_PX - (unit_font.ascent + unit_font.descent)) / 2.0
                                                          + unit_font.descent)
            ux = left + num_w + deg_w + UNIT_GAP + UNIT_FROM_X * (1.0 - EASE_SHIFT(ps))
            set_text_opacity(p, a)
            unit_font.draw(p, unit_text, ux, ub + unit_dy)
    p.setOpacity(1.0)
    p.restore()


def _paint_city(p: QPainter, state: CardState, now: float, ink: QColor, dark: bool, pi: float, w: float):
    if pi <= 0.0:
        return
    f = min_font(CITY_PX, 600)
    text, dy, a = state.place_text.state(now)
    if state.message and not text:
        text = t(state.message)
    if not text:
        return
    room = w - CITY_X - ICON_RIGHT - ICON_SIZE - 10.0
    if f.width(text) > room:
        while text and f.width(text + "…") > room:
            text = text[:-1]
        text = text.rstrip() + "…"
    color = _muted(ink, dark)
    p.setPen(color)
    set_text_opacity(p, mo.EASE_IN_OUT(pi) * a)
    y = f.baseline_in_box(CITY_TOP, CITY_LINE) + CITY_FROM_Y * (1.0 - EASE_RISE(pi)) + dy
    f.draw(p, text, CITY_X, y)
    p.setOpacity(1.0)


def _paint_icon(p: QPainter, state: CardState, now: float, w: float, ink: QColor, pi: float):
    box = QRectF(w - ICON_RIGHT - ICON_SIZE, ICON_TOP + ICON_RISE * (1.0 - EASE_RISE(pi)), ICON_SIZE, ICON_SIZE)
    alpha = mo.EASE_OUT(pi)
    animated = state.animated and not state.preview_hover
    if state.message:
        paint_minimal_icon(p, "cloud", box, ink, now, animated, alpha * 0.85)
        return
    swap = state.icon
    if swap.busy(now) and swap.previous is not None:
        e = mo.EASE_IN_OUT(swap.progress(now))
        _scaled_icon(p, kind_for(swap.previous), box, ink, now, animated, alpha * (1.0 - e), 1.0 - (1.0 - ICON_SWAP_SCALE) * e)
        _scaled_icon(p, kind_for(swap.current), box, ink, now, animated, alpha * e, ICON_SWAP_SCALE + (1.0 - ICON_SWAP_SCALE) * e)
    else:
        paint_minimal_icon(p, kind_for(swap.current), box, ink, now, animated, alpha)


def _scaled_icon(p, kind, box: QRectF, ink, now, animated, alpha, scale):
    c = box.center()
    r = QRectF(c.x() - box.width() * scale / 2.0, c.y() - box.height() * scale / 2.0,
               box.width() * scale, box.height() * scale)
    paint_minimal_icon(p, kind, r, ink, now, animated, alpha)
