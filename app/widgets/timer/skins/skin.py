"""
Pure painting and state for WindowsTimerSkin.
Zero timers, zero QWidget overhead, 100% pure QPainter rendering.
Shared by live WindowsTimerSkin and Hub preview cards.
"""

from dataclasses import dataclass
import math
from PySide6.QtCore import QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPen,
)

from app.core.i18n import t
from app.core.theme_art import paint_background, paint_stickers
from app.core.typography import get_ui_font
from app.hub.theme import HubTheme, THEME_DARK
from app.widgets.timer.alarm_rules import format_clock
from app.widgets.timer.skins.arm_flight_paint import paint_arm_flight
from app.widgets.timer.time_layout import (
    COLON_KEYS, SLOT_KEYS, cell_advance, layout_slots, morph_target, slot_texts, slot_visibility,
)


@dataclass
class TimerState:
    current_seconds: float = 300.0
    target_duration: float = 300.0
    mode: str = "timer"  # 'timer', 'stopwatch' ou 'alarm'
    is_running: bool = False
    is_alarm_pulsing: bool = False
    pressed_btn: str | None = None
    hovered_btn: str | None = None
    hovered_time_segment: str | None = None
    close_opacity: float = 0.0
    is_hovered: bool = False
    is_smart_hover_enabled: bool = True
    is_play_enabled: bool = True   # False: duração zerada (00:00:00), nada para contar
    select_segment: str | None = None   # segmento clicado, com a volta de luz na borda da pílula
    select_progress: float = 0.0        # 0..1 da volta (1 = completa)
    select_color: QColor | None = None  # None: branco no tema escuro, escuro no claro
    alarm_time: int = 0                 # Alarme: horário (segundos desde a meia-noite)
    alarm_finished: bool = False        # Alarme: tocou (rótulo "CONCLUÍDO")
    time_morph: float | None = None     # 0 = MM:SS:cc, 1 = HH:MM:SS (animado pela skin); None: o formato do modo, direto
    # Troca de modo em curso (mode_motion.py): (campo, índice) -> (deslocamento y em px do tamanho padrão, opacidade)
    # de cada número que está entrando, e (texto, y, opacidade) do rótulo trocando. None: nada animando.
    digit_fx: object = None
    label_fx: tuple | None = None
    arm_fx: object = None   # armar/desarmar o Alarme em curso (mode_motion.ArmFx): o horário voando; None parado


SHADOW_PAD = 8.0
CORNER_RADIUS = 16.0
DEFAULT_SIZE = 164.0


def mode_label(state: TimerState) -> str:
    """Rótulo do topo do cartão, no idioma do app. No Alarme armado, só o horário que vai tocar ("07:30"): os números
    passam a contar o que falta, e o destino sobe para o lugar do nome (o voo de `mode_motion.ArmFlight`)."""
    if state.mode == "alarm":
        if state.alarm_finished:
            return t("timer_label_done")
        if state.is_running:
            return format_clock(state.alarm_time)
        return t("timer_label_alarm")
    if state.mode == "stopwatch":
        return t("timer_label_stopwatch")
    # "Concluído" só quando a contagem terminou; um timer zerado pelo usuário segue sendo "temporizador"
    if state.current_seconds <= 0 and not state.is_running and state.target_duration > 0:
        return t("timer_label_done")
    return t("timer_label_timer")


def natural_size(state: TimerState | None = None) -> QSizeF:
    return QSizeF(DEFAULT_SIZE, DEFAULT_SIZE)


