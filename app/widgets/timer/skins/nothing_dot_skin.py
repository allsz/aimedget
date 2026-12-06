"""
NothingDotTimerSkin - Skin de hardware estilo Nothing / Teenage Engineering para o Timer Widget.

- Chassi squircle preto fosco (#141414) com tela superior rebaixada e dígitos em matriz de pontos 5x7.
- Botão circular grande à esquerda: Play / Pause na cor de destaque (vermelho Nothing #D71921 por padrão).
- Tema embutido "Aimedget": chassi no `widget_bg` do app, tela no outro tom (`widget_inset`,
  branca no claro), dígitos e rótulo no texto do app, dois-pontos e LED na cor de destaque do app.
- Grade circular perfurada 7x7 à direita: toda a área dos pontos funciona como botão de Reiniciar;
  ao clicar, o ponto branco superior-esquerdo dá uma volta completa de 360° pulando de ponto em ponto
  ("dot-to-dot hop", 320 ms). No alarme, a grade pulsa radialmente na cor de destaque.
"""

from __future__ import annotations

import math
import time
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

from app.core.config_manager import config_manager
from app.core.frame_clock import FrameTimer
from app.core.typography import get_ui_font
from app.core.widget_animator import animations_enabled
from app.hub.theme import HubTheme, THEME_DARK
from app.ui_components.dot_matrix import GLYPHS, NOTHING_RED
from app.widgets.timer import theme as timer_theme
from app.widgets.timer.skins.arm_flight_paint import paint_arm_flight
from app.widgets.timer.skins.base_skin import BaseTimerSkin
from app.widgets.timer.skins.skin import (
    CORNER_RADIUS,
    DEFAULT_SIZE,
    SHADOW_PAD,
    TimerState,
    _paint_art,
    _paint_select_sweep,
    mode_label,
)
from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
from app.widgets.timer.time_layout import COLON_KEYS, SLOT_KEYS, layout_slots, morph_target, slot_texts, slot_visibility

ORBIT_DURATION_S = 0.320   # duração do pulo 360° ponto-a-ponto ao reiniciar

# Grade circular 7x7 em coordenadas normalizadas (-3..+3) dentro do diâmetro da grade
_HOME_ANGLE = -3.0 * math.pi / 4.0   # canto superior esquerdo (referência)
_GRILLE_CELLS: list[tuple[int, int, float, float, float, float]] = []
for _r in range(7):
    for _c in range(7):
        _dx = (_c - 3) / 3.35
        _dy = (_r - 3) / 3.35
        _dist = math.hypot(_dx, _dy)
        if _dist <= 0.99:
            _ang = math.atan2(_dy, _dx)
            _GRILLE_CELLS.append((_r, _c, _dx, _dy, _dist, _ang))

_PERIMETER_CELLS = sorted(
    [
        (cell, (_HOME_ANGLE - cell[5]) % (2.0 * math.pi))
        for cell in _GRILLE_CELLS
        if cell[4] >= 0.70
    ],
    key=lambda item: item[1],
)
_PERIMETER_ONLY = [item[0] for item in _PERIMETER_CELLS]
_HOME_CELL = _PERIMETER_ONLY[0]


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _mix(a: QColor, b: QColor, amount: float) -> QColor:
    """`a` com `amount` (0..1) de `b`, opaco."""
    return QColor(round(a.red() + (b.red() - a.red()) * amount),
                  round(a.green() + (b.green() - a.green()) * amount),
                  round(a.blue() + (b.blue() - a.blue()) * amount))


