"""
ExpandableIconButton — port fiel do `ExpandableButton` (beui.dev/components/motion/expandable-control) para PySide6.

- Em repouso: botão circular compacto exibindo apenas o ícone vetorial (zero emoji).
- No hover (ou quando `set_expanded(True)`): a largura expande com a mola exata `CONTINUITY_SPRING`
  (stiffness=220, damping=17, mass=0.85, Euler semi-implícito em 4 subpassos) revelando o rótulo ao lado do ícone
  com transição suave de opacidade — mantendo o mesmo pill arredondado (layout continuity).
- No clique: microcompressão tátil (`scale 0.97`).
- Respeita `animations_enabled()` (imediato quando animações do Windows estão desligadas).
"""

from __future__ import annotations

import math
import time
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.hub.theme import HubTheme, THEME_LIGHT

# Física idêntica ao `CONTINUITY_SPRING` do componente React original
SPRING_STIFFNESS = 220.0
SPRING_DAMPING = 17.0
SPRING_MASS = 0.85
SPRING_SUBSTEPS = 4
SPRING_EPS = 0.002


class _SpringValue:
    """Mola 1D com massa configurável (Euler semi-implícito em 4 subpassos)."""

    def __init__(self, value: float = 0.0, stiffness: float = SPRING_STIFFNESS,
                 damping: float = SPRING_DAMPING, mass: float = SPRING_MASS):
        self.value = float(value)
        self.target = float(value)
        self.velocity = 0.0
        self.stiffness = float(stiffness)
        self.damping = float(damping)
        self.mass = float(mass)

    def snap(self, target: float):
        self.value = float(target)
        self.target = float(target)
        self.velocity = 0.0

    def step(self, dt: float) -> bool:
        dt = min(max(dt, 0.001), 0.05)
        h = dt / SPRING_SUBSTEPS
        for _ in range(SPRING_SUBSTEPS):
            force = -self.stiffness * (self.value - self.target) - self.damping * self.velocity
            accel = force / self.mass
            self.velocity += accel * h
            self.value += self.velocity * h
        if abs(self.value - self.target) < SPRING_EPS and abs(self.velocity) < SPRING_EPS:
            self.snap(self.target)
            return False
        return True


# --- Ícones vetoriais desenhados via QPainter (traço consistente 1.8px, zero emojis) ---

def draw_plus_icon(p: QPainter, rect: QRectF, color: QColor):
    s = min(rect.width(), rect.height())
    stroke = max(1.5, s * 0.18)
    pen = QPen(color, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    cx, cy = rect.center().x(), rect.center().y()
    r = max(2.0, s * 0.5 - stroke * 0.5)
    p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
    p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))