def digits_geometry(card: QRectF, scale: float, seconds: float, mode: str, morph: float):
    """Retângulos, textos, fonte, visibilidade (0..1) e largura da célula de cada campo do tempo, centrados no cartão.
    Só o Cronômetro usa células fixas (os centésimos mudam rápido e fariam o texto balançar); Temporizador e Alarme
    seguem com a largura natural dos números. `cell` é None nesse caso."""
    font = get_ui_font(max(16, int(25 * scale)), QFont.Weight.DemiBold)
    fm = QFontMetricsF(font)
    if mode == "stopwatch":
        cell = max(fm.horizontalAdvance(str(d)) for d in range(10))
        digit_w = cell_advance(cell)
    else:
        cell, digit_w = None, fm.horizontalAdvance
    texts = slot_texts(mode, seconds)
    vis = slot_visibility(morph)
    rects = layout_slots(card.center().x(), card.top() + 32 * scale, 40 * scale, digit_w, fm.horizontalAdvance(":"),
                         texts, vis)
    return rects, texts, font, vis, cell


def _paint_select_sweep(p: QPainter, rect: QRectF, radius: float, scale: float, state: TimerState, theme: HubTheme):
    """Uma volta de luz ANTI-HORÁRIA só na borda da pílula do segmento clicado (dica visual de que o clique valeu)."""
    color = QColor(state.select_color) if state.select_color is not None else (
        QColor(255, 255, 255) if theme.is_dark else QColor(24, 24, 27))
    t = state.select_progress
    eased = 1.0 - (1.0 - t) ** 3
    fade = min(1.0, (1.0 - t) * 4.0)                  # some no final da volta
    head = 90.0 + 360.0 * eased                       # parte do topo; o ângulo do Qt cresce no sentido anti-horário
    grad = QConicalGradient(rect.center(), head)
    clear, solid = QColor(color), QColor(color)
    clear.setAlpha(0)
    solid.setAlpha(int(255 * fade))
    grad.setColorAt(0.0, clear)
    grad.setColorAt(0.55, clear)
    grad.setColorAt(1.0, solid)                       # cabeça do cometa; a cauda fica atrás (sentido horário)
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QBrush(grad), max(1.2, 1.6 * scale)))
    p.drawRoundedRect(rect, radius, radius)
    p.restore()


def _label_font(scale: float) -> QFont:
    return get_ui_font(max(8, int(9.5 * scale)), QFont.Weight.DemiBold)


def _label_rect(card: QRectF, scale: float, dy: float = 0.0) -> QRectF:
    return QRectF(card.left(), card.top() + (14 + dy) * scale, card.width(), 16 * scale)


def _paint_mode_label(p: QPainter, card: QRectF, scale: float, state: TimerState, theme: HubTheme, text: str,
                      dy: float = 0.0, op: float = 1.0):
    """Rótulo do modo no topo; `dy` (px do tamanho padrão) e `op` vêm das trocas animadas."""
    p.save()
    p.setFont(_label_font(scale))
    p.setPen(QColor(theme.accent if state.is_alarm_pulsing else theme.mute))
    p.setOpacity(p.opacity() * op)
    p.drawText(_label_rect(card, scale, dy), Qt.AlignmentFlag.AlignCenter, text)
    p.restore()


def _label_box(card: QRectF, scale: float, text: str) -> QRectF:
    """Caixa da maiúscula do rótulo (para o voo do horário)."""
    fm = QFontMetricsF(_label_font(scale))
    r = _label_rect(card, scale)
    w = fm.horizontalAdvance(text)
    baseline = r.center().y() + (fm.ascent() - fm.descent()) / 2.0
    return QRectF(r.center().x() - w / 2.0, baseline - fm.capHeight(), w, fm.capHeight())


def _digits_box(card: QRectF, scale: float, state: TimerState) -> QRectF:
    """Caixa da maiúscula de HH:MM nos números grandes (de onde o horário voa)."""
    rects, _texts, font, _vis, _cell = digits_geometry(card, scale, state.current_seconds, state.mode, 1.0)
    fm = QFontMetricsF(font)
    h, m = rects["hours"], rects["minutes"]
    baseline = h.center().y() + (fm.ascent() - fm.descent()) / 2.0
    return QRectF(h.left(), baseline - fm.capHeight(), m.right() - h.left(), fm.capHeight())


