"""
SkinSwitchGrid - grade 4×2 de mini-palcos animados para escolher o efeito de "Troca de skin".

Cada azulejo mostra dois mini-cartões (A ↔ B) pintados pelo próprio motor de `app/core/skin_switch.py`:
- Passar o mouse (hover) inicia um ciclo suave de 600 ms por transição, repetindo enquanto o ponteiro estiver lá.
- Sair do azulejo nunca corta a animação no meio: ela conclui suavemente até o próximo repouso, e borda/fundo/elevação
  acompanham com interpolação contínua.
- Clicar para selecionar no meio de uma animação nunca reinicia o movimento: apenas troca a seleção com transição suave.
"""

from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QGridLayout, QPushButton, QSizePolicy, QWidget

from app.core import skin_switch
from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.typography import get_ui_font
from app.core.widget_animator import animations_enabled
from app.hub.theme import HubTheme

TRANSITION_S = 0.60   # 600 ms por transição A -> B ou B -> A
LOOP_PAUSE_S = 0.45   # pausa calma nos extremos enquanto o mouse continua sobre o azulejo
BLEND_S = 0.20        # suavização de borda, fundo, elevação e indicador de seleção

_CARD_A_SIZE = (48.0, 28.0)
_CARD_B_SIZE = (58.0, 32.0)
_WELL_H = 52
_TILE_H = 88


def _mix_color(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        round(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def _step_towards(cur: float, target: float, dt: float, dur_s: float) -> float:
    if dur_s <= 0.0:
        return target
    step = dt / dur_s
    if cur < target:
        return min(target, cur + step)
    if cur > target:
        return max(target, cur - step)
    return target


def _make_mini_layers(theme: HubTheme) -> tuple[skin_switch.Layer, skin_switch.Layer]:
    """Cria as duas camadas miniaturas (A e B) no tema atual do Hub para alimentar `skin_switch.paint_switch`."""
    wa, ha = _CARD_A_SIZE
    wb, hb = _CARD_B_SIZE

    bg_a = QColor(theme.panel)
    bd_a = QColor(theme.line)
    dot_a = QColor(theme.mute)
    bar_a = QColor(theme.text)
    bar_a.setAlphaF(0.28)

    def paint_a(p: QPainter):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, wa - 1.0, ha - 1.0)
        p.setPen(QPen(bd_a, 1.0))
        p.setBrush(bg_a)
        p.drawRoundedRect(r, 7.0, 7.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot_a)
        p.drawEllipse(QRectF(7.0, 7.0, 5.0, 5.0))
        p.setBrush(bar_a)
        p.drawRoundedRect(QRectF(7.0, 16.0, wa - 16.0, 4.0), 2.0, 2.0)
        p.restore()

    bg_b = QColor(theme.accent)
    ink_b = QColor(theme.ink)
    ink_b_soft = QColor(theme.ink)
    ink_b_soft.setAlphaF(0.45)

    def paint_b(p: QPainter):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, wb - 1.0, hb - 1.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg_b)
        p.drawRoundedRect(r, 9.5, 9.5)
        p.setBrush(ink_b)
        p.drawEllipse(QRectF(8.0, 8.0, 6.0, 6.0))
        p.setBrush(ink_b_soft)
        p.drawRoundedRect(QRectF(8.0, 18.5, wb - 18.0, 4.5), 2.25, 2.25)
        p.restore()

    layer_a = skin_switch.Layer(paint=paint_a, size=(wa, ha), bounds=QRectF(0.0, 0.0, wa, ha), radius=7.0)
    layer_b = skin_switch.Layer(paint=paint_b, size=(wb, hb), bounds=QRectF(0.0, 0.0, wb, hb), radius=9.5)
    return layer_a, layer_b