def draw_unlink_icon(p: QPainter, rect: QRectF, color: QColor):
    """Ícone vetorial de desvincular/desparear (elos abertos + traços de corte)."""
    pen = QPen(color, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    cx, cy = rect.center().x(), rect.center().y()
    s = min(rect.width(), rect.height()) / 16.0
    p.save()
    p.translate(cx, cy)
    p.scale(s, s)
    # Elo superior direito e elo inferior esquerdo em 45°
    p.save()
    p.rotate(-45)
    top_link = QPainterPath()
    top_link.moveTo(1.2, -2.6)
    top_link.lineTo(3.6, -2.6)
    top_link.arcTo(QRectF(1.0, -2.6, 5.2, 5.2), 90, -180)
    top_link.lineTo(1.2, 2.6)
    p.drawPath(top_link)

    bot_link = QPainterPath()
    bot_link.moveTo(-1.2, 2.6)
    bot_link.lineTo(-3.6, 2.6)
    bot_link.arcTo(QRectF(-6.2, -2.6, 5.2, 5.2), 270, -180)
    bot_link.lineTo(-1.2, -2.6)
    p.drawPath(bot_link)
    p.restore()

    # Pequenos traços de desvinculação (canto sup-esq e inf-dir)
    p.drawLine(QPointF(-5.2, -5.2), QPointF(-3.4, -3.4))
    p.drawLine(QPointF(3.4, 3.4), QPointF(5.2, 5.2))
    p.restore()


def draw_close_icon(p: QPainter, rect: QRectF, color: QColor):
    pen = QPen(color, 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    cx, cy = rect.center().x(), rect.center().y()
    r = min(rect.width(), rect.height()) * 0.28
    p.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
    p.drawLine(QPointF(cx + r, cy - r), QPointF(cx - r, cy + r))


def draw_bin_icon(p: QPainter, rect: QRectF, color: QColor, *, lid_angle_deg: float = 0.0):
    """Ícone vetorial Minimal Taper (01) de lixeira com tampa animável (pivô na borda direita)."""
    pen = QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    cx, cy = rect.center().x(), rect.center().y()
    s = min(rect.width(), rect.height()) / 14.0
    p.save()
    p.translate(cx - 8.0 * s, cy - 8.0 * s)
    p.scale(s, s)

    # Tampa (pivô no canto direito da tampa em (13.2, 4.4))
    p.save()
    if abs(lid_angle_deg) > 0.01:
        p.translate(13.2, 4.4)
        p.rotate(lid_angle_deg)
        p.translate(-13.2, -4.4)
    p.drawLine(QPointF(2.8, 4.4), QPointF(13.2, 4.4))
    p.drawLine(QPointF(6.4, 2.2), QPointF(9.6, 2.2))
    p.restore()

    # Corpo cônico minimalista
    body = QPainterPath()
    body.moveTo(4.2, 4.6)
    body.lineTo(5.0, 12.8)
    body.quadTo(5.1, 14.0, 6.3, 14.0)
    body.lineTo(9.7, 14.0)
    body.quadTo(10.9, 14.0, 11.0, 12.8)
    body.lineTo(11.8, 4.6)
    p.drawPath(body)
    p.restore()


class ExpandableIconButton(QAbstractButton):
    """Botão circular que expande em pílula com mola no hover para revelar o rótulo ao lado do ícone."""

    def __init__(
        self,
        icon_painter: Callable[[QPainter, QRectF, QColor], None],
        label: str,
        theme: HubTheme = THEME_LIGHT,
        *,
        height_px: int = 30,
        danger: bool = False,
        soft_fill: bool = True,
        expand_on_hover: bool = True,
        right_aligned_slot: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._icon_painter = icon_painter
        self._label = label
        self._theme = theme
        self._height = int(height_px)
        self._danger = bool(danger)
        self._soft_fill = bool(soft_fill)
        self._expand_on_hover = bool(expand_on_hover)
        self._right_aligned_slot = bool(right_aligned_slot)
        self._expanded = False
        self._pinned_expanded = False
        self._pulsing = False
        self._pulse_t0 = 0.0
        self._hovered = False
        self._pressed = False
        self._spring = _SpringValue(0.0)
        self._last_t = 0.0

        self.setCursor(Qt.CursorShape.PointingHandCursor if not self._right_aligned_slot else Qt.CursorShape.ArrowCursor)
        self.setAccessibleName(label)
        self.setToolTip("")
        self.setFixedHeight(self._height)
        if self._right_aligned_slot:
            self.setMouseTracking(True)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setStyleSheet("background: transparent; border: none;")

        self._font = QFont(self.font())
        self._font.setPixelSize(max(10, int(round(self._height * 0.40))))
        self._font.setWeight(QFont.Weight.DemiBold)

        self._timer = FrameTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

        self._sync_width()

    def is_expanded(self) -> bool:
        return self._expanded

    def is_pulsing(self) -> bool:
        return self._pulsing

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def set_pinned_expanded(self, pinned: bool, animated: Optional[bool] = None):
        """Mantém o botão expandido mesmo fora do hover (ex.: '+ Adicione o telefone' quando não há celular)."""
        self._pinned_expanded = bool(pinned)
        self.set_expanded(self._pinned_expanded or self._hovered, animated=animated)

    def set_pulsing(self, pulsing: bool):
        """Pulsa suavemente a cor de destaque para chamar a atenção do usuário."""
        pulsing = bool(pulsing)
        if pulsing == self._pulsing:
            return
        self._pulsing = pulsing
        if pulsing and self.isVisible() and animations_enabled():
            self._pulse_t0 = time.perf_counter()
            if not self._timer.isActive():
                self._last_t = time.perf_counter()
                self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
                self._timer.start()
        self.update()

    def progress(self) -> float:
        return self._spring.value

    def set_label(self, label: str):
        self._label = str(label)
        self.setAccessibleName(self._label)
        self._sync_width()
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def _metrics(self) -> tuple[float, float, float, float, float]:
        """Geometria 100% proporcional à altura (escala limpo com Ctrl+): (h, pad_x, icon_s, gap, txt_w)."""
        h = float(self._height)
        pad_x = h * 0.42
        icon_s = h * 0.36
        gap = h * 0.24
        txt_w = QFontMetricsF(self._font).horizontalAdvance(self._label) if self._label else 0.0
        return h, pad_x, icon_s, gap, txt_w

    def _accent_fg(self) -> QColor:
        """Segue exatamente a cor da bolinha do PillSwitch: branco nítido, ou `ink` nos temas de destaque claro (`pill`)."""
        th = self._theme
        return QColor(th.ink) if th.pill else QColor("#FFFFFF")

    def _expanded_extra_width(self) -> float:
        if not self._label:
            return 0.0
        h, pad_x, icon_s, gap, txt_w = self._metrics()
        expanded_w = pad_x + icon_s + gap + txt_w + pad_x
        return max(0.0, expanded_w - h)

    def visible_pill_rect(self) -> QRectF:
        """Retângulo exato da pílula visível (igual ao widget inteiro, ou alinhado à direita no modo slot fixo)."""
        if not self._right_aligned_slot:
            return QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        extra = max(0.0, self._spring.value) * self._expanded_extra_width()
        cur_w = min(float(self.width()) - 1.0, self._height + extra)
        left = float(self.width()) - cur_w - 0.5
        return QRectF(left, 0.5, cur_w, float(self.height()) - 1.0)

    def _sync_width(self):
        if self._right_aligned_slot:
            # Reserva a largura máxima expandida (+ folga de overshoot) uma única vez: ZERO LayoutRequest por frame!
            w = int(math.ceil(self._height + self._expanded_extra_width() + 6.0))
            if self.width() != w or self.minimumWidth() != w:
                self.setFixedWidth(w)
            return
        # Permite leve overshoot positivo da mola sem jamais encolher abaixo do círculo base
        extra = max(0.0, self._spring.value) * self._expanded_extra_width()
        w = int(round(self._height + extra))
        if self.width() != w or self.minimumWidth() != w:
            self.setFixedWidth(w)

    def set_expanded(self, expanded: bool, animated: Optional[bool] = None):
        expanded = bool(expanded)
        self._expanded = expanded
        target = 1.0 if expanded else 0.0
        self._spring.target = target
        use_anim = (self.isVisible() and animations_enabled()) if animated is None else (animated and animations_enabled())
        if not use_anim:
            self._timer.stop()
            self._spring.snap(target)
            self._sync_width()
            self.update()
            return
        self._last_t = time.perf_counter()
        if not self._timer.isActive():
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()

    def _tick(self):
        now = time.perf_counter()
        dt = now - self._last_t if self._last_t else 1.0 / 60.0
        self._last_t = now
        moving = self._spring.step(dt)
        self._sync_width()
        self.update()
        keep_pulsing = self._pulsing and self.isVisible() and animations_enabled()
        if not moving and not keep_pulsing:
            self._timer.stop()

    def _set_hover_state(self, hovered: bool):
        if hovered == self._hovered:
            return
        self._hovered = hovered
        if self._right_aligned_slot:
            self.setCursor(Qt.CursorShape.PointingHandCursor if hovered else Qt.CursorShape.ArrowCursor)
        if self._expand_on_hover and self.isEnabled():
            if hovered:
                self.set_expanded(True)
            elif not self._pinned_expanded:
                self.set_expanded(False)
        self.update()

    def hitButton(self, pos) -> bool:
        if self._right_aligned_slot:
            return self.visible_pill_rect().adjusted(-2.0, -2.0, 2.0, 2.0).contains(QPointF(pos))
        return super().hitButton(pos)

    def enterEvent(self, event):
        if self._right_aligned_slot:
            pos = event.position() if hasattr(event, "position") else QPointF(self.width() - 1.0, self.height() / 2.0)
            self._set_hover_state(self.visible_pill_rect().adjusted(-2.0, -2.0, 2.0, 2.0).contains(pos))
        else:
            self._set_hover_state(True)
        super().enterEvent(event)

    def mouseMoveEvent(self, event):
        if self._right_aligned_slot:
            pos = event.position()
            self._set_hover_state(self.visible_pill_rect().adjusted(-2.0, -2.0, 2.0, 2.0).contains(pos))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._pressed = False
        self._set_hover_state(False)
        super().leaveEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if self._pulsing and animations_enabled() and not self._timer.isActive():
            self._pulse_t0 = time.perf_counter()
            self._last_t = self._pulse_t0
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.hitButton(event.position().toPoint()):
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self._paint_body(p)
        p.end()

    def _paint_body(self, p: QPainter):
        rect = self.visible_pill_rect()
        if self._pressed and animations_enabled():
            cx, cy = rect.center().x(), rect.center().y()
            p.translate(cx, cy)
            p.scale(0.97, 0.97)
            p.translate(-cx, -cy)

        radius = rect.height() / 2.0
        t_val = max(0.0, min(1.0, self._spring.value))
        th = self._theme

        if self._danger:
            danger_hex = "#EF4444" if self._soft_fill else ("#F87171" if th.is_dark else "#C24136")
            if self._soft_fill:
                if self._hovered or t_val > 0.15:
                    bg = QColor(danger_hex)
                    bg.setAlphaF(0.14 + 0.86 * t_val)
                    fg = QColor("#FFFFFF") if t_val > 0.45 else QColor(th.text)
                    border = QColor(danger_hex)
                    border.setAlphaF(0.25 + 0.75 * t_val)
                else:
                    bg = QColor(th.panel2)
                    fg = QColor(th.text)
                    border = QColor(th.line)
            else:
                fg = QColor(danger_hex) if (self._hovered or t_val > 0.05) else QColor(th.mute)
                bg = QColor(fg)
                bg.setAlphaF(0.13 * max(t_val, 1.0 if self._hovered else 0.0))
                border = QColor(fg)
                border.setAlphaF(0.28 * t_val)
        elif self._pulsing and not self._hovered:
            pulse = 0.5 - 0.5 * math.cos(2.0 * math.pi * (((time.perf_counter() - self._pulse_t0) % 1.8) / 1.8)) if animations_enabled() else 0.5
            bg = QColor(th.accent)
            bg.setAlphaF(0.13 + 0.16 * pulse)
            fg = QColor(th.accent)
            border = QColor(th.accent)
            border.setAlphaF(0.32 + 0.55 * pulse)
        else:
            if self._hovered or t_val > 0.15:
                bg = QColor(th.accent)
                bg.setAlphaF(0.14 + 0.86 * t_val if self._soft_fill else 0.14 * t_val)
                fg = self._accent_fg() if (self._soft_fill and t_val > 0.45) else QColor(th.text)
                border = QColor(th.accent)
                border.setAlphaF(0.25 + 0.75 * t_val if self._soft_fill else 0.35 * t_val)
            else:
                bg = QColor(th.panel2) if self._soft_fill else QColor(0, 0, 0, 0)
                fg = QColor(th.text) if self._soft_fill else QColor(th.mute)
                border = QColor(th.line) if self._soft_fill else QColor(0, 0, 0, 0)

        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        p.fillPath(path, bg)
        if border.alpha() > 0:
            p.setPen(QPen(border, 1.0))
            p.drawPath(path)

        # Geometria proporcional pura: grupo (ícone + gap + texto) matematicamente centralizado no pill
        _h, pad_x, icon_s, gap, txt_w = self._metrics()
        collapsed_ix = rect.center().x() - icon_s / 2.0
        content_w = icon_s + (gap + txt_w if self._label else 0.0)
        expanded_ix = max(rect.left() + pad_x * 0.5, rect.center().x() - content_w / 2.0)
        icon_x = collapsed_ix * (1.0 - t_val) + expanded_ix * t_val
        icon_y = rect.center().y() - icon_s / 2.0
        icon_rect = QRectF(icon_x, icon_y, icon_s, icon_s)
        self._icon_painter(p, icon_rect, fg)

        # Rótulo centralizado pela cap-height (alinhamento óptico exato com o ícone em qualquer fonte/escala)
        if self._label and t_val > 0.03:
            p.save()
            p.setClipPath(path)
            p.setFont(self._font)
            fm = QFontMetricsF(self._font)
            label_color = QColor(fg)
            label_color.setAlphaF(min(1.0, t_val * 1.15))
            p.setPen(label_color)
            baseline_y = rect.center().y() + fm.capHeight() / 2.0
            p.drawText(QPointF(icon_x + icon_s + gap, baseline_y), self._label)
            p.restore()