def _paint_digits(p: QPainter, card: QRectF, scale: float, state: TimerState, theme: HubTheme, slot_fx=None):
    """Os campos do tempo. `slot_fx(campo) -> (dy, opacidade)` move/apaga um campo inteiro (o voo do Alarme)."""
    morph = state.time_morph if state.time_morph is not None else morph_target(state.mode, state.current_seconds)
    rects, texts, digits_font, vis, cell = digits_geometry(card, scale, state.current_seconds, state.mode, morph)
    p.save()
    p.setFont(digits_font)

    for seg_key in SLOT_KEYS:
        r = rects[seg_key]
        txt = texts[seg_key]
        seg_vis = vis[seg_key]
        if seg_vis <= 0.004:
            continue   # campo recolhido (horas ou milissegundos que não estão no formato de agora)
        slot_dy, slot_op = slot_fx(seg_key) if slot_fx is not None else (0.0, 1.0)
        if slot_op <= 0.003:
            continue
        is_seg_hovered = (
            state.is_smart_hover_enabled
            and not state.is_running
            and state.mode != "stopwatch"
            and state.hovered_time_segment == seg_key
        )
        p.save()
        if slot_dy or slot_op < 0.999:
            p.translate(0.0, slot_dy * scale)
            p.setOpacity(p.opacity() * slot_op)
        if seg_vis < 0.999:   # entrando/saindo: aparece junto com a largura, sem vazar para o vizinho
            p.setClipRect(r.adjusted(-2.0 * scale, -r.height(), 2.0 * scale, r.height()))
            p.setOpacity(p.opacity() * seg_vis)
        if is_seg_hovered:
            p.setPen(Qt.PenStyle.NoPen)
            pill_bg = QColor(theme.accent)
            pill_bg.setAlpha(42 if theme.is_dark else 35)
            p.setBrush(QBrush(pill_bg))
            pad_x = 3.0 * scale
            pad_y = 2.0 * scale
            p.drawRoundedRect(r.adjusted(-pad_x, pad_y, pad_x, -pad_y), 4.0 * scale, 4.0 * scale)
            p.setPen(QColor(theme.accent))
        elif state.is_alarm_pulsing:
            p.setPen(QColor(theme.accent))
        elif seg_key.startswith("colon"):
            p.setPen(QColor(theme.mute))
        else:
            p.setPen(QColor(theme.text))

        if seg_key in COLON_KEYS or (cell is None and state.digit_fx is None):
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
        else:   # dígito a dígito: células fixas (Cronômetro) ou o pop-in da troca de modo, um número por vez
            if cell is not None:
                widths = [cell] * len(txt)
            else:
                fm = QFontMetricsF(digits_font)
                widths = [fm.horizontalAdvance(ch) for ch in txt]
            x = r.left() + (r.width() - sum(widths)) / 2.0
            for i, ch in enumerate(txt):
                dy, op = state.digit_fx(seg_key, i) if state.digit_fx is not None else (0.0, 1.0)
                if op < 0.999:
                    p.save()
                    p.setOpacity(p.opacity() * op)
                p.drawText(QRectF(x, r.top() + dy * scale, widths[i], r.height()), Qt.AlignmentFlag.AlignCenter, ch)
                if op < 0.999:
                    p.restore()
                x += widths[i]
        if state.select_segment == seg_key and 0.0 < state.select_progress < 1.0:
            _paint_select_sweep(p, r.adjusted(-3.0 * scale, 2.0 * scale, 3.0 * scale, -2.0 * scale), 4.0 * scale,
                                scale, state, theme)
        p.restore()
    p.restore()


