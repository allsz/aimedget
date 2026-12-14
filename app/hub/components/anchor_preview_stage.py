"""
AnchorPreviewStage - mini-palco animado (600 ms) dentro de cada célula Bento do cartão "Ancoragem".

Mostra dois mini-widgets se aproximando e encaixando sobre a grade azul (`#6EC1FF` -> `#DCF3FF`) no estilo escolhido
(`dots`, `lines` ou `both`) e disparando o efeito escolhido ao juntar (`ring` ou `sweep`):
- Passar o mouse sobre a célula Bento ou o palco inicia o loop suave de 600 ms.
- Sair do hover conclui o ciclo atual sem corte brusco.
- Trocar uma opção nos chips aplica imediatamente e dispara um ciclo se estiver em repouso (sem reiniciar no meio).
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.hub.theme import HubTheme

TRANSITION_S = 1.30   # 1300 ms por ciclo de aproximação + encaixe + efeito
LOOP_PAUSE_S = 0.45   # pausa calma entre repetições enquanto o mouse está em cima
_SNAP_AT = 0.36       # fração do ciclo em que os mini-widgets encaixam e disparam o efeito
_REST_T = 0.48        # quadro estático equilibrado em repouso (encaixados, grade suave visível)
_STAGE_H = 68


def _net_color(alpha: float, hot: float) -> QColor:
    a = max(0.0, min(1.0, alpha))
    h = max(0.0, min(1.0, hot))
    r = round(110 + (220 - 110) * h)
    g = round(193 + (243 - 193) * h)
    return QColor(r, g, 255, round(255 * a))


class AnchorPreviewStage(QWidget):
    """Mini-palco QPainter para prévia ao vivo de Estilo da rede e Efeito ao juntar."""

    def __init__(self, net_style: str, boom_style: str, theme: HubTheme, parent=None):
        super().__init__(parent)
        self._net_style = net_style
        self._boom_style = boom_style
        self._theme = theme

        self.setFixedHeight(_STAGE_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._hovered = False
        self._animating = False
        self._progress = _REST_T
        self._pause_left = 0.0
        self._rest_pm: QPixmap | None = None
        self._rest_key: tuple | None = None

        self._clock = FrameTimer(self)
        self._clock.setTimerType(Qt.TimerType.PreciseTimer)
        self._clock.timeout.connect(self._on_tick)
        self._last_t = 0.0

    def set_styles(self, net_style: str, boom_style: str, trigger: bool = True):
        changed = (net_style != self._net_style) or (boom_style != self._boom_style)
        self._net_style = net_style
        self._boom_style = boom_style
        if changed:
            self._rest_pm = None
            self._rest_key = None
        if changed and trigger and animations_enabled():
            if not self._animating:
                self._progress = 0.0
                self._pause_left = 0.0
                self._animating = True
                self._ensure_clock()
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self._rest_pm = None
        self._rest_key = None
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rest_pm = None
        self._rest_key = None

    def set_hovered(self, hovered: bool):
        self._hovered = bool(hovered)
        if not animations_enabled():
            self.update()
            return
        if self._hovered:
            if not self._animating and self._pause_left <= 0.0:
                self._progress = 0.0
                self._animating = True
            self._ensure_clock()
        else:
            self._pause_left = 0.0
            # Conclui o ciclo atual suavemente sem corte
            if self._animating:
                self._ensure_clock()

    def enterEvent(self, event):
        self.set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.set_hovered(False)
        super().leaveEvent(event)

    def _ensure_clock(self):
        if not self._clock.isActive():
            self._last_t = time.perf_counter()
            self._clock.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._clock.start()

    def _on_tick(self):
        now = time.perf_counter()
        dt = min(now - self._last_t, 0.05)
        self._last_t = now

        if self._animating:
            self._progress += dt / TRANSITION_S
            if self._progress >= 1.0:
                if self._hovered:
                    self._progress = _REST_T
                    self._animating = False
                    self._pause_left = LOOP_PAUSE_S
                else:
                    self._progress = _REST_T
                    self._animating = False
        elif self._hovered and self._pause_left > 0.0:
            self._pause_left -= dt
            if self._pause_left <= 0.0:
                self._pause_left = 0.0
                self._progress = 0.0
                self._animating = True

        self.update()
        if not self._animating and self._pause_left <= 0.0:
            self._clock.stop()

    def paintEvent(self, event):
        w = float(self.width())
        h = float(self.height())
        if w <= 2.0 or h <= 2.0:
            return
        if not self._animating:
            t_ = self._theme
            dpr = float(self.devicePixelRatioF() or 1.0)
            key = (
                self.width(), self.height(), dpr,
                t_.mode, t_.line, t_.stage_bg, t_.panel, t_.mute,
                self._net_style, self._boom_style, round(self._progress, 4),
            )
            if self._rest_pm is None or self._rest_key != key:
                pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
                pm.setDevicePixelRatio(dpr)
                pm.fill(Qt.GlobalColor.transparent)
                q = QPainter(pm)
                try:
                    self._paint_scene(q, w, h)
                finally:
                    q.end()
                self._rest_pm = pm
                self._rest_key = key
            p = QPainter(self)
            try:
                p.drawPixmap(0, 0, self._rest_pm)
            finally:
                p.end()
            return
        p = QPainter(self)
        try:
            self._paint_scene(p, w, h)
        finally:
            p.end()

    def _paint_scene(self, p: QPainter, w: float, h: float):
        t_ = self._theme
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outer = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        p.setPen(QPen(QColor(t_.line), 1.0))
        p.setBrush(QColor(t_.stage_bg))
        p.drawRoundedRect(outer, 8.0, 8.0)

        clip = QPainterPath()
        clip.addRoundedRect(outer.adjusted(1.0, 1.0, -1.0, -1.0), 7.0, 7.0)
        p.setClipPath(clip)

        t_norm = self._progress
        app_f = min(1.0, t_norm / _SNAP_AT)
        ease_out = 1.0 - (1.0 - app_f) ** 3
        boom_f = (t_norm - _SNAP_AT) / (1.0 - _SNAP_AT) if t_norm > _SNAP_AT else 0.0

        cx, cy = w / 2.0, h / 2.0
        box_w, box_h, gap = 38.0, 24.0, 6.0
        travel = 24.0
        x_a = cx - box_w - gap / 2.0
        x_b = cx + gap / 2.0 + (1.0 - ease_out) * travel
        y_box = cy - box_h / 2.0

        # Grade azul de ancoragem (Pontos / Linhas / Ambos)
        cell = 11.0
        max_r = math.hypot(w, h) * 0.52
        cols = []
        x = cx % cell
        while x <= w:
            cols.append(x)
            x += cell
        rows = []
        y = cy % cell
        while y <= h:
            rows.append(y)
            y += cell

        def sample(px: float, py: float) -> tuple[float, float, float]:
            dist_c = math.hypot(px - cx, py - cy)
            base_a = max(0.0, 1.0 - dist_c / 84.0) * (0.30 + 0.42 * math.sin(min(1.0, t_norm * 1.2) * math.pi))
            hot = 0.0
            disp = 0.0
            if boom_f > 0.0:
                if self._boom_style == "ring":
                    ring_r = boom_f * max_r
                    d_ring = abs(dist_c - ring_r)
                    band = 15.0
                    if d_ring < band:
                        crest = math.cos((d_ring / band) * math.pi * 0.5)
                        hot = crest * (1.0 - boom_f * 0.55)
                        base_a = max(base_a, crest * (1.0 - boom_f) * 0.92)
                        disp = crest * 2.2 * (1.0 - boom_f)
                else:
                    sweep_x = (boom_f * 1.3 - 0.15) * w
                    d_sweep = abs(px - sweep_x)
                    band = 22.0
                    if d_sweep < band:
                        crest = math.cos((d_sweep / band) * math.pi * 0.5)
                        hot = crest * (1.0 - boom_f * 0.5)
                        base_a = max(base_a, crest * (1.0 - boom_f) * 0.92)
                        disp = crest * 2.2 * (1.0 - boom_f)
            return min(1.0, base_a), min(1.0, hot), disp

        if self._net_style in ("lines", "both"):
            for gx in cols:
                for j in range(len(rows) - 1):
                    y0, y1 = rows[j], rows[j + 1]
                    a, hot, disp = sample(gx, (y0 + y1) * 0.5)
                    if a < 0.02:
                        continue
                    p.setPen(QPen(_net_color(a * 0.65, hot), 1.0))
                    p.drawLine(QPointF(gx, y0 - disp), QPointF(gx, y1 - disp))
            for gy in rows:
                for i in range(len(cols) - 1):
                    x0, x1 = cols[i], cols[i + 1]
                    a, hot, disp = sample((x0 + x1) * 0.5, gy)
                    if a < 0.02:
                        continue
                    p.setPen(QPen(_net_color(a * 0.65, hot), 1.0))
                    p.drawLine(QPointF(x0, gy - disp), QPointF(x1, gy - disp))

        if self._net_style in ("dots", "both"):
            p.setPen(Qt.PenStyle.NoPen)
            for gx in cols:
                for gy in rows:
                    a, hot, disp = sample(gx, gy)
                    if a < 0.02:
                        continue
                    p.setBrush(_net_color(a, hot))
                    r_dot = 1.5 + hot * 0.6
                    p.drawEllipse(QPointF(gx, gy - disp), r_dot, r_dot)

        # Mini-widgets A e B
        docked = 0.0 < boom_f < 0.85
        w_bg = QColor(t_.panel)
        w_bd = QColor(110, 193, 255, 220) if docked else QColor(t_.line)
        w_dot = QColor(t_.mute)
        for bx in (x_a, x_b):
            p.setPen(QPen(w_bd, 1.3 if docked else 1.0))
            p.setBrush(w_bg)
            p.drawRoundedRect(QRectF(bx, y_box, box_w, box_h), 5.5, 5.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(w_dot)
            p.drawEllipse(QPointF(bx + 8.0, y_box + box_h / 2.0), 2.2, 2.2)