class SkinSwitchTile(QPushButton):
    """Um azulejo do seletor de Troca de skin com mini-palco animado de 600 ms."""

    def __init__(self, key: str, label: str, theme: HubTheme, selected: bool = False, parent=None):
        super().__init__(label, parent)
        self.key = key
        self._label = label
        self._theme = theme
        self._selected = selected
        self._hovered = False

        self.setCheckable(True)
        self.setChecked(selected)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(_TILE_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # Estado contínuo da animação (0..1)
        self._hover_f = 0.0
        self._select_f = 1.0 if selected else 0.0
        self._progress = 0.0        # 0 = cartão A, 1 = cartão B
        self._animating = False
        self._direction = 1         # +1 (A->B) ou -1 (B->A)
        self._pause_left = 0.0      # pausa nos extremos durante o loop de hover
        self._pointer_norm = QPointF(0.32, 0.45)

        self._layers = _make_mini_layers(theme)
        self._clock = FrameTimer(self)
        self._clock.setTimerType(Qt.TimerType.PreciseTimer)
        self._clock.timeout.connect(self._on_tick)
        self._last_t = 0.0
        self._rest_pm: QPixmap | None = None
        self._rest_key: tuple | None = None

    def _invalidate_rest(self):
        self._rest_pm = None
        self._rest_key = None

    def setText(self, text: str):
        self._label = text
        self._invalidate_rest()
        super().setText(text)
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self._layers = _make_mini_layers(theme)
        self._invalidate_rest()
        self.update()

    def set_selected(self, selected: bool, animated: bool = True):
        """Atualiza apenas o destaque visual sem reiniciar a animação do mini-palco."""
        self._selected = bool(selected)
        self.setChecked(self._selected)
        self._invalidate_rest()
        if not animated or not animations_enabled():
            self._select_f = 1.0 if self._selected else 0.0
            self.update()
        else:
            self._ensure_clock()

    def resizeEvent(self, event):
        self._invalidate_rest()
        super().resizeEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        if animations_enabled():
            if not self._animating and self._pause_left <= 0.0:
                self._direction = 1 if self._progress < 0.5 else -1
                self._animating = True
            self._ensure_clock()
        else:
            self._hover_f = 1.0
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._pause_left = 0.0
        # Não reinicia nem corta: se estava no meio de uma transição, conclui suavemente até o alvo
        if animations_enabled():
            self._ensure_clock()
        else:
            self._hover_f = 0.0
            self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        well = self._well_rect()
        if well.width() > 0 and well.height() > 0:
            nx = max(0.15, min(0.85, (event.position().x() - well.left()) / well.width()))
            ny = max(0.15, min(0.85, (event.position().y() - well.top()) / well.height()))
            self._pointer_norm = QPointF(nx, ny)
        super().mouseMoveEvent(event)

    def _ensure_clock(self):
        if not self._clock.isActive():
            self._last_t = time.perf_counter()
            self._clock.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._clock.start()

    def _on_tick(self):
        now = time.perf_counter()
        dt = min(now - self._last_t, 0.05)
        self._last_t = now

        target_hover = 1.0 if self._hovered else 0.0
        target_select = 1.0 if self._selected else 0.0
        self._hover_f = _step_towards(self._hover_f, target_hover, dt, BLEND_S)
        self._select_f = _step_towards(self._select_f, target_select, dt, BLEND_S)

        if self._animating:
            self._progress += self._direction * (dt / TRANSITION_S)
            if self._direction > 0 and self._progress >= 1.0:
                self._progress = 1.0
                self._animating = False
                if self._hovered:
                    self._pause_left = LOOP_PAUSE_S
            elif self._direction < 0 and self._progress <= 0.0:
                self._progress = 0.0
                self._animating = False
                if self._hovered:
                    self._pause_left = LOOP_PAUSE_S
        elif self._hovered and self._pause_left > 0.0:
            self._pause_left -= dt
            if self._pause_left <= 0.0:
                self._pause_left = 0.0
                self._direction = -1 if self._progress >= 0.5 else 1
                self._animating = True

        self.update()

        settled = (
            not self._animating
            and self._pause_left <= 0.0
            and abs(self._hover_f - target_hover) < 1e-4
            and abs(self._select_f - target_select) < 1e-4
        )
        if settled:
            self._clock.stop()

    def _well_rect(self) -> QRectF:
        return QRectF(7.0, 7.0 - 1.0 * self._hover_f, max(1.0, self.width() - 14.0), float(_WELL_H))

    def paintEvent(self, event):
        t_ = self._theme
        p = QPainter(self)
        try:
            if not self._clock.isActive():
                dpr = self.devicePixelRatioF() or 1.0
                w, h = self.width(), self.height()
                if w > 0 and h > 0:
                    key = (w, h, dpr, t_, self._selected, self._hovered, self._label,
                           round(self._hover_f, 4), round(self._select_f, 4), round(self._progress, 4))
                    if self._rest_pm is None or self._rest_key != key:
                        pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
                        pm.setDevicePixelRatio(dpr)
                        pm.fill(Qt.GlobalColor.transparent)
                        cp = QPainter(pm)
                        try:
                            self._paint_tile(cp, t_)
                        finally:
                            cp.end()
                        self._rest_pm = pm
                        self._rest_key = key
                    p.drawPixmap(0, 0, self._rest_pm)
                    return
            self._rest_pm = None
            self._rest_key = None
            self._paint_tile(p, t_)
        finally:
            p.end()

    def _paint_tile(self, p: QPainter, t_: HubTheme):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        lift_y = -1.0 * self._hover_f
        card_r = QRectF(0.75, 0.75 + max(0.0, lift_y) * 0.0, self.width() - 1.5, self.height() - 1.5)

        # Fundo e borda com mistura suave entre repouso, hover e selecionado
        base_bg = QColor(t_.panel2)
        hover_bg = QColor(t_.hover)
        bg = _mix_color(base_bg, hover_bg, max(self._hover_f * 0.85, self._select_f * 0.6))

        rest_bd = QColor(t_.line)
        hover_bd = QColor(t_.mute)
        sel_bd = QColor(t_.accent)
        bd = _mix_color(rest_bd, hover_bd, self._hover_f)
        bd = _mix_color(bd, sel_bd, self._select_f)

        p.setPen(QPen(bd, 1.0 + 0.5 * self._select_f))
        p.setBrush(bg)
        p.drawRoundedRect(card_r, 10.0, 10.0)

        # Poço do mini-palco
        well = QRectF(7.0, 7.0, max(1.0, self.width() - 14.0), float(_WELL_H))
        p.setPen(QPen(QColor(t_.line), 1.0))
        p.setBrush(QColor(t_.stage_bg))
        p.drawRoundedRect(well, 7.5, 7.5)

        # Mini-cartão animado com o motor real de skin_switch.paint_switch
        layer_a, layer_b = self._layers
        cur_w = layer_a.size[0] + (layer_b.size[0] - layer_a.size[0]) * self._progress
        cur_h = layer_a.size[1] + (layer_b.size[1] - layer_a.size[1]) * self._progress
        ox = well.center().x() - cur_w / 2.0
        oy = well.center().y() - cur_h / 2.0

        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(well.adjusted(1.0, 1.0, -1.0, -1.0), 6.5, 6.5)
        p.setClipPath(clip)
        p.translate(ox, oy)
        origin = QPointF(cur_w * self._pointer_norm.x(), cur_h * self._pointer_norm.y())
        skin_switch.paint_switch(p, self.key, self._progress, layer_a, layer_b, origin=origin)
        p.restore()

        # Rótulo + indicador discreto de seleção na base
        text_rect = QRectF(9.0, well.bottom() + 4.0, max(1.0, self.width() - 26.0), 20.0)
        font = get_ui_font(12, QFont.Weight.DemiBold if self._selected else QFont.Weight.Medium)
        p.setFont(font)
        txt_col = _mix_color(QColor(t_.body), QColor(t_.text), max(self._hover_f, self._select_f))
        p.setPen(txt_col)
        elided = QFontMetricsF(font).elidedText(self._label, Qt.TextElideMode.ElideRight, text_rect.width())
        p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)

        if self._select_f > 0.02:
            dot_col = QColor(t_.accent)
            dot_col.setAlphaF(self._select_f)
            r_dot = 2.0 + 1.0 * self._select_f
            cx = self.width() - 12.0
            cy = text_rect.center().y()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(dot_col)
            p.drawEllipse(QPointF(cx, cy), r_dot, r_dot)