def _alpha(color, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


def _resolve_nothing_colors(theme: HubTheme, art: Optional[timer_theme.TimerTheme]) -> dict[str, QColor]:
    """
    Resolve a paleta da skin Nothing Dot:
    - Tema padrão (sem cores customizadas e não é o tema Aimedget): vermelho Nothing (#D71921) + tinta branca.
    - Tema embutido "Aimedget" (is_app_accent=True): chassi no `widget_bg` do app, tela no `widget_inset`,
      dígitos, grade e ponto de reiniciar no texto do app, destaque do app ao vivo (`accent`, `ink`).
    - Tema .aimskin / theme.json do usuário: respeita `card_bg`, `border`, `accent`, `on_accent`, `text`, `muted_text`.
    """
    custom_fields = {field for field, _col in art.colors} if art is not None else set()
    use_app = bool(art is not None and art.is_app_accent)

    if use_app:
        card_bg = QColor(theme.widget_bg)
    else:
        card_bg = QColor(theme.panel) if "panel" in custom_fields else QColor("#141414")
    border = QColor(theme.line) if (use_app or "line" in custom_fields) else QColor(255, 255, 255, 22)
    digit_on = QColor(theme.text) if (use_app or "text" in custom_fields) else QColor("#F5F5F7")
    muted = QColor(theme.mute) if (use_app or "mute" in custom_fields) else QColor(255, 255, 255, 110)

    if use_app or "accent" in custom_fields:
        accent = QColor(theme.accent)
        on_accent = QColor(theme.ink) if (use_app or "ink" in custom_fields) else (
            QColor("#1A1305") if accent.lightnessF() > 0.62 else QColor("#FFFFFF")
        )
    else:
        accent = QColor(NOTHING_RED)
        on_accent = QColor("#FFFFFF")

    # Peças pintadas sobre o chassi: no "Aimedget" seguem o texto do app (num chassi claro, o branco sumiria)
    if use_app:
        fg = QColor(theme.text)
        grille_dot = _mix(card_bg, fg, 0.12)
        grille_dot_hover = _mix(card_bg, fg, 0.20)
        home_dot = QColor(fg)
    else:
        fg = QColor("#FFFFFF")
        grille_dot, grille_dot_hover, home_dot = QColor("#2E2E31"), QColor("#3E3E44"), QColor("#F2F2F4")

    # Tela rebaixada: visor escuro no Nothing; no "Aimedget", o outro tom do app (widget_inset)
    if use_app:
        screen_top = screen_bottom = QColor(theme.widget_inset)
        screen_border = QColor(theme.line)
        dot_off = _alpha(theme.text, 16)
        colon_dim = _alpha(theme.accent, 70)
        led_idle = _alpha(theme.accent, 80)
    else:
        screen_top, screen_bottom = QColor("#272729"), QColor("#222224")
        screen_border = QColor(255, 255, 255, 14)
        dot_off = QColor(255, 255, 255, 13)
        colon_dim = QColor(255, 255, 255, 32)
        led_idle = QColor(255, 255, 255, 48)

    return {
        "screen_top": screen_top,
        "screen_bottom": screen_bottom,
        "screen_border": screen_border,
        "dot_off": dot_off,
        "colon_dim": colon_dim,
        "led_idle": led_idle,
        "chassis_fg": fg,
        "grille_dot": grille_dot,
        "grille_dot_hover": grille_dot_hover,
        "home_dot": home_dot,
        "card_bg": card_bg,
        "border": border,
        "digit_on": digit_on,
        "muted": muted,
        "accent": accent,
        "on_accent": on_accent,
    }


def _card_layout(card: QRectF) -> tuple[QRectF, QRectF, QRectF]:
    """Calcula (screen_rect, play_rect, grille_rect) proporcionais ao cartão quadrado."""
    pad = card.width() * 0.068
    inner_w = card.width() - 2.0 * pad
    screen_h = card.height() * 0.415
    screen = QRectF(card.left() + pad, card.top() + pad, inner_w, screen_h)

    deck_top = screen.bottom() + card.height() * 0.055
    deck_h = card.bottom() - pad - deck_top
    btn_d = min(deck_h * 0.94, inner_w * 0.445)
    cy = deck_top + deck_h * 0.5
    play_cx = card.left() + pad + inner_w * 0.245
    grille_cx = card.right() - pad - inner_w * 0.245

    play_rect = QRectF(play_cx - btn_d * 0.5, cy - btn_d * 0.5, btn_d, btn_d)
    grille_rect = QRectF(grille_cx - btn_d * 0.5, cy - btn_d * 0.5, btn_d, btn_d)
    return screen, play_rect, grille_rect


CHAR_GAP = 1.1   # vão entre caracteres, em passos de ponto
DIGIT_COLS = 5   # largura de um dígito 5x7 (GLYPHS)
COLON_COLS = 3   # largura do ':' (GLYPHS)


def digit_layout(screen: QRectF, state: TimerState):
    """
    Campos do tempo na tela de pontos, pelo MESMO formato da skin Padrão (`time_layout`): HH:MM:SS no Temporizador e
    no Alarme (o tempo que falta quando armado, o horário quando parado), MM:SS:cc no Cronômetro abaixo de 1 h, e a
    troca entre os dois animada pelo `time_morph`. Cada caractere ocupa uma célula (glifo + vão), então os
    centésimos não fazem o texto balançar. Devolve (retângulos, textos, visibilidade, passo dos pontos).
    """
    morph = state.time_morph if state.time_morph is not None else morph_target(state.mode, state.current_seconds)
    texts = slot_texts(state.mode, state.current_seconds)
    vis = slot_visibility(morph)
    digit_cell = DIGIT_COLS + CHAR_GAP
    colon_cell = COLON_COLS + CHAR_GAP
    full = 6 * digit_cell + 2 * colon_cell   # os dois formatos têm 6 dígitos e 2 dois-pontos à mostra
    step = min(screen.width() * 0.86 / full, screen.height() * 0.52 / 7.0)
    top = screen.top() + screen.height() * 0.34 + (screen.height() * 0.52 - 7.0 * step) * 0.5
    rects = layout_slots(screen.center().x(), top, 7.0 * step, lambda text: len(text) * digit_cell * step,
                         colon_cell * step, texts, vis)
    return rects, texts, vis, step


def _label_font(scale: float) -> QFont:
    return get_ui_font(max(6, int(round(7.2 * scale))), QFont.Weight.DemiBold)


def _label_rect(screen: QRectF, scale: float, dy: float = 0.0) -> QRectF:
    return QRectF(screen.left() + screen.width() * 0.075, screen.top() + screen.height() * 0.11 + dy * scale,
                  screen.width() * 0.72, 12.0 * scale)


def _paint_label(p: QPainter, screen: QRectF, scale: float, colors: dict[str, QColor], text: str, dy: float = 0.0,
                 op: float = 1.0):
    """Rótulo do modo no canto da tela; `dy` (px do tamanho padrão) e `op` vêm das trocas animadas."""
    p.save()
    p.setFont(_label_font(scale))
    p.setPen(colors["muted"])
    p.setOpacity(p.opacity() * op)
    p.drawText(_label_rect(screen, scale, dy), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
    p.restore()


def _label_box(screen: QRectF, scale: float, text: str) -> QRectF:
    """Caixa da maiúscula do rótulo (para o voo do horário)."""
    fm = QFontMetricsF(_label_font(scale))
    r = _label_rect(screen, scale)
    baseline = r.center().y() + (fm.ascent() - fm.descent()) / 2.0
    return QRectF(r.left(), baseline - fm.capHeight(), fm.horizontalAdvance(text), fm.capHeight())


def _digits_box(screen: QRectF, state: TimerState) -> QRectF:
    """HH:MM na matriz de pontos (as 7 linhas acesas), de onde o horário voa."""
    rects, _texts, _vis, step = digit_layout(screen, state)
    h, m = rects["hours"], rects["minutes"]
    return QRectF(h.left(), h.top(), m.right() - h.left(), 7.0 * step)


def _paint_screen_digits(
    p: QPainter,
    screen: QRectF,
    state: TimerState,
    theme: HubTheme,
    colors: dict[str, QColor],
    blink_off: bool,
    alarm_pulse: bool,
    scale: float = 1.0,
    slot_fx=None,
    grid_only: bool = False,
):
    """`slot_fx(campo) -> (dy, opacidade)` move/apaga um campo inteiro (o voo do Alarme); os pontos apagados de um
    campo movido somem junto, para não ficarem dois fundos de pontos durante o voo. `grid_only`: só os pontos apagados de
    todas as células (o fundo parado por baixo do voo)."""
    rects, texts, vis, step = digit_layout(screen, state)
    dot_r = step * 0.37
    dot_off = colors["dot_off"]
    colon_dim = colors["colon_dim"]
    hovered = (state.hovered_time_segment if state.is_smart_hover_enabled and not state.is_running
               and state.mode != "stopwatch" else None)

    for key in SLOT_KEYS:
        seg_vis = vis[key]
        if seg_vis <= 0.004:
            continue   # campo recolhido (horas ou centésimos fora do formato de agora)
        r = rects[key]
        slot_dy, slot_op = slot_fx(key) if slot_fx is not None else (0.0, 1.0)
        if slot_op <= 0.003:
            continue
        p.save()
        if slot_fx is not None:
            p.translate(0.0, slot_dy * scale)
            p.setOpacity(p.opacity() * slot_op)
        if seg_vis < 0.999:   # entrando/saindo: aparece junto com a largura, sem vazar para o vizinho
            p.setClipRect(r.adjusted(0.0, -r.height(), 0.0, r.height()))
            p.setOpacity(p.opacity() * seg_vis)
        p.setPen(Qt.PenStyle.NoPen)
        x = r.left() + CHAR_GAP * step * 0.5
        for i, ch in enumerate(texts[key]):
            bmp = GLYPHS.get(ch, GLYPHS["0"])
            # troca de modo: o número sobe e aparece (pop-in do Clima); os pontos apagados ficam no lugar
            dy, op = (state.digit_fx(key, i) if state.digit_fx is not None and key not in COLON_KEYS
                      else (0.0, 1.0))
            dy *= scale
            for row_i, row_bits in enumerate(bmp):
                for col_i, bit in enumerate(row_bits):
                    cx = x + col_i * step + step * 0.5
                    cy = r.top() + row_i * step + step * 0.5
                    if grid_only:
                        if ch != ":":
                            p.setBrush(dot_off)
                            p.drawEllipse(QPointF(cx, cy), dot_r * 0.82, dot_r * 0.82)
                    elif bit == "1":
                        if ch == ":" and blink_off:
                            col = colon_dim
                        elif ch == ":" or alarm_pulse or key == hovered:
                            col = colors["accent"]
                        else:
                            col = colors["digit_on"]
                        if op < 0.999:
                            col = QColor(col)
                            col.setAlphaF(col.alphaF() * op)
                        p.setBrush(col)
                        p.drawEllipse(QPointF(cx, cy + dy), dot_r, dot_r)
                    elif ch != ":" and slot_fx is None:
                        p.setBrush(dot_off)
                        p.drawEllipse(QPointF(cx, cy), dot_r * 0.82, dot_r * 0.82)
            x += (len(bmp[0]) + CHAR_GAP) * step
        if not grid_only and state.select_segment == key and 0.0 < state.select_progress < 1.0:   # volta de luz
            pad = step * 0.9
            _paint_select_sweep(p, r.adjusted(-pad * 0.4, -pad, pad * 0.4, pad), step * 1.6, step / 2.6, state,
                                theme)
        p.restore()


def paint_nothing_dot_timer(
    p: QPainter,
    rect: QRectF,
    state: TimerState,
    theme: HubTheme,
    art: Optional[timer_theme.TimerTheme] = None,
    orbit_progress: float = -1.0,
    alarm_phase: float = 0.0,
    close_hovered: bool = False,
    grip_alpha: int = 0,
    blink_off: bool = False,
    grip_ink=None,
):
    """
    Renderiza a skin Nothing Dot do Timer em `rect` (compartilhada entre o widget vivo e as miniaturas do Hub).
    `grip_ink`: a `GripInk` do widget vivo (cor da alça pelo fundo); sem ela (miniatura) a alça não aparece.
    Lê o mesmo `TimerState` da skin Padrão: hover/clique dos botões (`hovered_btn`/`pressed_btn`, com "reset" sendo
    a grade), segmento sob o mouse, número clicado e Play apagado. Só o desenho muda.
    """
    grille_hovered = state.hovered_btn == "reset"
    play_hovered = state.hovered_btn == "play_pause"
    play_pressed = state.pressed_btn == "play_pause" and state.is_play_enabled
    close_opacity = state.close_opacity
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    pad = SHADOW_PAD
    card = QRectF(rect.x() + pad, rect.y() + pad, rect.width() - 2.0 * pad, rect.height() - 2.0 * pad)
    scale = max(0.75, min(card.width(), card.height()) / (DEFAULT_SIZE - 2.0 * pad))
    radius = min(CORNER_RADIUS * 1.15 * scale, card.width() * 0.21)
    colors = _resolve_nothing_colors(theme, art)

    # 1. Sombra suave externa
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, 72))
    p.drawRoundedRect(card.adjusted(0.0, 2.5 * scale, 0.0, 4.0 * scale), radius, radius)

    # 2. Chassi squircle preto fosco
    p.setBrush(colors["card_bg"])
    p.drawRoundedRect(card, radius, radius)

    # 2b. Fundo / figurinhas abaixo do tema do usuário (se houver)
    if art is not None and (art.background is not None or art.stickers):
        _paint_art(p, card, scale, art, above=False)

    # Borda sutil do chassi
    border_pen = QPen(colors["accent"] if state.is_alarm_pulsing else colors["border"],
                      1.8 if state.is_alarm_pulsing else 1.0)
    p.setPen(border_pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)

    screen, play_rect, grille_rect = _card_layout(card)

    # 3. Tela superior rebaixada (bezel escuro)
    scr_r = max(8.0, screen.height() * 0.20)
    scr_grad = QLinearGradient(screen.topLeft(), screen.bottomLeft())
    scr_grad.setColorAt(0.0, colors["screen_top"])
    scr_grad.setColorAt(1.0, colors["screen_bottom"])
    p.setPen(QPen(colors["screen_border"], 1.0))
    p.setBrush(scr_grad)
    p.drawRoundedRect(screen, scr_r, scr_r)

    # Cabeçalho dentro da tela: rótulo do modo + LED de status
    top_pad_x = screen.width() * 0.075
    top_pad_y = screen.height() * 0.11
    alarm_pulse = state.is_alarm_pulsing and (int(alarm_phase * 2.5) % 2 == 0)
    if state.arm_fx is None:
        # troca de modo: o rótulo velho sai para cima, o novo entra de baixo
        label, label_dy, label_op = state.label_fx if state.label_fx is not None else (mode_label(state), 0.0, 1.0)
        _paint_label(p, screen, scale, colors, label, label_dy, label_op)

    led_r = max(1.8, 2.2 * scale)
    led_c = QPointF(screen.right() - top_pad_x - led_r, screen.top() + top_pad_y + 5.5 * scale)
    p.setPen(Qt.PenStyle.NoPen)
    if state.is_running:
        glow = QColor(colors["accent"])
        glow.setAlpha(95)
        p.setBrush(glow)
        p.drawEllipse(led_c, led_r * 2.1, led_r * 2.1)
        p.setBrush(colors["accent"])
    else:
        p.setBrush(colors["led_idle"])
    p.drawEllipse(led_c, led_r, led_r)

    # Dígitos em matriz de pontos 5x7
    if state.arm_fx is not None:   # armando/desarmando o Alarme: o horário voa entre os números e o rótulo
        # o fundo de pontos apagados fica parado por baixo (HH:MM:SS nos dois lados, as mesmas células)
        _paint_screen_digits(p, screen, state, theme, colors, False, False, scale, grid_only=True)
        paint_arm_flight(
            p, state, state.arm_fx,
            paint_label=lambda q, text, dy, op: _paint_label(q, screen, scale, colors, text, dy, op),
            paint_digits=lambda q, st, slot_fx: _paint_screen_digits(
                q, screen, st, theme, colors, False, alarm_pulse, scale, slot_fx=slot_fx),
            label_box=lambda text: _label_box(screen, scale, text),
            digits_box=lambda st: _digits_box(screen, st),
        )
    else:
        _paint_screen_digits(p, screen, state, theme, colors, state.is_running and blink_off, alarm_pulse, scale)

    # 4. Botão grande Play / Pause à esquerda (cor de destaque)
    p.save()
    pc = play_rect.center()
    p.translate(pc)
    if play_pressed:
        p.scale(0.93, 0.93)
    btn_r = play_rect.width() * 0.5
    btn_col = QColor(colors["accent"])
    if play_hovered and state.is_play_enabled:
        btn_col = btn_col.lighter(108)
    if not state.is_play_enabled:
        btn_col.setAlphaF(0.32)   # apagado, como na Padrão: com menos de 10 s não há o que contar
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(btn_col)
    p.drawEllipse(QPointF(0.0, 0.0), btn_r, btn_r)

    # Realce sutil de hardware no aro superior do botão
    p.setPen(QPen(QColor(255, 255, 255, 45), max(1.0, 1.1 * scale)))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(0.0, 0.0), btn_r - 0.8, btn_r - 0.8)

    # Ícone Play / Pause centralizado (0.32x radius ~ 9px em escala 100%)
    p.setPen(Qt.PenStyle.NoPen)
    icon = QColor(colors["on_accent"])
    if not state.is_play_enabled:
        icon.setAlphaF(0.6)
    p.setBrush(icon)
    if state.is_running:
        bh = btn_r * 0.32
        bw = bh * 0.32
        gap = bh * 0.24
        rr = bw * 0.42
        p.drawRoundedRect(QRectF(-gap - bw, -bh * 0.5, bw, bh), rr, rr)
        p.drawRoundedRect(QRectF(gap, -bh * 0.5, bw, bh), rr, rr)
    else:
        tri_h = btn_r * 0.32
        tri_w = tri_h * 0.86
        ox = tri_h * 0.11
        path = QPainterPath()
        path.moveTo(-tri_w * 0.48 + ox, -tri_h * 0.5)
        path.lineTo(tri_w * 0.56 + ox, 0.0)
        path.lineTo(-tri_w * 0.48 + ox, tri_h * 0.5)
        path.closeSubpath()
        p.drawPath(path)
    p.restore()

    # 5. Grade circular 7x7 de alto-falante à direita + ponto branco de Reiniciar (pulo 360° ponto-a-ponto)
    gc = grille_rect.center()
    gr = grille_rect.width() * 0.5
    orbiting = 0.0 <= orbit_progress < 1.0
    base_dot_r = max(1.3, gr * 0.062)
    white_dot_r = max(2.8, gr * (0.148 if grille_hovered else 0.134))

    p.setPen(Qt.PenStyle.NoPen)
    for cell in _GRILLE_CELLS:
        r_i, c_i, dx, dy, dist_n, _ang = cell
        is_home = (r_i == _HOME_CELL[0] and c_i == _HOME_CELL[1])
        if is_home and not orbiting and not state.is_alarm_pulsing:
            continue
        px = gc.x() + dx * gr
        py = gc.y() + dy * gr
        if state.is_alarm_pulsing:
            wave = 0.5 + 0.5 * math.sin(alarm_phase * 8.0 - dist_n * 5.8)
            col = QColor(colors["accent"])
            col.setAlphaF(0.22 + wave * 0.74)
            p.setBrush(col)
            p.drawEllipse(QPointF(px, py), base_dot_r * (0.88 + wave * 0.48), base_dot_r * (0.88 + wave * 0.48))
        else:
            p.setBrush(colors["grille_dot_hover" if grille_hovered else "grille_dot"])
            p.drawEllipse(QPointF(px, py), base_dot_r, base_dot_r)

    # Ponto branco (parado no canto superior esquerdo ou pulando de ponto em ponto ao redor do perímetro)
    if orbiting:
        n_perim = len(_PERIMETER_ONLY)
        hop_idx = int(_ease_out_cubic(orbit_progress) * n_perim) % n_perim
        target_cell = _PERIMETER_ONLY[hop_idx]
        wx = gc.x() + target_cell[2] * gr
        wy = gc.y() + target_cell[3] * gr
        p.setBrush(colors["chassis_fg"])
        p.drawEllipse(QPointF(wx, wy), white_dot_r * 1.06, white_dot_r * 1.06)
    elif not state.is_alarm_pulsing:
        wx = gc.x() + _HOME_CELL[2] * gr
        wy = gc.y() + _HOME_CELL[3] * gr
        p.setBrush(colors["home_dot"])
        p.drawEllipse(QPointF(wx, wy), white_dot_r, white_dot_r)

    # 6. Figurinhas acima (se o tema tiver)
    if art is not None and art.stickers:
        _paint_art(p, card, scale, art, above=True)

    # 7. Botão fechar (aparece no hover no canto superior esquerdo do cartão)
    if close_opacity > 0.02:
        csz = 19.0 * scale
        cpad = 8.0 * scale
        close_r = QRectF(card.left() + cpad, card.top() + cpad, csz, csz)
        p.setPen(Qt.PenStyle.NoPen)
        fg = colors["chassis_fg"]
        p.setBrush(QColor(fg.red(), fg.green(), fg.blue(), int(close_opacity * (58 if close_hovered else 30))))
        p.drawEllipse(close_r)
        cc = close_r.center()
        arm = csz * 0.21
        p.setPen(QPen(QColor(fg.red(), fg.green(), fg.blue(), int(close_opacity * 225)), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(cc.x() - arm, cc.y() - arm), QPointF(cc.x() + arm, cc.y() + arm))
        p.drawLine(QPointF(cc.x() + arm, cc.y() - arm), QPointF(cc.x() - arm, cc.y() + arm))

    # 8. Indicador de redimensionamento no canto inferior direito (3 pontos), quando e como na Padrão
    if grip_alpha > 0 and grip_ink is not None:
        from app.ui_components.resize_grip import paint_resize_grip
        paint_resize_grip(
            p, grip_ink, card.right() - 8.0 * scale, card.bottom() - 8.0 * scale,
            alpha=grip_alpha, scale=scale, radius=1.2, spacing=3.6,
        )

    p.restore()


class NothingDotTimerSkin(WindowsTimerSkin):
    """
    Janela da skin Nothing Dot: o MESMO comportamento da skin Padrão (herda dela: formato do tempo por modo, Alarme
    mostrando o que falta, Cronômetro com centésimos, Play apagado abaixo de 10 s, digitar/rolar/Tab nos números,
    volta de luz no clique, fechar e redimensionar). Aqui só mudam o desenho e onde ficam as coisas: a tela de
    pontos, o botão grande e a grade (que é o Reiniciar).
    """

    SHADOW_PAD = SHADOW_PAD

    def __init__(self, width: int = BaseTimerSkin.DEFAULT_SIZE, height: int = BaseTimerSkin.DEFAULT_SIZE):
        # Antes do super(): a Padrão já define `is_alarm_pulsing` no __init__ dela (passa pelo setter daqui)
        self._alarm_pulsing = False
        self._orbit_t0: float = -1e9
        self._alarm_t0: float = time.perf_counter()
        self._anim_clock = None
        super().__init__(width=width, height=height)
        # Nothing Dot usa exclusivamente seu próprio loader (Nothing Red ou destaque Aimedget),
        # sem herdar temas exclusivos/figurinhas da skin Windows Timer.
        self.skin_theme = timer_theme.nothing_loader.load()
        self.theme = self.skin_theme.apply_to(self._hub_theme)
        self.set_square_side(max(self.MIN_WIDTH, width))

        self._anim_clock = FrameTimer(self)
        self._anim_clock.setInterval(16)
        self._anim_clock.timeout.connect(self._on_anim_frame)

    def _theme_loader(self):
        return timer_theme.nothing_loader

    def reload_skin_theme(self):
        """Relê apenas o tema da skin Nothing Dot (Nothing Red ou destaque Aimedget)."""
        theme = timer_theme.nothing_loader.load()
        if theme is self.skin_theme:
            return
        self.skin_theme = theme
        self.theme = theme.apply_to(self._hub_theme)
        self.update()

    @property
    def is_alarm_pulsing(self) -> bool:
        return self._alarm_pulsing

    @is_alarm_pulsing.setter
    def is_alarm_pulsing(self, value: bool):
        val = bool(value)
        if val and not self._alarm_pulsing:
            self._alarm_t0 = time.perf_counter()
            self._ensure_anim_clock()
        self._alarm_pulsing = val
        self.update()

    # --- Geometria (o resto da interação vem da Padrão) ---

    def get_scale(self) -> float:
        card = self.get_card_rect()
        return max(0.75, min(card.width(), card.height()) / (self.DEFAULT_SIZE - 2.0 * self.SHADOW_PAD))

    def get_close_btn_rect(self) -> QRectF:
        card = self.get_card_rect()
        scale = self.get_scale()
        return QRectF(card.left() + 8.0 * scale, card.top() + 8.0 * scale, 19.0 * scale, 19.0 * scale)

    def get_buttons_geometry(self) -> tuple[QRectF, QRectF]:
        """(Play, Reiniciar): o botão grande e a grade de pontos inteira."""
        _screen, play_rect, grille_rect = _card_layout(self.get_card_rect())
        return play_rect, grille_rect

    def _screen_state(self) -> TimerState:
        return TimerState(current_seconds=self.current_seconds, mode=self.mode, time_morph=self.time_morph)

    def get_time_segment_at(self, pos: QPointF) -> str | None:
        if self.mode == "stopwatch":
            return None   # o Cronômetro não tem número para editar
        screen, _play, _grille = _card_layout(self.get_card_rect())
        if not screen.contains(pos):
            return None
        rects, _texts, _vis, step = digit_layout(screen, self._screen_state())
        px = pos.x()
        c1, c2 = rects["colon1"].center().x(), rects["colon2"].center().x()
        if rects["hours"].left() - 2 * step <= px <= c1:
            return "hours"
        if c1 < px <= c2:
            return "minutes"
        if c2 < px <= rects["seconds"].right() + 2 * step:
            return "seconds"
        return None

    # --- Animações próprias (pulo do ponto ao reiniciar, pulso do alarme, piscar dos dois-pontos) ---

    def _start_reset_orbit(self):
        if animations_enabled():
            self._orbit_t0 = time.perf_counter()
            self._ensure_anim_clock()
        self.update()

    def _ensure_anim_clock(self):
        if self._anim_clock is not None and not self._anim_clock.isActive():
            self._anim_clock.start()

    def _orbit_progress(self, now: float) -> float:
        elapsed = now - self._orbit_t0
        if 0.0 <= elapsed < ORBIT_DURATION_S:
            return elapsed / ORBIT_DURATION_S
        return -1.0

    def _on_anim_frame(self):
        now = time.perf_counter()
        orbit_active = 0.0 <= (now - self._orbit_t0) < ORBIT_DURATION_S
        if not orbit_active and not self.is_alarm_pulsing:
            self._anim_clock.stop()
        self.update()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if self.pressed_btn == "reset":   # o ponto dá a volta já no clique; o Reiniciar vale ao soltar, como na Padrão
            self._start_reset_orbit()

    # --- Pintura ---

    def paintEvent(self, event):
        p = QPainter(self)
        now = time.perf_counter()
        digit_fx, label_fx = self.mode_change_fx()
        state = TimerState(
            current_seconds=self.current_seconds,
            target_duration=self.target_duration,
            mode=self.mode,
            is_running=self.is_running,
            is_alarm_pulsing=self.is_alarm_pulsing,
            pressed_btn=self.pressed_btn,
            hovered_btn=self.hovered_btn,
            hovered_time_segment=self.hovered_time_segment,
            close_opacity=self._close_opacity,
            is_hovered=self._hovered,
            is_smart_hover_enabled=config_manager.is_timer_smart_hover_enabled(),
            is_play_enabled=self.is_play_enabled(),
            select_segment=self._sweep_segment,
            select_progress=self._sweep_progress,
            select_color=self.skin_theme.select_border,
            alarm_time=self.alarm_time,
            alarm_finished=self.alarm_finished,
            time_morph=self.time_morph,
            digit_fx=digit_fx,
            label_fx=label_fx,
            arm_fx=self.arm_change_fx(),
        )
        m = float(self.art_margin)
        rect = QRectF(m, m, self.width() - 2.0 * m, self.height() - 2.0 * m)
        grip = 0
        if self._hovered or self._is_resizing:   # a mesma regra da Padrão
            grip = 240 if self.hovered_btn == "resize_grip" else 160
        paint_nothing_dot_timer(
            p,
            rect,
            state,
            self.theme,
            art=self.skin_theme,
            orbit_progress=self._orbit_progress(now),
            alarm_phase=max(0.0, now - self._alarm_t0),
            close_hovered=self._close_hovered,
            grip_alpha=grip,
            blink_off=(int(now * 2.0) % 2) == 1,
            grip_ink=self._grip_ink,
        )
        p.end()