def paint_windows_timer(
    p: QPainter,
    rect: QRectF,
    state: TimerState | None = None,
    theme: HubTheme | None = None,
    art=None,
):
    """`art` (TimerTheme, opcional): fundo e figurinhas do tema. As cores do tema já vêm aplicadas em `theme`."""
    if state is None:
        state = TimerState()
    if theme is None:
        theme = THEME_DARK

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    w = rect.width()
    h = rect.height()
    pad = SHADOW_PAD
    card = QRectF(rect.x() + pad, rect.y() + pad, w - 2 * pad, h - 2 * pad)
    scale = max(0.8, min(card.width(), card.height()) / (DEFAULT_SIZE - 2 * pad))

    # 1. Sombra suave externa
    shadow_color = QColor(0, 0, 0, 65 if theme.is_dark else 35)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(shadow_color))
    p.drawRoundedRect(
        card.adjusted(0, 2.5 * scale, 0, 3.5 * scale),
        CORNER_RADIUS,
        CORNER_RADIUS,
    )

    # 2. Superfície do Card Fluent (Tons do Hub)
    bg_color = QColor(theme.widget_bg)
    p.setBrush(QBrush(bg_color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(card, CORNER_RADIUS, CORNER_RADIUS)

    # 2b. Fundo e figurinhas de baixo do tema (dentro do cartão), antes da borda e do conteúdo
    if art is not None and (art.background is not None or art.stickers):
        _paint_art(p, card, scale, art, above=False)

    border_pen = QPen(QColor(theme.line), 1.0)
    if state.is_alarm_pulsing:
        border_pen = QPen(QColor(theme.accent), 2.0)
    p.setPen(border_pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(card, CORNER_RADIUS, CORNER_RADIUS)

    # 3 e 4. Rótulo do modo no topo e o tempo (HH:MM:SS, ou MM:SS:cc no Cronômetro abaixo de 1 h)
    if state.arm_fx is not None:   # armando/desarmando o Alarme: o horário voa entre os números e o rótulo
        paint_arm_flight(
            p, state, state.arm_fx,
            paint_label=lambda q, text, dy, op: _paint_mode_label(q, card, scale, state, theme, text, dy, op),
            paint_digits=lambda q, st, slot_fx: _paint_digits(q, card, scale, st, theme, slot_fx),
            label_box=lambda text: _label_box(card, scale, text),
            digits_box=lambda st: _digits_box(card, scale, st),
        )
    else:
        mode_text, label_dy, label_op = state.label_fx if state.label_fx is not None else (mode_label(state), 0.0, 1.0)
        _paint_mode_label(p, card, scale, state, theme, mode_text, label_dy, label_op)
        _paint_digits(p, card, scale, state, theme)

    # 5. Botões de Ação
    play_diam = 40.0 * scale
    reset_diam = 32.0 * scale
    gap = 12.0 * scale
    btns_total_w = play_diam + gap + reset_diam
    btns_start_x = card.left() + (card.width() - btns_total_w) / 2.0
    btns_cy = card.top() + 104.0 * scale

    play_rect = QRectF(btns_start_x, btns_cy - play_diam / 2.0, play_diam, play_diam)
    reset_rect = QRectF(btns_start_x + play_diam + gap, btns_cy - reset_diam / 2.0, reset_diam, reset_diam)

    # Botão Play
    is_play_pressed = state.pressed_btn == "play_pause"
    is_play_hover = state.hovered_btn == "play_pause"
    play_enabled = state.is_play_enabled
    btn_color = QColor(theme.accent_hover if (is_play_hover and play_enabled) else theme.accent)
    if is_play_pressed and play_enabled:
        btn_color = btn_color.darker(115)
    if not play_enabled:
        btn_color.setAlphaF(0.32)   # apagado: com 00:00:00 não há o que contar
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(btn_color))
    p.drawEllipse(play_rect)

    # Ícone interno do botão Play/Pause
    icon_color = QColor(theme.ink)
    if not play_enabled:
        icon_color = QColor(theme.mute)
        icon_color.setAlphaF(0.75)
    p.setBrush(QBrush(icon_color))
    center = play_rect.center()
    icon_size = 13.0 * scale

    if state.is_running:
        bar_w = 3.2 * scale
        bar_h = icon_size
        bar_gap = 3.4 * scale
        left_bar = QRectF(center.x() - bar_w - bar_gap / 2.0, center.y() - bar_h / 2.0, bar_w, bar_h)
        right_bar = QRectF(center.x() + bar_gap / 2.0, center.y() - bar_h / 2.0, bar_w, bar_h)
        p.drawRoundedRect(left_bar, 1.2 * scale, 1.2 * scale)
        p.drawRoundedRect(right_bar, 1.2 * scale, 1.2 * scale)
    else:
        tri = QPainterPath()
        offset_x = 1.0 * scale
        half_w = (icon_size * 0.9) / 2.0
        half_h = icon_size / 2.0
        tri.moveTo(center.x() - half_w + offset_x, center.y() - half_h)
        tri.lineTo(center.x() + half_w + offset_x, center.y())
        tri.lineTo(center.x() - half_w + offset_x, center.y() + half_h)
        tri.closeSubpath()
        p.drawPath(tri)

    # Botão Reset
    is_reset_pressed = state.pressed_btn == "reset"
    is_reset_hover = state.hovered_btn == "reset"
    reset_color = QColor(theme.panel2)
    if is_reset_hover:
        reset_color = reset_color.lighter(120) if theme.is_dark else reset_color.darker(108)
    if is_reset_pressed:
        reset_color = reset_color.darker(115)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(reset_color))
    p.drawEllipse(reset_rect)

    # Ícone interno de Reset
    r_center = reset_rect.center()
    r = 5.2 * scale
    arc_rect = QRectF(r_center.x() - r, r_center.y() - r, 2 * r, 2 * r)
    pen = QPen(QColor(theme.body), 1.6 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(arc_rect, int(35 * 16), int(290 * 16))

    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(QColor(theme.body)))
    arrow_head = QPainterPath()
    tip_x = r_center.x() + r * math.cos(math.radians(35))
    tip_y = r_center.y() - r * math.sin(math.radians(35))
    arrow_head.moveTo(tip_x, tip_y - 3.2 * scale)
    arrow_head.lineTo(tip_x + 3.0 * scale, tip_y + 1.5 * scale)
    arrow_head.lineTo(tip_x - 3.0 * scale, tip_y + 1.5 * scale)
    arrow_head.closeSubpath()
    p.drawPath(arrow_head)

    # 6. Botão Fechar oculto (se hovered)
    if state.close_opacity > 0.01:
        close_size = 22.0 * scale
        close_pad = 9.0 * scale
        close_rect = QRectF(card.left() + close_pad, card.top() + close_pad, close_size, close_size)
        alpha = int(state.close_opacity * 255)
        cross_color = QColor(theme.mute)
        cross_color.setAlpha(alpha)
        p.setPen(QPen(cross_color, 1.4 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        c_ctr = close_rect.center()
        arm = 3.6 * scale
        p.drawLine(QPointF(c_ctr.x() - arm, c_ctr.y() - arm), QPointF(c_ctr.x() + arm, c_ctr.y() + arm))
        p.drawLine(QPointF(c_ctr.x() - arm, c_ctr.y() + arm), QPointF(c_ctr.x() + arm, c_ctr.y() - arm))

    # 7. Figurinhas de cima do tema (podem passar um pouco da borda, dentro da margem da sombra)
    if art is not None and art.stickers:
        _paint_art(p, card, scale, art, above=True)

    p.restore()


def _paint_art(p: QPainter, card: QRectF, scale: float, art, above: bool):
    """Fundo/figurinhas em px do cartão no tamanho padrão (148 x 148), escalados com o cartão."""
    p.save()
    if not above:
        clip = QPainterPath()
        clip.addRoundedRect(card, CORNER_RADIUS, CORNER_RADIUS)
        p.setClipPath(clip)
    p.translate(card.topLeft())
    p.scale(scale, scale)
    rect = QRectF(0.0, 0.0, card.width() / scale, card.height() / scale)
    if not above and art.background is not None:
        paint_background(p, rect, art.background, CORNER_RADIUS / scale)
    paint_stickers(p, rect, art.stickers, above=above)
    p.restore()