class SkinSwitchGrid(QWidget):
    """Grade 4×2 de mini-palcos animados; mantém a mesma API pública de ChipGroup."""

    def __init__(
        self,
        items: list[tuple[str, str]],
        on_select: Callable[[str], None],
        theme: HubTheme,
        selected: str,
        parent=None,
    ):
        super().__init__(parent)
        self._on_select = on_select
        self._theme = theme
        self._selected = selected
        self._tiles: dict[str, SkinSwitchTile] = {}

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)

        for idx, (key, label) in enumerate(items):
            tile = SkinSwitchTile(key, label, theme, selected=(key == selected), parent=self)
            tile.clicked.connect(lambda _checked=False, k=key: self._handle_click(k))
            self._tiles[key] = tile
            grid.addWidget(tile, idx // 4, idx % 4)
            grid.setColumnStretch(idx % 4, 1)

    def _handle_click(self, key: str):
        self._on_select(key)

    def selected(self) -> str:
        return self._selected

    def set_selected(self, key: str, animated: bool = True):
        self._selected = key
        for k, tile in self._tiles.items():
            tile.set_selected(k == key, animated=animated)

    def button(self, key: str) -> SkinSwitchTile:
        return self._tiles[key]

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        for tile in self._tiles.values():
            tile.set_theme(theme)
